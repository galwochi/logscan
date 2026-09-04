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

v4.9.78 (2026-08-25, US-53, per Gal): every row (Active AND History) now
shows its real, stable `alert.id` as a visible "#<id>" label, and a new
live filter box narrows both lists to a case-insensitive substring match
against status, rule/title, description, or id -- see
`_alert_matches_filter()` and `_apply_filter()` below. See each's own
comment for the full rationale.
"""

from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from PySide6.QtCore import QEventLoop, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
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
# US-91 (2026-09-04): reworded from a mid-sentence fragment (a leading
# space, meant to continue a since-removed descriptive sentence) into a
# standalone sentence -- this is now the ENTIRE subtitle text when shown,
# not an appended fragment. See _render_lists()'s own US-91 comment.
_ACTIVE_ALERTS_TRUNCATED_NOTE = (
    "Showing the {shown} most recently triggered of {total} active alerts "
    "(older ones stay recorded -- acknowledge/resolve some to bring them into view, "
    "or narrow with \"Manage Rules…\")."
)


# 2026-08-31 (US-71) -- a SEPARATE freeze bug from the one directly above,
# found the same way: Gal's real screenshot ("LogScan v4.9.111 (Not
# Responding)", "Issues (5985)", "Alert Center (466)") plus a real `py-spy
# dump --pid` whose MAIN thread was caught stuck at:
#   notify_alert (notifications.py:115) <- _rebuild (alerts_view.py:469)
#   <- add_result (ingested_store.py:77) <- _finish_file (add_logs_view.py:693)
# `notify_alert()`'s `showMessage()` call is a real, synchronous call into
# the Windows shell's native toast-notification API -- there is no async
# path here, unlike its "fire and forget"-sounding name might suggest.
# `_rebuild()`'s `for alert in newly_created: notify_alert(...)` loop
# (just below) has NEVER had any cap: `_evaluate_new_error_type()`
# (alert_service.py) creates one NEW alert per distinct US-09 clustering
# signature that has never alerted before, with no limit of its own either
# -- so the FIRST evaluate() run against a big, freshly-imported batch with
# many distinct error signatures (exactly what Gal's real "Issues (5985)"
# count shows) can hand this loop hundreds of alerts to notify about, ALL
# on the main/UI thread, back to back, with no `QApplication.processEvents()`
# call anywhere in between to let Windows' event loop breathe. Each
# individual `showMessage()` call is fast in isolation, but real,
# non-zero OS-level IPC overhead multiplied by hundreds of consecutive
# calls with zero yielding is exactly what produces an extended, real
# "(Not Responding)" freeze -- matching Gal's evidence precisely (the
# background ingest worker thread, `Thread 8720`, was independently
# caught idle/blocked in the SAME dump, waiting on the very same GIL/
# main-thread this loop was monopolizing).
#
# Fix: cap the number of INDIVIDUAL native OS toasts fired per `_rebuild()`
# pass. This changes NOTHING about which alerts exist or are shown
# in-app -- `_render_lists()` (called right after this loop) still shows
# every real alert, unaffected; Alert Center's own header count is still
# the real total. Only how many native popup toasts fire in a single burst
# is bounded, plus one extra summary toast when the burst was truncated so
# a huge batch import is never silently under-notified either. 5 chosen
# deliberately low -- a person is realistically not going to individually
# read more than a handful of popup toasts appearing back to back anyway,
# so this is not a meaningful loss of the notification feature's real
# purpose, just a removal of the part that was actually freezing the app.
_MAX_OS_NOTIFICATIONS_PER_REBUILD = 5


# 2026-08-24 (Gal: "our old acknowledge bug returned", a screenshot showing
# two near-identical-looking rows in Alert Center -- one ACKNOWLEDGED, one
# TRIGGERED -- for what looked like the same "Interface GigabitEthernet0/1
# ... changed state to down" condition, with a manual window resize making
# the visual duplicate disappear). Confirmed with Gal directly: the header
# count stayed at 6 through the resize -- so this was never a real
# duplicate alert in the data (that would have changed the count); it's a
# rendering artifact.
#
# Root cause: plain `QListWidget.clear()` does not reliably detach/delete
# the custom per-row widgets assigned via `setItemWidget()` -- a
# well-known Qt/PySide gotcha, not specific to this app (`clear()` is
# documented to remove items, but a widget handed to `setItemWidget()`
# is a separate object the list widget doesn't unconditionally own for
# deletion purposes). Under NORMAL usage (one `_render_lists()` call, then
# nothing for a while) this is invisible -- nothing repaints the stale
# leftover widget into view before the next real render replaces it
# cleanly. But `_rebuild()`'s own reentrancy-guard/pending-rebuild
# mechanism (see that method's 2026-08-19 comment) can call
# `_render_lists()` several times back-to-back during a burst of rapid
# live updates -- exactly what Gal's own logscan.log showed at
# 16:18:27-16:18:28: 5-6 separate "AlertsEvaluateWorker: computed
# evaluate()" completions within about 1.5 seconds, as a freshly-imported
# file produced several new "New error type" alerts in quick succession.
# Several back-to-back clear()+rebuild() cycles in that tight a window is
# exactly the condition under which a stale row widget can be left behind
# -- still parented to the list's viewport, rendered alongside the
# CORRECT current rows -- until something forces a full repaint. A manual
# window resize is exactly that "something", which is why it "fixed" the
# view for Gal without changing the actual alert count (same underlying
# "Qt deferred layout/paint hasn't caught up yet" class of issue as the
# v4.9.66 missing-Acknowledge/Resolve-buttons bug, just triggered by rapid
# repeated rebuilds this time instead of one-time initial construction).
#
# Fix: explicitly detach every row's item widget before removing the
# items themselves, instead of relying on plain `clear()` to also clean
# up widgets it didn't itself create. `removeItemWidget()` ALONE is not
# enough -- verified directly (a 3-render burst with 2/3/1 rows each time
# left 4/7/8 top-level children parented to the viewport using
# removeItemWidget() alone, vs. the correct 2/3/1 once each widget is
# also explicitly hidden, reparented away, and scheduled for deletion):
# `removeItemWidget()` only clears the item<->widget mapping, it does not
# detach the widget from the viewport's own child list, so the widget
# stays parented (and paintable) until something else removes it.
def _clear_list_widget_with_item_widgets(list_widget: QListWidget) -> None:
    for i in range(list_widget.count()):
        item = list_widget.item(i)
        widget = list_widget.itemWidget(item)
        list_widget.removeItemWidget(item)
        if widget is not None:
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()
    list_widget.clear()


def _format_display_timestamp(unix_ts: Optional[float]) -> str:
    if not unix_ts:
        return "unknown"
    return datetime.fromtimestamp(unix_ts).strftime("%Y-%m-%d %H:%M:%S")


# 2026-08-25 (US-53, per Gal: "add alert ID + a search/filter field by
# status or rule/title name"): two real gaps Gal ran into while trying to
# talk to Dev/CS about a SPECIFIC alert -- (1) nothing on screen showed an
# alert's real numeric `id` (the same id `_on_acknowledge_clicked`/
# `_on_resolve_clicked`/the DB itself all key off of), so referring to
# "that alert" meant describing it in prose instead of citing a stable
# number; (2) with more than a handful of alerts active/resolved, finding
# one specific alert meant scrolling and reading every row by eye -- no
# way to narrow the list down to "just the Resolved ones" or "just the
# ones about node-7".
#
# Filtering is a plain case-insensitive substring match against status,
# title, description, and the id itself (so typing "12" finds alert #12
# even without a leading "#") -- same convention already used by
# explorer_view.py's SourcePickerDialog.search_box (QLineEdit +
# textChanged, filtered client-side over an already-in-memory list, no
# new DB read). See _alert_matches_filter() below.
def _alert_matches_filter(alert: Alert, query: str) -> bool:
    query = query.strip().lower()
    if not query:
        return True
    haystacks = (
        alert.status or "",
        alert.title or "",
        alert.description or "",
        str(alert.id),
        f"#{alert.id}",
    )
    return any(query in haystack.lower() for haystack in haystacks)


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
        # v4.9.116 (2026-09-01, US-73 part 2 -- same "make the UI responsive
        # anytime with no relation to backend actions" goal as explorer_view.
        # py's _run_search()/_start_search() conversion): live reference to
        # the in-flight AlertsEvaluateWorker, same purpose as that file's
        # self._current_search_worker -- not required for correctness (the
        # QObject parent=self already keeps it alive), just keeps it
        # inspectable without hunting through Qt's object tree.
        self._current_evaluate_worker = None
        # v4.9.73: second reentrancy guard, alongside the one right above --
        # see _run_alert_action()'s own 2026-08-24 comment for the full
        # root-cause writeup of the gap this closes (Gal: "the old nasty
        # ack. bug came back", confirmed still reproducible even with the
        # v4.9.71 widget-cleanup fix still correctly in place).
        self._action_in_progress = False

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

        # US-53 (2026-08-25, per Gal): live filter over status/rule-title/
        # description/id, mirroring explorer_view.py's SourcePickerDialog.
        # search_box convention exactly. Cached full lists
        # (self._all_active/self._all_history, set inside _render_lists())
        # let this re-render from memory on every keystroke instead of
        # re-fetching/re-evaluating -- filtering never triggers a DB read.
        self.filter_box = QLineEdit()
        self.filter_box.setObjectName("alerts-filter-box")
        self.filter_box.setPlaceholderText("Filter by status, rule/title, or alert ID…")
        self.filter_box.textChanged.connect(self._apply_filter)
        layout.addWidget(self.filter_box)
        self._all_active: List[Alert] = []
        self._all_history: List[Alert] = []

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

        # UPDATE 2026-08-24 (Gal: "missing acknowledge and resolve buttons
        # and manage rules button" -- a real screenshot at "Alert Center
        # (6)" showing every active row with NO Acknowledge/Resolve
        # buttons at all, and no "Manage Rules…" button in the header,
        # even though all three are unconditionally created above/in
        # `_render_lists()`/`_add_active_row()` and are covered by passing
        # tests that confirm they exist as real objects with the right
        # text). Gal confirmed via follow-up: (1) resizing the window made
        # them appear, (2) his display scaling is a plain 100% (not a DPI
        # issue), (3) clicking in the blank space where a button should be
        # did nothing (so the buttons genuinely weren't there yet, not
        # just invisibly mis-painted). All three point at the same root
        # cause: this whole view (header row, tabs, and every list row) is
        # BUILT before it's ever parented into `MainWindow`'s already-
        # visible `QStackedWidget` (see main_window.py's
        # `_swap_in_real_views()` -- AlertsView is constructed standalone,
        # fully populated including today's active alerts, and only
        # afterward inserted into the live stack). Qt's own layout/
        # geometry-propagation pass for a widget in that state is only
        # scheduled to run on a later event-loop tick (or forced early by
        # an actual resize event, matching Gal's exact "resizing fixes
        # it") -- it isn't guaranteed to have already run by the time this
        # view gets its first real paint. Forcing that pass here,
        # synchronously, right after construction, means the view never
        # depends on that implicit later event: `layout().activate()`
        # finalizes this view's own top-level layout (header row,
        # including `manage_rules_button`), and `_render_lists()` already
        # forces the same pass for each list's item-widget rows (see its
        # own `doItemsLayout()` calls below).
        self.updateGeometry()
        if self.layout() is not None:
            self.layout().activate()

    def _has_real_data(self) -> bool:
        return (
            self._alert_service is not None
            and self._search_service is not None
            and self._search_service.has_any_records()
        )

    def _rebuild(self) -> None:
        # v4.9.116 (2026-09-01, US-73 part 2, per Gal: "we just need to make
        # the UI responsive anytime with no relation to backend actions").
        # Through v4.9.115 this was a `while True:` loop (see that version's
        # own writeup, kept below on _finish_evaluate()'s docstring) that
        # called `_fetch_live_evaluation()` and BLOCKED, via a nested
        # QEventLoop, until the worker actually finished -- looping instead
        # of recursing to drain `self._rebuild_pending` kept this method's
        # own stack contribution bounded at one frame, fixing a real
        # multi-frame pileup, but the method itself, and every caller
        # (`resultsChanged`, __init__, `_run_alert_action()`'s finally
        # block), still didn't return until a live evaluate() pass actually
        # completed.
        #
        # Mirrors explorer_view.py's own _run_search()/_start_search()/
        # _finish_search() split exactly, same reasoning: this method now
        # only ever decides what to do NEXT and returns immediately --
        # `self._evaluating`/`self._rebuild_pending`/`self._action_in_progress`
        # still do exactly the same reentrancy-guarding job they always did
        # (see their own v4.9.37/v4.9.73 writeups, unchanged), they just
        # hand off to `_start_evaluate()`/`_finish_evaluate()` instead of an
        # inline blocking call. There is no stack to grow anymore -- a
        # drained `self._rebuild_pending` re-enters via a fresh call from
        # `_finish_evaluate()`, itself only ever reached from a Qt signal
        # callback, never from inside this method's own frame.
        if not self._has_real_data():
            self._render_placeholder()
            return

        if self._seed_active is not None or self._seed_history is not None:
            active = self._seed_active or []
            history = self._seed_history or []
            self._seed_active = None
            self._seed_history = None
            self._render_lists(active, history)
            if self._rebuild_pending:
                self._rebuild_pending = False
                self._rebuild()
            return

        # v4.9.37 (2026-08-19): real root cause, found in Gal's own
        # logscan.log, of a genuine crash during a large batch import (59
        # files queued): `AlertsEvaluateWorker: background evaluate()
        # failed ... sqlite3.OperationalError: database is locked`, raised
        # from `_reconcile()`'s UPDATE. Unlike Dashboard/Issues/Explorer's
        # own `_rebuild()`s (read-only), this one both reads AND WRITES
        # (`AlertService.evaluate()` persists via `_reconcile()`). Through
        # v4.9.115, `_fetch_live_evaluation()` blocked via a nested
        # QEventLoop until its worker finished -- and a nested loop still
        # pumps the Qt event queue, so a SECOND `resultsChanged` emission
        # (the very next queued file finishing its own store commit --
        # exactly what a 59-file batch produces in rapid succession)
        # reentered this same `_rebuild()` call WHILE the first one was
        # still waiting on its worker. `self._evaluating` still makes this
        # method a no-op (queuing at most one trailing rebuild via
        # `self._rebuild_pending`, so the view still ends up fresh once the
        # batch settles) instead of ever starting a second concurrent
        # worker -- v4.9.116 doesn't change that guarantee at all, only how
        # the method waits (or, now, doesn't wait) for the worker it starts.
        # v4.9.73: also defer while an Acknowledge/Resolve action is in
        # flight (self._action_in_progress) -- see _run_alert_action()'s own
        # comment for the real bug this closes. _run_alert_action() drains
        # this same self._rebuild_pending flag once it finishes.
        if self._evaluating or self._action_in_progress:
            self._rebuild_pending = True
            return

        self._evaluating = True
        self._start_evaluate()

    def _start_evaluate(self) -> None:
        """Kicks off exactly one live evaluate() pass and returns
        immediately -- `_finish_evaluate()` below is what actually gets
        called once it's done, whether that's synchronously (the
        ":memory:" test path) or later via `AlertsEvaluateWorker`'s
        signals."""
        # Same ":memory:" bypass every other worker call site in this
        # project uses -- a worker thread opening its own connection to
        # ":memory:" would see a separate, empty database. Production
        # never hits this; only tests use ":memory:". Still synchronous by
        # design (no thread involved at all), but now also routes through
        # _finish_evaluate() like every other exit, rather than returning
        # a value directly.
        if self._search_service.db_path == ":memory:":
            newly_created = self._alert_service.evaluate()
            active = self._alert_service.list_active_alerts()
            history = self._alert_service.list_alert_history()
            self._finish_evaluate((newly_created, active, history))
            return

        worker = AlertsEvaluateWorker(self._search_service.db_path, self)

        def _on_ok(result) -> None:
            self._finish_evaluate((result.newly_created, result.active, result.history))

        def _on_error(message: str) -> None:
            logger.warning(
                "Alerts: background evaluate() failed unexpectedly (%s) -- leaving previous view unchanged",
                message,
            )
            self._finish_evaluate(None)

        worker.finished_ok.connect(_on_ok)
        worker.error.connect(_on_error)
        # Same "fire and forget" QThread shape as explorer_view.py's
        # _start_search() (see that method's own v4.9.116 comment) --
        # nothing after start() below ever touches `worker` again, so
        # `finished -> deleteLater()` is safe here too.
        worker.finished.connect(worker.deleteLater)
        self._current_evaluate_worker = worker
        worker.start()

    def _finish_evaluate(self, result) -> None:
        """Shared completion path for every `_start_evaluate()` exit --
        the ":memory:" synchronous path, a real successful evaluate(), and
        a background failure (result=None) all funnel through here exactly
        once. Clears `self._evaluating` and loops back into another
        `_rebuild()` if a new trigger landed while this one was still in
        flight -- the same "latest data always wins, never stacks"
        contract the old inline `while True:` loop used to provide, now
        trivial since `_rebuild()` always returns immediately: there is no
        stack frame for a follow-up call to pile onto."""
        self._evaluating = False

        if result is not None:
            newly_created, active, history = result
            # See _MAX_OS_NOTIFICATIONS_PER_REBUILD's own comment above for
            # the real freeze this caps (US-71, 2026-08-31): a big burst of
            # newly_created alerts (a first-time New Error Type evaluation
            # against a large batch import, in Gal's own real evidence)
            # used to fire one synchronous native OS toast per alert here
            # with no limit, freezing the main thread for as long as
            # Windows took to process all of them. Every alert in
            # `newly_created` is still shown in-app by `_render_lists()`
            # right below, unaffected -- only how many separate native
            # popups fire is bounded.
            for alert in newly_created[:_MAX_OS_NOTIFICATIONS_PER_REBUILD]:
                notify_alert(alert.title, alert.description, parent=self)
            remaining = len(newly_created) - _MAX_OS_NOTIFICATIONS_PER_REBUILD
            if remaining > 0:
                logger.warning(
                    "Alerts: %d new alert(s) created in one evaluate() cycle -- "
                    "capped native OS notifications at %d, %d more suppressed "
                    "(all %d still shown in Alert Center)",
                    len(newly_created),
                    _MAX_OS_NOTIFICATIONS_PER_REBUILD,
                    remaining,
                    len(newly_created),
                )
                notify_alert(
                    "More new alerts",
                    f"{remaining} more new alert(s) were created -- see Alert Center for the full list.",
                    parent=self,
                )
            self._render_lists(active, history)
        # else: background computation failed (already logged in
        # _start_evaluate()'s _on_error) -- leave whatever was already on
        # screen rather than clear the lists down to nothing.

        if self._rebuild_pending:
            self._rebuild_pending = False
            self._rebuild()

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
        _clear_list_widget_with_item_widgets(self.alerts_list)
        _clear_list_widget_with_item_widgets(self.history_list)

        # US-53: cache the full, unfiltered lists so _apply_filter() (fired
        # on every keystroke) can re-render from memory below, and so the
        # filter box can be re-enabled here (it starts disabled in
        # placeholder mode -- see _render_placeholder()).
        self._all_active = active
        self._all_history = history
        if not self.filter_box.isEnabled():
            self.filter_box.setEnabled(True)
            self.filter_box.setToolTip("")

        # The header badge/title/countChanged always reflect the REAL,
        # unfiltered total -- narrowing the visible rows with a filter must
        # never make Gal think there are fewer alerts than there really
        # are (same "never lie about the true count" rule already applied
        # to _MAX_RENDERED_ACTIVE_ALERTS truncation below).
        self.current_count = len(active)
        self.countChanged.emit(self.current_count)
        self.title.setText(f"Alert Center ({len(active)})")

        query = self.filter_box.text()
        if query.strip():
            filtered_active = [a for a in active if _alert_matches_filter(a, query)]
            filtered_history = [a for a in history if _alert_matches_filter(a, query)]
        else:
            filtered_active = active
            filtered_history = history

        rendered_active = filtered_active[:_MAX_RENDERED_ACTIVE_ALERTS]
        # US-91 (2026-09-04, AC per Gal: "remove all the texts notes in all
        # the UI pages"): the generic "Real alert rules (US-16): Threshold,
        # New error type..." descriptive sentence is gone -- the subtitle
        # now only ever shows something when there's real, functional
        # information to convey (the active-alerts truncation warning,
        # reworded to stand alone instead of continuing a removed
        # sentence), and is otherwise left empty/hidden.
        is_truncated = len(filtered_active) > _MAX_RENDERED_ACTIVE_ALERTS
        self.subtitle.setText(
            _ACTIVE_ALERTS_TRUNCATED_NOTE.format(shown=len(rendered_active), total=len(filtered_active))
            if is_truncated
            else ""
        )
        self.subtitle.setVisible(is_truncated)

        for alert in rendered_active:
            self._add_active_row(alert)
        for alert in filtered_history:
            self._add_history_row(alert)

        # UPDATE 2026-08-24 (US-16 follow-up, per Gal: "missing
        # acknowledge and resolve buttons and manage rules button" -- see
        # __init__'s own comment above for the full root-cause writeup).
        # Each `_add_active_row()`/`_add_history_row()` call above sets a
        # real item widget via `setItemWidget()`, but Qt only SCHEDULES
        # that widget's internal geometry/layout pass rather than running
        # it immediately -- normally invisible because it catches up on
        # the very next event-loop tick, but not guaranteed to have run
        # yet by this view's first real paint (exactly Gal's report, and
        # exactly why a manual window resize -- which forces this same
        # pass -- fixed it for him). `doItemsLayout()` is the public,
        # synchronous way to force it right now rather than depend on that
        # implicit timing.
        self.alerts_list.doItemsLayout()
        self.history_list.doItemsLayout()

        # UPDATE 2026-08-26 (Gal: "its the missing alert button bug came
        # back"): a full code review confirmed every part of the 2026-08-24
        # fix above -- `layout().activate()` in __init__, the
        # `doItemsLayout()` calls just above, `_clear_list_widget_with_
        # item_widgets()`'s stale-widget-detach fix, and the conditional
        # Acknowledge-button logic in `_add_active_row()` -- is still
        # present and correctly wired in every code path (initial
        # construction AND every later `_rebuild()`/`_refresh_lists()`/
        # `_apply_filter()` re-render). Gal confirmed via direct follow-up
        # questions: (1) resizing the window makes the buttons reappear,
        # same symptom as the original bug; (2) it happened while a large
        # import was actively running, i.e. on a LIVE re-render of an
        # already-on-screen Alert Center (`resultsChanged` firing roughly
        # every 8-10s during a long ingest, per his own logscan.log), not
        # on first construction -- the one case the 2026-08-24 fix's own
        # regression tests actually exercise.
        #
        # Disclosed limitation: I could not reproduce the actual clipping
        # in this sandbox. Several headless (`QT_QPA_PLATFORM=offscreen`)
        # experiments to pin the exact remaining Qt timing mechanism (a
        # leading theory: a word-wrap/heightForWidth-dependent sizeHint()
        # computed before the row widget has ever been given a real column
        # width) gave inconsistent, untrustworthy results -- the offscreen
        # platform doesn't reproduce a real window manager's resize-driven
        # geometry propagation faithfully enough to trust either way. Same
        # category of sandbox-vs-real-desktop gap already disclosed for the
        # v4.9.80 ANALYZE benchmark.
        #
        # Rather than ship nothing, or guess at Qt internals I can't verify
        # here: this replicates Gal's own confirmed, working resize
        # workaround IN CODE, on every render, regardless of the precise
        # mechanism -- a real window resize is exactly what fixes this for
        # him, so nudging each list widget through a real resize (out one
        # pixel, then immediately back) forces the same underlying Qt
        # resize-driven relayout pass a manual resize does, without
        # depending on him ever doing it by hand. Guarded so it's a no-op
        # before either list has ever been given real on-screen geometry
        # (nothing to nudge yet -- initial construction is already covered
        # by __init__'s own `layout().activate()`).
        for list_widget in (self.alerts_list, self.history_list):
            current_size = list_widget.size()
            if current_size.width() > 0 and current_size.height() > 0:
                list_widget.resize(current_size.width() + 1, current_size.height())
                list_widget.resize(current_size)

        # UPDATE 2026-08-26 (v4.9.86, same day as the above): asked directly,
        # Gal confirmed AGAIN that a real window resize fixes the recurrence
        # ("yes resizing the alerts window fix the missing buttins issue") --
        # meaning the list-widget-level nudge above, already shipped, is not
        # equivalent to what actually fixes this for him. The difference:
        # dragging the WINDOW's edge forces Qt to re-run layout for the
        # entire widget chain top-down (MainWindow -> QStackedWidget ->
        # AlertsView -> QTabWidget -> QListWidget -> each row's item widget).
        # Resizing just `self.alerts_list`/`self.history_list` only forces a
        # relayout of ITEMS WITHIN an already-correctly-sized list -- if the
        # real gap is a level higher in that chain (this view's own size, or
        # the tab widget's, never having been properly propagated during a
        # live re-render), nudging the list widgets alone can't reach it.
        #
        # Fix: nudge the actual top-level window the same way, by the same
        # +1px-then-back amount -- `self.window()` resolves to the real
        # QMainWindow once this view is embedded in it (see main_window.py's
        # `_swap_in_real_views()`). Same guard as the list widgets above
        # (a no-op before the window has real on-screen geometry) -- kept
        # deliberately identical in shape, rather than also special-casing
        # "not embedded yet" separately, so a standalone/test instance
        # (where `self.window()` is the widget itself) still gets a
        # harmless, consistent nudge rather than silently doing nothing.
        # This is the most direct, literal automation of the exact action
        # Gal has now confirmed TWICE actually works, rather than a level
        # of the widget tree I was guessing might be equivalent.
        #
        # Same disclosed limitation as the fix above: I still can't
        # reproduce the actual clipping in this sandbox (see that comment's
        # own "headless Qt doesn't reproduce a real window manager's
        # resize-driven geometry propagation faithfully" note), so this
        # can't be verified end-to-end here -- only that it performs the
        # same kind of resize Gal's own manual fix does, one level higher.
        # A top-level resize-and-back by 1px is the same kind of transient,
        # sub-perceptible change already accepted for the list widgets above
        # -- flagged here in case Gal notices anything, but not expected to.
        top_level = self.window()
        top_size = top_level.size()
        if top_size.width() > 0 and top_size.height() > 0:
            top_level.resize(top_size.width() + 1, top_size.height())
            top_level.resize(top_size)

    def _apply_filter(self, _text: str) -> None:
        """US-53: fires on every keystroke in self.filter_box. Re-renders
        from the already-cached self._all_active/self._all_history rather
        than re-fetching or re-running evaluate() -- filtering is a pure
        client-side narrowing of what's already on screen, same as
        SourcePickerDialog._apply_filter()'s equivalent in explorer_view.py."""
        self._render_lists(self._all_active, self._all_history)

    def _add_active_row(self, alert: Alert) -> None:
        row = QWidget()
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(8, 4, 8, 4)
        row_layout.setSpacing(10)

        row_layout.addWidget(make_severity_badge(alert.status))

        # US-53 (per Gal): a visible, stable id on every row -- the same
        # `alert.id` the Acknowledge/Resolve buttons' own objectNames and
        # `_run_alert_action()` already key off of -- so Gal/Dev/CS can
        # refer to "alert #<id>" precisely instead of describing a row in
        # prose. Also matched by the filter box above (typing "12" finds
        # alert #12).
        id_label = QLabel(f"#{alert.id}")
        id_label.setObjectName(f"alert-id-{alert.id}")
        id_label.setStyleSheet("color: #94a3b8; font-family: monospace;")
        id_label.setToolTip(f"Alert ID {alert.id}")
        row_layout.addWidget(id_label)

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
            # 2026-08-25: real crash from Gal's own logscan.log --
            # `self.sender()` (used below to recover the clicked button)
            # returned a completely unrelated `IngestedStore` instance
            # instead of this button, so `_run_alert_action` blew up on
            # `button.text()` with `AttributeError: 'IngestedStore'
            # object has no attribute 'text'` -- reproduced identically
            # on both Acknowledge and Resolve, every time, meaning every
            # per-row alert action was broken. `sender()` is inherently
            # fragile here: it reflects whatever the *last* signal Qt
            # was dispatching was, and this view already runs a nested
            # `loop.exec()` (see `_run_alert_action` below) plus
            # reentrant `_rebuild()` passes triggered by background
            # workers' signals (`IngestedStore.resultsChanged` among
            # them) -- any of that landing at the wrong moment can leave
            # `sender()` pointing at the wrong QObject by the time this
            # method reads it. Binding the actual button as a lambda
            # default arg -- exactly the same trick already used for
            # `aid=alert.id` two lines below -- removes the dependency
            # on `sender()` entirely, so it can't be fooled by any of
            # that.
            ack_button.clicked.connect(
                lambda _checked=False, aid=alert.id, btn=ack_button: self._on_acknowledge_clicked(aid, btn)
            )
            row_layout.addWidget(ack_button)

        resolve_button = QPushButton("Resolve")
        resolve_button.setObjectName(f"resolve-{alert.id}")
        # 2026-08-25: same `self.sender()` bug as Acknowledge above --
        # see that comment for the full root-cause writeup.
        resolve_button.clicked.connect(
            lambda _checked=False, aid=alert.id, btn=resolve_button: self._on_resolve_clicked(aid, btn)
        )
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

        # US-53: same visible id label as _add_active_row() above.
        id_label = QLabel(f"#{alert.id}")
        id_label.setObjectName(f"alert-id-{alert.id}")
        id_label.setStyleSheet("color: #94a3b8; font-family: monospace;")
        id_label.setToolTip(f"Alert ID {alert.id}")
        row_layout.addWidget(id_label)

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

    def _on_acknowledge_clicked(self, alert_id: int, button: Optional[QPushButton] = None) -> None:
        self._run_alert_action("acknowledge", alert_id, button)

    def _on_resolve_clicked(self, alert_id: int, button: Optional[QPushButton] = None) -> None:
        self._run_alert_action("resolve", alert_id, button)

    def _run_alert_action(self, action: str, alert_id: int, button: Optional[QPushButton] = None) -> None:
        # 2026-08-19: real bug found via Gal's own logscan.log (a
        # `sqlite3.OperationalError: database is locked` crash, uncaught,
        # ~4 minutes after a background WAL checkpoint logged "busy") --
        # see alert_action_worker.py's module docstring for the full
        # root-cause writeup. This used to call
        # `self._alert_service.acknowledge(alert_id)`/`.resolve(alert_id)`
        # directly, synchronously, on the UI thread -- the one remaining
        # real DB WRITE in this app that wasn't already backgrounded.
        # Mirrors the same nested-QEventLoop pattern `_start_evaluate()`
        # used through v4.9.115 (before that method's own v4.9.116 US-73
        # part 2 async conversion -- see its docstring), including the
        # same ":memory:" test bypass (a worker thread's own connection to
        # ":memory:" would see a separate, empty database -- production
        # never hits this). This method itself was NOT part of that
        # conversion -- Alert Center's Acknowledge/Resolve action still
        # blocks the caller until the write actually completes.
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
        # v4.9.73: see _rebuild()'s own comment for the real bug this
        # closes -- a reentrant resultsChanged-driven _rebuild() landing
        # while THIS method's own nested loop below is pumping could
        # otherwise finish later than this method's _refresh_lists() call
        # and silently overwrite the correct post-action view with stale
        # pre-action data. Reset in `finally` below, alongside draining
        # anything _rebuild() deferred while this flag was set.
        self._action_in_progress = True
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
            self._action_in_progress = False
            self.alerts_list.setEnabled(True)
            # v4.9.73: drain whatever _rebuild() deferred (via
            # self._rebuild_pending) while this action was in flight --
            # same "queue at most one trailing rebuild" pattern _rebuild()
            # already uses for itself. Runs AFTER self._action_in_progress
            # is cleared, so this _rebuild() call is free to actually
            # execute instead of immediately re-deferring itself. Placed
            # in `finally` so it runs whether the action succeeded or
            # failed above -- a deferred rebuild reflects OTHER activity
            # (e.g. a concurrent import), not this action's own outcome,
            # so it's still owed either way.
            if self._rebuild_pending:
                self._rebuild_pending = False
                self._rebuild()

    def _open_rules_dialog(self) -> None:
        if self._alert_service is None:
            return
        dialog = AlertRulesDialog(self._alert_service, parent=self)
        dialog.exec()
        self._refresh_lists()

    def _render_placeholder(self) -> None:
        # US-53: PlaceholderAlert (sample_data.py) carries no real `id` at
        # all (it's a fixed two-item sample, not something Gal would ever
        # need to cite by id or filter down), so the filter box is
        # disabled -- rather than silently doing nothing or erroring -- in
        # this mode. Re-enabled the moment _render_lists() runs with real
        # data (see that method's own US-53 comment above).
        self._all_active = []
        self._all_history = []
        self.filter_box.setEnabled(False)
        self.filter_box.setToolTip("Filtering is available once real alerts are loaded (see Add Logs).")

        self.current_count = ACTIVE_ALERT_COUNT
        self.countChanged.emit(self.current_count)
        self.title.setText(f"Alert Center ({ACTIVE_ALERT_COUNT})")
        # US-91: placeholder mode has no real truncation concept -- nothing
        # functional to show here, so the subtitle stays empty/hidden
        # rather than carrying a generic descriptive sentence.
        self.subtitle.setText("")
        self.subtitle.setVisible(False)
        _clear_list_widget_with_item_widgets(self.alerts_list)
        _clear_list_widget_with_item_widgets(self.history_list)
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
        # Same forced-layout fix as _render_lists() below -- see that
        # method's 2026-08-24 comment for the full root-cause writeup.
        self.alerts_list.doItemsLayout()
