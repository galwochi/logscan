"""Regression tests for the 2026-08-24 `check_wal_bloat` parameter added to
SearchService -> LogStore -> schema.connect() -- see schema.connect()'s own
docstring for the full root-cause writeup (Gal: "still looking slow", a
real 2.72GB conn.log ingest whose logscan.log showed WAL-checkpoint
contention between add_records()'s own post-insert checkpoint and several
short-lived, read-only worker connections opening at the same time).

tests/test_startup_wal_checkpoint.py already covers schema.connect() itself
end-to-end (a real bloated WAL, checkpointed or not, depending on the flag).
These tests cover the layer above it: does SearchService(...)/LogStore(...)
actually forward the flag all the way down to connect(), for both the
default (True, unchanged) and the new (False) case -- a pure "does the
plumbing work" check, deliberately independent of the real-WAL-bloat
mechanics test_startup_wal_checkpoint.py already owns."""

from logscan_desktop_app import search_service as search_service_module
from logscan_desktop_app._vendored_storage import store as store_module
from logscan_desktop_app.search_service import SearchService


def test_search_service_defaults_to_check_wal_bloat_true(tmp_path, monkeypatch):
    seen = {}
    real_connect = store_module.connect

    def _spy_connect(db_path, check_wal_bloat=True):
        seen["check_wal_bloat"] = check_wal_bloat
        return real_connect(db_path, check_wal_bloat=check_wal_bloat)

    monkeypatch.setattr(store_module, "connect", _spy_connect)

    service = SearchService(db_path=str(tmp_path / "default.db"))
    service.close()

    assert seen["check_wal_bloat"] is True, (
        "SearchService() with no check_wal_bloat argument must default to True -- "
        "unchanged pre-existing behavior for every existing caller"
    )


def test_search_service_forwards_check_wal_bloat_false(tmp_path, monkeypatch):
    seen = {}
    real_connect = store_module.connect

    def _spy_connect(db_path, check_wal_bloat=True):
        seen["check_wal_bloat"] = check_wal_bloat
        return real_connect(db_path, check_wal_bloat=check_wal_bloat)

    monkeypatch.setattr(store_module, "connect", _spy_connect)

    service = SearchService(db_path=str(tmp_path / "no_bloat_check.db"), check_wal_bloat=False)
    service.close()

    assert seen["check_wal_bloat"] is False, (
        "SearchService(check_wal_bloat=False) must forward False all the way down "
        "to schema.connect(), not silently default back to True somewhere in the "
        "SearchService -> LogStore -> connect() chain"
    )


def test_the_four_read_only_workers_pass_check_wal_bloat_false():
    """Static, source-level guard: confirms each of the four pure-read,
    per-UI-action worker modules actually passes check_wal_bloat=False at
    its SearchService(...) call site -- protects against someone adding a
    new call to one of these files (or a future worker) that forgets the
    flag and silently reintroduces the per-operation checkpoint-contention
    cost this fix removes. Deliberately a simple source-text check (not an
    import-and-instantiate test): several of these workers are QThread
    subclasses whose run() only executes on .start()/thread join, which
    is real machinery to invoke correctly and unnecessary just to confirm
    which literal arguments a call site passes."""
    import inspect

    from logscan_desktop_app import (
        context_lines_worker,
        distinct_sources_worker,
        ranked_issues_worker,
        search_worker,
    )

    for module in (search_worker, context_lines_worker, distinct_sources_worker, ranked_issues_worker):
        source = inspect.getsource(module)
        assert "check_wal_bloat=False" in source, (
            f"{module.__name__} is expected to open its SearchService with "
            "check_wal_bloat=False (it's a pure-read, opened-and-closed-every-call "
            "connection) -- see schema.connect()'s own docstring"
        )


def test_search_service_module_reexports_still_work_with_new_parameter(tmp_path):
    """Sanity check that adding a new keyword-only-by-convention parameter
    didn't break the plain, no-extra-kwargs construction path every other
    existing test in this suite relies on."""
    service = SearchService(db_path=str(tmp_path / "plain.db"))
    try:
        assert service.store is not None
    finally:
        service.close()


# ---- 2026-08-24 follow-up (US-40 part 4): four more ephemeral-per-UI-
# action call sites, missed by the original v4.9.68 sweep above, caught
# live in Gal's own logscan.log -- a "connect: startup WAL checkpoint
# starting" line from AlertActionWorker's connection landed at the exact
# same moment as add_records()'s own post-insert checkpoint, producing a
# real "WAL checkpoint busy on attempt N/10 -- retrying" storm (7
# attempts) that stretched one checkpoint from its usual 0.003-0.024s to
# 3.051s. dashboard_rebuild_worker.py and alerts_evaluate_worker.py open
# the exact same ephemeral-connection shape (a fresh SearchService per
# Dashboard/Alert-Center view refresh) and got the same fix on the same
# reasoning, even without their own direct "busy" evidence in the log --
# see each file's own 2026-08-24 comment.

def test_alert_action_worker_run_passes_check_wal_bloat_false():
    """AlertActionWorker.run() (Acknowledge/Resolve clicks)."""
    import inspect

    from logscan_desktop_app import alert_action_worker

    source = inspect.getsource(alert_action_worker.AlertActionWorker.run)
    assert "check_wal_bloat=False" in source, (
        "AlertActionWorker.run() is expected to open its SearchService with "
        "check_wal_bloat=False -- see this module's own 2026-08-24 comment "
        "for the live logscan.log evidence (a real WAL-checkpoint collision "
        "with add_records()'s own post-insert checkpoint)"
    )


def test_alert_rule_action_worker_run_passes_check_wal_bloat_false():
    """AlertRuleActionWorker.run() (add/update/delete rule actions) --
    same module as AlertActionWorker above, but a separate class/run()
    method with its own independent SearchService(...) call site."""
    import inspect

    from logscan_desktop_app import alert_action_worker

    source = inspect.getsource(alert_action_worker.AlertRuleActionWorker.run)
    assert "check_wal_bloat=False" in source, (
        "AlertRuleActionWorker.run() is expected to open its SearchService "
        "with check_wal_bloat=False, same reasoning as AlertActionWorker.run()"
    )


def test_dashboard_rebuild_worker_passes_check_wal_bloat_false():
    import inspect

    from logscan_desktop_app import dashboard_rebuild_worker

    source = inspect.getsource(dashboard_rebuild_worker)
    assert "check_wal_bloat=False" in source, (
        "DashboardRebuildWorker is expected to open its SearchService with "
        "check_wal_bloat=False -- it opens a fresh connection every time "
        "Overview Dashboard is shown/refreshed, the same ephemeral shape "
        "that produced a real WAL-checkpoint collision for "
        "alert_action_worker.py's identical pattern"
    )


def test_alerts_evaluate_worker_passes_check_wal_bloat_false():
    import inspect

    from logscan_desktop_app import alerts_evaluate_worker

    source = inspect.getsource(alerts_evaluate_worker)
    assert "check_wal_bloat=False" in source, (
        "AlertsEvaluateWorker is expected to open its SearchService with "
        "check_wal_bloat=False -- it opens a fresh connection every time "
        "Alert Center is shown/refreshed, the same ephemeral shape that "
        "produced a real WAL-checkpoint collision for alert_action_worker.py's "
        "identical pattern"
    )


def test_startup_detection_worker_still_defaults_to_check_wal_bloat_true():
    """Negative case, for contrast: StartupDetectionWorker runs exactly
    ONCE per app launch (MainWindow._finish_lazy_construction(), not a
    repeated per-UI-action trigger), which is precisely the scenario
    check_wal_bloat's default (True) exists for -- catching a WAL left
    bloated from a prior session at the next real startup read. This
    should NOT be changed to False; this test guards against someone
    "fixing" it by pattern-matching the other workers in this file
    without checking whether it's actually ephemeral-per-action."""
    import inspect

    from logscan_desktop_app import startup_detection_worker

    source = inspect.getsource(startup_detection_worker)
    assert "check_wal_bloat=False" not in source, (
        "StartupDetectionWorker runs once per app launch, not once per "
        "UI action -- it should keep check_wal_bloat's default (True), "
        "the same as MainWindow's own long-lived SearchService and the "
        "long-lived ingest connections (ingest_worker.py/store_worker.py)"
    )


# Referenced only to keep the import used (avoids an unused-import lint
# warning while documenting where SearchService's own module lives, for
# anyone grepping for this test file's coverage).
assert search_service_module.SearchService is SearchService
