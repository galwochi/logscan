"""Background-thread runner for `LogStore.enforce_retention()` (2026-09-08).

Real motivation: `enforce_retention()` -- this project's own "hard,
non-configurable" (US-01) 30-day-age / 5GB-free-disk retention policy --
was fully implemented, tested, and exported, but had ZERO callers
anywhere in the running application (confirmed by grepping the whole
source tree). A real ~5-hour continuous import on Gal's machine
(`HDFS_v1.zip`, 16994.94s) ran the disk all the way to a genuine
`DiskFullError` as a direct result: nothing was ever freeing space along
the way. See claude/2026-09-08-enforce-retention-never-called-disk-full-
notes.md for the full incident writeup.

Gal's explicit choice when asked which fix to ship ("13 gb disk space,
both"): retention now runs from TWO places.

1. Opportunistically, DURING active ingest -- see `LogStore.
   _maybe_enforce_retention_opportunistically()` (store.py), called from
   `insert_many()`'s existing per-chunk checkpoints. Catches exactly the
   failure mode that bit Gal: one very long streamed import that would
   otherwise run for hours with nobody checking free space at all.
2. Periodically, independent of whether anything is actively importing
   -- THIS worker, spawned on a recurring `QTimer` from `MainWindow` (see
   that module's own comment for the interval and reasoning). Catches the
   30-day age cutoff (which has nothing to do with active ingest) and
   disk pressure building up from sources OTHER than LogScan's own
   imports (the user's OS, other applications) while the app is simply
   sitting open with nothing being ingested at all -- the opportunistic
   check above would never fire in that case since it only ever runs
   from inside `insert_many()`'s own loop.

Own SQLite connection (same pattern as every other worker in this
project -- AlertsEvaluateWorker, DashboardRebuildWorker, RankedIssuesWorker,
StartupDetectionWorker): SQLite connections are thread-affine
(`sqlite3.connect()`'s default `check_same_thread=True`), so this can't
reuse MainWindow's own `search_service`, which belongs to the UI thread.

`check_wal_bloat=False`: same reasoning as `AlertsEvaluateWorker`'s own
2026-08-24 comment -- this is an ephemeral, opened-and-closed-every-tick
connection (not a long-lived one), so it isn't the right place to
re-check "was the WAL already bloated from a PRIOR session" (that's
`MainWindow.__init__`'s own long-lived `search_service` connection's
job, and the long-lived ingest connection's). A periodic retention tick
re-checking that on top of those two would buy nothing while genuinely
risking the same checkpoint-vs-checkpoint contention `connect()`'s own
`check_wal_bloat` docstring already documents in detail."""

from __future__ import annotations

import time

from PySide6.QtCore import QThread, Signal

from logscan_desktop_app._vendored_storage.store import LogStore, RetentionResult
from logscan_desktop_app.app_logging import get_logger

logger = get_logger(__name__)


class RetentionWorker(QThread):
    """Runs ONE `LogStore.enforce_retention()` pass on a background thread."""

    finished_ok = Signal(object)  # RetentionResult
    error = Signal(str)           # str(exception) -- anything unexpected

    def __init__(self, db_path: str, parent=None) -> None:
        super().__init__(parent)
        self._db_path = db_path

    def run(self) -> None:  # noqa: D102 -- QThread override
        started = time.perf_counter()
        store = None
        try:
            store = LogStore(self._db_path, check_wal_bloat=False)
            result: RetentionResult = store.enforce_retention(time.time())
        except Exception as exc:
            logger.exception("RetentionWorker: background enforce_retention() failed")
            self.error.emit(str(exc))
            return
        finally:
            if store is not None:
                store.close()
        elapsed = time.perf_counter() - started
        if result.total_deleted:
            logger.warning(
                "RetentionWorker: enforce_retention() deleted %d row(s) (%d by age, %d by disk "
                "pressure) in %.3fs (background thread, remaining=%d, free_bytes_after=%s)",
                result.total_deleted,
                result.deleted_by_age,
                result.deleted_by_disk_pressure,
                elapsed,
                result.remaining,
                result.free_bytes_after,
            )
        else:
            logger.info(
                "RetentionWorker: enforce_retention() found nothing to delete (%.3fs, background thread)",
                elapsed,
            )
        self.finished_ok.emit(result)
