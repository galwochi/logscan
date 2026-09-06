"""Regression tests for the 2026-08-13/14 (v4.9.5) lazy-construction fix.

Gal reported the app going completely silent on launch a SECOND time, even
after v4.9.4's WAL-bloat fix landed and was confirmed working (his WAL file
shrank from 1.6GB to a few KB across the two launch attempts). His
`~/.logscan/logscan.db` had grown to roughly 2.8 million records / 3.57GB
by then -- large enough that the real, synchronous database reads
ExplorerView/IssuesView/AlertsView each run as part of their OWN
`__init__` (Explorer's default `_run_search()`, Issues'
`ranked_issues()` -- up to `DETECTION_MAX_RECORDS` records clustered and
ranked, Alerts' `active_alerts()` -- another up-to-`DETECTION_MAX_RECORDS`
read) were, together, apparently slow enough on his real disk to keep
`MainWindow.__init__()` itself from returning for minutes -- and since
`main.py`'s `run()` only calls `window.show()` AFTER `MainWindow()`
finishes constructing, the window had no chance to appear at all in the
meantime. Not a bug in any of those three reads themselves (they're
correct, and already capped/cached, see v4.8/v4.9.1's own notes) -- just
unconditional, eager, synchronous work that used to be fast enough not to
matter and, at Gal's current real scale, no longer is.

Fix: `MainWindow(lazy=True)` (only `main.py`'s real entry point opts in --
every test, and every other existing call site, keeps using the default
`lazy=False`, fully synchronous, completely unaffected by any of this)
builds Explorer/Issues/Alerts as lightweight empty placeholder `QWidget`s
first, shows the window with Dashboard visible (which needs none of this
data), then swaps in the REAL views -- each still doing its own real,
synchronous, UNCHANGED data read internally -- a moment later via
`QTimer.singleShot(0, ...)`, once the event loop has already painted the
window. This is a one-shot, main-thread-only timer (schedule-for-next-
event-loop-iteration), a different and much safer pattern than the
recurring, cross-thread QTimer that caused v4.9.1's segfault -- see that
version's own writeup for why that one was reverted.

Run with: python -m pytest tests/test_lazy_main_window_construction.py -v
"""

from datetime import datetime

from PySide6.QtWidgets import QLabel, QWidget

from logscan_desktop_app.ingest_pipeline import ingest_file
from logscan_desktop_app.main_window import MainWindow
from logscan_desktop_app.search_service import SearchService
from logscan_desktop_app.views.alerts_view import AlertsView
from logscan_desktop_app.views.dashboard_view import _LOADING_MESSAGE
from logscan_desktop_app.views.explorer_view import ExplorerView
from logscan_desktop_app.views.issues_view import IssuesView

BASE = datetime(2026, 8, 11, 9, 0, 0)


def _write_error_log(tmp_path, filename="app.log", n_errors=5):
    """A small real log file with a handful of ERROR lines -- real
    ingestion (not hand-built objects), matching this project's own
    "a real bug caught via real data" precedent (see test_detection_
    service.py's module docstring)."""
    path = tmp_path / filename
    lines = []
    for i in range(n_errors):
        ts = BASE.strftime("%Y-%m-%d %H:%M:%S,000")
        lines.append(f"{ts} ERROR - Something broke (occurrence {i})")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(path)


def test_default_construction_is_completely_unaffected(qtbot, tmp_path):
    """lazy defaults to False -- every existing call site (every test in
    this whole suite included) must see EXACTLY the old behavior: real
    views, fully built, synchronously, the instant MainWindow() returns,
    no event-loop pump required."""
    db_path = str(tmp_path / "sync.db")
    win = MainWindow(db_path=db_path)
    qtbot.addWidget(win)

    assert isinstance(win._views["explorer"], ExplorerView)
    assert isinstance(win._views["issues"], IssuesView)
    assert isinstance(win._views["alerts"], AlertsView)


def test_lazy_construction_shows_placeholders_immediately(qtbot, tmp_path):
    """Right after MainWindow(lazy=True) returns -- BEFORE the event loop
    gets a chance to run the scheduled QTimer.singleShot(0, ...) -- the
    three heavy views must be lightweight placeholders, not the real,
    data-reading view classes. This is the whole point: nothing expensive
    has run yet at the moment the window is available to be shown."""
    db_path = str(tmp_path / "lazy.db")
    win = MainWindow(db_path=db_path, lazy=True)
    qtbot.addWidget(win)

    assert type(win._views["explorer"]) is QWidget
    assert type(win._views["issues"]) is QWidget
    assert type(win._views["alerts"]) is QWidget
    # Dashboard and Add Logs need no deferral -- they're cheap/placeholder
    # already, and should be exactly as real as ever, even before the
    # event loop runs.
    assert win._views["dashboard"] is not None
    assert win._views["add-logs"] is not None


def test_lazy_construction_swaps_in_real_views_after_event_loop_runs(qtbot, tmp_path):
    """After pumping the event loop once (letting the scheduled
    QTimer.singleShot(0, ...) fire), the placeholders must be replaced by
    the real, data-backed ExplorerView/IssuesView/AlertsView -- and a real
    ingested ERROR record must actually show up in Issues, proving the
    real view's own synchronous data read genuinely ran (not just that
    the widget type changed)."""
    db_path = str(tmp_path / "lazy_data.db")
    seed_service = SearchService(db_path=db_path)
    seed_service.add_records(ingest_file(_write_error_log(tmp_path)).records)

    win = MainWindow(db_path=db_path, lazy=True)
    qtbot.addWidget(win)

    # 2026-08-19: replaced a fixed `qtbot.wait(200)` with a polling
    # `qtbot.waitUntil(...)` -- Gal hit a real, confirmed-intermittent
    # failure of this exact assertion on his own machine (a second run
    # right after passed clean, the classic signature of a race, not a
    # regression). Root cause: Explorer's own swap runs synchronously,
    # immediately, inside `_finish_lazy_construction()` -- but Issues/
    # Alerts depend on a background `StartupDetectionWorker` thread
    # finishing its own real database reads before it can signal
    # `_on_startup_detection_ready()`, a duration that depends on real
    # disk I/O speed, not a fixed budget. A 200ms fixed wait is plenty on
    # this sandbox's fast disk but not guaranteed on a slower/antivirus-
    # scanned real machine -- the same class of environment-speed gap
    # already documented for the `insert_many` 150k-record test (see
    # README.md's "US-34 resolution" writeup). `waitUntil` polls (every
    # 100ms by default) up to a generous 5s ceiling and returns as soon
    # as the real condition is true, so this now only takes as long as it
    # actually needs, on any machine, instead of racing a clock.
    qtbot.waitUntil(lambda: isinstance(win._views["issues"], IssuesView), timeout=5000)

    assert isinstance(win._views["explorer"], ExplorerView)
    assert isinstance(win._views["issues"], IssuesView)
    assert isinstance(win._views["alerts"], AlertsView)
    assert win._views["issues"].issues_list.count() == 1, (
        "the real IssuesView should have picked up the one real ingested "
        "ERROR-type issue once its own (unchanged) synchronous ranked_issues() "
        "read ran during the deferred swap"
    )
    # v4.9.20 (Gal: "need to fix the counters of issues and alert center"):
    # this is the exact production path main.py's real run() uses
    # (lazy=True) -- the sidebar badge must follow the real count here,
    # not just in the non-lazy `MainWindow()` tests use everywhere else.
    assert win.nav_buttons["issues"].text() == "\U0001F41E  Issues (1)"


def test_dashboard_stays_visible_and_responsive_throughout_the_lazy_swap(qtbot, tmp_path):
    """The whole point of this fix: Dashboard (the always-first view) must
    be showing, and the window must already be usable, both immediately
    after construction AND after the deferred swap completes -- the swap
    must never disturb whatever the user is currently looking at unless
    they're already on one of the placeholder pages."""
    db_path = str(tmp_path / "lazy_dashboard.db")
    win = MainWindow(db_path=db_path, lazy=True)
    qtbot.addWidget(win)

    assert win.current_view_name() == "dashboard"
    qtbot.wait(200)
    assert win.current_view_name() == "dashboard", (
        "swapping in the real Explorer/Issues/Alerts views must not change "
        "which view is currently on screen if the user was looking at "
        "Dashboard (or anywhere else not being swapped)"
    )


def test_navigating_to_a_still_placeholder_view_before_the_swap_does_not_crash(qtbot, tmp_path):
    """Edge case: if a user somehow clicks Explorer before the deferred
    swap has run (a lightweight placeholder QWidget is all that exists at
    that moment), go_to() must not crash -- and once the swap does run
    while that placeholder page happens to be the one on screen, the real
    view must become visible in its place."""
    db_path = str(tmp_path / "lazy_nav.db")
    win = MainWindow(db_path=db_path, lazy=True)
    qtbot.addWidget(win)

    win.go_to("explorer")  # still a placeholder QWidget at this point
    assert win.current_view_name() == "explorer"

    qtbot.wait(200)  # now let the swap run while "explorer" is on screen

    assert isinstance(win._views["explorer"], ExplorerView)
    assert win.current_view_name() == "explorer", (
        "the swap should re-select the real view since the placeholder "
        "that got replaced was the one actually on screen"
    )


def test_lazy_placeholders_show_loading_not_fake_data(qtbot, tmp_path):
    """v4.9.140 (AC per Gal: "the missing data from sqlite after app ui is
    restarting or closed and then open and all the imports are gone while
    they have been imported"): real logscan.log evidence showed
    StartupDetectionWorker still running 7-10+ minutes after a restart on
    Gal's large database, with Dashboard/Issues/Alert Center all still on
    their lazy placeholders the entire time. Before this fix, Dashboard's
    placeholder showed US-13's fixed, fabricated-looking Top Issues/Active
    Alerts sample and the sidebar showed fake Issues/Alert Center counts
    baked into NAV_ITEMS -- exactly what a real restart with real data
    already ingested would NOT want to show, since it reads as "your data
    is gone/reset" rather than "still loading". This test locks in the
    honest alternative: no fake numbers anywhere during that window."""
    db_path = str(tmp_path / "lazy_loading.db")
    win = MainWindow(db_path=db_path, lazy=True)
    qtbot.addWidget(win)

    dashboard = win._views["dashboard"]
    assert dashboard.top_issues_list.count() == 0
    assert dashboard.active_alerts_list.count() == 0
    assert dashboard.subtitle.text() == _LOADING_MESSAGE
    assert not dashboard.subtitle.isHidden()

    issues_placeholder = win._views["issues"]
    alerts_placeholder = win._views["alerts"]
    assert type(issues_placeholder) is QWidget
    assert type(alerts_placeholder) is QWidget
    issues_label = issues_placeholder.findChild(QLabel)
    alerts_label = alerts_placeholder.findChild(QLabel)
    assert issues_label is not None and issues_label.text() == _LOADING_MESSAGE
    assert alerts_label is not None and alerts_label.text() == _LOADING_MESSAGE

    # NAV_ITEMS bakes TOTAL_ISSUE_COUNT/ACTIVE_ALERT_COUNT (US-13's fixed
    # sample numbers) into these two buttons' construction-time label --
    # must be blanked out (no count at all) during the lazy window, not
    # replaced with a different fake number.
    assert win.nav_buttons["issues"].text() == "\U0001F41E  Issues"
    assert win.nav_buttons["alerts"].text() == "\U0001F514  Alert Center"


def test_finish_lazy_construction_is_not_called_for_non_lazy_windows(qtbot, tmp_path):
    """Sanity check that a non-lazy MainWindow never schedules the extra
    QTimer callback at all -- pumping its event loop afterward should be a
    complete no-op with respect to view identity (nothing left to swap)."""
    db_path = str(tmp_path / "sync2.db")
    win = MainWindow(db_path=db_path)
    qtbot.addWidget(win)

    explorer_before = win._views["explorer"]
    qtbot.wait(200)
    assert win._views["explorer"] is explorer_before
