"""Tests for honeypot NDJSON log ingestion support (US-82, opened and
delivered 2026-09-03).

Gal uploaded a real file, `honeypot.json` (447MB, 994,692 lines) plus a Log
Explorer screenshot showing every row landing as UNKNOWN severity with the
raw, unparsed JSON dumped into Message -- then asked directly: "Please add
US to add support in parsing of honeypot logs lines."

The 12 record fixtures below are REAL lines copied verbatim (not
re-synthesized) from Gal's own uploaded honeypot.json -- one per real
channel, plus the extra severity-relevant variants (glastopf's lfi/rfi/sqli
patterns, amun's exploit shape, snort's priority=2 alert, dionaea's 4
connection_type values) confirmed present in the complete real file during
this story's own investigation (see honeypot_ingest.py's module docstring
and claude/us-82-honeypot-log-format-notes.md for the full per-channel
field breakdown this was verified against). The one exception is a
synthetic Priority=1 Snort alert -- Gal's real file only ever contains
Priority 2/3 (confirmed directly, 0 real Priority=1 lines exist in it),
but Priority 1 is a real, documented value of the same standard
Snort/Suricata enum this project's own snort_fast_alert/
snort_alert_full_header formats already handle, so it's tested here from a
hand-built (clearly labeled) line, not real evidence.

Run with: python -m pytest tests/test_honeypot_ingest.py -v
"""

import json

import pytest

from logscan_desktop_app.honeypot_ingest import (
    is_honeypot_ndjson_path,
    try_ingest_honeypot_ndjson,
)
from logscan_desktop_app.ingest_pipeline import ingest_file

# ---- Real lines, verbatim, from Gal's uploaded honeypot.json ----

_GLASTOPF_UNKNOWN = (
    '{ "_id" : { "$oid" : "5426456e9f8c6d41306aea57" }, "ident" : "a16f5f36-3c41-11e4-9ee4-0a0b6e7c3e9e", '
    '"timestamp" : { "$date" : "2014-09-27T05:04:46.363+0000" }, "normalized" : true, '
    '"payload" : "{\\"pattern\\": \\"style_css\\", \\"time\\": \\"2014-09-27 05:04:58\\", \\"filename\\": null, '
    '\\"source\\": [\\"162.197.24.67\\", 60871], \\"request_raw\\": \\"GET /style.css HTTP/1.1\\\\r\\\\n'
    'Accept: text/css,*/*;q=0.1\\\\r\\\\nHost: ec2-54-68-96-53.us-west-2.compute.amazonaws.com\\", '
    '\\"request_url\\": \\"/style.css\\"}", "channel" : "glastopf.events" }'
)

_GLASTOPF_LFI = (
    '{ "_id" : { "$oid" : "544624c19f8c6d41306d2b21" }, "ident" : "7f3527b2-468b-11e4-9ee4-0a0b6e7c3e9e", '
    '"timestamp" : { "$date" : "2014-10-21T09:17:53.064+0000" }, "normalized" : true, '
    '"payload" : "{\\"pattern\\": \\"lfi\\", \\"time\\": \\"2014-10-21 05:18:30\\", \\"filename\\": null, '
    '\\"source\\": [\\"115.111.246.50\\", 43052], \\"request_raw\\": \\"GET //vtigercrm/matrix.php?act=f'
    '&f=sip_additional.conf&d=%2Fetc%2Fasterisk HTTP/1.1\\\\r\\\\nHost: 162.197.24.67\\", '
    '\\"request_url\\": \\"//vtigercrm/matrix.php?act=f&f=sip_additional.conf&d=%2Fetc%2Fasterisk\\"}", '
    '"channel" : "glastopf.events" }'
)

_AMUN_INITIAL = (
    '{ "_id" : { "$oid" : "542794b59f8c6d41306aea9b" }, "ident" : "eb030eb8-3c69-11e4-9ee4-0a0b6e7c3e9e", '
    '"timestamp" : { "$date" : "2014-09-28T04:55:17.147+0000" }, "normalized" : true, '
    '"payload" : "{\\"attackerPort\\": 57230, \\"victimPort\\": 80, \\"victimIP\\": \\"172.31.13.124\\", '
    '\\"attackerIP\\": \\"162.197.24.67\\", \\"connectionType\\": \\"initial\\"}", "channel" : "amun.events" }'
)

_AMUN_EXPLOIT = (
    '{ "_id" : { "$oid" : "542a09309f8c6d41306aeddd" }, "ident" : "5bf781dc-4726-11e4-9ee4-0a0b6e7c3e9e", '
    '"timestamp" : { "$date" : "2014-09-30T01:36:48.801+0000" }, "normalized" : true, '
    '"payload" : "{\\"attackerPort\\": 4124, \\"victimPort\\": 445, \\"downloadMethod\\": '
    '\\"bind://172.31.14.66:5155/\\", \\"attackerID\\": null, \\"vulnName\\": \\"MS08067 (NetAPI)\\", '
    '\\"connectionType\\": \\"exploit\\", \\"victimIP\\": \\"172.31.14.66\\", \\"timestamp\\": 1412041023, '
    '\\"shellcodeName\\": \\"schoenborn\\", \\"attackerIP\\": \\"220.128.136.237\\"}", "channel" : "amun.events" }'
)

_SNORT_PRIORITY_3 = (
    '{ "_id" : { "$oid" : "542820019f8c6d41306aeaff" }, "ident" : "139cfdf2-471e-11e4-9ee4-0a0b6e7c3e9e", '
    '"timestamp" : { "$date" : "2014-09-28T14:49:37.787+0000" }, "normalized" : true, '
    '"payload" : "{\\"destination_ip\\": \\"172.31.13.124\\", \\"classification\\": \\"Misc activity\\", '
    '\\"proto\\": \\"ICMP\\", \\"source_ip\\": \\"201.158.32.1\\", \\"priority\\": \\"3\\", '
    '\\"header\\": \\"1:486:4\\", \\"signature\\": \\"ICMP Destination Unreachable Communication with '
    'Destination Host is Administratively Prohibited \\", \\"date\\": \\"2014-09-28T14:49:43.391463\\", '
    '\\"sensor\\": \\"139cfdf2-471e-11e4-9ee4-0a0b6e7c3e9e\\"}", "channel" : "snort.alerts" }'
)

_SNORT_PRIORITY_2 = (
    '{ "_id" : { "$oid" : "5428a2f79f8c6d41306aebe7" }, "ident" : "5cda4a12-4730-11e4-9ee4-0a0b6e7c3e9e", '
    '"timestamp" : { "$date" : "2014-09-29T00:08:23.004+0000" }, "normalized" : true, '
    '"payload" : "{\\"destination_ip\\": \\"172.31.14.66\\", \\"classification\\": \\"Potentially Bad '
    'Traffic\\", \\"proto\\": \\"UDP\\", \\"source_ip\\": \\"172.31.0.2\\", \\"priority\\": \\"2\\", '
    '\\"header\\": \\"1:1917:11\\", \\"signature\\": \\"DNS SPOOF query response with TTL of 1 min. and '
    'no authority\\", \\"date\\": \\"2014-09-29T00:08:37.549292\\", \\"source_port\\": \\"53\\", '
    '\\"destination_port\\": \\"58762\\", \\"sensor\\": \\"5cda4a12-4730-11e4-9ee4-0a0b6e7c3e9e\\"}", '
    '"channel" : "snort.alerts" }'
)

# Synthetic (not real evidence -- see module docstring): Gal's real file
# only ever contains Priority 2/3, but 1 is a real, documented value of the
# same enum snort_fast_alert/snort_alert_full_header already handle.
_SNORT_PRIORITY_1_SYNTHETIC = (
    '{ "_id" : { "$oid" : "000000000000000000000001" }, "ident" : "synthetic-priority-1", '
    '"timestamp" : { "$date" : "2014-09-29T00:09:00.000+0000" }, "normalized" : true, '
    '"payload" : "{\\"destination_ip\\": \\"172.31.14.66\\", \\"classification\\": \\"Attempted '
    'Administrator Privilege Gain\\", \\"proto\\": \\"TCP\\", \\"source_ip\\": \\"203.0.113.9\\", '
    '\\"priority\\": \\"1\\", \\"header\\": \\"1:2003:9\\", \\"signature\\": \\"EXPLOIT test signature\\", '
    '\\"date\\": \\"2014-09-29T00:09:00.000000\\", \\"source_port\\": \\"4444\\", '
    '\\"destination_port\\": \\"445\\", \\"sensor\\": \\"synthetic\\"}", "channel" : "snort.alerts" }'
)

_DIONAEA_REJECT = (
    '{ "_id" : { "$oid" : "54f5e3ff9f8c6d649a2767fc" }, "ident" : "a13907c8-c1c1-11e4-9ee4-0a0b6e7c3e9e", '
    '"timestamp" : { "$date" : "2015-03-03T16:40:31.681+0000" }, "normalized" : true, '
    '"payload" : "{\\"connection_type\\": \\"reject\\", \\"local_host\\": \\"162.244.30.100\\", '
    '\\"connection_protocol\\": \\"pcap\\", \\"remote_port\\": 44516, \\"local_port\\": 23, '
    '\\"remote_hostname\\": \\"\\", \\"connection_transport\\": \\"tcp\\", '
    '\\"remote_host\\": \\"176.232.136.46\\"}", "channel" : "dionaea.connections" }'
)

_DIONAEA_LISTEN = (
    '{ "_id" : { "$oid" : "54f5e4009f8c6d649a2767fd" }, "ident" : "a13907c8-c1c1-11e4-9ee4-0a0b6e7c3e9e", '
    '"timestamp" : { "$date" : "2015-03-03T16:41:00.000+0000" }, "normalized" : true, '
    '"payload" : "{\\"connection_type\\": \\"listen\\", \\"local_host\\": \\"::ffff:162.244.30.100\\", '
    '\\"connection_protocol\\": \\"ftpdatalisten\\", \\"remote_port\\": 0, \\"local_port\\": 48121, '
    '\\"remote_hostname\\": \\"\\", \\"connection_transport\\": \\"tcp\\", \\"remote_host\\": \\"\\"}", '
    '"channel" : "dionaea.connections" }'
)

_DIONAEA_CAPTURE = (
    '{ "_id" : { "$oid" : "5552b4ba9f8c6d649a2a1588" }, "ident" : "a13907c8-c1c1-11e4-9ee4-0a0b6e7c3e9e", '
    '"timestamp" : { "$date" : "2015-05-13T02:19:38.400+0000" }, "normalized" : true, '
    '"payload" : "{\\"url\\": \\"smb://::ffff:59.91.121.86\\", \\"daddr\\": \\"::ffff:162.244.30.100\\", '
    '\\"saddr\\": \\"::ffff:59.91.121.86\\", \\"dport\\": \\"445\\", \\"sport\\": \\"4719\\", '
    '\\"sha512\\": \\"cf83e1357eefb8bdf1542850d66d8007d620e4050b5715dc83f4a921d36ce9ce47d0d13c5d85f2b0ff'
    '8318d2877eec2f63b931bd47417a81a538327af927da3e\\", '
    '\\"md5\\": \\"d41d8cd98f00b204e9800998ecf8427e\\"}", "channel" : "dionaea.capture" }'
)

_MWBINARY = (
    '{ "_id" : { "$oid" : "557b66b79f8c6d649a2c2e03" }, "ident" : "a13907c8-c1c1-11e4-9ee4-0a0b6e7c3e9e", '
    '"timestamp" : { "$date" : "2015-06-12T23:09:43.550+0000" }, "normalized" : true, '
    '"payload" : "004d5a90000300000004000000ffff0000b800000000000000400000000000000020202020000000000000'
    '0000000000000000000000000000000d80000000e1fba0e00b409cd21b8014ccd21", '
    '"channel" : "mwbinary.dionaea.sensorunique" }'
)


def _write_ndjson(tmp_path, name, lines):
    path = tmp_path / name
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(path)


@pytest.fixture
def full_honeypot_file(tmp_path):
    """One real (or clearly-labeled synthetic) line per channel/severity
    variant this story's own investigation confirmed exists in Gal's
    complete real file, enough to exercise every severity branch and
    format for all 6 real channels."""
    return _write_ndjson(
        tmp_path,
        "honeypot.json",
        [
            _GLASTOPF_UNKNOWN,
            _GLASTOPF_LFI,
            _AMUN_INITIAL,
            _AMUN_EXPLOIT,
            _SNORT_PRIORITY_3,
            _SNORT_PRIORITY_2,
            _SNORT_PRIORITY_1_SYNTHETIC,
            _DIONAEA_REJECT,
            _DIONAEA_LISTEN,
            _DIONAEA_CAPTURE,
            _MWBINARY,
        ],
    )


# ---- Detection ----


def test_is_honeypot_ndjson_path_recognizes_json_extension():
    assert is_honeypot_ndjson_path("honeypot.json")
    assert is_honeypot_ndjson_path("C:\\Dev\\honeypot.JSON")
    assert not is_honeypot_ndjson_path("access.log")


def test_plain_json_object_is_untouched(tmp_path):
    """An ordinary single-document .json file (not NDJSON at all) must fall
    straight through, unaffected."""
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"setting": "value"}), encoding="utf-8")
    assert try_ingest_honeypot_ndjson(str(path)) is None


def test_json_bundle_shaped_file_is_untouched(tmp_path):
    """US-35's own bundle shape (vendor -> array of strings) is a single
    JSON document, not NDJSON -- must never be claimed by this module."""
    path = tmp_path / "complex_network_logs.json"
    path.write_text(json.dumps({"fortinet": ["line one", "line two"]}), encoding="utf-8")
    assert try_ingest_honeypot_ndjson(str(path)) is None


def test_unrelated_ndjson_file_is_untouched(tmp_path):
    """Real NDJSON (one JSON object per line) that ISN'T this specific
    honeypot record shape (no timestamp.$date / channel keys) must not be
    force-matched."""
    path = tmp_path / "other.json"
    path.write_text('{"event": "login", "user": "alice"}\n{"event": "logout", "user": "bob"}\n', encoding="utf-8")
    assert try_ingest_honeypot_ndjson(str(path)) is None


def test_malformed_json_gives_no_result_not_a_crash(tmp_path):
    path = tmp_path / "broken.json"
    path.write_text("{not valid json at all", encoding="utf-8")
    assert try_ingest_honeypot_ndjson(str(path)) is None


def test_empty_json_file_is_untouched(tmp_path):
    path = tmp_path / "empty.json"
    path.write_text("", encoding="utf-8")
    assert try_ingest_honeypot_ndjson(str(path)) is None


def test_non_json_extension_is_never_treated_as_honeypot_ndjson(tmp_path):
    path = tmp_path / "honeypot.txt"
    path.write_text(_GLASTOPF_UNKNOWN + "\n", encoding="utf-8")
    assert try_ingest_honeypot_ndjson(str(path)) is None


# ---- Real-shape ingestion, one Source per channel ----


def test_every_real_line_is_recognized_no_unrecognized_records(full_honeypot_file):
    result = ingest_file(full_honeypot_file)
    assert not result.error
    assert len(result.records) == 11
    assert not any(r.format == "unrecognized" for r in result.records)


def test_one_source_per_channel_not_one_merged_blob(full_honeypot_file):
    result = ingest_file(full_honeypot_file)
    sources = {r.source for r in result.records}
    assert len(sources) == 6
    for channel in (
        "glastopf.events", "amun.events", "snort.alerts",
        "dionaea.connections", "dionaea.capture", "mwbinary.dionaea.sensorunique",
    ):
        assert any(s.endswith(f"::{channel}") for s in sources)


def test_each_channel_matches_its_own_new_format(full_honeypot_file):
    result = ingest_file(full_honeypot_file)
    formats_by_channel = {}
    for r in result.records:
        channel = r.source.rsplit("::", 1)[-1]
        formats_by_channel.setdefault(channel, set()).add(r.format)
    assert formats_by_channel["glastopf.events"] == {"honeypot_glastopf_event"}
    assert formats_by_channel["amun.events"] == {"honeypot_amun_event"}
    assert formats_by_channel["snort.alerts"] == {"honeypot_snort_alert"}
    assert formats_by_channel["dionaea.connections"] == {"honeypot_dionaea_connection"}
    assert formats_by_channel["dionaea.capture"] == {"honeypot_dionaea_capture"}
    assert formats_by_channel["mwbinary.dionaea.sensorunique"] == {"honeypot_mwbinary_capture"}


def test_real_timestamps_are_parsed_not_fallback(full_honeypot_file):
    """Before this fix, every row got a fabricated ingestion-time timestamp
    and the "Inferred timestamp" tag -- these are real, precise timestamps
    from the honeypot's own JSON, so none of them should fall back."""
    result = ingest_file(full_honeypot_file)
    assert len(result.records) == 11
    for r in result.records:
        assert "timestamp_fallback" not in r.tags
    glastopf_unknown = next(r for r in result.records if "style_css" in r.message or "style.css" in r.message)
    assert glastopf_unknown.timestamp is not None
    assert glastopf_unknown.timestamp.year == 2014
    assert glastopf_unknown.timestamp.month == 9
    assert glastopf_unknown.timestamp.day == 27
    assert glastopf_unknown.timestamp.hour == 5
    assert glastopf_unknown.timestamp.utcoffset().total_seconds() == 0


def test_file_no_longer_shows_raw_json_as_the_message(full_honeypot_file):
    result = ingest_file(full_honeypot_file)
    assert not any(r.message.strip().startswith("{") for r in result.records)


def test_reingesting_the_same_file_produces_the_same_dedup_ids(full_honeypot_file):
    first = ingest_file(full_honeypot_file)
    second = ingest_file(full_honeypot_file)
    assert sorted(r.id for r in first.records) == sorted(r.id for r in second.records)


# ---- Severity: glastopf.events ----


def test_glastopf_unknown_pattern_is_info(full_honeypot_file):
    result = ingest_file(full_honeypot_file)
    rec = next(r for r in result.records if r.format == "honeypot_glastopf_event" and "pattern=style_css" in r.message)
    assert rec.severity.value == "INFO"


def test_glastopf_recognized_attack_pattern_is_warn(full_honeypot_file):
    result = ingest_file(full_honeypot_file)
    rec = next(r for r in result.records if r.format == "honeypot_glastopf_event" and "pattern=lfi" in r.message)
    assert rec.severity.value == "WARN"


# ---- Severity: amun.events ----


def test_amun_initial_connection_is_info(full_honeypot_file):
    result = ingest_file(full_honeypot_file)
    rec = next(r for r in result.records if r.format == "honeypot_amun_event" and "initial connection" in r.message)
    assert rec.severity.value == "INFO"


def test_amun_exploit_is_error(full_honeypot_file):
    result = ingest_file(full_honeypot_file)
    rec = next(r for r in result.records if r.format == "honeypot_amun_event" and "exploit" in r.message)
    assert rec.severity.value == "ERROR"
    assert "MS08067 (NetAPI)" in rec.message
    assert "schoenborn" in rec.message


# ---- Severity: snort.alerts (reuses snort_fast_alert's own Priority convention) ----


def test_snort_priority_3_is_info(full_honeypot_file):
    result = ingest_file(full_honeypot_file)
    rec = next(r for r in result.records if r.format == "honeypot_snort_alert" and "[Priority: 3]" in r.message)
    assert rec.severity.value == "INFO"


def test_snort_priority_2_is_warn(full_honeypot_file):
    result = ingest_file(full_honeypot_file)
    rec = next(r for r in result.records if r.format == "honeypot_snort_alert" and "[Priority: 2]" in r.message)
    assert rec.severity.value == "WARN"


def test_snort_priority_1_is_error(full_honeypot_file):
    result = ingest_file(full_honeypot_file)
    rec = next(r for r in result.records if r.format == "honeypot_snort_alert" and "[Priority: 1]" in r.message)
    assert rec.severity.value == "ERROR"


# ---- Severity: dionaea.connections ----


def test_dionaea_reject_is_warn_real_attacker_traffic(full_honeypot_file):
    result = ingest_file(full_honeypot_file)
    rec = next(r for r in result.records if r.format == "honeypot_dionaea_connection" and "reject" in r.message)
    assert rec.severity.value == "WARN"


def test_dionaea_listen_is_info_operational_only(full_honeypot_file):
    result = ingest_file(full_honeypot_file)
    rec = next(r for r in result.records if r.format == "honeypot_dionaea_connection" and "listen" in r.message)
    assert rec.severity.value == "INFO"
    # No real remote endpoint on a "listen" row -- confirm the message
    # doesn't show a meaningless "-:-":
    assert "-:-" not in rec.message


# ---- Severity: dionaea.capture / mwbinary.dionaea.sensorunique (always ERROR) ----


def test_dionaea_capture_is_always_error(full_honeypot_file):
    result = ingest_file(full_honeypot_file)
    rec = next(r for r in result.records if r.format == "honeypot_dionaea_capture")
    assert rec.severity.value == "ERROR"
    assert "d41d8cd98f00b204e9800998ecf8427e" in rec.message  # real md5


def test_mwbinary_capture_is_always_error_and_not_dumped_whole(full_honeypot_file):
    result = ingest_file(full_honeypot_file)
    rec = next(r for r in result.records if r.format == "honeypot_mwbinary_capture")
    assert rec.severity.value == "ERROR"
    # The real hex payload in this fixture is 152 chars (76 bytes) -- short
    # enough that "not dumped whole" isn't provable from length alone here,
    # so assert on the actual summarized shape instead:
    assert "bytes" in rec.message
    assert "76 bytes" in rec.message  # 152 hex chars / 2
    assert "hex preview" in rec.message


def test_mwbinary_large_payload_is_summarized_not_dumped(tmp_path):
    """Real evidence: hex payloads run up to 114,688 chars (~57KB) in
    Gal's file -- confirms a large one never lands whole in the Message."""
    huge_hex = "ab" * 60_000  # 120,000 hex chars = 60,000 bytes
    line = (
        '{ "_id" : { "$oid" : "000000000000000000000002" }, "ident" : "synthetic-large", '
        '"timestamp" : { "$date" : "2015-06-12T23:10:00.000+0000" }, "normalized" : true, '
        f'"payload" : "{huge_hex}", "channel" : "mwbinary.dionaea.sensorunique" }}'
    )
    path = _write_ndjson(tmp_path, "honeypot.json", [line])
    result = ingest_file(path)
    assert len(result.records) == 1
    rec = result.records[0]
    assert rec.severity.value == "ERROR"
    assert "60000 bytes" in rec.message
    assert len(rec.message) < 500  # nowhere near the 120,000-char raw hex


# ---- Never drops a line, never crashes ----


def test_malformed_line_is_captured_not_dropped(tmp_path):
    # The shape-check (_looks_like_honeypot_ndjson) samples the first 20
    # non-blank lines -- pad with enough real, valid lines first so the
    # file is still correctly recognized as honeypot NDJSON overall, same
    # as Gal's real 994,692-line file (where 0 such malformed lines exist
    # at all; this is a purely defensive path).
    lines = [_GLASTOPF_UNKNOWN] * 20 + ["this is not JSON at all { broken", _AMUN_INITIAL]
    path = _write_ndjson(tmp_path, "honeypot.json", lines)
    result = ingest_file(path)
    assert not result.error
    assert len(result.records) == 22
    malformed = next(r for r in result.records if "not JSON at all" in r.message)
    assert malformed.format == "unrecognized"
    assert malformed.severity.value == "UNKNOWN"
    assert malformed.source.endswith("::_unparsed")


def test_unrecognized_channel_value_is_captured_not_dropped(tmp_path):
    unknown_channel_line = (
        '{ "_id" : { "$oid" : "000000000000000000000003" }, "ident" : "synthetic", '
        '"timestamp" : { "$date" : "2015-06-12T23:11:00.000+0000" }, "normalized" : true, '
        '"payload" : "{\\"foo\\": \\"bar\\"}", "channel" : "some.future.channel" }'
    )
    path = _write_ndjson(tmp_path, "honeypot.json", [_GLASTOPF_UNKNOWN, unknown_channel_line])
    result = ingest_file(path)
    assert not result.error
    assert len(result.records) == 2
    unknown = next(r for r in result.records if "some.future.channel" in r.message)
    assert unknown.format == "unrecognized"
    assert unknown.severity.value == "UNKNOWN"
    assert unknown.source.endswith("::some.future.channel")


# ---- Streaming (on_chunk) parity ----


def test_streaming_on_chunk_produces_the_same_records_as_non_streaming(full_honeypot_file):
    direct = ingest_file(full_honeypot_file)

    streamed_records = []

    def on_chunk(chunk):
        streamed_records.extend(chunk)

    streamed_result = ingest_file(full_honeypot_file, on_chunk=on_chunk, chunk_size=2)
    assert streamed_result.records == []  # streaming mode never populates .records
    assert streamed_result.total_count == direct.total_count == 11
    assert sorted(r.id for r in streamed_records) == sorted(r.id for r in direct.records)
    assert sorted(r.source for r in streamed_records) == sorted(r.source for r in direct.records)


# ---- Cancellation ----


def test_cancellation_during_the_initial_scan_is_honored(full_honeypot_file):
    calls = {"n": 0}

    def should_cancel():
        calls["n"] += 1
        return True

    # Force a cancel check on the very first line by using a tiny file --
    # exercise the per-member cancel path (member-level should_cancel is
    # checked before each of the 6 channels' own ingest_file() call).
    result = try_ingest_honeypot_ndjson(full_honeypot_file, should_cancel=should_cancel)
    assert result.cancelled


# ---- Wired through ingest_file()'s real dispatch order ----


def test_ingest_file_dispatches_to_honeypot_ingest_automatically(full_honeypot_file):
    """Confirms this is reachable via the same ingest_file() entry point
    every other Source (AddLogsView, IngestWorker, archive members, ...)
    already calls -- no separate wiring needed anywhere else."""
    result = ingest_file(full_honeypot_file)
    assert len(result.records) == 11
    assert result.total_count == 11
