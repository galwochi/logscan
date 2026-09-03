"""Background-thread runner for Log Explorer's search() calls (v4.9.10,
2026-08-15).

Root-caused via v4.9.8's own diagnostic logging: a broad filtered query
(Gal's `error or skybox`, matching 446K+ of his ~6M-record database) took
5.6-12+ seconds, entirely on the UI thread -- long enough for Windows to
mark the window "(Not Responding)". This mirrors StoreWorker's/
StartupDetectionWorker's already-proven "own SQLite connection, safe
under WAL mode" pattern: this worker cannot reuse ExplorerView's existing
`search_service` (it belongs to the UI thread), so it opens its own,
connected to the same on-disk db_path, entirely within `run()`.

Through v4.9.115, ExplorerView consumed this worker's result via a
nested `QEventLoop` that blocked the caller until a result was ready --
kept the window responsive (repaints, accepts input) while it waited,
but the calling method itself, and every caller of it, still didn't
return until the search actually finished.

v4.9.116 (2026-08-31, US-73 part 1, per Gal: "we just need to make the
UI responsive anytime with no relation to backend actions"): ExplorerView
now consumes this worker the same way add_logs_view.py's IngestWorker
always has -- a genuine queued/async callback. `explorer_view.py`'s
`_start_search()` connects `finished_ok`/`query_error`/`error` to
handlers that finish the search whenever this thread actually gets
there, and returns immediately after `worker.start()`. Nothing about
this worker itself changed -- it still just runs one `search()` call on
its own connection and emits one of three signals -- only how the caller
waits on it did."""

from __future__ import annotations

from PySide6.QtCore import QThread, Signal

from logscan_desktop_app.app_logging import get_logger
from logscan_desktop_app.search_service import QueryError, SearchService

logger = get_logger(__name__)


class SearchWorker(QThread):
    """Runs ONE SearchService.search(**params) call on a background
    thread. `params` is the exact kwargs dict search() accepts
    (query_text/severities/sources/tags/since/until)."""

    finished_ok = Signal(object)  # SearchResult
    query_error = Signal(str)     # str(QueryError) -- invalid query syntax
    error = Signal(str)           # str(exception) -- anything else unexpected

    def __init__(self, db_path: str, params: dict, parent=None) -> None:
        super().__init__(parent)
        self._db_path = db_path
        self._params = params

    def run(self) -> None:  # noqa: D102 -- QThread override
        search_service = None
        try:
            # check_wal_bloat=False (2026-08-24): see schema.connect()'s
            # own docstring for the full writeup -- this is a pure-read,
            # opened-and-closed-every-search connection, and proactively
            # checkpointing a possibly-bloated WAL here was real,
            # evidenced contention against add_records()'s own concurrent
            # checkpoint, not this call's job.
            search_service = SearchService(db_path=self._db_path, check_wal_bloat=False)
            result = search_service.search(**self._params)
        except QueryError as exc:
            self.query_error.emit(str(exc))
            return
        except Exception as exc:
            logger.exception("SearchWorker: background search failed")
            self.error.emit(str(exc))
            return
        finally:
            if search_service is not None:
                search_service.close()
        self.finished_ok.emit(result)
