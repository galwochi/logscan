"""End-to-end tests for the v4.9.21 live-rebuild backgrounding fix.

Gal, after uploading a fresh real logscan.log: "we need to find a
solution for the long time waiting for db savings to finish till the UI
return to be responsive. Its really makes the work harder with the app"
-- then, mid-investigation, pointed directly at the worst offender: "the
rebuiled of the dsshboard_view takes a lot of time". His log backed both
up exactly: `distinct_sources`/`Dashboard: rebuilt`/`_run_search` entries
taking anywhere from several seconds to over 20s EACH, once per ingested
file, all on `[MainThread]`, across a 21-file batch import.

Root cause: `ExplorerView._rebuild_sources()`, `DashboardView._rebuild()`,
`IssuesView._rebuild()`, and `AlertsView._rebuild()` each called their own
expensive `SearchService`/`DetectionService`/`AlertService` reads
synchronously, direct on the UI thread, every single time
`IngestedStore.resultsChanged` fired (i.e. every time a file finished
being stored) -- unlike Explorer's own `search()` call (already
backgrounded, v4.9.10) and `context_lines()` (v4.9.13). Fixed by giving
each of those four calls its own small QThread worker
(`distinct_sources_worker.py`, `dashboard_rebuild_worker.py`,
`ranked_issues_worker.py`, `alerts_evaluate_worker.py`), each mirroring
`search_worker.py`'s proven "own SQLite connection, safe under WAL mode,
consumed via a nested QEventLoop" pattern -- see each worker module's own
docstring for the full root-cause writeup.

These tests exercise the REAL, on-disk-database path (a real `tmp_path`
file, never `":memory:"`) end to end through `MainWindow`/`AddLogsView`,
so every one of these four rebuilds genuinely goes through its new
background worker rather than the ":memory:" synchronous bypass every
OTHER test in this suite takes (see tests/conftest.py's autouse
`_isolated_logscan_db` fixture) -- proving both that results are correct
AND that they arrive at all (a worker that hung, or a teardown-ordering
bug like v4.9.12's, would make these tests time out rather than silently
pass).

**A real race this file hit while it was being written, worth recording:**
`_ingest()`'s wait condition (`search_service.count() > count_before`) is
a raw DB read -- it becomes true the instant the background StoreWorker
thread COMMITS, which needs no Qt event processing at all. Historically
that was fine because every other test using this exact pattern runs
against `":memory:"` (see conftest.py's autouse fixture), where
`resultsChanged`'s connected `_rebuild()` handlers run FULLY
synchronously and complete within the very same call. Against a REAL
db_path, `IngestedStore.resultsChanged` is delivered via a genuinely
separate, later Qt event -- and `qtbot.waitUntil()` calls its condition
callback BEFORE ever pumping the event queue (see pytest-qt's own
`waitUntil` source), so if the DB commit becomes visible fast enough
(a two-line test file, easily), `waitUntil` can return having never
pumped events at all, i.e. BEFORE `resultsChanged` -- and therefore every
one of these new background-worker rebuilds -- has even been delivered,
let alone finished. Confirmed reproducing this exact way both in this
sandbox and on Gal's own Windows machine. Fix: wait on the actual
POST-rebuild state (`_wait_for()` below, which keeps pumping events via
repeated `qtbot.waitUntil` polling until the real condition is true),
never on the DB-count proxy alone, for every assertion that depends on a
background rebuild having completed.

Run with: python -m pytest tests/test_live_rebuild_workers.py -v
"""

from PySide6.QtCore import Qt

from logscan_desktop_app import detection_service
from logscan_desktop_app.main_window import MainWindow

_SOURCE_ITEM_ROLE = Qt.ItemDataRole.UserRole

_FIRST_LOG = """\
2026-08-11 09:14:00,000 INFO - starting up
2026-08-11 09:14:02,000 ERROR - java.lang.Exception: timeout calling gateway
"""

_SECOND_LOG = """\
2026-08-11 10:00:00,000 ERROR - java.lang.Exception: a completely different failure
2026-08-11 10:00:01,000 ERROR - java.lang.Exception: a completely different failure
2026-08-11 10:00:02,000 ERROR - java.lang.Exception: a completely different failure
"""

_WAIT_TIMEOUT_MS = 15000


def _ingest(win, qtbot, tmp_path, name, content):
    count_before = win.search_service.count()
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    win._views["add-logs"].ingest_paths([str(path)])
    qtbot.waitUntil(lambda: win.search_service.count() > count_before, timeout=_WAIT_TIMEOUT_MS)


def _wait_for(qtbot, condition, message):
    """Waits for the ACTUAL post-rebuild state, not just the DB-count
    proxy `_ingest()` itself waits on -- see this module's own docstring
    for the exact race this fixes. `qtbot.waitUntil` keeps pumping Qt's
    event queue between checks (unlike a single condition check), which
    is what actually lets a still-in-flight background worker's
    `resultsChanged` -> `_rebuild()` chain finish."""
    qtbot.waitUntil(condition, timeout=_WAIT_TIMEOUT_MS)


def _real_window(tmp_path, qtbot, name="live_rebuild.db"):
    # A REAL on-disk db_path, deliberately NOT ":memory:" -- this is what
    # makes every _rebuild() below take the new background-worker path
    # instead of the synchronous bypass every other test in this suite
    # relies on (see tests/conftest.py).
    db_path = str(tmp_path / name)
    win = MainWindow(db_path=db_path)
    qtbot.addWidget(win)
    return win


# ==== ExplorerView: _rebuild_sources() -> DistinctSourcesWorker ====

def test_explorer_source_list_updates_via_background_worker_on_real_db(qtbot, tmp_path):
    win = _real_window(tmp_path, qtbot)
    explorer = win._views["explorer"]

    _ingest(win, qtbot, tmp_path, "a.log", _FIRST_LOG)
    expected_first = [str((tmp_path / "a.log").resolve())]
    _wait_for(qtbot, lambda: explorer._known_sources == expected_first, "source list didn't pick up file 1")

    _ingest(win, qtbot, tmp_path, "b.log", _SECOND_LOG)
    expected_both = sorted([str((tmp_path / "a.log").resolve()), str((tmp_path / "b.log").resolve())])
    _wait_for(
        qtbot,
        lambda: sorted(explorer._known_sources) == expected_both,
        "source list didn't pick up file 2",
    )
    # A newly-discovered source starts selected -- same contract as the
    # old synchronous _rebuild_sources() always had.
    assert explorer._selected_sources == set(explorer._known_sources)


# ==== DashboardView: _rebuild() -> DashboardRebuildWorker ====

def test_dashboard_widgets_update_via_background_worker_on_real_db(qtbot, tmp_path, monkeypatch):
    # US-84 part 3 (2026-09-03): DetectionService's shared cross-thread
    # cache now tolerates a small, recent row-count drift (see
    # detection_service.py's DETECTION_CACHE_COUNT_TOLERANCE) -- zeroed
    # out here so this test's real point (a SECOND file's real data
    # actually reaches the UI, not a cached first-file result) isn't
    # accidentally satisfied by "close enough" reuse over just a couple
    # of records.
    monkeypatch.setattr(detection_service, "DETECTION_CACHE_COUNT_TOLERANCE", 0)
    win = _real_window(tmp_path, qtbot)
    dashboard = win._views["dashboard"]

    _ingest(win, qtbot, tmp_path, "a.log", _FIRST_LOG)
    _wait_for(qtbot, lambda: dashboard.top_issues_list.count() == 1, "dashboard didn't pick up file 1's issue")
    assert dashboard.top_sources_list.count() == 1

    _ingest(win, qtbot, tmp_path, "b.log", _SECOND_LOG)
    _wait_for(
        qtbot,
        lambda: dashboard.top_issues_list.count() == 2,
        "the second file's distinct error message should cluster into a second issue, proving the "
        "background rebuild picked up real, fresh data rather than reusing the first rebuild's result",
    )
    assert dashboard.top_sources_list.count() == 2


# ==== IssuesView: _rebuild() -> RankedIssuesWorker ====

def test_issues_list_updates_via_background_worker_on_real_db(qtbot, tmp_path, monkeypatch):
    # US-84 part 3 (2026-09-03): same reasoning as the Dashboard test
    # above -- zero out the shared cache's count tolerance so this test's
    # real point (the second file's real data reaches the UI) isn't
    # satisfied by "close enough" reuse over just a couple of records.
    monkeypatch.setattr(detection_service, "DETECTION_CACHE_COUNT_TOLERANCE", 0)
    win = _real_window(tmp_path, qtbot)
    issues = win._views["issues"]

    _ingest(win, qtbot, tmp_path, "a.log", _FIRST_LOG)
    _wait_for(qtbot, lambda: issues.issues_list.count() == 1, "issues list didn't pick up file 1")
    assert issues.current_count == 1

    _ingest(win, qtbot, tmp_path, "b.log", _SECOND_LOG)
    _wait_for(qtbot, lambda: issues.issues_list.count() == 2, "issues list didn't pick up file 2")
    assert issues.current_count == 2
    assert win.nav_buttons["issues"].text() == "\U0001F41E  Issues (2)"


# ==== AlertsView: _rebuild() -> AlertsEvaluateWorker ====

def test_alerts_list_updates_via_background_worker_on_real_db(qtbot, tmp_path):
    win = _real_window(tmp_path, qtbot)
    alerts = win._views["alerts"]

    _ingest(win, qtbot, tmp_path, "a.log", _FIRST_LOG)
    _ingest(win, qtbot, tmp_path, "b.log", _SECOND_LOG)

    # The second file's 3 identical ERROR occurrences are exactly the
    # kind of new-error-type/threshold condition the seeded default rules
    # (see alert_service.py) fire on -- proving the background evaluate()
    # pass actually ran (and persisted) against the real, growing
    # database, not a stale/empty one.
    _wait_for(qtbot, lambda: alerts.current_count >= 1, "alerts didn't pick up the second file's condition")
    assert win.nav_buttons["alerts"].text() == f"\U0001F514  Alert Center ({alerts.current_count})"
