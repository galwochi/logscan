"""Background-thread runner for Issues'/Alert Center's expensive startup
reads (v4.9.6, 2026-08-14).

Context: v4.9.5 fixed the window never appearing at all, by deferring
ExplorerView/IssuesView/AlertsView's construction (lazy=True) until AFTER
the window is shown, via `MainWindow._finish_lazy_construction()` running
on a `QTimer.singleShot(0, ...)`. That fix worked exactly as designed --
Gal's own screenshots confirmed the window now renders, Dashboard visible
-- but it only changed WHEN the same three expensive synchronous database
reads happen (from before the window shows to right after), not WHETHER
they still run on the UI thread. Gal's follow-up screenshots showed
"(Not Responding)" a moment after the window appeared, during exactly
that deferred callback -- Issues' `ranked_issues()` and Alerts'
`active_alerts()` each still read up to `DETECTION_MAX_RECORDS` (200,000)
records and run real clustering/ranking/spike-detection over them,
synchronously, still on the main/GUI thread, still able to freeze the
whole app for as long as that takes on Gal's real ~2.8 million record
database.

This worker moves that computation itself -- not the widget construction,
which must stay on the main thread, see main_window.py's own notes on
this -- onto a background `QThread`, mirroring `store_worker.py`'s
already-proven "own connection" pattern: SQLite connections are
thread-affine, so this worker cannot reuse `MainWindow`'s existing
`search_service`/`detection_service` (both belong to the UI thread).
Instead it opens its OWN `SearchService` (and, on top of that, its own
`DetectionService`) connected to the same on-disk `db_path`, entirely
within `run()` on the worker thread. Safe for the same reason
StoreWorker's own extra connection is safe: WAL mode means this read-only
connection and the UI thread's own connection don't block each other.

Deliberately scoped to Issues + Alerts (+ Dashboard's own aggregate reads,
added for US-15 -- see below) -- NOT Explorer's own default search:
seeding Explorer's initial render would also need every filter control's
*widget* state (severity checkboxes, source selection, etc, all built as
part of `ExplorerView.__init__` itself) to already exist before a
background computation could even know what to search for, which is a
meaningfully bigger and riskier change than "call a few service methods,
get a few static results". Explorer's own initial `_run_search()`
therefore still runs synchronously when its real view is swapped in --
see main_window.py's `_finish_lazy_construction()` docstring for exactly
when that happens, and the delivery notes for this version for why this
remaining gap is being disclosed rather than papered over.

US-15 addendum (2026-08-16): Dashboard's five widgets need four more
reads beyond Issues'/Alerts' own two (`top_sources()`, and
`timestamps_for_volume()` called twice -- once unfiltered for "volume
over time", once ERROR/FATAL-only for "error rate trend"). All four are
individually cheaper than `ranked_issues()`/`active_alerts()` (plain SQL
aggregates/single-column reads, no Python-side clustering), but "cheaper"
still isn't "free" against a multi-million-row table, and this project's
whole v4.9.4-v4.9.6 saga was about exactly this kind of read silently
creeping onto the UI thread -- so they're computed HERE, on the same
background thread and the same worker run, rather than risk it. Packaged
as a third `DashboardStartupResult` result alongside the existing two.

v4.9.17 addendum (2026-08-16): this worker is also now where
`idx_log_records_timestamp` gets built (see
`_vendored_storage/schema.py`'s `ensure_timestamp_index()`) -- the
missing index root-caused against Gal's "Can't choose last hour logs or
last 24 hours logs" report. Same reasoning as everything else in this
file: a new index over an already-large table is real, proportional
work, and this is the one place that work can happen without blocking
the window.

US-16 addendum (2026-08-16): Alert Center's new rule engine
(alert_service.py) needs its FIRST `AlertService.evaluate()` run the same
way -- it re-reads and re-clusters records (Threshold/New-error-type/
Spike rules all do real, size-proportional work), and on a large existing
database, the very first evaluation after upgrading has the most work to
do (every rule fires "for real" for the first time; a resumed session has
much less to catch up on). So this worker builds its OWN `AlertService`
(same pattern as its own `SearchService`/`DetectionService` above -- a
second connection to the same on-disk `db_path`, safe under WAL mode),
calls `evaluate()` once here, and reads back the now-persisted active/
history lists -- bundled as a fourth `AlertStartupResult`. Deliberately
NOT bundling "which alerts were newly created" for OS-notification
purposes: notifying about conditions that were already true before this
launch (as opposed to something that just happened) would be noisy, not
useful -- see alerts_view.py's own docstring for where notifications
actually get fired (only from a LATER, live rebuild)."""

from __future__ import annotations

import time
from typing import List, NamedTuple, Tuple

from PySide6.QtCore import QThread, Signal

from logscan_desktop_app._vendored_anomaly import SpikeEvent
from logscan_desktop_app._vendored_ranking import IssueScore
from logscan_desktop_app._vendored_storage.schema import ensure_timestamp_index
from logscan_desktop_app.alert_service import Alert, AlertService
from logscan_desktop_app.app_logging import get_logger
from logscan_desktop_app.detection_service import DetectionService
from logscan_desktop_app.search_service import SearchService

logger = get_logger(__name__)

RankedIssuesResult = Tuple[List[IssueScore], bool]
ActiveAlertsResult = Tuple[List[SpikeEvent], bool]
TopSourcesResult = List[Tuple[str, int]]
VolumeResult = Tuple[List[str], bool]


class DashboardStartupResult(NamedTuple):
    """US-15's four extra startup reads, bundled as one object so
    `finished_ok` stays a fixed-shape signal regardless of how many
    individual pieces Dashboard ends up needing -- see this module's
    docstring."""

    top_sources: TopSourcesResult
    volume: VolumeResult
    error_volume: VolumeResult


class AlertStartupResult(NamedTuple):
    """US-16's first-ever rule evaluation, already run and persisted by
    this worker -- see this module's own "US-16 addendum" docstring."""

    active: List[Alert]
    history: List[Alert]


class StartupDetectionWorker(QThread):
    """Computes `ranked_issues()`, `active_alerts()`, US-15's Dashboard
    aggregate reads, and (US-16) the first `AlertService.evaluate()` pass,
    once, on a background thread, using a fresh SearchService/
    DetectionService/AlertService set opened on THIS thread. Only ever
    started when `SearchService.has_any_records()` is already known True
    on the UI thread (see main_window.py) -- with nothing ingested yet,
    every one of these methods returns instantly and placeholder mode
    renders on its own, so spinning up a whole thread for that case would
    be pure overhead."""

    # (ranked_issues() result, active_alerts() result, DashboardStartupResult, AlertStartupResult).
    finished_ok = Signal(object, object, object, object)
    error = Signal(str)  # str(exception) -- computing failed outright

    def __init__(self, db_path: str, parent=None) -> None:
        super().__init__(parent)
        self._db_path = db_path

    def run(self) -> None:  # noqa: D102 -- QThread override, no docstring needed
        started = time.perf_counter()
        # Fresh connection, created HERE on this thread -- see this
        # module's docstring for why the UI thread's own search_service/
        # detection_service can't be reused, and why a second connection
        # to the same real db_path is safe under WAL mode. Construction
        # itself is inside the try (not just the method calls below): an
        # unwritable/missing db_path directory raises right here in
        # SearchService.__init__(), and that must come back as the
        # `error` signal too, not an unhandled exception on this thread.
        search_service = None
        try:
            search_service = SearchService(db_path=self._db_path)
            # v4.9.17 (AC per Gal: "Can't choose last hour logs or last 24
            # hours logs"): builds idx_log_records_timestamp the same lazy,
            # off-main-thread way idx_log_records_source_line already is --
            # see ensure_timestamp_index()'s own docstring for the full
            # root cause. Runs BEFORE the reads below so they benefit too
            # (ranked_issues()/active_alerts() both read/sort by time).
            ensure_timestamp_index(search_service.store.connection)
            detection_service = DetectionService(search_service)
            ranked_result = detection_service.ranked_issues()
            alerts_result = detection_service.active_alerts()
            dashboard_result = DashboardStartupResult(
                top_sources=search_service.top_sources(),
                volume=search_service.timestamps_for_volume(),
                error_volume=search_service.timestamps_for_volume(severities=("ERROR", "FATAL")),
            )
            # US-16: own AlertService, own connection -- same reasoning as
            # detection_service above. evaluate() both computes AND
            # persists (commits) before this method returns, so the two
            # reads right after it are cheap, already-committed lookups,
            # not a second expensive pass.
            alert_service = AlertService(search_service, detection_service)
            alert_service.evaluate()
            alert_result = AlertStartupResult(
                active=alert_service.list_active_alerts(),
                history=alert_service.list_alert_history(),
            )
        except Exception as exc:
            logger.exception("StartupDetectionWorker: background computation failed")
            self.error.emit(str(exc))
            return
        finally:
            if search_service is not None:
                search_service.close()

        elapsed = time.perf_counter() - started
        logger.info(
            "StartupDetectionWorker: computed ranked_issues()+active_alerts()+dashboard aggregates"
            "+alert evaluation in %.3fs (background thread)",
            elapsed,
        )
        self.finished_ok.emit(ranked_result, alerts_result, dashboard_result, alert_result)
