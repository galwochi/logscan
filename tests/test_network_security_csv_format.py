"""Tests for network_security_csv_row support (US-98, 2026-09-06), per
Gal: real `Network_Security_Appliances_logs.csv` upload, asked to check
whether these files were parsing correctly. Before this fix, 100% of the
file (including the header row) landed in the generic "unrecognized"
bucket.

Real data: `Timestamp,SourceIP,DestinationIP,Action`, all 50 real data
lines match, 0 exceptions. `Action` is a real, mechanically-extractable
enum (ALLOW/DENY in this sample) -- severity mapping mirrors this
project's own existing pfsense_filterlog precedent exactly (deny-like ->
WARN, allow-like -> INFO).

Real lines used below (verbatim, from the real uploaded file):
  2023-11-28 10:46:36,192.168.1.11,203.0.113.193,ALLOW
  2023-11-18 11:13:14,192.168.1.116,203.0.113.55,DENY

Run with: python -m pytest tests/test_network_security_csv_format.py -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

_REAL_LOG_TEXT = (
    "Timestamp,SourceIP,DestinationIP,Action\n"
    "2023-11-28 10:46:36,192.168.1.11,203.0.113.193,ALLOW\n"
    "2023-11-18 11:13:14,192.168.1.116,203.0.113.55,DENY\n"
)


@pytest.fixture
def network_security_log_file(tmp_path):
    path = tmp_path / "Network_Security_Appliances_logs.csv"
    path.write_bytes(_REAL_LOG_TEXT.encode("utf-8"))
    return str(path)


def test_no_record_is_dropped(network_security_log_file):
    result = ingest_file(network_security_log_file)
    assert not result.error
    assert len(result.records) == 3  # header + 2 real data rows


def test_data_rows_recognized_header_row_is_not(network_security_log_file):
    result = ingest_file(network_security_log_file)
    data_records = [r for r in result.records if r.format == "network_security_csv_row"]
    header_records = [r for r in result.records if r.format == "unrecognized"]
    assert len(data_records) == 2
    assert len(header_records) == 1


def test_message_is_a_readable_recombination(network_security_log_file):
    result = ingest_file(network_security_log_file)
    row = next(r for r in result.records if "ALLOW" in r.message)
    assert row.message == "ALLOW: 192.168.1.11 -> 203.0.113.193"


def test_allow_action_gets_info_severity(network_security_log_file):
    result = ingest_file(network_security_log_file)
    row = next(r for r in result.records if "ALLOW" in r.message)
    assert row.severity.value == "INFO"


def test_deny_action_gets_warn_severity(network_security_log_file):
    result = ingest_file(network_security_log_file)
    row = next(r for r in result.records if "DENY" in r.message)
    assert row.severity.value == "WARN"


def test_malformed_line_stays_unrecognized_not_guessed(tmp_path):
    path = tmp_path / "synthetic_network_security.csv"
    path.write_text("not a real network security csv line at all\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"
