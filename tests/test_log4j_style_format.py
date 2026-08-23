"""Tests for the v4.9.23 log4j-style-format fix (Python `logging` module
default output AND classic log4j PatternLayout, both "TIMESTAMP[,fraction]
LEVEL [thread] logger: message").

Gal, while investigating the v4.9.22 Zookeeper severity mystery, ingested
LogScan's own diagnostic log (logscan.log) as a data source -- a real
stress test -- and spotted its own WARNING lines showing severity=UNKNOWN
too:

    2026-08-17 20:32:46 WARNING [MainThread] logscan.logscan_desktop_app.views.dashboard_view: Dashboard: rebuilt in 1.193s (9 issues, 5 sources, 1 alerts, truncated=True)

He then uploaded a real Hadoop YARN container log
(container_1445062781478_0011_01_000001.log) which turned out to be the
exact same underlying shape, just with a Java/log4j-style fractional
timestamp instead of Python's fraction-less one:

    2015-10-17 15:40:45,929 WARN [ResponseProcessor for block BP-1347369012-10.190.173.170-1444972147527:blk_1073742514_1708] org.apache.hadoop.hdfs.DFSClient: DFSOutputStream ResponseProcessor exception  for block BP-1347369012-10.190.173.170-1444972147527:blk_1073742514_1708

Root cause (both cases): no existing LOG_FORMATS pattern matched this
shape. The comma-fraction-requiring skybox_*/zookeeper_* patterns don't
match the fraction-less Python case, and none of the existing patterns
tolerate "[thread] logger:" appearing directly after LEVEL either way --
so every line fell straight through to format="unrecognized", which
(same root cause class as the v4.9.22 Zookeeper fix) makes
normalizer.py's severity always Severity.UNKNOWN.

Fix: one new `log4j_style_level_bracket_thread` pattern covers both real
files -- its timestamp's `,fraction` is optional so it matches Python's
no-fraction format and log4j's millisecond-fraction format alike, and its
`level` alternation includes both Python's own names (WARNING/CRITICAL)
and the more common WARN/FATAL spellings log4j and others use.

These tests ingest real excerpted lines from both of Gal's own uploaded
files (not hand-built objects, per this project's usual "real bug caught
via real data" convention).

Run with: python -m pytest tests/test_log4j_style_format.py -v
"""

from logscan_desktop_app.ingest_pipeline import ingest_file

# Real lines, verbatim, from Gal's own uploaded logscan.log (Python
# `logging`, no fractional seconds).
_PYTHON_LOGGING_LOG = (
    "2026-08-17 20:32:45 INFO    [Dummy-212] logscan.logscan_desktop_app.ingest_worker: "
    "Ingest finished: C:/Users/galwo/OneDrive/Documents/Log_examples/application_1445182159119_0015/"
    "container_1445182159119_0015_01_000008.log -- 33 records in 0.01s (0 warnings)\n"
    "2026-08-17 20:32:46 WARNING [MainThread] logscan.logscan_desktop_app.views.dashboard_view: "
    "Dashboard: rebuilt in 1.193s (9 issues, 5 sources, 1 alerts, truncated=True)\n"
)

# Real lines, verbatim, from Gal's own uploaded Hadoop YARN container log
# (log4j, WITH fractional seconds, and a thread name that itself contains
# spaces and colons -- "ResponseProcessor for block BP-...:blk_...").
_HADOOP_CONTAINER_LOG = (
    "2015-10-17 15:37:56,547 INFO [main] org.apache.hadoop.mapreduce.v2.app.MRAppMaster: "
    "Created MRAppMaster for application appattempt_1445062781478_0011_000001\n"
    "2015-10-17 15:40:45,929 WARN [ResponseProcessor for block "
    "BP-1347369012-10.190.173.170-1444972147527:blk_1073742514_1708] "
    "org.apache.hadoop.hdfs.DFSClient: DFSOutputStream ResponseProcessor exception  "
    "for block BP-1347369012-10.190.173.170-1444972147527:blk_1073742514_1708\n"
)


def _ingest(tmp_path, name, content):
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return ingest_file(str(path))


# ==== Python `logging` module format (no fractional seconds) ====

def test_python_logging_lines_get_their_real_severity_not_unknown(tmp_path):
    result = _ingest(tmp_path, "logscan.log", _PYTHON_LOGGING_LOG)

    assert not result.error
    assert len(result.records) == 2
    assert [r.severity.value for r in result.records] == ["INFO", "WARN"]


def test_python_logging_lines_are_no_longer_tagged_unrecognized(tmp_path):
    result = _ingest(tmp_path, "logscan.log", _PYTHON_LOGGING_LOG)
    assert [r.format for r in result.records] == [
        "log4j_style_level_bracket_thread",
        "log4j_style_level_bracket_thread",
    ]


def test_python_logging_timestamp_parses_correctly_with_no_fractional_seconds(tmp_path):
    result = _ingest(tmp_path, "logscan.log", _PYTHON_LOGGING_LOG)
    ts = result.records[0].timestamp
    assert ts is not None
    assert (ts.year, ts.month, ts.day, ts.hour, ts.minute, ts.second) == (2026, 8, 17, 20, 32, 45)


def test_python_logging_message_is_extracted_without_the_logger_prefix(tmp_path):
    result = _ingest(tmp_path, "logscan.log", _PYTHON_LOGGING_LOG)
    assert result.records[1].message == (
        "Dashboard: rebuilt in 1.193s (9 issues, 5 sources, 1 alerts, truncated=True)"
    )


def test_python_logging_severity_counts_tally_correctly(tmp_path):
    result = _ingest(tmp_path, "logscan.log", _PYTHON_LOGGING_LOG)
    assert result.severity_counts == {"INFO": 1, "WARN": 1}


# ==== Hadoop/log4j format (WITH fractional seconds, nested-punctuation thread name) ====

def test_hadoop_container_log_lines_get_their_real_severity_not_unknown(tmp_path):
    result = _ingest(tmp_path, "container_1445062781478_0011_01_000001.log", _HADOOP_CONTAINER_LOG)

    assert not result.error
    assert len(result.records) == 2
    assert [r.severity.value for r in result.records] == ["INFO", "WARN"]


def test_hadoop_container_log_lines_are_no_longer_tagged_unrecognized(tmp_path):
    result = _ingest(tmp_path, "container_1445062781478_0011_01_000001.log", _HADOOP_CONTAINER_LOG)
    assert [r.format for r in result.records] == [
        "log4j_style_level_bracket_thread",
        "log4j_style_level_bracket_thread",
    ]


def test_hadoop_container_log_timestamp_parses_correctly_with_fractional_seconds(tmp_path):
    result = _ingest(tmp_path, "container_1445062781478_0011_01_000001.log", _HADOOP_CONTAINER_LOG)
    ts = result.records[1].timestamp
    assert ts is not None
    assert (ts.year, ts.month, ts.day, ts.hour, ts.minute, ts.second) == (2015, 10, 17, 15, 40, 45)


def test_hadoop_container_log_thread_with_spaces_and_colons_does_not_break_the_match(tmp_path):
    # The WARN line's thread name is itself "ResponseProcessor for block
    # BP-...:blk_..." -- spaces and colons inside the [thread] brackets.
    # Confirms the message field starts at the real "logger:" boundary,
    # not somewhere inside the thread name.
    result = _ingest(tmp_path, "container_1445062781478_0011_01_000001.log", _HADOOP_CONTAINER_LOG)
    warn_record = result.records[1]
    assert warn_record.severity.value == "WARN"
    assert warn_record.message == (
        "DFSOutputStream ResponseProcessor exception  "
        "for block BP-1347369012-10.190.173.170-1444972147527:blk_1073742514_1708"
    )


def test_hadoop_container_log_severity_counts_tally_correctly(tmp_path):
    result = _ingest(tmp_path, "container_1445062781478_0011_01_000001.log", _HADOOP_CONTAINER_LOG)
    assert result.severity_counts == {"INFO": 1, "WARN": 1}


# ==== End-to-end: real WARN records must be findable via the UI, not just parsed ====

def test_log4j_style_warn_records_are_findable_via_severity_filter(qtbot, tmp_path):
    from logscan_desktop_app.main_window import MainWindow

    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]

    path = tmp_path / "logscan.log"
    path.write_text(_PYTHON_LOGGING_LOG, encoding="utf-8")
    win._views["add-logs"].ingest_paths([str(path)])
    qtbot.waitUntil(lambda: win.search_service.count() == 2, timeout=15000)

    assert explorer.results_table.rowCount() == 2

    for sev, checkbox in explorer._severity_checks.items():
        checkbox.setChecked(sev == "WARN")
    assert explorer.results_table.rowCount() == 1
