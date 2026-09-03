"""Tests for US-79 (2026-09-02): Log Explorer column-header click-to-sort.

Real evidence/design history (see claude/us-79-explorer-column-header-
sorting-notes.md): Gal asked "Please open US to add support in sorting per
any log lines tabs such as time/source/name etc. in log explorer section",
then resolved the central client-vs-server design question with "re sort
of the same page not rerun the query" -- i.e. clicking a column header
re-sorts the currently-loaded page of results (self._rows) in place; it
must NEVER trigger a new SearchService query with a different ORDER BY.

These tests exercise the real MainWindow/ExplorerView/SearchService stack
(same pattern as test_explorer_filters.py), plus a couple of pure unit
tests directly against ExplorerView._apply_sort()/_sort_key_for_column()
for the severity-rank behavior, which is easiest to pin down without a
full ingest.

Run with: python -m pytest tests/test_explorer_column_sort.py -v
"""

from PySide6.QtCore import Qt

from logscan_desktop_app.main_window import MainWindow
from logscan_desktop_app.views.explorer_view import (
    ExplorerView,
    _DisplayRow,
    _SEVERITY_SORT_RANK,
)


# hdfs_v2_log4j_style_no_thread shape ("TIMESTAMP LEVEL logger: message") --
# used (rather than the dash-separated skybox_level_dash shape other tests
# in this suite use) specifically because its `level` group is the full
# TRACE|DEBUG|INFO|WARN|ERROR|FATAL set; skybox_level_dash's does NOT
# include FATAL, which this file's severity-rank tests need a real example
# of (verified directly: a FATAL line through skybox_level_dash comes back
# severity=UNKNOWN, not a FATAL-vs-severity-rank bug -- just the wrong
# format choice for this test's purpose).
_SAMPLE_LOG = """\
2026-08-11 09:14:00,000 INFO app.Component: starting up
2026-08-11 09:14:01,000 WARN app.Component: low disk space
2026-08-11 09:14:02,000 ERROR app.Component: java.lang.Exception: timeout calling gateway
2026-08-11 09:14:03,000 FATAL app.Component: out of memory, shutting down
2026-08-11 09:14:04,000 INFO app.Component: request served
"""

_WAIT_TIMEOUT_MS = 15000


def _ingest(win, qtbot, tmp_path, name="sample.log", content=_SAMPLE_LOG):
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    win._views["add-logs"].ingest_paths([str(path)])
    qtbot.waitUntil(lambda: win.search_service.has_any_records(), timeout=_WAIT_TIMEOUT_MS)
    return str(path)


def _wait_for_search(qtbot, explorer, timeout=_WAIT_TIMEOUT_MS):
    qtbot.waitUntil(lambda: not explorer._search_in_flight, timeout=timeout)


def _column_values(explorer, column_index):
    table = explorer.results_table
    return [table.item(r, column_index).text() for r in range(table.rowCount())]


def test_clicking_severity_header_sorts_by_real_severity_rank_not_alphabetically(qtbot, tmp_path):
    # Alphabetical order would be ERROR, FATAL, INFO, WARN -- real rank
    # order (ascending, low to high) is INFO, WARN, ERROR, FATAL. This is
    # the whole reason _SEVERITY_SORT_RANK exists instead of reusing a
    # plain text sort or SEVERITY_OPTIONS.
    win = MainWindow()
    qtbot.addWidget(win)
    _ingest(win, qtbot, tmp_path)
    explorer = win._views["explorer"]
    _wait_for_search(qtbot, explorer)

    explorer._on_header_clicked(1)  # Severity column, ascending

    severities = _column_values(explorer, 1)
    ranks = [_SEVERITY_SORT_RANK[s] for s in severities]
    assert ranks == sorted(ranks)
    assert severities[0] == "INFO"
    assert severities[-1] == "FATAL"


def test_clicking_same_header_twice_toggles_ascending_then_descending(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    _ingest(win, qtbot, tmp_path)
    explorer = win._views["explorer"]
    _wait_for_search(qtbot, explorer)

    explorer._on_header_clicked(1)
    ascending_first = _column_values(explorer, 1)
    assert explorer._sort_ascending is True

    explorer._on_header_clicked(1)
    descending = _column_values(explorer, 1)
    assert explorer._sort_ascending is False
    assert descending == list(reversed(ascending_first))


def test_clicking_a_different_header_switches_column_and_resets_to_ascending(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    _ingest(win, qtbot, tmp_path)
    explorer = win._views["explorer"]
    _wait_for_search(qtbot, explorer)

    explorer._on_header_clicked(1)  # Severity, ascending
    explorer._on_header_clicked(1)  # Severity, descending
    assert explorer._sort_column == 1
    assert explorer._sort_ascending is False

    explorer._on_header_clicked(2)  # Source -- a different column
    assert explorer._sort_column == 2
    assert explorer._sort_ascending is True


def test_sorting_by_source_is_case_insensitive_text_order(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    _ingest(win, qtbot, tmp_path, name="Zebra.log", content="2026-08-11 09:14:00,000 INFO - one\n")
    _ingest(win, qtbot, tmp_path, name="apple.log", content="2026-08-11 09:14:00,000 INFO - two\n")
    explorer = win._views["explorer"]
    _wait_for_search(qtbot, explorer)

    explorer._on_header_clicked(2)  # Source, ascending

    sources = _column_values(explorer, 2)
    assert sources == sorted(sources, key=str.lower)


def test_a_new_search_reapplies_the_active_sort_instead_of_resetting_it(qtbot, tmp_path):
    # The actual point of Gal's "re sort of the same page" instruction --
    # _show_results() must re-apply whatever sort is active to each fresh
    # page of results, not just the page open when the header was clicked.
    win = MainWindow()
    qtbot.addWidget(win)
    _ingest(win, qtbot, tmp_path)
    explorer = win._views["explorer"]
    _wait_for_search(qtbot, explorer)

    explorer._on_header_clicked(1)  # Severity, ascending
    assert explorer._sort_column == 1

    # Re-run the same query (e.g. a filter checkbox toggled) -- this goes
    # through _show_results() again with a fresh page of records.
    explorer._run_search()
    _wait_for_search(qtbot, explorer)

    severities = _column_values(explorer, 1)
    ranks = [_SEVERITY_SORT_RANK[s] for s in severities]
    assert ranks == sorted(ranks), "the active sort must survive a re-search, not reset to newest-first"


def test_no_column_is_sorted_by_default_natural_result_order_is_preserved(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    _ingest(win, qtbot, tmp_path)
    explorer = win._views["explorer"]
    _wait_for_search(qtbot, explorer)

    assert explorer._sort_column is None
    # SearchService's own newest-first ORDER BY is untouched -- confirms
    # this feature never re-runs the query with a different ORDER BY.
    timestamps = _column_values(explorer, 0)
    assert timestamps == sorted(timestamps, reverse=True)


def test_apply_sort_by_timestamp_orders_rows_chronologically():
    explorer = ExplorerView.__new__(ExplorerView)
    explorer._rows = [
        _DisplayRow(None, None, "2026-08-11 09:14:02.000", False, "INFO", "b.log", "b.log", "second", None, True),
        _DisplayRow(None, None, "2026-08-11 09:14:00.000", False, "INFO", "a.log", "a.log", "first", None, True),
        _DisplayRow(None, None, "2026-08-11 09:14:01.000", False, "INFO", "c.log", "c.log", "middle", None, True),
    ]
    explorer._sort_column = 0
    explorer._sort_ascending = True

    ExplorerView._apply_sort(explorer)

    assert [row.message for row in explorer._rows] == ["first", "middle", "second"]


def test_apply_sort_by_severity_groups_unknown_and_na_together_last():
    explorer = ExplorerView.__new__(ExplorerView)
    explorer._rows = [
        _DisplayRow(None, None, "t", False, "N/A", "s", "s", "na-row", None, True),
        _DisplayRow(None, None, "t", False, "ERROR", "s", "s", "error-row", None, True),
        _DisplayRow(None, None, "t", False, "UNKNOWN", "s", "s", "unknown-row", None, True),
        _DisplayRow(None, None, "t", False, "INFO", "s", "s", "info-row", None, True),
    ]
    explorer._sort_column = 1
    explorer._sort_ascending = True

    ExplorerView._apply_sort(explorer)

    ordered = [row.message for row in explorer._rows]
    assert ordered[0] == "info-row"
    assert ordered[1] == "error-row"
    # N/A and UNKNOWN both rank last (6) -- stable sort keeps their
    # original relative order (na-row was listed before unknown-row above).
    assert set(ordered[2:]) == {"na-row", "unknown-row"}


def test_sort_indicator_is_shown_and_updated_on_header_click(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    _ingest(win, qtbot, tmp_path)
    explorer = win._views["explorer"]
    _wait_for_search(qtbot, explorer)

    header = explorer.results_table.horizontalHeader()
    assert header.isSortIndicatorShown()

    explorer._on_header_clicked(0)
    assert header.sortIndicatorSection() == 0
    assert header.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder

    explorer._on_header_clicked(0)
    assert header.sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
