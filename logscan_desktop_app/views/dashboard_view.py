"""Overview Dashboard view (US-12 wireframe: nav-dashboard; US-15 builds
the real widgets).

Through v4.9.15 this was a permanent placeholder shell: `main_window.py`
constructed `DashboardView()` with no arguments at all, and Top Issues/
Active Alerts always showed US-13's fixed `sample_data.py` numbers no
matter what had actually been ingested -- the same gap US-09/US-10/US-11
closed for Issues/Alert Center back in v4.8 (see `detection_service.py`),
just never closed here.

US-15's AC1 names five widgets (Section 5.5 of the original plan):
volume over time, error rate trend, top issues, top sources, active
alerts. This view now shows all five with real data once any exists,
falling back to the same placeholder sample as before on a fresh install
(matching every other view's "loads even with placeholder data" contract
from US-13 AC2/US-15 test step 1).

**Interpretation call (source doc's own Section 5.5 widget table isn't in
this project -- see US-12 notes' "known gap" -- so this is a documented,
defensible reading, not a verbatim spec):** "error rate trend" is charted
as ERROR+FATAL record volume over time (same shape as "volume over time",
just severity-filtered), not a percentage/ratio of errors to total
volume. A ratio can mislead during quiet periods (10 errors out of 10
total records reads as "100% error rate", technically true but not the
"something's on fire" signal a ratio implies) -- a straight volume trend
is unambiguous and matches how Alert Center's own spike detection (US-10)
already thinks about "unusual ERROR/FATAL activity". Flagged here for Gal
to weigh in on if a true ratio is what he actually wants.

**Startup-freeze safety (the whole reason this docstring exists at this
length):** every widget here reads real data via `search_service`/
`detection_service` -- the exact same kind of synchronous SQL/clustering
work that froze the whole app on Gal's real ~2.8M-record database back in
v4.9.4/v4.9.5/v4.9.6 when it ran on the UI thread during startup. This
view is NEVER constructed with real services directly inside
`MainWindow.__init__()` -- see main_window.py's `_finish_lazy_construction()`/
`_on_startup_detection_ready()`, which extend `StartupDetectionWorker` to
also compute this view's four extra reads (top_sources, volume timestamps,
error-volume timestamps) on the SAME background thread as Issues'/Alerts'
own startup reads, then build the real DashboardView pre-seeded with all
of it. `initial_ranked`/`initial_alerts`/`initial_top_sources`/
`initial_volume`/`initial_error_volume` below are that seed -- consumed
exactly once, mirroring IssuesView's/AlertsView's own `initial_ranked`/
`initial_alerts` parameters (see their docstrings for the identical
reasoning). Only the NON-lazy MainWindow path (tests; never production,
which always uses `lazy=True` -- see main.py) constructs this view with
real services directly in `__init__`, since tests use tiny in-memory
databases where the synchronous read is instant.
"""

from __future__ import annotations

import time
from typing import Callable, List, Optional, Tuple

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QGroupBox, QLabel, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout, QWidget

from logscan_desktop_app.app_logging import get_logger
from logscan_desktop_app.dashboard_rebuild_worker import DashboardRebuildResult, DashboardRebuildWorker
from logscan_desktop_app.detection_service import DetectionService
from logscan_desktop_app.histogram_widget import HistogramWidget
from logscan_desktop_app.ingested_store import IngestedStore
from logscan_desktop_app.sample_data import ACTIVE_ALERTS, TOP_ISSUES
from logscan_desktop_app.search_service import SearchService, compute_histogram
from logscan_desktop_app.startup_detection_worker import DashboardStartupResult
from logscan_desktop_app.widgets import make_badge_row

logger = get_logger(__name__)

# Detection-side truncation note text is duplicated (not imported) from
# issues_view.py/alerts_view.py -- each view already keeps its own small
# copy of this exact wording rather than a cross-view import (see
# alerts_view.py's `_format_display_timestamp` docstring note on why);
# same convention continued here.
#
# US-91 (2026-09-04, AC per Gal: "remove all the texts notes in all the UI
# pages"): this is now the ENTIRE subtitle text (only shown when results
# are actually truncated), not appended after a generic descriptive
# sentence -- reworded from a mid-sentence fragment (" (Based on ...)")
# into a standalone sentence accordingly. The generic "Real-time overview
# across every ingested record..." sentence that used to precede it is
# gone; this real, dynamic data-completeness signal is kept because it's
# functional information (results may not be complete), not decorative
# page-explainer text.
_TRUNCATED_NOTE = "Based on the most recent records -- more records exist than could be scanned at once."

# Navigation callback: (nav_key, explorer_filter_kwargs_or_None) -> None.
# Wired up by MainWindow (see `_dashboard_navigate()`), so a click here can
# both switch views AND, for Explorer, apply a specific filter -- see
# ExplorerView.apply_external_filter()'s own docstring for the filter
# dict's shape (severities/sources/since/until/query, all optional).
NavigateCallback = Callable[[str, Optional[dict]], None]

# Qt.ItemDataRole.UserRole -- stashing the real source path on each Top
# Sources row (make_badge_row()'s own label text is the full path already,
# but reading it back out of a QLabel inside a composite item widget is
# fragile; storing it directly on the QListWidgetItem is not).
_SOURCE_ITEM_ROLE = Qt.ItemDataRole.UserRole

# v4.9.140 (AC per Gal: "the missing data from sqlite after app ui is
# restarting or closed and then open and all the imports are gone while
# they have been imported"): investigated against two fresh, real
# logscan.log captures from exactly this scenario -- confirmed the SQLite
# data was never actually touched (`distinct_sources: 15205 sources`
# right after the restart, and every previously-imported file still
# recognized as "already-imported, unchanged" by its content hash) -- but
# `StartupDetectionWorker` (main_window.py's lazy-startup background
# thread that computes Issues/Alert Center/Dashboard's real numbers) was
# STILL running 7+ minutes after that restart in Gal's own log (its own
# `ensure_context_lines_index` bootstrap step alone took 362.044s on his
# now ~9M+-record database), with no "StartupDetectionWorker: computed
# ..." completion line anywhere in the whole capture. Gal's own
# navigation log shows him opening Dashboard (the default view) right
# after restart, leaving after ~2s, then checking it again ~2 minutes
# later and leaving again just as fast -- exactly what you'd expect from
# someone looking at a page that still shows US-13's fixed placeholder
# sample (Top Issues/Active Alerts populated with fabricated-looking
# numbers, no subtitle, no "loading" wording anywhere) and concluding
# their real data is gone, when it's actually just not rendered yet.
# `initial_loading` (below) distinguishes THIS specific case -- the lazy
# pre-swap window on an app that already has real data -- from the
# genuinely-empty-database placeholder (US-13/US-15's original, correct,
# disclosed "preview with sample data" design, unchanged): see
# `_render_placeholder()`'s own branch and
# claude/v4.9.140-startup-loading-state-notes.md for the full writeup.
_LOADING_MESSAGE = (
    "Loading your dashboard… this can take a few minutes on a large "
    "database. Your imported logs are safe -- nothing has been lost."
)


class DashboardView(QWidget):
    """Placeholder mode (no detection_service, or nothing ingested yet):
    the same fixed US-13 sample as always -- UNLESS `initial_loading=True`
    (v4.9.140), which means real data almost certainly exists already and
    just hasn't been fetched yet (see `_LOADING_MESSAGE`'s own comment
    above), so a neutral loading state is shown instead of the sample.
    Real mode: five live widgets over whatever's actually been ingested,
    refreshed automatically on every `IngestedStore.resultsChanged` (new
    file finishes storing), same as Explorer/Issues/Alerts."""

    def __init__(
        self,
        search_service: Optional[SearchService] = None,
        detection_service: Optional[DetectionService] = None,
        store: Optional[IngestedStore] = None,
        parent: QWidget = None,
        on_navigate: Optional[NavigateCallback] = None,
        initial_ranked=None,
        initial_alerts=None,
        initial_top_sources: Optional[List[Tuple[str, int]]] = None,
        initial_volume: Optional[Tuple[List[str], bool]] = None,
        initial_error_volume: Optional[Tuple[List[str], bool]] = None,
        initial_loading: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("view-dashboard")
        self._search_service = search_service
        self._detection_service = detection_service
        self._on_navigate = on_navigate
        # v4.9.140: only ever True at the one lazy-placeholder call site in
        # main_window.py (`DashboardView(initial_loading=True)`) -- see
        # `_LOADING_MESSAGE`'s own comment above for why this needs to be
        # its own explicit flag rather than being inferred from
        # `search_service is None` (that's also true for a hypothetical
        # future no-args caller, and inferring intent from absence is
        # exactly the kind of guess this project's "never fabricate"
        # discipline avoids -- an explicit flag says what's actually true).
        self._initial_loading = initial_loading
        # Seeds consumed exactly once on the first real `_rebuild()` --
        # see module docstring and IssuesView's `initial_ranked` for why.
        self._seed_ranked = initial_ranked
        self._seed_alerts = initial_alerts
        self._seed_top_sources = initial_top_sources
        self._seed_volume = initial_volume
        self._seed_error_volume = initial_error_volume
        # US-84 (2026-09-03, real evidence -- see _rebuild()'s own updated
        # docstring for the full root-cause writeup): same reentrancy-guard
        # pair as AlertsView's `_evaluating`/`_rebuild_pending`
        # (v4.9.37/v4.9.116) and ExplorerView's `_search_in_flight`/
        # `_search_pending_rerun` (v4.9.116) -- coalesces any rebuild
        # trigger that lands while one is already in flight into exactly
        # one follow-up rebuild with the latest data, instead of letting it
        # start a second, nested one.
        self._rebuilding = False
        self._rebuild_pending = False
        # Live reference to the in-flight DashboardRebuildWorker, same
        # purpose/precedent as ExplorerView's `_current_search_worker` --
        # not required for correctness (QObject parent=self already keeps
        # it alive), just keeps it inspectable.
        self._current_rebuild_worker = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)

        self.title = QLabel("Overview Dashboard")
        self.title.setObjectName("dashboard-title")
        self.title.setProperty("viewTitle", True)
        layout.addWidget(self.title)

        self.subtitle = QLabel()
        self.subtitle.setObjectName("dashboard-subtitle")
        self.subtitle.setProperty("viewSubtitle", True)
        self.subtitle.setWordWrap(True)
        layout.addWidget(self.subtitle)

        # ---- Volume over time ----
        volume_box = QGroupBox("Volume Over Time")
        volume_box.setObjectName("dashboard-volume")
        volume_layout = QVBoxLayout(volume_box)
        self.volume_histogram = HistogramWidget(testid_prefix="dashboard-volume")
        self.volume_histogram.rangeSelected.connect(
            lambda since, until: self._navigate("explorer", {"since": since, "until": until})
        )
        volume_layout.addWidget(self.volume_histogram)
        self.volume_link_button = QPushButton("View in Log Explorer →")
        self.volume_link_button.setObjectName("dashboard-volume-link")
        self.volume_link_button.setProperty("stackToggle", True)
        self.volume_link_button.clicked.connect(lambda: self._navigate("explorer", {"since": None, "until": None}))
        volume_layout.addWidget(self.volume_link_button)
        layout.addWidget(volume_box)

        # ---- Error rate trend (see module docstring's "Interpretation
        # call" -- ERROR+FATAL volume over time, not a ratio) ----
        error_box = QGroupBox("Error Rate Trend (ERROR/FATAL volume)")
        error_box.setObjectName("dashboard-error-rate")
        error_layout = QVBoxLayout(error_box)
        self.error_histogram = HistogramWidget(testid_prefix="dashboard-error-rate")
        self.error_histogram.rangeSelected.connect(
            lambda since, until: self._navigate(
                "explorer", {"severities": ("ERROR", "FATAL"), "since": since, "until": until}
            )
        )
        error_layout.addWidget(self.error_histogram)
        self.error_link_button = QPushButton("View in Log Explorer →")
        self.error_link_button.setObjectName("dashboard-error-rate-link")
        self.error_link_button.setProperty("stackToggle", True)
        self.error_link_button.clicked.connect(
            lambda: self._navigate("explorer", {"severities": ("ERROR", "FATAL"), "since": None, "until": None})
        )
        error_layout.addWidget(self.error_link_button)
        layout.addWidget(error_box)

        # ---- Top issues (deep-links to Issues) ----
        top_issues_box = QGroupBox("Top Issues")
        top_issues_box.setObjectName("dashboard-top-issues")
        top_issues_layout = QVBoxLayout(top_issues_box)
        self.top_issues_list = QListWidget()
        self.top_issues_list.setObjectName("dashboard-top-issues-list")
        self.top_issues_list.itemClicked.connect(lambda _item: self._navigate("issues", None))
        top_issues_layout.addWidget(self.top_issues_list)
        layout.addWidget(top_issues_box)

        # ---- Top sources (deep-links to Explorer, filtered to that one
        # source -- AC1's own new widget, no placeholder precedent) ----
        top_sources_box = QGroupBox("Top Sources")
        top_sources_box.setObjectName("dashboard-top-sources")
        top_sources_layout = QVBoxLayout(top_sources_box)
        self.top_sources_list = QListWidget()
        self.top_sources_list.setObjectName("dashboard-top-sources-list")
        self.top_sources_list.itemClicked.connect(self._on_top_source_clicked)
        top_sources_layout.addWidget(self.top_sources_list)
        layout.addWidget(top_sources_box)

        # ---- Active alerts (deep-links to Alert Center) ----
        active_alerts_box = QGroupBox("Active Alerts")
        active_alerts_box.setObjectName("dashboard-active-alerts")
        active_alerts_layout = QVBoxLayout(active_alerts_box)
        self.active_alerts_list = QListWidget()
        self.active_alerts_list.setObjectName("dashboard-active-alerts-list")
        self.active_alerts_list.itemClicked.connect(lambda _item: self._navigate("alerts", None))
        active_alerts_layout.addWidget(self.active_alerts_list)
        layout.addWidget(active_alerts_box)

        layout.addStretch(1)

        if store is not None:
            store.resultsChanged.connect(self._rebuild)
        self._rebuild()

    # ---- navigation ----

    def _navigate(self, nav_key: str, explorer_filter: Optional[dict]) -> None:
        logger.info("Dashboard: navigating to %r (filter=%r)", nav_key, explorer_filter)
        if self._on_navigate is not None:
            self._on_navigate(nav_key, explorer_filter)

    def _on_top_source_clicked(self, item: QListWidgetItem) -> None:
        source = item.data(_SOURCE_ITEM_ROLE)
        self._navigate("explorer", {"sources": {source}} if source else None)

    # ---- rebuild ----

    def _has_real_data(self) -> bool:
        return (
            self._search_service is not None
            and self._detection_service is not None
            and self._search_service.has_any_records()
        )

    def _rebuild(self) -> None:
        # US-84 (2026-09-03, real evidence, per Gal: three routine-
        # monitoring py-spy dumps he sent unprompted). Through v4.9.128,
        # `_fetch_live_bundle()` below blocked this method via a nested
        # `QEventLoop` (the v4.9.21 fix documented below), which does keep
        # Qt processing paint/input events -- but a nested loop pumping
        # events also lets a QUEUED "next file finished ingesting" signal
        # get processed WHILE this method is still waiting on its own
        # worker, reentering `_rebuild()` from inside that same nested
        # loop. A live py-spy dump caught exactly that: the main thread's
        # call stack five `_fetch_live_bundle`/`_rebuild`/`add_result`
        # frames deep (Dashboard -> Dashboard -> Explorer -> Issues ->
        # Dashboard), each one waiting on its OWN background worker,
        # stacked instead of queued. `DashboardRebuildWorker.run()` itself
        # also got real, evidenced slower over the same session (a single
        # rebuild logged at 258.045s, driven by `ranked_issues()`/
        # `active_alerts()`'s 200,000-row detection passes and the
        # pre-US-84 `top_sources()` -- see
        # claude/us-84-dashboard-rebuild-slowness-notes.md) -- the SLOWER
        # a rebuild gets, the LONGER its nested loop stays open pumping
        # events, the MORE further "file finished" signals it has a chance
        # to reenter on, a vicious cycle entirely explained by this
        # reentrancy, independent of any one query's own cost.
        #
        # This exact class of bug, and this exact fix, already has two
        # precedents in this codebase: AlertsView's `_rebuild()`
        # (v4.9.37's `self._evaluating`/`self._rebuild_pending` guard,
        # then v4.9.116's full conversion to fire-and-forget) and
        # ExplorerView's `_run_search()` (v4.9.116, whose own comment
        # discloses a real py-spy dump once caught SIX nested search
        # QEventLoops stacked this same way). This view and IssuesView
        # were the two `_rebuild()`s left on the older, blocking shape --
        # both converted together under US-84, following the identical
        # pattern: `_rebuild()` now only ever decides what to do NEXT and
        # returns immediately; `self._rebuilding`/`self._rebuild_pending`
        # guard against a second worker ever starting while one is already
        # in flight, coalescing any trigger that lands in the meantime
        # into exactly one follow-up rebuild once the in-flight one
        # finishes -- `_finish_rebuild()` below is where that follow-up,
        # and the actual widget rendering, now happens.
        if not self._has_real_data():
            self._render_placeholder()
            return

        if self._rebuilding:
            self._rebuild_pending = True
            return

        started = time.perf_counter()

        # v4.9.21 (AC per Gal: "we need to find a solution for the long
        # time waiting for db savings to finish till the UI return to be
        # responsive" -- then, pointed directly at this view: "the
        # rebuiled of the dsshboard_view takes a lot of time"). His real
        # log showed `Dashboard: rebuilt in %.3fs` entries as high as
        # 21.509s, once per ingested file, because all FIVE reads below
        # used to run synchronously, back to back, on the UI thread. When
        # at least one of them still needs a live read (i.e. this isn't a
        # startup call being fully seeded), they're now fetched TOGETHER
        # in one background-thread pass (`DashboardRebuildWorker`, which
        # mirrors `StartupDetectionWorker`'s already-proven "one thread,
        # one connection, several reads" bundling -- see that worker's own
        # module docstring) instead of one query at a time on the UI
        # thread.
        need_live = (
            self._seed_ranked is None
            or self._seed_alerts is None
            or self._seed_top_sources is None
            or self._seed_volume is None
            or self._seed_error_volume is None
        )
        if need_live:
            self._rebuilding = True
            self._start_live_fetch(started)
            return

        # Fully seeded (the very first call, right after startup detection
        # handed every seed in at once) -- no worker needed at all, render
        # immediately, same as before US-84.
        self._finish_rebuild(None, started, fetch_failed=False)

    def _start_live_fetch(self, started: float) -> None:
        # Same ":memory:" bypass every other worker call site in this
        # project uses (Explorer's _run_search()/_context_lines_records(),
        # IssuesView's/AlertsView's own live fetch) -- a worker thread
        # opening its own connection to ":memory:" would see a separate,
        # empty database. Production never hits this; only tests use
        # ":memory:". Still synchronous by design (no thread involved at
        # all), but now also routes through `_finish_rebuild()` like every
        # other exit, rather than returning a value directly.
        if self._search_service.db_path == ":memory:":
            live = DashboardRebuildResult(
                ranked=self._detection_service.ranked_issues(),
                alerts=self._detection_service.active_alerts(),
                dashboard=DashboardStartupResult(
                    top_sources=self._search_service.top_sources(),
                    volume=self._search_service.timestamps_for_volume(),
                    error_volume=self._search_service.timestamps_for_volume(severities=("ERROR", "FATAL")),
                ),
            )
            self._finish_rebuild(live, started, fetch_failed=False)
            return

        # US-84 (2026-09-03): genuinely non-blocking now, same conversion
        # as AlertsView's `_start_evaluate()`/ExplorerView's
        # `_start_search()` -- the worker is started and this method
        # returns immediately; `_on_ok`/`_on_error` below (connected to
        # the worker's signals) are what actually finish the rebuild,
        # whenever the background thread gets there, via
        # `_finish_rebuild()`. Through v4.9.128 this instead blocked via a
        # nested `QEventLoop` (`loop.exec()`) -- see `_rebuild()`'s own
        # docstring for the real reentrancy bug that caused, evidenced by
        # a live py-spy dump.
        worker = DashboardRebuildWorker(self._search_service.db_path, self)

        def _on_ok(result: DashboardRebuildResult) -> None:
            self._finish_rebuild(result, started, fetch_failed=False)

        def _on_error(message: str) -> None:
            logger.warning(
                "Dashboard: background rebuild failed unexpectedly (%s) -- leaving previous view unchanged",
                message,
            )
            self._finish_rebuild(None, started, fetch_failed=True)

        worker.finished_ok.connect(_on_ok)
        worker.error.connect(_on_error)
        # Same "fire and forget" QThread shape as ExplorerView's
        # _start_search()/AlertsView's _start_evaluate() (see either's own
        # v4.9.116 comment) -- nothing after start() below ever touches
        # `worker` again, so `finished -> deleteLater()` is safe here too.
        worker.finished.connect(worker.deleteLater)
        self._current_rebuild_worker = worker
        worker.start()

    def _finish_rebuild(
        self, live: Optional[DashboardRebuildResult], started: float, fetch_failed: bool
    ) -> None:
        """Shared completion path for every rebuild exit -- the fully-
        seeded synchronous case, the `:memory:` synchronous test path, and
        every real-worker outcome (success/failure) all funnel through
        here exactly once (see `_rebuild()`'s own US-84 docstring for
        why). Renders the five widgets, then loops back into another
        `_rebuild()` if a new trigger landed while this one was still in
        flight -- the same "latest data always wins, never stacks"
        contract this project's other converted `_rebuild()`s (AlertsView,
        ExplorerView's `_run_search()`) already provide, now trivial since
        `_rebuild()` always returns immediately: there is no stack frame
        for a follow-up call to pile onto."""
        self._rebuilding = False

        if fetch_failed:
            # Background computation failed (already logged in
            # _start_live_fetch()'s _on_error) -- leave whatever was
            # already on screen rather than risk rendering a half-updated
            # widget set built from a mix of stale seeds and nothing else.
            # Deliberately does NOT touch self._seed_* -- an unconsumed
            # seed stays available for the next successful rebuild.
            if self._rebuild_pending:
                self._rebuild_pending = False
                self._rebuild()
            return

        if self._seed_ranked is not None:
            ranked, ranked_truncated = self._seed_ranked
            self._seed_ranked = None
        else:
            ranked, ranked_truncated = live.ranked

        if self._seed_alerts is not None:
            alerts, alerts_truncated = self._seed_alerts
            self._seed_alerts = None
        else:
            alerts, alerts_truncated = live.alerts

        if self._seed_top_sources is not None:
            top_sources = self._seed_top_sources
            self._seed_top_sources = None
        else:
            top_sources = live.dashboard.top_sources

        if self._seed_volume is not None:
            volume_timestamps, volume_truncated = self._seed_volume
            self._seed_volume = None
        else:
            volume_timestamps, volume_truncated = live.dashboard.volume

        if self._seed_error_volume is not None:
            error_timestamps, error_truncated = self._seed_error_volume
            self._seed_error_volume = None
        else:
            error_timestamps, error_truncated = live.dashboard.error_volume

        truncated = ranked_truncated or alerts_truncated or volume_truncated or error_truncated
        # US-91: no more generic descriptive sentence -- the subtitle now
        # only ever shows something when there's real, functional
        # information to convey (a truncation warning), and is otherwise
        # left empty/hidden.
        self.subtitle.setText(_TRUNCATED_NOTE if truncated else "")
        self.subtitle.setVisible(truncated)
        self.title.setText("Overview Dashboard")

        self.volume_histogram.set_buckets(compute_histogram([{"timestamp": t} for t in volume_timestamps]))
        self.error_histogram.set_buckets(compute_histogram([{"timestamp": t} for t in error_timestamps]))

        self.top_issues_list.clear()
        for issue_score in ranked[:5]:
            issue = issue_score.issue
            label = issue.error_type or issue.sample_message or "(unrecognized format)"
            item = QListWidgetItem()
            row = make_badge_row(
                issue.highest_severity or "UNKNOWN",
                label,
                meta=f"{issue.occurrence_count}x · score {issue_score.total:.0f}",
            )
            item.setSizeHint(row.sizeHint())
            self.top_issues_list.addItem(item)
            self.top_issues_list.setItemWidget(item, row)

        self.top_sources_list.clear()
        for source, count in top_sources:
            item = QListWidgetItem()
            item.setData(_SOURCE_ITEM_ROLE, source)
            row = make_badge_row("INFO", source, meta=f"{count:,} record{'s' if count != 1 else ''}")
            item.setSizeHint(row.sizeHint())
            self.top_sources_list.addItem(item)
            self.top_sources_list.setItemWidget(item, row)

        self.active_alerts_list.clear()
        for event in alerts[:5]:
            item = QListWidgetItem()
            description = f"Error volume spike — {event.group_key}"
            row = make_badge_row("Triggered", description, meta=f"{event.current_count} errors")
            item.setSizeHint(row.sizeHint())
            self.active_alerts_list.addItem(item)
            self.active_alerts_list.setItemWidget(item, row)

        elapsed = time.perf_counter() - started
        level = logger.warning if elapsed > 1.0 else logger.info
        level("Dashboard: rebuilt in %.3fs (%d issues, %d sources, %d alerts, truncated=%s)",
              elapsed, len(ranked), len(top_sources), len(alerts), truncated)

        if self._rebuild_pending:
            self._rebuild_pending = False
            self._rebuild()

    def _render_placeholder(self) -> None:
        self.title.setText("Overview Dashboard")
        self.volume_histogram.set_buckets([])
        self.error_histogram.set_buckets([])
        self.top_sources_list.clear()

        if self._initial_loading:
            # v4.9.140: real data almost certainly already exists (this is
            # the lazy pre-swap window, not a fresh install) -- show that
            # honestly instead of US-13's fixed sample, which looked
            # exactly like "your real data is gone" to Gal on a restart
            # where the background computation legitimately took several
            # minutes. See _LOADING_MESSAGE's own comment for the evidence.
            self.subtitle.setText(_LOADING_MESSAGE)
            self.subtitle.setVisible(True)
            self.top_issues_list.clear()
            self.active_alerts_list.clear()
            return

        # US-91: placeholder mode has no real truncation concept -- nothing
        # functional to show here, so the subtitle stays empty/hidden
        # rather than carrying a generic descriptive sentence.
        self.subtitle.setText("")
        self.subtitle.setVisible(False)

        self.top_issues_list.clear()
        for issue in TOP_ISSUES:
            item = QListWidgetItem()
            row = make_badge_row(issue.severity, f"{issue.signature}", meta=f"{issue.occurrence_count}x")
            item.setSizeHint(row.sizeHint())
            self.top_issues_list.addItem(item)
            self.top_issues_list.setItemWidget(item, row)

        self.active_alerts_list.clear()
        for alert in ACTIVE_ALERTS:
            item = QListWidgetItem()
            row = make_badge_row(alert.status, alert.description)
            item.setSizeHint(row.sizeHint())
            self.active_alerts_list.addItem(item)
            self.active_alerts_list.setItemWidget(item, row)
