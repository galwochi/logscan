"""Main window: the navigation shell itself (US-13).

Left sidebar with four nav buttons + a QStackedWidget holding the four
views, mirroring the US-12 wireframe's sidebar 1:1 -- same four labels,
same order, same nav badge counts (nav-testid names carried over as Qt
objectNames so this shell can be driven by name in tests the same way
the HTML wireframe was driven by data-testid in Playwright).

Also carries the US-12 v2 design requirements (Gal, 2026-08-11; approved
for this shell in the same conversation): colorful theme, 12pt+
adjustable font (the A-/A+ control in the topbar), red/yellow/green
severity colors (see theme.py/widgets.py), and expandable stack traces
in the Explorer/Issues detail panels.

AC3 ("runs fully offline, no required network/cloud calls"): this
module, and every view it imports, contains no networking imports
(no `requests`, `urllib`, `socket`, `http.client`, `aiohttp`, or
`PySide6.QtNetwork`). See the package README's "Offline verification"
section for how this is checked.
"""

from typing import Dict, Optional

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QStatusBar,
    QVBoxLayout,
    QWidget,
)

from logscan_desktop_app import __build_date__, __version__, app_settings, theme
from logscan_desktop_app.alert_service import AlertService
from logscan_desktop_app.app_logging import default_log_dir, get_logger
from logscan_desktop_app.detection_service import DetectionService
from logscan_desktop_app.ingested_store import IngestedStore
from logscan_desktop_app.retention_worker import RetentionWorker
from logscan_desktop_app.sample_data import ACTIVE_ALERT_COUNT, TOTAL_ISSUE_COUNT
from logscan_desktop_app.search_service import SearchService
from logscan_desktop_app.startup_detection_worker import StartupDetectionWorker
from logscan_desktop_app.views.add_logs_view import AddLogsView
from logscan_desktop_app.views.alerts_view import AlertsView
from logscan_desktop_app.views.dashboard_view import _LOADING_MESSAGE, DashboardView
from logscan_desktop_app.views.explorer_view import ExplorerView
from logscan_desktop_app.views.issues_view import IssuesView

logger = get_logger(__name__)

# v4.9.20 (Gal: "need to fix the counters of issues and alert center"):
# the "(N)" part of the Issues/Alert Center nav labels used to be baked
# into NAV_ITEMS below at import time from these same two placeholder
# constants -- and then NEVER updated again, no matter what was actually
# ingested, because nothing ever touched `self.nav_buttons[...].setText()`
# after the sidebar was first built. IssuesView/AlertsView's own titles
# (right above their real lists) always showed the correct live count --
# only the sidebar badge was stuck. `_NAV_BADGE_PREFIX` is the "label
# without a count" half of each entry, shared by NAV_ITEMS' initial text
# below (so the placeholder-mode number still shows correctly before any
# real data exists) and `_set_nav_badge()` (so every later real update
# reuses the exact same prefix instead of a second hand-typed copy that
# could drift out of sync).
_NAV_BADGE_PREFIX = {
    "issues": "\U0001F41E  Issues",
    "alerts": "\U0001F514  Alert Center",
}

# 2026-09-08 (real incident -- see retention_worker.py's own module
# docstring and claude/2026-09-08-enforce-retention-never-called-disk-
# full-notes.md for the full writeup; Gal's explicit choice when asked:
# "13 gb disk space, both"): how often MainWindow spawns a RetentionWorker
# independent of whether anything is actively importing. This is
# deliberately a much LONGER cadence than the opportunistic, per-chunk
# check `insert_many()` now also does during active ingest (store.py's
# `_RETENTION_CHECK_COOLDOWN_SECONDS`, 60s) -- this one's job is just the
# backstop cases that check can never see (the 30-day age cutoff, and
# disk pressure building up from sources OTHER than LogScan's own
# imports while nothing is actively ingesting at all), not to race the
# in-ingest check. 30 minutes is frequent enough that "disk got low while
# the app just sat open" gets caught well within a normal work session,
# without adding meaningful background load.
_RETENTION_TIMER_INTERVAL_MS = 30 * 60 * 1000

# (nav key, object name, view index, button label) -- one row per nav item,
# in the exact order the wireframe uses (dashboard, explorer, issues,
# alerts), plus Add Logs (AC per Gal 2026-08-11: drag-and-drop/browse file
# upload, its own dedicated screen) appended last. Keeping this as one
# ordered table, rather than hand-wired buttons, is what guarantees the
# sidebar order can't drift out of sync with the QStackedWidget page order.
NAV_ITEMS = [
    ("dashboard", "nav-dashboard", f"\U0001F4CA  Overview Dashboard"),
    ("explorer", "nav-explorer", f"\U0001F50D  Log Explorer"),
    ("issues", "nav-issues", f"{_NAV_BADGE_PREFIX['issues']} ({TOTAL_ISSUE_COUNT})"),
    ("alerts", "nav-alerts", f"{_NAV_BADGE_PREFIX['alerts']} ({ACTIVE_ALERT_COUNT})"),
    ("add-logs", "nav-add-logs", f"\U0001F4C1  Add Logs"),
]


def _make_loading_placeholder(text: str) -> QWidget:
    """v4.9.140 (AC per Gal: "the missing data from sqlite after app ui is
    restarting ... all the imports are gone while they have been
    imported"): stand-in for Issues/Alert Center during MainWindow's lazy
    startup window (see `__init__`'s `lazy` docstring), replacing a bare
    `QWidget()` -- correct in that it never showed fabricated data, but a
    totally blank page with zero indication anything is still loading
    looks exactly like "there's nothing here" to someone who doesn't know
    `StartupDetectionWorker` is still computing in the background. Real
    evidence this window can be long, not instant, on a large database:
    a fresh logscan.log from Gal showed the worker's own
    `ensure_context_lines_index` bootstrap step alone taking 362.044s,
    with no "StartupDetectionWorker: computed ..." completion line
    anywhere in a 7+-minute capture -- see dashboard_view.py's
    `_LOADING_MESSAGE` (reused here, same wording) for the full writeup
    and claude/v4.9.140-startup-loading-state-notes.md."""
    widget = QWidget()
    layout = QVBoxLayout(widget)
    label = QLabel(text)
    label.setWordWrap(True)
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    layout.addWidget(label)
    return widget


class MainWindow(QMainWindow):
    """The app's top-level window: topbar + sidebar nav + stacked view area."""

    def __init__(self, db_path: Optional[str] = None, lazy: bool = False) -> None:
        """`db_path` overrides where the persistent search index (US-14)
        lives -- defaults to None, which SearchService resolves to the
        real per-user location (see search_service.default_db_path()).
        Tests override this to an isolated in-memory database via
        tests/conftest.py's autouse fixture, rather than every test
        passing db_path explicitly, so this stays a normal zero-arg
        `MainWindow()` at every existing call site.

        `lazy` (added v4.9.5, default False -- every existing call site,
        test or otherwise, is completely unaffected unless it opts in):
        ExplorerView/IssuesView/AlertsView each run a real, synchronous
        database read as part of their OWN `__init__` (Explorer's default
        `_run_search()`, Issues' `ranked_issues()`, Alerts'
        `active_alerts()`) -- fine against a small database, but Gal
        reported the app going completely silent on launch (v4.9.4) even
        AFTER the WAL-bloat fix landed, and his real database had grown to
        ~2.8 million records / 3.57GB by then: those three synchronous
        reads, run back to back before this constructor even returns (and
        so before `window.show()` in main.py's `run()` can paint
        anything), were apparently now slow enough on his real disk to
        make the WHOLE WINDOW take minutes to first appear, not just a
        search after the window's already open. When `lazy=True`,
        Explorer/Issues/Alerts are built as lightweight empty placeholder
        `QWidget`s here instead, and the REAL views (with their real,
        synchronous data reads, completely unchanged internally) are
        constructed a moment later via `_finish_lazy_construction()`,
        scheduled with `QTimer.singleShot(0, ...)` -- a standard, one-shot,
        main-thread-only Qt idiom (NOT the recurring cross-thread QTimer
        pattern that caused v4.9.1's segfault, see that version's own
        writeup) that runs its callback on the very next event-loop
        iteration, i.e. right after the window has already been shown and
        painted with Dashboard visible. Only `main.py`'s real `run()` opts
        into this; every test keeps constructing `MainWindow()` (or
        `MainWindow(db_path=...)`) exactly as before, fully synchronous,
        fully deterministic, no event-loop pump required.

        v4.9.6 addendum: v4.9.5 alone only changed WHEN Issues'/Alerts'
        expensive reads run (from before the window shows to right after)
        -- not whether they still block the UI thread. Gal's own
        screenshots of v4.9.5 showed the window appearing (real progress)
        but then going "(Not Responding)" during exactly that deferred
        callback. `_finish_lazy_construction()` now starts a
        `StartupDetectionWorker` (see startup_detection_worker.py) to
        compute Issues'/Alerts' results on a background thread instead,
        and only builds those two real views once that worker reports
        back -- see `_on_startup_detection_ready()` below. Explorer is
        NOT covered by this -- its real view is still swapped in and still
        runs its own synchronous initial search on the UI thread exactly
        as in v4.9.5, a disclosed, deliberately out-of-scope gap for this
        round (see startup_detection_worker.py's module docstring for
        why)."""
        super().__init__()
        self.setObjectName("main-window")
        # Version visible in the title bar (2026-08-12, see __init__.py's
        # __version__ comment) -- so any future screenshot or bug report
        # makes the exact running build unambiguous, no more guessing
        # whether a fix has actually been picked up.
        self.setWindowTitle(f"LogScan v{__version__}")
        self.resize(1150, 760)
        self.font_scale = 1.0
        # US-90 (2026-09-04, AC per Gal: "add dark mode option in the app
        # UI" -- persisted across restarts, per Gal's own choice when
        # asked). Unlike font_scale above (which always resets to 100% on
        # every launch, by design), dark mode is loaded from the small
        # settings file app_settings.py manages -- see that module's own
        # docstring for why this is a plain JSON dotfile rather than
        # QSettings.
        self.dark_mode = app_settings.load_dark_mode()

        central = QWidget()
        central.setObjectName("central-widget")
        outer_layout = QVBoxLayout(central)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)

        # --- Topbar: search placeholder + adjustable text size (AC per
        # Gal 2026-08-11: "font size ... needs to be adjustable by the
        # user") ---
        topbar = QFrame()
        topbar.setObjectName("topbar")
        topbar_layout = QHBoxLayout(topbar)
        topbar_layout.setContentsMargins(16, 8, 16, 8)
        topbar_layout.setSpacing(10)

        # 2026-09-09: the "US-08 query syntax -- try it in Log Explorer" hint
        # that used to sit here was a leftover feature-announcement banner
        # from when the query language first shipped (US-08, 2026-08-xx) --
        # hardcoded, no dismiss mechanism, so it never went away. Gal
        # flagged it via screenshot as "old text at the top of each page"
        # (it's in the persistent topbar, so it showed above every view, not
        # just Log Explorer). Removed outright, same pattern as US-91's
        # removal of the generic per-page subtitle sentences.
        topbar_layout.addStretch(1)

        # AC per Gal 2026-08-12: "add ui logs folder in order to debug such
        # issues in UI" -- LogScan now writes its own diagnostic log file
        # (see app_logging.py) to ~/.logscan/logs/logscan.log; this button
        # is how Gal finds it without needing to know that path exists.
        self.open_logs_button = QPushButton("\U0001F4C2 Logs")
        self.open_logs_button.setObjectName("open-logs-folder")
        self.open_logs_button.setToolTip("Open the folder containing LogScan's diagnostic log file")
        self.open_logs_button.clicked.connect(self.open_logs_folder)
        topbar_layout.addWidget(self.open_logs_button)

        self.font_dec_button = QPushButton("A−")
        self.font_dec_button.setObjectName("font-dec")
        self.font_dec_button.clicked.connect(self.decrease_font)
        topbar_layout.addWidget(self.font_dec_button)

        self.font_scale_label = QLabel("100%")
        self.font_scale_label.setObjectName("font-scale-label")
        topbar_layout.addWidget(self.font_scale_label)

        self.font_inc_button = QPushButton("A+")
        self.font_inc_button.setObjectName("font-inc")
        self.font_inc_button.clicked.connect(self.increase_font)
        topbar_layout.addWidget(self.font_inc_button)

        # US-90 (2026-09-04, AC per Gal: "add dark mode option in the app
        # UI" -- placed in the topbar next to A-/A+, per Gal's own choice
        # when asked where it should live). One button, toggling between
        # a moon (currently light, click to go dark) and a sun (currently
        # dark, click to go light) -- same "icon shows what clicking it
        # DOES, not the current state" convention already used elsewhere
        # in this app (e.g. the sidebar collapse button's ◀/▶ arrows).
        self.dark_mode_button = QPushButton()
        self.dark_mode_button.setObjectName("dark-mode-toggle")
        self.dark_mode_button.clicked.connect(self.toggle_dark_mode)
        topbar_layout.addWidget(self.dark_mode_button)

        outer_layout.addWidget(topbar)

        # --- Body: sidebar + stacked view area ---
        body = QWidget()
        body_layout = QHBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)

        self.sidebar = QFrame()
        self.sidebar.setObjectName("sidebar")
        self._sidebar_expanded_width = 230
        self._sidebar_collapsed_width = 56
        self.sidebar.setFixedWidth(self._sidebar_expanded_width)
        sidebar_layout = QVBoxLayout(self.sidebar)
        sidebar_layout.setContentsMargins(0, 16, 0, 16)
        sidebar_layout.setSpacing(4)

        # v4.9.21 (Gal: "please also make all the bars and side bars
        # expandable and collapsible"): a header row (app label + a
        # collapse/expand toggle) mirroring the exact pattern Log
        # Explorer's "Record detail"/filter panels already use (see
        # explorer_view.py's `_toggle_detail_collapsed()`/
        # `_toggle_filter_panel_collapsed()`). Collapsed, the sidebar
        # shrinks to an icon-only strip (`_sidebar_collapsed_width`) --
        # each nav button's own emoji icon (the first "word" of its
        # NAV_ITEMS label) stays visible/clickable, only the text label
        # and count are hidden -- so navigation and the unread-count
        # badge's mere presence-vs-absence stay usable even collapsed;
        # hovering shows the full label via each button's tooltip.
        sidebar_header = QHBoxLayout()
        self.sidebar_app_label = QLabel("LogScan")
        self.sidebar_app_label.setObjectName("sidebar-app-label")
        self.sidebar_app_label.setStyleSheet("padding: 0 0 0 16px;")
        sidebar_header.addWidget(self.sidebar_app_label, stretch=1)

        self.sidebar_collapse_button = QPushButton("◀")
        self.sidebar_collapse_button.setObjectName("sidebar-collapse")
        self.sidebar_collapse_button.setToolTip("Collapse sidebar")
        self.sidebar_collapse_button.setFixedWidth(28)
        self.sidebar_collapse_button.clicked.connect(self._toggle_sidebar_collapsed)
        sidebar_header.addWidget(self.sidebar_collapse_button)
        sidebar_layout.addLayout(sidebar_header)
        sidebar_layout.addSpacing(12)

        self._sidebar_collapsed = False
        self._nav_full_labels: dict[str, str] = {}
        self.nav_buttons: dict[str, QPushButton] = {}
        for nav_key, object_name, label in NAV_ITEMS:
            self._nav_full_labels[nav_key] = label
            button = QPushButton(label)
            button.setObjectName(object_name)
            button.setCheckable(True)
            button.setToolTip(label)
            button.clicked.connect(lambda _checked, key=nav_key: self.go_to(key))
            sidebar_layout.addWidget(button)
            self.nav_buttons[nav_key] = button

        if lazy:
            # v4.9.140: NAV_ITEMS bakes TOTAL_ISSUE_COUNT/ACTIVE_ALERT_COUNT
            # (US-13's fixed sample numbers) into these two buttons' very
            # first label -- correct for the non-lazy path (tests), where
            # `_wire_nav_badge()` overwrites it with the real count before
            # this window is ever shown to anyone. In lazy mode (every real
            # launch, see main.py) that overwrite doesn't happen until
            # `StartupDetectionWorker` finishes, which real evidence shows
            # can now take several minutes on a large database (see
            # `_make_loading_placeholder()`'s own comment) -- so these fake
            # counts would otherwise sit on the sidebar, looking like real
            # numbers, for that whole window. Blank the count out (not a
            # different fake number) until the real one is known.
            for nav_key in ("issues", "alerts"):
                self._nav_full_labels[nav_key] = _NAV_BADGE_PREFIX[nav_key]
                self._apply_nav_button_text(nav_key)

        sidebar_layout.addStretch(1)
        body_layout.addWidget(self.sidebar)

        # Shared real-ingestion store (AC per Gal 2026-08-11): Add Logs
        # writes to it, Log Explorer reads from it via resultsChanged --
        # kept on MainWindow rather than a global so each MainWindow
        # instance (e.g. one per test) gets its own isolated store.
        self.ingested_store = IngestedStore(self)

        # Persistent, indexed, real search (US-14, 2026-08-12): Add Logs
        # writes every ingested record here (in addition to
        # ingested_store above); Log Explorer's search/filter/histogram
        # all read from here. See search_service.py's module docstring.
        self.search_service = SearchService(db_path=db_path)

        # 2026-09-08 (real incident, Gal: "13 gb disk space, both" -- see
        # retention_worker.py's own module docstring for the full
        # writeup): periodic half of the two-part retention fix. Kept as
        # an attribute (not a local variable) for the same reason as
        # `_startup_detection_worker` below -- so the running QThread
        # isn't garbage-collected mid-run, and so `closeEvent()` can find
        # and wait for it. `None` until the first tick actually starts one
        # -- checked by `_run_periodic_retention()`'s own reentrancy guard
        # and by `closeEvent()`.
        self._retention_worker: Optional[RetentionWorker] = None
        self._retention_timer = QTimer(self)
        self._retention_timer.setInterval(_RETENTION_TIMER_INTERVAL_MS)
        self._retention_timer.timeout.connect(self._run_periodic_retention)
        self._retention_timer.start()

        # Real Issues/Alert Center data (v4.8, 2026-08-12): US-09
        # clustering + US-11 ranking + US-10 spike detection, all read
        # from the exact same persisted records as search_service above
        # -- see detection_service.py's module docstring for why this
        # replaces the fixed sample_data both views showed through v4.7.
        self.detection_service = DetectionService(self.search_service)

        # US-16 (2026-08-16): the persisted alert-rule engine -- see
        # alert_service.py's own module docstring for why this is a
        # separate service from DetectionService above, rather than an
        # extension of it. Cheap to construct even against a huge
        # existing database: __init__ only touches the small, always-
        # empty-until-used alert_rules/alerts tables, never `log_records`
        # itself, so this is safe to build synchronously here exactly
        # like detection_service above.
        self.alert_service = AlertService(self.search_service, self.detection_service)

        self.stack = QStackedWidget()
        self.stack.setObjectName("view-stack")
        self._lazy = lazy
        if lazy:
            # v4.9.5: lightweight stand-ins -- swapped for the real,
            # data-backed views by _finish_lazy_construction() a moment
            # after the window is shown. See __init__'s `lazy` docstring
            # above for the full writeup.
            self._views = {
                # v4.9.140: `initial_loading=True` -- see DashboardView's
                # own docstring/`_LOADING_MESSAGE` for why this placeholder
                # needs to be visually distinct from both real data AND
                # US-13's fixed empty-database sample.
                "dashboard": DashboardView(initial_loading=True),
                "explorer": QWidget(),
                "issues": _make_loading_placeholder(_LOADING_MESSAGE),
                "alerts": _make_loading_placeholder(_LOADING_MESSAGE),
                "add-logs": AddLogsView(store=self.ingested_store, search_service=self.search_service),
            }
        else:
            self._views = {
                "dashboard": DashboardView(
                    search_service=self.search_service,
                    detection_service=self.detection_service,
                    store=self.ingested_store,
                    on_navigate=self._dashboard_navigate,
                ),
                "explorer": ExplorerView(search_service=self.search_service, store=self.ingested_store),
                "issues": IssuesView(
                    detection_service=self.detection_service,
                    search_service=self.search_service,
                    store=self.ingested_store,
                ),
                "alerts": AlertsView(
                    alert_service=self.alert_service,
                    search_service=self.search_service,
                    store=self.ingested_store,
                ),
                "add-logs": AddLogsView(store=self.ingested_store, search_service=self.search_service),
            }
            # v4.9.20: the non-lazy branch builds real Issues/Alerts views
            # directly (no `_swap_in_real_views()` involved, unlike every
            # lazy-mode path below) -- wire their live badge counts here so
            # this path gets the fix too, not just the lazy/real-app one.
            self._wire_nav_badge("issues", self._views["issues"])
            self._wire_nav_badge("alerts", self._views["alerts"])
        # Insertion order must match NAV_ITEMS order -- both are iterated
        # from the same table above so this can't silently drift.
        for nav_key, _object_name, _label in NAV_ITEMS:
            self.stack.addWidget(self._views[nav_key])
        body_layout.addWidget(self.stack, stretch=1)

        outer_layout.addWidget(body, stretch=1)

        self.setCentralWidget(central)

        status_bar = QStatusBar()
        status_bar.setObjectName("status-bar")
        status_bar.showMessage(
            f"Running fully offline — no network connection required.  "
            f"(LogScan v{__version__}, built {__build_date__})"
        )
        self.setStatusBar(status_bar)

        self.go_to("dashboard")
        self._apply_theme()

        if lazy:
            QTimer.singleShot(0, self._finish_lazy_construction)

    def _swap_in_real_views(self, real_views: Dict[str, QWidget]) -> None:
        """Shared by both the Explorer swap (immediate) and the Issues/
        Alerts swap (after the background worker reports back, or
        immediately for a fresh install with nothing ingested yet -- see
        callers below): replaces each named placeholder currently in
        `self.stack` with its real view, re-selecting the current nav
        target afterward if it was one of the pages just replaced (only
        reachable if the user navigated to a still-placeholder page before
        its real view was ready)."""
        current_nav_key = self.current_view_name()
        for nav_key, view in real_views.items():
            placeholder = self._views[nav_key]
            index = self.stack.indexOf(placeholder)
            self.stack.insertWidget(index, view)
            self.stack.removeWidget(placeholder)
            placeholder.deleteLater()
            self._views[nav_key] = view
            # v4.9.20: sidebar nav badge fix -- a no-op for dashboard/
            # explorer/add-logs (they have no `countChanged` signal at
            # all, see `_wire_nav_badge()`'s own guard), real for issues/
            # alerts on every path that swaps a real view in: the lazy
            # fresh-install path, the background-worker-ready path, and
            # the background-worker-error fallback path all go through
            # here, so this one call site covers all three at once.
            self._wire_nav_badge(nav_key, view)
        if current_nav_key in real_views:
            self.go_to(current_nav_key)

    def _wire_nav_badge(self, nav_key: str, view: QWidget) -> None:
        """v4.9.20 (Gal: "need to fix the counters of issues and alert
        center"): connects a real IssuesView/AlertsView's own
        `countChanged` signal to keep `self.nav_buttons[nav_key]`'s "(N)"
        in sync going forward, AND syncs it once immediately using the
        view's `current_count` attribute -- not the signal -- because
        `_rebuild()` already ran once during the view's own `__init__`
        (to render its very first state), before this connection could
        possibly have existed to catch that first emit. `current_count`
        is set synchronously in that same `_rebuild()` call, so reading it
        directly here is always accurate, never a stale pre-construction
        value. Silently does nothing for nav keys that aren't
        issues/alerts (dashboard/explorer/add-logs have no `countChanged`
        signal at all), so every call site above can call this
        unconditionally instead of needing its own nav_key filter."""
        if not hasattr(view, "countChanged"):
            return
        view.countChanged.connect(lambda count, key=nav_key: self._set_nav_badge(key, count))
        self._set_nav_badge(nav_key, view.current_count)

    def _set_nav_badge(self, nav_key: str, count: int) -> None:
        """Rewrites `self.nav_buttons[nav_key]`'s label with a fresh
        count, reusing the exact same prefix `NAV_ITEMS` used for that
        button's very first (placeholder) label -- see
        `_NAV_BADGE_PREFIX`'s own docstring for why that sharing matters."""
        self._nav_full_labels[nav_key] = f"{_NAV_BADGE_PREFIX[nav_key]} ({count})"
        self._apply_nav_button_text(nav_key)

    def _apply_nav_button_text(self, nav_key: str) -> None:
        """Renders `self._nav_full_labels[nav_key]` onto the actual
        button -- full text (icon + label + count) expanded, icon-only
        collapsed (see `_toggle_sidebar_collapsed()`). Kept as its own
        step, separate from wherever `_nav_full_labels[nav_key]` gets
        updated (NAV_ITEMS at construction, `_set_nav_badge()` later), so
        neither of those call sites needs to know or care whether the
        sidebar happens to be collapsed right now."""
        full_label = self._nav_full_labels[nav_key]
        button = self.nav_buttons[nav_key]
        button.setToolTip(full_label)
        if self._sidebar_collapsed:
            # NAV_ITEMS' own convention is "<emoji>  <text>" -- see that
            # table's docstring -- so the icon is simply everything before
            # the first double-space.
            button.setText(full_label.split("  ", 1)[0])
        else:
            button.setText(full_label)

    def _toggle_sidebar_collapsed(self) -> None:
        """Collapses the sidebar to an icon-only strip (still fully
        clickable/navigable) or expands it back -- v4.9.21 (Gal: "please
        also make all the bars and side bars expandable and collapsible"),
        the same request Log Explorer's filter/detail panels already
        satisfy with their own collapse toggles (see explorer_view.py's
        `_toggle_detail_collapsed()`/`_toggle_filter_panel_collapsed()`).
        """
        self._sidebar_collapsed = not self._sidebar_collapsed
        self.sidebar.setFixedWidth(
            self._sidebar_collapsed_width if self._sidebar_collapsed else self._sidebar_expanded_width
        )
        self.sidebar_app_label.setVisible(not self._sidebar_collapsed)
        self.sidebar_collapse_button.setText("▶" if self._sidebar_collapsed else "◀")
        self.sidebar_collapse_button.setToolTip("Expand sidebar" if self._sidebar_collapsed else "Collapse sidebar")
        for nav_key in self.nav_buttons:
            self._apply_nav_button_text(nav_key)
        logger.info("Sidebar %s", "collapsed" if self._sidebar_collapsed else "expanded")

    def _finish_lazy_construction(self) -> None:
        """v4.9.5: runs once, scheduled from __init__ via
        `QTimer.singleShot(0, ...)` when `lazy=True` -- fires on the very
        next event-loop iteration, i.e. after the window has already been
        shown and painted with Dashboard visible (Dashboard needs none of
        this). No re-styling needed for anything built here: `_apply_theme()`
        sets the stylesheet on the whole `QApplication`, which Qt applies
        to any widget added later automatically.

        Not calling this twice matters: it swaps `self._views` entries by
        nav key, so calling it again after the real views are already in
        place would try to build a second copy and orphan the first --
        `__init__` only ever schedules one call, and this method itself is
        not re-entrant/idempotent by design (mirrors every other "runs
        exactly once at startup" method in this class).

        v4.9.6: Explorer is swapped in immediately, right here -- it still
        runs its own synchronous initial search on the UI thread,
        unchanged from v4.9.5 (see __init__'s `lazy` docstring for why
        that's a disclosed, deliberately out-of-scope gap for this
        round). Issues/Alerts are handled differently: with nothing
        ingested yet, `ranked_issues()`/`active_alerts()` return instantly
        (placeholder mode), so they're built directly, same as Explorer.
        But once there's real data, building them here would run the same
        expensive synchronous reads v4.9.5 already showed freezing the UI
        -- so instead a `StartupDetectionWorker` is started to compute
        both results on a background thread, and Issues/Alerts stay as
        placeholders until `_on_startup_detection_ready()` (or
        `_on_startup_detection_error()`) builds and swaps them in."""
        self._swap_in_real_views(
            {"explorer": ExplorerView(search_service=self.search_service, store=self.ingested_store)}
        )

        if not self.search_service.has_any_records():
            # Fresh install / nothing ingested yet -- every method involved
            # (Issues'/Alerts' own two, plus Dashboard's four US-15
            # aggregate reads) returns instantly, no background thread
            # needed, same as Explorer above.
            self._swap_in_real_views(
                {
                    "dashboard": DashboardView(
                        search_service=self.search_service,
                        detection_service=self.detection_service,
                        store=self.ingested_store,
                        on_navigate=self._dashboard_navigate,
                    ),
                    "issues": IssuesView(
                        detection_service=self.detection_service,
                        search_service=self.search_service,
                        store=self.ingested_store,
                    ),
                    "alerts": AlertsView(
                        alert_service=self.alert_service,
                        search_service=self.search_service,
                        store=self.ingested_store,
                    ),
                }
            )
            return

        # Kept as an attribute (not a local variable) so it isn't garbage
        # collected mid-run -- same reasoning as AddLogsView's own
        # `_current_worker`/`_current_store_worker` attributes.
        self._startup_detection_worker = StartupDetectionWorker(self.search_service.db_path, self)
        self._startup_detection_worker.finished_ok.connect(self._on_startup_detection_ready)
        self._startup_detection_worker.error.connect(self._on_startup_detection_error)
        self._startup_detection_worker.start()

    def _on_startup_detection_ready(self, ranked_result, alerts_result, dashboard_result, alert_result) -> None:
        """`StartupDetectionWorker.finished_ok` handler (v4.9.6; extended
        2026-08-16 for US-15's Dashboard, extended again the same day for
        US-16's alert engine): builds the real DashboardView/IssuesView/
        AlertsView seeded with the results the background thread already
        computed, so THIS construction -- which must happen on the UI
        thread, widgets can't be built anywhere else -- never itself
        calls the expensive `ranked_issues()`/`active_alerts()`/
        Dashboard-aggregate/`AlertService.evaluate()` methods. Every later
        rebuild (`resultsChanged`, e.g. after the next file is ingested)
        calls those methods normally from then on -- see each view's own
        `initial_*` docstrings. `dashboard_result` is a
        `startup_detection_worker.DashboardStartupResult` (top_sources/
        volume/error_volume); `alert_result` is an `AlertStartupResult`
        (active/history) -- the background worker already ran
        `AlertService.evaluate()` once (on its OWN AlertService/connection)
        and committed the results, so `self.alert_service.list_active_alerts()`/
        `list_alert_history()` here would already be cheap, correct reads
        even without the seed -- it's passed through anyway so AlertsView's
        first render, like every other view's, never itself triggers a
        fresh computation."""
        self._swap_in_real_views(
            {
                "dashboard": DashboardView(
                    search_service=self.search_service,
                    detection_service=self.detection_service,
                    store=self.ingested_store,
                    on_navigate=self._dashboard_navigate,
                    initial_ranked=ranked_result,
                    initial_alerts=alerts_result,
                    initial_top_sources=dashboard_result.top_sources,
                    initial_volume=dashboard_result.volume,
                    initial_error_volume=dashboard_result.error_volume,
                ),
                "issues": IssuesView(
                    detection_service=self.detection_service,
                    search_service=self.search_service,
                    store=self.ingested_store,
                    initial_ranked=ranked_result,
                ),
                "alerts": AlertsView(
                    alert_service=self.alert_service,
                    search_service=self.search_service,
                    store=self.ingested_store,
                    initial_active=alert_result.active,
                    initial_history=alert_result.history,
                ),
            }
        )

    def _on_startup_detection_error(self, message: str) -> None:
        """`StartupDetectionWorker.error` handler (v4.9.6; extended
        2026-08-16 for Dashboard): the background computation itself
        failed outright (as opposed to just being slow) -- rather than
        leaving Dashboard/Issues/Alerts stuck on empty placeholders
        forever, fall back to building them the normal (synchronous,
        unseeded) way. Each view's own `_rebuild()` will call the real
        service methods itself and surface whatever the real problem is
        the same way it always has, instead of this failure being
        silently swallowed."""
        logger.warning("StartupDetectionWorker failed (%s) -- falling back to synchronous construction", message)
        self._swap_in_real_views(
            {
                "dashboard": DashboardView(
                    search_service=self.search_service,
                    detection_service=self.detection_service,
                    store=self.ingested_store,
                    on_navigate=self._dashboard_navigate,
                ),
                "issues": IssuesView(
                    detection_service=self.detection_service,
                    search_service=self.search_service,
                    store=self.ingested_store,
                ),
                "alerts": AlertsView(
                    alert_service=self.alert_service,
                    search_service=self.search_service,
                    store=self.ingested_store,
                ),
            }
        )

    def _run_periodic_retention(self) -> None:
        """`_retention_timer.timeout` handler (2026-09-08 -- see
        retention_worker.py's own module docstring for the full incident
        writeup). Reentrancy-guarded the same way every other periodic/
        rebuild-triggered worker in this project is (AlertsView._rebuild()'s
        `_evaluating`, DashboardView/IssuesView's `_rebuilding`): if a
        PREVIOUS tick's RetentionWorker is still running (a very large
        database's age-cutoff delete can genuinely take a while), this
        tick is simply skipped rather than starting a second, overlapping
        writer connection -- the next tick, 30 minutes later, tries again.
        Nothing here needs the result rendered anywhere -- unlike Alerts/
        Dashboard/Issues, retention has no UI of its own; the worker
        itself already logs what (if anything) it deleted."""
        if self._retention_worker is not None and self._retention_worker.isRunning():
            return
        self._retention_worker = RetentionWorker(self.search_service.db_path, self)
        self._retention_worker.finished_ok.connect(self._on_retention_finished)
        self._retention_worker.error.connect(self._on_retention_error)
        self._retention_worker.start()

    def _on_retention_finished(self, result) -> None:  # noqa: ARG002 -- already logged by the worker itself
        """`RetentionWorker.finished_ok` handler. Nothing to do here --
        purely a hook point for tests/future UI (e.g. a "last cleaned up
        at..." status line) to attach to without changing the worker
        itself; `RetentionWorker.run()` already logs the outcome."""
        return

    def _on_retention_error(self, message: str) -> None:
        """`RetentionWorker.error` handler: retention failing is never
        fatal to the app (same principle as the opportunistic in-ingest
        check's own try/except in store.py) -- just log it and let the
        next scheduled tick try again."""
        logger.warning("Periodic RetentionWorker failed (%s) -- will retry at the next scheduled check", message)

    def _dashboard_navigate(self, nav_key: str, explorer_filter: Optional[dict]) -> None:
        """US-15 AC3's deep-link entry point, passed into DashboardView as
        `on_navigate`: switches views via the normal `go_to()`, then --
        only when landing on Explorer with a real filter dict -- applies
        it via `ExplorerView.apply_external_filter()`. Kept as one small
        MainWindow-owned method rather than DashboardView reaching into
        `self._views["explorer"]` itself, so DashboardView stays decoupled
        from ExplorerView's concrete type (matches how every other cross-
        view interaction in this app is centralized in MainWindow, e.g.
        `go_to()` itself)."""
        self.go_to(nav_key)
        if nav_key == "explorer" and explorer_filter:
            explorer_view = self._views["explorer"]
            if hasattr(explorer_view, "apply_external_filter"):
                explorer_view.apply_external_filter(**explorer_filter)

    def go_to(self, nav_key: str) -> None:
        """Switch the visible view and sync the sidebar's checked button.

        This is the one method US-13's test step 2 ("click through all
        four main views and confirm each loads") exercises directly --
        see tests/test_shell_navigation.py.
        """
        if nav_key not in self._views:
            raise ValueError(f"Unknown nav target: {nav_key!r}")

        # v4.9.13 (AC per Gal: "add more logs for every step in the app
        # flow ... easy to understand and troubleshoot"). Navigation was
        # previously invisible in logscan.log entirely -- reconstructing
        # "what was Gal even looking at" during a bug report meant relying
        # purely on screenshots. Only logs an actual switch (from!=to), not
        # every call -- clicking the already-active nav button is a no-op
        # and shouldn't add log noise.
        try:
            previous = self.current_view_name()
        except RuntimeError:
            previous = None
        if previous != nav_key:
            logger.info("Navigated: %s -> %s", previous, nav_key)

        self.stack.setCurrentWidget(self._views[nav_key])
        for key, button in self.nav_buttons.items():
            button.setChecked(key == nav_key)

    def current_view_name(self) -> str:
        """The nav key of whichever view is currently visible."""
        current_widget = self.stack.currentWidget()
        for key, view in self._views.items():
            if view is current_widget:
                return key
        raise RuntimeError("No view is currently active — this should be unreachable.")

    # ---- Diagnostic logs folder (AC per Gal 2026-08-12) ----

    def open_logs_folder(self) -> None:
        """Opens ~/.logscan/logs/ (see app_logging.py) in the OS file
        browser. Creates the folder first if this is a fresh install and
        logging hasn't written anything yet, so the button never opens a
        "folder not found" error -- it'll just be empty until the next
        ingest or restart writes to logscan.log."""
        directory = default_log_dir()
        directory.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))

    # ---- Adjustable text size (AC per Gal 2026-08-11) ----
    # Mirrors the wireframe's A-/A+ control: --font-scale never drops
    # below 1.0 (100% is already the stated 12pt floor), and is capped at
    # 1.5x (150%). Qt stylesheets don't support live CSS custom
    # properties/calc(), so the whole app stylesheet is rebuilt and
    # reapplied on every change (see theme.build_stylesheet).

    def increase_font(self) -> None:
        self.font_scale = round(min(theme.FONT_SCALE_MAX, self.font_scale + theme.FONT_SCALE_STEP), 2)
        self._apply_theme()

    def decrease_font(self) -> None:
        self.font_scale = round(max(theme.FONT_SCALE_MIN, self.font_scale - theme.FONT_SCALE_STEP), 2)
        self._apply_theme()

    # ---- Dark mode (AC per Gal 2026-09-04) ----
    # Mirrors the A-/A+ control's own "flip the flag, rebuild/reapply the
    # whole app stylesheet" pattern immediately above -- dark mode is just
    # one more axis `theme.build_stylesheet()` bakes in, alongside
    # font_scale, so toggling it live-restyles every already-built widget
    # in the app exactly the same way clicking A+ already does, no
    # per-view code needed (see theme.py's own module docstring for the
    # one exception -- a handful of views' inline `setStyleSheet()` calls,
    # already moved onto this same mechanism via a shared property).
    def toggle_dark_mode(self) -> None:
        self.dark_mode = not self.dark_mode
        app_settings.save_dark_mode(self.dark_mode)
        self._apply_theme()
        logger.info("Dark mode %s", "enabled" if self.dark_mode else "disabled")

    def _apply_theme(self) -> None:
        nav_object_names = [object_name for _key, object_name, _label in NAV_ITEMS]
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(theme.build_stylesheet(self.font_scale, nav_object_names, dark_mode=self.dark_mode))
        self.font_scale_label.setText(f"{round(self.font_scale * 100)}%")
        self.font_dec_button.setEnabled(self.font_scale > theme.FONT_SCALE_MIN)
        self.font_inc_button.setEnabled(self.font_scale < theme.FONT_SCALE_MAX)
        self.dark_mode_button.setText("☀️ Light" if self.dark_mode else "\U0001F319 Dark")
        self.dark_mode_button.setToolTip("Switch to light mode" if self.dark_mode else "Switch to dark mode")

    def closeEvent(self, event) -> None:
        """Stop any in-flight Add Logs work before the window closes.

        Without this, closing the app mid-ingest of a large file would let
        Qt try to tear down the AddLogsView (and the QThread it owns)
        while that thread is still running -- a fatal "QThread: Destroyed
        while thread is still running" abort, not a graceful exit. This is
        the same underlying risk the Cancel button addresses (AC per Gal
        2026-08-12), just triggered by closing the window instead of
        clicking Cancel.

        Three things AddLogsView can have in flight, checked in order
        (updated 2026-08-12, v4.7, when storing moved to its own
        StoreWorker background thread -- see store_worker.py's module
        docstring):

        1. A StoreWorker (real file, the normal production case): safe to
           cancel-and-wait exactly like the parse worker below -- it's a
           real background thread, not something reentering this method.
        2. `_storing` with no StoreWorker: the ":memory:" test-only
           synchronous fallback (`AddLogsView._store_records_sync()`) --
           that loop calls `QApplication.processEvents()` on THIS thread,
           so a close-window click during it would re-enter this very
           method from inside that loop; closing `search_service`'s
           connection there, then returning control to the still-running
           loop, would use a closed connection. Simply not closing yet
           (event.ignore()) is a small, safe price -- clicking close
           again a moment later works normally. Never hit in production
           (default_db_path() always returns a real file, which always
           takes branch 1 instead).
        3. An IngestWorker (parse phase): cancel-and-wait, unchanged from
           before this fix.

        v4.9.6 adds a fourth: a `StartupDetectionWorker` may still be
        computing Issues'/Alerts' startup data on its own background
        thread (see `_finish_lazy_construction()`). It's short-lived and
        has no cancel mechanism (unlike the parse/store workers above --
        there's no meaningful "partial" ranked-issues-and-alerts result to
        keep), so this just waits for it to finish rather than trying to
        interrupt it -- closing the window is already a rare enough
        moment for this brief a wait to be an acceptable price for never
        risking the "QThread: Destroyed while thread is still running"
        abort every other worker in this method is also guarding
        against."""
        startup_worker = getattr(self, "_startup_detection_worker", None)
        if startup_worker is not None and startup_worker.isRunning():
            startup_worker.wait(30000)
        add_logs = self._views.get("add-logs")
        store_worker = getattr(add_logs, "_current_store_worker", None)
        if store_worker is not None and store_worker.isRunning():
            store_worker.request_cancel()
            store_worker.wait(5000)
        elif getattr(add_logs, "_storing", False):
            event.ignore()
            return
        worker = getattr(add_logs, "_current_worker", None)
        if worker is not None and worker.isRunning():
            worker.request_cancel()
            worker.wait(5000)
        # 2026-09-08: stop the periodic retention timer and wait for any
        # in-flight RetentionWorker -- same "never destroy a QThread while
        # it's still running" reasoning as every worker above (see
        # retention_worker.py's own module docstring for why this worker
        # exists at all). Stopping the timer first means no NEW tick can
        # start one while this wait is in progress.
        self._retention_timer.stop()
        if self._retention_worker is not None and self._retention_worker.isRunning():
            self._retention_worker.wait(5000)
        # Close the persistent search index's SQLite connection cleanly
        # (US-14) -- not strictly required (SQLite is fine with a process
        # just exiting), but leaves no dangling -wal/-shm sidecar files
        # from an unflushed WAL checkpoint.
        self.search_service.close()
        super().closeEvent(event)
