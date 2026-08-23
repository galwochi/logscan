"""Tests for Cisco ASA syslog log support (US-30, opened 2026-08-19 after
Gal approved opening USs for the 4 remaining unsupported vendor formats
spotted in complex_network_logs.txt -- the same file US-25's pfSense and
US-28's Fortinet fixes were built from).

Real data, not a guess: the third section of complex_network_logs.txt is
Cisco ASA's own `%ASA-<severity>-<mnemonic>: <message>` syslog shape, 3
real sample lines covering connection-build/deny/VPN-negotiation-failure
events:
    %ASA-6-302013: Built inbound TCP connection 987654 for outside:203.0.113.50/49321 (203.0.113.50/49321) to inside:10.0.0.10/80 (192.168.1.10/80)
    %ASA-4-106023: Deny tcp src outside:198.51.100.77/61000 dst inside:10.0.0.5/22 by access-group "external_acl"
    %ASA-3-713906: Group = DefaultRAGroup, IP = 192.0.2.15, Phase 2 negotiation failed due to mismatched security associations. Expected: ESP-AES-256-SHA, Received: ESP-3DES-MD5

Unusually strong real severity signal: Cisco's own `<severity>` digit
(0-7, the standard syslog scale) sits right on the line -- no
interpretation needed, unlike pfSense/Palo Alto's action-field inference.

None of the 3 real sample lines carry a timestamp -- these fall through to
the existing "timestamp didn't parse -> use ingestion time" path.

CAVEAT, same class as US-25/US-28/US-29's: only 3 real sample lines from a
file that reads as curated multi-vendor demo data, not a raw production
ASA device's real syslog export. Flagged to re-verify against a real,
complete Cisco ASA log file once available.

Run with: python -m pytest tests/ -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

# Real content, verbatim, from Gal's complex_network_logs.txt upload -- the
# full "=== Cisco ASA Log Samples ===" section exactly as it appears.
_REAL_LOG_TEXT = """\
=== Cisco ASA Log Samples ===
%ASA-6-302013: Built inbound TCP connection 987654 for outside:203.0.113.50/49321 (203.0.113.50/49321) to inside:10.0.0.10/80 (192.168.1.10/80)
%ASA-4-106023: Deny tcp src outside:198.51.100.77/61000 dst inside:10.0.0.5/22 by access-group "external_acl"
%ASA-3-713906: Group = DefaultRAGroup, IP = 192.0.2.15, Phase 2 negotiation failed due to mismatched security associations. Expected: ESP-AES-256-SHA, Received: ESP-3DES-MD5

=== Cisco IOS Log Samples ===
*Jun  8 14:40:12.450: %LINK-3-UPDOWN: Interface GigabitEthernet0/1, changed state to down
"""


@pytest.fixture
def cisco_asa_log_file(tmp_path):
    path = tmp_path / "complex_network_logs.txt"
    path.write_text(_REAL_LOG_TEXT, encoding="utf-8")
    return str(path)


def _records(result):
    return [r for r in result.records if r.format == "cisco_asa_syslog"]


def test_all_3_real_lines_are_recognized(cisco_asa_log_file):
    result = ingest_file(cisco_asa_log_file)
    assert not result.error
    assert len(_records(result)) == 3


def test_connection_build_severity_6_maps_to_info(cisco_asa_log_file):
    """Real value: %ASA-6-302013 -- Cisco severity digit 6 (Informational)."""
    records = _records(ingest_file(cisco_asa_log_file))
    assert records[0].severity.value == "INFO"
    assert "Built inbound TCP connection 987654" in records[0].message


def test_deny_severity_4_maps_to_warn(cisco_asa_log_file):
    """Real value: %ASA-4-106023 -- Cisco severity digit 4 (Warning)."""
    records = _records(ingest_file(cisco_asa_log_file))
    assert records[1].severity.value == "WARN"
    assert 'access-group "external_acl"' in records[1].message


def test_vpn_negotiation_failure_severity_3_maps_to_error(cisco_asa_log_file):
    """Real value: %ASA-3-713906 -- Cisco severity digit 3 (Error)."""
    records = _records(ingest_file(cisco_asa_log_file))
    assert records[2].severity.value == "ERROR"
    assert "Phase 2 negotiation failed" in records[2].message


def test_no_real_timestamp_falls_back_to_ingestion_time(cisco_asa_log_file):
    """None of the 3 real sample lines carry a date/time prefix."""
    records = _records(ingest_file(cisco_asa_log_file))
    for record in records:
        assert "timestamp_fallback" in record.tags


def test_other_vendor_section_remains_unaffected(cisco_asa_log_file):
    """Scoped to Cisco ASA only -- the Cisco IOS line included in this
    fixture (for realism, same file layout Gal actually uploaded) must
    NOT be misrecognized as cisco_asa_syslog."""
    result = ingest_file(cisco_asa_log_file)
    ios_line = [
        r for r in result.records
        if r.raw_line.startswith("*Jun  8 14:40:12.450")
    ]
    assert len(ios_line) == 1
    assert ios_line[0].format != "cisco_asa_syslog"


def test_documented_but_not_yet_evidenced_severity_digits():
    """Digits 0/1/2 (Emergency/Alert/Critical -> FATAL) and 7 (Debug ->
    DEBUG) are real, documented Cisco syslog severity-scale values but
    not evidenced in Gal's 3 real sample lines (which only show 6/4/3) --
    verified directly against the shared cisco_asa_syslog/
    cisco_ios_syslog normalizer fallback, clearly labeled as
    not-yet-real-world-evidenced, same precedent as fortinet_kv_log's
    EMERGENCY alias test."""
    from logscan_desktop_app._vendored_ingestion.normalizer import (
        Normalizer,
        Severity,
    )
    from logscan_desktop_app._vendored_ingestion.parser_layer import LogicalRecord
    from logscan_desktop_app._vendored_ingestion.watcher import RawLineEvent

    def _severity_for(digit):
        raw = f"%ASA-{digit}-999999: test message"
        event = RawLineEvent(
            source_id="fixture", file_path="fixture.log", line_number=1,
            byte_offset=0, raw_text=raw, detected_at=0.0,
        )
        record = LogicalRecord(
            format="cisco_asa_syslog",
            header_fields={"severity_digit": str(digit), "mnemonic": "999999", "message": "test message"},
            header_event=event,
        )
        return Normalizer().normalize(record).severity

    assert _severity_for(0) == Severity.FATAL
    assert _severity_for(1) == Severity.FATAL
    assert _severity_for(2) == Severity.FATAL
    assert _severity_for(7) == Severity.DEBUG
