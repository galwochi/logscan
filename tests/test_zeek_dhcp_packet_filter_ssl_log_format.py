"""Tests for zeek_dhcp_data_row / zeek_packet_filter_data_row /
zeek_ssl_data_row (US-68, added 2026-08-30), plus the dhcp/weird.log
false-positive-collision fix and the Zeek meta-line declutter tag, both
part of the same story.

Gal: "Please open another US to check the parsing of several logs
format all severities are parsed as unknown, need to check if we can
parse them more precisely" -- alongside a Log Explorer screenshot
(v4.9.101) showing UNKNOWN-severity, visibly-garbled rows from
weird.log/packet_filter.log/notice.log, then a real, complete small
Zeek/Bro capture bundle (conn.log/dhcp.log/dns.log/dns.log.gz/
files.log/http.log/loaded_scripts.log/packet_filter.log/ssl.log/
weird.log) as "example for logs that parsed as unknown."

Real lines below are excerpted verbatim from that uploaded bundle.

Run with: python -m pytest tests/test_zeek_dhcp_packet_filter_ssl_log_format.py -v
"""
from logscan_desktop_app.ingest_pipeline import ingest_file

# dhcp.log's real #fields/#types header, plus both real data rows.
_DHCP_LOG = (
    "#separator \\x09\n"
    "#set_separator\t,\n"
    "#empty_field\t(empty)\n"
    "#unset_field\t-\n"
    "#path\tdhcp\n"
    "#open\t2014-04-03-10-13-08\n"
    "#fields\tts\tuid\tid.orig_h\tid.orig_p\tid.resp_h\tid.resp_p\tmac\tassigned_ip\tlease_time\ttrans_id\n"
    "#types\ttime\tstring\taddr\tport\taddr\tport\tstring\taddr\tinterval\tcount\n"
    "1328740458.622614\tC8cJvbNHFBg3SEIcl\t192.168.106.10\t68\t192.168.106.1\t67\t00:20:18:eb:ca:6a\t192.168.106.10\t4.294967e+09\t1213906196\n"
    "1328740461.302807\tC8cJvbNHFBg3SEIcl\t192.168.106.10\t68\t192.168.106.1\t67\t00:20:18:eb:ca:6a\t192.168.106.10\t4.294967e+09\t1979372197\n"
    "#close\t2014-04-03-10-13-08\n"
)

# packet_filter.log's real header + one real data row (success=T).
_PACKET_FILTER_LOG = (
    "#separator \\x09\n"
    "#set_separator\t,\n"
    "#empty_field\t(empty)\n"
    "#unset_field\t-\n"
    "#path\tpacket_filter\n"
    "#open\t2014-04-03-10-13-08\n"
    "#fields\tts\tnode\tfilter\tinit\tsuccess\n"
    "#types\ttime\tstring\tstring\tbool\tbool\n"
    "1396537988.197159\tbro\tip or not ip\tT\tT\n"
    "#close\t2014-04-03-10-13-08\n"
)

# ssl.log's real header + both real data rows (close_notify, then a
# real unrecognized alert code Zeek itself couldn't name).
_SSL_LOG = (
    "#separator \\x09\n"
    "#set_separator\t,\n"
    "#empty_field\t(empty)\n"
    "#unset_field\t-\n"
    "#path\tssl\n"
    "#open\t2014-04-03-10-13-08\n"
    "#fields\tts\tuid\tid.orig_h\tid.orig_p\tid.resp_h\tid.resp_p\tversion\tcipher\tserver_name\tsession_id\tsubject\tissuer_subject\tnot_valid_before\tnot_valid_after\tlast_alert\tclient_subject\tclient_issuer_subject\tcert_hash\tvalidation_status\n"
    "#types\ttime\tstring\taddr\tport\taddr\tport\tstring\tstring\tstring\tstring\tstring\tstring\ttime\ttime\tstring\tstring\tstring\tstring\tstring\n"
    "1328740484.827867\tCfWjIr2GXsTKDs5DZe\t192.168.106.10\t1047\t64.20.38.90\t443\t-\t-\t-\t-\t-\t-\t-\t-\tclose_notify\t-\t-\t-\t-\n"
    "1328740484.827867\tCfWjIr2GXsTKDs5DZe\t192.168.106.10\t1047\t64.20.38.90\t443\t-\t-\t-\t-\t-\t-\t-\t-\tunknown-59807\t-\t-\t-\t-\n"
    "#close\t2014-04-03-10-13-08\n"
)

# weird.log's real header + its one real data row (notice=F) -- used to
# confirm the collision fix doesn't disturb weird.log's own, already-
# shipped (US-63) behavior.
_WEIRD_LOG = (
    "#separator \\x09\n"
    "#set_separator\t,\n"
    "#empty_field\t(empty)\n"
    "#unset_field\t-\n"
    "#path\tweird\n"
    "#open\t2014-04-03-10-13-08\n"
    "#fields\tts\tuid\tid.orig_h\tid.orig_p\tid.resp_h\tid.resp_p\tname\taddl\tnotice\tpeer\n"
    "#types\ttime\tstring\taddr\tport\taddr\tport\tstring\tstring\tbool\tstring\n"
    "1328740471.685889\t-\t-\t-\t-\t-\tunknown_protocol_2\t-\tF\tbro\n"
    "#close\t2014-04-03-10-13-08\n"
)


def _ingest(tmp_path, name, content):
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return ingest_file(str(path))


def test_dhcp_data_rows_match_their_own_format_not_weird(tmp_path):
    # The real bug this story fixes: before it, dhcp.log's 10-field rows
    # silently mis-matched zeek_weird_data_row (also 10 fields).
    result = _ingest(tmp_path, "dhcp.log", _DHCP_LOG)
    data_rows = [r for r in result.records if r.format != "zeek_modbus_meta_line"]
    assert len(data_rows) == 2
    for r in data_rows:
        assert r.format == "zeek_dhcp_data_row"
        assert r.severity.value == "INFO"


def test_dhcp_message_shows_mac_and_assigned_ip(tmp_path):
    result = _ingest(tmp_path, "dhcp.log", _DHCP_LOG)
    data_rows = [r for r in result.records if r.format == "zeek_dhcp_data_row"]
    assert "00:20:18:eb:ca:6a" in data_rows[0].message
    assert "192.168.106.10" in data_rows[0].message


def test_weird_log_still_parses_correctly_after_the_collision_fix(tmp_path):
    # Regression check: anchoring `notice` to [TF] must not break
    # weird.log's own already-shipped (US-63) real sample.
    result = _ingest(tmp_path, "weird.log", _WEIRD_LOG)
    data_rows = [r for r in result.records if r.format == "zeek_weird_data_row"]
    assert len(data_rows) == 1
    assert data_rows[0].severity.value == "INFO"
    assert data_rows[0].message == "unknown_protocol_2"


def test_packet_filter_success_true_gets_info_severity(tmp_path):
    result = _ingest(tmp_path, "packet_filter.log", _PACKET_FILTER_LOG)
    data_rows = [r for r in result.records if r.format == "zeek_packet_filter_data_row"]
    assert len(data_rows) == 1
    assert data_rows[0].severity.value == "INFO"
    assert "ip or not ip" in data_rows[0].message


def test_packet_filter_success_false_gets_error_severity_documented_not_yet_evidenced(tmp_path):
    content = _PACKET_FILTER_LOG.replace(
        "1396537988.197159\tbro\tip or not ip\tT\tT",
        "1396537988.197159\tbro\tip or not ip\tT\tF",
    )
    result = _ingest(tmp_path, "packet_filter.log", content)
    data_rows = [r for r in result.records if r.format == "zeek_packet_filter_data_row"]
    assert data_rows[0].severity.value == "ERROR"


def test_ssl_close_notify_gets_info_severity(tmp_path):
    result = _ingest(tmp_path, "ssl.log", _SSL_LOG)
    data_rows = [r for r in result.records if r.format == "zeek_ssl_data_row"]
    assert len(data_rows) == 2
    assert data_rows[0].severity.value == "INFO"
    assert "close_notify" in data_rows[0].message


def test_ssl_unrecognized_alert_code_gets_warn_severity(tmp_path):
    result = _ingest(tmp_path, "ssl.log", _SSL_LOG)
    data_rows = [r for r in result.records if r.format == "zeek_ssl_data_row"]
    assert data_rows[1].severity.value == "WARN"
    assert "unknown-59807" in data_rows[1].message


def test_zeek_meta_lines_are_tagged_no_native_severity_and_hidden_by_default(tmp_path):
    # US-68's third fix: the 9 real "#"-prefixed structural lines every
    # Zeek log type carries (already matched by zeek_modbus_meta_line
    # since US-27) were never tagged as severity-less metadata, so they
    # cluttered the default "unknown" view for every Zeek source.
    result = _ingest(tmp_path, "dhcp.log", _DHCP_LOG)
    meta_rows = [r for r in result.records if r.format == "zeek_modbus_meta_line"]
    assert len(meta_rows) == 9
    for r in meta_rows:
        assert "no_native_severity" in (r.tags or [])


def test_dhcp_mac_field_disambiguates_even_with_the_unset_marker(tmp_path):
    # Documented-but-not-yet-evidenced case: a real "-" for `mac` (a
    # lease request Zeek observed without ever seeing a grant) should
    # still match this format, not fall through to unrecognized.
    content = _DHCP_LOG.replace(
        "00:20:18:eb:ca:6a\t192.168.106.10\t4.294967e+09\t1213906196",
        "-\t192.168.106.10\t4.294967e+09\t1213906196",
    )
    result = _ingest(tmp_path, "dhcp.log", content)
    data_rows = [r for r in result.records if r.format == "zeek_dhcp_data_row"]
    assert len(data_rows) == 2
