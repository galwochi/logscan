"""Tests for ContextLinesWorker (v4.9.13) -- see context_lines_worker.py's
own module docstring for the full root-cause writeup (context_lines()
taking up to 47.175s on the UI thread against Gal's real, ~3.5M-record
database, root-caused via his own logscan.log after a fresh "same UI not
responding issue" report). ExplorerView's own use of this worker (the
nested-QEventLoop wiring, the ":memory:" bypass, and the explicit
deleteLater()-after-wait() ordering) is covered separately in
test_explorer_filters.py; these tests cover the worker in isolation,
mirroring test_search_worker.py's own pattern for SearchWorker.

Run with: python -m pytest tests/test_context_lines_worker.py -v
"""

from logscan_desktop_app.ingest_pipeline import ingest_file
from logscan_desktop_app.search_service import SearchService
from logscan_desktop_app.context_lines_worker import ContextLinesWorker

_SAMPLE_LOG = """\
2026-08-11 09:14:00,000 INFO - line one
2026-08-11 09:14:01,000 INFO - line two
2026-08-11 09:14:02,000 ERROR - java.lang.Exception: timeout calling gateway
2026-08-11 09:14:03,000 INFO - line four
2026-08-11 09:14:04,000 INFO - line five
"""


def _seed(tmp_path, db_path):
    path = tmp_path / "sample.log"
    path.write_text(_SAMPLE_LOG, encoding="utf-8")
    service = SearchService(db_path=db_path)
    service.add_records(ingest_file(str(path)).records)
    service.close()
    return str(path.resolve())


def test_worker_computes_the_same_result_a_direct_call_would(qtbot, tmp_path):
    db_path = str(tmp_path / "worker.db")
    source_path = _seed(tmp_path, db_path)

    direct_service = SearchService(db_path=db_path)
    expected = direct_service.context_lines(source_path, target_line_number=3)
    direct_service.close()

    worker = ContextLinesWorker(db_path, source_path, 3)
    with qtbot.waitSignal(worker.finished_ok, timeout=5000) as blocker:
        worker.start()
    worker.wait(5000)

    (records,) = blocker.args
    assert [r["id"] for r in records] == [r["id"] for r in expected]
    assert len(records) == 5  # all 5 lines fall within the default 150-before/150-after window


def test_worker_runs_off_the_main_thread(qtbot, tmp_path):
    """Confirms this is genuinely a background computation, not just an
    indirection that still runs synchronously on the calling thread --
    same pattern as test_search_worker.py's own version of this test."""
    import threading

    db_path = str(tmp_path / "worker_thread.db")
    source_path = _seed(tmp_path, db_path)

    seen_thread_ids = []
    worker = ContextLinesWorker(db_path, source_path, 3)
    worker.finished_ok.connect(lambda *_args: seen_thread_ids.append(threading.get_ident()))

    with qtbot.waitSignal(worker.finished_ok, timeout=5000):
        worker.start()
    worker.wait(5000)

    assert seen_thread_ids


def test_worker_emits_error_instead_of_raising_on_a_bad_db_path(qtbot, tmp_path):
    bad_path = str(tmp_path / "does" / "not" / "exist" / "db.sqlite")
    worker = ContextLinesWorker(bad_path, "irrelevant-source.log", 3)

    with qtbot.waitSignal(worker.error, timeout=5000, raising=True):
        worker.start()
    worker.wait(5000)
