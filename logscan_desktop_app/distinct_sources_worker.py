"""Background-thread runner for Log Explorer's `distinct_sources()` call
(v4.9.21, 2026-08-17).

Root-caused against Gal's own real log ("we need to find a solution for
the long time waiting for db savings to finish till the UI return to be
responsive"): `distinct_sources()` itself already had timing (v4.9.8) and
that same log showed it taking up to 20.283s against Gal's real, large
database -- entirely on the main/GUI thread, called from
`ExplorerView._rebuild_sources()` every single time `IngestedStore.
resultsChanged` fires (i.e. once per ingested file). `_run_search()`'s
own SQL was already moved to a background thread back in v4.9.10/
`search_worker.py` -- this call, immediately before it in `_rebuild()`,
was the one piece of Explorer's live-rebuild path still left
unbackgrounded.

Same "own SQLite connection, safe under WAL mode" pattern as
`search_worker.py`/`startup_detection_worker.py` -- this worker cannot
reuse ExplorerView's existing `search_service` (it belongs to the UI
thread), so it opens its own, connected to the same on-disk db_path,
entirely within `run()`."""

from __future__ import annotations

from typing import List

from PySide6.QtCore import QThread, Signal

from logscan_desktop_app.app_logging import get_logger
from logscan_desktop_app.search_service import SearchService

logger = get_logger(__name__)


class DistinctSourcesWorker(QThread):
    """Runs ONE `SearchService.distinct_sources()` call on a background
    thread."""

    finished_ok = Signal(object)  # List[str]
    error = Signal(str)           # str(exception) -- anything unexpected

    def __init__(self, db_path: str, parent=None) -> None:
        super().__init__(parent)
        self._db_path = db_path

    def run(self) -> None:  # noqa: D102 -- QThread override
        search_service = None
        try:
            # check_wal_bloat=False (2026-08-24): see schema.connect()'s
            # own docstring -- pure-read, opened-and-closed-every-call
            # connection; not this call's job to checkpoint the WAL.
            search_service = SearchService(db_path=self._db_path, check_wal_bloat=False)
            sources: List[str] = search_service.distinct_sources()
        except Exception as exc:
            logger.exception("DistinctSourcesWorker: background read failed")
            self.error.emit(str(exc))
            return
        finally:
            if search_service is not None:
                search_service.close()
        self.finished_ok.emit(sources)
