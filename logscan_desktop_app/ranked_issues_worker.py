"""Background-thread runner for Issues view's LIVE `ranked_issues()` call
(v4.9.21, 2026-08-17). See `dashboard_rebuild_worker.py`'s module
docstring for the full context of this whole round of fixes (Gal: "the
long time waiting for db savings to finish till the UI return to be
responsive").

`IssuesView._rebuild()`'s real-data branch calls `DetectionService.
ranked_issues()` synchronously every time `IngestedStore.resultsChanged`
fires -- the exact same clustering/ranking work `StartupDetectionWorker`
already proved worth backgrounding for the ONE-TIME startup read; this is
that same call, backgrounded for every LATER live rebuild too. Own
SQLite connection (same pattern as every other worker here) -- cannot
reuse IssuesView's existing `detection_service`/`search_service`, both of
which belong to the UI thread."""

from __future__ import annotations

import time

from PySide6.QtCore import QThread, Signal

from logscan_desktop_app.app_logging import get_logger
from logscan_desktop_app.detection_service import DetectionService
from logscan_desktop_app.search_service import SearchService

logger = get_logger(__name__)


class RankedIssuesWorker(QThread):
    """Runs ONE `DetectionService.ranked_issues()` call on a background
    thread."""

    finished_ok = Signal(object)  # (List[IssueScore], bool)
    error = Signal(str)           # str(exception) -- anything unexpected

    def __init__(self, db_path: str, parent=None) -> None:
        super().__init__(parent)
        self._db_path = db_path

    def run(self) -> None:  # noqa: D102 -- QThread override
        started = time.perf_counter()
        search_service = None
        try:
            # check_wal_bloat=False (2026-08-24): see schema.connect()'s
            # own docstring -- pure-read, opened-and-closed-every-call
            # connection; not this call's job to checkpoint the WAL.
            search_service = SearchService(db_path=self._db_path, check_wal_bloat=False)
            detection_service = DetectionService(search_service)
            ranked_result = detection_service.ranked_issues()
        except Exception as exc:
            logger.exception("RankedIssuesWorker: background computation failed")
            self.error.emit(str(exc))
            return
        finally:
            if search_service is not None:
                search_service.close()
        elapsed = time.perf_counter() - started
        logger.info("RankedIssuesWorker: computed ranked_issues() in %.3fs (background thread)", elapsed)
        self.finished_ok.emit(ranked_result)
