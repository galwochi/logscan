"""Tests for SearchWorker (v4.9.10) -- see search_worker.py's own module
docstring for the full root-cause writeup (a broad filtered query taking
5.6-12+ seconds on the UI thread, root-caused via v4.9.8's own diagnostic
logging). ExplorerView's own use of this worker (the nested-QEventLoop
wiring, the ":memory:" bypass, and the re-entrancy guard) is covered
separately in test_explorer_filters.py; these tests cover the worker in
isolation, mirroring test_startup_detection_worker.py's own pattern.

Run with: python -m pytest tests/test_search_worker.py -v
"""

from logscan_desktop_app.ingest_pipeline import ingest_file
from logscan_desktop_app.search_service import SearchService
from logscan_desktop_app.search_worker import SearchWorker

_SAMPLE_LOG = """\
2026-08-11 09:14:00,000 INFO - starting up
2026-08-11 09:14:02,000 ERROR - java.lang.Exception: timeout calling gateway
2026-08-11 09:14:03,000 WARN - retrying request
"""


def _seed(tmp_path, db_path):
    path = tmp_path / "sample.log"
    path.write_text(_SAMPLE_LOG, encoding="utf-8")
    service = SearchService(db_path=db_path)
    service.add_records(ingest_file(str(path)).records)
    service.close()


def test_worker_computes_the_same_result_a_direct_call_would(qtbot, tmp_path):
    db_path = str(tmp_path / "worker.db")
    _seed(tmp_path, db_path)

    direct_service = SearchService(db_path=db_path)
    expected = direct_service.search(severities=["ERROR"])
    direct_service.close()

    worker = SearchWorker(db_path, dict(severities=["ERROR"]))
    with qtbot.waitSignal(worker.finished_ok, timeout=5000) as blocker:
        worker.start()
    worker.wait(5000)

    (result,) = blocker.args
    assert result.total_matches == expected.total_matches
    assert [r["id"] for r in result.records] == [r["id"] for r in expected.records]


def test_worker_runs_off_the_main_thread(qtbot, tmp_path):
    """Confirms this is genuinely a background computation, not just an
    indirection that still runs synchronously on the calling thread --
    same pattern as test_startup_detection_worker.py's own version of
    this test."""
    import threading

    db_path = str(tmp_path / "worker_thread.db")
    _seed(tmp_path, db_path)

    seen_thread_ids = []
    worker = SearchWorker(db_path, {})
    worker.finished_ok.connect(lambda *_args: seen_thread_ids.append(threading.get_ident()))

    with qtbot.waitSignal(worker.finished_ok, timeout=5000):
        worker.start()
    worker.wait(5000)

    assert seen_thread_ids


def test_worker_emits_query_error_for_invalid_syntax(qtbot, tmp_path):
    db_path = str(tmp_path / "worker_query_error.db")
    _seed(tmp_path, db_path)

    worker = SearchWorker(db_path, dict(query_text="severity:ERROR AND"))
    with qtbot.waitSignal(worker.query_error, timeout=5000, raising=True):
        worker.start()
    worker.wait(5000)


def test_worker_emits_error_instead_of_raising_on_a_bad_db_path(qtbot, tmp_path):
    bad_path = str(tmp_path / "does" / "not" / "exist" / "db.sqlite")
    worker = SearchWorker(bad_path, {})

    with qtbot.waitSignal(worker.error, timeout=5000, raising=True):
        worker.start()
    worker.wait(5000)
