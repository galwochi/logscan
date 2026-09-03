"""Tests for Snort/Suricata IDS "fast alert" log support (US-56), opened
2026-08-25 per Gal (uploaded maccdc2012_fast_alert.7z with "Please open
US to add support to this kind of logs lines" -- confirmed by follow-up
"the new US is about pcap logs files and messages" that this is about
the alert content, not real binary pcap capture data).

Real data: extracted the complete uploaded 7z archive (py7zr) -- 17
member files, one genuinely empty, 2,750,422 total real lines. A
standalone Python match-rate check against the full extracted content
confirmed 2,750,422/2,750,422 matched by this format's regex before any
test in this file was written -- see parsers.py's own comment above
snort_fast_alert's LOG_FORMATS entry for the full evidence writeup
(Priority distribution, protocol distribution, the year-less timestamp
gap).

Real lines used below (verbatim, with their real file/line number for
citation -- NOT reconstructed/typed by hand):
  alert.fast.maccdc2012_00000.pcap:1    Priority: 1, {TCP}        -> ERROR
  alert.fast.maccdc2012_00000.pcap:688  Priority: 2, {UDP}        -> WARN
  alert.fast.maccdc2012_00000.pcap:8    Priority: 3, {ICMP}       -> INFO
  alert.fast.maccdc2012_00000.pcap:9709 Priority: 2, {IPV6-ICMP}  (:: source)
  alert.fast.maccdc2012_00007.pcap:44335 Priority: 2, {IGMP}
  alert.fast.maccdc2012_00003.pcap:10   Priority: 3, {UDP}, real IPv6
                                         link-local endpoints with
                                         embedded colons

Run with: python -m pytest tests/test_snort_fast_alert_log_format.py -v
"""

from __future__ import annotations

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

_PRIORITY_1_TCP = (
    "03/16-07:30:00.000000  [**] [1:2009358:5] ET SCAN Nmap Scripting "
    "Engine User-Agent Detected (Nmap Scripting Engine) [**] "
    "[Classification: Web Application Attack] [Priority: 1] {TCP} "
    "192.168.202.79:50465 -> 192.168.229.251:80"
)
_PRIORITY_2_UDP = (
    "03/16-07:30:05.960000  [**] [1:2101411:12] GPL SNMP public access "
    "udp [**] [Classification: Attempted Information Leak] "
    "[Priority: 2] {UDP} 192.168.202.89:58332 -> 10.20.250.49:161"
)
_PRIORITY_3_ICMP = (
    "03/16-07:30:00.060000  [**] [1:402:7] ICMP Destination Unreachable "
    "Port Unreachable [**] [Classification: Misc activity] "
    "[Priority: 3] {ICMP} 192.168.27.25 -> 192.168.202.100"
)
_PRIORITY_2_IPV6_ICMP = (
    "03/16-07:31:58.510000  [**] [1:527:8] BAD-TRAFFIC same SRC/DST "
    "[**] [Classification: Potentially Bad Traffic] [Priority: 2] "
    "{IPV6-ICMP} :: -> ff02::1:ff8e:385a"
)
_PRIORITY_2_IGMP = (
    "03/16-11:24:28.380000  [**] [1:527:8] BAD-TRAFFIC same SRC/DST "
    "[**] [Classification: Potentially Bad Traffic] [Priority: 2] "
    "{IGMP} 0.0.0.0 -> 224.0.0.22"
)
_PRIORITY_3_UDP_IPV6_LINK_LOCAL = (
    "03/16-09:29:33.670000  [**] [1:1917:6] SCAN UPnP service discover "
    "attempt [**] [Classification: Detection of a Network Scan] "
    "[Priority: 3] {UDP} fe80::4c3a:e571:4cfc:b70c:55060 -> "
    "ff02::c:1900"
)

_REAL_LOG_TEXT = "\n".join([
    _PRIORITY_1_TCP,
    _PRIORITY_2_UDP,
    _PRIORITY_3_ICMP,
    _PRIORITY_2_IPV6_ICMP,
    _PRIORITY_2_IGMP,
    _PRIORITY_3_UDP_IPV6_LINK_LOCAL,
]) + "\n"


@pytest.fixture
def snort_log_file(tmp_path):
    path = tmp_path / "alert.fast.maccdc2012_00000.pcap"
    path.write_text(_REAL_LOG_TEXT, encoding="utf-8")
    return str(path)


def test_no_record_is_dropped(snort_log_file):
    result = ingest_file(snort_log_file)
    assert not result.error
    assert len(result.records) == len(_REAL_LOG_TEXT.splitlines())


def test_all_real_lines_recognized_as_snort_fast_alert(snort_log_file):
    result = ingest_file(snort_log_file)
    assert all(r.format == "snort_fast_alert" for r in result.records)
    assert not any(r.format == "unrecognized" for r in result.records)


def test_priority_1_gets_severity_error(snort_log_file):
    result = ingest_file(snort_log_file)
    row = next(r for r in result.records if "Nmap Scripting Engine" in r.message)
    assert row.severity.value == "ERROR"


def test_priority_2_gets_severity_warn(snort_log_file):
    result = ingest_file(snort_log_file)
    row = next(r for r in result.records if "SNMP public access udp" in r.message)
    assert row.severity.value == "WARN"


def test_priority_3_gets_severity_info(snort_log_file):
    result = ingest_file(snort_log_file)
    row = next(
        r for r in result.records
        if "ICMP Destination Unreachable Port Unreachable" in r.message
    )
    assert row.severity.value == "INFO"


def test_ipv6_icmp_protocol_recognized_distinct_from_icmp(snort_log_file):
    # Real evidence: {IPV6-ICMP} is a genuinely distinct protocol tag
    # from plain {ICMP} in the real uploaded data (2,282 real lines),
    # not folded together -- this line's own Priority: 2 still resolves
    # correctly regardless of which protocol tag is on the line.
    result = ingest_file(snort_log_file)
    row = next(r for r in result.records if "BAD-TRAFFIC same SRC/DST" in r.message
               and r.raw_line.count("::") >= 1)
    assert row.format == "snort_fast_alert"
    assert row.severity.value == "WARN"


def test_igmp_protocol_recognized(snort_log_file):
    result = ingest_file(snort_log_file)
    row = next(
        r for r in result.records
        if "{IGMP}" in r.raw_line
    )
    assert row.format == "snort_fast_alert"
    assert row.severity.value == "WARN"


def test_ipv6_link_local_endpoints_with_embedded_colons_do_not_break_parsing(snort_log_file):
    # Real evidence: some UDP lines in the actual uploaded file carry
    # IPv6 link-local addresses with embedded colons on both sides of
    # the "->" -- confirms the endpoints group captures the whole real
    # trailing text without misinterpreting one of the address's own
    # colons as a port separator.
    result = ingest_file(snort_log_file)
    row = next(r for r in result.records if "SCAN UPnP service discover attempt" in r.message)
    assert row.format == "snort_fast_alert"
    assert row.severity.value == "INFO"


def test_timestamp_has_no_year_and_falls_back_to_ingestion_time(snort_log_file):
    # Real evidence: this format's timestamp text (MM/DD-HH:MM:SS.ffffff)
    # carries no year at all -- same gap already handled for pfSense/
    # Cisco IOS's own year-less timestamps. Fabricating a year would
    # misrepresent the real date, so this correctly falls through to the
    # existing timestamp_fallback mechanism instead.
    result = ingest_file(snort_log_file)
    row = next(r for r in result.records if "Nmap Scripting Engine" in r.message)
    assert "timestamp_fallback" in row.tags
    assert row.timestamp is not None


def test_message_field_is_the_real_alert_text_plus_a_clean_endpoint_summary(snort_log_file):
    # 2026-08-25 follow-up (per Gal: "split endpoints into src/dst/port
    # fields") -- message is now the real alert text PLUS a correctly
    # split, unambiguous "[PROTO src -> dst]" summary appended, a real
    # behavior change from the original US-56 delivery (which left
    # endpoints out of the Message column entirely). Real evidence: this
    # exact line (alert.fast.maccdc2012_00000.pcap:688).
    result = ingest_file(snort_log_file)
    row = next(r for r in result.records if "SNMP public access udp" in r.message)
    assert row.message == (
        "GPL SNMP public access udp [UDP 192.168.202.89:58332 -> "
        "10.20.250.49:161]"
    )


def test_tcp_udp_endpoints_split_into_real_numeric_ports(snort_log_file):
    # TCP/UDP always carry a real port on both sides -- verified against
    # all 2,750,422 real lines in the complete uploaded file (every
    # TCP/UDP port came back purely numeric via rsplit-on-last-colon).
    result = ingest_file(snort_log_file)
    row = next(r for r in result.records if "Nmap Scripting Engine" in r.message)
    assert row.message.endswith(
        "[TCP 192.168.202.79:50465 -> 192.168.229.251:80]"
    )


def test_icmp_endpoints_have_no_port_appended(snort_log_file):
    # ICMP has no port concept at all -- the endpoint summary must show
    # bare addresses, never a fabricated ":None" or empty port.
    result = ingest_file(snort_log_file)
    row = next(
        r for r in result.records
        if "ICMP Destination Unreachable Port Unreachable" in r.message
    )
    assert row.message.endswith("[ICMP 192.168.27.25 -> 192.168.202.100]")
    assert "None" not in row.message


def test_igmp_endpoints_have_no_port_appended(snort_log_file):
    result = ingest_file(snort_log_file)
    row = next(r for r in result.records if "{IGMP}" in r.raw_line)
    assert row.message.endswith("[IGMP 0.0.0.0 -> 224.0.0.22]")


def test_ipv6_icmp_endpoints_with_embedded_colons_have_no_port_appended(snort_log_file):
    # Real evidence: the {IPV6-ICMP} sample line's addresses (":: " and
    # "ff02::1:ff8e:385a") are IPv6 addresses whose own colons must NOT
    # be misread as a port separator -- confirmed correct because ICMP-
    # family protocols never get the rsplit-on-last-colon treatment at
    # all, regardless of how many colons the address itself contains.
    result = ingest_file(snort_log_file)
    row = next(r for r in result.records if "{IPV6-ICMP}" in r.raw_line)
    assert row.message.endswith("[IPV6-ICMP :: -> ff02::1:ff8e:385a]")


def test_udp_ipv6_link_local_endpoints_split_the_real_trailing_port_correctly(snort_log_file):
    # Real evidence, the exact ambiguous case this design decision exists
    # for: "fe80::4c3a:e571:4cfc:b70c:55060" is syntactically a complete,
    # valid IPv6 address on its own (the trailing "55060" could be read
    # as either a final hextet or a port) -- but this line's real
    # protocol is UDP, so the real Snort convention is that the text
    # after the LAST colon is genuinely the port (55060, SSDP's
    # ephemeral client port for this session; the destination's port
    # 1900 is well-known SSDP/UPnP, matching the real alert message
    # "SCAN UPnP service discover attempt"). Verified this exact
    # last-colon-is-the-port rule against the complete real file with 0
    # failures before relying on it here.
    result = ingest_file(snort_log_file)
    row = next(r for r in result.records if "SCAN UPnP service discover attempt" in r.message)
    assert row.message.endswith(
        "[UDP fe80::4c3a:e571:4cfc:b70c:55060 -> ff02::c:1900]"
    )


def test_unrecognized_priority_value_stays_honestly_unknown():
    # Defensive: no malformed/out-of-range Priority value was observed
    # anywhere in the real 2,750,422-line file, but the fallback logic
    # should not guess if one ever appeared.
    line = (
        "03/16-07:30:00.000000  [**] [1:1:1] some rule fired [**] "
        "[Classification: Misc activity] [Priority: 9] {TCP} "
        "10.0.0.1:1 -> 10.0.0.2:2\n"
    )
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "alert.fast.synthetic.pcap"
        path.write_text(line, encoding="utf-8")
        result = ingest_file(str(path))

    assert not result.error
    assert len(result.records) == 1
    assert result.records[0].format == "snort_fast_alert"
    assert result.records[0].severity.value == "UNKNOWN"
