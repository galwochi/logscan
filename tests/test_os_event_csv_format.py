"""Tests for os_event_csv_row support (US-97, 2026-09-06), per Gal: real
`Operating_System_Logs_logs.csv` upload, asked to check whether these
files were parsing correctly. Before this fix, 100% of the file
(including the header row) landed in the generic "unrecognized" bucket.

Real data: `Timestamp,Hostname,Event,Details`, all 50 real data lines
match, 0 exceptions. `Event` is a real, literal word already in the data
(Error/Login/Logout/File Access in this sample) -- severity comes
directly from it: "error" (case-insensitive) anywhere in the event ->
ERROR, everything else -> INFO.

Real lines used below (verbatim, from the real uploaded file):
  2023-11-03 14:45:47,Host9,Error,Details for event 0
  2023-11-08 20:31:53,Host9,Login,Details for event 4
  2023-11-17 12:55:36,Host9,Logout,Details for event 19
  2023-11-22 13:34:53,Host4,File Access,Details for event 2

Run with: python -m pytest tests/test_os_event_csv_format.py -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

_REAL_LOG_TEXT = (
    "Timestamp,Hostname,Event,Details\n"
    "2023-11-03 14:45:47,Host9,Error,Details for event 0\n"
    "2023-11-08 20:31:53,Host9,Login,Details for event 4\n"
    "2023-11-17 12:55:36,Host9,Logout,Details for event 19\n"
    "2023-11-22 13:34:53,Host4,File Access,Details for event 2\n"
)


@pytest.fixture
def os_logs_file(tmp_path):
    path = tmp_path / "Operating_System_Logs_logs.csv"
    path.write_bytes(_REAL_LOG_TEXT.encode("utf-8"))
    return str(path)


def test_no_record_is_dropped(os_logs_file):
    result = ingest_file(os_logs_file)
    assert not result.error
    assert len(result.records) == 5  # header + 4 real data rows


def test_data_rows_recognized_header_row_is_not(os_logs_file):
    result = ingest_file(os_logs_file)
    data_records = [r for r in result.records if r.format == "os_event_csv_row"]
    header_records = [r for r in result.records if r.format == "unrecognized"]
    assert len(data_records) == 4
    assert len(header_records) == 1


def test_message_keeps_hostname_and_event_visible(os_logs_file):
    result = ingest_file(os_logs_file)
    row = next(r for r in result.records if "event 0" in r.message)
    assert row.message == "[Host9] [Error] Details for event 0"


def test_error_event_gets_error_severity(os_logs_file):
    result = ingest_file(os_logs_file)
    row = next(r for r in result.records if "event 0" in r.message)
    assert row.severity.value == "ERROR"


def test_login_logout_and_file_access_events_get_info_severity(os_logs_file):
    result = ingest_file(os_logs_file)
    login_row = next(r for r in result.records if "event 4" in r.message)
    logout_row = next(r for r in result.records if "event 19" in r.message)
    file_access_row = next(r for r in result.records if "event 2" in r.message)
    assert login_row.severity.value == "INFO"
    assert logout_row.severity.value == "INFO"
    assert file_access_row.severity.value == "INFO"


def test_malformed_line_stays_unrecognized_not_guessed(tmp_path):
    path = tmp_path / "synthetic_os_events.csv"
    path.write_text("not a real os event csv line at all\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"
