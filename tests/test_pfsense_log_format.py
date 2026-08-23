"""Tests for pfSense syslog log support (US-25, opened 2026-08-18 per Gal:
"please add USs to add support in pfsense logs").

Real data, not a guess from a screenshot: Gal uploaded
complex_network_logs.txt, a multi-vendor sample file bundling real lines
from 5 different network-vendor log formats under labeled "=== ... ==="
section headers (Fortinet, Palo Alto, Cisco ASA, Cisco IOS, pfSense).
This US is scoped to the pfSense section only -- the other 4 sections are
intentionally left unmatched (`format="unrecognized"`) here, per Gal's
explicit "please add USs to add support in pfsense logs" request.

The 3 real pfSense lines in the file, one of each sub-shape, share one
BSD-syslog (RFC 3164) envelope with no year/timezone:
    Jun  8 14:45:00 127.0.0.1 filterlog: 5,,0,pfsense,wan,match,block,in,4,0x0,,64,12345,0,DF,6,tcp,40,192.0.2.50,198.51.100.10,45124,22,0,S
    Jun  8 14:46:10 127.0.0.1 openvpn[1234]: user 'vpnuser' authentication failed from IP 203.0.113.88:41122
    Jun  8 14:47:05 127.0.0.1 dhcpd: DHCPREQUEST for 192.168.1.105 from 00:11:22:33:44:55 via lan

CAVEAT, same class as HPC.log's original pasted-sample fix: this is only
3 real sample lines inside a file that reads as curated multi-vendor
test/demo data, not a raw production pfSense syslog capture -- flagged to
re-verify against a real, complete pfSense log file once available.

Run with: python -m pytest tests/ -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

# Real content, verbatim, from Gal's complex_network_logs.txt upload --
# the full "=== pfSense Log Samples ===" section plus its immediately
# preceding section header/blank line, exactly as it appears in the file.
_REAL_LOG_TEXT = """\
=== Cisco IOS Log Samples ===
*Jun  8 14:42:15.990: %SEC_LOGIN-5-LOGIN_SUCCESS: Login Success [user: netadmin] [Source: 10.0.0.50] [port: vty0] at 14:42:15 UTC Mon Jun 8 2026

=== pfSense Log Samples ===
Jun  8 14:45:00 127.0.0.1 filterlog: 5,,0,pfsense,wan,match,block,in,4,0x0,,64,12345,0,DF,6,tcp,40,192.0.2.50,198.51.100.10,45124,22,0,S
Jun  8 14:46:10 127.0.0.1 openvpn[1234]: user 'vpnuser' authentication failed from IP 203.0.113.88:41122
Jun  8 14:47:05 127.0.0.1 dhcpd: DHCPREQUEST for 192.168.1.105 from 00:11:22:33:44:55 via lan
"""


@pytest.fixture
def pfsense_log_file(tmp_path):
    path = tmp_path / "complex_network_logs.txt"
    path.write_text(_REAL_LOG_TEXT, encoding="utf-8")
    return str(path)


def test_filterlog_line_is_recognized(pfsense_log_file):
    result = ingest_file(pfsense_log_file)
    assert not result.error
    records = [r for r in result.records if r.format == "pfsense_filterlog"]
    assert len(records) == 1
    assert records[0].message == (
        "5,,0,pfsense,wan,match,block,in,4,0x0,,64,12345,0,DF,6,tcp,40,"
        "192.0.2.50,198.51.100.10,45124,22,0,S"
    )


def test_filterlog_block_action_gets_severity_warn(pfsense_log_file):
    # Real sample line's action field (7th comma-separated value,
    # 0-indexed 6) is "block" -- a firewall actively stopping real
    # traffic, worth a human's attention.
    result = ingest_file(pfsense_log_file)
    record = next(r for r in result.records if r.format == "pfsense_filterlog")
    assert record.severity.value == "WARN"


def test_openvpn_line_is_recognized_with_pid_and_free_text_message(pfsense_log_file):
    result = ingest_file(pfsense_log_file)
    records = [r for r in result.records if r.format == "pfsense_openvpn"]
    assert len(records) == 1
    assert records[0].message == (
        "user 'vpnuser' authentication failed from IP 203.0.113.88:41122"
    )


def test_openvpn_message_is_free_text_so_severity_stays_unknown(pfsense_log_file):
    # Per this project's established "don't guess severity from
    # free-text content" convention -- an honest UNKNOWN, not a silent
    # guess, since openvpn's message carries no real enum signal.
    result = ingest_file(pfsense_log_file)
    record = next(r for r in result.records if r.format == "pfsense_openvpn")
    assert record.severity.value == "UNKNOWN"


def test_dhcpd_line_is_recognized(pfsense_log_file):
    result = ingest_file(pfsense_log_file)
    records = [r for r in result.records if r.format == "pfsense_dhcpd"]
    assert len(records) == 1
    assert records[0].message == (
        "DHCPREQUEST for 192.168.1.105 from 00:11:22:33:44:55 via lan"
    )


def test_dhcpd_request_message_gets_severity_info(pfsense_log_file):
    # UPDATED 2026-08-20 (per Gal: "Please fix the unknow severity"):
    # DHCPREQUEST is a routine, healthy DHCP lifecycle message (the real
    # evidenced sample line), not an error -- INFO, no longer UNKNOWN.
    # See normalizer.py's pfsense_dhcpd fallback for why this is a safe,
    # mechanically-extractable enum fix rather than a free-text guess.
    result = ingest_file(pfsense_log_file)
    record = next(r for r in result.records if r.format == "pfsense_dhcpd")
    assert record.severity.value == "INFO"


def test_pfsense_records_have_no_year_so_timestamp_falls_back_to_ingestion_time(pfsense_log_file):
    # Deliberate design decision (see parsers.py's own comment): BSD
    # syslog (RFC 3164) carries no year at all, so this format
    # intentionally does NOT fabricate one -- these records correctly
    # fall through to the existing, already-proven "timestamp didn't
    # parse -> use ingestion time" path, tagged accordingly.
    result = ingest_file(pfsense_log_file)
    pfsense_records = [r for r in result.records if r.format.startswith("pfsense_")]
    assert len(pfsense_records) == 3
    assert all("timestamp_fallback" in r.tags for r in pfsense_records)


def test_surrounding_cisco_ios_line_is_still_unrecognized_not_touched_by_this_fix(pfsense_log_file):
    # This US (US-25) is scoped to pfSense only -- at the time this test
    # was written, Cisco IOS (and Fortinet/Palo Alto/Cisco ASA, not
    # included in this excerpt) were real, separate, currently-
    # unsupported formats of their own, intentionally out of scope here
    # per Gal's explicit pfSense-only request.
    #
    # UPDATED 2026-08-19 (US-31): Cisco IOS syslog support was since
    # built and delivered (see test_cisco_ios_log_format.py) -- this
    # exact line is now correctly recognized as cisco_ios_syslog rather
    # than staying unrecognized. That's the intended, correct outcome of
    # US-31, not a regression in this US-25 fix -- pfSense's own 3
    # records (see the timestamp_fallback test above) are unaffected
    # either way. Kept as a cross-format non-interference check,
    # assertion updated to match current, correct behavior rather than
    # left asserting a since-fixed gap as if it were still open.
    result = ingest_file(pfsense_log_file)
    # "SEC_LOGIN-5-LOGIN_SUCCESS" is now parsed OUT of the message (split
    # into cisco_ios_syslog's own facility/severity_digit/mnemonic
    # groups), so this checks the real raw line rather than the message
    # text.
    cisco_ios_records = [
        r for r in result.records
        if r.format == "cisco_ios_syslog" and "SEC_LOGIN-5-LOGIN_SUCCESS" in r.raw_line
    ]
    assert len(cisco_ios_records) == 1
    still_unrecognized = [
        r for r in result.records
        if r.format == "unrecognized" and "SEC_LOGIN-5-LOGIN_SUCCESS" in r.raw_line
    ]
    assert len(still_unrecognized) == 0


def test_no_record_is_dropped(pfsense_log_file):
    # Every line becomes part of some record -- including the blank
    # separator line between sections, which becomes its own empty
    # "unrecognized" record (not stripped/skipped by the pipeline).
    result = ingest_file(pfsense_log_file)
    total_lines = len(_REAL_LOG_TEXT.splitlines())
    accounted_lines = 0
    for r in result.records:
        accounted_lines += 1
        if r.stack_trace:
            accounted_lines += len(r.stack_trace.splitlines())
    assert accounted_lines == total_lines


# ---- Defensive completeness checks below: NOT from Gal's real uploaded
# data (no real "pass"-action filterlog line or malformed-CSV line has
# been seen yet) -- these exercise the documented action->severity
# mapping logic directly, the same way test_redaction.py's true-positive
# checks complement its real-bug-line tests, so the "pass"/malformed
# branches of the mapping aren't silently untested until real evidence
# for them turns up. ----

def _filterlog_line(action: str) -> str:
    return f"Jun  8 14:45:00 127.0.0.1 filterlog: 5,,0,pfsense,wan,match,{action},in,4,0x0,,64,12345,0,DF,6,tcp,40,192.0.2.50,198.51.100.10,45124,22,0,S\n"


def test_filterlog_pass_action_gets_severity_info(tmp_path):
    path = tmp_path / "synthetic_filterlog.log"
    path.write_text(_filterlog_line("pass"), encoding="utf-8")
    result = ingest_file(str(path))
    record = result.records[0]
    assert record.format == "pfsense_filterlog"
    assert record.severity.value == "INFO"


def test_filterlog_reject_action_gets_severity_warn(tmp_path):
    path = tmp_path / "synthetic_filterlog.log"
    path.write_text(_filterlog_line("reject"), encoding="utf-8")
    result = ingest_file(str(path))
    record = result.records[0]
    assert record.format == "pfsense_filterlog"
    assert record.severity.value == "WARN"


def test_filterlog_unexpected_action_value_stays_honestly_unknown(tmp_path):
    path = tmp_path / "synthetic_filterlog.log"
    path.write_text(_filterlog_line("something-unexpected"), encoding="utf-8")
    result = ingest_file(str(path))
    record = result.records[0]
    assert record.format == "pfsense_filterlog"
    assert record.severity.value == "UNKNOWN"


def test_filterlog_short_malformed_csv_does_not_crash(tmp_path):
    # Fewer than 7 comma-separated fields -- the action-field lookup must
    # defensively fall back to UNKNOWN, never raise an IndexError.
    path = tmp_path / "synthetic_filterlog.log"
    path.write_text("Jun  8 14:45:00 127.0.0.1 filterlog: 5,,0\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    record = result.records[0]
    assert record.format == "pfsense_filterlog"
    assert record.severity.value == "UNKNOWN"


# ---- pfsense_dhcpd's RFC 2131 message-type mapping, added 2026-08-20 per
# Gal's "Please fix the unknow severity" report. DHCPREQUEST above is the
# one real-evidence case; the rest below are documented-from-the-RFC but
# NOT yet evidenced against a real captured pfSense line -- same
# "documented but not-yet-evidenced" labeling convention as this
# codebase's Cisco severity-digit and FortiOS "emergency"-alias tests. ----

def _dhcpd_line(message: str) -> str:
    return f"Jun  8 14:47:05 127.0.0.1 dhcpd: {message}\n"


def test_dhcpd_nak_message_gets_severity_warn_documented_not_yet_evidenced(tmp_path):
    path = tmp_path / "synthetic_dhcpd.log"
    path.write_text(_dhcpd_line("DHCPNAK to 192.168.1.105 from 00:11:22:33:44:55 via lan"), encoding="utf-8")
    result = ingest_file(str(path))
    record = result.records[0]
    assert record.format == "pfsense_dhcpd"
    assert record.severity.value == "WARN"


def test_dhcpd_decline_message_gets_severity_warn_documented_not_yet_evidenced(tmp_path):
    path = tmp_path / "synthetic_dhcpd.log"
    path.write_text(_dhcpd_line("DHCPDECLINE of 192.168.1.105 from 00:11:22:33:44:55 via lan"), encoding="utf-8")
    result = ingest_file(str(path))
    record = result.records[0]
    assert record.format == "pfsense_dhcpd"
    assert record.severity.value == "WARN"


def test_dhcpd_other_lifecycle_message_types_get_severity_info_documented_not_yet_evidenced(tmp_path):
    for message_type in ("DHCPDISCOVER", "DHCPOFFER", "DHCPACK", "DHCPRELEASE", "DHCPINFORM"):
        path = tmp_path / "synthetic_dhcpd.log"
        path.write_text(_dhcpd_line(f"{message_type} for 192.168.1.105 from 00:11:22:33:44:55 via lan"), encoding="utf-8")
        result = ingest_file(str(path))
        record = result.records[0]
        assert record.format == "pfsense_dhcpd"
        assert record.severity.value == "INFO", f"{message_type} should map to INFO"


def test_dhcpd_unrecognized_message_type_stays_honestly_unknown(tmp_path):
    # Defensive: a first token that isn't a real DHCP message type must
    # never be guessed at.
    path = tmp_path / "synthetic_dhcpd.log"
    path.write_text(_dhcpd_line("some-unexpected-log-line format nobody has seen"), encoding="utf-8")
    result = ingest_file(str(path))
    record = result.records[0]
    assert record.format == "pfsense_dhcpd"
    assert record.severity.value == "UNKNOWN"


def test_dhcpd_empty_message_does_not_crash(tmp_path):
    path = tmp_path / "synthetic_dhcpd.log"
    path.write_text("Jun  8 14:47:05 127.0.0.1 dhcpd: \n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    record = result.records[0]
    assert record.format == "pfsense_dhcpd"
    assert record.severity.value == "UNKNOWN"
