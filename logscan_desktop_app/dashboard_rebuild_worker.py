"""Background-thread runner for Overview Dashboard's LIVE rebuild reads
(v4.9.21, 2026-08-17).

Gal, after uploading a fresh real logscan.log: "we need to find a
solution for the long time waiting for db savings to finish till the UI
return to be responsive. Its really makes the work harder with the app"
-- followed, mid-investigation, by a direct pointer at the worst offender:
"the rebuiled of the dsshboard_view takes a lot of time". His log backs
that up exactly: `Dashboard: rebuilt in %.3fs` entries as high as
21.509s, once per ingested file across a 21-file batch import, all on
`[MainThread]`.

`DashboardView._rebuild()`'s real-data branch calls FIVE synchronous
reads every time it runs: `DetectionService.ranked_issues()`,
`.active_alerts()`, `SearchService.top_sources()`, and
`.timestamps_for_volume()` twice (once unfiltered, once ERROR/FATAL-only).
`startup_detection_worker.py`'s `StartupDetectionWorker` already proved
this exact bundle (plus US-16's alert evaluation, which Dashboard itself
doesn't need) is safe to run together on one background thread, once, at
startup -- this worker is that same bundle, re-run on EVERY live rebuild
instead of only the first one. Deliberately reuses
`DashboardStartupResult`'s shape (imported from startup_detection_worker,
not redefined) so `DashboardView._rebuild()`'s existing
`initial_top_sources`/`initial_volume`/`initial_error_volume`-consuming
code and this worker's live results can be handled identically by the
view.

Same "own SQLite connection, safe under WAL mode" pattern as every other
worker in this project: cannot reuse DashboardView's existing
`search_service`/`detection_service` (both belong to the UI thread), so
this opens its own of each, entirely within `run()`.

Deliberately NOT reusing/extending `StartupDetectionWorker` itself (as
opposed to just its result shape) -- that class also runs US-16's
`AlertService.evaluate()` and fires OS notifications for newly-created
alerts, which belongs to Alert Center's own rebuild (see
`alerts_evaluate_worker.py`), not Dashboard's. Keeping Dashboard's worker
scoped to exactly what DashboardView itself needs keeps each view
self-contained, matching this project's existing decoupled-view
architecture (Explorer/Issues/Alerts/Dashboard each own their own
rebuild, none of them reach into another's data)."""

from __future__ import annotations

import time
from typing import NamedTuple

from PySide6.QtCore import QThread, Signal

from logscan_desktop_app._vendored_anomaly import SpikeEvent
from logscan_desktop_app._vendored_ranking import IssueScore
from logscan_desktop_app._vendored_storage.schema import ensure_timestamp_index
from logscan_desktop_app.app_logging import get_logger
from logscan_desktop_app.detection_service import DetectionService
from logscan_desktop_app.search_service import SearchService
from logscan_desktop_app.startup_detection_worker import DashboardStartupResult

logger = get_logger(__name__)


class DashboardRebuildResult(NamedTuple):
    """Everything `DashboardView._rebuild()`'s real-data branch needs,
    computed together on one background thread pass."""

    ranked: object       # (List[IssueScore], bool) -- ranked_issues() shape
    alerts: object        # (List[SpikeEvent], bool) -- active_alerts() shape
    dashboard: DashboardStartupResult


class DashboardRebuildWorker(QThread):
    """Computes `ranked_issues()`, `active_alerts()`, `top_sources()`, and
    `timestamps_for_volume()` (x2) once, on a background thread, using a
    fresh SearchService/DetectionService opened on THIS thread."""

    finished_ok = Signal(object)  # DashboardRebuildResult
    error = Signal(str)           # str(exception) -- computing failed outright

    def __init__(self, db_path: str, parent=None) -> None:
        super().__init__(parent)
        self._db_path = db_path

    def run(self) -> None:  # noqa: D102 -- QThread override
        started = time.perf_counter()
        search_service = None
        try:
            search_service = SearchService(db_path=self._db_path)
            # Cheap no-op after the very first build (see that function's
            # own docstring) -- kept here too since this worker, like
            # StartupDetectionWorker, is a background thread that reads by
            # timestamp (timestamps_for_volume()'s ORDER BY ingested_at
            # doesn't need it, but a future caller relying on this index
            # existing shouldn't have to remember which worker builds it).
            ensure_timestamp_index(search_service.store.connection)
            detection_service = DetectionService(search_service)
            ranked_result = detection_service.ranked_issues()
            alerts_result = detection_service.active_alerts()
            dashboard_result = DashboardStartupResult(
                top_sources=search_service.top_sources(),
                volume=search_service.timestamps_for_volume(),
                error_volume=search_service.timestamps_for_volume(severities=("ERROR", "FATAL")),
            )
        except Exception as exc:
            logger.exception("DashboardRebuildWorker: background computation failed")
            self.error.emit(str(exc))
            return
        finally:
            if search_service is not None:
                search_service.close()

        elapsed = time.perf_counter() - started
        logger.info(
            "DashboardRebuildWorker: computed ranked_issues()+active_alerts()+dashboard "
            "aggregates in %.3fs (background thread)",
            elapsed,
        )
        self.finished_ok.emit(DashboardRebuildResult(ranked=ranked_result, alerts=alerts_result, dashboard=dashboard_result))
