"""Background-thread runner for Alert Center's LIVE `AlertService.
evaluate()` pass (v4.9.21, 2026-08-17). See `dashboard_rebuild_worker.py`'s
module docstring for the full context of this whole round of fixes (Gal:
"the long time waiting for db savings to finish till the UI return to be
responsive").

`AlertsView._rebuild()`'s real-data branch calls `AlertService.
evaluate()` synchronously every time `IngestedStore.resultsChanged`
fires -- re-reading and re-clustering records the same size-proportional
way `DetectionService.ranked_issues()`/`.active_alerts()` do (see
alert_rules.py). `StartupDetectionWorker` already backgrounds this exact
call for the FIRST evaluation, at startup; this worker backgrounds it for
every LATER live rebuild too.

`evaluate()` both computes AND persists (commits) before returning, and
returns the list of alerts newly created by this pass -- `AlertsView.
_rebuild()` uses that list to fire OS notifications (`notify_alert()`)
for conditions that just became true. That's a Qt/GUI-facing side effect
(shows a system tray message, needs a QWidget parent) and MUST stay on
the calling/main thread, not run here inside `run()` -- this worker only
computes and persists; it hands the newly-created list back so the caller
can notify from the main thread, exactly like the caller already did with
the old synchronous `evaluate()` call.

Own SQLite connection (same pattern as every other worker here) -- cannot
reuse AlertsView's existing `alert_service`/`search_service`, both of
which belong to the UI thread.

Through v4.9.115, `AlertsView` consumed this worker via a nested
`QEventLoop` that blocked `_rebuild()` (by way of the old
`_fetch_live_evaluation()`) until a result was ready -- kept the window
responsive (repaints, accepts input) while it waited, but `_rebuild()`
itself, and every caller of it, still didn't return until the evaluate()
pass actually finished.

v4.9.116 (2026-09-01, US-73 part 2, per Gal: "we just need to make the UI
responsive anytime with no relation to backend actions"): `AlertsView` now
consumes this worker the same genuinely-async way `explorer_view.py`'s
`_start_search()` consumes `SearchWorker` -- `_start_evaluate()` connects
`finished_ok`/`error` to handlers that call `_finish_evaluate()` whenever
this thread actually gets there, and returns immediately after
`worker.start()`. Nothing about this worker itself changed -- it still
just runs one evaluate() pass on its own connection and emits one of two
signals -- only how the caller waits on it did."""

from __future__ import annotations

import time
from typing import List, NamedTuple

from PySide6.QtCore import QThread, Signal

from logscan_desktop_app.alert_service import Alert, AlertService
from logscan_desktop_app.app_logging import get_logger
from logscan_desktop_app.detection_service import DetectionService
from logscan_desktop_app.search_service import SearchService

logger = get_logger(__name__)


class AlertsEvaluateResult(NamedTuple):
    newly_created: List[Alert]
    active: List[Alert]
    history: List[Alert]


class AlertsEvaluateWorker(QThread):
    """Runs ONE `AlertService.evaluate()` pass (plus the two read-backs
    `AlertsView` needs afterward) on a background thread."""

    finished_ok = Signal(object)  # AlertsEvaluateResult
    error = Signal(str)           # str(exception) -- anything unexpected

    def __init__(self, db_path: str, parent=None) -> None:
        super().__init__(parent)
        self._db_path = db_path

    def run(self) -> None:  # noqa: D102 -- QThread override
        started = time.perf_counter()
        search_service = None
        try:
            # check_wal_bloat=False added 2026-08-24 (US-40 part 4) --
            # same fix, same reasoning, same live evidence as
            # dashboard_rebuild_worker.py's and alert_action_worker.py's
            # own 2026-08-24 comments: this worker opens a brand-new
            # connection every time Alert Center is shown/refreshed,
            # exactly the ephemeral-per-UI-action shape that produced a
            # real, evidenced WAL-checkpoint collision with add_records()'s
            # own post-insert checkpoint in Gal's live logscan.log.
            search_service = SearchService(db_path=self._db_path, check_wal_bloat=False)
            detection_service = DetectionService(search_service)
            alert_service = AlertService(search_service, detection_service)
            newly_created = alert_service.evaluate()
            result = AlertsEvaluateResult(
                newly_created=newly_created,
                active=alert_service.list_active_alerts(),
                history=alert_service.list_alert_history(),
            )
        except Exception as exc:
            logger.exception("AlertsEvaluateWorker: background evaluate() failed")
            self.error.emit(str(exc))
            return
        finally:
            if search_service is not None:
                search_service.close()
        elapsed = time.perf_counter() - started
        logger.info("AlertsEvaluateWorker: computed evaluate() in %.3fs (background thread)", elapsed)
        self.finished_ok.emit(result)
