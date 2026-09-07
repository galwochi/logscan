"""Issues view (US-12 wireframe: nav-issues).

Through v4.7 this was a placeholder shell listing US-13's fixed sample
`TOP_ISSUES` (Gal's own real error.log numbers, hand-copied into
sample_data.py) regardless of what was actually ingested. US-09's
clustering and US-11's ranking were already built and tested as their own
standalone packages, but nothing ever called them against real data --
`main_window.py` constructed `IssuesView()` with no arguments at all.

v4.8 (2026-08-12) wires this view to `DetectionService` (US-09 clustering
+ US-11 ranking over real ingested records, see detection_service.py):
as soon as the shared SearchService has at least one real record, this
view shows the REAL ranked issue list, refreshed automatically every time
Add Logs finishes storing a file (`IngestedStore.resultsChanged`, the
same signal ExplorerView already uses for its own real-data refresh).
Until then -- fresh install, nothing ingested yet, even across restarts
-- it still falls back to the same placeholder sample data as before
(AC per US-13: "loads even with placeholder data"), so the view never
shows a confusing empty list on first launch.

Clicking a row still opens a detail panel below the list with an
expandable stack trace and surrounding log context, mirroring the
wireframe's Issues detail panel (AC per Gal 2026-08-11) -- in real mode
those come from one representative real occurrence (US-09's Issue tracks
every occurrence's record id in `record_ids`; the first one is used as
the representative), looked up via the same SearchService the rest of
the app already uses, not synthetic sample text.

v4.9.149 (2026-09-07, real evidence -- root-caused via Gal's own
logscan.log): that detail-panel context-lines lookup used to run fully
synchronously on the UI thread, exactly the freeze class v4.9.13 already
root-caused and fixed for Log Explorer's own row-click path -- it was
just never applied here, since this view's own detail panel/click-through
was added separately. See `_context_lines_records()` below for the real
numbers and the fix (mirrors explorer_view.py's own worker-backed version
exactly).
"""

from __future__ import annotations

import os
from datetime import datetime
from typing import Dict, List, Optional

from PySide6.QtCore import QEventLoop, Qt, Signal
from PySide6.QtWidgets import QFrame, QLabel, QListWidget, QListWidgetItem, QVBoxLayout, QWidget

from logscan_desktop_app._vendored_ranking import IssueScore
from logscan_desktop_app.app_logging import get_logger
from logscan_desktop_app.context_lines_worker import ContextLinesWorker
from logscan_desktop_app.detection_service import DetectionService
from logscan_desktop_app.ingested_store import IngestedStore
from logscan_desktop_app.ranked_issues_worker import RankedIssuesWorker
from logscan_desktop_app.sample_data import (
    TOP_ISSUES,
    TOTAL_ISSUE_COUNT,
    ContextLine,
    sample_context_lines,
    sample_stack_trace,
)
from logscan_desktop_app.search_service import SearchService
from logscan_desktop_app.widgets import ContextLinesPanel, StackTracePanel, make_badge_row, make_source_path_row

# Issues don't carry their own timestamp/source (US-09's clustering output
# is signature + occurrence_count + severity) -- the placeholder shell
# uses one representative occurrence's timestamp/source as the anchor for
# the surrounding-context sample, matching sample_stack_trace's
# placeholder occurrence. Real mode instead looks up a real representative
# record (see _representative_record() below) and needs no anchor.
_SAMPLE_OCCURRENCE_TIMESTAMP = "2026-08-11 09:14:02"
_SAMPLE_OCCURRENCE_SOURCE = "payment-service"

_ISSUE_DATA_ROLE = Qt.ItemDataRole.UserRole


def _format_display_timestamp(dt: Optional[datetime]) -> str:
    """A real `datetime` (US-09's Issue.first_seen/last_seen) -> display
    text, millisecond precision, matching explorer_view.py's own
    `_format_display_timestamp` (kept as its own small copy here rather
    than a cross-view import, same duplication already present between
    explorer_view.py and add_logs_view.py's own small helpers). Never
    raises -- an issue with no timestamp (no record.timestamp on any of
    its occurrences) shows "unknown" rather than crashing the detail
    panel."""
    if dt is None:
        return "unknown"
    return dt.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


logger = get_logger(__name__)


class IssuesView(QWidget):
    """Real-mode: US-09 clustering + US-11 ranking over every ingested
    ERROR/FATAL record, worst/most-important first. Placeholder mode
    (no detection_service, or nothing ingested yet): the same fixed
    sample list this view has shown since US-13."""

    # v4.9.20 (Gal: "need to fix the counters of issues and alert
    # center") -- the sidebar's own "Issues (N)" nav badge was a known,
    # disclosed gap since v4.9.16: main_window.py's NAV_ITEMS built that
    # label ONCE, at import time, from the fixed sample_data.py placeholder
    # (TOTAL_ISSUE_COUNT), and never touched it again -- this view's own
    # title (right above the real list) always showed the correct live
    # count, the sidebar badge just never followed it. Emitted every time
    # `self.current_count` changes (both real and placeholder branches of
    # `_rebuild()`) so MainWindow can keep the sidebar badge in sync
    # without duplicating this view's own count logic.
    countChanged = Signal(int)

    def __init__(
        self,
        detection_service: Optional[DetectionService] = None,
        search_service: Optional[SearchService] = None,
        store: Optional[IngestedStore] = None,
        parent: QWidget = None,
        initial_ranked=None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("view-issues")
        self._detection_service = detection_service
        self._search_service = search_service
        # v4.9.6: an already-computed `(ranked, truncated)` result -- same
        # shape `self._detection_service.ranked_issues()` itself returns --
        # a caller can hand in to skip that (potentially slow, up to
        # DETECTION_MAX_RECORDS-record) call on THIS view's very first
        # `_rebuild()` only. `main_window.py` uses this to inject a result
        # already computed on a background thread (see
        # startup_detection_worker.py) so this constructor never blocks the
        # UI thread on a real database. Consumed exactly once: every later
        # `_rebuild()` (triggered by `store.resultsChanged`) calls
        # `ranked_issues()` normally and is completely unaffected by this.
        self._seed_ranked = initial_ranked
        # v4.9.20: current badge count, readable synchronously right after
        # construction (before any `countChanged` signal could have been
        # connected yet -- see main_window.py's `_wire_nav_badge()`).
        self.current_count = 0
        # US-84 (2026-09-03, real evidence -- see _rebuild()'s own updated
        # docstring for the full root-cause writeup): same reentrancy-guard
        # pair as AlertsView's `_evaluating`/`_rebuild_pending`
        # (v4.9.37/v4.9.116) and DashboardView's identical US-84
        # conversion -- coalesces any rebuild trigger that lands while one
        # is already in flight into exactly one follow-up rebuild with the
        # latest data, instead of letting it start a second, nested one.
        self._rebuilding = False
        self._rebuild_pending = False
        # Live reference to the in-flight RankedIssuesWorker, same
        # purpose/precedent as ExplorerView's `_current_search_worker`.
        self._current_ranked_issues_worker = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)

        self.title = QLabel()
        self.title.setObjectName("issues-title")
        self.title.setProperty("viewTitle", True)
        layout.addWidget(self.title)

        self.subtitle = QLabel()
        self.subtitle.setObjectName("issues-subtitle")
        self.subtitle.setProperty("viewSubtitle", True)
        self.subtitle.setWordWrap(True)
        layout.addWidget(self.subtitle)

        self.issues_list = QListWidget()
        self.issues_list.setObjectName("issues-list")
        self.issues_list.itemClicked.connect(self._on_row_clicked)
        layout.addWidget(self.issues_list)

        self.detail_panel = QFrame()
        self.detail_panel.setObjectName("issue-detail")
        self.detail_panel.setFrameShape(QFrame.Shape.NoFrame)
        self.detail_panel.setVisible(False)
        self._detail_layout = QVBoxLayout(self.detail_panel)
        self._detail_layout.setContentsMargins(14, 14, 14, 14)
        layout.addWidget(self.detail_panel)

        layout.addStretch(1)

        if store is not None:
            store.resultsChanged.connect(self._rebuild)
        self._rebuild()

    # ---- top-level rebuild: switches between placeholder and real detection mode ----

    def _has_real_data(self) -> bool:
        return (
            self._detection_service is not None
            and self._search_service is not None
            and self._search_service.has_any_records()
        )

    def _rebuild(self) -> None:
        # US-84 (2026-09-03, real evidence, per Gal: three routine-
        # monitoring py-spy dumps he sent unprompted). Through v4.9.128,
        # `_fetch_ranked_issues()` below blocked this method via a nested
        # `QEventLoop` -- which does keep Qt processing paint/input
        # events, but a nested loop pumping events also lets a QUEUED
        # "next file finished ingesting" signal get processed WHILE this
        # method is still waiting on its own worker, reentering
        # `_rebuild()` from inside that same nested loop. A live py-spy
        # dump caught exactly that: the main thread's call stack five
        # `_rebuild`-family frames deep across Dashboard/Explorer/Issues,
        # each waiting on its OWN background worker, stacked instead of
        # queued (see claude/us-84-dashboard-rebuild-slowness-notes.md).
        #
        # This exact class of bug, and this exact fix, already has two
        # precedents in this codebase: AlertsView's `_rebuild()`
        # (v4.9.37/v4.9.116) and ExplorerView's `_run_search()` (v4.9.116,
        # whose own comment discloses a real py-spy dump once caught SIX
        # nested search QEventLoops stacked this same way). This view and
        # DashboardView were the two `_rebuild()`s left on the older,
        # blocking shape -- both converted together under US-84, following
        # the identical pattern: `_rebuild()` now only ever decides what
        # to do NEXT and returns immediately; `self._rebuilding`/
        # `self._rebuild_pending` guard against a second worker ever
        # starting while one is already in flight, coalescing any trigger
        # that lands in the meantime into exactly one follow-up rebuild
        # once the in-flight one finishes -- `_finish_rebuild()` below is
        # where that follow-up, and the actual list rendering, now
        # happens.
        if not self._has_real_data():
            self.detail_panel.setVisible(False)
            self.issues_list.clear()
            self._render_placeholder()
            return

        if self._rebuilding:
            self._rebuild_pending = True
            return

        if self._seed_ranked is not None:
            # First render only -- see __init__'s `initial_ranked` docstring.
            ranked, truncated = self._seed_ranked
            self._seed_ranked = None
            self._finish_rebuild((ranked, truncated), fetch_failed=False)
            return

        self._rebuilding = True
        self._start_fetch_ranked_issues()

    def _start_fetch_ranked_issues(self) -> None:
        # Same ":memory:" bypass every other worker call site in this
        # project uses -- a worker thread opening its own connection to
        # ":memory:" would see a separate, empty database. Production
        # never hits this; only tests use ":memory:". Still synchronous by
        # design (no thread involved at all), but now also routes through
        # `_finish_rebuild()` like every other exit.
        if self._search_service.db_path == ":memory:":
            result = self._detection_service.ranked_issues()
            self._finish_rebuild(result, fetch_failed=False)
            return

        # US-84 (2026-09-03): genuinely non-blocking now, same conversion
        # as AlertsView's `_start_evaluate()`/ExplorerView's
        # `_start_search()`/DashboardView's `_start_live_fetch()` -- the
        # worker is started and this method returns immediately;
        # `_on_ok`/`_on_error` below (connected to the worker's signals)
        # are what actually finish the rebuild, whenever the background
        # thread gets there, via `_finish_rebuild()`.
        worker = RankedIssuesWorker(self._search_service.db_path, self)

        def _on_ok(result) -> None:
            self._finish_rebuild(result, fetch_failed=False)

        def _on_error(message: str) -> None:
            logger.warning(
                "Issues: background ranked_issues() failed unexpectedly (%s) -- leaving previous view unchanged",
                message,
            )
            self._finish_rebuild(None, fetch_failed=True)

        worker.finished_ok.connect(_on_ok)
        worker.error.connect(_on_error)
        # Same "fire and forget" QThread shape as ExplorerView's
        # _start_search()/AlertsView's _start_evaluate() -- nothing after
        # start() below ever touches `worker` again, so
        # `finished -> deleteLater()` is safe here too.
        worker.finished.connect(worker.deleteLater)
        self._current_ranked_issues_worker = worker
        worker.start()

    def _finish_rebuild(self, result, fetch_failed: bool) -> None:
        """Shared completion path for every rebuild exit -- the seeded
        first-render case, the `:memory:` synchronous test path, and
        every real-worker outcome (success/failure) all funnel through
        here exactly once (see `_rebuild()`'s own US-84 docstring for
        why). Renders the issues list, then loops back into another
        `_rebuild()` if a new trigger landed while this one was still in
        flight -- the same "latest data always wins, never stacks"
        contract this project's other converted `_rebuild()`s (AlertsView,
        DashboardView, ExplorerView's `_run_search()`) already provide,
        now trivial since `_rebuild()` always returns immediately: there
        is no stack frame for a follow-up call to pile onto."""
        self._rebuilding = False

        if fetch_failed:
            # Background computation failed (already logged in
            # _start_fetch_ranked_issues()'s _on_error) -- leave whatever
            # was already on screen rather than clear the list down to
            # nothing. Deliberately does NOT touch self._seed_ranked -- an
            # unconsumed seed stays available for the next successful
            # rebuild.
            if self._rebuild_pending:
                self._rebuild_pending = False
                self._rebuild()
            return

        self.detail_panel.setVisible(False)
        self.issues_list.clear()
        ranked, truncated = result
        self.current_count = len(ranked)
        self.countChanged.emit(self.current_count)
        self.title.setText(f"Issues ({len(ranked)})")
        # US-91 (2026-09-04, AC per Gal: "remove all the texts notes in all
        # the UI pages"): the generic "Real ranked list: US-09 clustering
        # groups..." descriptive sentence is gone -- the subtitle now only
        # ever shows something when there's real, functional information to
        # convey (a truncation warning, reworded here to stand alone
        # instead of continuing a removed sentence), and is otherwise left
        # empty/hidden.
        self.subtitle.setText(
            "Based on the most recent records -- more ERROR/FATAL records exist than could be "
            "scanned at once." if truncated else ""
        )
        self.subtitle.setVisible(truncated)

        for issue_score in ranked:
            issue = issue_score.issue
            item = QListWidgetItem()
            item.setData(_ISSUE_DATA_ROLE, issue_score)
            label = issue.error_type or issue.sample_message or "(unrecognized format)"
            row = make_badge_row(
                issue.highest_severity or "UNKNOWN",
                label,
                meta=f"{issue.occurrence_count}x · score {issue_score.total:.0f}",
            )
            item.setSizeHint(row.sizeHint())
            self.issues_list.addItem(item)
            self.issues_list.setItemWidget(item, row)

        if self._rebuild_pending:
            self._rebuild_pending = False
            self._rebuild()

    def _render_placeholder(self) -> None:
        self.current_count = TOTAL_ISSUE_COUNT
        self.countChanged.emit(self.current_count)
        self.title.setText(f"Issues ({TOTAL_ISSUE_COUNT})")
        # US-91: placeholder mode has no real truncation concept -- nothing
        # functional to show here, so the subtitle stays empty/hidden
        # rather than carrying a generic descriptive sentence.
        self.subtitle.setText("")
        self.subtitle.setVisible(False)
        for issue in TOP_ISSUES:
            item = QListWidgetItem()
            item.setData(_ISSUE_DATA_ROLE, issue)  # stash the dataclass for the click handler
            row = make_badge_row(issue.severity, issue.signature, meta=f"{issue.occurrence_count}x")
            item.setSizeHint(row.sizeHint())
            self.issues_list.addItem(item)
            self.issues_list.setItemWidget(item, row)

    # ---- row click -> detail panel ----

    def _on_row_clicked(self, item: QListWidgetItem) -> None:
        # v4.9.9 fix (AC per Gal: real AttributeError caught by the app's
        # own crash log -- 'PlaceholderIssue' object has no attribute
        # 'issue'). This used to branch on self._has_real_data(), i.e. the
        # database's CURRENT state -- but a row's stashed data reflects
        # whichever mode was active when THAT row was built. If real data
        # arrives (a background ingest finishes) between the list being
        # populated and this row being clicked, has_real_data() flips to
        # True while `data` is still a PlaceholderIssue from the old
        # render, and the old code crashed. Branching on the object's own
        # type instead makes this correct regardless of timing.
        data = item.data(_ISSUE_DATA_ROLE)
        if isinstance(data, IssueScore):
            # v4.9.13 (AC per Gal: "add more logs for every step in the app
            # flow"). `signature` (Issue's own field) is an opaque hash
            # key, not human-readable -- error_type/sample_message (the
            # same fallback _render_real_detail() itself uses for its
            # heading) is what actually identifies WHICH issue was
            # clicked when reading logscan.log after the fact. Truncated:
            # sample_message can be a full exception message/stack line,
            # and logging the whole thing on every click would bloat the
            # log for something already visible on screen.
            label = (data.issue.error_type or data.issue.sample_message or "(unrecognized format)")[:80]
            logger.info("Issues: row clicked -- %r (%dx occurrences)",
                        label, data.issue.occurrence_count)
            self._render_real_detail(data)
        else:
            logger.info("Issues: placeholder row clicked (no real data ingested yet)")
            self._render_placeholder_detail(data)

    def _clear_detail(self) -> None:
        while self._detail_layout.count():
            child = self._detail_layout.takeAt(0)
            if child.widget():
                child.widget().deleteLater()

    def _representative_record(self, issue) -> Optional[dict]:
        """One real record for this issue's detail panel -- US-09's Issue
        tracks every occurrence's id in `record_ids`; the first one
        (oldest occurrence, since add() appends in feed order and
        records_for_detection() feeds most-recent-first... in practice
        this is simply "a real occurrence", not guaranteed oldest/newest,
        which is fine here since every occurrence shares the same
        signature by construction) stands in for the whole cluster."""
        if not issue.record_ids:
            return None
        return self._search_service.store.get_by_id(issue.record_ids[0])

    def _render_real_detail(self, issue_score) -> None:
        self._clear_detail()
        issue = issue_score.issue

        heading = QLabel(issue.error_type or issue.sample_message or "(unrecognized format)")
        heading.setStyleSheet("font-weight: 700; font-size: 13pt;")
        self._detail_layout.addWidget(heading)

        fields = QLabel(
            f"Occurrences: {issue.occurrence_count}    "
            f"Severity: {issue.highest_severity or 'UNKNOWN'}    "
            f"Score: {issue_score.total:.0f}    "
            f"First seen: {_format_display_timestamp(issue.first_seen)}    "
            f"Last seen: {_format_display_timestamp(issue.last_seen)}"
        )
        # US-90 (2026-09-04): moved off a hardcoded inline color onto the
        # shared secondaryText style class (see theme.py's own docstring)
        # so this repaints correctly when dark mode is toggled.
        fields.setProperty("secondaryText", True)
        fields.setWordWrap(True)
        self._detail_layout.addWidget(fields)

        record = self._representative_record(issue)

        source_path = (record or {}).get("source") or "(no stored occurrence found for this issue)"
        source_path_row = make_source_path_row(source_path, testid_prefix="issue")
        self._detail_layout.addWidget(source_path_row)

        stack_trace = (record or {}).get("stack_trace")
        if stack_trace:
            full_trace = f"{record.get('message', '')}\n{stack_trace}"
            stack_panel = StackTracePanel(full_trace, testid_prefix="issue")
            self._detail_layout.addWidget(stack_panel)
        else:
            no_trace = QLabel("No exception/stack trace for this occurrence.")
            no_trace.setStyleSheet("color: #94a3b8; font-style: italic;")
            self._detail_layout.addWidget(no_trace)

        context_lines = self._context_lines_for(record, issue)
        context_panel = ContextLinesPanel(context_lines, testid_prefix="issue")
        self._detail_layout.addWidget(context_panel)

        self.detail_panel.setVisible(True)

    def _context_lines_for(self, record: Optional[dict], issue) -> List[ContextLine]:
        if record is None or record.get("line_number") is None:
            return sample_context_lines(
                _SAMPLE_OCCURRENCE_TIMESTAMP, issue.highest_severity or "UNKNOWN", _SAMPLE_OCCURRENCE_SOURCE,
                issue.sample_message or "",
            )
        rows = self._context_lines_records(record["source"], record["line_number"])
        if len(rows) <= 1:
            return sample_context_lines(
                _SAMPLE_OCCURRENCE_TIMESTAMP, issue.highest_severity or "UNKNOWN", _SAMPLE_OCCURRENCE_SOURCE,
                issue.sample_message or "",
            )
        return [
            ContextLine(
                timestamp=r.get("timestamp") or "unknown",
                severity=r.get("severity") or "UNKNOWN",
                source=os.path.basename(r.get("source") or "") or r.get("source") or "",
                message=r.get("message") or "",
                is_target=(r.get("id") == record.get("id")),
            )
            for r in rows
        ]

    def _context_lines_records(self, source_path: str, line_number: int) -> List[Dict]:
        # v4.9.149 (2026-09-07, AC per Gal: real logscan.log --
        # "context_lines: 301 records in 16.482s" logged on [MainThread],
        # 17s after "Issues: row clicked", the exact click->freeze gap).
        # Root cause: this method used to call
        # `self._search_service.context_lines(...)` directly, fully
        # synchronously, on whatever thread calls `_render_real_detail()`
        # -- the Qt UI thread, since it's reached from `itemClicked`. That
        # is EXACTLY the freeze v4.9.13 already root-caused and fixed for
        # Log Explorer's equivalent click path (see
        # context_lines_worker.py's own module docstring for that original
        # incident -- 47.175s blocking the UI thread, Windows marking the
        # window "(Not Responding)") -- but the fix was only ever applied
        # to explorer_view.py's `_context_lines_records()`. Issues view's
        # own detail panel (added after v4.9.13, for US-09/US-11's
        # clustered-issue click-through) grew its own separate
        # `_context_lines_for()` that called `context_lines()` directly
        # and was never updated to match. Same query, same
        # SearchService.context_lines() cost profile, same UI-thread
        # click handler shape -- there was never a reason for these two
        # views to behave differently here.
        #
        # Fix: mirror explorer_view.py's `_context_lines_records()`
        # exactly -- same ContextLinesWorker (a background QThread that
        # opens its own connection to the same on-disk db_path), same
        # nested-QEventLoop wait (so this call still returns
        # synchronously to its caller, but the actual SQL now runs off
        # the UI thread -- Qt's event loop keeps pumping while `loop.exec()`
        # waits, instead of the whole window going unresponsive), same
        # ":memory:" bypass (a worker thread opening its own connection to
        # ":memory:" would see a separate, empty database -- production
        # never hits this, only tests, which all use `:memory:` today),
        # and the same explicit deleteLater()-after-wait() care that
        # fixed v4.9.12's "SearchWorker already deleted" crash for
        # search_worker.py (that same race is just as possible here).
        if self._search_service.db_path == ":memory:":
            return self._search_service.context_lines(source_path, line_number)

        worker = ContextLinesWorker(self._search_service.db_path, source_path, line_number, self)
        outcome: Dict[str, object] = {}
        loop = QEventLoop(self)

        def _on_ok(records) -> None:
            outcome["records"] = records
            loop.quit()

        def _on_error(message: str) -> None:
            outcome["error"] = message
            loop.quit()

        worker.finished_ok.connect(_on_ok)
        worker.error.connect(_on_error)
        worker.start()
        loop.exec()
        worker.wait()
        worker.deleteLater()

        if "error" in outcome:
            logger.warning(
                "_context_lines_records: background lookup failed unexpectedly (%s) -- showing no surrounding context",
                outcome["error"],
            )
            return []
        return outcome["records"]

    def _render_placeholder_detail(self, issue) -> None:
        self._clear_detail()

        heading = QLabel(issue.signature)
        heading.setStyleSheet("font-weight: 700; font-size: 13pt;")
        self._detail_layout.addWidget(heading)

        fields = QLabel(f"Occurrences: {issue.occurrence_count}    Severity: {issue.severity}")
        # US-90 (2026-09-04): moved off a hardcoded inline color onto the
        # shared secondaryText style class (see theme.py's own docstring)
        # so this repaints correctly when dark mode is toggled.
        fields.setProperty("secondaryText", True)
        self._detail_layout.addWidget(fields)

        source_path_row = make_source_path_row(issue.source_path, testid_prefix="issue")
        self._detail_layout.addWidget(source_path_row)

        trace = sample_stack_trace(f"{issue.signature}: sample occurrence", issue.occurrence_count)
        stack_panel = StackTracePanel(trace, testid_prefix="issue")
        self._detail_layout.addWidget(stack_panel)

        context_lines = sample_context_lines(
            _SAMPLE_OCCURRENCE_TIMESTAMP,
            issue.severity,
            _SAMPLE_OCCURRENCE_SOURCE,
            f"{issue.signature}: sample occurrence",
        )
        context_panel = ContextLinesPanel(context_lines, testid_prefix="issue")
        self._detail_layout.addWidget(context_panel)

        self.detail_panel.setVisible(True)
