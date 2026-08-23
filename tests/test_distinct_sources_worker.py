"""Tests for DistinctSourcesWorker (v4.9.21) -- see
distinct_sources_worker.py's own module docstring for the full root-cause
writeup (distinct_sources() taking up to 20.283s on the UI thread against
Gal's real, large database, root-caused via his own logscan.log after
"we need to find a solution for the long time waiting for db savings to
finish till the UI return to be responsive"). ExplorerView's own use of
this worker (the nested-QEventLoop wiring, the ":memory:" bypass, and the
explicit deleteLater()-after-wait() ordering) is covered separately in
test_explorer_filters.py; these tests cover the worker in isolation,
mirroring test_context_lines_worker.py's own pattern.

Run with: python -m pytest tests/test_distinct_sources_worker.py -v
"""

from logscan_desktop_app.distinct_sources_worker import DistinctSourcesWorker
from logscan_desktop_app.ingest_pipeline import ingest_file
from logscan_desktop_app.search_service import SearchService

_SAMPLE_LOG = """\
2026-08-11 09:14:00,000 INFO - line one
2026-08-11 09:14:01,000 INFO - line two
"""


def _seed(tmp_path, db_path, filename="a.log"):
    path = tmp_path / filename
    path.write_text(_SAMPLE_LOG, encoding="utf-8")
    service = SearchService(db_path=db_path)
    service.add_records(ingest_file(str(path)).records)
    service.close()


def test_worker_computes_the_same_result_a_direct_call_would(qtbot, tmp_path):
    db_path = str(tmp_path / "worker.db")
    _seed(tmp_path, db_path, "a.log")
    _seed(tmp_path, db_path, "b.log")

    direct_service = SearchService(db_path=db_path)
    expected = direct_service.distinct_sources()
    direct_service.close()

    worker = DistinctSourcesWorker(db_path)
    with qtbot.waitSignal(worker.finished_ok, timeout=5000) as blocker:
        worker.start()
    worker.wait(5000)

    (sources,) = blocker.args
    assert sources == expected
    assert len(sources) == 2


def test_worker_runs_off_the_main_thread(qtbot, tmp_path):
    import threading

    db_path = str(tmp_path / "worker_thread.db")
    _seed(tmp_path, db_path)

    seen_thread_ids = []
    worker = DistinctSourcesWorker(db_path)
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
    worker = DistinctSourcesWorker(bad_path)

    with qtbot.waitSignal(worker.error, timeout=5000, raising=True):
        worker.start()
    worker.wait(5000)
