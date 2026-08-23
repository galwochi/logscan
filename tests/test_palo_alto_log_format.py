"""Tests for Palo Alto Networks (PAN-OS) CSV log support (US-29, opened
2026-08-19 after Gal approved opening USs for the 4 remaining unsupported
vendor formats spotted in complex_network_logs.txt -- the same file US-25's
pfSense and US-28's Fortinet fixes were built from).

Real data, not a guess: the second section of complex_network_logs.txt is
PAN-OS's own documented CSV syslog format, one line of each of the 3 real
Type values present (TRAFFIC/THREAT/URL), sharing one fixed
FUTURE_USE/Receive-Time/Serial/Type/Subtype envelope before the fields
that vary by Type:
    1,2026-06-08T14:35:02.100Z,012901000001,TRAFFIC,end,2026-06-08,10.0.0.15,198.51.100.5,...,tcp,allow,...
    1,2026-06-08T14:36:12.320Z,012901000001,THREAT,vulnerability,2026-06-08,193.56.28.4,10.0.0.22,...,tcp,reset-both,...,critical,Apache Log4j Remote Code Execution Vulnerability(cve-2021-44228),...
    1,2026-06-08T14:37:45.000Z,012901000001,URL,block,2026-06-08,10.0.0.88,23.22.11.44,...,tcp,block,...,proxy-avoidance-and-anonymizers,,

Severity has no single field shared by every Type -- resolved via two real,
hand-verified field offsets within `message` (counting from field 5):
offset 32 is THREAT's own real `Severity` field ("critical" evidenced);
offset 24 is TRAFFIC/URL's real `Action` field ("allow"/"block" evidenced).
See normalizer.py's format-scoped fallback for the full mapping.

CAVEAT, same class as US-25/US-28's: only 3 real sample lines from a file
that reads as curated multi-vendor demo data with a simplified/shortened
field layout -- real production PAN-OS exports typically carry many more
fields (60-90+) than this demo data does, so these exact offsets are not
guaranteed to hold against a real production PAN-OS log. Flagged to
re-verify against a real, complete PAN-OS log file once available.

Run with: python -m pytest tests/ -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

# Real content, verbatim, from Gal's complex_network_logs.txt upload -- the
# full "=== Palo Alto Log Samples ===" section exactly as it appears.
_REAL_LOG_TEXT = """\
=== Palo Alto Log Samples ===
1,2026-06-08T14:35:02.100Z,012901000001,TRAFFIC,end,2026-06-08,10.0.0.15,198.51.100.5,0.0.0.0,0.0.0.0,Corporate_Access,Admin,,ssl,vsys1,trust,untrust,ethernet1/2,ethernet1/1,Log-Forwarding-Profile,2026-06-08T14:35:02.100Z,98451,1,50000,443,0,0,0x0,tcp,allow,1920,1450,3370,14,2026-06-08T14:34:32.000Z,30,any,0,0,0,0,0,PaloAlto-FW1,tcp-rst-from-server
1,2026-06-08T14:36:12.320Z,012901000001,THREAT,vulnerability,2026-06-08,193.56.28.4,10.0.0.22,0.0.0.0,0.0.0.0,Inbound_Rules,any,,web-browsing,vsys1,untrust,trust,ethernet1/1,ethernet1/2,Log-Forwarding-Profile,2026-06-08T14:36:12.320Z,98452,1,41234,80,0,0,0x0,tcp,reset-both,0,0,0,0,2026-06-08T14:36:12.000Z,0,any,critical,Apache Log4j Remote Code Execution Vulnerability(cve-2021-44228),0,0,0,0,PaloAlto-FW1,
1,2026-06-08T14:37:45.000Z,012901000001,URL,block,2026-06-08,10.0.0.88,23.22.11.44,0.0.0.0,0.0.0.0,Corporate_Access,User,,web-browsing,vsys1,trust,untrust,ethernet1/2,ethernet1/1,Log-Forwarding-Profile,2026-06-08T14:37:45.000Z,98453,1,53211,80,0,0,0x0,tcp,block,0,0,0,0,2026-06-08T14:37:45.000Z,0,any,proxy-avoidance-and-anonymizers,,

=== Cisco ASA Log Samples ===
%ASA-6-302013: Built inbound TCP connection 987654 for outside:203.0.113.50/49321 (203.0.113.50/49321) to inside:10.0.0.10/80 (192.168.1.10/80)
"""


@pytest.fixture
def palo_alto_log_file(tmp_path):
    path = tmp_path / "complex_network_logs.txt"
    path.write_text(_REAL_LOG_TEXT, encoding="utf-8")
    return str(path)


def _records(result):
    return [r for r in result.records if r.format == "palo_alto_csv_log"]


def test_all_3_real_lines_are_recognized(palo_alto_log_file):
    result = ingest_file(palo_alto_log_file)
    assert not result.error
    assert len(_records(result)) == 3


def test_traffic_end_line_type_and_timestamp(palo_alto_log_file):
    records = _records(ingest_file(palo_alto_log_file))
    traffic = records[0]
    assert traffic.timestamp is not None
    assert traffic.timestamp.year == 2026
    assert traffic.timestamp.month == 6
    assert traffic.timestamp.day == 8
    assert traffic.timestamp.hour == 14
    assert traffic.timestamp.minute == 35
    assert "timestamp_fallback" not in traffic.tags


def test_traffic_allow_action_maps_to_info(palo_alto_log_file):
    """Real value: Action="allow" at message offset 24 on the TRAFFIC
    line -- the routine, expected case."""
    records = _records(ingest_file(palo_alto_log_file))
    assert records[0].severity.value == "INFO"


def test_threat_critical_severity_maps_to_fatal(palo_alto_log_file):
    """Real value: Severity="critical" at message offset 32 on the real
    THREAT/CVE-2021-44228 line -- THREAT rows use the Severity field, not
    the Action field, even though this line's own Action ("reset-both")
    would separately map to WARN if it were used."""
    records = _records(ingest_file(palo_alto_log_file))
    assert records[1].severity.value == "FATAL"


def test_url_block_action_maps_to_warn(palo_alto_log_file):
    """Real value: Action="block" at message offset 24 on the URL line --
    URL rows have no Severity field at offset 32 (that position instead
    holds the matched category name), so they use Action like TRAFFIC."""
    records = _records(ingest_file(palo_alto_log_file))
    assert records[2].severity.value == "WARN"


def test_threat_message_preserves_real_cve_text(palo_alto_log_file):
    records = _records(ingest_file(palo_alto_log_file))
    assert "Apache Log4j Remote Code Execution Vulnerability(cve-2021-44228)" in records[1].message


def test_other_vendor_section_remains_unaffected(palo_alto_log_file):
    """Scoped to Palo Alto only -- the Cisco ASA line included in this
    fixture (for realism, same file layout Gal actually uploaded) must
    NOT be misrecognized as palo_alto_csv_log."""
    result = ingest_file(palo_alto_log_file)
    asa_line = [
        r for r in result.records
        if r.raw_line.startswith("%ASA-6-302013")
    ]
    assert len(asa_line) == 1
    assert asa_line[0].format != "palo_alto_csv_log"


def test_medium_and_low_threat_severity_values_are_defensively_covered():
    """"medium"/"low"/"informational"/"high" THREAT Severity values and
    the remaining documented PAN-OS Action values (deny/drop/
    reset-client/reset-server/block-url) are real, documented PAN-OS
    values but not evidenced in Gal's 3 real sample lines -- verified
    directly against the normalizer's fallback logic, clearly labeled as
    not-yet-real-world-evidenced, same precedent as fortinet_kv_log's
    EMERGENCY alias test."""
    from logscan_desktop_app._vendored_ingestion.normalizer import (
        Normalizer,
        Severity,
    )
    from logscan_desktop_app._vendored_ingestion.parser_layer import LogicalRecord
    from logscan_desktop_app._vendored_ingestion.watcher import RawLineEvent

    def _severity_for(log_type, message_fields):
        message = ",".join(message_fields)
        raw = f"1,2026-06-08T14:35:02.100Z,012901000001,{log_type},sub,{message}"
        event = RawLineEvent(
            source_id="fixture",
            file_path="fixture.log",
            line_number=1,
            byte_offset=0,
            raw_text=raw,
            detected_at=0.0,
        )
        record = LogicalRecord(
            format="palo_alto_csv_log",
            header_fields={
                "future_use": "1",
                "timestamp": "2026-06-08T14:35:02.100Z",
                "serial": "012901000001",
                "type": log_type,
                "subtype": "sub",
                "message": message,
            },
            header_event=event,
        )

        normalized = Normalizer().normalize(record)
        return normalized.severity

    threat_fields = ["x"] * 40
    for value, expected in (
        ("high", Severity.ERROR),
        ("medium", Severity.WARN),
        ("low", Severity.INFO),
        ("informational", Severity.INFO),
    ):
        fields = list(threat_fields)
        fields[32] = value
        assert _severity_for("THREAT", fields) == expected

    traffic_fields = ["x"] * 40
    for value in ("deny", "drop", "reset-client", "reset-server", "block-url"):
        fields = list(traffic_fields)
        fields[24] = value
        assert _severity_for("TRAFFIC", fields) == Severity.WARN
