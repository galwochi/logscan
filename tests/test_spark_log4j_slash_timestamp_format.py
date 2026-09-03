"""Tests for the v4.9.23 spark_log4j_slash_timestamp fix.

Gal, immediately after uploading the Hadoop container log used to build the
log4j_style_level_bracket_thread fix, uploaded a SECOND real Hadoop/YARN
container log from a different application
(container_1440487435730_0039_01_0000151.log) -- a Spark executor's
stdout/stderr. It turned out to be a genuinely different shape: Spark's own
default log4j.properties layout uses a 2-digit-year, slash-separated
timestamp with NO "[thread]" bracket at all:

    15/09/01 18:14:40 INFO executor.CoarseGrainedExecutorBackend: Registered signal handlers for [TERM, HUP, INT]
    15/09/01 18:19:50 ERROR executor.CoarseGrainedExecutorBackend: Driver 10.10.18.32:65488 disassociated! Shutting down.

Root cause: no existing LOG_FORMATS pattern matched this shape (confirmed by
ingesting the real file before this fix: 488/488 lines came back
format="unrecognized", severity=UNKNOWN). Fix: one new
`spark_log4j_slash_timestamp` pattern, plus one new normalizer.py
_TIMESTAMP_FORMATS entry ("%y/%m/%d %H:%M:%S") since no existing format
covered a 2-digit slash-separated date.

These tests ingest real excerpted lines from Gal's own uploaded file (not
hand-built objects, per this project's usual "real bug caught via real
data" convention).

Run with: python -m pytest tests/test_spark_log4j_slash_timestamp_format.py -v
"""

from logscan_desktop_app.ingest_pipeline import ingest_file

# Real lines, verbatim, from Gal's own uploaded
# container_1440487435730_0039_01_0000151.log, including the SLF4J banner
# lines that legitimately have no timestamp of their own (they precede any
# real log line, so there's nothing for parser_layer.py's continuation
# heuristic to fold them into either -- they should stay standalone
# "unrecognized" records, same as before this fix, not get force-matched).
_SPARK_EXECUTOR_LOG = (
    "SLF4J: Class path contains multiple SLF4J bindings.\n"
    "SLF4J: Actual binding is of type [org.slf4j.impl.Log4jLoggerFactory]\n"
    "15/09/01 18:14:40 INFO executor.CoarseGrainedExecutorBackend: "
    "Registered signal handlers for [TERM, HUP, INT]\n"
    "15/09/01 18:14:42 INFO storage.DiskBlockManager: Created local directory at "
    "/opt/hdfs/nodemanager/usercache/yxsu/appcache/application_1440487435730_0039/"
    "blockmgr-fd0cece4-fcf5-4808-800f-3d520a9e96b3\n"
    "15/09/01 18:19:50 ERROR executor.CoarseGrainedExecutorBackend: "
    "Driver 10.10.18.32:65488 disassociated! Shutting down.\n"
)


def _ingest(tmp_path, name, content):
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return ingest_file(str(path))


def test_spark_log_lines_get_their_real_severity_not_unknown(tmp_path):
    result = _ingest(tmp_path, "container_1440487435730_0039_01_0000151.log", _SPARK_EXECUTOR_LOG)

    assert not result.error
    assert len(result.records) == 5
    assert [r.severity.value for r in result.records] == [
        "UNKNOWN", "UNKNOWN", "INFO", "INFO", "ERROR",
    ]


def test_spark_log_matched_lines_are_no_longer_tagged_unrecognized(tmp_path):
    result = _ingest(tmp_path, "container_1440487435730_0039_01_0000151.log", _SPARK_EXECUTOR_LOG)
    assert [r.format for r in result.records] == [
        "unrecognized",
        "unrecognized",
        "spark_log4j_slash_timestamp",
        "spark_log4j_slash_timestamp",
        "spark_log4j_slash_timestamp",
    ]


def test_spark_log_slf4j_banner_lines_stay_unrecognized_not_force_matched(tmp_path):
    # Confirms this fix doesn't over-match -- the two SLF4J lines have no
    # timestamp/level of their own and must remain standalone unrecognized
    # records, exactly as before this fix.
    result = _ingest(tmp_path, "container_1440487435730_0039_01_0000151.log", _SPARK_EXECUTOR_LOG)
    assert result.records[0].message == "SLF4J: Class path contains multiple SLF4J bindings."
    assert result.records[0].severity.value == "UNKNOWN"


def test_spark_log_two_digit_year_timestamp_parses_to_the_correct_full_year(tmp_path):
    result = _ingest(tmp_path, "container_1440487435730_0039_01_0000151.log", _SPARK_EXECUTOR_LOG)
    ts = result.records[2].timestamp
    assert ts is not None
    assert (ts.year, ts.month, ts.day, ts.hour, ts.minute, ts.second) == (2015, 9, 1, 18, 14, 40)


def test_spark_log_error_message_with_embedded_colon_is_not_truncated(tmp_path):
    # The ERROR line's message itself contains a colon ("10.10.18.32:65488")
    # right after the logger name's own colon -- confirms `logger` (\S+)
    # stops at the first whitespace-delimited token instead of the message
    # parser mistaking the second colon for the logger/message boundary.
    result = _ingest(tmp_path, "container_1440487435730_0039_01_0000151.log", _SPARK_EXECUTOR_LOG)
    error_record = result.records[4]
    assert error_record.severity.value == "ERROR"
    assert error_record.message == "Driver 10.10.18.32:65488 disassociated! Shutting down."


def test_spark_log_severity_counts_tally_correctly(tmp_path):
    result = _ingest(tmp_path, "container_1440487435730_0039_01_0000151.log", _SPARK_EXECUTOR_LOG)
    assert result.severity_counts == {"UNKNOWN": 2, "INFO": 2, "ERROR": 1}


# ==== End-to-end: the real ERROR record must be findable via the UI, not just parsed ====

def test_spark_log_error_record_is_findable_via_severity_filter(qtbot, tmp_path):
    from logscan_desktop_app.main_window import MainWindow

    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]

    path = tmp_path / "container_1440487435730_0039_01_0000151.log"
    path.write_text(_SPARK_EXECUTOR_LOG, encoding="utf-8")
    win._views["add-logs"].ingest_paths([str(path)])
    qtbot.waitUntil(lambda: win.search_service.count() == 5, timeout=15000)

    # US-77 (2026-09-02, per Gal's chosen "Exclude fallback rows from
    # ranking" fix): Log Explorer's default (no-filter) view no longer
    # shows timestamp_fallback rows -- the 2 SLF4J banner lines have no
    # timestamp of their own (see
    # test_spark_log_slf4j_banner_lines_stay_unrecognized_not_force_matched
    # above), so only the 3 real, timestamped rows (2 INFO + 1 ERROR) show
    # by default now, not all 5. All 5 are still stored (search_service.
    # count() == 5, asserted above) and the 2 banner lines remain
    # reachable via the "Inferred timestamp" tag checkbox, same as
    # test_tag_checkbox_filters_to_inferred_timestamp_rows_only in
    # test_explorer_filters.py.
    assert explorer.results_table.rowCount() == 3

    for sev, checkbox in explorer._severity_checks.items():
        checkbox.setChecked(sev == "ERROR")
    assert explorer.results_table.rowCount() == 1
