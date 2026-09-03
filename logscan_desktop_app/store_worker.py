"""Background-thread runner for SearchService.add_records() (AC per Gal,
2026-08-12, fourth round of the same underlying class of bug: "UI still
laggy while importing several logs files").

Context: v4.4 fixed the single-worst-case freeze by making
`LogStore.insert_many()` commit exactly ONCE per file instead of once per
5,000-record chunk, and v4.6 added a `should_cancel` escape hatch since
that one commit could still take minutes for a very large file. Both of
those were real, correct fixes -- but they still ran that one commit
*synchronously on the UI thread*, pumped via `QApplication.processEvents()`
calls at progress checkpoints. That pumping keeps repaints/clicks flowing
DURING the insert loop, but the actual disk flush (the commit() call
itself, after the loop) is a single, atomic, un-pumpable syscall -- there
is no "checkpoint" inside an fsync to pump the event loop from.

Gal's real `logscan.log` from a batch import of ~30 mixed files (2026-08-12,
after restarting into a confirmed v4.4.0 build) showed exactly this:
individual per-file commits ranging from under a second up to ~27 seconds
each (his disk is roughly an order of magnitude slower than this project's
own dev sandbox -- see search_service.add_records()'s own docstring and
the README's "Found it for real this time" section for the numbers behind
that). No single file was catastrophic, but ~10 of the ~30 files in that
one batch each paid a multi-second UI-thread stall with genuinely nothing
that could be done about it from inside the same synchronous call --
back-to-back across a real folder-import that reads as "still laggy",
which is exactly what Gal reported.

StoreWorker moves the store step onto its own QThread, mirroring
ingest_worker.IngestWorker (see that module's docstring for the same
reasoning applied to parsing) -- once storing runs on a background thread,
its commit() blocking THAT thread no longer blocks repaints or clicks on
the UI thread at all, eliminating the stall instead of just explaining it.

The one wrinkle IngestWorker didn't have: SQLite connections are
thread-affine (`sqlite3.connect()`'s default `check_same_thread=True`), so
this worker can't reuse AddLogsView's existing `search_service` -- that
connection belongs to the UI thread. Instead each StoreWorker opens its
OWN SearchService/LogStore connection to the same `db_path`, used and
closed entirely within `run()` on the worker thread. This is safe because:

- WAL mode (`_vendored_storage/schema.py`'s `connect()`) means this
  writer connection and the UI thread's read-only connection don't block
  each other, and a commit on one becomes visible to reads on the other
  as soon as it happens -- Log Explorer's next search sees the new
  records without any extra plumbing.
- Only one StoreWorker ever runs at a time -- AddLogsView's queue is
  strictly serial (see ingest_paths()/_start_next()/_start_storing()), so
  there is never more than one writer connection open at once, which
  would otherwise risk SQLITE_BUSY contention.

Deliberately NOT used when `db_path == ":memory:"` -- see
add_logs_view.py's `_store_records_sync()` docstring for why (in short:
a fresh connection to ":memory:" on another thread is a totally separate,
empty database, which would silently lose every record "stored" through
it -- this only ever happens in this project's own test suite, never in
production, since `search_service.default_db_path()` always returns a
real file)."""

from __future__ import annotations

import time
from typing import List

from PySide6.QtCore import QThread, Signal

from logscan_desktop_app.app_logging import get_logger
from logscan_desktop_app.search_service import SearchService

logger = get_logger(__name__)

# How often (in records) a StoreWorker reports progress back to the UI
# thread during one add_records() call. Purely a UI-update cadence now
# (unlike the old UI-thread chunking this project used to have before
# v4.4) -- see search_service.SearchService.add_records()'s docstring and
# LogStore.insert_many()'s docstring for why this number does NOT affect
# commit/fsync frequency (still exactly one commit for the whole file,
# regardless of this value).
_STORE_PROGRESS_EVERY = 250


class StoreWorker(QThread):
    """Stores one already-parsed file's records via a fresh SearchService
    connection opened on this worker thread. One instance per file, same
    convention as IngestWorker."""

    # (stored_so_far, total) -- fired every _STORE_PROGRESS_EVERY records.
    progress = Signal(int, int)
    # (stored_count, was_cancelled) -- always fired exactly once on a
    # normal (possibly cancelled) completion; `error` fires instead if
    # add_records() itself raised.
    finished_ok = Signal(int, bool)
    error = Signal(str)  # str(exception) -- storing failed outright

    def __init__(self, db_path: str, filename: str, records: List, parent=None) -> None:
        super().__init__(parent)
        self._db_path = db_path
        self._filename = filename
        self._records = records
        self._cancel_requested = False

    def request_cancel(self) -> None:
        """Thread-safe: this just flips a bool the worker thread polls at
        every progress checkpoint -- safe to call from the UI thread while
        this worker is running (same pattern as IngestWorker.request_cancel()
        -- see that method's docstring for why a plain flag is sufficient
        here without a lock)."""
        self._cancel_requested = True

    def run(self) -> None:  # noqa: D102 -- QThread override, no docstring needed
        total = len(self._records)
        started = time.perf_counter()
        # Created HERE, on this thread, deliberately -- see this module's
        # docstring for why a connection created on the UI thread can't be
        # reused here, and why a fresh connection to the same real db_path
        # (as opposed to ":memory:") is safe to open concurrently with the
        # UI thread's own connection (WAL mode + serial single-writer
        # queue).
        service = SearchService(db_path=self._db_path)
        try:
            stored = service.add_records(
                self._records,
                on_progress=lambda n: self.progress.emit(n, total),
                progress_every=_STORE_PROGRESS_EVERY,
                should_cancel=lambda: self._cancel_requested,
            )
        except Exception as exc:
            logger.exception("failed to store records for %s", self._filename)
            self.error.emit(str(exc))
            return
        finally:
            service.close()

        elapsed = time.perf_counter() - started
        if self._cancel_requested:
            logger.info(
                "Store cancelled for %s -- %d/%d records stored in %.2fs before cancelling "
                "(kept, not rolled back)",
                self._filename,
                stored,
                total,
                elapsed,
            )
        else:
            # Bumped INFO -> WARNING 2026-08-24, per Gal: "please add to
            # app logs the total duration of every imported files with
            # name and duration time" -- see ingest_worker.py's equivalent
            # line (same date) for the full reasoning; wording kept
            # deliberately consistent between the two so both are easy to
            # find with the same grep regardless of which import path a
            # given file went through.
            logger.warning(
                "Import finished: %s -- %d records in %.2fs (background/direct store path)",
                self._filename,
                stored,
                elapsed,
            )
        self.finished_ok.emit(stored, self._cancel_requested)
