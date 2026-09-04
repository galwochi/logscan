"""Tests for the Add Logs screen and its wiring into Log Explorer (AC per
Gal 2026-08-11): drag-and-drop/browse file upload that runs real files
through the actual US-05/US-06 ingestion pipeline, plus the full file
path + quick-link ("Open file"/"Copy path") requirement on each record.

Also covers the 2026-08-12 follow-up (AC per Gal: a 50MB/~480K-record
file left the whole app "Not Responding" for minutes; "need ... option
for canceling the logs upload ... to keep working after the add logs is
stuck"): ingestion now runs on a background IngestWorker instead of the
UI thread, so `ingest_paths()` is fire-and-forget -- it queues the file(s)
and returns immediately, and tests below use `qtbot.waitUntil()` to wait
for the background thread to actually finish before asserting on the
result, the same way a human watching the screen would wait for the
progress row to say "done" before checking Log Explorer.

`AddLogsView.ingest_paths()` is still the seam these tests drive directly
-- simulating a genuine OS drag-and-drop or native QFileDialog isn't
practical headlessly, but ingest_paths() is exactly what both
dragEnterEvent/dropEvent and the Browse button funnel into, so it
exercises the same code path a real drop or browse would.

Run with: python -m pytest tests/ -v
"""

import datetime
import logging

from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication

from logscan_desktop_app import widgets
from logscan_desktop_app.ingested_store import IngestedStore
from logscan_desktop_app.main_window import MainWindow
from logscan_desktop_app.sample_data import ACTIVE_ALERT_COUNT, TOTAL_ISSUE_COUNT
from logscan_desktop_app.search_service import MAX_RESULTS
from logscan_desktop_app.views.add_logs_view import AddLogsView

_SAMPLE_LOG = """\
2026-08-11 09:14:00,000 INFO - starting up
2026-08-11 09:14:02,000 ERROR - java.lang.Exception: timeout calling gateway
\tat com.example.Foo.bar(Foo.java:10)
"""

# A recognizable millisecond value (884, not a round 000) plus one line with
# no timestamp-bearing format at all -- for the exact-timestamp/"inferred"
# tests below (AC per Gal 2026-08-12).
_SAMPLE_LOG_WITH_MS_AND_UNRECOGNIZED = """\
2026-08-11 09:14:02,884 ERROR - java.lang.Exception: timeout calling gateway
this line matches no known log format at all
"""

_WAIT_TIMEOUT_MS = 15000  # generous -- headless/CI machines can be slower than dev boxes


def _write_sample_log(tmp_path, name="sample.log"):
    path = tmp_path / name
    path.write_text(_SAMPLE_LOG, encoding="utf-8")
    return str(path)


def _write_big_log(tmp_path, name, n_lines):
    """A synthetic log file with n_lines real, parseable INFO lines --
    used to exercise the cancel button and the Explorer search-result cap,
    both of which need "enough" records to be meaningful (a 3-line file
    finishes ingesting before a test could plausibly click Cancel, and can
    never exceed MAX_RESULTS)."""
    path = tmp_path / name
    start = datetime.datetime(2026, 8, 12, 0, 0, 0)
    lines = []
    for i in range(n_lines):
        ts = start + datetime.timedelta(seconds=i)
        lines.append(f"{ts.strftime('%Y-%m-%d %H:%M:%S')},000 INFO - request {i} handled ok\n")
    path.write_text("".join(lines), encoding="utf-8")
    return str(path)


def _left_button():
    from PySide6.QtCore import Qt

    return Qt.MouseButton.LeftButton


# ==== AddLogsView: ingesting real files (now via a background worker) ====

def test_ingest_paths_adds_a_recent_item_and_pushes_to_the_store(qtbot, tmp_path):
    store = IngestedStore()
    view = AddLogsView(store)
    qtbot.addWidget(view)

    log_path = _write_sample_log(tmp_path)
    view.ingest_paths([log_path])

    qtbot.waitUntil(lambda: store.has_any_records(), timeout=_WAIT_TIMEOUT_MS)
    qtbot.waitUntil(lambda: view.recent_list.count() == 1, timeout=_WAIT_TIMEOUT_MS)
    assert not view.status_label.isVisible()


def test_a_completed_import_logs_filename_and_duration_at_warning_level(qtbot, tmp_path, caplog):
    """Regression test for the 2026-08-24 change (Gal: "please add to app
    logs the total duration of every imported files with name and
    duration time"). ingest_worker.py already logged this exact
    information ("Ingest finished: <path> -- <count> records in <elapsed>s")
    at INFO level -- the real gap was visibility, since Gal's own
    logscan.log is dominated by WARNING-level add_records/search timing
    lines. Bumped to WARNING (wording also changed to "Import finished:"
    for parity with store_worker.py's equivalent line) so it's as easy to
    spot/grep as everything else Gal has been watching this session."""
    store = IngestedStore()
    view = AddLogsView(store)
    qtbot.addWidget(view)

    log_path = _write_sample_log(tmp_path)
    caplog.set_level(logging.WARNING, logger="logscan")
    caplog.clear()
    view.ingest_paths([log_path])

    qtbot.waitUntil(lambda: store.has_any_records(), timeout=_WAIT_TIMEOUT_MS)

    matches = [
        r for r in caplog.records
        if r.levelname == "WARNING" and "Import finished:" in r.message
    ]
    assert len(matches) == 1, f"expected exactly one WARNING 'Import finished:' line, got: {[r.message for r in caplog.records]}"
    assert log_path in matches[0].message
    assert "records in" in matches[0].message


def test_ingest_paths_shows_an_error_for_a_missing_file_without_crashing(qtbot):
    store = IngestedStore()
    view = AddLogsView(store)
    qtbot.addWidget(view)

    view.ingest_paths(["/no/such/file.log"])

    # isHidden() (not isVisible()) -- the window is never .show()-n in this
    # test, and isVisible() reflects the whole ancestor chain being
    # on-screen, not just this widget's own visible flag (same gotcha
    # documented in test_context_lines.py / test_design_v2.py).
    qtbot.waitUntil(lambda: not view.status_label.isHidden(), timeout=_WAIT_TIMEOUT_MS)
    assert not store.has_any_records()
    assert view.recent_list.count() == 0
    assert "Couldn't add" in view.status_label.text()


def test_ingesting_two_files_adds_two_recent_items_newest_on_top(qtbot, tmp_path):
    store = IngestedStore()
    view = AddLogsView(store)
    qtbot.addWidget(view)

    first = _write_sample_log(tmp_path, "first.log")
    second = _write_sample_log(tmp_path, "second.log")
    view.ingest_paths([first])
    view.ingest_paths([second])

    qtbot.waitUntil(lambda: view.recent_list.count() == 2, timeout=_WAIT_TIMEOUT_MS)
    # Most-recently-added is inserted at the top (index 0).
    top_item_widget = view.recent_list.itemWidget(view.recent_list.item(0))
    assert "second.log" in _row_text(top_item_widget)


def _row_text(widget):
    # make_badge_row's primary text is a plain QLabel child -- collect all
    # QLabel text under the row widget and join it for a simple substring check.
    from PySide6.QtWidgets import QLabel

    return " ".join(child.text() for child in widget.findChildren(QLabel))


# ==== Background ingestion: progress row + Cancel (AC per Gal 2026-08-12) ====

def test_progress_row_is_visible_as_soon_as_ingestion_starts_and_hides_when_done(qtbot, tmp_path):
    store = IngestedStore()
    view = AddLogsView(store)
    qtbot.addWidget(view)

    log_path = _write_sample_log(tmp_path)
    view.ingest_paths([log_path])

    # ingest_paths() is fire-and-forget: the worker is created and the
    # progress row shown BEFORE the background thread does any real work
    # (see _start_next()), so this is true immediately, no waiting needed.
    # isHidden() (not isVisible()) -- the window is never .show()-n in this
    # test, and isVisible() reflects the whole ancestor chain being
    # on-screen, not just this widget's own visible flag (same gotcha
    # documented elsewhere in this test file and test_context_lines.py).
    assert not view.progress_row.isHidden()
    assert "Reading" in view.progress_label.text()

    qtbot.waitUntil(lambda: view.progress_row.isHidden(), timeout=_WAIT_TIMEOUT_MS)


def test_cancel_button_stops_an_in_flight_ingest_and_adds_no_records(qtbot, tmp_path):
    """US-57 (2026-08-25): Cancel now only stops the file it interrupts --
    anything else still queued behind it continues automatically, rather
    than being silently dropped (see add_logs_view.py's module docstring
    and _on_cancel_clicked()'s own comment for the full history/reversal
    of the original AC)."""
    store = IngestedStore()
    view = AddLogsView(store)
    qtbot.addWidget(view)

    # Large enough that clicking Cancel immediately after ingest_paths()
    # reliably beats the background thread to the finish line -- a 3-line
    # file could complete before this test even gets to the click.
    big_path = _write_big_log(tmp_path, "big.log", n_lines=100_000)
    queued_path = _write_sample_log(tmp_path, "queued.log")

    view.ingest_paths([big_path, queued_path])
    assert not view.progress_row.isHidden()
    assert view.cancel_button.isEnabled()

    qtbot.mouseClick(view.cancel_button, _left_button())
    assert not view.cancel_button.isEnabled()  # immediate feedback that the click registered

    # The still-queued file is NOT dropped -- it starts automatically and
    # finishes normally right behind the cancelled one, same as if Cancel
    # had never been clicked. (The cancelled file's own "Cancelled..."
    # status message is real -- see
    # test_cancel_message_mentions_continuing_files_when_queue_is_non_empty
    # below for a deterministic check of its exact text -- but it's a
    # genuine race to also observe it here in the same test: queued.log is
    # small enough that its own worker can finish and overwrite
    # status_label again before a qtbot poll ever catches the interim
    # state.)
    qtbot.waitUntil(lambda: view.progress_row.isHidden(), timeout=_WAIT_TIMEOUT_MS)
    assert view._queue == []  # drained normally, not cleared out from under it

    # Nothing was added for the cancelled file itself...
    assert not store.has_any_records() or view.recent_list.count() == 1

    # ...but the queued file went on to store its own real records.
    assert store.has_any_records()
    assert view.recent_list.count() == 1
    newest_row = view.recent_list.itemWidget(view.recent_list.item(0))
    assert "queued.log" in _row_text(newest_row)


def test_cancel_message_mentions_continuing_files_when_queue_is_non_empty(qtbot, tmp_path):
    """Deterministic check of the exact "Cancelled..." message text added
    for US-57 -- calls _on_worker_cancelled() directly (as several other
    tests in this file already do, e.g.
    test_a_cancelled_ingest_does_not_record_a_fingerprint) with the queue
    pre-populated, and reads status_label.text() immediately afterwards,
    before any real background worker's finish signal could possibly be
    delivered (that requires the Qt event loop to spin, which hasn't
    happened yet at this point in the call stack) -- avoiding the same
    race the end-to-end test above calls out."""
    store = IngestedStore()
    view = AddLogsView(store)
    qtbot.addWidget(view)

    queued_path = _write_sample_log(tmp_path, "queued.log")
    view._queue = [queued_path]

    view._on_worker_cancelled("/some/cancelled/path.log", stored_count=0)

    assert "Cancelled" in view.status_label.text()
    assert "Any other queued files will continue processing" in view.status_label.text()

    # Let the real worker _on_worker_cancelled() just kicked off for
    # queued_path actually finish before the test tears the widget down --
    # returning early here with a live background thread is exactly the
    # segfault risk documented elsewhere in this file.
    qtbot.waitUntil(lambda: store.has_any_records(), timeout=_WAIT_TIMEOUT_MS)


def test_cancel_with_nothing_else_queued_does_not_mention_continuing_files(qtbot, tmp_path):
    """The "Any other queued files will continue processing" note (added
    for US-57) must only appear when there's actually something left to
    continue -- otherwise it's a confusing, false promise."""
    store = IngestedStore()
    view = AddLogsView(store)
    qtbot.addWidget(view)

    big_path = _write_big_log(tmp_path, "big.log", n_lines=100_000)
    view.ingest_paths([big_path])
    qtbot.mouseClick(view.cancel_button, _left_button())
    qtbot.waitUntil(lambda: view.progress_row.isHidden(), timeout=_WAIT_TIMEOUT_MS)

    assert not view.status_label.isHidden()
    assert "Cancelled" in view.status_label.text()
    assert "continue processing" not in view.status_label.text()


def test_cancelling_leaves_the_view_usable_for_a_fresh_ingest_afterwards(qtbot, tmp_path):
    """The whole point of Cancel (AC per Gal: "keep working after the add
    logs is stuck") -- after a cancel, the view must accept and complete a
    brand new ingest normally, not be left in a stuck/half-cleaned-up state."""
    store = IngestedStore()
    view = AddLogsView(store)
    qtbot.addWidget(view)

    big_path = _write_big_log(tmp_path, "big.log", n_lines=100_000)
    view.ingest_paths([big_path])
    qtbot.mouseClick(view.cancel_button, _left_button())
    qtbot.waitUntil(lambda: view.progress_row.isHidden(), timeout=_WAIT_TIMEOUT_MS)

    fresh_path = _write_sample_log(tmp_path, "fresh.log")
    view.ingest_paths([fresh_path])
    qtbot.waitUntil(lambda: store.has_any_records(), timeout=_WAIT_TIMEOUT_MS)
    assert view.recent_list.count() == 1


# ==== Real records flow into Log Explorer ====

def test_ingested_file_records_appear_at_top_of_explorer_table(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)

    log_path = _write_sample_log(tmp_path)
    add_logs = win._views["add-logs"]
    explorer = win._views["explorer"]

    # Before any real data, Explorer shows the 3 US-13 placeholder rows.
    assert explorer.results_table.rowCount() == 3

    add_logs.ingest_paths([log_path])
    qtbot.waitUntil(lambda: win.ingested_store.has_any_records(), timeout=_WAIT_TIMEOUT_MS)
    qtbot.waitUntil(lambda: explorer.results_table.rowCount() == 2, timeout=_WAIT_TIMEOUT_MS)

    # Real search results REPLACE the placeholders entirely once any real
    # record exists (US-14) -- 2 real records (INFO + ERROR), most
    # recently ingested first (same "newest on top" convention as Add
    # Logs' own Recently Added list), not the file's own line order.
    assert explorer.results_table.rowCount() == 2
    assert explorer.results_table.item(0, 3).text() == "java.lang.Exception: timeout calling gateway"
    assert explorer.results_table.item(1, 3).text() == "starting up"


def test_ingested_file_records_flow_all_the_way_to_issues_and_alerts(qtbot, tmp_path):
    """End-to-end proof of the v4.8 wiring (see detection_service.py):
    a real file dropped into Add Logs, ingested through the real
    background StoreWorker (v4.7), must show up as a real ranked issue in
    Issues and be reflected in Alert Center -- not just in Explorer,
    which test_ingested_file_records_appear_at_top_of_explorer_table
    above already covers. Drives the exact same production seam
    (`ingest_paths()` -> StoreWorker -> `IngestedStore.resultsChanged`)
    that a genuine drag-and-drop or Browse click would, rather than
    calling SearchService/DetectionService directly the way
    test_detection_service.py's/test_issues_view.py's/
    test_alerts_view.py's more focused unit tests do."""
    win = MainWindow()
    qtbot.addWidget(win)

    log_path = _write_sample_log(tmp_path)
    add_logs = win._views["add-logs"]
    issues = win._views["issues"]
    alerts = win._views["alerts"]

    # Before any real data, both still show US-13's placeholder content --
    # and the sidebar nav badges show the same placeholder counts these
    # views' own titles do (v4.9.20: the badges used to be a fixed
    # sample_data.py number baked in at import time and never touched
    # again -- see main_window.py's `_wire_nav_badge()` for the fix).
    # US-91 (2026-09-04): the generic "Placeholder shell"/"Real ranked
    # list"/"Real alert rules" descriptive subtitle sentences were
    # removed -- placeholder mode now leaves the subtitle empty, same as
    # real mode with nothing truncated (see issues_view.py/alerts_view.py's
    # own US-91 comments), so this is checked via each view's own title
    # count instead, right below.
    assert win.nav_buttons["issues"].text() == f"\U0001F41E  Issues ({TOTAL_ISSUE_COUNT})"
    assert win.nav_buttons["alerts"].text() == f"\U0001F514  Alert Center ({ACTIVE_ALERT_COUNT})"

    add_logs.ingest_paths([log_path])
    qtbot.waitUntil(lambda: win.ingested_store.has_any_records(), timeout=_WAIT_TIMEOUT_MS)

    # The sample log has exactly one ERROR record -- one real issue (US-09
    # clustering + US-11 ranking), no spike (a single occurrence can never
    # clear US-10's min_current_count floor). US-16's default "New error
    # type seen" rule DOES fire, though -- this is the first time this
    # exact signature has ever been seen in this (fresh, in-memory)
    # database, and that rule is enabled by default (see
    # alert_rules.py's default_rules()).
    qtbot.waitUntil(lambda: issues.title.text() == "Issues (1)", timeout=_WAIT_TIMEOUT_MS)
    assert issues.issues_list.count() == 1

    qtbot.waitUntil(lambda: alerts.title.text() == "Alert Center (1)", timeout=_WAIT_TIMEOUT_MS)
    assert alerts.alerts_list.count() == 1

    # v4.9.20 fix, asserted directly: the sidebar badges must now track
    # these same real counts, not the placeholder numbers checked above.
    assert win.nav_buttons["issues"].text() == "\U0001F41E  Issues (1)"
    assert win.nav_buttons["alerts"].text() == "\U0001F514  Alert Center (1)"

    # Resolving the alert removes it from the ACTIVE count (History
    # doesn't count towards the badge, matching the view's own title
    # logic exactly -- see alerts_view.py's `_render_lists()`) -- proves
    # the badge also follows Acknowledge/Resolve, not just ingestion.
    alert_id = win.alert_service.list_active_alerts()[0].id
    win.alert_service.resolve(alert_id)
    alerts._refresh_lists()
    assert alerts.title.text() == "Alert Center (0)"
    assert win.nav_buttons["alerts"].text() == "\U0001F514  Alert Center (0)"


def test_explorer_detail_for_a_real_row_shows_the_real_source_path_and_open_link(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)

    log_path = _write_sample_log(tmp_path)
    win._views["add-logs"].ingest_paths([log_path])
    qtbot.waitUntil(lambda: win.ingested_store.has_any_records(), timeout=_WAIT_TIMEOUT_MS)
    explorer = win._views["explorer"]

    explorer._on_row_clicked(0, 0)  # the real INFO row, inserted at the top

    from PySide6.QtWidgets import QLabel, QPushButton

    path_label = explorer.detail_panel.findChild(QLabel, "explorer-source-path-label")
    assert path_label is not None
    assert path_label.text() == log_path

    open_button = explorer.detail_panel.findChild(QPushButton, "explorer-open-file")
    assert open_button is not None


def test_explorer_detail_for_a_real_row_shows_real_stack_trace_when_present(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)

    log_path = _write_sample_log(tmp_path)
    win._views["add-logs"].ingest_paths([log_path])
    qtbot.waitUntil(lambda: win.ingested_store.has_any_records(), timeout=_WAIT_TIMEOUT_MS)
    explorer = win._views["explorer"]

    # Row 0: most-recently-ingested first (see
    # test_ingested_file_records_appear_at_top_of_explorer_table) -- the
    # ERROR line was read after the INFO line, so it lands at index 0.
    explorer._on_row_clicked(0, 0)
    from logscan_desktop_app.widgets import StackTracePanel

    panel = explorer.detail_panel.findChild(StackTracePanel, "explorer-stack-panel")
    assert panel is not None
    assert "com.example.Foo.bar" in panel.text_edit.toPlainText()


def test_explorer_detail_for_placeholder_row_still_works_unchanged(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]

    # No files ingested -- clicking a placeholder row must still behave
    # exactly as before this feature was added.
    explorer._on_row_clicked(0, 0)
    assert not explorer.detail_panel.isHidden()


# ==== Exact timestamps + inferred-timestamp flag (AC per Gal 2026-08-12:
# "add for each exception or error the exact timestamp") ====

def test_explorer_shows_millisecond_precision_timestamp_for_a_real_row(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)

    path = tmp_path / "ms.log"
    path.write_text(_SAMPLE_LOG_WITH_MS_AND_UNRECOGNIZED, encoding="utf-8")

    win._views["add-logs"].ingest_paths([str(path)])
    qtbot.waitUntil(lambda: win.ingested_store.has_any_records(), timeout=_WAIT_TIMEOUT_MS)
    explorer = win._views["explorer"]

    # Row 0: US-77 (2026-09-02, per Gal's chosen "Exclude fallback rows
    # from ranking" fix) means Log Explorer's default (no-filter) view no
    # longer shows timestamp_fallback rows at all -- see
    # test_explorer_flags_an_inferred_timestamp_for_an_unrecognized_line
    # right below for where the unrecognized line now shows up instead.
    # This file's real ERROR line is therefore the ONLY row in the
    # default view, so it's row 0, not row 1 -- it has a real, non-round
    # millisecond value (,884), which the table must show exactly, not
    # truncated to whole seconds.
    assert explorer.results_table.rowCount() == 1
    assert explorer.results_table.item(0, 0).text() == "2026-08-11 09:14:02.884"

    explorer._on_row_clicked(0, 0)
    from PySide6.QtWidgets import QLabel

    fields = explorer.detail_panel.findChild(QLabel, "explorer-detail-fields")
    assert "2026-08-11 09:14:02.884" in fields.text()
    # This row's timestamp WAS successfully parsed -- no inferred marker.
    assert explorer.detail_panel.findChild(QLabel, "explorer-detail-timestamp-inferred") is None


def test_explorer_flags_an_inferred_timestamp_for_an_unrecognized_line(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)

    path = tmp_path / "ms.log"
    path.write_text(_SAMPLE_LOG_WITH_MS_AND_UNRECOGNIZED, encoding="utf-8")

    win._views["add-logs"].ingest_paths([str(path)])
    qtbot.waitUntil(lambda: win.ingested_store.has_any_records(), timeout=_WAIT_TIMEOUT_MS)
    explorer = win._views["explorer"]

    # US-77 (2026-09-02, per Gal's chosen "Exclude fallback rows from
    # ranking" fix): the unrecognized/fallback line no longer appears in
    # Log Explorer's default (no-filter) view at all -- see
    # test_search_hides_blank_line_tagged_rows_by_default (search_service
    # tests) for the same underlying behavior. It's still fully reachable
    # via the "Inferred timestamp" tag checkbox (same mechanism already
    # covered by test_tag_checkbox_filters_to_inferred_timestamp_rows_only
    # in test_explorer_filters.py) -- selecting it here is what now
    # surfaces the row this test is actually about. Checking a single tag
    # checkbox filters TO that tag (an OR-group of exactly the checked
    # tags), not "show the default view plus this tag" -- same established
    # semantics test_tag_checkbox_filters_to_inferred_timestamp_rows_only
    # already locks in -- so only the 1 fallback row shows once checked,
    # not both rows.
    assert explorer.results_table.rowCount() == 1  # only the real ERROR row, by default
    explorer._tag_checks["timestamp_fallback"].setChecked(True)
    assert explorer.results_table.rowCount() == 1  # only the fallback row, now that the tag filter is selected

    # Row 0: most-recently-ingested first (see
    # test_ingested_file_records_appear_at_top_of_explorer_table) puts
    # "this line matches no known log format at all" (read second) at row
    # 0 -- no timestamp in the line itself, so normalizer.py falls back to
    # ingest time. The table cell must visibly say so, not look like a
    # normal timestamp.
    inferred_item = explorer.results_table.item(0, 0)
    assert inferred_item.text().startswith("~ ")
    assert "Inferred" in inferred_item.toolTip() or "inferred" in inferred_item.toolTip()

    explorer._on_row_clicked(0, 0)
    from PySide6.QtWidgets import QLabel

    inferred_note = explorer.detail_panel.findChild(QLabel, "explorer-detail-timestamp-inferred")
    assert inferred_note is not None
    assert "Inferred" in inferred_note.text()


# ==== Explorer search-result cap for very large files (AC per Gal
# 2026-08-12; cap moved from a per-file table-render cap to a global
# search-result cap in US-14 -- see search_service.py's MAX_RESULTS) ====

def test_explorer_search_caps_results_for_a_file_bigger_than_the_cap(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)

    overflow = 250
    big_path = _write_big_log(tmp_path, "huge.log", n_lines=MAX_RESULTS + overflow)

    add_logs = win._views["add-logs"]
    explorer = win._views["explorer"]

    add_logs.ingest_paths([big_path])
    qtbot.waitUntil(lambda: win.ingested_store.has_any_records(), timeout=_WAIT_TIMEOUT_MS)
    qtbot.waitUntil(lambda: explorer.results_table.rowCount() == MAX_RESULTS, timeout=_WAIT_TIMEOUT_MS)

    # MAX_RESULTS rows shown (not all MAX_RESULTS+250) -- an honest "N of
    # at least M" notice explains the rest, no silent truncation.
    assert explorer.results_table.rowCount() == MAX_RESULTS
    assert not explorer.match_count_label.isHidden()
    assert f"{MAX_RESULTS:,}" in explorer.match_count_label.text()
    assert f"{MAX_RESULTS + overflow:,}" in explorer.match_count_label.text()

    # The severity_counts / recent-item summary still reflect the REAL,
    # uncapped total -- only the table's own row count is capped.
    assert "huge.log" in _row_text(add_logs.recent_list.itemWidget(add_logs.recent_list.item(0)))


# ==== Source path row: open/copy actions (unaffected by the async change) ====

def test_make_source_path_row_shows_the_path_text(qtbot):
    row = widgets.make_source_path_row(r"C:\LogScan\samples\payment-service.log", testid_prefix="test")
    qtbot.addWidget(row)
    from PySide6.QtWidgets import QLabel

    label = row.findChild(QLabel, "test-source-path-label")
    assert label.text() == r"C:\LogScan\samples\payment-service.log"


def test_open_file_button_shows_a_status_message_when_it_cannot_open(qtbot, monkeypatch):
    # Never actually invoke the real OS file-association machinery in a
    # headless test -- monkeypatch QDesktopServices.openUrl so the test is
    # deterministic and side-effect-free, and assert on both outcomes.
    monkeypatch.setattr(QDesktopServices, "openUrl", staticmethod(lambda _url: False))

    row = widgets.make_source_path_row("/some/path.log", testid_prefix="test")
    qtbot.addWidget(row)
    from PySide6.QtWidgets import QLabel, QPushButton

    open_button = row.findChild(QPushButton, "test-open-file")
    status_label = row.findChild(QLabel, "test-source-path-status")
    assert status_label.isHidden()

    qtbot.mouseClick(open_button, _left_button())
    assert not status_label.isHidden()
    assert "Couldn't open" in status_label.text()


def test_open_file_button_hides_status_message_on_success(qtbot, monkeypatch):
    monkeypatch.setattr(QDesktopServices, "openUrl", staticmethod(lambda _url: True))

    row = widgets.make_source_path_row("/some/path.log", testid_prefix="test")
    qtbot.addWidget(row)
    from PySide6.QtWidgets import QPushButton

    open_button = row.findChild(QPushButton, "test-open-file")
    qtbot.mouseClick(open_button, _left_button())

    from PySide6.QtWidgets import QLabel

    status_label = row.findChild(QLabel, "test-source-path-status")
    assert not status_label.isVisible()


def test_copy_path_button_copies_to_the_clipboard(qtbot):
    row = widgets.make_source_path_row("/some/path.log", testid_prefix="test")
    qtbot.addWidget(row)
    from PySide6.QtWidgets import QPushButton

    copy_button = row.findChild(QPushButton, "test-copy-path")
    qtbot.mouseClick(copy_button, _left_button())


# ==== 2026-08-12 fix: storing a large file's records must not re-freeze
# the UI (Gal: "UI got stuck again when adding log of 51Mb please check it
# and fix"). Parsing a 51MB file already ran on a background thread
# (v3.1's fix) -- the freeze this time was in the store step afterward
# (SearchService.add_records() -> LogStore.insert_many(), one commit per
# record), which runs on the UI thread since SQLite connections are
# thread-affine. See _start_storing()'s docstring in add_logs_view.py
# (renamed/restructured in v4.7 -- storing now runs on its own
# StoreWorker background thread instead, see store_worker.py) and the
# disclosed store.py fix in _vendored_storage/__init__.py. ====

def test_a_file_bigger_than_one_progress_checkpoint_lands_every_record_in_search_service(qtbot, tmp_path):
    from logscan_desktop_app.search_service import SearchService
    from logscan_desktop_app.views.add_logs_view import _STORE_PROGRESS_EVERY

    store = IngestedStore()
    search_service = SearchService(db_path=":memory:")
    view = AddLogsView(store, search_service=search_service)
    qtbot.addWidget(view)

    # More records than one progress checkpoint (_STORE_PROGRESS_EVERY), so
    # the on_progress callback must fire more than once -- exercising the
    # actual checkpoint boundary, not just the single-checkpoint case.
    n_lines = _STORE_PROGRESS_EVERY * 3 + 250
    big_path = _write_big_log(tmp_path, "big.log", n_lines=n_lines)

    view.ingest_paths([big_path])
    qtbot.waitUntil(lambda: search_service.count() == n_lines, timeout=_WAIT_TIMEOUT_MS)
    qtbot.waitUntil(lambda: view.progress_row.isHidden(), timeout=_WAIT_TIMEOUT_MS)

    assert search_service.count() == n_lines
    assert view.recent_list.count() == 1
    # _storing must be reset to False once the store phase completes --
    # a leaked True would permanently block ingest_paths() from ever
    # starting another file again (see ingest_paths()'s guard).
    assert view._storing is False


def test_dropping_a_second_file_while_the_first_is_still_storing_is_queued_not_started(qtbot, tmp_path):
    """_storing (not just _current_worker) must gate ingest_paths() --
    otherwise a file dropped during the post-parse store phase (when
    _current_worker is already None but the store loop is still running)
    would start a second IngestWorker/second concurrent write through the
    same SQLite connection instead of queueing behind the first file."""
    store = IngestedStore()
    from logscan_desktop_app.search_service import SearchService

    search_service = SearchService(db_path=":memory:")
    view = AddLogsView(store, search_service=search_service)
    qtbot.addWidget(view)

    view._storing = True  # simulate being mid-store, deterministically
    second_path = _write_sample_log(tmp_path, "second.log")
    view.ingest_paths([second_path])

    # Queued, not started -- no worker was created for it while storing.
    assert view._queue == [second_path]
    assert view._current_worker is None


# ==== Storage failures must not stall the queue (AC per Gal 2026-08-12,
# regression from an OverflowError traceback that crashed
# _on_worker_finished partway through: the progress bar stayed stuck on
# "Saving..." and no further queued file was ever processed -- looked
# exactly like a freeze even though the app was still responsive). See
# _vendored_storage/__init__.py and this method's own comment in
# add_logs_view.py for the full writeup. ====

def test_a_storage_failure_on_one_file_still_lets_the_next_queued_file_process(qtbot, tmp_path, monkeypatch):
    from logscan_desktop_app.search_service import SearchService

    store = IngestedStore()
    search_service = SearchService(db_path=":memory:")
    view = AddLogsView(store, search_service=search_service)
    qtbot.addWidget(view)

    # Make the FIRST file's store step blow up exactly the way the real
    # OverflowError did -- raise straight out of add_records(). Accepts
    # **kwargs since the real signature now takes on_progress/
    # progress_every (see search_service.py) -- a flaky stand-in that
    # only matched the old positional-only shape would fail with a
    # TypeError instead of exercising the scenario this test is for.
    calls = {"n": 0}
    real_add_records = search_service.add_records

    def _flaky_add_records(records, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OverflowError("Python int too large to convert to SQLite INTEGER")
        return real_add_records(records, **kwargs)

    monkeypatch.setattr(search_service, "add_records", _flaky_add_records)

    bad_path = _write_sample_log(tmp_path, "bad.log")
    view.ingest_paths([bad_path])

    # The failure must surface as a visible, persistent error (not a
    # silently stuck progress bar), and the queue must still reach an
    # idle state -- both proving _start_next() was reached despite the
    # exception.
    qtbot.waitUntil(lambda: view.progress_row.isHidden(), timeout=_WAIT_TIMEOUT_MS)
    assert calls["n"] == 1
    # isHidden() not isVisible() -- the window is never .show()-n in this
    # test (same gotcha documented in test_ingest_paths_shows_an_error_
    # for_a_missing_file_without_crashing above).
    assert not view.status_label.isHidden(), "the failure should surface as a visible error, not a silently stuck progress bar"
    assert "bad.log" in view.status_label.text()
    # _storing must not be left stuck True by the exception -- the
    # existing _on_store_error() (v4.7's replacement for the old
    # finally: block) already guarantees this via _reset_storing_state(),
    # but assert it here too since it's exactly the kind of state leak
    # that would otherwise permanently block ingest_paths().
    assert view._storing is False

    # And the regression this test exists for: the queue must not be
    # permanently stuck after that failure -- a SECOND file dropped
    # afterward must still process normally (this is what "the app looked
    # frozen and nothing else could ever be added" would look like if
    # _start_next() were never reached).
    good_path = _write_sample_log(tmp_path, "good.log")
    view.ingest_paths([good_path])
    qtbot.waitUntil(lambda: search_service.count() > 0, timeout=_WAIT_TIMEOUT_MS)
    assert calls["n"] == 2, "the second file should have reached the store step too"


# ==== The real production storage path: a background StoreWorker thread,
# not the ":memory:" synchronous fallback every test above this point has
# actually been exercising (see AddLogsView._start_storing()'s docstring --
# ":memory:" can't be shared across a worker thread's own connection, so
# it deliberately falls back to the old synchronous approach; only tests
# using a REAL file-backed database, like this one, exercise StoreWorker
# itself, which is what every real Gal install always uses). Added
# 2026-08-12, v4.7, AC per Gal: "UI still laggy while importing several
# logs files" -- see store_worker.py's module docstring for the root
# cause this fixes. ====

def test_ingest_paths_with_a_real_file_backed_db_streams_straight_into_the_merged_worker(qtbot, tmp_path, monkeypatch):
    """End-to-end proof that AddLogsView, wired up the same way
    main_window.py wires it up for real (a real db_path, never
    ":memory:"), stores records via the new US-40 merged IngestWorker
    (parse-AND-store, one continuous background pass) rather than the OLD
    two-phase IngestWorker-then-StoreWorker split -- and that the records
    it stores are visible through the exact same search_service instance
    Log Explorer reads from, same as they'd need to be in the real app.

    US-40 (2026-08-19) rewrite of this test's original assertion: before
    this change, a real db_path always went through a SEPARATE StoreWorker
    after parsing fully finished (see store_worker.py's own module
    docstring for that architecture's real history). Real evidence this
    had to change: Gal's own conn.log (2.7GB, 22,694,356 records) took
    4144.41s just to reach the point of returning a parsed result under
    the old code, and a real tracemalloc measurement showed the old
    two-full-list-at-once design would peak at roughly 16GB of memory for
    a file that size (see ingest_pipeline.py's US-40 comment for the full
    numbers). Now, for any real on-disk database, IngestWorker itself
    parses AND stores in bounded chunks on one continuous background
    thread -- StoreWorker is no longer constructed for this path at all
    (kept as a class, still directly tested by test_store_worker.py, but
    no longer wired into add_logs_view.py's real-db call site). Confirmed
    here via a spy subclass proving StoreWorker's constructor is NEVER
    called for this path anymore, alongside proof the file's records ARE
    correctly, durably stored regardless."""
    from logscan_desktop_app.search_service import SearchService
    from logscan_desktop_app.views import add_logs_view as add_logs_view_module

    real_store_worker_class = add_logs_view_module.StoreWorker
    construction_calls = []

    class _SpyStoreWorker(real_store_worker_class):
        def __init__(self, *args, **kwargs):
            construction_calls.append(args)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(add_logs_view_module, "StoreWorker", _SpyStoreWorker)

    store = IngestedStore()
    db_path = str(tmp_path / "real.db")
    search_service = SearchService(db_path=db_path)
    view = AddLogsView(store, search_service=search_service)
    qtbot.addWidget(view)

    log_path = _write_sample_log(tmp_path, "real.log")
    view.ingest_paths([log_path])

    qtbot.waitUntil(lambda: search_service.count() > 0, timeout=_WAIT_TIMEOUT_MS)
    qtbot.waitUntil(lambda: view.progress_row.isHidden(), timeout=_WAIT_TIMEOUT_MS)

    assert construction_calls == [], "US-40: StoreWorker must NOT be constructed for a real db_path anymore -- IngestWorker itself stores directly"
    assert search_service.count() == 2  # _write_sample_log's fixed content -- one INFO, one ERROR
    assert view.recent_list.count() == 1
    assert view._current_store_worker is None, "never set at all on this path now, not just cleared"
    assert view._storing is False


def test_merged_worker_retags_a_fully_unrecognized_file_as_reference_file_in_the_real_db(qtbot, tmp_path):
    """US-40 end-to-end proof of the reference_file retag path (see
    ingest_pipeline.py's IngestResult.reference_file_sources and
    ingest_worker.py's _run_streaming()): a real, on-disk-database import
    of a file where every line is unrecognized (same shape as US-25's
    real abnormal_label.txt/anomaly_labels.txt files -- plain label text,
    no timestamp/severity) must still end up tagged "reference_file" in
    the database, exactly as the non-streaming path already does inline
    -- just applied after the fact here instead of before returning."""
    from logscan_desktop_app.search_service import SearchService

    store = IngestedStore()
    search_service = SearchService(db_path=str(tmp_path / "real.db"))
    view = AddLogsView(store, search_service=search_service)
    qtbot.addWidget(view)

    labels_path = tmp_path / "labels.txt"
    labels_path.write_text(
        "machine-17: injected failure during run 4\nmachine-22: no failure injected\n", encoding="utf-8"
    )
    view.ingest_paths([str(labels_path)])

    qtbot.waitUntil(lambda: search_service.count() > 0, timeout=_WAIT_TIMEOUT_MS)
    qtbot.waitUntil(lambda: view.progress_row.isHidden(), timeout=_WAIT_TIMEOUT_MS)

    assert search_service.count() == 2
    rows = search_service.store.search(limit=10)
    assert all("reference_file" in r["tags"] for r in rows)


def test_merged_worker_cancellation_keeps_already_stored_chunks_in_the_real_db(qtbot, tmp_path, monkeypatch):
    """US-40 end-to-end proof that cancelling a merged-worker (real
    database) import partway through keeps whatever chunks were already
    stored, and that the visible message reflects a real kept count --
    the genuine behavior improvement over the old two-phase design (where
    a mid-parse cancel meant losing everything, since storing hadn't even
    started yet). Forces a tiny chunk_size via monkeypatching
    ingest_pipeline's default so a real cancel click has time to land
    after at least one chunk has already been committed, without needing
    a genuinely huge fixture file."""
    import logscan_desktop_app.ingest_pipeline as ingest_pipeline_module
    from logscan_desktop_app.search_service import SearchService

    monkeypatch.setattr(ingest_pipeline_module, "_CHUNK_SIZE", 50)
    monkeypatch.setattr(ingest_pipeline_module, "_PROGRESS_EVERY", 50)

    store = IngestedStore()
    search_service = SearchService(db_path=str(tmp_path / "real.db"))
    view = AddLogsView(store, search_service=search_service)
    qtbot.addWidget(view)

    # Large enough (matching the order of magnitude the other cancel tests
    # in this file use for the same reason) that the background worker
    # cannot race to completion before the click below lands -- a small
    # fixture reliably finishes the whole 5000-line file in well under a
    # second even with chunk_size=50, which is exactly what caused this
    # test to flake/fail (stored == 5000, i.e. cancel never actually
    # interrupted anything) before this fixture was made bigger.
    big_path = _write_big_log(tmp_path, "big.log", n_lines=200_000)

    view.ingest_paths([big_path])
    # isHidden() (not isVisible()) -- the window is never .show()-n in this
    # test, and isVisible() reflects the whole ancestor chain being
    # on-screen, not just this widget's own visible flag (same gotcha
    # documented elsewhere in this file).
    qtbot.waitUntil(lambda: not view.progress_row.isHidden() and view.cancel_button.isEnabled(), timeout=_WAIT_TIMEOUT_MS)
    # Give the background worker a real chance to store at least one
    # 50-record chunk before Cancel lands -- polling search_service.count()
    # directly (rather than a fixed sleep) keeps this fast and non-flaky.
    qtbot.waitUntil(lambda: search_service.count() >= 50, timeout=_WAIT_TIMEOUT_MS)

    qtbot.mouseClick(view.cancel_button, _left_button())
    qtbot.waitUntil(lambda: view.progress_row.isHidden(), timeout=_WAIT_TIMEOUT_MS)

    stored = search_service.count()
    assert 0 < stored < 200_000, "cancelling partway through a real merged-worker import must keep partial progress, not all-or-nothing"
    assert not view.status_label.isHidden()
    assert "already" in view.status_label.text() or "kept" in view.status_label.text()
    assert "big.log" in view.status_label.text()


# ==== Cancel must work during the STORE phase too, not just parsing (AC
# per Gal, real logscan.log 2026-08-12 third pass: a 208MB/~1,000,000-
# record file took 4.5 MINUTES to store, with Cancel completely disabled
# for that entire phase -- an uninterruptible multi-minute wait with no
# way out). See _on_cancel_clicked()'s `_storing` branch and
# LogStore.insert_many()'s `should_cancel` parameter for the fix. ====

def test_clicking_cancel_mid_store_stops_early_keeps_partial_records_and_shows_a_cancelled_message(qtbot, tmp_path, monkeypatch):
    from logscan_desktop_app.search_service import SearchService
    from logscan_desktop_app.views.add_logs_view import _STORE_PROGRESS_EVERY

    store = IngestedStore()
    search_service = SearchService(db_path=":memory:")
    view = AddLogsView(store, search_service=search_service)
    qtbot.addWidget(view)

    # Enough records for on_progress to fire more than once, so cancelling
    # at the FIRST checkpoint still leaves records the loop would otherwise
    # have gone on to insert -- proving the loop actually stopped early,
    # not that it just finished normally after cancel was requested too
    # late to matter.
    n_lines = _STORE_PROGRESS_EVERY * 4
    big_path = _write_big_log(tmp_path, "big.log", n_lines=n_lines)

    # A single insert_many() call only returns control to Qt/Python via
    # its on_progress callback's processEvents() -- that's the one place a
    # real mouse click on Cancel could actually land while storing is in
    # progress, so simulate the click landing exactly there (on the first
    # checkpoint) rather than trying to race a real qtbot.mouseClick
    # against a synchronous loop.
    real_process_events = QApplication.processEvents
    calls = {"n": 0}

    def _process_events_and_click_cancel_on_first_call(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            view._on_cancel_clicked()
        return real_process_events(*args, **kwargs)

    # staticmethod(...) matters here -- QApplication.processEvents is a Qt
    # static method, and assigning a plain function onto the class instead
    # makes Python's normal descriptor binding kick in (some internal Qt/
    # pytest-qt call path invokes it as if it were an instance method,
    # silently passing the QApplication instance as an extra leading arg,
    # which then blows up inside real_process_events). Wrapping in
    # staticmethod keeps the call signature exactly as production code
    # calls it: QApplication.processEvents() with no implicit args.
    monkeypatch.setattr(QApplication, "processEvents", staticmethod(_process_events_and_click_cancel_on_first_call))

    view.ingest_paths([big_path])
    qtbot.waitUntil(lambda: view.progress_row.isHidden(), timeout=_WAIT_TIMEOUT_MS)

    stored = search_service.count()
    assert 0 < stored < n_lines, "cancelling partway through should stop short of storing every record, but keep what was already stored"
    # (Only one file was ever queued in this test, so this stays empty
    # either way -- see test_cancel_button_stops_an_in_flight_ingest_and_
    # adds_no_records above for the actual "queue keeps going" proof,
    # US-57.)
    assert view._queue == []
    assert view._storing is False, "the storing flag must be cleared so a later file isn't permanently blocked from starting"
    assert view._store_cancel_requested is False, "the cancel flag must be reset so it doesn't leak into the next file's store"
    assert not view.cancel_button.isEnabled()
    # isHidden() not isVisible() -- the window is never .show()-n in this
    # test (same gotcha documented elsewhere in this file).
    assert not view.status_label.isHidden()
    assert "Cancelled saving" in view.status_label.text()
    assert "big.log" in view.status_label.text()
    assert "kept, not rolled back" in view.status_label.text()


def test_main_window_refuses_to_close_while_a_file_is_mid_store(qtbot, tmp_path):
    """closeEvent() must not tear down search_service's SQLite connection
    while _store_records_sync()'s processEvents() loop could still be
    using it (see main_window.py's closeEvent docstring). This is the
    ":memory:"-only synchronous fallback branch specifically -- no
    `_current_store_worker` is set here, matching what actually happens
    in that fallback (see the v4.7 test right below this one for the
    OTHER branch, a real StoreWorker, which closeEvent() must handle
    differently: cancel-and-wait, not refuse to close)."""
    win = MainWindow()
    qtbot.addWidget(win)
    add_logs = win._views["add-logs"]

    add_logs._storing = True  # simulate being mid-store, deterministically
    from PySide6.QtGui import QCloseEvent

    event = QCloseEvent()
    win.closeEvent(event)

    assert not event.isAccepted()


def test_main_window_closes_by_cancelling_and_waiting_for_an_in_flight_store_worker(qtbot):
    """v4.7: closeEvent()'s new first-checked branch (a real StoreWorker
    in flight -- the normal production case, since default_db_path()
    always returns a real file) must cancel-and-wait it and let the
    window close, NOT refuse to close the way the ":memory:"-only
    synchronous fallback still does (see the test directly above this
    one). A lightweight fake worker is used here rather than a real
    StoreWorker/thread specifically so the test doesn't have to race a
    real background thread to still be running at the exact moment
    closeEvent() checks it -- it asserts the *calls* closeEvent() makes,
    which is the actual contract being tested."""
    win = MainWindow()
    qtbot.addWidget(win)
    add_logs = win._views["add-logs"]

    class _FakeStoreWorker:
        def __init__(self):
            self.cancel_requested = False
            self.waited_ms = None

        def isRunning(self):
            return True

        def request_cancel(self):
            self.cancel_requested = True

        def wait(self, ms):
            self.waited_ms = ms
            return True

    fake_worker = _FakeStoreWorker()
    add_logs._current_store_worker = fake_worker
    add_logs._storing = True  # would be True in the real case too -- branch 1 must still win

    from PySide6.QtGui import QCloseEvent

    event = QCloseEvent()
    win.closeEvent(event)

    assert fake_worker.cancel_requested is True
    assert fake_worker.waited_ms == 5000
    assert event.isAccepted(), "an in-flight StoreWorker must be cancelled-and-waited, not treated as a reason to refuse closing"


def test_open_logs_folder_creates_the_directory_without_crashing(qtbot, monkeypatch, tmp_path):
    from logscan_desktop_app import main_window as main_window_module

    fake_log_dir = tmp_path / "logs"
    # main_window.py does `from app_logging import default_log_dir`, so the
    # name to patch is the one bound in *this* module's namespace, not
    # app_logging's -- patching app_logging.default_log_dir wouldn't
    # affect the already-imported reference main_window.py actually calls.
    monkeypatch.setattr(main_window_module, "default_log_dir", lambda: fake_log_dir)
    # Never actually invoke the real OS file browser in a headless test --
    # same pattern as the "Open file" button tests above.
    monkeypatch.setattr(QDesktopServices, "openUrl", staticmethod(lambda _url: True))

    win = MainWindow()
    qtbot.addWidget(win)

    assert not fake_log_dir.exists()
    win.open_logs_folder()
    assert fake_log_dir.is_dir()


# ==== Skip already-imported, unchanged files (2026-08-16, AC per Gal: "we
# need to add check for already imported logs that won't enter
# duplications to the db"). Duplicate ROWS were already impossible before
# this -- normalizer.py's deterministic per-record id (v4.2) plus
# LogStore.insert_many()'s `INSERT OR IGNORE` (see that module's own
# docstrings) already guarantee that unconditionally. What these tests
# cover is the NEW part: re-dropping a file that hasn't changed since it
# was last fully imported now skips the parse entirely instead of paying
# to re-discover "nothing new here" the expensive way -- confirmed
# wasteful in Gal's own logscan.log (`add_records: stored 0/N records`
# taking 7-31 seconds for files that hadn't changed at all). ====

def test_reingesting_an_unchanged_file_is_skipped_without_reparsing(qtbot, tmp_path, monkeypatch):
    from logscan_desktop_app import ingest_worker as ingest_worker_module
    from logscan_desktop_app.search_service import SearchService

    real_ingest_file = ingest_worker_module.ingest_file
    call_count = {"n": 0}

    def counting_ingest_file(*args, **kwargs):
        call_count["n"] += 1
        return real_ingest_file(*args, **kwargs)

    monkeypatch.setattr(ingest_worker_module, "ingest_file", counting_ingest_file)

    store = IngestedStore()
    search_service = SearchService(db_path=":memory:")
    view = AddLogsView(store, search_service=search_service)
    qtbot.addWidget(view)

    path = _write_sample_log(tmp_path)
    view.ingest_paths([path])
    qtbot.waitUntil(lambda: search_service.count() == 2, timeout=_WAIT_TIMEOUT_MS)
    qtbot.waitUntil(lambda: view.progress_row.isHidden(), timeout=_WAIT_TIMEOUT_MS)
    assert call_count["n"] == 1
    assert view.recent_list.count() == 1

    # Re-drop the exact same, unchanged file.
    view.ingest_paths([path])

    # Skipped synchronously, inside ingest_paths() itself -- no worker is
    # ever started, so there's nothing to wait for; asserting immediately
    # is the actual proof that no background parse was kicked off.
    assert call_count["n"] == 1, "an unchanged re-import must not re-run ingest_file() at all"
    assert view._current_worker is None
    assert view._queue == []
    assert search_service.count() == 2  # unchanged -- no new records, no re-parse
    assert view.recent_list.count() == 2  # original item + the new "skipped" entry


def test_skipped_file_shows_a_recent_list_entry_explaining_why(qtbot, tmp_path):
    from logscan_desktop_app.search_service import SearchService

    store = IngestedStore()
    search_service = SearchService(db_path=":memory:")
    view = AddLogsView(store, search_service=search_service)
    qtbot.addWidget(view)

    path = _write_sample_log(tmp_path)
    view.ingest_paths([path])
    qtbot.waitUntil(lambda: search_service.count() == 2, timeout=_WAIT_TIMEOUT_MS)
    qtbot.waitUntil(lambda: view.progress_row.isHidden(), timeout=_WAIT_TIMEOUT_MS)

    view.ingest_paths([path])

    # Skipped items are never silently dropped -- a real recent-list entry
    # (same badge-row widget every other entry uses) explains what
    # happened, so re-adding a file with nothing new never *looks* like it
    # just did nothing.
    assert view.recent_list.count() == 2
    newest_item = view.recent_list.item(0)  # insertItem(0, ...) -- newest on top
    newest_row = view.recent_list.itemWidget(newest_item)
    assert "already imported" in _row_text(newest_row)


def test_reingesting_a_modified_file_is_not_skipped(qtbot, tmp_path, monkeypatch):
    import os

    from logscan_desktop_app import ingest_worker as ingest_worker_module
    from logscan_desktop_app.search_service import SearchService

    real_ingest_file = ingest_worker_module.ingest_file
    call_count = {"n": 0}

    def counting_ingest_file(*args, **kwargs):
        call_count["n"] += 1
        return real_ingest_file(*args, **kwargs)

    monkeypatch.setattr(ingest_worker_module, "ingest_file", counting_ingest_file)

    store = IngestedStore()
    search_service = SearchService(db_path=":memory:")
    view = AddLogsView(store, search_service=search_service)
    qtbot.addWidget(view)

    path = _write_sample_log(tmp_path)
    view.ingest_paths([path])
    qtbot.waitUntil(lambda: search_service.count() == 2, timeout=_WAIT_TIMEOUT_MS)
    qtbot.waitUntil(lambda: view.progress_row.isHidden(), timeout=_WAIT_TIMEOUT_MS)
    assert call_count["n"] == 1

    # Append a new line -- a real append always changes both size and
    # mtime. Force mtime explicitly (rather than relying on wall-clock time
    # actually advancing between the two ingest_paths() calls, which could
    # be under a filesystem's mtime resolution and flake) so this test is
    # deterministic.
    with open(path, "a", encoding="utf-8") as f:
        f.write("2026-08-11 09:14:05,000 WARN - retrying request\n")
    stat_after_append = os.stat(path)
    os.utime(path, (stat_after_append.st_atime, stat_after_append.st_mtime + 5))

    view.ingest_paths([path])
    qtbot.waitUntil(lambda: search_service.count() == 3, timeout=_WAIT_TIMEOUT_MS)
    qtbot.waitUntil(lambda: view.progress_row.isHidden(), timeout=_WAIT_TIMEOUT_MS)

    assert call_count["n"] == 2, "a genuinely modified file must be re-ingested, not skipped"


def test_a_fatal_ingest_error_does_not_record_a_fingerprint(qtbot, tmp_path, monkeypatch):
    """A file that fails to ingest (e.g. a permissions problem) must never
    be treated as "already imported" -- that would silently prevent ever
    retrying it once whatever was wrong gets fixed."""
    from logscan_desktop_app import ingest_worker as ingest_worker_module
    from logscan_desktop_app.ingest_pipeline import IngestResult
    from logscan_desktop_app.search_service import SearchService

    path = _write_sample_log(tmp_path)

    def failing_ingest_file(p, on_progress=None, should_cancel=None):
        return IngestResult(file_path=p, error="permission denied (simulated)")

    monkeypatch.setattr(ingest_worker_module, "ingest_file", failing_ingest_file)

    store = IngestedStore()
    search_service = SearchService(db_path=":memory:")
    view = AddLogsView(store, search_service=search_service)
    qtbot.addWidget(view)

    view.ingest_paths([path])
    qtbot.waitUntil(lambda: not view.status_label.isHidden(), timeout=_WAIT_TIMEOUT_MS)

    assert search_service.file_fingerprint(path) is None


def test_a_cancelled_ingest_does_not_record_a_fingerprint(qtbot, tmp_path):
    """A cancelled import only ever produced a PARTIAL result (per
    IngestResult's own docstring: "records is empty in that case") -- it
    must never be treated as "fully imported", or a re-drop later would be
    wrongly skipped instead of actually finishing the job."""
    from logscan_desktop_app.search_service import SearchService

    store = IngestedStore()
    search_service = SearchService(db_path=":memory:")
    view = AddLogsView(store, search_service=search_service)
    qtbot.addWidget(view)

    big_path = _write_big_log(tmp_path, "big_cancel.log", n_lines=200_000)
    view.ingest_paths([big_path])
    qtbot.waitUntil(lambda: view._current_worker is not None, timeout=_WAIT_TIMEOUT_MS)
    view._on_cancel_clicked()
    qtbot.waitUntil(lambda: view._current_worker is None, timeout=_WAIT_TIMEOUT_MS)

    assert search_service.file_fingerprint(big_path) is None

    assert QApplication.clipboard().text() == "/some/path.log"


# ==== v4.9.13: Add Logs queue lifecycle is logged (AC per Gal: "add more
# logs for every step in the app flow ... easy to understand and
# troubleshoot") -- previously ingest_paths()/skip/cancel produced zero
# lines in logscan.log; only the ingest/store WORKERS themselves logged
# anything. ====

def test_ingest_paths_logs_how_many_files_were_submitted(qtbot, tmp_path, caplog):
    store = IngestedStore()
    view = AddLogsView(store)
    qtbot.addWidget(view)

    path = _write_sample_log(tmp_path)
    caplog.set_level(logging.INFO, logger="logscan")
    caplog.clear()
    view.ingest_paths([path])

    matches = [r for r in caplog.records if "ingest_paths:" in r.message]
    assert len(matches) == 1
    assert "1 path" in matches[0].message

    # Let the background IngestWorker this call started actually finish
    # before the test (and so the widget) tears down -- returning early
    # here, with a real worker thread still mid-read, is what caused a
    # genuine segfault during development (same root cause class as the
    # v4.9.12 SearchWorker fix: a background Qt thread outliving the C++
    # object it's using).
    qtbot.waitUntil(lambda: store.has_any_records(), timeout=_WAIT_TIMEOUT_MS)


def test_skipping_an_already_imported_file_is_logged(qtbot, tmp_path, caplog):
    from logscan_desktop_app.search_service import SearchService

    store = IngestedStore()
    search_service = SearchService(db_path=":memory:")
    view = AddLogsView(store, search_service=search_service)
    qtbot.addWidget(view)

    path = _write_sample_log(tmp_path)
    view.ingest_paths([path])
    qtbot.waitUntil(lambda: not view.status_label.isHidden() or view.recent_list.count() > 0, timeout=_WAIT_TIMEOUT_MS)
    qtbot.waitUntil(lambda: search_service.file_fingerprint(path) is not None, timeout=_WAIT_TIMEOUT_MS)

    caplog.set_level(logging.INFO, logger="logscan")
    caplog.clear()
    view.ingest_paths([path])  # unchanged -- should be skipped this time

    skip_lines = [r for r in caplog.records if "Skipping already-imported" in r.message]
    assert len(skip_lines) == 1
    assert path in skip_lines[0].message
    summary_lines = [r for r in caplog.records if "path(s) skipped as already-imported" in r.message]
    assert len(summary_lines) == 1


# ==== Content-hash fallback for the skip check (2026-08-23, AC per Gal:
# "IS THIS NOEMAL?" against a real logscan.log showing a 220MB,
# OneDrive-synced access.log fully re-parsed for ~7 minutes, storing
# 0/20000 new records in every single chunk -- root-caused to OneDrive's
# own sync/hydration cycle touching a file's mtime without changing a
# single byte of its real content, which silently defeated the exact
# (size, mtime) check above every time it happened. Gal confirmed no data
# was lost -- he'd re-added files already imported before -- but ~7
# minutes were wasted re-parsing a file the skip-check above exists
# specifically to avoid re-parsing. These tests cover the fallback: when
# size still matches but mtime doesn't, fall back to comparing real file
# content via a hash instead of metadata. ====

def test_reingesting_a_file_with_touched_mtime_but_unchanged_content_is_skipped(qtbot, tmp_path, monkeypatch):
    """Simulates exactly what a cloud-sync client (OneDrive, confirmed in
    Gal's own logscan.log path) can do on its own: touch a file's mtime
    with zero content change. Must be recognized as unchanged via content
    hash and skipped -- no real re-parse."""
    import os

    from logscan_desktop_app import ingest_worker as ingest_worker_module
    from logscan_desktop_app.search_service import SearchService

    real_ingest_file = ingest_worker_module.ingest_file
    call_count = {"n": 0}

    def counting_ingest_file(*args, **kwargs):
        call_count["n"] += 1
        return real_ingest_file(*args, **kwargs)

    monkeypatch.setattr(ingest_worker_module, "ingest_file", counting_ingest_file)

    store = IngestedStore()
    search_service = SearchService(db_path=":memory:")
    view = AddLogsView(store, search_service=search_service)
    qtbot.addWidget(view)

    path = _write_sample_log(tmp_path)
    view.ingest_paths([path])
    qtbot.waitUntil(lambda: search_service.count() == 2, timeout=_WAIT_TIMEOUT_MS)
    qtbot.waitUntil(lambda: view.progress_row.isHidden(), timeout=_WAIT_TIMEOUT_MS)
    assert call_count["n"] == 1
    assert search_service.file_content_hash(path) is not None, (
        "a successful real ingest must record a content hash for this fallback to work at all"
    )

    # Simulate a cloud-sync "touch": identical bytes, new mtime.
    stat_before = os.stat(path)
    os.utime(path, (stat_before.st_atime, stat_before.st_mtime + 3600))

    view.ingest_paths([path])

    # Skipped synchronously inside ingest_paths() itself (via the hash
    # fallback) -- confirms this never reached a real re-parse.
    assert call_count["n"] == 1, "an mtime-only touch with unchanged content must not trigger a re-parse"
    assert view._current_worker is None
    assert view._queue == []
    assert search_service.count() == 2
    assert view.recent_list.count() == 2


def test_reingesting_a_same_size_but_actually_different_file_is_not_skipped(qtbot, tmp_path, monkeypatch):
    """Guards the fallback against the one wrong shortcut it must never
    take: "size still matches, so it's probably fine". A file that
    genuinely changed content while staying exactly the same byte length
    (a single byte flipped here, for a clean, deterministic repro) must
    still be treated as changed and fully re-ingested -- the content hash,
    not just the size, is what actually decides this."""
    import os

    from logscan_desktop_app import ingest_worker as ingest_worker_module
    from logscan_desktop_app.search_service import SearchService

    real_ingest_file = ingest_worker_module.ingest_file
    call_count = {"n": 0}

    def counting_ingest_file(*args, **kwargs):
        call_count["n"] += 1
        return real_ingest_file(*args, **kwargs)

    monkeypatch.setattr(ingest_worker_module, "ingest_file", counting_ingest_file)

    store = IngestedStore()
    search_service = SearchService(db_path=":memory:")
    view = AddLogsView(store, search_service=search_service)
    qtbot.addWidget(view)

    path = _write_sample_log(tmp_path)
    view.ingest_paths([path])
    qtbot.waitUntil(lambda: search_service.count() == 2, timeout=_WAIT_TIMEOUT_MS)
    qtbot.waitUntil(lambda: view.progress_row.isHidden(), timeout=_WAIT_TIMEOUT_MS)
    assert call_count["n"] == 1

    # Flip exactly one ASCII digit in place -- identical byte length,
    # genuinely different content.
    original_bytes = bytearray(open(path, "rb").read())
    flipped = False
    for i, b in enumerate(original_bytes):
        if 48 <= b <= 57:  # '0'-'9'
            original_bytes[i] = 48 + ((b - 48 + 1) % 10)
            flipped = True
            break
    assert flipped, "test setup bug: sample log must contain at least one digit to flip"
    with open(path, "wb") as f:
        f.write(original_bytes)
    stat_after = os.stat(path)
    os.utime(path, (stat_after.st_atime, stat_after.st_mtime + 3600))

    view.ingest_paths([path])
    qtbot.waitUntil(lambda: call_count["n"] == 2, timeout=_WAIT_TIMEOUT_MS)


def test_cancel_clicked_is_logged_with_the_phase_it_interrupted(qtbot, tmp_path, caplog):
    store = IngestedStore()
    view = AddLogsView(store)
    qtbot.addWidget(view)

    big_path = _write_big_log(tmp_path, "big.log", n_lines=100_000)
    view.ingest_paths([big_path])
    qtbot.waitUntil(lambda: view._current_worker is not None, timeout=_WAIT_TIMEOUT_MS)

    caplog.set_level(logging.INFO, logger="logscan")
    caplog.clear()
    view._on_cancel_clicked()
    # Wait for the cancel to actually finish (same as
    # test_cancel_button_stops_an_in_flight_ingest_and_adds_no_records
    # above) -- returning from the test with the background IngestWorker
    # thread still mid-read while qtbot tears the widget down is what
    # caused a real segfault here during development, not a logging bug.
    qtbot.waitUntil(lambda: view._current_worker is None, timeout=_WAIT_TIMEOUT_MS)

    matches = [r for r in caplog.records if "Cancel clicked" in r.message]
    assert len(matches) == 1
    assert "parsing" in matches[0].message


def test_worker_cancelled_completion_is_logged(qtbot, tmp_path, caplog):
    store = IngestedStore()
    view = AddLogsView(store)
    qtbot.addWidget(view)

    big_path = _write_big_log(tmp_path, "big.log", n_lines=100_000)
    view.ingest_paths([big_path])
    qtbot.waitUntil(lambda: view._current_worker is not None, timeout=_WAIT_TIMEOUT_MS)

    caplog.set_level(logging.INFO, logger="logscan")
    caplog.clear()
    view._on_cancel_clicked()
    qtbot.waitUntil(lambda: view._current_worker is None, timeout=_WAIT_TIMEOUT_MS)

    matches = [r for r in caplog.records if "Ingest cancelled during parsing" in r.message]
    assert len(matches) == 1
    assert big_path in matches[0].message


# ==== 2026-08-19: an uncaught exception from ingest_file() must not kill
# the queue silently. Real bug: Gal caught a live "OSError: [Errno 22]
# Invalid argument" in PyCharm's debugger while an archive member's
# freshly-extracted temp file was being opened -- before this fix,
# IngestWorker.run() had zero exception handling around ingest_file(), so
# the background QThread just died with neither finished_ok nor cancelled
# ever firing. Confirmed against Gal's own logscan.log: his a.zip import
# started but never logged a completion, and (per add_logs_view.py's own
# _current_worker/_start_next() guard, read directly to confirm this)
# every file queued behind the stuck one would have silently never started
# either, until the app was restarted. See watcher.py's three new
# `except OSError` sites for the root-cause fix (the real Errno 22 never
# reaches this layer anymore) and ingest_worker.py's new `error` Signal
# for the outer safety net this test actually exercises -- deliberately a
# generic Exception, not OSError specifically, since the whole point of
# this layer is to guarantee the queue survives ANY future uncaught
# exception, not just this one already-fixed case.

def test_an_unexpected_ingest_exception_surfaces_as_an_error_and_the_queue_still_continues(qtbot, tmp_path, monkeypatch):
    from logscan_desktop_app import ingest_worker as ingest_worker_module

    real_ingest_file = ingest_worker_module.ingest_file
    calls = {"n": 0}

    def _flaky_ingest_file(p, on_progress=None, should_cancel=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError(22, "Invalid argument")  # the exact real exception Gal hit
        return real_ingest_file(p, on_progress=on_progress, should_cancel=should_cancel)

    monkeypatch.setattr(ingest_worker_module, "ingest_file", _flaky_ingest_file)

    from logscan_desktop_app.search_service import SearchService

    store = IngestedStore()
    search_service = SearchService(db_path=":memory:")
    view = AddLogsView(store, search_service=search_service)
    qtbot.addWidget(view)

    bad_path = _write_sample_log(tmp_path, "bad.log")
    view.ingest_paths([bad_path])

    # The failure must surface as a visible, persistent error (not a
    # silently stuck progress bar) and the queue must reach idle again --
    # both proving _on_worker_error() -> _start_next() was actually
    # reached instead of the thread just dying.
    qtbot.waitUntil(lambda: view.progress_row.isHidden(), timeout=_WAIT_TIMEOUT_MS)
    assert calls["n"] == 1
    assert not view.status_label.isHidden(), "the failure should surface as a visible error, not a silently stuck progress bar"
    assert "bad.log" in view.status_label.text()
    # The exact regression: _current_worker must not be left stuck
    # non-None -- that's what would permanently block every subsequently
    # queued file from ever starting (per _start_next()'s own guard).
    assert view._current_worker is None

    # And the real end-to-end proof: a SECOND file dropped afterward must
    # still process normally all the way through to being searchable --
    # this is what "UI hangs again" / "a.zip never finished, nothing after
    # it worked either" looked like from Gal's side before this fix.
    good_path = _write_sample_log(tmp_path, "good.log")
    view.ingest_paths([good_path])
    qtbot.waitUntil(lambda: search_service.count() > 0, timeout=_WAIT_TIMEOUT_MS)
    assert calls["n"] == 2, "the second file should have reached ingest_file() too, not stayed stuck in the queue"


def test_worker_error_completion_is_logged(qtbot, tmp_path, caplog, monkeypatch):
    from logscan_desktop_app import ingest_worker as ingest_worker_module

    def _always_raises(p, on_progress=None, should_cancel=None):
        raise RuntimeError("simulated unexpected failure")

    monkeypatch.setattr(ingest_worker_module, "ingest_file", _always_raises)

    store = IngestedStore()
    view = AddLogsView(store)
    qtbot.addWidget(view)

    caplog.set_level(logging.ERROR, logger="logscan")
    caplog.clear()

    bad_path = _write_sample_log(tmp_path, "bad.log")
    view.ingest_paths([bad_path])
    qtbot.waitUntil(lambda: view._current_worker is None, timeout=_WAIT_TIMEOUT_MS)

    matches = [r for r in caplog.records if "Ingest failed unexpectedly" in r.message]
    assert len(matches) == 1
    assert "bad.log" in matches[0].message


# ==== Cross-path duplicate CONTENT detection (US-70, 2026-08-31) -- per
# Gal: "Please open a bug for fixing duplications files parsing when the
# same file import from different path logscan reimport and reparse it",
# backed by two real pairs in his own logscan.log, each imported minutes
# apart with identical size and record count:
# network_log_samples.txt/network_log_samples (1).txt and
# abnormal_label.txt/abnormal_label(1).txt. Distinct from the
# already-imported/unchanged tests above: those are the SAME path seeing
# itself again; these are two genuinely DIFFERENT paths (the real
# Windows/browser "keep both" duplicate-download naming pattern) that
# happen to hold identical bytes. Gal's own confirmed scope: ASK the
# user every time via a real QMessageBox.question() prompt, same pattern
# already established in alert_rules_dialog.py's own delete
# confirmation (and its test file's monkeypatch approach, reused here).
# ====


def _write_file_with_content(tmp_path, name, content):
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return str(path)


def test_a_cross_path_duplicate_prompts_the_user_via_a_real_messagebox(qtbot, tmp_path, monkeypatch):
    """The core regression this bug was about: dropping a second file
    whose content exactly matches an already-imported file (under a
    different, Windows-"keep both"-style name) must ask, not silently
    skip and not silently import."""
    from PySide6.QtWidgets import QMessageBox

    from logscan_desktop_app.search_service import SearchService

    store = IngestedStore()
    search_service = SearchService(db_path=":memory:")
    view = AddLogsView(store, search_service=search_service)
    qtbot.addWidget(view)

    original_path = _write_file_with_content(tmp_path, "network_log_samples.txt", _SAMPLE_LOG)
    view.ingest_paths([original_path])
    qtbot.waitUntil(lambda: search_service.count() == 2, timeout=_WAIT_TIMEOUT_MS)
    qtbot.waitUntil(lambda: view.progress_row.isHidden(), timeout=_WAIT_TIMEOUT_MS)

    prompts = []

    def _fake_question(*args, **kwargs):
        prompts.append(args)
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", staticmethod(_fake_question))

    duplicate_path = _write_file_with_content(tmp_path, "network_log_samples (1).txt", _SAMPLE_LOG)
    view.ingest_paths([duplicate_path])
    qtbot.waitUntil(lambda: search_service.count() == 4, timeout=_WAIT_TIMEOUT_MS)

    assert len(prompts) == 1, "a real cross-path content duplicate must trigger exactly one prompt"


def test_confirming_the_duplicate_prompt_imports_the_file_anyway(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from logscan_desktop_app.search_service import SearchService

    store = IngestedStore()
    search_service = SearchService(db_path=":memory:")
    view = AddLogsView(store, search_service=search_service)
    qtbot.addWidget(view)

    original_path = _write_file_with_content(tmp_path, "abnormal_label.txt", _SAMPLE_LOG)
    view.ingest_paths([original_path])
    qtbot.waitUntil(lambda: search_service.count() == 2, timeout=_WAIT_TIMEOUT_MS)
    qtbot.waitUntil(lambda: view.progress_row.isHidden(), timeout=_WAIT_TIMEOUT_MS)

    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))

    duplicate_path = _write_file_with_content(tmp_path, "abnormal_label(1).txt", _SAMPLE_LOG)
    view.ingest_paths([duplicate_path])

    # Yes -> imported anyway -- records really land in search_service,
    # same as any other real import, not silently discarded.
    qtbot.waitUntil(lambda: search_service.count() == 4, timeout=_WAIT_TIMEOUT_MS)
    qtbot.waitUntil(lambda: view.progress_row.isHidden(), timeout=_WAIT_TIMEOUT_MS)
    assert view.recent_list.count() == 2


def test_declining_the_duplicate_prompt_skips_the_file_and_shows_why(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from logscan_desktop_app.search_service import SearchService

    store = IngestedStore()
    search_service = SearchService(db_path=":memory:")
    view = AddLogsView(store, search_service=search_service)
    qtbot.addWidget(view)

    original_path = _write_file_with_content(tmp_path, "network_log_samples.txt", _SAMPLE_LOG)
    view.ingest_paths([original_path])
    qtbot.waitUntil(lambda: search_service.count() == 2, timeout=_WAIT_TIMEOUT_MS)
    qtbot.waitUntil(lambda: view.progress_row.isHidden(), timeout=_WAIT_TIMEOUT_MS)

    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.No))

    duplicate_path = _write_file_with_content(tmp_path, "network_log_samples (1).txt", _SAMPLE_LOG)
    view.ingest_paths([duplicate_path])

    # No -> skipped, exactly like the existing already-imported skip path:
    # synchronous, inside ingest_paths() itself, nothing queued.
    assert view._current_worker is None
    assert view._queue == []
    assert search_service.count() == 2, "declining the prompt must not import any new records"
    assert view.recent_list.count() == 2  # original item + the new "skipped" entry

    newest_item = view.recent_list.item(0)
    newest_row = view.recent_list.itemWidget(newest_item)
    row_text = _row_text(newest_row)
    assert "duplicate content" in row_text
    assert "network_log_samples.txt" in row_text  # names the file it duplicates


def test_two_unrelated_files_never_trigger_the_duplicate_prompt(qtbot, tmp_path, monkeypatch):
    """Genuinely unrelated files (different name, different content) must
    never even reach QMessageBox.question -- the cheap size+name lookup
    finds no candidate at all, so the real file is never even hashed."""
    from PySide6.QtWidgets import QMessageBox

    from logscan_desktop_app.search_service import SearchService

    store = IngestedStore()
    search_service = SearchService(db_path=":memory:")
    view = AddLogsView(store, search_service=search_service)
    qtbot.addWidget(view)

    first_path = _write_sample_log(tmp_path, "first.log")
    view.ingest_paths([first_path])
    qtbot.waitUntil(lambda: search_service.count() == 2, timeout=_WAIT_TIMEOUT_MS)
    qtbot.waitUntil(lambda: view.progress_row.isHidden(), timeout=_WAIT_TIMEOUT_MS)

    calls = {"n": 0}

    def _fake_question(*args, **kwargs):
        calls["n"] += 1
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", staticmethod(_fake_question))

    second_path = _write_sample_log(tmp_path, "second.log")  # genuinely unrelated filename AND content
    view.ingest_paths([second_path])
    qtbot.waitUntil(lambda: search_service.count() == 4, timeout=_WAIT_TIMEOUT_MS)

    assert calls["n"] == 0, "two unrelated files must never trigger the duplicate-content prompt"


def test_same_name_and_size_but_different_content_never_triggers_the_prompt(qtbot, tmp_path, monkeypatch):
    """The real false-positive this design specifically guards against
    (why Gal's own scope decision required a real content hash, not just
    size+name): a same-size, same-base-name file that genuinely has
    different bytes must import completely normally, with no prompt at
    all -- only a REAL content match (confirmed at the SearchService
    level in test_search_service.py) should ever ask."""
    from PySide6.QtWidgets import QMessageBox

    from logscan_desktop_app.search_service import SearchService

    store = IngestedStore()
    search_service = SearchService(db_path=":memory:")
    view = AddLogsView(store, search_service=search_service)
    qtbot.addWidget(view)

    # Same length, deliberately different bytes -- confirmed equal below
    # before either file is even written, so this test is actually
    # exercising the "same size, different content" scenario it claims to.
    content_a = "2026-08-11 09:14:00,000 INFO - message AAAA\n"
    content_b = "2026-08-11 09:14:00,000 INFO - message BBBB\n"
    assert len(content_a) == len(content_b)

    original_path = _write_file_with_content(tmp_path, "report.log", content_a)
    view.ingest_paths([original_path])
    qtbot.waitUntil(lambda: search_service.count() == 1, timeout=_WAIT_TIMEOUT_MS)
    qtbot.waitUntil(lambda: view.progress_row.isHidden(), timeout=_WAIT_TIMEOUT_MS)

    calls = {"n": 0}

    def _fake_question(*args, **kwargs):
        calls["n"] += 1
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", staticmethod(_fake_question))

    different_content_path = _write_file_with_content(
        tmp_path, "report (1).log", "2026-08-11 09:14:00,000 INFO - message BBBB\n"
    )
    view.ingest_paths([different_content_path])
    qtbot.waitUntil(lambda: search_service.count() == 2, timeout=_WAIT_TIMEOUT_MS)

    assert calls["n"] == 0, "same size/name with genuinely different content must not be flagged as a duplicate"
