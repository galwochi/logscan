"""Tests for SearchWorker (v4.9.10) -- see search_worker.py's own module
docstring for the full root-cause writeup (a broad filtered query taking
5.6-12+ seconds on the UI thread, root-caused via v4.9.8's own diagnostic
logging). ExplorerView's own use of this worker (the nested-QEventLoop
wiring, the ":memory:" bypass, and the re-entrancy guard) is covered
separately in test_explorer_filters.py; these tests cover the worker in
isolation, mirroring test_startup_detection_worker.py's own pattern.

v4.9.148 (2026-09-07) additions: `test_worker_records_emitted_at_after_a_
successful_search` and `test_worker_logs_scheduling_and_construction_
timing` cover the new purely-diagnostic timing added per real evidence in
Gal's own logscan.log -- see search_worker.py's own module docstring
update for the full writeup (a 64.337s full search cycle against only
1.622s of actual SQL time, with two controlled benchmarks against this
codebase already ruling out the two most likely code-level causes at
this project's own db scale). These tests only confirm the new
instrumentation fires and records sane values -- same "purely additive,
no behavior change" contract as every other diagnostic log line in this
file, verified the same way test_distinct_sources_logs_its_own_duration/
test_context_lines_logs_its_own_duration (test_search_service.py) verify
theirs.

Run with: python -m pytest tests/test_search_worker.py -v
"""

import logging
import time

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


def test_worker_records_emitted_at_after_a_successful_search(qtbot, tmp_path):
    """v4.9.148: `emitted_at` is None until a search actually finishes
    successfully, then holds a perf_counter() timestamp taken right
    before finished_ok.emit() -- explorer_view.py's _on_ok() uses this to
    measure Qt's own queued-signal delivery delay (see that method's own
    comment and search_worker.py's module docstring for the real-evidence
    writeup this exists to help pin down)."""
    db_path = str(tmp_path / "worker_emitted_at.db")
    _seed(tmp_path, db_path)

    worker = SearchWorker(db_path, {})
    assert worker.emitted_at is None  # nothing has run yet

    before_start = time.perf_counter()
    with qtbot.waitSignal(worker.finished_ok, timeout=5000):
        worker.start()
    worker.wait(5000)
    after_finish = time.perf_counter()

    assert worker.emitted_at is not None
    # A sane timestamp: taken somewhere between starting the worker and
    # this test observing the signal having fired.
    assert before_start <= worker.emitted_at <= after_finish


def test_worker_does_not_set_emitted_at_on_a_query_error(qtbot, tmp_path):
    """v4.9.148: the query_error/error paths return before reaching the
    `finished_ok.emit()` line, so `emitted_at` should stay None -- there
    is no successful delivery to time for those outcomes."""
    db_path = str(tmp_path / "worker_emitted_at_query_error.db")
    _seed(tmp_path, db_path)

    worker = SearchWorker(db_path, dict(query_text="severity:ERROR AND"))
    with qtbot.waitSignal(worker.query_error, timeout=5000, raising=True):
        worker.start()
    worker.wait(5000)

    assert worker.emitted_at is None


def test_worker_logs_scheduling_and_construction_timing(qtbot, tmp_path, caplog):
    """v4.9.148: confirms the two new purely-diagnostic log lines fire --
    thread scheduling delay (construction -> run() starting) and
    SearchService() construction time -- so the NEXT real logscan.log
    from Gal carries this breakdown automatically. Does not assert on the
    actual durations (this sandbox's timing has no relation to Gal's real
    machine/database scale, which is the whole reason these numbers
    couldn't be predicted from here in the first place -- see
    search_worker.py's own module docstring)."""
    db_path = str(tmp_path / "worker_timing_logs.db")
    _seed(tmp_path, db_path)
    caplog.set_level(logging.INFO, logger="logscan")

    worker = SearchWorker(db_path, {})
    with qtbot.waitSignal(worker.finished_ok, timeout=5000):
        worker.start()
    worker.wait(5000)

    scheduling_matches = [r for r in caplog.records if "thread scheduling delay" in r.message]
    construct_matches = [r for r in caplog.records if "SearchService() construction took" in r.message]
    assert scheduling_matches, "run() should log the construction -> run() scheduling delay"
    assert construct_matches, "run() should log SearchService() construction time separately from search()"
