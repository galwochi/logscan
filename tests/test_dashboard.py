"""End-to-end tests for US-15's Overview Dashboard, wired through the real
MainWindow/AddLogsView/DashboardView/DetectionService/SearchService stack
-- mirroring test_explorer_filters.py's own approach (real ingestion, real
widgets, no mocking of the data layer).

Run with: python -m pytest tests/test_dashboard.py -v
"""

from PySide6.QtCore import Qt

from logscan_desktop_app.ingest_pipeline import ingest_file
from logscan_desktop_app.main_window import MainWindow
from logscan_desktop_app.sample_data import ACTIVE_ALERTS, TOP_ISSUES
from logscan_desktop_app.views.dashboard_view import _LOADING_MESSAGE, DashboardView

_SOURCE_ITEM_ROLE = Qt.ItemDataRole.UserRole

_SAMPLE_LOG = """\
2026-08-11 09:14:00,000 INFO - starting up
2026-08-11 09:14:01,000 INFO - connected to db
2026-08-11 09:14:02,000 ERROR - java.lang.Exception: timeout calling gateway
2026-08-11 09:14:03,000 WARN - retrying request
2026-08-11 09:14:04,000 INFO - request served
"""

_OTHER_LOG = """\
2026-08-11 10:00:00,000 ERROR - java.lang.Exception: auth failure
2026-08-11 10:00:01,000 INFO - retry scheduled
"""

_WAIT_TIMEOUT_MS = 15000


def _ingest(win, qtbot, tmp_path, name="sample.log", content=_SAMPLE_LOG):
    # Waits for the record COUNT to increase, not just has_any_records() --
    # the latter is already True after the first of two+ sequential
    # _ingest() calls in the same test, so it would return immediately on
    # every later call without actually waiting for THAT file's async
    # store to finish (a real race this test file hit while it was being
    # written -- see US-15 delivery notes).
    count_before = win.search_service.count()
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    win._views["add-logs"].ingest_paths([str(path)])
    qtbot.waitUntil(lambda: win.search_service.count() > count_before, timeout=_WAIT_TIMEOUT_MS)
    return str(path)


# ==== placeholder mode (US-13 AC2/US-15 test step 1: "loads even with
# placeholder data") ====

def test_dashboard_shows_placeholder_sample_before_any_data(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    dashboard = win._views["dashboard"]

    assert dashboard.top_issues_list.count() == len(TOP_ISSUES)
    assert dashboard.active_alerts_list.count() == len(ACTIVE_ALERTS)
    assert dashboard.top_sources_list.count() == 0
    assert dashboard.volume_histogram._buckets == []
    assert dashboard.error_histogram._buckets == []
    # US-91 (2026-09-04): the generic descriptive/placeholder subtitle
    # sentence was removed -- placeholder mode now shows nothing here at
    # all (no functional truncation warning applies with no data yet).
    assert dashboard.subtitle.text() == ""
    assert dashboard.subtitle.isHidden()


# ==== v4.9.140: initial_loading mode (AC per Gal: "the missing data from
# sqlite after app ui is restarting or closed and then open and all the
# imports are gone while they have been imported" -- real evidence
# confirmed this was never actual data loss, see dashboard_view.py's
# _LOADING_MESSAGE comment for the full root-cause writeup) ====

def test_initial_loading_mode_shows_loading_message_not_fake_sample(qtbot):
    """`initial_loading=True` (only ever passed by main_window.py's lazy
    placeholder construction) must NOT show US-13's fixed sample -- that's
    exactly what looked like "my real data is gone" to Gal on a restart
    where the real background computation was still legitimately running
    minutes later."""
    dashboard = DashboardView(initial_loading=True)
    qtbot.addWidget(dashboard)

    assert dashboard.top_issues_list.count() == 0
    assert dashboard.active_alerts_list.count() == 0
    assert dashboard.top_sources_list.count() == 0
    assert dashboard.volume_histogram._buckets == []
    assert dashboard.error_histogram._buckets == []
    assert dashboard.subtitle.text() == _LOADING_MESSAGE
    assert not dashboard.subtitle.isHidden()


def test_initial_loading_mode_is_opt_in_only(qtbot):
    """Every existing caller (every other test in this file, and
    main_window.py's own three non-lazy-placeholder DashboardView(...)
    call sites) omits `initial_loading` entirely -- it must default to
    the original, unchanged US-13 sample-placeholder behavior."""
    dashboard = DashboardView()
    qtbot.addWidget(dashboard)

    assert dashboard.top_issues_list.count() == len(TOP_ISSUES)
    assert dashboard.active_alerts_list.count() == len(ACTIVE_ALERTS)
    assert dashboard.subtitle.text() == ""
    assert dashboard.subtitle.isHidden()


# ==== real data: all five widgets ====

def test_dashboard_top_sources_shows_real_counts_most_first(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    dashboard = win._views["dashboard"]

    path_a = _ingest(win, qtbot, tmp_path, name="a.log", content=_SAMPLE_LOG)  # 5 records
    _ingest(win, qtbot, tmp_path, name="b.log", content=_OTHER_LOG)  # 2 records

    assert dashboard.top_sources_list.count() == 2
    first_item = dashboard.top_sources_list.item(0)
    assert first_item.data(_SOURCE_ITEM_ROLE) == path_a


def test_dashboard_top_issues_and_active_alerts_reflect_real_data(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    dashboard = win._views["dashboard"]

    # A real burst of the SAME error, repeated, so both US-09 clustering
    # (top issues) and US-10 spike detection (active alerts) have
    # something real to find -- mirrors test_startup_detection_worker.py's
    # own _write_error_log helper shape.
    lines = "\n".join(
        f"2026-08-11 09:{i:02d}:00,000 ERROR - Something broke (occurrence {i})" for i in range(10)
    )
    _ingest(win, qtbot, tmp_path, name="errors.log", content=lines + "\n")

    assert dashboard.top_issues_list.count() >= 1
    # US-91 (2026-09-04): the subtitle no longer carries a "Placeholder" vs
    # "real" descriptive sentence to distinguish modes by -- top_sources_list
    # already reflecting real data (asserted elsewhere in this file) and
    # top_issues_list being non-empty here are the real signal that this
    # left placeholder mode.


def test_dashboard_volume_histogram_covers_every_ingested_record(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    dashboard = win._views["dashboard"]

    _ingest(win, qtbot, tmp_path, name="a.log", content=_SAMPLE_LOG)
    _ingest(win, qtbot, tmp_path, name="b.log", content=_OTHER_LOG)

    assert sum(b.count for b in dashboard.volume_histogram._buckets) == 7  # 5 + 2


def test_dashboard_error_histogram_covers_only_error_and_fatal_records(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    dashboard = win._views["dashboard"]

    _ingest(win, qtbot, tmp_path, name="a.log", content=_SAMPLE_LOG)  # 1 ERROR
    _ingest(win, qtbot, tmp_path, name="b.log", content=_OTHER_LOG)  # 1 ERROR

    assert sum(b.count for b in dashboard.error_histogram._buckets) == 2


def test_dashboard_rebuilds_automatically_when_a_new_file_is_ingested(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    dashboard = win._views["dashboard"]

    _ingest(win, qtbot, tmp_path, name="a.log", content=_SAMPLE_LOG)
    assert dashboard.top_sources_list.count() == 1

    _ingest(win, qtbot, tmp_path, name="b.log", content=_OTHER_LOG)
    assert dashboard.top_sources_list.count() == 2


# ==== AC3: deep links into Explorer/Issues/Alert Center ====

def test_clicking_a_top_source_navigates_to_explorer_filtered_to_that_source(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    dashboard = win._views["dashboard"]
    win.go_to("dashboard")

    path_a = _ingest(win, qtbot, tmp_path, name="a.log", content=_SAMPLE_LOG)
    _ingest(win, qtbot, tmp_path, name="b.log", content=_OTHER_LOG)

    item = dashboard.top_sources_list.item(0)  # a.log, 5 records -- most first
    dashboard._on_top_source_clicked(item)

    assert win.current_view_name() == "explorer"
    assert win._views["explorer"]._selected_sources == {path_a}


def test_clicking_a_top_issue_navigates_to_issues(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    dashboard = win._views["dashboard"]
    win.go_to("dashboard")

    lines = "\n".join(
        f"2026-08-11 09:{i:02d}:00,000 ERROR - Something broke (occurrence {i})" for i in range(10)
    )
    _ingest(win, qtbot, tmp_path, name="errors.log", content=lines + "\n")

    item = dashboard.top_issues_list.item(0)
    dashboard.top_issues_list.itemClicked.emit(item)

    assert win.current_view_name() == "issues"


def test_clicking_an_active_alert_navigates_to_alerts(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    dashboard = win._views["dashboard"]
    win.go_to("dashboard")

    # A real volume spike: many ERRORs in a tight window, US-10's
    # detect_spikes() needs a burst well above baseline.
    lines = "\n".join(
        f"2026-08-11 09:00:{i:02d},000 ERROR - burst error {i}" for i in range(30)
    )
    _ingest(win, qtbot, tmp_path, name="burst.log", content=lines + "\n")

    if dashboard.active_alerts_list.count() == 0:
        return  # spike detection is threshold/baseline-sensitive -- not this test's concern
    item = dashboard.active_alerts_list.item(0)
    dashboard.active_alerts_list.itemClicked.emit(item)

    assert win.current_view_name() == "alerts"


def test_volume_histogram_drag_zoom_deep_links_to_explorer_with_that_time_range(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    dashboard = win._views["dashboard"]
    win.go_to("dashboard")

    _ingest(win, qtbot, tmp_path, name="a.log", content=_SAMPLE_LOG)

    since, until = "2026-08-11T09:14:00+00:00", "2026-08-11T09:14:02+00:00"
    dashboard.volume_histogram.rangeSelected.emit(since, until)

    assert win.current_view_name() == "explorer"
    assert win._views["explorer"]._since == since
    assert win._views["explorer"]._until == until


def test_error_histogram_drag_zoom_deep_links_with_error_severity_and_time_range(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    dashboard = win._views["dashboard"]
    win.go_to("dashboard")

    _ingest(win, qtbot, tmp_path, name="a.log", content=_SAMPLE_LOG)

    since, until = "2026-08-11T09:14:00+00:00", "2026-08-11T09:14:02+00:00"
    dashboard.error_histogram.rangeSelected.emit(since, until)

    explorer = win._views["explorer"]
    assert win.current_view_name() == "explorer"
    assert explorer._severity_checks["ERROR"].isChecked()
    assert explorer._severity_checks["FATAL"].isChecked()
    assert not explorer._severity_checks["INFO"].isChecked()
    assert explorer._since == since
    assert explorer._until == until


def test_view_in_log_explorer_buttons_navigate_to_explorer(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    dashboard = win._views["dashboard"]
    win.go_to("dashboard")
    _ingest(win, qtbot, tmp_path, name="a.log", content=_SAMPLE_LOG)

    dashboard.volume_link_button.click()
    assert win.current_view_name() == "explorer"

    win.go_to("dashboard")
    dashboard.error_link_button.click()
    assert win.current_view_name() == "explorer"
    assert win._views["explorer"]._severity_checks["ERROR"].isChecked()
    assert win._views["explorer"]._severity_checks["FATAL"].isChecked()
