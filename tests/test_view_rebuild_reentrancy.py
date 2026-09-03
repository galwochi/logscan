"""Regression tests for the 2026-09-03 (US-84, v4.9.129) reentrancy fix
for DashboardView/IssuesView/ExplorerView's own remaining blocking
`_rebuild()`-family methods.

Real motivation: a live py-spy dump Gal sent (routine monitoring, no
complaint attached) caught the main thread's call stack FIVE
`_rebuild`-family frames deep -- DashboardView -> DashboardView ->
ExplorerView -> IssuesView -> DashboardView, each one waiting on its own
background worker via a nested `QEventLoop`. A nested loop still pumps the
Qt event queue, so the very next file finishing ingestion (a burst of
back-to-back `IngestedStore.resultsChanged` emissions -- exactly what a
multi-file import produces) reenters the same `_rebuild()` call before it
returns, stacking a brand-new rebuild (and its own new background worker)
on top of the one already in flight, instead of queueing behind it. The
slower any one rebuild gets (which `claude/us-84-dashboard-rebuild-
slowness-notes.md` documents growing to 258s+ against Gal's real, growing
database), the longer its nested loop stays open pumping events, the more
further "file finished" signals it has a chance to reenter on -- a vicious
cycle entirely explained by this reentrancy, independent of any one
query's own cost.

This exact class of bug, and this exact fix, already has two precedents
in this codebase, both left unconverted before this fix: AlertsView's
`_rebuild()` (v4.9.37's `_evaluating`/`_rebuild_pending` guard, then
v4.9.116's full conversion to fire-and-forget -- see test_alerts_view.py's
own `test_reentrant_rebuild_call_is_queued_not_started_immediately`/
`test_reentrant_resultschanged_during_an_evaluate_pass_does_not_spawn_a_
second_worker`, which these tests mirror closely) and ExplorerView's
`_run_search()` (v4.9.116, whose own comment discloses a real py-spy dump
once caught SIX nested search QEventLoops stacked this same way).
DashboardView, IssuesView, and ExplorerView's `_rebuild_sources()` (the
one method NOT part of that v4.9.116 pass) are converted here, following
the identical guard-flag-plus-fire-and-forget pattern.

Run with: python -m pytest tests/test_view_rebuild_reentrancy.py -v
"""

from datetime import datetime

from PySide6.QtCore import QTimer

from logscan_desktop_app.dashboard_rebuild_worker import DashboardRebuildResult, DashboardRebuildWorker
from logscan_desktop_app.detection_service import DetectionService
from logscan_desktop_app.distinct_sources_worker import DistinctSourcesWorker
from logscan_desktop_app.ingest_pipeline import ingest_file
from logscan_desktop_app.ingested_store import IngestedStore
from logscan_desktop_app.ranked_issues_worker import RankedIssuesWorker
from logscan_desktop_app.search_service import SearchService
from logscan_desktop_app.startup_detection_worker import DashboardStartupResult
from logscan_desktop_app.views.dashboard_view import DashboardView
from logscan_desktop_app.views.explorer_view import ExplorerView
from logscan_desktop_app.views.issues_view import IssuesView

BASE = datetime(2026, 8, 11, 9, 0, 0)
_WAIT_TIMEOUT_MS = 15000


def _log_line(dt, severity, message):
    ts = dt.strftime("%Y-%m-%d %H:%M:%S,000")
    return f"{ts} {severity} - {message}"


def _ingest(tmp_path, filename, lines):
    path = tmp_path / filename
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return ingest_file(str(path))


# ==== DashboardView ====

def _wait_for_dashboard_rebuild(qtbot, view, timeout=_WAIT_TIMEOUT_MS):
    qtbot.waitUntil(lambda: not view._rebuilding, timeout=timeout)


def test_dashboard_reentrant_rebuild_call_is_queued_not_started_immediately(qtbot):
    """Direct unit test of the guard itself: if _rebuild() is called
    again while self._rebuilding is already True (simulating a reentrant
    call arriving mid-fetch -- the exact mechanism the real py-spy dump
    caught), it must set _rebuild_pending and return WITHOUT starting a
    second live fetch, rather than re-entering _start_live_fetch()."""
    view = DashboardView()  # placeholder-mode construction is enough to exercise the flags directly
    qtbot.addWidget(view)

    calls = []
    view._start_live_fetch = lambda started: calls.append(1)
    view._has_real_data = lambda: True  # force past the placeholder check
    view._seed_ranked = None
    view._seed_alerts = None
    view._seed_top_sources = None
    view._seed_volume = None
    view._seed_error_volume = None

    view._rebuilding = True
    view._rebuild()

    assert calls == [], "a reentrant _rebuild() call must not start a second live fetch"
    assert view._rebuild_pending is True


def test_dashboard_finish_rebuild_starts_a_fresh_rebuild_for_a_pending_rebuild(qtbot, monkeypatch):
    view = DashboardView()
    qtbot.addWidget(view)

    calls = {"n": 0}
    monkeypatch.setattr(view, "_rebuild", lambda: calls.__setitem__("n", calls["n"] + 1))
    monkeypatch.setattr(view, "_has_real_data", lambda: False)  # skip past the seed-consumption body

    view._rebuilding = True
    view._rebuild_pending = True
    view._finish_rebuild(None, started=0.0, fetch_failed=True)

    assert calls["n"] == 1, "expected exactly one fresh _rebuild() for the pending rebuild"
    assert view._rebuilding is False
    assert view._rebuild_pending is False


def test_dashboard_finish_rebuild_does_not_rebuild_when_nothing_is_pending(qtbot, monkeypatch):
    view = DashboardView()
    qtbot.addWidget(view)

    calls = {"n": 0}
    monkeypatch.setattr(view, "_rebuild", lambda: calls.__setitem__("n", calls["n"] + 1))

    view._rebuilding = True
    view._rebuild_pending = False
    view._finish_rebuild(None, started=0.0, fetch_failed=True)

    assert calls["n"] == 0
    assert view._rebuilding is False


def test_dashboard_reentrant_resultschanged_during_a_rebuild_does_not_spawn_a_second_worker(
    qtbot, tmp_path, monkeypatch
):
    """Integration-level regression test, using the REAL
    DashboardView._rebuild()/_start_live_fetch()/_finish_rebuild() code
    path and the REAL DashboardRebuildWorker class -- only .start() is
    patched to run deferred-but-same-thread (via QTimer.singleShot)
    instead of spawning a real background QThread, making the "second
    resultsChanged arrives while the first rebuild is still in flight"
    condition deterministic instead of timing-dependent -- same technique
    as test_alerts_view.py's own
    test_reentrant_resultschanged_during_an_evaluate_pass_does_not_spawn_a_second_worker."""
    db_path = str(tmp_path / "dashboard_reentrancy.db")
    service = SearchService(db_path=db_path)
    detection_service = DetectionService(service)
    store = IngestedStore()

    starts = []
    fake_result = DashboardRebuildResult(
        ranked=([], False),
        alerts=([], False),
        dashboard=DashboardStartupResult(top_sources=[], volume=([], False), error_volume=([], False)),
    )

    def fake_start(self):
        starts.append(1)

        def _deferred():
            if len(starts) == 1:
                store.resultsChanged.emit()
            self.finished_ok.emit(fake_result)

        QTimer.singleShot(0, _deferred)

    monkeypatch.setattr(DashboardRebuildWorker, "start", fake_start)

    view = DashboardView(search_service=service, detection_service=detection_service, store=store)
    qtbot.addWidget(view)

    lines = [_log_line(BASE, "ERROR", "boom")]
    result = _ingest(tmp_path, "app.log", lines)
    service.add_records(result.records)
    store.add_result(result, force_notify=True)  # fires the first resultsChanged

    _wait_for_dashboard_rebuild(qtbot, view)

    assert len(starts) == 2, (
        "the reentrant resultsChanged must result in exactly one trailing "
        "rebuild once the first fetch finishes -- not zero (silently "
        "dropped) and not a worker started while the first was still in flight"
    )
    assert not view._rebuilding and not view._rebuild_pending


# ==== IssuesView ====

def _wait_for_issues_rebuild(qtbot, view, timeout=_WAIT_TIMEOUT_MS):
    qtbot.waitUntil(lambda: not view._rebuilding, timeout=timeout)


def test_issues_reentrant_rebuild_call_is_queued_not_started_immediately(qtbot):
    view = IssuesView()
    qtbot.addWidget(view)

    calls = []
    view._start_fetch_ranked_issues = lambda: calls.append(1)
    view._has_real_data = lambda: True
    view._seed_ranked = None

    view._rebuilding = True
    view._rebuild()

    assert calls == [], "a reentrant _rebuild() call must not start a second fetch"
    assert view._rebuild_pending is True


def test_issues_finish_rebuild_starts_a_fresh_rebuild_for_a_pending_rebuild(qtbot, monkeypatch):
    view = IssuesView()
    qtbot.addWidget(view)

    calls = {"n": 0}
    monkeypatch.setattr(view, "_rebuild", lambda: calls.__setitem__("n", calls["n"] + 1))

    view._rebuilding = True
    view._rebuild_pending = True
    view._finish_rebuild(None, fetch_failed=True)

    assert calls["n"] == 1
    assert view._rebuilding is False
    assert view._rebuild_pending is False


def test_issues_finish_rebuild_does_not_rebuild_when_nothing_is_pending(qtbot, monkeypatch):
    view = IssuesView()
    qtbot.addWidget(view)

    calls = {"n": 0}
    monkeypatch.setattr(view, "_rebuild", lambda: calls.__setitem__("n", calls["n"] + 1))

    view._rebuilding = True
    view._rebuild_pending = False
    view._finish_rebuild(None, fetch_failed=True)

    assert calls["n"] == 0
    assert view._rebuilding is False


def test_issues_reentrant_resultschanged_during_a_rebuild_does_not_spawn_a_second_worker(
    qtbot, tmp_path, monkeypatch
):
    db_path = str(tmp_path / "issues_reentrancy.db")
    service = SearchService(db_path=db_path)
    detection_service = DetectionService(service)
    store = IngestedStore()

    starts = []
    fake_result = ([], False)

    def fake_start(self):
        starts.append(1)

        def _deferred():
            if len(starts) == 1:
                store.resultsChanged.emit()
            self.finished_ok.emit(fake_result)

        QTimer.singleShot(0, _deferred)

    monkeypatch.setattr(RankedIssuesWorker, "start", fake_start)

    view = IssuesView(detection_service=detection_service, search_service=service, store=store)
    qtbot.addWidget(view)

    lines = [_log_line(BASE, "ERROR", "boom")]
    result = _ingest(tmp_path, "app.log", lines)
    service.add_records(result.records)
    store.add_result(result, force_notify=True)

    _wait_for_issues_rebuild(qtbot, view)

    assert len(starts) == 2
    assert not view._rebuilding and not view._rebuild_pending


# ==== ExplorerView._rebuild_sources() ====

def _wait_for_sources_rebuild(qtbot, view, timeout=_WAIT_TIMEOUT_MS):
    qtbot.waitUntil(
        lambda: not view._sources_rebuilding and not view._sources_rebuild_pending and not view._search_in_flight,
        timeout=timeout,
    )


def test_sources_reentrant_rebuild_call_is_queued_not_started_immediately(qtbot):
    service = SearchService(db_path=":memory:")
    view = ExplorerView(search_service=service)
    qtbot.addWidget(view)

    calls = []
    view._start_fetch_distinct_sources = lambda: calls.append(1)

    view._sources_rebuilding = True
    view._rebuild_sources()

    assert calls == [], "a reentrant _rebuild_sources() call must not start a second fetch"
    assert view._sources_rebuild_pending is True


def test_sources_finish_rebuild_starts_a_fresh_rebuild_for_a_pending_rebuild(qtbot, monkeypatch):
    service = SearchService(db_path=":memory:")
    view = ExplorerView(search_service=service)
    qtbot.addWidget(view)

    calls = {"n": 0}
    monkeypatch.setattr(view, "_rebuild_sources", lambda: calls.__setitem__("n", calls["n"] + 1))
    monkeypatch.setattr(view, "_run_search", lambda: None)

    view._sources_rebuilding = True
    view._sources_rebuild_pending = True
    view._finish_rebuild_sources(None, fetch_failed=True)

    assert calls["n"] == 1
    assert view._sources_rebuilding is False
    assert view._sources_rebuild_pending is False


def test_sources_finish_rebuild_does_not_rebuild_when_nothing_is_pending(qtbot, monkeypatch):
    service = SearchService(db_path=":memory:")
    view = ExplorerView(search_service=service)
    qtbot.addWidget(view)

    calls = {"n": 0}
    monkeypatch.setattr(view, "_rebuild_sources", lambda: calls.__setitem__("n", calls["n"] + 1))
    monkeypatch.setattr(view, "_run_search", lambda: None)

    view._sources_rebuilding = True
    view._sources_rebuild_pending = False
    view._finish_rebuild_sources(None, fetch_failed=True)

    assert calls["n"] == 0
    assert view._sources_rebuilding is False


def test_sources_reentrant_resultschanged_during_a_rebuild_does_not_spawn_a_second_worker(
    qtbot, tmp_path, monkeypatch
):
    db_path = str(tmp_path / "sources_reentrancy.db")
    service = SearchService(db_path=db_path)
    store = IngestedStore()

    starts = []

    def fake_start(self):
        starts.append(1)

        def _deferred():
            if len(starts) == 1:
                store.resultsChanged.emit()
            self.finished_ok.emit([])

        QTimer.singleShot(0, _deferred)

    monkeypatch.setattr(DistinctSourcesWorker, "start", fake_start)

    view = ExplorerView(search_service=service, store=store)
    qtbot.addWidget(view)

    lines = [_log_line(BASE, "ERROR", "boom")]
    result = _ingest(tmp_path, "app.log", lines)
    service.add_records(result.records)
    store.add_result(result, force_notify=True)

    _wait_for_sources_rebuild(qtbot, view)

    assert len(starts) == 2, (
        "the reentrant resultsChanged must result in exactly one trailing "
        "sources rebuild once the first fetch finishes -- not zero "
        "(silently dropped) and not a worker started while the first was "
        "still in flight"
    )
    assert not view._sources_rebuilding and not view._sources_rebuild_pending
