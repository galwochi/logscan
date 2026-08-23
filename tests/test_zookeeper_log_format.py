"""Tests for the v4.9.22 Zookeeper log-format fix.

Gal, after uploading a real Zookeeper.log (74,380 lines): "hi the
zookeeper logs aren't parsed correctly. Need to find a way to catch the
warning and errors lines in their logs."

Root cause: Zookeeper's server log format is:

    TIMESTAMP - LEVEL  [context] - message

e.g.:

    2015-07-29 17:41:41,536 - INFO  [main:QuorumPeerConfig@101] - Reading configuration from: /etc/zookeeper/conf/zoo.cfg
    2015-07-29 17:41:41,733 - WARN  [WorkerSender[myid=1]:QuorumCnxManager@368] - Cannot open channel to 2 at election address /10.10.34.12:3888
    2015-07-29 19:54:21,146 - ERROR [CommitProcessor:1:NIOServerCnxn@180] - Unexpected Exception:

No pattern in `_vendored_ingestion/_vendored_parsers.py`'s LOG_FORMATS
matched this shape (the closest, skybox_level_dash, requires the level
immediately after the timestamp with no "- " in between, and has no
bracket-context group). So every Zookeeper line fell through to
`format="unrecognized"` with `header_fields={}` in parser_layer.py --
which meant normalizer.py's `severity=_normalize_severity(header.get
("level"))` was ALWAYS `Severity.UNKNOWN`, no matter what the raw line
actually said, hiding every real WARN/ERROR from Log Explorer's severity
filter, the Dashboard, Issues clustering, and Alert Center alike.

Fix: added a new `zookeeper_dash_level_bracket_context` pattern (see
that name in _vendored_parsers.py for the full root-cause writeup and
why its `context` group uses greedy `.+` rather than `[^\\]]*` -- that's
what lets it correctly handle Zookeeper's own nested-bracket context
values like "WorkerSender[myid=1]:QuorumCnxManager@368").

These tests ingest real excerpted lines from Gal's actual uploaded
Zookeeper.log through the REAL pipeline (`ingest_file()`), not
hand-built objects -- same "real bug caught via real data" convention
as every other regression test in this project.

Run with: python -m pytest tests/test_zookeeper_log_format.py -v
"""

from logscan_desktop_app.ingest_pipeline import ingest_file

# Real lines, verbatim, from Gal's uploaded Zookeeper.log.
_ZOOKEEPER_LOG = (
    "2015-07-29 17:41:41,536 - INFO  [main:QuorumPeerConfig@101] - "
    "Reading configuration from: /etc/zookeeper/conf/zoo.cfg\n"
    "2015-07-29 17:41:41,733 - WARN  [WorkerSender[myid=1]:QuorumCnxManager@368] - "
    "Cannot open channel to 2 at election address /10.10.34.12:3888\n"
    "2015-07-29 19:54:21,146 - ERROR [CommitProcessor:1:NIOServerCnxn@180] - "
    "Unexpected Exception: \n"
)


def _ingest(tmp_path):
    path = tmp_path / "Zookeeper.log"
    path.write_text(_ZOOKEEPER_LOG, encoding="utf-8")
    return ingest_file(str(path))


def test_zookeeper_lines_get_their_real_severity_not_unknown(tmp_path):
    result = _ingest(tmp_path)

    assert not result.error
    assert len(result.records) == 3
    assert [r.severity.value for r in result.records] == ["INFO", "WARN", "ERROR"]


def test_zookeeper_lines_are_no_longer_tagged_unrecognized(tmp_path):
    result = _ingest(tmp_path)
    assert [r.format for r in result.records] == [
        "zookeeper_dash_level_bracket_context",
        "zookeeper_dash_level_bracket_context",
        "zookeeper_dash_level_bracket_context",
    ]


def test_zookeeper_timestamp_parses_correctly(tmp_path):
    result = _ingest(tmp_path)
    # "2015-07-29 17:41:41,536" -> a real, non-None parsed timestamp.
    assert result.records[0].timestamp is not None
    assert result.records[0].timestamp.year == 2015
    assert result.records[0].timestamp.month == 7
    assert result.records[0].timestamp.day == 29
    assert result.records[0].timestamp.hour == 17
    assert result.records[0].timestamp.minute == 41
    assert result.records[0].timestamp.second == 41


def test_zookeeper_message_is_extracted_without_the_header(tmp_path):
    result = _ingest(tmp_path)
    assert result.records[0].message == "Reading configuration from: /etc/zookeeper/conf/zoo.cfg"
    # The source line itself has a trailing space after "Exception:" before
    # the newline ("...Unexpected Exception: \n") -- the pipeline only
    # strips "\r\n" from raw lines (see watcher.py), never trailing
    # whitespace within the line, so that trailing space is preserved
    # faithfully in the extracted message rather than silently dropped.
    assert result.records[2].message == "Unexpected Exception: "


def test_zookeeper_nested_bracket_context_does_not_truncate_or_break_the_match(tmp_path):
    # The WARN line's context is itself "WorkerSender[myid=1]:QuorumCnxManager@368"
    # -- a nested [..] pair. A naive non-greedy/first-"]" pattern would have
    # truncated at "WorkerSender[myid=1]" and left the rest of the line
    # ("dangling" ":QuorumCnxManager@368] - message") unmatched, or matched
    # a wrong/incomplete message. Confirm the real message survived intact.
    result = _ingest(tmp_path)
    warn_record = result.records[1]
    assert warn_record.severity.value == "WARN"
    assert warn_record.message == "Cannot open channel to 2 at election address /10.10.34.12:3888"


def test_zookeeper_severity_counts_tally_correctly(tmp_path):
    result = _ingest(tmp_path)
    assert result.severity_counts == {"INFO": 1, "WARN": 1, "ERROR": 1}


# ==== End-to-end: real WARN/ERROR data must reach the UI, not just the
# parser (the whole point of Gal's request was to "catch" these in the app
# itself -- Log Explorer's severity filter, Dashboard, Issues, Alert Center). ====


def test_zookeeper_warn_and_error_records_are_findable_via_severity_filter(qtbot, tmp_path):
    from logscan_desktop_app.main_window import MainWindow

    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]

    path = tmp_path / "Zookeeper.log"
    path.write_text(_ZOOKEEPER_LOG, encoding="utf-8")
    win._views["add-logs"].ingest_paths([str(path)])
    qtbot.waitUntil(lambda: win.search_service.count() == 3, timeout=15000)

    # All three rows visible by default (no filter applied yet).
    assert explorer.results_table.rowCount() == 3

    # Isolate to only ERROR -- if severity were still UNKNOWN for these
    # records (the bug), this would show 0 rows instead of 1.
    for sev, checkbox in explorer._severity_checks.items():
        checkbox.setChecked(sev == "ERROR")
    assert explorer.results_table.rowCount() == 1

    for sev, checkbox in explorer._severity_checks.items():
        checkbox.setChecked(sev == "WARN")
    assert explorer.results_table.rowCount() == 1
