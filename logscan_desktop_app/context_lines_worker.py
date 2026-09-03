"""Background-thread runner for Log Explorer's context_lines() calls
(v4.9.13, 2026-08-16).

Root-caused via a real logscan.log Gal sent for a fresh "same UI not
responding issue" report (v4.9.12, two screenshots showing the window's
title bar reading "(Not Responding)"): `SearchService.context_lines()` --
called from `_on_row_clicked()` every time a result row is clicked to
show its detail panel -- had been running fully synchronously on the UI
thread since it was first written (a previously-disclosed, deliberately
scoped-out gap: see v4.9.6's "Deliberately NOT covered by this fix" note
and v4.9.10's SearchWorker, which only backgrounded search() itself, not
this). That gap was mostly invisible while Gal's database was small, but
his log's very last two lines --
    context_lines: 301 records in 47.175s (source=... target_line=472216)
    _on_row_clicked: full click->detail cycle took 47.496s
-- show it blocking the UI thread for a full 47.5 seconds once his
database grew past ~3.5M records (after ingesting a 1,929,517-record
setupact.log). 47.5 seconds of the Qt event loop never getting to run is
exactly what makes Windows mark a window "(Not Responding)" -- this is
almost certainly the dominant real freeze cause going forward, now that
v4.9.12's SearchWorker-crash and database-lock fixes show zero
recurrence anywhere in this same log.

This worker mirrors search_worker.py's SearchWorker exactly, for the
exact same reason: it can't reuse ExplorerView's existing
`search_service` (that connection belongs to the UI thread), so it opens
its own, connected to the same on-disk db_path, entirely within `run()`.
See explorer_view.py's `_context_lines_for()` for how this is consumed
(same nested-QEventLoop pattern as `_run_search_uninstrumented()`, same
explicit-deleteLater()-after-wait() care to avoid the v4.9.12
"SearchWorker already deleted" crash).

NOTE: the *other* half of this fix is schema.py's new
`idx_log_records_source_line` composite index -- that addresses *why*
the query itself was so slow (a single-column `source` index meant
SQLite had to scan every row for that source to test the line_number
range, then separately sort the results). Backgrounding the call here
is defense-in-depth on top of that: even an unusually large single
source file, or a machine under heavy concurrent ingest load, should
never be able to freeze the window again, whatever the query ends up
costing."""

from __future__ import annotations

from typing import Any, Dict, List

from PySide6.QtCore import QThread, Signal

from logscan_desktop_app._vendored_storage.schema import ensure_context_lines_index
from logscan_desktop_app.app_logging import get_logger
from logscan_desktop_app.search_service import SearchService

logger = get_logger(__name__)


class ContextLinesWorker(QThread):
    """Runs ONE SearchService.context_lines(source, target_line_number)
    call on a background thread."""

    finished_ok = Signal(list)  # List[Dict[str, Any]] -- context_lines()'s own return shape
    error = Signal(str)         # str(exception) -- anything unexpected

    def __init__(self, db_path: str, source: str, target_line_number: int, parent=None) -> None:
        super().__init__(parent)
        self._db_path = db_path
        self._source = source
        self._target_line_number = target_line_number

    def run(self) -> None:  # noqa: D102 -- QThread override
        search_service = None
        try:
            # check_wal_bloat=False (2026-08-24): this is a pure-read,
            # opened-and-closed-every-click connection -- proactively
            # checkpointing a possibly-bloated WAL isn't this call's job
            # (add_records()'s own post-insert checkpoint already handles
            # that during an active ingest) and doing it anyway was real,
            # evidenced contention against that SAME checkpoint. See
            # schema.connect()'s own docstring for the full writeup.
            search_service = SearchService(db_path=self._db_path, check_wal_bloat=False)
            # v4.9.14: the composite index that makes context_lines() fast
            # is built HERE -- on this background thread, lazily, only the
            # first time it's actually needed -- and deliberately NOT as
            # part of schema.connect()'s own DDL, which runs synchronously
            # on the main thread at app startup. See
            # ensure_context_lines_index()'s own docstring for the real
            # incident (v4.9.13 built it there instead, and it blocked
            # Gal's launch entirely against his real, large database).
            if self._db_path != ":memory:":
                ensure_context_lines_index(search_service.store.connection)
            records: List[Dict[str, Any]] = search_service.context_lines(self._source, self._target_line_number)
        except Exception as exc:
            logger.exception("ContextLinesWorker: background context_lines() failed")
            self.error.emit(str(exc))
            return
        finally:
            if search_service is not None:
                search_service.close()
        self.finished_ok.emit(records)
