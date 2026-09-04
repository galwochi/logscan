"""Tests for authentication_log_csv_row support (US-85, 2026-09-04), per
Gal: real `Authentication_Logs_logs.csv` upload (alongside 9 other CSV
files and 2 Log Explorer screenshots of v4.9.133 showing every row
landing at Severity: N/A), then directly: "Please open US to add support
for parsing authentication logs."

Real data: Gal's complete uploaded file has 51 lines (1 header +
50 data rows). Every data row matches
`^<timestamp>,<username>,(Password|SSH Key|Two-Factor),(Success|Failure)$`
-- 0 exceptions, confirmed mechanically against the whole file (not a
sample). AuthenticationMethod is a real, closed 3-value enum; Status is a
real, closed 2-value enum; Username is a plain `UserN` token (User1
through User10 observed, 10 distinct values) with no embedded commas.

Real lines used below (verbatim, from the real uploaded file):
  Line 1: Timestamp,Username,AuthenticationMethod,Status   (header, stays unrecognized)
  Line 2: 2023-11-24 17:49:23,User1,Password,Failure
  Line 3: 2023-11-25 05:09:57,User3,Password,Failure
  Line 4: 2023-11-03 22:46:35,User7,Password,Success
  Line 5: 2023-11-28 11:51:09,User1,Two-Factor,Success
  Line 8: 2023-11-15 06:37:52,User6,SSH Key,Failure

Run with: python -m pytest tests/ -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

# Real header + a real sample of data lines, verbatim, LF line endings
# (confirmed via `cat -A` against the complete real uploaded file -- no
# CRLF in this one, unlike the HDFS anomaly_label.csv precedent).
_REAL_LOG_TEXT = (
    "Timestamp,Username,AuthenticationMethod,Status\n"
    "2023-11-24 17:49:23,User1,Password,Failure\n"
    "2023-11-25 05:09:57,User3,Password,Failure\n"
    "2023-11-03 22:46:35,User7,Password,Success\n"
    "2023-11-28 11:51:09,User1,Two-Factor,Success\n"
    "2023-11-15 06:37:52,User6,SSH Key,Failure\n"
)


@pytest.fixture
def auth_log_csv_file(tmp_path):
    path = tmp_path / "Authentication_Logs_logs.csv"
    path.write_bytes(_REAL_LOG_TEXT.encode("utf-8"))
    return str(path)


def test_no_record_is_dropped(auth_log_csv_file):
    result = ingest_file(auth_log_csv_file)
    assert not result.error
    # 6 real lines (1 header + 5 data rows).
    assert len(result.records) == 6


def test_header_row_stays_unrecognized(auth_log_csv_file):
    # The CSV header itself is not a data row -- it should never match
    # authentication_log_csv_row.
    result = ingest_file(auth_log_csv_file)
    header_record = result.records[0]
    assert header_record.format == "unrecognized"
    assert header_record.raw_line == "Timestamp,Username,AuthenticationMethod,Status"


def test_data_rows_are_recognized(auth_log_csv_file):
    result = ingest_file(auth_log_csv_file)
    data_records = [r for r in result.records if r.format == "authentication_log_csv_row"]
    assert len(data_records) == 5


def test_failure_gets_severity_warn(auth_log_csv_file):
    # Real line 2 -- a real failed authentication attempt.
    result = ingest_file(auth_log_csv_file)
    row = next(
        r for r in result.records
        if r.format == "authentication_log_csv_row"
        and "User1 authentication via Password" in r.message
    )
    assert row.severity.value == "WARN"


def test_success_gets_severity_info(auth_log_csv_file):
    # Real line 4 -- the expected, healthy case.
    result = ingest_file(auth_log_csv_file)
    row = next(
        r for r in result.records
        if r.format == "authentication_log_csv_row"
        and "User7 authentication via Password" in r.message
    )
    assert row.severity.value == "INFO"


def test_two_factor_method_is_recognized(auth_log_csv_file):
    # Real line 5 -- confirms the 3-value AuthenticationMethod enum isn't
    # accidentally scoped to only "Password".
    result = ingest_file(auth_log_csv_file)
    row = next(
        r for r in result.records
        if r.format == "authentication_log_csv_row"
        and "Two-Factor" in r.message
    )
    assert row.severity.value == "INFO"


def test_ssh_key_method_is_recognized(auth_log_csv_file):
    # Real line 8 -- confirms "SSH Key" (the one method value containing
    # a literal space) still matches cleanly.
    result = ingest_file(auth_log_csv_file)
    row = next(
        r for r in result.records
        if r.format == "authentication_log_csv_row"
        and "SSH Key" in r.message
    )
    assert row.severity.value == "WARN"


def test_message_is_readable_not_raw_csv(auth_log_csv_file):
    # normalizer.py reconstructs a clean message from the real captured
    # username/auth_method/status fields rather than showing the raw
    # "timestamp,User1,Password,Failure" CSV text verbatim.
    result = ingest_file(auth_log_csv_file)
    row = next(
        r for r in result.records
        if r.format == "authentication_log_csv_row"
        and "User1 authentication via Password" in r.message
    )
    assert row.message == "User1 authentication via Password -> Failure"


def test_timestamp_is_parsed_not_fallback(auth_log_csv_file):
    # Unlike hdfs_block_anomaly_label, this format DOES have a real
    # timestamp column -- confirm it's actually parsed, not falling back
    # to ingestion time.
    result = ingest_file(auth_log_csv_file)
    row = next(
        r for r in result.records
        if r.format == "authentication_log_csv_row"
        and "User1 authentication via Password" in r.message
    )
    assert "timestamp_fallback" not in row.tags
    assert row.timestamp is not None
    assert row.timestamp.year == 2023
    assert row.timestamp.month == 11
    assert row.timestamp.day == 24


def test_file_is_no_longer_100_percent_reference_file_tagged(auth_log_csv_file):
    # Before this format existed, every line in this file was
    # unrecognized, so the whole file got tagged reference_file
    # (Severity "N/A") by US-25's all-unrecognized-lines mechanism. Now
    # that real data rows match a real format with a real severity, that
    # all-or-nothing condition no longer holds -- only the single header
    # line stays unrecognized, which alone isn't enough to trigger the
    # whole-file retag.
    result = ingest_file(auth_log_csv_file)
    assert not any("reference_file" in r.tags for r in result.records)


def test_malformed_status_value_stays_unrecognized_not_guessed(tmp_path):
    # Defensive completeness check -- NOT from Gal's real data (every one
    # of the complete real file's 50 data lines matches
    # `^<timestamp>,[^,]+,(Password|SSH Key|Two-Factor),(Success|Failure)$`,
    # 0 exceptions). A third/unexpected status value should never be
    # force-matched or guessed at.
    path = tmp_path / "synthetic_auth.csv"
    path.write_text("2023-11-24 17:49:23,User1,Password,Locked\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"
    assert result.records[0].severity.value == "UNKNOWN"


def test_malformed_auth_method_value_stays_unrecognized_not_guessed(tmp_path):
    # Same discipline for a third/unexpected AuthenticationMethod value.
    path = tmp_path / "synthetic_auth.csv"
    path.write_text("2023-11-24 17:49:23,User1,Fingerprint,Success\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"


def test_username_with_no_commas_is_captured_correctly(auth_log_csv_file):
    # Confirms the `[^,]+` username capture doesn't accidentally swallow
    # neighboring fields for an ordinary UserN token.
    result = ingest_file(auth_log_csv_file)
    row = next(
        r for r in result.records
        if r.format == "authentication_log_csv_row"
        and "User3" in r.message
    )
    assert row.message.startswith("User3 authentication via Password")
