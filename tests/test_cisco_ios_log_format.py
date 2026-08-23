"""Tests for Cisco IOS syslog log support (US-31, opened 2026-08-19 after
Gal approved opening USs for the 4 remaining unsupported vendor formats
spotted in complex_network_logs.txt -- the same file US-25's pfSense and
US-28's Fortinet fixes were built from).

Real data, not a guess: the fourth section of complex_network_logs.txt is
Cisco IOS's own `*<timestamp>: %<FACILITY>-<severity>-<MNEMONIC>:
<message>` syslog shape, 4 real sample lines covering interface/BGP/login
events:
    *Jun  8 14:40:12.450: %LINK-3-UPDOWN: Interface GigabitEthernet0/1, changed state to down
    *Jun  8 14:40:13.451: %LINEPROTO-5-UPDOWN: Line protocol on Interface GigabitEthernet0/1, changed state to down
    *Jun  8 14:41:00.123: %BGP-5-ADJCHANGE: neighbor 192.0.2.1 topology Base Base-instance changed state from Established to Idle - Peer closed connection
    *Jun  8 14:42:15.990: %SEC_LOGIN-5-LOGIN_SUCCESS: Login Success [user: netadmin] [Source: 10.0.0.50] [port: vty0] at 14:42:15 UTC Mon Jun 8 2026

Same real numeric-severity-digit signal as Cisco ASA (US-30), plus a real
(year-less) IOS uptime-style timestamp -- falls back to ingestion time via
the same timestamp_fallback pattern already proven for pfSense (US-25),
rather than fabricating a year that could silently misrepresent the
record's real date.

CAVEAT, same class as US-25/US-28/US-29/US-30's: only 4 real sample lines
from a file that reads as curated multi-vendor demo data, not a raw
production IOS device's real syslog export. Flagged to re-verify against a
real, complete Cisco IOS log file once available.

Run with: python -m pytest tests/ -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

# Real content, verbatim, from Gal's complex_network_logs.txt upload -- the
# full "=== Cisco IOS Log Samples ===" section exactly as it appears.
_REAL_LOG_TEXT = """\
=== Cisco IOS Log Samples ===
*Jun  8 14:40:12.450: %LINK-3-UPDOWN: Interface GigabitEthernet0/1, changed state to down
*Jun  8 14:40:13.451: %LINEPROTO-5-UPDOWN: Line protocol on Interface GigabitEthernet0/1, changed state to down
*Jun  8 14:41:00.123: %BGP-5-ADJCHANGE: neighbor 192.0.2.1 topology Base Base-instance changed state from Established to Idle - Peer closed connection
*Jun  8 14:42:15.990: %SEC_LOGIN-5-LOGIN_SUCCESS: Login Success [user: netadmin] [Source: 10.0.0.50] [port: vty0] at 14:42:15 UTC Mon Jun 8 2026

=== pfSense Log Samples ===
Jun  8 14:45:00 127.0.0.1 filterlog: 5,,0,pfsense,wan,match,block,in,4,0x0,,64,12345,0,DF,6,tcp,40,192.0.2.50,198.51.100.10,45124,22,0,S
"""


@pytest.fixture
def cisco_ios_log_file(tmp_path):
    path = tmp_path / "complex_network_logs.txt"
    path.write_text(_REAL_LOG_TEXT, encoding="utf-8")
    return str(path)


def _records(result):
    return [r for r in result.records if r.format == "cisco_ios_syslog"]


def test_all_4_real_lines_are_recognized(cisco_ios_log_file):
    result = ingest_file(cisco_ios_log_file)
    assert not result.error
    assert len(_records(result)) == 4


def test_link_updown_severity_3_maps_to_error(cisco_ios_log_file):
    """Real value: %LINK-3-UPDOWN -- Cisco severity digit 3 (Error)."""
    records = _records(ingest_file(cisco_ios_log_file))
    assert records[0].severity.value == "ERROR"
    assert "Interface GigabitEthernet0/1, changed state to down" in records[0].message


def test_lineproto_severity_5_maps_to_info(cisco_ios_log_file):
    """Real value: %LINEPROTO-5-UPDOWN -- Cisco severity digit 5 (Notice)."""
    records = _records(ingest_file(cisco_ios_log_file))
    assert records[1].severity.value == "INFO"


def test_bgp_adjchange_severity_5_maps_to_info(cisco_ios_log_file):
    """Real value: %BGP-5-ADJCHANGE -- Cisco severity digit 5 (Notice)."""
    records = _records(ingest_file(cisco_ios_log_file))
    assert records[2].severity.value == "INFO"
    assert "Peer closed connection" in records[2].message


def test_sec_login_success_severity_5_maps_to_info(cisco_ios_log_file):
    """Real value: %SEC_LOGIN-5-LOGIN_SUCCESS -- Cisco severity digit 5
    (Notice)."""
    records = _records(ingest_file(cisco_ios_log_file))
    assert records[3].severity.value == "INFO"
    assert "[user: netadmin]" in records[3].message


def test_yearless_timestamp_falls_back_to_ingestion_time(cisco_ios_log_file):
    """IOS's own uptime-style timestamp (*Jun  8 14:40:12.450) has no
    year -- fabricating one would silently misrepresent the record's real
    date, so this falls back to ingestion time, same as pfSense's
    BSD-syslog envelope."""
    records = _records(ingest_file(cisco_ios_log_file))
    for record in records:
        assert "timestamp_fallback" in record.tags


def test_other_vendor_section_remains_unaffected(cisco_ios_log_file):
    """Scoped to Cisco IOS only -- the pfSense line included in this
    fixture (for realism, same file layout Gal actually uploaded) must
    NOT be misrecognized as cisco_ios_syslog."""
    result = ingest_file(cisco_ios_log_file)
    pfsense_line = [
        r for r in result.records
        if r.raw_line.startswith("Jun  8 14:45:00 127.0.0.1 filterlog:")
    ]
    assert len(pfsense_line) == 1
    assert pfsense_line[0].format != "cisco_ios_syslog"


def test_documented_but_not_yet_evidenced_severity_digits():
    """Digits 0/1/2 (Emergency/Alert/Critical -> FATAL), 4 (Warning ->
    WARN), 6 (Informational -> INFO), and 7 (Debug -> DEBUG) are real,
    documented Cisco syslog severity-scale values but not evidenced in
    Gal's 4 real IOS sample lines (which only show 3/5/5/5) -- verified
    directly against the shared cisco_asa_syslog/cisco_ios_syslog
    normalizer fallback, clearly labeled as not-yet-real-world-evidenced."""
    from logscan_desktop_app._vendored_ingestion.normalizer import (
        Normalizer,
        Severity,
    )
    from logscan_desktop_app._vendored_ingestion.parser_layer import LogicalRecord
    from logscan_desktop_app._vendored_ingestion.watcher import RawLineEvent

    def _severity_for(digit):
        raw = f"*Jun  8 14:40:12.450: %TEST-{digit}-EVENT: test message"
        event = RawLineEvent(
            source_id="fixture", file_path="fixture.log", line_number=1,
            byte_offset=0, raw_text=raw, detected_at=0.0,
        )
        record = LogicalRecord(
            format="cisco_ios_syslog",
            header_fields={
                "timestamp": "Jun  8 14:40:12.450",
                "facility": "TEST",
                "severity_digit": str(digit),
                "mnemonic": "EVENT",
                "message": "test message",
            },
            header_event=event,
        )
        return Normalizer().normalize(record).severity

    assert _severity_for(0) == Severity.FATAL
    assert _severity_for(1) == Severity.FATAL
    assert _severity_for(2) == Severity.FATAL
    assert _severity_for(4) == Severity.WARN
    assert _severity_for(6) == Severity.INFO
    assert _severity_for(7) == Severity.DEBUG
