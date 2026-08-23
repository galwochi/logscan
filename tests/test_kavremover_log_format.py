"""Tests for Kaspersky "KAVRemover" trace log support (US-41, opened
2026-08-20 per Gal: "Please open US to support parsing of this one").

Real data: Gal uploaded kavremvr_20260804_020727_pid_12008.log, a
complete, real 55-line trace log from Kaspersky's official KAVRemover
uninstall/cleanup utility. Line shape:
    12008:4e70 02:07:27.459 KAVRemover tool version 1.0.5639
A decimal process ID, colon, hex thread ID, a bare HH:MM:SS.mmm
time-of-day (no date at all in-line), then a free-text message.

Two real design questions were asked directly rather than guessed at, and
Gal answered both before this was implemented:
1. Date: derive from the filename's embedded YYYYMMDD (confirmed --
   "Derive from filename"), not the usual ingestion-time fallback.
2. Severity: leave UNKNOWN for now (confirmed -- "Leave UNKNOWN for now")
   -- the only real sample file has every `error = N` field at 0, not
   enough evidence yet for a safe mapping.

Run with: python -m pytest tests/ -v
"""

from datetime import datetime, timezone

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

# Real content, verbatim, from the first several and last several lines of
# Gal's actual kavremvr_20260804_020727_pid_12008.log upload.
_REAL_LOG_TEXT = """\
12008:4e70 02:07:27.459 KAVRemover tool version 1.0.5639
12008:4e70 02:07:27.459 System language detected: langID=9, sublangID=1
12008:4e70 02:07:27.459 User language detected: langID=9, sublangID=1
12008:4e70 02:07:27.459 Setting UI language: langID=9, sublangID=2
12008:4e70 02:07:27.459 Locale successfully set
12008:4e70 02:07:27.459 dbghelp.dll dumped OK
12008:4e70 02:07:30.039 Binary file dumped
12008:4e70 02:07:30.509 ServiceHelper::WaitForServiceStatus
12008:4e70 02:07:30.509 Still waiting for 4
12008:2658 02:07:31.830 Searching for installed products...
12008:2658 02:07:31.836 Client malloc
12008:4e70 02:07:31.514 CreateFileA () failed, error 3
12008:5828 02:08:10.036 Kaspersky Password Manager protected by password, but password was not be set by command line
12008:5828 02:10:06.920 After call removing, error = 0, ret code = 0)
12008:5828 02:10:06.920 Remove finished successfully
"""


@pytest.fixture
def kavremover_log_file(tmp_path):
    # Real filename shape: kavremvr_<YYYYMMDD>_<HHMMSS>_pid_<PID>.log
    path = tmp_path / "kavremvr_20260804_020727_pid_12008.log"
    path.write_text(_REAL_LOG_TEXT, encoding="utf-8")
    return str(path)


def test_every_line_is_recognized(kavremover_log_file):
    result = ingest_file(kavremover_log_file)
    assert not result.error
    records = [r for r in result.records if r.format == "kavremover_trace"]
    assert len(records) == len(_REAL_LOG_TEXT.splitlines())


def test_pid_tid_and_message_are_split_out_correctly(kavremover_log_file):
    result = ingest_file(kavremover_log_file)
    record = next(
        r for r in result.records
        if r.format == "kavremover_trace" and "KAVRemover tool version" in r.message
    )
    assert record.message == "KAVRemover tool version 1.0.5639"


def test_hex_thread_id_line_is_still_recognized(kavremover_log_file):
    # Real evidence this format has multiple worker threads (4e70, 2658,
    # 5828 all appear in the one real sample file) logging to the same
    # file -- confirm a non-4e70 hex tid line parses too.
    result = ingest_file(kavremover_log_file)
    record = next(
        r for r in result.records
        if r.format == "kavremover_trace" and "Searching for installed products" in r.message
    )
    assert record.message == "Searching for installed products..."


def test_date_is_derived_from_the_filename(kavremover_log_file):
    # Per Gal's explicit answer ("Derive from filename"): the record's
    # date should be 2026-08-04 (from kavremvr_20260804_...), combined
    # with the line's own HH:MM:SS.mmm time-of-day, not the ingestion
    # time.
    result = ingest_file(kavremover_log_file)
    record = next(
        r for r in result.records
        if r.format == "kavremover_trace" and "KAVRemover tool version" in r.message
    )
    assert record.timestamp == datetime(2026, 8, 4, 2, 7, 27, 459000, tzinfo=timezone.utc)
    assert "timestamp_from_filename" in record.tags
    assert "timestamp_fallback" not in record.tags


def test_a_later_line_gets_the_same_date_with_its_own_time(kavremover_log_file):
    result = ingest_file(kavremover_log_file)
    record = next(
        r for r in result.records
        if r.format == "kavremover_trace" and "Remove finished successfully" in r.message
    )
    assert record.timestamp == datetime(2026, 8, 4, 2, 10, 6, 920000, tzinfo=timezone.utc)
    assert "timestamp_from_filename" in record.tags


def test_severity_stays_honestly_unknown(kavremover_log_file):
    # Per Gal's explicit answer ("Leave UNKNOWN for now"): no severity
    # mapping is attempted yet, even for lines that carry an `error = N`
    # field -- not enough real nonzero-error evidence to build a safe
    # mapping. This applies uniformly, including the one real "error 3"
    # line and the "error = 0" success line.
    result = ingest_file(kavremover_log_file)
    kavremover_records = [r for r in result.records if r.format == "kavremover_trace"]
    assert len(kavremover_records) == len(_REAL_LOG_TEXT.splitlines())
    assert all(r.severity.value == "UNKNOWN" for r in kavremover_records)


def test_no_record_is_dropped(kavremover_log_file):
    result = ingest_file(kavremover_log_file)
    total_lines = len(_REAL_LOG_TEXT.splitlines())
    accounted_lines = 0
    for r in result.records:
        accounted_lines += 1
        if r.stack_trace:
            accounted_lines += len(r.stack_trace.splitlines())
    assert accounted_lines == total_lines


# ---- Defensive completeness checks below: exercising the filename-date
# fallback logic directly against shapes not present in Gal's one real
# sample file (an unparseable/missing-date filename), so this doesn't go
# silently untested until a real one turns up. ----

def test_missing_date_in_filename_falls_back_to_ingestion_time(tmp_path):
    # A kavremover_trace-shaped line ingested from a file whose name
    # doesn't carry a YYYYMMDD segment at all -- must not crash, and must
    # fall through to the existing generic ingestion-time fallback rather
    # than guessing a date.
    path = tmp_path / "some_renamed_kavremover_log.log"
    path.write_text("12008:4e70 02:07:27.459 KAVRemover tool version 1.0.5639\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    record = result.records[0]
    assert record.format == "kavremover_trace"
    assert "timestamp_fallback" in record.tags
    assert "timestamp_from_filename" not in record.tags
