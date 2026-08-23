"""Regression tests for StoreWorker (2026-08-12, v4.7 -- AC per Gal:
"UI still laggy while importing several logs files", after real
logscan.log evidence showed a big multi-file batch import paying a
several-second, un-pumpable UI-thread stall at each file's own final
commit, even with v4.4's "one commit per file" and v4.6's "can be
cancelled" fixes already in place). See store_worker.py's own module
docstring for the full root-cause writeup -- these tests cover the fix:
moving the store step onto its own background thread with its own SQLite
connection, mirroring IngestWorker.

Uses a REAL, file-backed database (tmp_path, not ":memory:") throughout,
same reasoning as test_store_batched_insert.py's module docstring: a
worker thread's own connection to ":memory:" would be a private, empty
database no other connection could ever see -- these tests exist
specifically to prove cross-connection/cross-thread visibility actually
works, not just that the worker runs without crashing.

Run with: python -m pytest tests/test_store_worker.py -v
"""

import time

from logscan_desktop_app.search_service import SearchService
from logscan_desktop_app.store_worker import StoreWorker, _STORE_PROGRESS_EVERY

_WAIT_TIMEOUT_MS = 15000  # generous -- headless/CI machines can be slower than dev boxes


class _FakeRecord:
    """Duck-typed stand-in for NormalizedLogRecord -- LogStore.insert()
    only reads these 14 attributes (see store.py's module docstring), so
    a real ingest_file() run isn't needed to exercise storage at scale.
    Same shape as test_store_batched_insert.py's own _FakeRecord."""

    def __init__(self, i: int):
        self.id = f"rec-{i}"
        self.timestamp = None
        self.severity = "INFO"
        self.source = "worker.log"
        self.logger = "app"
        self.message = f"message number {i}"
        self.stack_trace = None
        self.tags = []
        self.raw_line = f"line {i}"
        self.format = "generic"
        self.redacted_fields = []
        self.file_offset = i * 10
        self.line_number = i
        self.ingested_at = time.time()


def test_store_worker_persists_records_visible_from_a_separate_connection(qtbot, tmp_path):
    """The single most important test in this file: proves the actual
    point of this fix, not just that the worker runs without crashing.
    StoreWorker opens its OWN SQLite connection (see its module docstring
    for why) -- this confirms a completely separate SearchService,
    reading the same on-disk file afterward, sees every record the
    worker committed."""
    db_path = str(tmp_path / "worker.db")
    records = [_FakeRecord(i) for i in range(1_000)]

    worker = StoreWorker(db_path, "worker.log", records)
    with qtbot.waitSignal(worker.finished_ok, timeout=_WAIT_TIMEOUT_MS) as blocker:
        worker.start()
    worker.wait(5000)  # finished_ok fires from inside run() -- join the thread before it's garbage collected
    stored, cancelled = blocker.args
    assert stored == 1_000
    assert cancelled is False

    # A fresh connection, opened only after the worker's own thread has
    # fully finished (and closed its own connection) -- this is exactly
    # what happens in the real app when Log Explorer's main-thread
    # SearchService reads after a StoreWorker commits.
    verify_service = SearchService(db_path=db_path)
    try:
        assert verify_service.count() == 1_000
    finally:
        verify_service.close()


def test_store_worker_reports_progress_with_increasing_counts_and_a_final_total(qtbot, tmp_path):
    db_path = str(tmp_path / "worker.db")
    n = _STORE_PROGRESS_EVERY * 3 + 10
    records = [_FakeRecord(i) for i in range(n)]

    seen = []
    worker = StoreWorker(db_path, "worker.log", records)
    worker.progress.connect(lambda stored_so_far, total: seen.append((stored_so_far, total)))

    with qtbot.waitSignal(worker.finished_ok, timeout=_WAIT_TIMEOUT_MS):
        worker.start()
    worker.wait(5000)

    assert len(seen) >= 3, "should fire at least once per checkpoint crossed"
    stored_counts = [s for s, _ in seen]
    assert stored_counts == sorted(stored_counts), "progress must never go backwards"
    assert all(total == n for _, total in seen), "total should be the same fixed value every call"
    assert stored_counts[-1] == n, "the last progress call should report the true final total"


def test_store_worker_can_be_cancelled_and_keeps_partial_progress_committed(qtbot, tmp_path):
    """Cancelling mid-store must stop the loop promptly AND leave whatever
    was already inserted actually committed to disk -- not just reported
    as "stored" in the return value while secretly rolled back (see
    LogStore.insert_many()'s should_cancel docstring for why keeping
    partial progress, not rolling it back, is the deliberate design)."""
    db_path = str(tmp_path / "worker.db")
    n = _STORE_PROGRESS_EVERY * 4
    records = [_FakeRecord(i) for i in range(n)]

    worker = StoreWorker(db_path, "worker.log", records)
    # Cancel as soon as the first checkpoint's progress signal arrives --
    # analogous to a real Cancel click landing during the first pause a
    # user could actually see.
    worker.progress.connect(lambda *_: worker.request_cancel())

    with qtbot.waitSignal(worker.finished_ok, timeout=_WAIT_TIMEOUT_MS) as blocker:
        worker.start()
    worker.wait(5000)
    stored, cancelled = blocker.args

    assert cancelled is True
    assert 0 < stored < n, "should stop well short of the full file, but have stored something real"

    verify_service = SearchService(db_path=db_path)
    try:
        assert verify_service.count() == stored, "what finished_ok reported as stored must actually be on disk"
    finally:
        verify_service.close()


def test_store_worker_emits_error_signal_instead_of_crashing_when_storing_fails(qtbot, tmp_path, monkeypatch):
    """Storing can still fail outright (store.py already isolates single-
    bad-record failures on its own -- this is for anything else going
    wrong, e.g. a corrupt/locked database file). The worker thread must
    surface that as the `error` signal, not let the exception vanish
    inside the thread or crash the process."""
    db_path = str(tmp_path / "worker.db")
    records = [_FakeRecord(i) for i in range(10)]

    def _boom(self, *args, **kwargs):
        raise RuntimeError("simulated storage failure")

    monkeypatch.setattr(SearchService, "add_records", _boom)

    worker = StoreWorker(db_path, "worker.log", records)
    finished_ok_calls = []
    worker.finished_ok.connect(lambda *args: finished_ok_calls.append(args))

    with qtbot.waitSignal(worker.error, timeout=_WAIT_TIMEOUT_MS) as blocker:
        worker.start()
    worker.wait(5000)

    assert "simulated storage failure" in blocker.args[0]
    assert finished_ok_calls == [], "finished_ok must not fire when storing raised"
