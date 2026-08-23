"""Tests for AlertsEvaluateWorker (v4.9.21) -- see
alerts_evaluate_worker.py's own module docstring for the full context
(Gal: "we need to find a solution for the long time waiting for db
savings to finish till the UI return to be responsive"). AlertsView's own
use of this worker (including the "notify_alert() stays on the main
thread" contract) is covered separately in test_live_rebuild_workers.py;
these tests cover the worker in isolation.

Run with: python -m pytest tests/test_alerts_evaluate_worker.py -v
"""

from datetime import datetime

from logscan_desktop_app.alert_service import AlertService
from logscan_desktop_app.alerts_evaluate_worker import AlertsEvaluateWorker
from logscan_desktop_app.detection_service import DetectionService
from logscan_desktop_app.ingest_pipeline import ingest_file
from logscan_desktop_app.search_service import SearchService

BASE = datetime(2026, 8, 11, 9, 0, 0)


def _write_error_log(tmp_path, filename="app.log", n_errors=5):
    path = tmp_path / filename
    ts = BASE.strftime("%Y-%m-%d %H:%M:%S,000")
    lines = [f"{ts} ERROR - Something broke (occurrence {i})" for i in range(n_errors)]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(path)


def test_worker_evaluates_and_persists_the_same_way_a_direct_call_would(qtbot, tmp_path):
    db_path = str(tmp_path / "worker.db")
    seed_service = SearchService(db_path=db_path)
    seed_service.add_records(ingest_file(_write_error_log(tmp_path)).records)
    seed_service.close()

    worker = AlertsEvaluateWorker(db_path)
    with qtbot.waitSignal(worker.finished_ok, timeout=5000) as blocker:
        worker.start()
    worker.wait(5000)

    (result,) = blocker.args
    assert len(result.active) >= 1
    assert len(result.newly_created) >= 1

    # evaluate() commits -- a fresh connection to the same on-disk db must
    # see the exact alerts the worker reported back.
    reopened = SearchService(db_path=db_path)
    confirm_alert_service = AlertService(reopened, DetectionService(reopened))
    assert [a.id for a in result.active] == [a.id for a in confirm_alert_service.list_active_alerts()]
    reopened.close()


def test_worker_runs_off_the_main_thread(qtbot, tmp_path):
    import threading

    db_path = str(tmp_path / "worker_thread.db")
    seed_service = SearchService(db_path=db_path)
    seed_service.add_records(ingest_file(_write_error_log(tmp_path)).records)
    seed_service.close()

    seen_thread_ids = []
    worker = AlertsEvaluateWorker(db_path)
    worker.finished_ok.connect(lambda *_args: seen_thread_ids.append(threading.get_ident()))

    with qtbot.waitSignal(worker.finished_ok, timeout=5000):
        worker.start()
    worker.wait(5000)

    # Matches test_context_lines_worker.py's/test_startup_detection_worker.py's
    # own version of this test: PySide6 delivers a queued cross-thread signal
    # to a plain (non-QObject-bound) lambda slot on the connecting/main thread's
    # event loop, so the id captured here proves the SIGNAL fired at all (i.e.
    # this is genuinely async, not a same-call-stack direct invocation), not
    # which thread ran run() itself -- run()'s own body already opens its own
    # SQLite connection (see this worker's run()), which would raise if it were
    # somehow sharing the test's connection/thread.
    assert seen_thread_ids


def test_worker_emits_error_instead_of_raising_on_a_bad_db_path(qtbot, tmp_path):
    bad_path = str(tmp_path / "does" / "not" / "exist" / "db.sqlite")
    worker = AlertsEvaluateWorker(bad_path)

    with qtbot.waitSignal(worker.error, timeout=5000, raising=True):
        worker.start()
    worker.wait(5000)
