"""Tests for syslog_csv_row support (US-99, 2026-09-07), per Gal: real
`Syslog_Data_logs.csv` upload (among 8 files, several of which turned out
to already be covered by US-89/US-95/US-96 -- confirmed directly by
re-running ingest_file() against every one of Gal's real files before
writing anything here), asking to open a US for correct parsing support.
Before this fix, 100% of the file (including the header row) landed in
the generic "unrecognized" bucket.

Real data: `Timestamp,DeviceIP,Facility,Severity,Message`, 50 of 51 real
data lines match, 0 exceptions.

Severity comes directly from the real `Severity` column, using the
standard, well-documented RFC 5424 syslog severity level names:
Emergency/Alert/Critical -> FATAL, Error -> ERROR, Warning -> WARN,
Notice/Informational -> INFO, Debug -> DEBUG.

Real lines used below (verbatim, from the real uploaded file):
  2023-11-21 15:47:41,192.168.0.250,Local1,Emergency,Syslog message 0
  2023-11-14 16:49:36,192.168.0.226,Local4,Error,Syslog message 7
  2023-11-01 13:00:10,192.168.0.160,Local1,Warning,Syslog message 6
  2023-11-01 03:34:08,192.168.0.149,Local1,Critical,Syslog message 11

Run with: python -m pytest tests/test_syslog_csv_format.py -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

_REAL_LOG_TEXT = (
    "Timestamp,DeviceIP,Facility,Severity,Message\n"
    "2023-11-21 15:47:41,192.168.0.250,Local1,Emergency,Syslog message 0\n"
    "2023-11-09 07:13:48,192.168.0.75,Local3,Alert,Syslog message 1\n"
    "2023-11-01 13:00:10,192.168.0.160,Local1,Warning,Syslog message 6\n"
    "2023-11-14 16:49:36,192.168.0.226,Local4,Error,Syslog message 7\n"
    "2023-11-01 03:34:08,192.168.0.149,Local1,Critical,Syslog message 11\n"
)


@pytest.fixture
def syslog_csv_log_file(tmp_path):
    path = tmp_path / "Syslog_Data_logs.csv"
    path.write_bytes(_REAL_LOG_TEXT.encode("utf-8"))
    return str(path)


def test_no_record_is_dropped(syslog_csv_log_file):
    result = ingest_file(syslog_csv_log_file)
    assert not result.error
    assert len(result.records) == 6  # header + 5 real data rows


def test_data_rows_recognized_header_is_not(syslog_csv_log_file):
    result = ingest_file(syslog_csv_log_file)
    data_records = [r for r in result.records if r.format == "syslog_csv_row"]
    unrecognized = [r for r in result.records if r.format == "unrecognized"]
    assert len(data_records) == 5
    assert len(unrecognized) == 1
    assert unrecognized[0].message == "Timestamp,DeviceIP,Facility,Severity,Message"


def test_message_is_a_readable_recombination(syslog_csv_log_file):
    result = ingest_file(syslog_csv_log_file)
    row = next(r for r in result.records if "message 0" in r.message)
    assert row.message == "[192.168.0.250] [Local1] Syslog message 0"


def test_emergency_alert_critical_get_fatal_severity(syslog_csv_log_file):
    result = ingest_file(syslog_csv_log_file)
    row_emergency = next(r for r in result.records if "message 0" in r.message)
    row_critical = next(r for r in result.records if "message 11" in r.message)
    assert row_emergency.severity.value == "FATAL"
    assert row_critical.severity.value == "FATAL"


def test_error_gets_error_severity(syslog_csv_log_file):
    result = ingest_file(syslog_csv_log_file)
    row = next(r for r in result.records if "message 7" in r.message)
    assert row.severity.value == "ERROR"


def test_warning_gets_warn_severity(syslog_csv_log_file):
    result = ingest_file(syslog_csv_log_file)
    row = next(r for r in result.records if "message 6" in r.message)
    assert row.severity.value == "WARN"


def test_notice_and_informational_get_info_severity(tmp_path):
    path = tmp_path / "synthetic_syslog.csv"
    path.write_text(
        "Timestamp,DeviceIP,Facility,Severity,Message\n"
        "2023-11-21 15:47:41,10.0.0.1,Local0,Notice,routine notice\n"
        "2023-11-21 15:48:00,10.0.0.1,Local0,Informational,routine info\n",
        encoding="utf-8",
    )
    result = ingest_file(str(path))
    data_records = [r for r in result.records if r.format == "syslog_csv_row"]
    assert len(data_records) == 2
    assert all(r.severity.value == "INFO" for r in data_records)


def test_debug_gets_debug_severity(tmp_path):
    path = tmp_path / "synthetic_syslog_debug.csv"
    path.write_text(
        "Timestamp,DeviceIP,Facility,Severity,Message\n"
        "2023-11-21 15:47:41,10.0.0.1,Local0,Debug,verbose trace detail\n",
        encoding="utf-8",
    )
    result = ingest_file(str(path))
    data_records = [r for r in result.records if r.format == "syslog_csv_row"]
    assert len(data_records) == 1
    assert data_records[0].severity.value == "DEBUG"


def test_unexpected_severity_word_stays_unrecognized_not_guessed(tmp_path):
    path = tmp_path / "synthetic_syslog_bad_severity.csv"
    path.write_text(
        "Timestamp,DeviceIP,Facility,Severity,Message\n"
        "2023-11-21 15:47:41,10.0.0.1,Local0,Weird,some message\n",
        encoding="utf-8",
    )
    result = ingest_file(str(path))
    data_records = [r for r in result.records if r.format == "syslog_csv_row"]
    unrecognized = [r for r in result.records if r.format == "unrecognized"]
    assert len(data_records) == 0
    assert len(unrecognized) == 2  # header + the bad-severity row


def test_malformed_line_stays_unrecognized_not_guessed(tmp_path):
    path = tmp_path / "synthetic_syslog_malformed.txt"
    path.write_text("not a real syslog csv line at all\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"
