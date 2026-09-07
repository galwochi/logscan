"""End-to-end tests for US-14's Log Explorer filter panel + histogram,
wired through the real MainWindow/AddLogsView/ExplorerView/SearchService
stack (not SearchService in isolation -- see test_search_service.py for
that). These exercise the actual UI controls a person clicks: severity/
source/tag checkboxes, the time-range preset combo, the since/until
fields, and the histogram's drag-to-zoom -- confirming the histogram and
results table always show the same filtered window (AC1).

Run with: python -m pytest tests/ -v
"""

import logging

from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest

from logscan_desktop_app.ingest_pipeline import ingest_file
from logscan_desktop_app.main_window import MainWindow
from logscan_desktop_app.search_service import SearchService
from logscan_desktop_app.views.explorer_view import ExplorerView
from logscan_desktop_app.widgets import ContextLinesPanel

_SAMPLE_LOG = """\
2026-08-11 09:14:00,000 INFO - starting up
2026-08-11 09:14:01,000 INFO - connected to db
2026-08-11 09:14:02,000 ERROR - java.lang.Exception: timeout calling gateway
2026-08-11 09:14:03,000 WARN - retrying request
2026-08-11 09:14:04,000 INFO - request served
"""

_WAIT_TIMEOUT_MS = 15000


def _ingest(win, qtbot, tmp_path, name="sample.log", content=_SAMPLE_LOG):
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    win._views["add-logs"].ingest_paths([str(path)])
    qtbot.waitUntil(lambda: win.search_service.has_any_records(), timeout=_WAIT_TIMEOUT_MS)
    return str(path)


def _wait_for_search(qtbot, explorer, timeout=_WAIT_TIMEOUT_MS):
    """v4.9.116 (US-73 part 1): _run_search()/_start_search() are now
    genuinely async -- a call to _run_search() (directly, or indirectly
    via a checkbox/combo/text-box trigger) starts a SearchWorker and
    returns immediately, same as every other backgrounded worker in this
    codebase (IngestWorker, StoreWorker, ...). Tests that check
    results_table/histogram/match_count_label/_rows state right after
    triggering a search need to wait for it to actually land first --
    this is that wait, shared everywhere it's needed rather than
    reinvented per test. Waiting on `_search_in_flight` going back to
    False (not e.g. a fixed sleep) means this is exactly as fast as the
    real search is, and still catches a hang as a real test failure via
    qtbot's own timeout rather than a flaky race.

    US-84 (2026-09-03): also waits for `_sources_rebuilding`/
    `_sources_rebuild_pending` to settle -- `_rebuild_sources()` was
    converted to the same async shape this same day (see that method's
    own docstring), and it's what actually calls `_run_search()` on
    `ExplorerView.__init__`'s own first rebuild (and on every later
    `IngestedStore.resultsChanged`), from its OWN completion callback,
    not synchronously inline anymore. Checking `_search_in_flight` alone
    right after construction/a resultsChanged trigger would race: at that
    exact instant the sources fetch may still be in flight and
    `_run_search()` may not have been called yet at all, so
    `_search_in_flight` reads False not because the search finished but
    because it hasn't started -- `qtbot.waitUntil` would then return
    immediately on a false positive. Waiting on all three flags together
    closes that race: the combined condition only reads True once the
    whole "fetch fresh sources -> update selection -> run search" chain
    has genuinely settled."""
    qtbot.waitUntil(
        lambda: not explorer._sources_rebuilding
        and not explorer._sources_rebuild_pending
        and not explorer._search_in_flight,
        timeout=timeout,
    )


def test_filter_panel_hidden_until_real_data_exists(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    assert explorer.filter_panel.isHidden()
    assert explorer.histogram.isHidden()


def test_filter_panel_and_histogram_appear_once_data_is_ingested(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]

    _ingest(win, qtbot, tmp_path)
    qtbot.waitUntil(lambda: not explorer.filter_panel.isHidden(), timeout=_WAIT_TIMEOUT_MS)
    assert not explorer.histogram.isHidden()
    assert len(explorer.histogram._buckets) > 0


def test_unchecking_a_severity_narrows_the_table_and_histogram_together(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)

    assert explorer.results_table.rowCount() == 5

    for sev in ["FATAL", "WARN", "INFO"]:
        explorer._severity_checks[sev].setChecked(False)

    assert explorer.results_table.rowCount() == 1
    assert explorer.results_table.item(0, 1).text() == "ERROR"
    # The histogram was recomputed from the SAME filtered result set the
    # table shows -- exactly one record charted (AC1: stay in sync).
    assert sum(b.count for b in explorer.histogram._buckets) == 1


def test_unchecking_every_severity_shows_zero_results_not_everything(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)

    for sev in list(explorer._severity_checks):
        explorer._severity_checks[sev].setChecked(False)

    assert explorer.results_table.rowCount() == 0


def test_deselecting_a_source_filters_to_only_the_other_file(qtbot, tmp_path):
    # Updated 2026-08-13 alongside the "Choose sources..." popup dialog
    # (see explorer_view.py's SourcePickerDialog): the inline per-source
    # QCheckBox list (self._source_checks) is gone, replaced by a plain
    # self._selected_sources set that the dialog reads/writes. Driving the
    # set directly (rather than opening the real dialog) keeps this test
    # focused on ExplorerView's own filter behavior; the dialog's own
    # search/select-all/clear mechanics are covered separately below.
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    path_a = _ingest(win, qtbot, tmp_path, "a.log")
    _ingest(win, qtbot, tmp_path, "b.log", content="2026-08-11 09:15:00,000 INFO - from b\n")
    # _ingest()'s wait condition (has_any_records()) is already satisfied
    # after a.log -- wait for the actual total count so this doesn't race
    # ahead of b.log's own insert.
    qtbot.waitUntil(lambda: win.search_service.count() == 6, timeout=_WAIT_TIMEOUT_MS)
    qtbot.waitUntil(lambda: explorer.results_table.rowCount() == 6, timeout=_WAIT_TIMEOUT_MS)

    assert explorer.source_summary_label.text() == "All 2 sources"

    explorer._selected_sources.discard(path_a)
    explorer._run_search()

    assert explorer.results_table.rowCount() == 1
    assert explorer.results_table.item(0, 3).text() == "from b"


def test_source_picker_dialog_search_select_all_and_clear(qtbot, tmp_path):
    from logscan_desktop_app.views.explorer_view import SourcePickerDialog

    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    path_a = _ingest(win, qtbot, tmp_path, "alpha.log")
    path_b = _ingest(win, qtbot, tmp_path, "beta.log", content="2026-08-11 09:15:00,000 INFO - from beta\n")
    qtbot.waitUntil(lambda: win.search_service.count() == 6, timeout=_WAIT_TIMEOUT_MS)

    dialog = SourcePickerDialog(explorer._known_sources, explorer._selected_sources)
    qtbot.addWidget(dialog)
    assert dialog._checks[path_a].isChecked()
    assert dialog._checks[path_b].isChecked()

    # Filtering hides the non-matching checkbox but leaves its checked
    # state untouched underneath. isHidden() (not isVisible()) is the
    # right check here -- the dialog itself is never actually shown in
    # this test (no .show()/.exec()), so isVisible() would read False for
    # every descendant regardless of _apply_filter()'s own setVisible()
    # calls, same reasoning as this suite's existing filter_panel.isHidden()
    # checks.
    dialog.search_box.setText("alpha")
    assert not dialog._checks[path_a].isHidden()
    assert dialog._checks[path_b].isHidden()

    # Clear only affects the currently-visible (filtered) checkboxes.
    dialog._set_visible_checked(False)
    assert not dialog._checks[path_a].isChecked()
    assert dialog._checks[path_b].isChecked()

    # Clearing the filter and hitting Select all re-checks everything.
    dialog.search_box.setText("")
    dialog._set_visible_checked(True)
    assert dialog.selected_sources() == {path_a, path_b}


def test_choosing_sources_via_the_dialog_updates_the_summary_label_and_results(qtbot, tmp_path):
    from logscan_desktop_app.views.explorer_view import SourcePickerDialog

    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    path_a = _ingest(win, qtbot, tmp_path, "a.log")
    _ingest(win, qtbot, tmp_path, "b.log", content="2026-08-11 09:15:00,000 INFO - from b\n")
    qtbot.waitUntil(lambda: win.search_service.count() == 6, timeout=_WAIT_TIMEOUT_MS)
    qtbot.waitUntil(lambda: explorer.results_table.rowCount() == 6, timeout=_WAIT_TIMEOUT_MS)

    # Simulate what _open_source_picker() does after the dialog is
    # accepted, without popping a real modal window in the test process.
    dialog = SourcePickerDialog(explorer._known_sources, explorer._selected_sources)
    qtbot.addWidget(dialog)
    dialog._checks[path_a].setChecked(False)
    explorer._selected_sources = dialog.selected_sources()
    explorer._update_source_summary()
    explorer._run_search()

    assert explorer.source_summary_label.text() == "1 of 2 selected"
    assert explorer.results_table.rowCount() == 1
    assert explorer.results_table.item(0, 3).text() == "from b"


def test_query_box_enter_runs_a_real_text_search(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)

    explorer.search_box.setText("timeout")
    QTest.keyClick(explorer.search_box, Qt.Key.Key_Return)

    assert explorer.results_table.rowCount() == 1
    assert "timeout" in explorer.results_table.item(0, 3).text()


def test_invalid_query_shows_an_error_and_does_not_crash(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)

    explorer.search_box.setText("severity:ERROR AND")
    QTest.keyClick(explorer.search_box, Qt.Key.Key_Return)

    assert not explorer.query_error_label.isHidden()
    assert "AND" in explorer.query_error_label.text() or "search term" in explorer.query_error_label.text()


def test_invalid_query_on_the_memory_bypass_path_logs_it(qtbot, tmp_path, caplog):
    """v4.9.151: the ":memory:" synchronous QueryError branch in
    _start_search() used to catch and display the error with NO log line
    at all -- see search_service.py's _with_search_time_limit and this
    same file's real-database sibling test just below for the real
    evidence (Gal's own logscan.log showed the 90-second search time
    limit tripping four times with nothing in the log to explain why).
    Confirms this exact branch (every test in this file hits it by
    default, via conftest.py's `:memory:` fixture) now logs it too."""
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)

    caplog.set_level(logging.INFO, logger="logscan")
    caplog.clear()
    explorer.search_box.setText("severity:ERROR AND")
    QTest.keyClick(explorer.search_box, Qt.Key.Key_Return)

    matches = [r for r in caplog.records if "query_error shown to user" in r.message]
    assert matches, "the :memory: QueryError branch must log that it happened, not just show it on screen"


def test_time_preset_all_time_then_last_1_hour_narrows_results(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)

    assert explorer.time_preset_combo.currentText() == "All time"
    assert explorer.results_table.rowCount() == 5

    explorer.time_preset_combo.setCurrentText("Last 1 hour")
    # All 5 sample records fall within the last hour of the store's own
    # latest timestamp (they're seconds apart), so nothing is filtered
    # out -- but since/until should now be populated (not "All time").
    assert explorer._since is not None
    assert explorer._until is not None
    assert explorer.results_table.rowCount() == 5


def test_since_until_fields_show_a_short_readable_value_not_raw_microseconds(qtbot, tmp_path):
    # 2026-08-13 (AC per Gal: two screenshots of the since/until boxes
    # showing a nonsense "17.209182+00:00"). Root cause: a preset boundary
    # could carry a real record's sub-second timestamp, and plain
    # .isoformat() on that renders e.g. "...T14:52:17.209182+00:00" -- far
    # wider than the field, so QLineEdit (cursor always at the end after
    # setText()) scrolled to show only that unreadable tail. Both the
    # underlying value (_preset_bounds() itself, rounded to the minute) and
    # the display path (_set_time_range() -> _format_time_for_field(),
    # a second independent guard for the histogram drag-zoom path) are
    # covered here.
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)

    explorer.time_preset_combo.setCurrentText("Last 1 hour")

    for text in (explorer.since_input.text(), explorer.until_input.text()):
        assert "." not in text, f"since/until field shows sub-second precision: {text!r}"
        assert len(text) <= len("2026-08-12T14:52+00:00"), f"since/until field is unexpectedly long: {text!r}"


def test_histogram_drag_zoom_narrows_the_table_to_that_window(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)
    explorer.resize(1000, 700)

    total_before = explorer.results_table.rowCount()
    assert total_before == 5

    # Drag only the left third of the histogram -- should select the
    # earliest slice of the time window and narrow the table to it.
    width = explorer.histogram.width()
    QTest.mousePress(explorer.histogram, Qt.MouseButton.LeftButton, pos=QPointF(2, 40).toPoint())
    QTest.mouseMove(explorer.histogram, pos=QPointF(max(10, width // 4), 40).toPoint())
    QTest.mouseRelease(explorer.histogram, Qt.MouseButton.LeftButton, pos=QPointF(max(10, width // 4), 40).toPoint())

    assert explorer.time_preset_combo.currentText() == "Custom"
    assert explorer._since is not None
    assert explorer.results_table.rowCount() <= total_before
    # The table and histogram must agree on how many records are shown.
    assert explorer.results_table.rowCount() == sum(b.count for b in explorer.histogram._buckets)


def test_histogram_double_click_resets_zoom_back_to_all_time(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)
    explorer.resize(1000, 700)

    explorer.histogram.resetRequested.emit()  # equivalent to a double-click -- see histogram_widget tests for the gesture itself
    assert explorer.time_preset_combo.currentText() == "All time"
    assert explorer._since is None
    assert explorer._until is None
    assert explorer.results_table.rowCount() == 5


def test_since_until_fields_can_be_edited_directly(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)

    explorer.since_input.setText("2026-08-11T09:14:02")
    explorer.since_input.editingFinished.emit()

    assert explorer.time_preset_combo.currentText() == "Custom"
    assert explorer.results_table.rowCount() == 3  # 09:14:02, :03, :04


def test_tag_checkbox_filters_to_inferred_timestamp_rows_only(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(
        win,
        qtbot,
        tmp_path,
        "mixed.log",
        content="2026-08-11 09:14:02,884 ERROR - real timestamp line\nthis line has no recognizable format\n",
    )

    explorer._tag_checks["timestamp_fallback"].setChecked(True)
    assert explorer.results_table.rowCount() == 1
    assert explorer.results_table.item(0, 0).text().startswith("~ ")


# ==== _run_search() timing instrumentation (2026-08-12, AC per Gal:
# "still not responding" over a 155,017-record file in Log Explorer,
# right after the store-step freeze was already fixed). Couldn't be
# reproduced locally even at that scale -- every piece measured well
# under a second -- so this pins down that the new end-to-end timing log
# actually fires on every filter interaction, giving logscan.log real
# numbers from Gal's own machine if it happens again. ====

def test_run_search_logs_its_own_full_cycle_duration(qtbot, tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="logscan")
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)

    caplog.clear()
    explorer._severity_checks["INFO"].setChecked(False)  # any real filter change re-triggers _run_search()

    matches = [r for r in caplog.records if "_run_search:" in r.message]
    assert matches, "_run_search() should log its own full filter->search->render duration"


# ==== SearchWorker signal-delivery timing (2026-09-07, v4.9.148) -- see
# search_worker.py's own module docstring for the full real-evidence
# writeup: Gal's own logscan.log showed a 64.337s `_run_search` full
# cycle against only 1.622s of actual SQL time, with two controlled
# benchmarks against this codebase already ruling out the two most
# likely code-level causes at this project's own db scale. This confirms
# _on_ok()'s new "SearchWorker: signal delivery delay" log line actually
# fires on a real (non-":memory:", genuinely-async SearchWorker-backed)
# search, so the NEXT real log from Gal carries this breakdown too. ====

def test_on_ok_logs_signal_delivery_delay(qtbot, tmp_path, caplog, monkeypatch):
    # This new log line only fires on the genuinely-async SearchWorker
    # path -- the ":memory:" branch _start_search() takes for every OTHER
    # test in this suite (see conftest.py's autouse _isolated_logscan_db
    # fixture) returns before ever constructing a SearchWorker at all.
    # Overriding default_db_path to a real, isolated tmp_path file for
    # just this test exercises the real path, same as
    # test_search_worker.py's own tests already do directly against
    # SearchWorker.
    real_db_path = str(tmp_path / "explorer_real.db")
    monkeypatch.setattr("logscan_desktop_app.search_service.default_db_path", lambda: real_db_path)

    caplog.set_level(logging.INFO, logger="logscan")
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    assert explorer._search_service.db_path == real_db_path  # confirms the async worker path is in play
    _ingest(win, qtbot, tmp_path)

    caplog.clear()
    explorer._severity_checks["INFO"].setChecked(False)  # any real filter change re-triggers _run_search()
    _wait_for_search(qtbot, explorer)

    matches = [r for r in caplog.records if "signal delivery delay" in r.message]
    assert matches, "_on_ok() should log the emit -> callback signal delivery delay for every real search"


# ==== _on_row_clicked() timing instrumentation (2026-08-15, v4.9.8, AC per
# Gal: "again UI freezing for long seconds" -- a screenshot of Log Explorer
# frozen with a query and results already visible, right after v4.9.7's
# unfiltered-search fix. His own logscan.log proved that exact search
# itself was fast (0.119s), so whatever froze next happened somewhere
# AFTER search+render -- and clicking a row (this method) was, until now,
# completely uninstrumented, unlike _run_search() above. ====

def test_on_row_clicked_logs_its_own_full_cycle_duration(qtbot, tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="logscan")
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)

    caplog.clear()
    explorer._on_row_clicked(0, 0)

    matches = [r for r in caplog.records if "_on_row_clicked:" in r.message]
    assert matches, "_on_row_clicked() should log its own full click->detail duration"


def test_detail_panel_collapse_button_hides_content_but_keeps_header(qtbot, tmp_path):
    # 2026-08-13 (AC per Gal: "need to fix the bottom windows in log
    # explorer to be expandable and collapsible" -- confirmed via
    # follow-up question: "Whole panel needs a collapse"). The header
    # (heading + collapse button) must stay visible and clickable even
    # while collapsed -- that's the only way to expand it again.
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)

    # isHidden() (not isVisible()) is the right check here -- MainWindow is
    # never actually .show()'d in this test, so isVisible() would read
    # False for every descendant regardless of what this panel's own
    # setVisible() calls did, same reasoning as this suite's existing
    # filter_panel.isHidden() checks.
    # Checked on detail_scroll, not detail_content, since 2026-08-13's
    # splitter+scroll-area change (AC per Gal: "bottom window get cut need
    # to enlarge it") -- the collapse toggle now hides the QScrollArea
    # wrapping detail_content, not detail_content itself (see
    # _toggle_detail_collapsed()'s own docstring for why: hiding
    # detail_content alone would leave the empty scroll area's frame space
    # visibly reserved).
    explorer._on_row_clicked(0, 0)
    assert not explorer.detail_panel.isHidden()
    assert not explorer.detail_scroll.isHidden()
    assert explorer.detail_collapse_button.text() == "▲ Collapse"

    explorer.detail_collapse_button.click()
    assert explorer.detail_scroll.isHidden()
    assert not explorer.detail_collapse_button.isHidden()
    assert explorer.detail_collapse_button.text() == "▼ Expand"

    explorer.detail_collapse_button.click()
    assert not explorer.detail_scroll.isHidden()
    assert explorer.detail_collapse_button.text() == "▲ Collapse"


def test_selecting_a_new_row_keeps_the_detail_panel_collapsed_if_it_was_collapsed(qtbot, tmp_path):
    # 2026-08-18 (AC per Gal, with screenshots: "please fix the expand
    # window for record detail, its interfere to my work"). This reverses
    # the original 2026-08-13 behavior (see the now-updated comment in
    # _render_detail()): a newly-clicked row used to always force the
    # panel back open even if the user had just collapsed it, which
    # meant rapidly clicking through many rows of a broad ERROR/UNKNOWN
    # query kept re-expanding the panel and eating most of the visible
    # table -- exactly the "interference" Gal reported. Collapsed is now
    # a sticky, per-session choice: it persists across row selections
    # until the user explicitly clicks "Expand" again, same as every
    # other collapse/expand control in the app (sidebar, filter panel).
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)

    explorer._on_row_clicked(0, 0)
    explorer.detail_collapse_button.click()
    assert explorer.detail_scroll.isHidden()

    explorer._on_row_clicked(1, 0)

    # Still collapsed -- the new row's detail is fully rendered
    # underneath, it's just not shown until the user expands again.
    assert explorer.detail_scroll.isHidden()
    assert explorer.detail_collapse_button.text() == "▼ Expand"

    explorer.detail_collapse_button.click()
    assert not explorer.detail_scroll.isHidden()
    assert explorer.detail_collapse_button.text() == "▲ Collapse"


def test_selecting_a_new_row_keeps_the_detail_panel_expanded_if_it_was_expanded(qtbot, tmp_path):
    # Companion to the "keeps it collapsed" test above -- the common,
    # unchanged case: a row click while already expanded (the default
    # state) stays expanded, exactly as before.
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)

    explorer._on_row_clicked(0, 0)
    assert not explorer.detail_scroll.isHidden()
    assert explorer.detail_collapse_button.text() == "▲ Collapse"

    explorer._on_row_clicked(1, 0)

    assert not explorer.detail_scroll.isHidden()
    assert explorer.detail_collapse_button.text() == "▲ Collapse"


def test_results_and_detail_panel_live_in_a_draggable_vertical_splitter(qtbot, tmp_path):
    # 2026-08-13 (AC per Gal: "bottom window get cut need to enlarge it
    # and make it expandible and collasable"). The collapse toggle already
    # existed (v4.9) -- what was missing was any way to give the detail
    # panel MORE room when it's expanded, since it previously took exactly
    # its natural content height with no user control. This checks the
    # actual mechanism Gal can use to resize it: a real, non-collapsible-
    # to-zero QSplitter containing both the results table and the detail
    # panel, so dragging the handle between them changes how much space
    # each gets.
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)

    from PySide6.QtWidgets import QSplitter

    assert isinstance(explorer._explorer_splitter, QSplitter)
    assert explorer._explorer_splitter.count() == 2
    assert explorer._explorer_splitter.orientation() == Qt.Orientation.Vertical
    assert explorer._explorer_splitter.childrenCollapsible() is False
    assert explorer.detail_panel in (
        explorer._explorer_splitter.widget(0),
        explorer._explorer_splitter.widget(1),
    )

    # The detail panel's actual content is inside a QScrollArea now, so a
    # "Surrounding log context" taller than whatever space the splitter
    # gives it scrolls internally instead of running off the bottom of the
    # window with no way to reach the rest of it (the exact symptom in
    # Gal's screenshot).
    explorer._on_row_clicked(0, 0)
    from PySide6.QtWidgets import QScrollArea

    assert isinstance(explorer.detail_scroll, QScrollArea)
    assert explorer.detail_scroll.widget() is explorer.detail_content
    assert explorer.detail_scroll.widgetResizable() is True


def test_dragging_the_separator_between_results_and_detail_actually_resizes_them(qtbot, tmp_path):
    # 2026-08-23 (AC per Gal: "please fix the expand of record details
    # window" -- clarified via follow-up questions to mean "the
    # separator [between the results table and the Record detail panel]
    # -- nothing happens when I drag it", not the Collapse/Expand button
    # and not the whole app window). Root-caused by measuring real Qt
    # size hints rather than guessing: filter_panel_content (Severity +
    # Source + all 7 Tag checkboxes + Time range, all expanded, nothing
    # scrollable) had grown to ~700px of real minimum height. Because it
    # sits inside results_container -- the splitter's FIRST pane, beside
    # the results table -- that ~700px became part of
    # results_container's own minimumSizeHint. With
    # _explorer_splitter.setChildrenCollapsible(False), once that
    # minimum met or exceeded the splitter's total available height
    # there was zero slack left for the splitter to redistribute AT ALL:
    # measured directly, results_container's minimumSizeHint was 723px
    # against a 703px-tall splitter, so both panes were pinned to their
    # bare minimums and every drag target produced the exact same pair
    # of sizes. Fixed the same way detail_content/detail_scroll (above)
    # was already fixed for the identical problem on 2026-08-13: wrap
    # filter_panel_content in its own QScrollArea (filter_panel_scroll)
    # so it can be given LESS than its full natural height -- reachable
    # by scrolling -- instead of demanding a giant reserved minimum no
    # matter what.
    #
    # This test drives the splitter the same way a real drag does
    # (QSplitter.moveSplitter(), the same call QSplitterHandle's own
    # mouse handling makes) and checks it actually responds differently
    # to different target positions -- the literal "nothing happens when
    # I drag it" symptom, made concrete and regression-proof.
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(1400, 900)
    win.go_to("explorer")
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)
    explorer.resize(1400, 820)
    qtbot.wait(0)

    explorer._on_row_clicked(0, 0)
    qtbot.wait(0)

    splitter = explorer._explorer_splitter
    results_container = splitter.widget(0)

    # Regression guard on the actual root cause: the Filters sidebar must
    # never be allowed to inflate results_container's minimum back up to
    # (or past) a realistic splitter height, no matter how many
    # severities/tags/time-range controls it grows to include later.
    assert results_container.minimumSizeHint().height() < 300, (
        "results_container's minimum height crept back up -- something in "
        "the Filters sidebar (or elsewhere in this pane) is no longer "
        "scrollable, which will silently freeze the results/detail "
        "splitter again exactly like the original bug"
    )

    total_height = splitter.height()
    assert total_height > 0

    splitter.moveSplitter(total_height // 4, 1)
    sizes_small_top = splitter.sizes()

    splitter.moveSplitter((total_height * 3) // 4, 1)
    sizes_big_top = splitter.sizes()

    # The two drags asked for very different splits -- confirm the
    # splitter actually produced two DIFFERENT results instead of
    # snapping back to the same frozen pair both times (the exact
    # "dragging it does nothing" bug Gal reported).
    assert sizes_small_top != sizes_big_top
    assert sizes_big_top[0] > sizes_small_top[0]


# ==== search() background-threading (v4.9.10, AC per Gal: "still stall
# several seconds" -- root-caused via v4.9.8's own diagnostic logging to
# a broad filtered query taking 5.6-12+ seconds on the UI thread). Every
# test above uses ":memory:" (via the autouse conftest fixture) and stays
# fully synchronous by design -- see explorer_view.py's ":memory:" bypass
# comment for why. These tests instead use a REAL on-disk database, the
# only path that actually exercises SearchWorker. ====

def test_run_search_against_a_real_database_uses_the_worker_and_returns_correct_results(qtbot, tmp_path):
    db_path = str(tmp_path / "real.db")
    path = tmp_path / "sample.log"
    path.write_text(_SAMPLE_LOG, encoding="utf-8")
    seed = SearchService(db_path=db_path)
    seed.add_records(ingest_file(str(path)).records)
    seed.close()

    service = SearchService(db_path=db_path)
    explorer = ExplorerView(search_service=service)
    qtbot.addWidget(explorer)

    # __init__ -> _rebuild() -> _run_search() starts a real SearchWorker
    # and returns immediately (v4.9.116, genuinely async) -- wait for it
    # to actually land before checking the rendered results, same as the
    # :memory: path (which stays synchronous, needing no wait) would have
    # shown by the time the constructor returned under the old, blocking
    # design.
    _wait_for_search(qtbot, explorer)
    assert explorer.results_table.rowCount() == 5
    assert not explorer.filter_panel.isHidden()


def test_run_search_against_a_real_database_still_surfaces_query_errors(qtbot, tmp_path):
    db_path = str(tmp_path / "real_query_error.db")
    path = tmp_path / "sample.log"
    path.write_text(_SAMPLE_LOG, encoding="utf-8")
    seed = SearchService(db_path=db_path)
    seed.add_records(ingest_file(str(path)).records)
    seed.close()

    service = SearchService(db_path=db_path)
    explorer = ExplorerView(search_service=service)
    qtbot.addWidget(explorer)
    _wait_for_search(qtbot, explorer)  # let __init__'s own initial search land first

    explorer.search_box.setText("severity:ERROR AND")  # invalid syntax
    QTest.keyClick(explorer.search_box, Qt.Key.Key_Return)
    _wait_for_search(qtbot, explorer)

    assert not explorer.query_error_label.isHidden()
    assert explorer.results_table.rowCount() == 0


def test_query_error_on_the_real_worker_path_logs_it(qtbot, tmp_path, caplog):
    """v4.9.151: same fix as the ":memory:" sibling test above, for the
    real (non-":memory:") ContextLinesWorker-equivalent path --
    `_on_query_error()`, connected to SearchWorker.query_error -- which
    used to log nothing at all, unlike its sibling `_on_error()`."""
    db_path = str(tmp_path / "real_query_error_logged.db")
    path = tmp_path / "sample.log"
    path.write_text(_SAMPLE_LOG, encoding="utf-8")
    seed = SearchService(db_path=db_path)
    seed.add_records(ingest_file(str(path)).records)
    seed.close()

    service = SearchService(db_path=db_path)
    explorer = ExplorerView(search_service=service)
    qtbot.addWidget(explorer)
    _wait_for_search(qtbot, explorer)  # let __init__'s own initial search land first

    caplog.set_level(logging.INFO, logger="logscan")
    caplog.clear()
    explorer.search_box.setText("severity:ERROR AND")  # invalid syntax
    QTest.keyClick(explorer.search_box, Qt.Key.Key_Return)
    _wait_for_search(qtbot, explorer)

    matches = [r for r in caplog.records if "query_error shown to user" in r.message]
    assert matches, "the real-worker QueryError path must log that it happened, not just show it on screen"


def test_run_search_while_already_in_flight_defers_instead_of_starting_a_second_worker(qtbot, tmp_path):
    # Unlike the old fully-synchronous version, a real background search
    # means the UI thread can field a NEW filter trigger while one is
    # still running (that's the whole point -- staying responsive). This
    # proves the reentrancy guard: a trigger that lands while
    # _search_in_flight is already True must defer (set
    # _search_pending_rerun) rather than start a second overlapping
    # SearchWorker.
    db_path = str(tmp_path / "reentrant.db")
    path = tmp_path / "sample.log"
    path.write_text(_SAMPLE_LOG, encoding="utf-8")
    seed = SearchService(db_path=db_path)
    seed.add_records(ingest_file(str(path)).records)
    seed.close()

    service = SearchService(db_path=db_path)
    explorer = ExplorerView(search_service=service)
    qtbot.addWidget(explorer)

    explorer._search_in_flight = True
    explorer._search_pending_rerun = False
    explorer._run_search()

    assert explorer._search_pending_rerun is True


def test_finish_search_starts_a_fresh_run_for_each_pending_rerun(qtbot, tmp_path, monkeypatch):
    # 2026-08-25 (US-40 part 6): real py-spy dump against Gal's live
    # process once caught SIX `_run_search` frames stacked on top of each
    # other -- the old code ended a pending rerun with a genuine recursive
    # `self._run_search()` call while still sitting inside a nested
    # QEventLoop wait, and Python doesn't tail-call-optimize, so every
    # earlier rerun's frame (and its own live nested loop) stayed on the
    # stack underneath the newest one.
    #
    # v4.9.116 (2026-08-31, US-73 part 1) removed the nested QEventLoop
    # entirely -- _run_search() now always returns immediately, so there
    # is no stack frame left for a rerun to pile onto in the first place;
    # the "loop instead of recurse" mechanism the old version of this test
    # exercised is structurally impossible to reintroduce as a stack-depth
    # bug anymore, so counting stack frames no longer proves anything
    # meaningful. What still needs to keep working: _finish_search() (the
    # shared completion path every _start_search() exit funnels through)
    # must actually start exactly one fresh _run_search() per pending
    # rerun flag it sees, so a burst of filter changes landing mid-search
    # still converges on the latest filter state rather than silently
    # dropping the rerun.
    db_path = str(tmp_path / "coalesce_reruns.db")
    path = tmp_path / "sample.log"
    path.write_text(_SAMPLE_LOG, encoding="utf-8")
    seed = SearchService(db_path=db_path)
    seed.add_records(ingest_file(str(path)).records)
    seed.close()

    service = SearchService(db_path=db_path)
    explorer = ExplorerView(search_service=service)
    qtbot.addWidget(explorer)
    _wait_for_search(qtbot, explorer)  # let __init__'s own initial search land first

    calls = {"n": 0}
    monkeypatch.setattr(explorer, "_run_search", lambda: calls.__setitem__("n", calls["n"] + 1))

    explorer._search_in_flight = True
    explorer._search_pending_rerun = True
    explorer._search_started_at = 0.0
    explorer._finish_search()

    assert calls["n"] == 1, "expected _finish_search() to start exactly one fresh _run_search() for the pending rerun"
    assert explorer._search_in_flight is False
    assert explorer._search_pending_rerun is False


def test_finish_search_does_not_rerun_when_nothing_is_pending(qtbot, tmp_path, monkeypatch):
    db_path = str(tmp_path / "no_pending_rerun.db")
    path = tmp_path / "sample.log"
    path.write_text(_SAMPLE_LOG, encoding="utf-8")
    seed = SearchService(db_path=db_path)
    seed.add_records(ingest_file(str(path)).records)
    seed.close()

    service = SearchService(db_path=db_path)
    explorer = ExplorerView(search_service=service)
    qtbot.addWidget(explorer)
    _wait_for_search(qtbot, explorer)

    calls = {"n": 0}
    monkeypatch.setattr(explorer, "_run_search", lambda: calls.__setitem__("n", calls["n"] + 1))

    explorer._search_in_flight = True
    explorer._search_pending_rerun = False
    explorer._search_started_at = 0.0
    explorer._finish_search()

    assert calls["n"] == 0, "expected no rerun when _search_pending_rerun was never set"
    assert explorer._search_in_flight is False


# ==== "Searching..." indicator + visible error on a genuine background
# failure (v4.9.11, AC per Gal: "there is delay in log explorer while
# waiting for search results" -- investigated against a real logscan.log
# showing SearchWorker connections failing outright with "database is
# locked" while racing a StoreWorker's commit, root-caused and fixed at
# the connect()-timeout level (see test_busy_timeout.py) -- but even
# after that fix, a search can legitimately take real, visible time now
# that it's backgrounded (v4.9.10), and a rare remaining failure needs to
# be visible on screen rather than silently rendering as "0 matches". ====

def test_a_searching_indicator_is_shown_while_a_real_search_is_in_flight(qtbot, tmp_path, monkeypatch):
    db_path = str(tmp_path / "searching_indicator.db")
    path = tmp_path / "sample.log"
    path.write_text(_SAMPLE_LOG, encoding="utf-8")
    seed = SearchService(db_path=db_path)
    seed.add_records(ingest_file(str(path)).records)
    seed.close()

    service = SearchService(db_path=db_path)
    explorer = ExplorerView(search_service=service)
    qtbot.addWidget(explorer)
    _wait_for_search(qtbot, explorer)  # let __init__'s own initial search land first

    from logscan_desktop_app.search_worker import SearchWorker

    captured = {}
    real_start = SearchWorker.start

    def spying_start(self):
        # Called on the main thread, synchronously, the instant BEFORE the
        # background thread actually spawns -- _start_search() has already
        # set match_count_label's text by this point and is about to
        # return (the real search now runs fully asynchronously -- v4.9.116
        # -- but this hook still fires before that happens either way), so
        # this is exactly what a person would see on screen for the
        # search's whole duration. Reading the label here is safe (still
        # the main thread).
        captured["text"] = explorer.match_count_label.text()
        # isHidden(), not isVisible() -- this widget's window is never
        # .show()-n in this test, and isVisible() reflects the whole
        # ancestor chain being on-screen, not just this widget's own
        # visible flag (same gotcha documented elsewhere in this file).
        captured["hidden"] = explorer.match_count_label.isHidden()
        real_start(self)

    monkeypatch.setattr(SearchWorker, "start", spying_start)

    explorer._run_search()

    assert captured["text"] == "Searching…"
    assert not captured["hidden"]
    _wait_for_search(qtbot, explorer)  # let the real worker finish before teardown


def test_the_searching_indicator_is_replaced_once_real_results_land(qtbot, tmp_path):
    """The indicator must never be left stuck VISIBLY reading
    "Searching..." -- _show_results() always runs immediately after,
    overwriting the label's text/visibility with the real final state.
    This search matches everything (no truncation).

    2026-08-20 (US-36): before this story, the correct final state here
    was HIDDEN -- match_count_label only ever became visible for a
    truncated result. That was exactly the bug US-36 reports: an ordinary
    query that returns everything on screen showed no total at all. This
    assertion is intentionally inverted from the pre-US-36 version of
    this same test to lock in the new, correct behavior: the label stays
    VISIBLE with a real "N matching records" count, same as every other
    completed search."""
    db_path = str(tmp_path / "searching_replaced.db")
    path = tmp_path / "sample.log"
    path.write_text(_SAMPLE_LOG, encoding="utf-8")
    seed = SearchService(db_path=db_path)
    seed.add_records(ingest_file(str(path)).records)
    seed.close()

    service = SearchService(db_path=db_path)
    explorer = ExplorerView(search_service=service)
    qtbot.addWidget(explorer)

    # __init__ -> _rebuild() -> _run_search() starts a real search and
    # returns immediately (v4.9.116, genuinely async) -- wait for it to
    # actually land before checking the final label state.
    _wait_for_search(qtbot, explorer)
    assert not explorer.match_count_label.isHidden()
    assert "Searching" not in explorer.match_count_label.text()
    assert "matching record" in explorer.match_count_label.text()


def test_the_searching_indicator_text_is_replaced_when_results_are_truncated(qtbot, tmp_path):
    """Same as above, but for the case where match_count_label ends up
    VISIBLE with a real message (a truncated result) -- proves the text
    itself gets overwritten, not just the visibility flag."""
    import datetime

    from logscan_desktop_app.search_service import MAX_RESULTS

    db_path = str(tmp_path / "searching_replaced_truncated.db")
    path = tmp_path / "big.log"
    start = datetime.datetime(2026, 8, 12, 0, 0, 0)
    lines = []
    for i in range(MAX_RESULTS + 5):
        ts = start + datetime.timedelta(seconds=i)
        lines.append(f"{ts.strftime('%Y-%m-%d %H:%M:%S')},000 INFO - request {i} handled ok\n")
    path.write_text("".join(lines), encoding="utf-8")
    seed = SearchService(db_path=db_path)
    seed.add_records(ingest_file(str(path)).records)
    seed.close()

    service = SearchService(db_path=db_path)
    explorer = ExplorerView(search_service=service)
    qtbot.addWidget(explorer)
    _wait_for_search(qtbot, explorer)

    assert not explorer.match_count_label.isHidden()
    assert "Searching" not in explorer.match_count_label.text()
    assert "Showing" in explorer.match_count_label.text()


def test_a_genuine_background_search_failure_shows_a_visible_message_not_just_a_log_line(qtbot, tmp_path, monkeypatch):
    """Before this fix, a real SearchWorker failure (e.g. the "database is
    locked" races -- see test_busy_timeout.py) rendered as an empty table
    with nothing on screen distinguishing it from a real "0 matches"
    result. Simulates the failure directly (rather than trying to
    reproduce a real lock race in a unit test) to isolate ExplorerView's
    OWN handling of SearchWorker.error."""
    from logscan_desktop_app.search_worker import SearchWorker

    def failing_run(self):
        self.error.emit("simulated: database is locked")

    monkeypatch.setattr(SearchWorker, "run", failing_run)

    db_path = str(tmp_path / "worker_failure.db")
    path = tmp_path / "sample.log"
    path.write_text(_SAMPLE_LOG, encoding="utf-8")
    seed = SearchService(db_path=db_path)
    seed.add_records(ingest_file(str(path)).records)
    seed.close()

    service = SearchService(db_path=db_path)
    # ExplorerView's own constructor runs an initial search, which the
    # patched worker will fail -- exercising the exact same path a real
    # filter change would.
    explorer = ExplorerView(search_service=service)
    qtbot.addWidget(explorer)
    _wait_for_search(qtbot, explorer)

    assert not explorer.query_error_label.isHidden()
    assert "simulated: database is locked" in explorer.query_error_label.text()
    assert explorer.results_table.rowCount() == 0
    # US-36 (AC3): a real background failure must never ALSO show a
    # misleading "0 matching records" count alongside the error message.
    assert explorer.match_count_label.isHidden()


# ==== 2026-08-20: US-36 -- total results counter for every Log Explorer
# query, not just the truncated case. Real gap Gal reported: "please open
# USs with priority med to add in log explorer for the query results -
# add total counter per every single search query" -- confirmed by
# reading _show_results() directly: match_count_label was only ever made
# visible when total_matches > len(records), so an ordinary query that
# returned everything on screen (the common case) showed no total at all.
# The truncated-result case itself is already covered by
# test_the_searching_indicator_text_is_replaced_when_results_are_truncated
# above and is deliberately left unchanged by this story (AC2). ====

def test_match_count_shows_for_a_small_untruncated_result_set(qtbot, tmp_path):
    """AC1: a query that returns fewer records than the display cap must
    still show a real, visible total -- not just once results are large
    enough to be truncated."""
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)

    explorer.search_box.setText("timeout")
    QTest.keyClick(explorer.search_box, Qt.Key.Key_Return)

    assert explorer.results_table.rowCount() == 1
    assert not explorer.match_count_label.isHidden()
    assert explorer.match_count_label.text() == "1 matching record"


def test_match_count_shows_a_real_zero_for_genuinely_no_matches(qtbot, tmp_path):
    """AC3: a genuine zero-match result shows a real, visible "0 matching
    records" -- distinguishable from a query ERROR (query_error_label),
    which stays hidden here since this query is valid, it just doesn't
    match anything."""
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)

    explorer.search_box.setText("zzz_no_such_text_anywhere_zzz")
    QTest.keyClick(explorer.search_box, Qt.Key.Key_Return)

    assert explorer.results_table.rowCount() == 0
    assert not explorer.match_count_label.isHidden()
    assert explorer.match_count_label.text() == "0 matching records"
    assert explorer.query_error_label.isHidden()


def test_match_count_explains_a_fully_hidden_page_instead_of_looking_like_zero_matches(qtbot, tmp_path):
    """Real bug, 2026-08-23, per Gal's real logscan.log + screenshot:
    searching `severity:N/A OR severity:unknown` against records that
    have no native severity field (Mac.log-shaped, US-48) showed
    "Showing 0 of at least 191,862 matching records -- narrow your
    filters or query to see more precisely." -- every one of those real
    matches carried the "no_native_severity" tag (that's what the tag
    means), so the default-hide filter (search_service.py's
    _HIDDEN_BY_DEFAULT_TAGS) stripped the ENTIRE fetched page while the
    total stayed honestly unadjusted. "Narrow your filters" was actively
    wrong advice -- the records exist, they were just hidden. This test
    reproduces that exact shape end-to-end (real ingest, real search,
    real label text) and confirms the message now tells the user what's
    actually happening and how to see the records, instead of reading
    like a genuine zero."""
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    macos_syslog_shaped_log = (
        "Jul  1 09:00:55 calvisitor-10-105-160-95 kernel[0]: AirPort: Link Down on awdl0. Reason 1 (Unspecified).\n"
        "Jul  1 09:01:00 authorMacBook-Pro kernel[0]: AppleCamIn::handleWakeEvent_gated\n"
        "Jul  1 09:01:00 --- last message repeated 1 time ---\n"
    )
    _ingest(win, qtbot, tmp_path, name="Mac.log", content=macos_syslog_shaped_log)

    explorer.search_box.setText("severity:N/A OR severity:unknown")
    QTest.keyClick(explorer.search_box, Qt.Key.Key_Return)

    assert explorer.results_table.rowCount() == 0, "the page is genuinely empty -- all 3 real matches are hidden by default"
    assert not explorer.match_count_label.isHidden()
    assert explorer.query_error_label.isHidden(), "this is valid query syntax with real matches, not a query error"
    text = explorer.match_count_label.text()
    assert "0 shown" in text
    assert "at least 3 records match" in text
    assert "hidden by default" in text
    assert "narrow your filters" not in text.lower(), "the old message actively told the user to do the wrong thing here"

    # Explicitly selecting the tag (the message's own advice) must still
    # reveal the real rows, exactly as it did before this fix.
    explorer._tag_checks["no_native_severity"].setChecked(True)
    assert explorer.results_table.rowCount() == 3
    assert "hidden by default" not in explorer.match_count_label.text()


def test_checking_every_tag_checkbox_shows_everything_instead_of_falling_back_to_no_filter(qtbot, tmp_path):
    """US-55, real bug, 2026-08-23, per Gal's screenshot + logscan.log:
    checking ALL 7 Tag checkboxes still showed the "hidden by default --
    check that tag" message, as if no tag filter had been applied at all.
    Root cause: explorer_view.py's `_run_search_uninstrumented()` had
    `tag = checked_tags[0] if len(checked_tags) == 1 else None` -- checking
    more than one box silently fell back to tags=None (Gal's own
    logscan.log showed `tag=None` on every search line after checking
    multiple boxes), which re-triggered the exact default-hide-noise
    behavior the message itself was telling him to fix.

    v4.9.61 correction: the FIRST fix for this made "every tag checked"
    filter down to ONLY tagged rows -- but Gal then checked every
    Severity/Source/Tag box at once (a natural "clear all my filters"
    action) and got a genuine "0 matching records" against his real
    database, evidenced directly in his own logscan.log
    (`tags=[...all 7...]` logging `0/0 matches`), because nothing he'd
    ingested at that point happened to carry any of the 7 known tags.
    Reverted to match severities/sources' own "every box checked == no
    filter" convention: this test now confirms checking every Tag box
    shows BOTH the previously-hidden no_native_severity row AND the
    plain untagged row -- true "no filter," not "tagged rows only"."""
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    mixed_log = (
        "Jul  1 09:00:55 calvisitor-10-105-160-95 kernel[0]: AirPort: Link Down on awdl0. Reason 1 (Unspecified).\n"
    )
    _ingest(win, qtbot, tmp_path, name="Mac.log", content=mixed_log)
    _ingest(win, qtbot, tmp_path, name="ordinary.log", content="2026-08-11 09:14:00,000 INFO - starting up\n")
    # _ingest()'s wait condition (has_any_records()) is already satisfied
    # after Mac.log -- wait for the actual total count so this doesn't
    # race ahead of ordinary.log's own insert (same pattern as
    # test_deselecting_a_source_filters_to_only_the_other_file above).
    qtbot.waitUntil(lambda: win.search_service.count() == 2, timeout=_WAIT_TIMEOUT_MS)
    qtbot.waitUntil(lambda: explorer.results_table.rowCount() == 1, timeout=_WAIT_TIMEOUT_MS)

    # Sanity check on the default view first: 2 real records ingested, but
    # the Mac.log-shaped one is hidden by default (no_native_severity).
    assert explorer.results_table.rowCount() == 1

    for box in explorer._tag_checks.values():
        box.setChecked(True)

    assert explorer.results_table.rowCount() == 2, (
        "checking every Tag box must show EVERYTHING -- the previously-hidden "
        "no_native_severity row AND the plain untagged row -- not fall back to "
        "no filter (the original bug) and not narrow to tagged-rows-only either "
        "(US-55's first, since-corrected fix)"
    )
    shown_messages = {row.message for row in explorer._rows}
    assert "AirPort: Link Down on awdl0. Reason 1 (Unspecified)." in shown_messages
    assert "starting up" in shown_messages

    # Unchecking back down to zero boxes returns to the default view.
    for box in explorer._tag_checks.values():
        box.setChecked(False)
    assert explorer.results_table.rowCount() == 1  # back to just the plain "starting up" row


def test_match_count_stays_hidden_when_a_real_query_error_is_shown(qtbot, tmp_path):
    """AC3, the other half: a real query SYNTAX error (not a genuine zero
    match) must show query_error_label alone -- match_count_label must
    not also show a conflicting "0 matching records" underneath it."""
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)

    explorer.search_box.setText("severity:ERROR AND")  # invalid syntax
    QTest.keyClick(explorer.search_box, Qt.Key.Key_Return)

    assert not explorer.query_error_label.isHidden()
    assert explorer.match_count_label.isHidden()


def test_match_count_updates_immediately_when_a_filter_changes(qtbot, tmp_path):
    """AC4: the counter updates immediately on every filter change, same
    as the rest of Log Explorer's real-time search behavior -- no extra
    click or delay needed."""
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)

    # All 5 sample records visible initially -- unchecking WARN drops the
    # single "retrying request" line down to 4.
    assert explorer.results_table.rowCount() == 5
    assert explorer.match_count_label.text() == "5 matching records"

    explorer._severity_checks["WARN"].setChecked(False)

    assert explorer.results_table.rowCount() == 4
    assert explorer.match_count_label.text() == "4 matching records"


# ==== v4.9.12: regression tests for the "search stall" bug (AC per Gal:
# two screenshots + a real logscan.log + a real PyCharm debugger session,
# all showing Log Explorer stuck reading "Searching..." forever). Root
# cause, confirmed via a real production traceback (twice, in two separate
# logscan.log files):
#
#   File "explorer_view.py", line 823, in _run_search_uninstrumented
#       worker.wait()
#   RuntimeError: libshiboken: Internal C++ object (SearchWorker) already
#   deleted.
#
# The OLD code connected `worker.finished` (QThread's own signal) to
# `worker.deleteLater()` BEFORE this wait() call. deleteLater() schedules a
# DEFERRED delete that Qt can run during ANY subsequent event-loop
# processing -- including the nested QEventLoop.exec() a few lines above
# it, especially when other threads' signal traffic (IngestWorker/
# StoreWorker, both routinely active during real sessions) keeps that loop
# spinning a while. When the deletion landed before `worker.wait()` ran,
# the C++ object was already gone and PySide raised exactly this
# RuntimeError -- an uncaught exception that aborted _run_search_
# uninstrumented() before it ever reached _show_results(), which is the
# ONLY place that replaces the "Searching..." label with a real result.
# That's exactly why it looked permanently stuck.
#
# Fixed: `worker.finished.connect(worker.deleteLater)` removed; `worker.
# deleteLater()` is now called explicitly, only after `worker.wait()` has
# already returned and nothing later in the method touches `worker` again.
#
# `test_a_genuine_background_search_failure...` above already proves
# ExplorerView handles the emitted `error` signal correctly once it gets
# one -- these tests are specifically about the crash that happened
# BEFORE any signal handler even got a chance to run, at the worker
# lifecycle/`.wait()` level, which is a different failure entirely (an
# uncaught exception escaping the method, not a normal error outcome). ====

def test_deleteLater_connected_to_finished_can_delete_the_worker_before_wait_is_called():
    """Proves the OLD bug's mechanism directly and deterministically --
    not dependent on real search timing/thread-scheduling luck, which is
    exactly why production only hit this sometimes (whenever other
    threads' event traffic happened to let the deferred delete land at
    the wrong moment). Reproduces the same finished->deleteLater pattern
    the old _run_search_uninstrumented() used, in the same
    nested-loop-then-wait() shape, and forces a processEvents() pump
    between the loop returning and .wait() being called -- standing in
    for the other-thread signal traffic that made this reproducible for
    Gal -- and confirms it crashes with the exact same RuntimeError seen
    in his logs."""
    import pytest
    from PySide6.QtCore import QCoreApplication, QEventLoop, QThread, Signal

    class TinyWorker(QThread):
        done = Signal()

        def run(self):
            pass  # returns immediately -- `finished` fires right after

    worker = TinyWorker()
    loop = QEventLoop()
    worker.finished.connect(loop.quit)
    worker.finished.connect(worker.deleteLater)  # the old, buggy pattern
    worker.start()
    loop.exec()
    QCoreApplication.processEvents()  # gives the deferred delete a chance to run
    with pytest.raises(RuntimeError, match="already deleted"):
        worker.wait()


def test_deleteLater_called_explicitly_after_wait_never_crashes_under_the_same_conditions():
    """Same exact pump/timing as the reproduction above, but built the way
    explorer_view.py's FIXED `_run_search_uninstrumented()` now builds a
    worker -- `deleteLater()` is never connected to `finished`; it's only
    called explicitly, after `.wait()` has already returned. Confirms this
    genuinely fixes the mechanism, not just makes it less likely to
    trigger."""
    from PySide6.QtCore import QCoreApplication, QEventLoop, QThread, Signal

    class TinyWorker(QThread):
        done = Signal()

        def run(self):
            pass

    worker = TinyWorker()
    loop = QEventLoop()
    worker.finished.connect(loop.quit)
    worker.start()
    loop.exec()
    QCoreApplication.processEvents()  # identical pump to the reproduction above
    worker.wait()  # must not raise
    worker.deleteLater()  # must not raise either


def test_many_consecutive_real_searches_against_an_on_disk_db_never_crash(qtbot, tmp_path):
    """Belt-and-suspenders end-to-end check, on top of the two mechanism
    tests above: fires many real search triggers back to back, in a tight
    loop (raising the odds of catching a real-world-shaped timing issue,
    the same way production eventually did) and confirms none of them
    raise. Log Explorer keeps returning real results, not getting stuck
    on "Searching..." forever.

    v4.9.116 (US-73 part 1): _run_search() is now genuinely async, so most
    of these 30 rapid-fire calls land while an earlier one is still in
    flight and get coalesced via _search_pending_rerun -- exactly what a
    real burst of filter changes does in production now. The label
    legitimately DOES read "Searching..." for stretches of the loop
    (that's the whole point of a real in-flight indicator); what still
    has to hold is that nothing raises anywhere in the burst, and the
    whole thing settles on a real result once it's done, not stuck."""
    db_path = str(tmp_path / "many_searches.db")
    path = tmp_path / "sample.log"
    path.write_text(_SAMPLE_LOG, encoding="utf-8")
    seed = SearchService(db_path=db_path)
    seed.add_records(ingest_file(str(path)).records)
    seed.close()

    service = SearchService(db_path=db_path)
    explorer = ExplorerView(search_service=service)
    qtbot.addWidget(explorer)
    _wait_for_search(qtbot, explorer)  # let __init__'s own initial search land first

    for i in range(30):
        explorer.search_box.setText(f"error {i}")
        explorer._run_search()  # never raises
    _wait_for_search(qtbot, explorer)  # let the burst fully settle
    assert "Searching" not in explorer.match_count_label.text() or explorer.match_count_label.isHidden()


# ==== v4.9.13: logging for Log Explorer's filter interactions (AC per
# Gal: "add more logs for every step in the app flow ... easy to
# understand and troubleshoot"). Distinct from search_service.py's own
# `search:` line (which logs the RESULTING filter state a query ran
# with) -- these prove the specific user ACTION (which checkbox, which
# button, which drag) is itself recorded. ====

def test_unchecking_a_severity_checkbox_logs_the_change(qtbot, tmp_path, caplog):
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)

    caplog.set_level(logging.INFO, logger="logscan")
    caplog.clear()
    explorer._severity_checks["WARN"].setChecked(False)

    matches = [r for r in caplog.records if "Filter changed:" in r.message]
    assert len(matches) == 1
    assert "severity" in matches[0].message
    assert "'WARN'" in matches[0].message
    assert "unchecked" in matches[0].message


def test_checking_a_tag_checkbox_logs_the_change(qtbot, tmp_path, caplog):
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)

    caplog.set_level(logging.INFO, logger="logscan")
    caplog.clear()
    a_tag = next(iter(explorer._tag_checks))
    explorer._tag_checks[a_tag].setChecked(True)

    matches = [r for r in caplog.records if "Filter changed:" in r.message]
    assert len(matches) == 1
    assert "tag" in matches[0].message
    assert "checked" in matches[0].message


def test_time_preset_change_logs_the_new_range(qtbot, tmp_path, caplog):
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)

    caplog.set_level(logging.INFO, logger="logscan")
    caplog.clear()
    explorer.time_preset_combo.setCurrentText("Last 1 hour")

    matches = [r for r in caplog.records if "Time range changed:" in r.message]
    assert len(matches) == 1
    assert "Last 1 hour" in matches[0].message


def test_detail_panel_toggle_logs_collapsed_and_expanded(qtbot, tmp_path, caplog):
    """Directly useful for the still-open "expand button doesn't do
    nothing" report: from now on, a missing log line after a real click on
    this button proves the click isn't reaching the handler at all, rather
    than reaching it and silently doing nothing -- two different bugs."""
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)
    explorer.results_table.selectRow(0)
    QTest.mouseClick(explorer.results_table.viewport(), Qt.LeftButton)
    explorer._on_row_clicked(0, 0)

    caplog.set_level(logging.INFO, logger="logscan")
    caplog.clear()
    explorer.detail_collapse_button.click()

    matches = [r for r in caplog.records if "Detail panel toggled:" in r.message]
    assert len(matches) == 1
    assert "collapsed" in matches[0].message

    caplog.clear()
    explorer.detail_collapse_button.click()

    matches = [r for r in caplog.records if "Detail panel toggled:" in r.message]
    assert len(matches) == 1
    assert "expanded" in matches[0].message


# ==== v4.9.13: context_lines() background-threading (AC per Gal: "same UI
# not responding issue" -- root-caused via his own logscan.log to
# context_lines() itself, which had been running fully synchronously on
# the UI thread since it was first written and now takes up to 47.175s
# against his real, ~3.5M-record database). Mirrors search()'s own
# background-threading tests above (v4.9.10): every test elsewhere in this
# file uses ":memory:" and stays fully synchronous by design (see
# _context_lines_records()'s ":memory:" bypass comment for why) -- these
# instead use a REAL on-disk database, the only path that actually
# exercises ContextLinesWorker. ====

def test_row_click_against_a_real_database_uses_the_worker_and_returns_correct_context(qtbot, tmp_path):
    db_path = str(tmp_path / "context_real.db")
    path = tmp_path / "sample.log"
    path.write_text(_SAMPLE_LOG, encoding="utf-8")
    seed = SearchService(db_path=db_path)
    seed.add_records(ingest_file(str(path)).records)
    seed.close()

    service = SearchService(db_path=db_path)
    explorer = ExplorerView(search_service=service)
    qtbot.addWidget(explorer)
    _wait_for_search(qtbot, explorer)  # let __init__'s own initial search land first

    assert explorer.results_table.rowCount() == 5
    explorer._on_row_clicked(2, 0)  # the ERROR row, from a real on-disk db -> real ContextLinesWorker

    assert not explorer.detail_panel.isHidden()
    from logscan_desktop_app.widgets import ContextLinesPanel

    panel = explorer.detail_panel.findChild(ContextLinesPanel, "explorer-context-panel")
    assert panel is not None
    assert "timeout calling gateway" in panel.text_edit.toPlainText()


def test_row_click_while_a_real_context_lines_worker_fails_shows_no_crash_and_empty_context(qtbot, tmp_path, monkeypatch):
    """Before this fix, context_lines() ran directly on the UI thread and
    a real exception there would propagate straight out of
    _on_row_clicked(). Now that it's a background worker (same shape as
    SearchWorker), a genuine failure must be caught and surfaced as an
    empty context list instead of crashing the click handler -- mirrors
    test_explorer_filters.py's own SearchWorker.error handling test."""
    db_path = str(tmp_path / "context_worker_failure.db")
    path = tmp_path / "sample.log"
    path.write_text(_SAMPLE_LOG, encoding="utf-8")
    seed = SearchService(db_path=db_path)
    seed.add_records(ingest_file(str(path)).records)
    seed.close()

    service = SearchService(db_path=db_path)
    explorer = ExplorerView(search_service=service)
    qtbot.addWidget(explorer)
    _wait_for_search(qtbot, explorer)  # let __init__'s own initial search land first

    from logscan_desktop_app.context_lines_worker import ContextLinesWorker

    def failing_run(self):
        self.error.emit("simulated failure")

    monkeypatch.setattr(ContextLinesWorker, "run", failing_run)

    explorer._on_row_clicked(2, 0)  # must not raise

    assert not explorer.detail_panel.isHidden()


def test_row_click_against_a_real_database_uses_a_background_thread(qtbot, tmp_path):
    """Confirms this is genuinely a background computation, not just an
    indirection that still runs synchronously on the calling thread --
    same pattern as test_context_lines_worker.py's own version of this
    test, but exercised through the real ExplorerView click path."""
    import threading

    db_path = str(tmp_path / "context_thread.db")
    path = tmp_path / "sample.log"
    path.write_text(_SAMPLE_LOG, encoding="utf-8")
    seed = SearchService(db_path=db_path)
    seed.add_records(ingest_file(str(path)).records)
    seed.close()

    service = SearchService(db_path=db_path)
    explorer = ExplorerView(search_service=service)
    qtbot.addWidget(explorer)
    _wait_for_search(qtbot, explorer)  # let __init__'s own initial search land first

    from logscan_desktop_app.context_lines_worker import ContextLinesWorker

    seen_thread_ids = []
    real_run = ContextLinesWorker.run

    def spying_run(self):
        seen_thread_ids.append(threading.get_ident())
        real_run(self)

    import unittest.mock

    with unittest.mock.patch.object(ContextLinesWorker, "run", spying_run):
        explorer._on_row_clicked(2, 0)

    assert seen_thread_ids
    assert threading.get_ident() not in seen_thread_ids


def test_search_box_and_help_label_show_the_query_syntax_hint_tooltip(qtbot):
    """US-23 AC3: a discoverable syntax hint, so the two real query-language
    reports this project has already had (silent 0/0 matches from typing
    `error + warn` expecting an OR; not knowing the IN-list shorthand
    existed once it shipped) are easier to self-serve next time, without
    needing to ask. Both the search box itself and the small "?" label
    next to it must carry the tooltip -- whichever one a person notices
    first should work."""
    from logscan_desktop_app.views.explorer_view import _QUERY_SYNTAX_HINT

    explorer = ExplorerView(search_service=SearchService(db_path=":memory:"))
    qtbot.addWidget(explorer)

    assert explorer.search_box.toolTip() == _QUERY_SYNTAX_HINT
    assert hasattr(explorer, "search_help_label")
    assert explorer.search_help_label.text() == "?"
    assert explorer.search_help_label.toolTip() == _QUERY_SYNTAX_HINT
    # The hint text itself must actually document the IN-list shorthand
    # and the AND/OR/NOT operators -- the two things people have actually
    # gotten wrong in real reports -- not just exist as an empty gesture.
    assert "severity:(ERROR,FATAL)" in _QUERY_SYNTAX_HINT
    assert "AND / OR / NOT" in _QUERY_SYNTAX_HINT


def test_clicking_a_second_row_while_the_first_is_still_loading_never_corrupts_the_panel(qtbot, tmp_path):
    """v4.9.15 regression test for the real reentrancy bug behind Gal's
    "UI stall again" report (a logscan.log showing SEVEN overlapping
    context_lines() calls piling up within the same second) and, very
    likely, the long-unreproduced "expand button doesn't do nothing"
    reports too.

    _render_detail() blocks (via ContextLinesWorker's nested QEventLoop)
    while its own context-lines lookup runs -- but that nested loop PUMPS
    EVENTS, so clicking a second, different row DURING that wait genuinely
    re-enters _render_detail() a second time, on the same call stack. This
    test reproduces that exact reentrancy deterministically (no sleeps,
    no timing luck): the FIRST row's worker is wired so that the instant
    it actually starts running (on its own background thread), it fires
    the SECOND row's click from the main thread, which is only able to
    run because the first call is sitting inside loop.exec(), pumping
    events. Before the fix, the first (now-stale) call would go on to
    append its own outdated context panel onto the second row's
    already-fully-rendered panel once it finally finished -- corrupting
    it with mismatched content. After the fix, the stale call recognizes
    it's been superseded and abandons itself instead."""
    import unittest.mock

    db_path = str(tmp_path / "reentrant_click.db")
    path_a = tmp_path / "sample_a.log"
    path_a.write_text(_SAMPLE_LOG, encoding="utf-8")
    path_b = tmp_path / "sample_b.log"
    path_b.write_text(_SAMPLE_LOG, encoding="utf-8")
    seed = SearchService(db_path=db_path)
    seed.add_records(ingest_file(str(path_a)).records)
    seed.add_records(ingest_file(str(path_b)).records)
    seed.close()

    service = SearchService(db_path=db_path)
    explorer = ExplorerView(search_service=service)
    qtbot.addWidget(explorer)
    _wait_for_search(qtbot, explorer)  # let __init__'s own initial search land first

    row_a_index = next(i for i, r in enumerate(explorer._rows) if r.source_path.endswith("sample_a.log"))
    row_b_index = next(i for i, r in enumerate(explorer._rows) if r.source_path.endswith("sample_b.log"))

    from logscan_desktop_app.context_lines_worker import ContextLinesWorker

    real_run = ContextLinesWorker.run
    triggered = {"count": 0}

    def spying_run(self):
        triggered["count"] += 1
        real_run(self)

    real_start = ContextLinesWorker.start
    hooked = {"done": False}

    def start_and_maybe_hook_reentrant_click(self, *args, **kwargs):
        # Only the very FIRST worker (row A's) gets the reentrant-click
        # hook -- row B's own worker, spawned as a result of that click,
        # must start and run completely normally, unhooked. `started` is
        # emitted from the background thread but delivered on the worker
        # object's own (main-thread) affinity -- i.e. queued to fire
        # during the main thread's next event-loop pump, which is exactly
        # what _context_lines_records()'s nested QEventLoop.exec() is
        # doing while it waits. This reproduces the real production
        # mechanism exactly, with no sleeps and no timing luck.
        if not hooked["done"]:
            hooked["done"] = True
            self.started.connect(lambda: explorer._on_row_clicked(row_b_index, 0))
        real_start(self, *args, **kwargs)

    with unittest.mock.patch.object(ContextLinesWorker, "run", spying_run), unittest.mock.patch.object(
        ContextLinesWorker, "start", start_and_maybe_hook_reentrant_click
    ):
        explorer._on_row_clicked(row_a_index, 0)  # must not raise or hang

    # Both workers must genuinely have run (proving the reentrant click
    # really did happen, not just that the test asserts a no-op).
    assert triggered["count"] == 2

    # The panel must show ONLY row B's content -- never a mix of both.
    fields_text = None
    context_panel_count = 0
    for i in range(explorer._detail_layout.count()):
        widget = explorer._detail_layout.itemAt(i).widget()
        if widget is None:
            continue
        if widget.objectName() == "explorer-detail-fields":
            fields_text = widget.text()
        if isinstance(widget, ContextLinesPanel):
            context_panel_count += 1

    assert fields_text is not None
    assert "sample_b.log" in fields_text, f"expected row B's source in the rendered fields, got: {fields_text!r}"
    assert context_panel_count == 1, (
        f"expected exactly one context-lines panel (row B's), found {context_panel_count} -- "
        "a stale row A render corrupted the panel"
    )


def test_a_burst_of_rapid_clicks_while_a_lookup_is_in_flight_costs_only_one_more_lookup(qtbot, tmp_path):
    """2026-08-29 regression test for Fix 2 of the same-session
    concurrent-slowness investigation (Gal's real logscan.log: SEVEN
    overlapping "_on_row_clicked: full click->detail cycle" lines, 32-51s
    EACH, all finishing within the same second -- a rapid burst of row
    clicks landing during heavy concurrent DB contention).

    The companion reentrancy test above
    (test_clicking_a_second_row_while_the_first_is_still_loading_never_
    corrupts_the_panel) already proves CORRECTNESS: a stale render can't
    corrupt the panel. It does NOT prove COST -- that test only ever
    fires one extra click, so its own assertion (triggered["count"] == 2)
    can't distinguish "coalesced" from "just happened to only be clicked
    twice". This test fires a BURST of three extra clicks (rows B, C, D)
    all while row A's lookup is still in flight, and asserts the total
    number of real ContextLinesWorker.run() calls is still only 2 -- row
    A's own (now-stale) lookup, plus exactly ONE more for wherever the
    burst settled (row D, the last click) -- never one per click (which
    would be 4). This is the actual claim `_render_detail()`'s own
    coalescing wrapper makes (see its docstring): `_context_lookup_in_
    flight` means a click landing mid-lookup never starts its own new
    worker, it just overwrites `_pending_detail_row`; only the FIRST
    click after the in-flight lookup finishes gets a real lookup of its
    own."""
    import unittest.mock

    db_path = str(tmp_path / "click_storm.db")
    paths = []
    for name in ("sample_a.log", "sample_b.log", "sample_c.log", "sample_d.log"):
        p = tmp_path / name
        p.write_text(_SAMPLE_LOG, encoding="utf-8")
        paths.append(str(p))
    seed = SearchService(db_path=db_path)
    for p in paths:
        seed.add_records(ingest_file(p).records)
    seed.close()

    service = SearchService(db_path=db_path)
    explorer = ExplorerView(search_service=service)
    qtbot.addWidget(explorer)
    _wait_for_search(qtbot, explorer)  # let __init__'s own initial search land first

    row_index = {
        name: next(i for i, r in enumerate(explorer._rows) if r.source_path.endswith(name))
        for name in ("sample_a.log", "sample_b.log", "sample_c.log", "sample_d.log")
    }

    from logscan_desktop_app.context_lines_worker import ContextLinesWorker

    real_run = ContextLinesWorker.run
    triggered = {"count": 0}

    def spying_run(self):
        triggered["count"] += 1
        real_run(self)

    real_start = ContextLinesWorker.start
    hooked = {"done": False}

    def start_and_fire_a_click_burst(self, *args, **kwargs):
        # Only row A's worker (the very first one) gets the hook -- every
        # worker spawned as a result of the burst (there should be at
        # most one more) must start and run completely normally,
        # unhooked, same convention as the reentrancy test above.
        if not hooked["done"]:
            hooked["done"] = True

            def _fire_burst():
                explorer._on_row_clicked(row_index["sample_b.log"], 0)
                explorer._on_row_clicked(row_index["sample_c.log"], 0)
                explorer._on_row_clicked(row_index["sample_d.log"], 0)

            self.started.connect(_fire_burst)
        real_start(self, *args, **kwargs)

    with unittest.mock.patch.object(ContextLinesWorker, "run", spying_run), unittest.mock.patch.object(
        ContextLinesWorker, "start", start_and_fire_a_click_burst
    ):
        explorer._on_row_clicked(row_index["sample_a.log"], 0)  # must not raise or hang

    # The whole point of the coalescing guard: 4 total clicks (A, B, C, D)
    # must cost only 2 real lookups -- A's own (superseded) one, plus
    # exactly one more for D (the burst's final settle point) -- never
    # one per click (which would be 4).
    assert triggered["count"] == 2, (
        f"expected exactly 2 real ContextLinesWorker runs (A's + D's settled one), "
        f"got {triggered['count']} -- a click landing mid-lookup should coalesce, "
        "not start its own new lookup"
    )

    # And the panel must show ONLY row D's content -- the burst's last click.
    fields_text = None
    context_panel_count = 0
    for i in range(explorer._detail_layout.count()):
        widget = explorer._detail_layout.itemAt(i).widget()
        if widget is None:
            continue
        if widget.objectName() == "explorer-detail-fields":
            fields_text = widget.text()
        if isinstance(widget, ContextLinesPanel):
            context_panel_count += 1

    assert fields_text is not None
    assert "sample_d.log" in fields_text, f"expected row D's source in the rendered fields, got: {fields_text!r}"
    assert context_panel_count == 1, (
        f"expected exactly one context-lines panel (row D's), found {context_panel_count}"
    )


def test_row_click_still_in_flight_when_results_are_refiltered_never_shows_stale_detail(qtbot, tmp_path):
    """2026-08-21 regression test for the real "record_details_display_bug"
    Gal reported via a Steps Recorder capture: a `severity:unknown or
    severity:n/a` query was run right after clicking a row elsewhere in the
    (unfiltered) table, and the Record Detail panel ended up showing that
    OLD row's content -- a Cisco ASA message that didn't match any of the
    newly-filtered rows, with nothing selected/highlighted to match it.

    Root cause: _render_detail()'s `_detail_render_generation` staleness
    guard (v4.9.15) only ever got bumped by a NEWER ROW CLICK -- a
    search/filter re-run (_run_search() -> _show_results() ->
    _populate_table()) never touched it, so a row's context-lines lookup
    that was still in flight when the results got re-filtered looked, to
    that guard, exactly like nothing had happened. It would then finish,
    sail past the check, and call detail_panel.setVisible(True) with
    content for a row no longer in the current result set.

    This reproduces the race deterministically (same reentrant-hook
    technique as test_clicking_a_second_row_while_the_first_is_still_
    loading_never_corrupts_the_panel above, just triggering a re-filter
    instead of a second click): the moment the first row's
    ContextLinesWorker actually starts running, it fires off a query change
    that excludes that row from the results, on the main thread, made
    possible because the worker's own nested QEventLoop is pumping events
    while it waits."""
    import unittest.mock

    db_path = str(tmp_path / "refilter_race.db")
    path = tmp_path / "sample.log"
    path.write_text(_SAMPLE_LOG, encoding="utf-8")
    seed = SearchService(db_path=db_path)
    seed.add_records(ingest_file(str(path)).records)
    seed.close()

    service = SearchService(db_path=db_path)
    explorer = ExplorerView(search_service=service)
    qtbot.addWidget(explorer)
    _wait_for_search(qtbot, explorer)  # let __init__'s own initial search land first

    error_row_index = next(i for i, r in enumerate(explorer._rows) if r.severity == "ERROR")

    from logscan_desktop_app.context_lines_worker import ContextLinesWorker

    real_run = ContextLinesWorker.run
    triggered = {"count": 0}

    def spying_run(self):
        triggered["count"] += 1
        real_run(self)

    real_start = ContextLinesWorker.start
    hooked = {"done": False}

    def start_and_refilter_away_this_row(self, *args, **kwargs):
        if not hooked["done"]:
            hooked["done"] = True

            def _refilter():
                explorer.search_box.setText("severity:WARN")
                explorer._run_search()

            self.started.connect(_refilter)
        real_start(self, *args, **kwargs)

    with unittest.mock.patch.object(ContextLinesWorker, "run", spying_run), unittest.mock.patch.object(
        ContextLinesWorker, "start", start_and_refilter_away_this_row
    ):
        explorer._on_row_clicked(error_row_index, 0)  # must not raise or hang

    # v4.9.116 (US-73 part 1): the re-filter fired from inside the
    # ContextLinesWorker's own nested-QEventLoop wait kicks off the now-
    # async _start_search() -- it is no longer guaranteed to have already
    # landed by the time that nested loop returns, so wait for it here
    # rather than asserting on results_table immediately.
    _wait_for_search(qtbot, explorer)

    assert triggered["count"] == 1  # the ERROR row's own lookup really did run
    assert explorer.results_table.rowCount() == 1  # the re-filter to WARN really did narrow the table

    # The stale ERROR-row render must not have won the race: no context
    # panel, and the panel is not left visible showing orphaned content.
    context_panel_count = sum(
        1
        for i in range(explorer._detail_layout.count())
        if isinstance(explorer._detail_layout.itemAt(i).widget(), ContextLinesPanel)
    )
    assert context_panel_count == 0, "a stale pre-refilter render leaked its context panel into the layout"
    assert explorer.detail_panel.isHidden(), "the stale render re-showed the detail panel with orphaned content"


# ==== apply_external_filter() (US-15: Dashboard's deep-link entry point
# into a pre-filtered Log Explorer) ====

def test_apply_external_filter_narrows_by_source(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    path_a = _ingest(win, qtbot, tmp_path, name="a.log")
    path_b = _ingest(win, qtbot, tmp_path, name="b.log")

    explorer.apply_external_filter(sources={path_a})

    assert explorer._selected_sources == {path_a}
    # Every real row currently displayed must come from a.log, not b.log --
    # checked via the underlying row data (source_path), not the table
    # widget's own column layout, which this test doesn't need to know.
    assert explorer._rows
    assert all(row.source_path == path_a for row in explorer._rows)


def test_apply_external_filter_narrows_by_severity(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)  # _SAMPLE_LOG: 2 INFO, 1 ERROR, 1 WARN, 1 INFO

    explorer.apply_external_filter(severities=("ERROR", "FATAL"))

    assert explorer._severity_checks["ERROR"].isChecked()
    assert explorer._severity_checks["FATAL"].isChecked()
    assert not explorer._severity_checks["INFO"].isChecked()
    assert not explorer._severity_checks["WARN"].isChecked()
    assert explorer._rows
    assert all(row.severity in ("ERROR", "FATAL") for row in explorer._rows)


def test_apply_external_filter_sets_a_time_range(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)

    explorer.apply_external_filter(since="2026-08-11T09:14:02+00:00", until="2026-08-11T09:14:03+00:00")

    assert explorer._since == "2026-08-11T09:14:02+00:00"
    assert explorer._until == "2026-08-11T09:14:03+00:00"
    assert explorer.time_preset_combo.currentText() == "Custom"


def test_apply_external_filter_runs_exactly_one_search(qtbot, tmp_path, monkeypatch):
    """Setting severities (5 checkboxes) + sources + a time range in one
    call must not fire 7 separate searches -- see the method's own
    docstring for why blockSignals() is used around the checkbox updates."""
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)

    call_count = {"n": 0}
    real_start_search = explorer._start_search

    def counting_start_search():
        call_count["n"] += 1
        real_start_search()

    # v4.9.116 (US-73 part 1): _run_search_uninstrumented() was renamed to
    # _start_search() when Explorer search became async -- same "count how
    # many times the real search actually kicks off" technique, just against
    # the new name.
    monkeypatch.setattr(explorer, "_start_search", counting_start_search)

    explorer.apply_external_filter(
        severities=("ERROR",), since="2026-08-11T00:00:00+00:00", until="2026-08-11T23:59:59+00:00"
    )

    assert call_count["n"] == 1

    _wait_for_search(qtbot, explorer)  # let the real search land before teardown
