"""Background-thread runner for ingest_file() (AC per Gal 2026-08-12: a
50MB file was leaving the whole app "Not Responding" for several minutes,
plus "need ... option for canceling the logs upload ... to keep working
after the add logs is stuck").

Root cause (see ingest_pipeline.py's module docstring for the
performance side): AddLogsView.ingest_paths() used to call ingest_file()
directly on the Qt main/UI thread. Every Qt UI -- including this one --
is single-threaded: while ingest_file() is running, the event loop that
repaints the window and responds to clicks isn't running either, so the
whole app appears frozen (Windows literally labels the window "Not
Responding") for as long as ingestion takes. There was also no way to
stop it once started.

IngestWorker moves ingest_file() onto a QThread so the UI thread stays
free to repaint and respond to clicks throughout -- including to a
Cancel button. Cancellation is cooperative (Qt threads can't be killed
outright without risking corrupted state): clicking Cancel just flips a
flag this worker's thread checks every ~2000 lines (see
ingest_pipeline._PROGRESS_EVERY), so it stops within a fraction of a
second, never mid-way through a partial write to shared state.
"""

from __future__ import annotations

import os
import time
from typing import Optional

from PySide6.QtCore import QThread, Signal

from logscan_desktop_app.app_logging import get_logger
from logscan_desktop_app.ingest_pipeline import IngestResult, ingest_file

logger = get_logger(__name__)


class IngestWorker(QThread):
    """Runs ingest_file(path) on a background thread for exactly one file.
    One instance is used per file so a fresh, unambiguous cancel flag and
    signal set exists for whichever file is currently in flight.

    US-40 (2026-08-19, the large-file/conn.log streaming-ingestion fix):
    `search_service_db_path`, if given, switches this worker into MERGED
    parse-AND-store mode -- see __init__'s own comment and _run_streaming()
    below for the full design. This replaced the old two-phase
    architecture (this worker parses the WHOLE file into one in-memory
    IngestResult, hands it to AddLogsView, which THEN starts a completely
    separate StoreWorker to store the WHOLE thing) for every real,
    on-disk database. Real evidence this was necessary: Gal's own
    conn.log (2.7GB, 22,694,356 records) took 4144.41s just to reach the
    point of returning a result under the OLD code, and a real, empirical
    tracemalloc measurement (see ingest_pipeline.py's own US-40 comment)
    showed the old two-list-at-once design would peak at roughly 16GB of
    Python object memory for a file this size -- almost certainly why the
    whole app, not just this one import, slowed to a crawl."""

    # stage: "reading"/"parsing" (non-streaming/":memory:" mode) or
    # "processing" (streaming mode, see ingest_pipeline.ingest_file's own
    # docstring for why reading/parsing/storing collapse into one stage
    # once they're interleaved rather than three sequential passes);
    # count: items processed so far in that stage.
    progress = Signal(str, int)
    finished_ok = Signal(object)  # IngestResult (never cancelled/errored)
    # path, stored_count -- US-40: stored_count is how many records were
    # already durably stored (via on_chunk) before the cancellation, 0 in
    # non-streaming/":memory:" mode (matching the exact prior "no records
    # were added" semantics -- see ingest_pipeline.py's IngestResult
    # docstring for why streaming mode's cancel behavior genuinely differs,
    # not just a renamed field).
    cancelled = Signal(str, int)
    # path, message -- added 2026-08-19. See run()'s try/except below for
    # why this exists: a real, confirmed bug (Gal caught an uncaught
    # "OSError: [Errno 22] Invalid argument" live in PyCharm's debugger,
    # and it matched a queued import that silently never finished in his
    # own logscan.log) showed ingest_file()'s "never raises" promise
    # (ingest_pipeline.py's own docstring) had one real gap: an archive
    # member's freshly-extracted temp file failing to open. That specific
    # gap is now closed at its source (see watcher.py's add_source()/
    # _check_and_read() OSError handling, same date), but this signal is
    # the outer safety net for anything else that might still slip through
    # in the future -- without it, ANY uncaught exception here kills this
    # QThread with neither finished_ok nor cancelled ever firing, which
    # leaves AddLogsView's self._current_worker permanently non-None and
    # silently stalls the entire import queue behind it (confirmed by
    # reading add_logs_view.py's _start_next()/ingest_paths() guard logic:
    # nothing after the stuck file ever starts until the app is
    # restarted). See add_logs_view.py's _on_worker_error() for the other
    # half of this fix. US-40: this same safety net now also covers a
    # storage failure inside the new merged streaming mode -- ingest_file()
    # does not catch exceptions raised by a caller-supplied `on_chunk`
    # (see that function's own docstring), so a chunk-store failure
    # propagates straight out to this same except block, exactly like any
    # other unexpected ingest failure.
    error = Signal(str, str)

    def __init__(self, path: str, parent=None, search_service_db_path: Optional[str] = None) -> None:
        super().__init__(parent)
        self._path = path
        self._cancel_requested = False
        # US-40: None (default) preserves the exact prior parse-only
        # behavior -- used whenever there's no search_service at all, or
        # its db_path is ":memory:" (test-only; see add_logs_view.py's
        # _store_records_sync() docstring for why storing to ":memory:"
        # MUST stay on the UI thread, never a background one). Given a
        # real path, run() opens its OWN fresh SearchService connection on
        # THIS thread and stores each chunk as it's produced, instead of
        # returning a fully-populated IngestResult for AddLogsView to hand
        # to a separate StoreWorker afterward -- same "open its own
        # connection on this thread" pattern store_worker.StoreWorker
        # already proved safe (WAL mode + a strictly serial one-writer-at-
        # a-time queue), just now doing so DURING parsing instead of
        # after it fully finishes.
        self._search_service_db_path = search_service_db_path

    @property
    def path(self) -> str:
        return self._path

    def request_cancel(self) -> None:
        """Thread-safe: this just flips a bool the worker thread polls --
        safe to call from the UI thread while the worker is running."""
        self._cancel_requested = True

    def run(self) -> None:  # noqa: D102 -- QThread override, no docstring needed
        try:
            size_bytes = os.path.getsize(self._path)
        except OSError:
            size_bytes = -1
        logger.info("Ingest starting: %s (%s bytes)", self._path, size_bytes)
        started = time.perf_counter()

        try:
            if self._search_service_db_path is not None:
                result: IngestResult = self._run_streaming()
            else:
                result = ingest_file(
                    self._path,
                    on_progress=lambda stage, count: self.progress.emit(stage, count),
                    should_cancel=lambda: self._cancel_requested,
                )
        except Exception as exc:  # noqa: BLE001 -- deliberate outer safety net, see error Signal's comment
            # Added 2026-08-19. ingest_file() is documented to "never
            # raise" (ingest_pipeline.py's own docstring), and one real gap
            # in that promise was just closed at its source (see
            # watcher.py's OSError handling, same date) -- but this thread
            # dying silently on ANY future uncaught exception would be a
            # much worse failure than a single file not importing: it
            # leaves the whole queue stuck with no error shown (see the
            # error Signal's comment above for the full chain). Catching
            # broadly here, once, at the outermost boundary of this
            # background thread, is what actually guarantees that promise
            # instead of just hoping every call site downstream keeps it.
            elapsed = time.perf_counter() - started
            logger.error(
                "Ingest failed with an unexpected error: %s after %.2fs (%s: %s)",
                self._path,
                elapsed,
                type(exc).__name__,
                exc,
            )
            self.error.emit(self._path, f"{type(exc).__name__}: {exc}")
            return
        elapsed = time.perf_counter() - started

        if result.cancelled:
            logger.warning(
                "Ingest cancelled: %s after %.2fs (%d record(s) already stored, kept)",
                self._path,
                elapsed,
                result.total_count,
            )
            self.cancelled.emit(self._path, result.total_count)
        else:
            logger.info(
                "Ingest finished: %s -- %d records in %.2fs (%d warnings)",
                self._path,
                result.total_count,
                elapsed,
                len(result.warnings),
            )
            self.finished_ok.emit(result)

    def _run_streaming(self) -> IngestResult:
        """US-40: the merged parse-AND-store path, only ever reached when
        `_search_service_db_path` was given a real (non-":memory:") path.
        Opens its own SearchService connection on THIS background thread,
        used and closed entirely within this method -- never shared with
        the UI thread's own connection (same reasoning as StoreWorker's
        own, already-proven "fresh connection per background thread"
        pattern; see store_worker.py's module docstring)."""
        from logscan_desktop_app.search_service import SearchService

        service = SearchService(db_path=self._search_service_db_path)
        try:
            def _on_chunk(chunk) -> None:
                service.add_records(chunk)

            result = ingest_file(
                self._path,
                on_progress=lambda stage, count: self.progress.emit(stage, count),
                should_cancel=lambda: self._cancel_requested,
                on_chunk=_on_chunk,
            )
            if not result.cancelled and not result.error:
                # US-40 counterpart to ingest_file()'s own inline
                # reference_file tagging (non-streaming path) -- see
                # IngestResult's own docstring for why streaming mode has
                # to report sources back instead of tagging inline.
                for source in result.reference_file_sources:
                    service.retag_source_as_reference_file(source)
            return result
        finally:
            service.close()
