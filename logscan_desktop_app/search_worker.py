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

Unlike those two workers, ExplorerView does NOT consume this worker's
result via a queued/async callback -- see explorer_view.py's
`_run_search_uninstrumented()` for why: it runs a nested `QEventLoop`
that blocks the CALLER (keeping `_run_search()`'s existing synchronous
return-after-results contract every existing test already depends on)
while still processing Qt's event loop underneath, so the window stays
responsive (repaints, accepts input) for the search's whole duration
instead of freezing. The nested loop is what actually fixes the
"(Not Responding)" symptom; this worker is just what it's waiting on."""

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
            search_service = SearchService(db_path=self._db_path)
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
