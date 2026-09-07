"""Tests for the 2026-09-05 disk-full fail-fast fix (AC per Gal, real
logscan.log: a genuine "disk is full" condition on his machine was
silently treated identically to a single malformed row -- 1,983 records
across 8 files were skipped over ~23 minutes with nothing ever telling
him something was wrong, until Explorer happened to look incomplete much
later).

Gal was asked directly (AskUserQuestion, since this fix necessarily
overrides US-57's own "one file's problem never stops the others"
precedent for this one specific, systemic failure mode) whether disk-full
should stop the WHOLE import queue, or just fail the current file the
way every other per-file error already does. His answer: **"Stop the
whole queue (Recommended)"** -- that is the behavior this file proves.

Three layers, each with its own tests below:

1. `_vendored_storage/store.py` -- `_is_disk_full_error()`'s message-text
   detection, `_insert_row()` converting a detected disk-full
   `sqlite3.Error` into `DiskFullError` (instead of the old "log a
   warning and skip one row" behavior every OTHER `sqlite3.Error`/
   `OverflowError` still gets -- see test_store_overflow_handling.py for
   proof THAT part is unaffected), and `insert_many()` committing
   whatever was already inserted before re-raising, not rolling it back.
2. `ingest_worker.py` -- `IngestWorker.run()` emits the dedicated
   `disk_full` Signal (never the generic `error` Signal) when a
   `DiskFullError` propagates up out of storage.
3. `views/add_logs_view.py` -- the end-to-end pause/Resume UX: unlike
   `_on_worker_error()`, `_on_worker_disk_full()` does NOT advance the
   queue; `ingest_paths()` refuses to auto-start while paused; clicking
   Resume un-pauses and continues with whatever is still queued.

Run with: python -m pytest tests/test_disk_full_handling.py -v
"""

import time

import pytest
import sqlite3

from logscan_desktop_app._vendored_storage.store import (
    DiskFullError,
    LogStore,
    _is_disk_full_error,
)

_WAIT_TIMEOUT_MS = 15000  # matches this project's other IngestWorker-driven tests


class _ConnWithFailingCommit:
    """Thin delegating wrapper around a real sqlite3.Connection that makes
    `commit()` raise a caller-supplied exception instead.

    2026-09-07: `sqlite3.Connection.commit` is a C-level method and is a
    read-only attribute on the connection instance itself -- monkeypatch.
    setattr(store._conn, "commit", ...) raises `AttributeError: ...
    attribute is read-only` rather than actually patching anything. This
    wrapper is swapped in for `store._conn` instead (a plain Python
    attribute on LogStore, which monkeypatch.setattr handles normally);
    every other attribute access (`.execute`, `.close`, ...) delegates
    straight through to the real connection so the store's own code keeps
    working exactly as before, only `commit()` is faked.
    """

    def __init__(self, real_conn, commit_exc):
        self._real_conn = real_conn
        self._commit_exc = commit_exc

    def commit(self):
        raise self._commit_exc

    def __getattr__(self, name):
        return getattr(self._real_conn, name)


# =========================================================================
# Level 1: _vendored_storage/store.py
# =========================================================================


class _FakeRecord:
    """Same duck-typed stand-in as test_store_overflow_handling.py/
    test_store_batched_insert.py -- see either file's copy for which 14
    attributes LogStore actually reads."""

    def __init__(self, i: int):
        self.id = f"rec-{i}"
        self.timestamp = None
        self.severity = "INFO"
        self.source = "debug.log"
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


@pytest.fixture
def store(tmp_path):
    db_path = tmp_path / "disk_full.db"
    s = LogStore(str(db_path))
    yield s
    s.close()  # harmless even if a test already closed it itself


# ---- _is_disk_full_error(): pure string-matching, no sqlite involved ----


def test_is_disk_full_error_matches_the_real_sqlite_disk_full_message():
    """The exact wording sqlite3 uses for this condition (confirmed
    against SQLite's own source: "database or disk is full")."""
    assert _is_disk_full_error(sqlite3.OperationalError("database or disk is full"))


def test_is_disk_full_error_is_case_insensitive():
    assert _is_disk_full_error(sqlite3.OperationalError("DATABASE OR DISK IS FULL"))


def test_is_disk_full_error_does_not_match_unrelated_sqlite_errors():
    """Regression guard: only the specific disk-full wording should ever
    convert to DiskFullError -- every other sqlite3.Error must keep
    getting the old "skip this one row and keep going" treatment."""
    assert not _is_disk_full_error(sqlite3.IntegrityError("UNIQUE constraint failed: log_records.id"))
    assert not _is_disk_full_error(sqlite3.OperationalError("database is locked"))
    assert not _is_disk_full_error(sqlite3.ProgrammingError("Cannot operate on a closed database."))


# ---- _insert_row(): wiring from a detected disk-full sqlite3.Error to DiskFullError ----


def test_insert_row_raises_disk_full_error_when_the_underlying_sqlite_error_is_detected_as_disk_full(store, monkeypatch):
    """Proves the WIRING (detected disk-full -> DiskFullError raised, not
    swallowed) independently of needing a real, physically-full disk to
    test against. A closed connection is just a convenient, deterministic
    way to make any subsequent execute() raise a real sqlite3.Error;
    `_is_disk_full_error` is monkeypatched to say "yes, this one's a
    disk-full" so this test exercises _insert_row()'s branch on that
    detection, exactly as it would for the real message."""
    import logscan_desktop_app._vendored_storage.store as store_module

    monkeypatch.setattr(store_module, "_is_disk_full_error", lambda exc: True)
    store._conn.close()

    with pytest.raises(DiskFullError):
        store._insert_row(_FakeRecord(1))


def test_insert_row_still_skips_a_non_disk_full_sqlite_error_not_fatal(store):
    """Regression guard, using the SAME closed-connection trigger as
    above but WITHOUT monkeypatching detection: a closed connection's
    real message ("Cannot operate on a closed database.") does not match
    disk-full, so this must still be treated exactly like before this
    fix -- skipped, logged, return False -- never raised."""
    store._conn.close()

    result = store._insert_row(_FakeRecord(1))

    assert result is False


# ---- insert_many(): partial progress is committed, then DiskFullError is re-raised ----


def _make_insert_row_that_fails_on_the_nth_call(trigger_at: int):
    """Wraps the REAL LogStore._insert_row so the trigger_at'th call (and
    only that one) raises DiskFullError -- lets a test deterministically
    reproduce "some records stored fine, then the disk fills up" without
    needing gigabytes of scratch space or root access to a real full
    filesystem."""
    original = LogStore._insert_row
    state = {"n": 0}

    def patched(self, record, stored_at=None):
        state["n"] += 1
        if state["n"] == trigger_at:
            raise DiskFullError("simulated: database or disk is full")
        return original(self, record, stored_at)

    return patched


def test_insert_many_commits_already_inserted_records_before_reraising_disk_full_error(store, monkeypatch):
    """The real incident's own principle, already established for Cancel
    (see insert_many()'s should_cancel docstring): partial progress is
    kept, never rolled back. 5 records must land in the batch's ONE
    commit before the 6th call's DiskFullError interrupts the loop."""
    monkeypatch.setattr(LogStore, "_insert_row", _make_insert_row_that_fails_on_the_nth_call(6))

    records = [_FakeRecord(i) for i in range(10)]

    with pytest.raises(DiskFullError):
        store.insert_many(records)

    assert store.count() == 5, "the 5 records inserted before the failing 6th call must be durably committed, not lost"


def test_insert_many_does_not_swallow_disk_full_error(store, monkeypatch):
    """Unlike every other sqlite3.Error/OverflowError (see
    test_store_overflow_handling.py -- those are still caught, logged,
    and skipped, letting the batch continue), DiskFullError must propagate
    all the way out of insert_many() uncaught, so callers all the way up
    to ingest_worker.py's run() can react to it as the systemic condition
    it is, not one more per-row problem to shrug off."""
    monkeypatch.setattr(LogStore, "_insert_row", _make_insert_row_that_fails_on_the_nth_call(1))

    with pytest.raises(DiskFullError):
        store.insert_many([_FakeRecord(1)])


# ---- _commit_or_raise_disk_full(): the 2026-09-07 gap -- COMMIT itself
# can hit disk-full even when every individual INSERT succeeded ----


def test_commit_or_raise_disk_full_converts_a_disk_full_commit_error(store, monkeypatch):
    """The exact gap this fix closes: SQLite can succeed at every
    individual INSERT (staged in the rollback journal/page cache) and
    only fail once the transaction is actually flushed to disk at COMMIT
    time. Simulated directly by monkeypatching the connection's own
    commit() to raise the real disk-full wording, the same technique
    test_insert_row_raises_disk_full_error_when_the_underlying_sqlite_
    error_is_detected_as_disk_full above uses for the INSERT side."""
    monkeypatch.setattr(
        store,
        "_conn",
        _ConnWithFailingCommit(store._conn, sqlite3.OperationalError("database or disk is full")),
    )

    with pytest.raises(DiskFullError):
        store._commit_or_raise_disk_full()


def test_commit_or_raise_disk_full_does_not_convert_an_unrelated_commit_error(store, monkeypatch):
    """Regression guard: only the disk-full wording should convert -- any
    OTHER OperationalError at commit time (e.g. a lock conflict) must
    propagate completely unchanged, never relabeled as DiskFullError."""
    monkeypatch.setattr(
        store,
        "_conn",
        _ConnWithFailingCommit(store._conn, sqlite3.OperationalError("database is locked")),
    )

    with pytest.raises(sqlite3.OperationalError, match="database is locked"):
        store._commit_or_raise_disk_full()


def test_insert_many_final_commit_disk_full_is_no_longer_silently_unhandled(store, monkeypatch):
    """2026-09-07 real bug, per Gal's own logscan.log: his real
    HDFS_v1.zip disk-full surfaced as a raw, unhandled `OperationalError`
    via the GENERIC "Ingest failed with an unexpected error" path
    instead of the dedicated disk_full handling -- which let the import
    queue advance straight to the NEXT file, HDFS_v2.zip, wasting
    another ~49 minutes retrying against an already-full disk before ITS
    disk-full happened to be caught by _insert_row()'s own check instead
    and finally paused the queue the way it was supposed to the first
    time. Root cause: insert_many()'s own final commit (the ordinary,
    no-error-during-the-loop completion path) used to be a bare
    `self._conn.commit()` entirely outside the try/except DiskFullError
    block. Reproduced here exactly: every row inserts fine (no
    DiskFullError from _insert_row at all), but the single FINAL commit
    at the end of an otherwise-clean loop raises disk-full -- this must
    now raise DiskFullError, not a raw sqlite3.OperationalError."""
    monkeypatch.setattr(
        store,
        "_conn",
        _ConnWithFailingCommit(store._conn, sqlite3.OperationalError("database or disk is full")),
    )

    with pytest.raises(DiskFullError):
        store.insert_many([_FakeRecord(1), _FakeRecord(2)])


def test_insert_single_row_commit_disk_full_is_no_longer_silently_unhandled(store, monkeypatch):
    """Same gap as the test just above, for the single-row insert() path
    (less-used in production, per that method's own docstring, but
    fixed for the same consistency reason)."""
    monkeypatch.setattr(
        store,
        "_conn",
        _ConnWithFailingCommit(store._conn, sqlite3.OperationalError("database or disk is full")),
    )

    with pytest.raises(DiskFullError):
        store.insert(_FakeRecord(1))


def test_insert_many_partial_progress_commit_failure_never_masks_the_original_disk_full_error(store, monkeypatch):
    """2026-09-07: if the disk is COMPLETELY full (not just full enough
    to fail the one row that triggered DiskFullError), the "save
    whatever we already inserted" commit inside insert_many()'s own
    `except DiskFullError:` handler can itself raise the exact same
    disk-full error. That must NOT replace the ORIGINAL DiskFullError
    with a second, raw, unhandled one -- the original must always still
    propagate, and this scenario must not crash with anything else."""
    monkeypatch.setattr(LogStore, "_insert_row", _make_insert_row_that_fails_on_the_nth_call(3))

    monkeypatch.setattr(
        store,
        "_conn",
        _ConnWithFailingCommit(store._conn, sqlite3.OperationalError("database or disk is full")),
    )

    with pytest.raises(DiskFullError):
        store.insert_many([_FakeRecord(i) for i in range(5)])


# =========================================================================
# Level 2: ingest_worker.py
# =========================================================================


def test_ingest_worker_emits_disk_full_signal_not_the_generic_error_signal(qtbot, tmp_path, monkeypatch):
    """IngestWorker.run()'s except clauses must try DiskFullError BEFORE
    the generic `except Exception` -- otherwise this would silently fall
    through to the generic `error` Signal instead, which add_logs_view.py
    handles completely differently (advances the queue instead of pausing
    it -- exactly the behavior Gal explicitly said he did NOT want for
    this condition). `qtbot` is only depended on here to guarantee a
    QApplication exists for Signal/Slot wiring, matching this suite's
    existing convention -- run() is called directly (not via .start()) so
    it executes synchronously on the test thread, no background thread or
    waitUntil() polling needed."""
    import logscan_desktop_app.ingest_worker as ingest_worker_module

    log_path = tmp_path / "sample.log"
    log_path.write_text("2026-08-11 09:14:00,000 INFO - hello\n", encoding="utf-8")

    def fake_run_streaming(self):
        raise DiskFullError("simulated: database or disk is full")

    monkeypatch.setattr(ingest_worker_module.IngestWorker, "_run_streaming", fake_run_streaming)

    worker = ingest_worker_module.IngestWorker(
        str(log_path), search_service_db_path=str(tmp_path / "real.db")
    )
    disk_full_received = []
    error_received = []
    worker.disk_full.connect(lambda path: disk_full_received.append(path))
    worker.error.connect(lambda path, message: error_received.append((path, message)))

    worker.run()

    assert disk_full_received == [str(log_path)]
    assert error_received == [], "must never fall through to the generic error Signal for a DiskFullError"


def test_ingest_worker_disk_full_signal_not_emitted_for_an_ordinary_ingest_error(qtbot, tmp_path, monkeypatch):
    """Sibling regression guard: an ORDINARY unexpected exception (not
    DiskFullError) must still go through the existing generic `error`
    Signal exactly as before this fix -- this fix must not accidentally
    widen what counts as "disk full"."""
    import logscan_desktop_app.ingest_worker as ingest_worker_module

    log_path = tmp_path / "sample.log"
    log_path.write_text("2026-08-11 09:14:00,000 INFO - hello\n", encoding="utf-8")

    def fake_run_streaming(self):
        raise OSError("simulated: some other unrelated failure")

    monkeypatch.setattr(ingest_worker_module.IngestWorker, "_run_streaming", fake_run_streaming)

    worker = ingest_worker_module.IngestWorker(
        str(log_path), search_service_db_path=str(tmp_path / "real.db")
    )
    disk_full_received = []
    error_received = []
    worker.disk_full.connect(lambda path: disk_full_received.append(path))
    worker.error.connect(lambda path, message: error_received.append((path, message)))

    worker.run()

    assert disk_full_received == []
    assert len(error_received) == 1
    assert error_received[0][0] == str(log_path)


# =========================================================================
# Level 3: views/add_logs_view.py -- end-to-end pause/Resume UX
# =========================================================================


def _write_many_line_log(tmp_path, name: str, n_lines: int) -> str:
    """A synthetic log file with n_lines real, parseable INFO lines --
    same shape as test_add_logs.py's own _write_big_log(), duplicated
    locally since each test file in this suite keeps its own small
    fixtures rather than sharing helpers across files."""
    import datetime

    path = tmp_path / name
    start = datetime.datetime(2026, 9, 5, 9, 0, 0)
    lines = []
    for i in range(n_lines):
        ts = (start + datetime.timedelta(seconds=i)).strftime("%Y-%m-%d %H:%M:%S,000")
        lines.append(f"{ts} INFO - message {i}\n")
    path.write_text("".join(lines), encoding="utf-8")
    return str(path)


@pytest.fixture
def _view_and_search_service(qtbot, tmp_path):
    """AddLogsView wired to a REAL (non-":memory:") SearchService -- the
    only way to reach IngestWorker's streaming/merged-worker code path
    (_uses_merged_worker()), which is what DiskFullError actually flows
    through in production. Matches
    test_merged_worker_cancellation_keeps_already_stored_chunks_in_the_real_db's
    own fixture shape in test_add_logs.py."""
    from logscan_desktop_app.ingested_store import IngestedStore
    from logscan_desktop_app.search_service import SearchService
    from logscan_desktop_app.views.add_logs_view import AddLogsView

    store = IngestedStore()
    search_service = SearchService(db_path=str(tmp_path / "real.db"))
    view = AddLogsView(store, search_service=search_service)
    qtbot.addWidget(view)
    return view, search_service


def _left_button():
    from PySide6.QtCore import Qt

    return Qt.MouseButton.LeftButton


def test_disk_full_pauses_the_whole_queue_and_shows_the_resume_button(_view_and_search_service, qtbot, tmp_path, monkeypatch):
    """The core behavior Gal confirmed via AskUserQuestion: a disk-full
    condition partway through one file must stop the WHOLE queue (not
    just this file, unlike every other per-file error/US-57), leaving
    whatever else was queued untouched and visibly paused until Resume is
    clicked."""
    view, search_service = _view_and_search_service

    # Fails once, on the 20th record inserted across the whole run (chunk
    # boundaries don't matter here since the counter is cumulative) --
    # deterministic and immediate, no need for a huge fixture file or a
    # race against a UI click the way the Cancel tests need.
    monkeypatch.setattr(LogStore, "_insert_row", _make_insert_row_that_fails_on_the_nth_call(20))

    file_a = _write_many_line_log(tmp_path, "a.log", n_lines=100)
    file_b = _write_many_line_log(tmp_path, "b.log", n_lines=5)

    view.ingest_paths([file_a, file_b])

    qtbot.waitUntil(lambda: not view.resume_button.isHidden(), timeout=_WAIT_TIMEOUT_MS)

    assert view._current_worker is None
    assert view._disk_full_paused is True
    assert view.progress_row.isHidden()
    assert not view.status_label.isHidden()
    assert "disk is full" in view.status_label.text().lower()
    assert "a.log" in view.status_label.text()
    # file_a was already popped off the queue by _start_next() before it
    # ran (see that method's own `path = self._queue.pop(0)`) -- only
    # file_b, queued behind it, should still be waiting.
    assert view._queue == [file_b]


def test_ingest_paths_does_not_auto_start_while_disk_full_paused(_view_and_search_service, qtbot, tmp_path, monkeypatch):
    """Gal's own explicit concern (see _disk_full_paused's docstring in
    add_logs_view.py): dropping in even one more file while paused must
    NOT silently un-pause the queue -- it should just join the queue and
    wait for an explicit Resume click."""
    view, search_service = _view_and_search_service

    monkeypatch.setattr(LogStore, "_insert_row", _make_insert_row_that_fails_on_the_nth_call(5))

    file_a = _write_many_line_log(tmp_path, "a.log", n_lines=50)
    view.ingest_paths([file_a])
    qtbot.waitUntil(lambda: not view.resume_button.isHidden(), timeout=_WAIT_TIMEOUT_MS)
    assert view._disk_full_paused is True

    file_c = _write_many_line_log(tmp_path, "c.log", n_lines=5)
    view.ingest_paths([file_c])

    # Give the event loop a moment to prove nothing starts -- there is no
    # "started" signal to waitUntil() on here, so this asserts the
    # (unchanged, still-paused) state directly instead.
    qtbot.wait(200)

    assert view._current_worker is None
    assert view.progress_row.isHidden()
    assert view._disk_full_paused is True
    assert view._queue == [file_c]


def test_clicking_resume_continues_the_queue_and_hides_the_pause_ui(_view_and_search_service, qtbot, tmp_path, monkeypatch):
    """Once Gal has actually freed disk space and clicks Resume, the
    queue must pick back up exactly where it left off -- the file(s)
    still queued behind the one that failed should import normally, and
    the pause UI (status message + Resume button) should clear."""
    view, search_service = _view_and_search_service

    # Raises exactly once (the 15th _insert_row call ever) then behaves
    # completely normally forever after -- modeling "space was freed
    # before the next attempt", same as Gal's own real incident once he
    # noticed and cleared space.
    monkeypatch.setattr(LogStore, "_insert_row", _make_insert_row_that_fails_on_the_nth_call(15))

    file_a = _write_many_line_log(tmp_path, "a.log", n_lines=50)
    file_b = _write_many_line_log(tmp_path, "b.log", n_lines=5)
    view.ingest_paths([file_a, file_b])

    qtbot.waitUntil(lambda: not view.resume_button.isHidden(), timeout=_WAIT_TIMEOUT_MS)
    assert view._queue == [file_b]

    qtbot.mouseClick(view.resume_button, _left_button())

    assert view._disk_full_paused is False
    assert view.resume_button.isHidden()
    assert view.status_label.isHidden()

    qtbot.waitUntil(lambda: view.progress_row.isHidden() and view._current_worker is None, timeout=_WAIT_TIMEOUT_MS)

    assert view._queue == [], "file_b (queued behind the failed file_a) must have been picked up and finished"
    assert search_service.count() >= 5, "file_b's own records must have made it into the real db after resuming"
    # _finish_file() never touches status_label on a clean, non-cancelled
    # finish -- it should still be exactly as _on_resume_clicked() left it.
    assert view.status_label.isHidden()
