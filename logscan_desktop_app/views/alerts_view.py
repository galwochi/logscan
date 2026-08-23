"""Alert Center view (US-12 wireframe: nav-alerts).

Through v4.7 this was a placeholder shell listing US-13's fixed sample
`ACTIVE_ALERTS` regardless of what was actually ingested. v4.8 wired it to
US-10's spike detection over real data, but every alert shown was always
"Triggered" -- no persisted lifecycle, no other rule types, nothing
grouped/deduplicated. That gap is what US-16 closes.

v4.9.18 (2026-08-16, US-16): Alert Center now shows REAL, PERSISTED
alerts -- Threshold / New error type / Anomaly-spike / Absence rule
types (see alert_rules.py), each with a real Triggered -> Acknowledged ->
Resolved lifecycle (Acknowledge/Resolve buttons right on each Active row)
and cooldown-based grouping (AC3: a still-firing condition bumps the
existing alert instead of spamming new ones). Two tabs: "Active"
(Triggered + Acknowledged) and "History" (Resolved), satisfying AC2's
"in both Active Alerts panel and Alert Center history". A "Manage
Rules…" button opens alert_rules_dialog.py's AlertRulesDialog so Gal can
add/edit/delete/disable rules of any type, not just live with whatever
defaults were seeded.

Freeze-safety note: `AlertService.evaluate()` re-reads and re-clusters
records the same way DetectionService's own `ranked_issues()`/
`active_alerts()` do -- real, size-proportional work. The FIRST evaluate()
call against a large existing database runs on StartupDetectionWorker's
background thread (see that module and main_window.py's
`_on_startup_detection_ready()`), exactly mirroring the guarantee already
proven for Issues/Alerts/Dashboard; this view is then constructed with
`initial_active`/`initial_history` already computed, so building it never
itself triggers a fresh expensive evaluate() call. Every LATER rebuild
(`resultsChanged`, e.g. after the next file is ingested) DOES call
`evaluate()` directly here, on whatever thread `_rebuild()` runs on (the
main/UI thread in practice) -- this is the SAME already-disclosed,
already-deferred main-thread-rebuild-cost every other view in this app
still has (see claude/backlog-user-stories-v1.md's 2026-08-16 "main-thread
performance fix deliberately deferred" entry), not a new risk introduced
here.
"""

from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from PySide6.QtCore import QEventLoop, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from logscan_desktop_app.alert_action_worker import AlertActionWorker
from logscan_desktop_app.alert_service import STATUS_TRIGGERED, Alert, AlertService
from logscan_desktop_app.alerts_evaluate_worker import AlertsEvaluateWorker
from logscan_desktop_app.app_logging import get_logger
from logscan_desktop_app.ingested_store import IngestedStore
from logscan_desktop_app.notifications import notify_alert
from logscan_desktop_app.sample_data import ACTIVE_ALERT_COUNT, ACTIVE_ALERTS
from logscan_desktop_app.search_service import SearchService
from logscan_desktop_app.views.alert_rules_dialog import AlertRulesDialog
from logscan_desktop_app.widgets import make_severity_badge

logger = get_logger(__name__)

# 2026-08-23 (Gal's real logscan.log + a real "(Not Responding)" screenshot
# at "Alert Center (5973)"): `_render_lists()` used to build one real
# QWidget row (QHBoxLayout + severity badge + 2 QLabels + 1-2 QPushButtons,
# each with a lambda-bound signal connection) per ACTIVE alert, with NO cap
# -- `AlertService.list_active_alerts()` has no LIMIT, unlike
# `list_alert_history()`'s existing `limit=200`. This is a SEPARATE bug
# from the DetectionService/evaluate() recompute cost already disclosed
# above and already fixed via detection_service.py's shared cache: this
# one is pure Qt widget-construction cost on the UI thread, so it hits
# even when evaluate() itself is instant and nothing is importing in the
# background -- confirmed by direct benchmark against this exact function
# with real Alert objects: 100 rows=0.10s, 200=0.21s, 300=0.32s,
# 500=0.58s, 1000=1.50s, 5973 (Gal's real count that night)=11.18s of the
# UI thread doing nothing else -- long enough for Windows to mark the
# window "(Not Responding)", and it re-runs on EVERY Acknowledge/Resolve
# click via `_refresh_lists()` (line ~297), not just once. Capped here at
# the same 200 already used as `list_alert_history()`'s default limit, for
# consistency and because 200 renders in ~0.2s -- comfortably under any
# perceptible-freeze threshold. The header count / countChanged signal
# still reports the REAL total (Gal keeps seeing "Alert Center (5973)",
# not a lie of "200"); only which rows get drawn as widgets is capped,
# sliced from the front of the already-`ORDER BY last_triggered_at DESC`
# list, i.e. the most recently triggered N -- same "most recent, not
# arbitrary" truncation convention already used by dashboard_view.py's
# `_TRUNCATED_NOTE` and issues_view.py's truncation notice. Older
# still-active alerts beyond the cap are NOT lost -- they're still in the
# database and still counted -- they're just not drawn as rows until
# resolved/acknowledged ones drop out of the top 200; the disclosed
# subtitle note below says so explicitly rather than truncating silently.
_MAX_RENDERED_ACTIVE_ALERTS = 200
_ACTIVE_ALERTS_TRUNCATED_NOTE = (
    " Showing the {shown} most recently triggered of {total} active alerts "
    "(older ones stay recorded -- acknowledge/resolve some to bring them into view, "
    "or narrow with \"Manage Rules…\")."
)


def _format_display_timestamp(unix_ts: Optional[float]) -> str:
    if not unix_ts:
        return "unknown"
    return datetime.fromtimestamp(unix_ts).strftime("%Y-%m-%d %H:%M:%S")


class AlertsView(QWidget):
    """Real-mode: US-16's persisted rule engine over every ingested
    record. Placeholder mode (no alert_service, or nothing ingested yet):
    the same fixed sample list this view has shown since US-13."""

    # v4.9.20 (Gal: "need to fix the counters of issues and alert
    # center") -- see issues_view.py's own `countChanged` docstring for
    # the full writeup of the bug this fixes; same pattern here. Counts
    # ACTIVE alerts only (Triggered + Acknowledged), matching this view's
    # own title text exactly -- Resolved/History alerts are deliberately
    # not counted, same as the pre-v4.9.20 nav badge never counted them
    # either.
    countChanged = Signal(int)

    def __init__(
        self,
        alert_service: Optional[AlertService] = None,
        search_service: Optional[SearchService] = None,
        store: Optional[IngestedStore] = None,
        parent: QWidget = None,
        initial_active: Optional[List[Alert]] = None,
        initial_history: Optional[List[Alert]] = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("view-alerts")
        self._alert_service = alert_service
        self._search_service = search_service
        # v4.9.18: same "consume an already-computed result exactly once"
        # mechanism as IssuesView's/DashboardView's own `_seed_*` fields --
        # see this module's own docstring above for the freeze-safety
        # reasoning.
        self._seed_active = initial_active
        self._seed_history = initial_history
        # v4.9.20: current badge count, readable synchronously right after
        # construction -- see issues_view.py's identical `current_count`
        # for why (main_window.py's `_wire_nav_badge()` needs a value
        # before any `countChanged` signal could have been connected).
        self.current_count = 0
        # v4.9.37 (2026-08-19): reentrancy guard -- see _rebuild()'s own
        # comment for the real root cause this fixes (Gal's
        # "sqlite3.OperationalError: database is locked" crash during a
        # large batch import).
        self._evaluating = False
        self._rebuild_pending = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)

        header_row = QHBoxLayout()
        title_col = QVBoxLayout()
        self.title = QLabel()
        self.title.setObjectName("alerts-title")
        self.title.setProperty("viewTitle", True)
        title_col.addWidget(self.title)

        self.subtitle = QLabel()
        self.subtitle.setObjectName("alerts-subtitle")
        self.subtitle.setProperty("viewSubtitle", True)
        self.subtitle.setWordWrap(True)
        title_col.addWidget(self.subtitle)
        header_row.addLayout(title_col, stretch=1)

        self.manage_rules_button = QPushButton("Manage Rules…")
        self.manage_rules_button.setObjectName("manage-rules-button")
        self.manage_rules_button.clicked.connect(self._open_rules_dialog)
        header_row.addWidget(self.manage_rules_button)
        layout.addLayout(header_row)

        # 2026-08-20: real evidence from Gal's own logscan.log -- an
        # Acknowledge/Resolve click that fails (see alert_action_worker.
        # py's own module comment for the real "database is locked"
        # evidence this responds to) used to just log a warning and do
        # NOTHING visible at all -- from Gal's side, clicking Acknowledge
        # while a large import was still storing looked exactly like "the
        # button doesn't work", not like a real, explainable, transient
        # condition. Same status-label pattern add_logs_view.py already
        # uses for its own error/cancel messages.
        self.action_status_label = QLabel("")
        self.action_status_label.setObjectName("alerts-action-status")
        self.action_status_label.setStyleSheet("color: #b45309;")
        self.action_status_label.setWordWrap(True)
        self.action_status_label.setVisible(False)
        layout.addWidget(self.action_status_label)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("alerts-tabs")
        layout.addWidget(self.tabs, stretch=1)

        self.alerts_list = QListWidget()
        self.alerts_list.setObjectName("alerts-list")
        self.tabs.addTab(self.alerts_list, "Active")

        self.history_list = QListWidget()
        self.history_list.setObjectName("alerts-history-list")
        self.tabs.addTab(self.history_list, "History")

        if store is not None:
            store.resultsChanged.connect(self._rebuild)
        self._rebuild()

    def _has_real_data(self) -> bool:
        return (
            self._alert_service is not None
            and self._search_service is not None
            and self._search_service.has_any_records()
        )

    def _rebuild(self) -> None:
        if not self._has_real_data():
            self._render_placeholder()
            return

        if self._seed_active is not None or self._seed_history is not None:
            active = self._seed_active or []
            history = self._seed_history or []
            self._seed_active = None
            self._seed_history = None
        else:
            # v4.9.37 (2026-08-19): real root cause, found in Gal's own
            # logscan.log, of a genuine crash during a large batch
            # import (59 files queued): `AlertsEvaluateWorker: background
            # evaluate() failed ... sqlite3.OperationalError: database is
            # locked`, raised from `_reconcile()`'s UPDATE. Unlike
            # Dashboard/Issues/Explorer's own `_rebuild()`s (read-only),
            # this one both reads AND WRITES (`AlertService.evaluate()`
            # persists via `_reconcile()`). `_fetch_live_evaluation()`
            # below blocks via a NESTED QEventLoop until its worker
            # finishes -- and a nested loop still pumps the Qt event
            # queue, so a SECOND `resultsChanged` emission (the very next
            # queued file finishing its own store commit -- exactly what
            # a 59-file batch produces in rapid succession) reenters this
            # same `_rebuild()` call WHILE the first one is still waiting
            # on its worker. Before this fix, that reentrant call started
            # a SECOND `AlertsEvaluateWorker`, opening its OWN SQLite
            # connection and racing the first one to write the SAME
            # `alerts` rows -- real, genuine multi-writer contention, not
            # a false alarm. `self._evaluating` makes this method a no-op
            # (queuing at most one trailing rebuild via
            # `self._rebuild_pending`, so the view still ends up fresh
            # once the batch settles) instead of ever starting a second
            # concurrent worker, mirroring the same
            # "queue-don't-overlap" guard `AddLogsView` already uses for
            # its own `_current_worker`/`_storing` fields.
            if self._evaluating:
                self._rebuild_pending = True
                return
            self._evaluating = True
            try:
                result = self._fetch_live_evaluation()
            finally:
                self._evaluating = False
            if result is None:
                # Background computation failed (logged in
                # _fetch_live_evaluation()) -- leave whatever was already
                # on screen rather than clear the lists down to nothing.
                if self._rebuild_pending:
                    self._rebuild_pending = False
                    self._rebuild()
                return
            newly_created, active, history = result
            for alert in newly_created:
                notify_alert(alert.title, alert.description, parent=self)

        self._render_lists(active, history)

        if self._rebuild_pending:
            self._rebuild_pending = False
            self._rebuild()

    def _fetch_live_evaluation(self):
        # Same ":memory:" bypass every other worker call site in this
        # project uses -- a worker thread opening its own connection to
        # ":memory:" would see a separate, empty database. Production
        # never hits this; only tests use ":memory:".
        if self._search_service.db_path == ":memory:":
            newly_created = self._alert_service.evaluate()
            active = self._alert_service.list_active_alerts()
            history = self._alert_service.list_alert_history()
            return newly_created, active, history

        worker = AlertsEvaluateWorker(self._search_service.db_path, self)
        outcome: dict = {}
        loop = QEventLoop(self)

        def _on_ok(result) -> None:
            outcome["result"] = result
            loop.quit()

        def _on_error(message: str) -> None:
            outcome["error"] = message
            loop.quit()

        worker.finished_ok.connect(_on_ok)
        worker.error.connect(_on_error)
        worker.start()
        loop.exec()
        # Same explicit-deleteLater()-after-wait() ordering as every other
        # worker call site in this project -- see explorer_view.py's
        # _run_search_uninstrumented() v4.9.12 writeup for the exact
        # crash this avoids.
        worker.wait()
        worker.deleteLater()

        if "error" in outcome:
            logger.warning(
                "Alerts: background evaluate() failed unexpectedly (%s) -- leaving previous view unchanged",
                outcome["error"],
            )
            return None
        result = outcome["result"]
        return result.newly_created, result.active, result.history

    def _refresh_lists(self) -> None:
        """Re-reads current state WITHOUT calling evaluate() again --
        used after an Acknowledge/Resolve click or a rule-management
        change, where re-running the whole rule engine would be both
        wasteful and could produce a confusing extra notification for
        something the user just finished handling."""
        if not self._has_real_data():
            return
        self._render_lists(self._alert_service.list_active_alerts(), self._alert_service.list_alert_history())

    def _render_lists(self, active: List[Alert], history: List[Alert]) -> None:
        self.alerts_list.clear()
        self.history_list.clear()

        self.current_count = len(active)
        self.countChanged.emit(self.current_count)
        self.title.setText(f"Alert Center ({len(active)})")
        subtitle = (
            "Real alert rules (US-16): Threshold, New error type, Anomaly/spike, and "
            "Absence/silence, each with a persisted Triggered → Acknowledged → Resolved "
            "lifecycle. Repeated triggers of the same condition are grouped, not "
            "re-notified individually. Use “Manage Rules…” to configure what fires."
        )
        rendered_active = active[:_MAX_RENDERED_ACTIVE_ALERTS]
        if len(active) > _MAX_RENDERED_ACTIVE_ALERTS:
            subtitle += _ACTIVE_ALERTS_TRUNCATED_NOTE.format(
                shown=len(rendered_active), total=len(active)
            )
        self.subtitle.setText(subtitle)

        for alert in rendered_active:
            self._add_active_row(alert)
        for alert in history:
            self._add_history_row(alert)

    def _add_active_row(self, alert: Alert) -> None:
        row = QWidget()
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(8, 4, 8, 4)
        row_layout.setSpacing(10)

        row_layout.addWidget(make_severity_badge(alert.status))

        text_col = QVBoxLayout()
        description_label = QLabel(alert.description)
        description_label.setWordWrap(True)
        text_col.addWidget(description_label)
        meta_label = QLabel(
            f"{alert.occurrence_count}x since {_format_display_timestamp(alert.first_triggered_at)}"
        )
        meta_label.setStyleSheet("color: #64748b;")
        text_col.addWidget(meta_label)
        row_layout.addLayout(text_col, stretch=1)

        if alert.status == STATUS_TRIGGERED:
            ack_button = QPushButton("Acknowledge")
            ack_button.setObjectName(f"acknowledge-{alert.id}")
            ack_button.clicked.connect(lambda _checked=False, aid=alert.id: self._on_acknowledge_clicked(aid))
            row_layout.addWidget(ack_button)

        resolve_button = QPushButton("Resolve")
        resolve_button.setObjectName(f"resolve-{alert.id}")
        resolve_button.clicked.connect(lambda _checked=False, aid=alert.id: self._on_resolve_clicked(aid))
        row_layout.addWidget(resolve_button)

        item = QListWidgetItem()
        item.setSizeHint(row.sizeHint())
        self.alerts_list.addItem(item)
        self.alerts_list.setItemWidget(item, row)

    def _add_history_row(self, alert: Alert) -> None:
        row = QWidget()
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(8, 4, 8, 4)
        row_layout.setSpacing(10)

        row_layout.addWidget(make_severity_badge(alert.status))

        text_col = QVBoxLayout()
        description_label = QLabel(alert.description)
        description_label.setWordWrap(True)
        text_col.addWidget(description_label)
        meta_label = QLabel(f"Resolved {_format_display_timestamp(alert.resolved_at)}")
        meta_label.setStyleSheet("color: #64748b;")
        text_col.addWidget(meta_label)
        row_layout.addLayout(text_col, stretch=1)

        item = QListWidgetItem()
        item.setSizeHint(row.sizeHint())
        self.history_list.addItem(item)
        self.history_list.setItemWidget(item, row)

    def _on_acknowledge_clicked(self, alert_id: int) -> None:
        self._run_alert_action("acknowledge", alert_id, self.sender())

    def _on_resolve_clicked(self, alert_id: int) -> None:
        self._run_alert_action("resolve", alert_id, self.sender())

    def _run_alert_action(self, action: str, alert_id: int, button: Optional[QPushButton] = None) -> None:
        # 2026-08-19: real bug found via Gal's own logscan.log (a
        # `sqlite3.OperationalError: database is locked` crash, uncaught,
        # ~4 minutes after a background WAL checkpoint logged "busy") --
        # see alert_action_worker.py's module docstring for the full
        # root-cause writeup. This used to call
        # `self._alert_service.acknowledge(alert_id)`/`.resolve(alert_id)`
        # directly, synchronously, on the UI thread -- the one remaining
        # real DB WRITE in this app that wasn't already backgrounded.
        # Mirrors `_fetch_live_evaluation()`'s own nested-QEventLoop
        # pattern exactly, including the same ":memory:" test bypass (a
        # worker thread's own connection to ":memory:" would see a
        # separate, empty database -- production never hits this).
        if self._search_service.db_path == ":memory:":
            getattr(self._alert_service, action)(alert_id)
            self._refresh_lists()
            return

        # 2026-08-20: real evidence from Gal's own logscan.log while
        # testing v4.9.41 -- clicking Acknowledge during a large,
        # still-storing import produced NO visible change at all (see
        # alert_action_worker.py's module comment for the full
        # root-cause writeup: an immediate "database is locked" that
        # used to be logged and silently swallowed). Two fixes here,
        # both aimed at that exact symptom: (1) give immediate visual
        # feedback on click -- disable the button and relabel it, so a
        # click that hasn't resolved yet visibly REGISTERED instead of
        # looking like nothing happened, and so a frustrated repeat
        # click doesn't spawn yet another overlapping worker/connection
        # piling onto the same contention; (2) if it ultimately fails,
        # say so clearly and restore the button so it can be retried,
        # instead of leaving it either stuck or silently unchanged.
        original_text = None
        if button is not None:
            original_text = button.text()
            button.setEnabled(False)
            button.setText("Acknowledging…" if action == "acknowledge" else "Resolving…")
        self.action_status_label.setVisible(False)

        # 2026-08-23 (Gal's real logscan.log: two AlertActionWorker
        # completions, on two DIFFERENT alert ids, 5m50s apart -- far
        # longer than any single action should take): disabling only the
        # clicked button (above) isn't enough. `loop.exec()` below is a
        # nested Qt event loop -- it pumps the event queue while waiting
        # for the background worker, so a click on a DIFFERENT alert's
        # still-enabled button reenters this exact method before the
        # first call has returned. Each reentrant call pays its own full
        # `_refresh_lists()` render cost at the end (see that function's
        # cap/comment above), so several stacked clicks serialize into a
        # multi-minute freeze instead of one bounded one. Disabling the
        # whole active-alerts list for the duration of any in-flight
        # action closes that reentrancy window entirely -- a second click
        # anywhere in the list is now simply not delivered until this one
        # finishes, rather than queuing up another full run underneath it.
        self.alerts_list.setEnabled(False)
        try:
            worker = AlertActionWorker(self._search_service.db_path, action, alert_id, self)
            outcome: dict = {}
            loop = QEventLoop(self)

            def _on_ok() -> None:
                outcome["ok"] = True
                loop.quit()

            def _on_error(message: str) -> None:
                outcome["error"] = message
                loop.quit()

            worker.finished_ok.connect(_on_ok)
            worker.error.connect(_on_error)
            worker.start()
            loop.exec()
            # Same explicit-deleteLater()-after-wait() ordering as every
            # other worker call site in this project -- see explorer_view.
            # py's _run_search_uninstrumented() v4.9.12 writeup for the
            # exact crash this avoids.
            worker.wait()
            worker.deleteLater()

            if "error" in outcome:
                logger.warning(
                    "Alerts: background %s(%d) failed unexpectedly (%s) -- alert state may not have changed",
                    action, alert_id, outcome["error"],
                )
                if button is not None:
                    button.setEnabled(True)
                    if original_text is not None:
                        button.setText(original_text)
                if "still locked after" in outcome["error"]:
                    self.action_status_label.setText(
                        f"Couldn't {action} alert #{alert_id} right now -- the database is still busy, "
                        "most likely a large import still writing. This isn't a crash: it should clear on "
                        "its own once that import finishes storing -- try again in a bit."
                    )
                else:
                    self.action_status_label.setText(
                        f"Couldn't {action} alert #{alert_id}: {outcome['error']}"
                    )
                self.action_status_label.setVisible(True)
                return
            self._refresh_lists()
        finally:
            self.alerts_list.setEnabled(True)

    def _open_rules_dialog(self) -> None:
        if self._alert_service is None:
            return
        dialog = AlertRulesDialog(self._alert_service, parent=self)
        dialog.exec()
        self._refresh_lists()

    def _render_placeholder(self) -> None:
        self.current_count = ACTIVE_ALERT_COUNT
        self.countChanged.emit(self.current_count)
        self.title.setText(f"Alert Center ({ACTIVE_ALERT_COUNT})")
        self.subtitle.setText(
            "Placeholder shell (US-13). Once at least one file has been added (see Add Logs), "
            "this fills in with real alert rules (US-16): Threshold, New error type, "
            "Anomaly/spike, and Absence/silence, each with a Triggered → Acknowledged → "
            "Resolved lifecycle. Shown here is a sample only."
        )
        self.alerts_list.clear()
        self.history_list.clear()
        for alert in ACTIVE_ALERTS:
            item = QListWidgetItem()
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(8, 4, 8, 4)
            row_layout.setSpacing(10)
            row_layout.addWidget(make_severity_badge(alert.status))
            label = QLabel(alert.description)
            label.setWordWrap(False)
            row_layout.addWidget(label, stretch=1)
            item.setSizeHint(row.sizeHint())
            self.alerts_list.addItem(item)
            self.alerts_list.setItemWidget(item, row)
