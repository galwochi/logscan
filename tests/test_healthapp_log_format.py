"""Tests for healthapp_step_log_row support (US-88, 2026-09-04), per Gal:
real `HealthApp.tar.gz` upload (containing the real `HealthApp.log`) plus
a fresh logscan.log and 2 Log Explorer screenshots of v4.9.133 showing
every HealthApp row landing at Severity: UNKNOWN, then directly: "and new
US for health app logs" (the same "open a US" treatment already given to
BGL/authentication/Proxifier logs in this session).

Real data: Gal's complete uploaded `HealthApp.log` is 253,395 real lines
from the public HealthApp (Huawei step-counter Android app) dataset.
253,394 of 253,395 lines match `<timestamp>|<component>|<pid>|<message>`
(the 1 real exception is a single line with 121 leading NUL bytes before
its real content -- genuine file corruption, confirmed by inspecting the
raw bytes, correctly left unrecognized rather than force-matched).

Timestamp has a real, disclosed split: 195,480 lines have a well-formed
8-digit date (e.g. `20171223-22:15:29:606`); 57,914 lines have a
genuinely TRUNCATED 6-digit date (e.g. `201811-0:0:0:190`) -- real
upstream data corruption in the public dataset, captured into a separate
`malformed_timestamp` group so it can never reach `_parse_timestamp()`
and get misparsed into a fabricated date.

Severity has no native field, but 7 real, closed message templates
account for every real fail/error line in the complete file (1,704 of
253,395) -- see normalizer.py's own comment for the full breakdown.

Real lines used below (verbatim, from the real uploaded file):
  20171223-22:15:29:606|Step_LSC|30002312|onStandStepChanged 3579
  20171223-22:19:58:428|HiH_HiBroadcastUtil|30002312|sendSyncFailedBroadcast
  20171224-11:43:24:716|Step_ReportController|30002312|FAILED_SCREEN_OFF block report
  201811-0:0:0:190|Step_LSC|30002312|processHandleBroadcastAction action:android.intent.action.TIME_TICK

Run with: python -m pytest tests/ -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

_REAL_LOG_TEXT = (
    "20171223-22:15:29:606|Step_LSC|30002312|onStandStepChanged 3579\n"
    "20171223-22:19:58:428|HiH_HiBroadcastUtil|30002312|sendSyncFailedBroadcast\n"
    "20171224-11:43:24:716|Step_ReportController|30002312|FAILED_SCREEN_OFF block report\n"
    "201811-0:0:0:190|Step_LSC|30002312|processHandleBroadcastAction action:android.intent.action.TIME_TICK\n"
)


@pytest.fixture
def healthapp_log_file(tmp_path):
    path = tmp_path / "HealthApp.log"
    path.write_bytes(_REAL_LOG_TEXT.encode("utf-8"))
    return str(path)


def test_no_record_is_dropped(healthapp_log_file):
    result = ingest_file(healthapp_log_file)
    assert not result.error
    assert len(result.records) == 4


def test_all_rows_are_recognized(healthapp_log_file):
    result = ingest_file(healthapp_log_file)
    data_records = [r for r in result.records if r.format == "healthapp_step_log_row"]
    assert len(data_records) == 4


def test_ordinary_line_gets_info_severity(healthapp_log_file):
    result = ingest_file(healthapp_log_file)
    row = next(
        r for r in result.records
        if r.format == "healthapp_step_log_row" and "onStandStepChanged" in r.message
    )
    assert row.severity.value == "INFO"
    assert row.message == "[Step_LSC] onStandStepChanged 3579"


def test_sendsyncfailedbroadcast_gets_warn_severity(healthapp_log_file):
    result = ingest_file(healthapp_log_file)
    row = next(
        r for r in result.records
        if r.format == "healthapp_step_log_row" and "sendSyncFailedBroadcast" in r.message
    )
    assert row.severity.value == "WARN"


def test_failed_screen_off_gets_warn_severity(healthapp_log_file):
    result = ingest_file(healthapp_log_file)
    row = next(
        r for r in result.records
        if r.format == "healthapp_step_log_row" and "FAILED_SCREEN_OFF" in r.message
    )
    assert row.severity.value == "WARN"


def test_well_formed_timestamp_is_parsed_not_fallback(healthapp_log_file):
    result = ingest_file(healthapp_log_file)
    row = next(
        r for r in result.records
        if r.format == "healthapp_step_log_row" and "onStandStepChanged" in r.message
    )
    assert "timestamp_fallback" not in row.tags
    assert row.timestamp is not None
    assert row.timestamp.year == 2017
    assert row.timestamp.month == 12
    assert row.timestamp.day == 23


def test_malformed_6_digit_date_falls_back_honestly(healthapp_log_file):
    # Real truncated-date line -- must NOT get a fabricated date (e.g.
    # strptime misparsing "201811" as 2018-01-01).
    result = ingest_file(healthapp_log_file)
    row = next(
        r for r in result.records
        if r.format == "healthapp_step_log_row" and "TIME_TICK" in r.message
    )
    assert "timestamp_fallback" in row.tags


def test_file_is_no_longer_100_percent_reference_file_tagged(healthapp_log_file):
    result = ingest_file(healthapp_log_file)
    assert not any("reference_file" in r.tags for r in result.records)


def test_corrupted_nul_prefixed_line_stays_unrecognized(tmp_path):
    # Real corruption from the complete uploaded file -- a real line
    # (deep in the file, not at the very start) with 121 leading NUL
    # bytes before its real content. Placed after an ordinary real line
    # here so the file's OWN start looks like ordinary text -- a NUL
    # cluster at the very start of the file instead triggers this
    # project's separate, already-existing whole-file binary-content
    # skip (US-29), which is the correct behavior for an actually-binary
    # file but not what this test is checking (a real, mostly-text
    # HealthApp.log with one corrupted line in the middle, confirmed
    # against the complete real 253,395-line upload, which ingests all
    # 253,395 lines with 0 error and only this one line unrecognized).
    # Padded past _BINARY_SNIFF_SAMPLE_BYTES (8192 bytes, ingest_pipeline.py)
    # with ordinary real lines first -- this project's binary-content
    # sniff (US-29) only samples the file's first 8192 bytes, and the
    # real 253,395-line file's own NUL bytes sit far past that, so a
    # realistic test needs the same "not actually near the start" shape.
    path = tmp_path / "HealthApp.log"
    padding = "20171223-22:15:29:606|Step_LSC|30002312|onStandStepChanged 3579\n" * 150
    corrupted = (
        padding
        + "\x00" * 121
        + "20181219-19:39:28:633|Step_StaticReceiver|30002312|onReceive action: android.intent.action.BOOT_COMPLETED\n"
    )
    path.write_bytes(corrupted.encode("utf-8"))
    result = ingest_file(str(path))
    assert not result.error
    unrecognized = [r for r in result.records if r.format == "unrecognized"]
    assert len(unrecognized) == 1


def test_malformed_line_stays_unrecognized_not_guessed(tmp_path):
    path = tmp_path / "synthetic_healthapp.log"
    path.write_text("not a real healthapp line at all\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"
