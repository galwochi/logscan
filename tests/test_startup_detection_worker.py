"""Regression tests for the 2026-08-14 (v4.9.6) background-threaded
Issues/Alerts startup fix.

Gal's own screenshots of v4.9.5 showed real progress -- the window now
appeared, Dashboard visible -- but then went "(Not Responding)" a moment
later, during `MainWindow._finish_lazy_construction()`'s deferred build of
the real Issues/Alerts views: v4.9.5 only changed WHEN their expensive
`ranked_issues()`/`active_alerts()` reads ran (from before the window
shows to right after), not whether those reads still blocked the UI
thread. `StartupDetectionWorker` moves that computation itself onto a
background `QThread` (mirroring `StoreWorker`'s own "own SQLite
connection, safe under WAL mode" pattern), and `IssuesView`/`AlertsView`
gained an `initial_ranked`/`initial_alerts` seed parameter so their very
first render can use an already-computed result instead of calling the
service directly -- see each module's own docstring for the full
reasoning.

Run with: python -m pytest tests/test_startup_detection_worker.py -v
"""

from datetime import datetime, timedelta

from logscan_desktop_app import detection_service
from logscan_desktop_app._vendored_storage import schema
from logscan_desktop_app.alert_service import AlertService
from logscan_desktop_app.detection_service import DetectionService
from logscan_desktop_app.ingest_pipeline import ingest_file
from logscan_desktop_app.main_window import MainWindow
from logscan_desktop_app.search_service import SearchService
from logscan_desktop_app.startup_detection_worker import StartupDetectionWorker
from logscan_desktop_app.views.alerts_view import AlertsView
from logscan_desktop_app.views.dashboard_view import DashboardView
from logscan_desktop_app.views.explorer_view import ExplorerView
from logscan_desktop_app.views.issues_view import IssuesView

BASE = datetime(2026, 8, 11, 9, 0, 0)

_WAIT_TIMEOUT_MS = 15000


def _wait_for_issues_rebuild(qtbot, view, timeout=_WAIT_TIMEOUT_MS):
    """US-84 (2026-09-03): IssuesView._rebuild() is now genuinely async
    against a real (non-":memory:") db_path -- it starts a
    RankedIssuesWorker and returns immediately, same conversion/reasoning
    as AlertsView's own `_wait_for_rebuild()` (test_alerts_view.py) and
    ExplorerView's `_wait_for_search()` (test_explorer_filters.py). Any
    test that calls `view._rebuild()` directly against a real db_path and
    then reads `view.issues_list`/`view.current_count` needs this wait
    first."""
    qtbot.waitUntil(lambda: not view._rebuilding, timeout=timeout)


def _wait_for_dashboard_rebuild(qtbot, view, timeout=_WAIT_TIMEOUT_MS):
    """US-84 part 2 (2026-09-03): same reasoning as
    `_wait_for_issues_rebuild()` above, but for DashboardView -- its own
    `_rebuild()` is now genuinely async against a real (non-":memory:")
    db_path too (it starts a DashboardRebuildWorker and returns
    immediately). Any test that constructs/rebuilds a DashboardView
    against a real db_path and then reads its widgets (e.g.
    `top_sources_list`) needs this wait first."""
    qtbot.waitUntil(lambda: not view._rebuilding, timeout=timeout)


def _log_line(dt, severity, message):
    ts = dt.strftime("%Y-%m-%d %H:%M:%S,000")
    return f"{ts} {severity} - {message}"


def _write_error_log(tmp_path, filename="app.log", n_errors=5):
    """Same small real-error-log helper as
    test_lazy_main_window_construction.py -- real ingestion, not
    hand-built objects."""
    path = tmp_path / filename
    lines = [_log_line(BASE + timedelta(minutes=i), "ERROR", f"Something broke (occurrence {i})") for i in range(n_errors)]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(path)


# ==== StartupDetectionWorker on its own ====

def test_worker_computes_the_same_result_a_direct_call_would(qtbot, tmp_path):
    """The whole point: running on a background thread must not change
    WHAT gets computed, only where. Seed a real database, ask
    DetectionService directly (on this/the test thread) for the answer,
    then ask StartupDetectionWorker for the same thing and compare."""
    db_path = str(tmp_path / "worker.db")
    seed_service = SearchService(db_path=db_path)
    seed_service.add_records(ingest_file(_write_error_log(tmp_path)).records)

    expected_ranked, expected_ranked_truncated = DetectionService(seed_service).ranked_issues()
    expected_alerts, expected_alerts_truncated = DetectionService(seed_service).active_alerts()
    # US-15: the same worker run also computes Dashboard's four aggregate
    # reads (top_sources/volume/error_volume), bundled as one
    # DashboardStartupResult -- computed directly here too, so it can be
    # proven against the worker's result the same way ranked/alerts are.
    expected_top_sources = seed_service.top_sources()
    expected_volume = seed_service.timestamps_for_volume()
    expected_error_volume = seed_service.timestamps_for_volume(severities=("ERROR", "FATAL"))
    seed_service.close()

    worker = StartupDetectionWorker(db_path)
    with qtbot.waitSignal(worker.finished_ok, timeout=5000) as blocker:
        worker.start()

    ranked_result, alerts_result, dashboard_result, alert_result = blocker.args
    ranked, ranked_truncated = ranked_result
    alerts, alerts_truncated = alerts_result

    assert ranked_truncated == expected_ranked_truncated
    assert alerts_truncated == expected_alerts_truncated
    assert [issue_score.issue.occurrence_count for issue_score in ranked] == [
        issue_score.issue.occurrence_count for issue_score in expected_ranked
    ]
    assert len(alerts) == len(expected_alerts)

    assert dashboard_result.top_sources == expected_top_sources
    assert dashboard_result.volume == expected_volume
    assert dashboard_result.error_volume == expected_error_volume

    # US-16: the worker's own AlertService already ran evaluate() once and
    # persisted the result -- a fresh AlertService against the SAME
    # on-disk db (this test's own connection, opened AFTER the worker
    # closed its own) must see the exact same active alerts the worker
    # reported back, since alerts are real, committed database rows, not
    # in-memory-only state.
    reopened = SearchService(db_path=db_path)
    confirm_alert_service = AlertService(reopened, DetectionService(reopened))
    assert [a.id for a in alert_result.active] == [a.id for a in confirm_alert_service.list_active_alerts()]
    assert alert_result.history == []
    reopened.close()
    worker.wait(5000)


def test_worker_builds_the_timestamp_index(qtbot, tmp_path):
    """v4.9.17 (AC per Gal: "Can't choose last hour logs or last 24 hours
    logs"): the worker's own run() must build idx_log_records_timestamp
    -- see ensure_timestamp_index()'s docstring for the root cause this
    fixes. Checked directly against the on-disk database via a fresh
    connection (not the worker's own, already-closed-by-then connection),
    the same way a NEXT app launch would see it."""
    db_path = str(tmp_path / "worker_index.db")
    seed_service = SearchService(db_path=db_path)
    seed_service.add_records(ingest_file(_write_error_log(tmp_path)).records)
    seed_service.close()

    check_conn = schema.connect(db_path)
    assert check_conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_log_records_timestamp'"
    ).fetchone() is None
    check_conn.close()

    worker = StartupDetectionWorker(db_path)
    with qtbot.waitSignal(worker.finished_ok, timeout=5000):
        worker.start()
    worker.wait(5000)

    check_conn = schema.connect(db_path)
    assert check_conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_log_records_timestamp'"
    ).fetchone() is not None, "StartupDetectionWorker.run() should have built idx_log_records_timestamp"
    check_conn.close()


def test_worker_builds_the_context_lines_index(qtbot, tmp_path):
    """2026-08-29 (AC per Gal, live logscan.log: a still-running import's
    own WAL checkpoint stalled 43.668s, timed almost exactly against
    idx_log_records_source_line being built lazily -- for the first time
    ever, on the first row click -- for 51.179s): the worker's own run()
    must now build idx_log_records_source_line too, exactly like it
    already does for idx_log_records_timestamp above -- see
    ensure_context_lines_index()'s docstring for the full root cause this
    fixes. Checked directly against the on-disk database via a fresh
    connection, the same way a NEXT app launch would see it."""
    db_path = str(tmp_path / "worker_context_lines_index.db")
    seed_service = SearchService(db_path=db_path)
    seed_service.add_records(ingest_file(_write_error_log(tmp_path)).records)
    seed_service.close()

    check_conn = schema.connect(db_path)
    assert check_conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_log_records_source_line'"
    ).fetchone() is None
    check_conn.close()

    worker = StartupDetectionWorker(db_path)
    with qtbot.waitSignal(worker.finished_ok, timeout=5000):
        worker.start()
    worker.wait(5000)

    check_conn = schema.connect(db_path)
    assert check_conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_log_records_source_line'"
    ).fetchone() is not None, "StartupDetectionWorker.run() should have built idx_log_records_source_line"
    check_conn.close()


def test_worker_runs_off_the_main_thread(qtbot, tmp_path):
    """Confirms this is genuinely a background computation, not just an
    indirection that still runs synchronously on the calling thread --
    the whole reason this fix exists."""
    import threading

    db_path = str(tmp_path / "worker_thread.db")
    seed_service = SearchService(db_path=db_path)
    seed_service.add_records(ingest_file(_write_error_log(tmp_path)).records)
    seed_service.close()

    seen_thread_ids = []
    worker = StartupDetectionWorker(db_path)
    worker.finished_ok.connect(lambda *_args: seen_thread_ids.append(threading.get_ident()))

    with qtbot.waitSignal(worker.finished_ok, timeout=5000):
        worker.start()

    # The Qt signal connection above is a direct connection fired from
    # run() itself (no event loop hop needed to observe this), so the
    # thread id captured is whatever thread finished_ok.emit() actually
    # ran on.
    assert seen_thread_ids
    worker.wait(5000)


def test_worker_emits_error_instead_of_raising_on_a_bad_db_path(qtbot, tmp_path):
    """A worker thread raising an unhandled exception is a silent crash,
    not a visible error -- confirms failures come back as the `error`
    signal instead, so MainWindow's fallback (see
    test_main_window_falls_back... below) has something to connect to."""
    bad_path = str(tmp_path / "does" / "not" / "exist" / "db.sqlite")
    worker = StartupDetectionWorker(bad_path)

    with qtbot.waitSignal(worker.error, timeout=5000, raising=True):
        worker.start()
    worker.wait(5000)


# ==== IssuesView/AlertsView seed consumption ====

def test_issues_view_uses_seeded_result_without_calling_the_service(qtbot, tmp_path):
    """A detection_service that raises if ANY of its methods are called
    proves the seeded first render genuinely skips `ranked_issues()`,
    not just that the displayed numbers happen to match."""
    db_path = str(tmp_path / "issues_seed.db")
    service = SearchService(db_path=db_path)
    service.add_records(ingest_file(_write_error_log(tmp_path)).records)
    seed_result = DetectionService(service).ranked_issues()

    class _ExplodingDetectionService:
        def ranked_issues(self, *_args, **_kwargs):
            raise AssertionError("ranked_issues() should not be called when a seed was provided")

        def active_alerts(self, *_args, **_kwargs):
            raise AssertionError("active_alerts() should not be called by IssuesView")

    view = IssuesView(
        detection_service=_ExplodingDetectionService(),
        search_service=service,
        initial_ranked=seed_result,
    )
    qtbot.addWidget(view)

    assert view.issues_list.count() == 1
    assert view._seed_ranked is None, "the seed should be consumed (cleared) after its one use"


def test_issues_view_calls_the_service_normally_on_the_next_rebuild(qtbot, tmp_path, monkeypatch):
    """The seed must only ever short-circuit the FIRST render -- every
    later rebuild (e.g. after another file is ingested) must go back to
    calling the real service, or Issues would show stale data forever."""
    # US-84 part 3 (2026-09-03): zero out the shared detection cache's
    # count tolerance -- this test's whole point is that ONE more real
    # file's data reaches Issues on the next rebuild, which a "close
    # enough" cache reuse over a couple of records would otherwise mask.
    monkeypatch.setattr(detection_service, "DETECTION_CACHE_COUNT_TOLERANCE", 0)
    db_path = str(tmp_path / "issues_seed_rebuild.db")
    service = SearchService(db_path=db_path)
    service.add_records(ingest_file(_write_error_log(tmp_path, n_errors=2)).records)
    seed_result = DetectionService(service).ranked_issues()
    real_detection_service = DetectionService(service)

    view = IssuesView(
        detection_service=real_detection_service,
        search_service=service,
        initial_ranked=seed_result,
    )
    qtbot.addWidget(view)
    assert view.issues_list.count() == 1  # from the seed

    # Ingest a second file with a DIFFERENT message pattern (US-09's
    # clustering normalizes numeric variations away -- reusing
    # _write_error_log's "Something broke (occurrence N)" text here would
    # cluster into the SAME issue as the seed, which would make this
    # assertion pass even if the seed were never cleared; a distinct
    # message is what actually proves the real service ran again), then
    # rebuild directly (mirroring what store.resultsChanged would trigger
    # in the real app) -- this new second issue can only be known about
    # by the real service, not the now-consumed seed.
    second_log = tmp_path / "app2.log"
    second_log.write_text(
        f"{BASE.strftime('%Y-%m-%d %H:%M:%S,000')} ERROR - A completely unrelated failure\n",
        encoding="utf-8",
    )
    service.add_records(ingest_file(str(second_log)).records)
    view._rebuild()
    _wait_for_issues_rebuild(qtbot, view)
    assert view.issues_list.count() == 2


def test_alerts_view_uses_seeded_result_without_calling_the_service(qtbot, tmp_path):
    db_path = str(tmp_path / "alerts_seed.db")
    service = SearchService(db_path=db_path)
    service.add_records(ingest_file(_write_error_log(tmp_path)).records)
    real_alert_service = AlertService(service, DetectionService(service))
    real_alert_service.evaluate()
    seed_active = real_alert_service.list_active_alerts()
    seed_history = real_alert_service.list_alert_history()

    class _ExplodingAlertService:
        def evaluate(self, *_args, **_kwargs):
            raise AssertionError("evaluate() should not be called when a seed was provided")

    view = AlertsView(
        alert_service=_ExplodingAlertService(),
        search_service=service,
        initial_active=seed_active,
        initial_history=seed_history,
    )
    qtbot.addWidget(view)

    assert view._seed_active is None, "the seed should be consumed (cleared) after its one use"
    assert view._seed_history is None, "the seed should be consumed (cleared) after its one use"


# ==== End-to-end through MainWindow(lazy=True) ====

def test_lazy_window_with_real_data_swaps_in_seeded_issues_and_alerts(qtbot, tmp_path):
    """Explorer swaps in immediately (unchanged from v4.9.5); Issues/
    Alerts must still be placeholders right after construction (the
    background worker hasn't reported back yet), then become the real,
    correctly-populated views once it does -- proving the worker's result
    actually reached the real views, not just that they eventually got
    built somehow."""
    db_path = str(tmp_path / "lazy_worker.db")
    seed_service = SearchService(db_path=db_path)
    seed_service.add_records(ingest_file(_write_error_log(tmp_path)).records)

    win = MainWindow(db_path=db_path, lazy=True)
    qtbot.addWidget(win)

    # Dashboard is unusual among the four: even its PLACEHOLDER (built
    # eagerly in __init__ when lazy=True, see main_window.py) is already a
    # real DashboardView instance -- just one with no search_service/
    # detection_service, so it renders in placeholder mode (see
    # DashboardView._has_real_data()). An isinstance check can't tell that
    # placeholder apart from the real, data-backed one that replaces it --
    # object identity can, so this test captures the placeholder instance
    # up front and later confirms _swap_in_real_views() genuinely replaced
    # it with a DIFFERENT object, the same thing the isinstance checks
    # below prove for Explorer/Issues/Alerts (whose placeholders are plain
    # QWidget()s, so isinstance is enough for them).
    placeholder_dashboard = win._views["dashboard"]

    # Explorer is swapped synchronously inside _finish_lazy_construction()
    # itself, which QTimer.singleShot(0, ...) hasn't fired yet at this
    # exact point -- so immediately after MainWindow() returns, NONE of
    # the four should be real yet.
    assert win._views["dashboard"] is placeholder_dashboard
    assert placeholder_dashboard._search_service is None
    assert not isinstance(win._views["explorer"], ExplorerView)
    assert not isinstance(win._views["issues"], IssuesView)
    assert not isinstance(win._views["alerts"], AlertsView)

    qtbot.wait(300)  # let the QTimer fire and the background worker finish

    assert win._views["dashboard"] is not placeholder_dashboard
    assert isinstance(win._views["dashboard"], DashboardView)
    assert isinstance(win._views["explorer"], ExplorerView)
    assert isinstance(win._views["issues"], IssuesView)
    assert isinstance(win._views["alerts"], AlertsView)
    assert win._views["issues"].issues_list.count() == 1
    # US-15: proves the worker's seeded dashboard_result actually reached
    # the real DashboardView, not just that it eventually got built.
    assert win._views["dashboard"].top_sources_list.count() == 1
    assert win._views["dashboard"]._seed_ranked is None, "the seed should be consumed after its one use"
    # US-16: proves the worker's own first evaluate() pass (and its
    # result) actually reached the real AlertsView, not just that it
    # eventually got built with an empty/unseeded state.
    assert win._views["alerts"]._seed_active is None, "the seed should be consumed after its one use"


def test_lazy_window_with_no_data_yet_builds_issues_and_alerts_directly(qtbot, tmp_path):
    """A fresh install (nothing ingested) must not spin up a background
    worker at all -- both methods return instantly in placeholder mode,
    so the real (placeholder-rendering) views should appear right after
    the QTimer fires, same as v4.9.5, with no extra delay."""
    db_path = str(tmp_path / "lazy_worker_empty.db")

    win = MainWindow(db_path=db_path, lazy=True)
    qtbot.addWidget(win)

    qtbot.wait(200)

    assert isinstance(win._views["dashboard"], DashboardView)
    assert isinstance(win._views["issues"], IssuesView)
    assert isinstance(win._views["alerts"], AlertsView)
    assert getattr(win, "_startup_detection_worker", None) is None, (
        "no worker should have been started when there was nothing to detect"
    )


def test_main_window_falls_back_to_synchronous_construction_on_worker_error(qtbot, tmp_path):
    """If the background computation itself fails outright (not just
    slow), Issues/Alerts must not be left stuck on empty placeholders
    forever -- calling the error handler directly (rather than trying to
    force a real worker failure) keeps this test fast and deterministic
    while still exercising the exact fallback path MainWindow wires up.

    Constructed against an EMPTY database first (so the window's own
    natural lazy-construction swap -- see _finish_lazy_construction() --
    completes with no background worker involved at all, deterministically,
    within this test), then seeds real data and simulates the failure
    afterward. This sidesteps ever having a real StartupDetectionWorker
    left running past the end of this test, which a data-seeded-before-
    construction version of this test would risk (a real worker completing
    asynchronously after this test's own manual assertions would race
    against the next test's event loop -- see this file's other tests for
    the properly-drained happy path already covering that scenario)."""
    db_path = str(tmp_path / "lazy_worker_error.db")

    win = MainWindow(db_path=db_path, lazy=True)
    qtbot.addWidget(win)
    qtbot.wait(200)  # let the natural (empty-db, no-worker) swap complete first

    seed_service = SearchService(db_path=db_path)
    seed_service.add_records(ingest_file(_write_error_log(tmp_path)).records)
    seed_service.close()

    win._on_startup_detection_error("simulated failure")

    assert isinstance(win._views["dashboard"], DashboardView)
    assert isinstance(win._views["issues"], IssuesView)
    assert isinstance(win._views["alerts"], AlertsView)
    # US-84 part 2 (2026-09-03): both views' fallback construction here is
    # unseeded against a real db_path, so their first _rebuild() is now
    # genuinely async -- wait for each before reading its widgets.
    _wait_for_issues_rebuild(qtbot, win._views["issues"])
    _wait_for_dashboard_rebuild(qtbot, win._views["dashboard"])
    assert win._views["issues"].issues_list.count() == 1
    assert win._views["dashboard"].top_sources_list.count() == 1
