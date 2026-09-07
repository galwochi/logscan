"""Log Explorer view (US-12 wireframe: nav-explorer).

US-14 ("Implement log search / filter / timeline view"): real search,
filtering, and a time histogram over every ingested record, replacing the
US-13 shell placeholder search bar. Built on `SearchService` (US-07's
persistent Storage & Index + US-08's Query Language, wired together in
search_service.py) rather than the in-memory `IngestedStore` directly --
that's what makes filtering/searching work across ALL ingested records
(not just what's rendered in the table), and across app restarts (records
now persist in a real SQLite database, which they didn't before US-14).

Layout reconciles two things Gal separately confirmed:
  - The approved US-12 wireframe's Explorer layout: a left filter sidebar
    (severity checkboxes, source checkboxes, since/until fields) next to
    the results table.
  - The backlog's US-14 acceptance criteria, which additionally call for
    a time histogram with click-and-drag zoom and "time range presets" --
    neither is in the wireframe, so both are added here as an extension
    of it, not a replacement (see `claude/us-14-search-filter-notes.md`
    for the full reasoning). A Tag filter (unrecognized/multiline/
    timestamp_fallback -- the tags normalizer.py actually produces) is
    the other small addition beyond the wireframe/backlog, for symmetry
    with "filters: severity, source, tag, query, time range presets" in
    the AC text itself.

Clicking a result row still opens the same detail panel (expandable stack
trace + surrounding log context) as before -- that AC/behavior doesn't
change here, just where its data comes from: `SearchService.context_lines()`
now looks up real neighboring lines from the *same source file* by
line-number range directly in the database, instead of needing the whole
file's records held in memory (see that method's docstring).

Placeholder rows (AC per US-13: "loads even with placeholder data"): while
the persistent store has zero real records -- fresh install, nothing
ingested yet, even across restarts -- this view still shows the 3
sample_data rows and hides the filter/histogram controls (there's nothing
real to filter yet). As soon as ANY real record exists, real search takes
over completely; placeholders don't mix into real search results, since
they have no real timestamps/tags/severities to filter or chart honestly.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterable, List, Optional

from PySide6.QtCore import QEventLoop, Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from logscan_desktop_app.app_logging import get_logger
from logscan_desktop_app.context_lines_worker import ContextLinesWorker
from logscan_desktop_app.distinct_sources_worker import DistinctSourcesWorker
from logscan_desktop_app.histogram_widget import HistogramWidget
from logscan_desktop_app.ingested_store import IngestedStore
from logscan_desktop_app.sample_data import SAMPLE_LOG_ROWS, ContextLine, sample_context_lines, sample_stack_trace
from logscan_desktop_app.search_service import KNOWN_TAGS, QueryError, SearchService, compute_histogram
from logscan_desktop_app.search_worker import SearchWorker
from logscan_desktop_app.widgets import (
    ContextLinesPanel,
    StackTracePanel,
    make_source_path_row,
    severity_table_item,
)

logger = get_logger(__name__)

# Total rows this table will ever render at once, matching
# SearchService.MAX_RESULTS -- see search_service.py's module docstring
# for why a cap is still needed even with real indexed search (rendering
# an unbounded QTableWidget is the same freeze risk v3.1 fixed).
SEVERITY_OPTIONS = ["ERROR", "FATAL", "WARN", "INFO"]

# US-79: severity rank for the Severity column's click-to-sort, LOW to HIGH.
# Deliberately built from normalizer.py's real `Severity` enum order
# (TRACE, DEBUG, INFO, WARN, ERROR, FATAL, UNKNOWN) -- NOT from
# SEVERITY_OPTIONS above, which is only the severity-checkbox FILTER list
# (a different UI purpose, a different subset, and not a real severity
# ordering: it's ["ERROR", "FATAL", "WARN", "INFO"], FATAL after ERROR).
# UNKNOWN and "N/A" (the reference_file/non-log-line UI-only label -- see
# _row_from_record()'s own comment) both rank last: neither is a real,
# known severity, so ascending puts them after every real one and
# descending puts them first, either way grouped together rather than
# scattered by an arbitrary string sort.
_SEVERITY_SORT_RANK = {
    "TRACE": 0,
    "DEBUG": 1,
    "INFO": 2,
    "WARN": 3,
    "ERROR": 4,
    "FATAL": 5,
    "UNKNOWN": 6,
    "N/A": 6,
}

_TIME_PRESETS = ["All time", "Last 1 hour", "Last 24 hours", "Last 7 days", "Custom"]
_HISTOGRAM_BUCKETS = 40

# US-23 AC3: query-box syntax hint, shown as a tooltip on both the search
# box itself and the small "?" label next to it. Kept in sync BY HAND with
# _vendored_query/'s actual supported syntax (lexer.py/parser.py) -- this
# is display text, not generated from the grammar, so a future language
# change needs this string updated too.
_QUERY_SYNTAX_HINT = (
    "Query syntax:\n"
    "  severity:ERROR            field filter (severity, source, format, logger)\n"
    "  severity:(ERROR,FATAL)    IN-list shorthand for \"OR\" across one field\n"
    "  since:2026-06-15          time range (also: after / until / before)\n"
    "  timeout                   free-text search\n"
    "  \"connection reset\"        exact phrase search\n"
    "  AND / OR / NOT            combine terms (case-insensitive)\n"
    "  ( )                       group terms to control precedence\n"
    "\n"
    "Example: severity:(ERROR,FATAL) AND NOT \"connection reset\""
)


@dataclass
class _DisplayRow:
    """Uniform shape the table/detail panel work with, whether the data
    came from a real search result or from sample_data's placeholders."""

    record_id: Optional[str]  # None for placeholder rows -- nothing to look up context lines for
    line_number: Optional[int]  # None for placeholder rows -- see SearchService.context_lines()
    timestamp: str
    timestamp_is_inferred: bool
    severity: str
    source_label: str
    source_path: str
    message: str
    stack_trace: Optional[str]
    is_real: bool


def _row_from_placeholder(row) -> _DisplayRow:
    return _DisplayRow(
        record_id=None,
        line_number=None,
        timestamp=row.timestamp,
        timestamp_is_inferred=False,
        severity=row.severity,
        source_label=row.source,
        source_path=row.source_path or "(placeholder data -- no file on disk)",
        message=row.message,
        stack_trace=None,
        is_real=False,
    )


def _format_display_timestamp(iso_timestamp: Optional[str]) -> str:
    """ISO 8601 (as stored/returned by SearchService) -> millisecond-precision
    display text, e.g. "2026-08-11 09:14:02.884" (AC per Gal 2026-08-12).
    Falls back to the raw string if it's ever not parseable -- never crash
    the view over a display-only formatting step."""
    if not iso_timestamp:
        return "unknown"
    try:
        dt = datetime.fromisoformat(iso_timestamp)
    except ValueError:
        return iso_timestamp
    return dt.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def _format_time_for_field(iso_timestamp: Optional[str]) -> str:
    """ISO 8601 -> minute-precision display text for since_input/until_input
    specifically (AC per Gal 2026-08-13: two screenshots of these two boxes
    showing a nonsense "17.209182+00:00" -- see _preset_bounds()'s own
    comment for the root cause). _preset_bounds() already rounds its own
    values to the minute before returning them, but this is the single
    place BOTH callers of _set_time_range() funnel through (the preset
    combo AND histogram_widget.py's drag-to-zoom rangeSelected signal,
    which builds its since/until from real bucket-boundary arithmetic --
    bucket_width is a timedelta division that can easily land on a
    fractional second, so its .isoformat() is just as capable of producing
    an overly-precise, field-overflowing string). Formatting for display
    HERE, once, rather than trying to keep every producer of a since/until
    string disciplined about precision, means a future new caller can't
    reintroduce this same bug. Falls back to the raw text unchanged if
    it's not a full ISO datetime (e.g. Gal typed a bare "2026-06-15" by
    hand, or a value that fails to parse for any other reason) -- this is
    display-only and must never reject or mangle what's actually in
    self._since/self._until, which is what search() is filtered on."""
    if not iso_timestamp:
        return ""
    try:
        dt = datetime.fromisoformat(iso_timestamp)
    except ValueError:
        return iso_timestamp
    return dt.isoformat(timespec="minutes")


def _row_from_record(record: Dict) -> _DisplayRow:
    tags = record.get("tags") or []
    source = record.get("source") or ""
    stack_trace_text = record.get("stack_trace")
    stack_trace = f"{record.get('message', '')}\n{stack_trace_text}" if stack_trace_text else None
    # Added 2026-08-18, AC per Gal ("Flag them as non-log in the UI"): a
    # record ingest_pipeline.py tagged "reference_file" (every line in its
    # source file failed to match any LOG_FORMATS pattern -- e.g.
    # abnormal_label.txt) shows "N/A" here instead of "UNKNOWN", so it
    # reads as "this isn't a severity we could find" rather than "this is
    # a real log line we failed to parse". Same grey badge color either
    # way (theme.severity_colors() falls back to the same default for any
    # label it doesn't recognize) -- the label text is the whole fix; see
    # tag_labels/KNOWN_TAGS for the matching Tag-filter checkbox.
    severity = "N/A" if "reference_file" in tags else (record.get("severity") or "UNKNOWN")
    return _DisplayRow(
        record_id=record.get("id"),
        line_number=record.get("line_number"),
        timestamp=_format_display_timestamp(record.get("timestamp")),
        timestamp_is_inferred="timestamp_fallback" in tags,
        severity=severity,
        source_label=os.path.basename(source) or source,
        source_path=source,
        message=record.get("message") or "",
        stack_trace=stack_trace,
        is_real=True,
    )


def _timestamp_table_item(row: _DisplayRow) -> QTableWidgetItem:
    """Timestamp cell for the results table -- plain text for a real
    parsed timestamp, but a visibly different "~ inferred" rendering (amber
    italic text + tooltip) when the timestamp wasn't actually found in the
    log line and normalizer.py fell back to ingest time instead (AC per
    Gal 2026-08-12)."""
    if not row.timestamp_is_inferred:
        return QTableWidgetItem(row.timestamp)
    item = QTableWidgetItem(f"~ {row.timestamp}")
    item.setForeground(QBrush(QColor("#b45309")))
    font = item.font()
    font.setItalic(True)
    item.setFont(font)
    item.setToolTip(
        "Inferred -- this line's own timestamp didn't match a known log "
        "format, so this is the time the file was ingested instead."
    )
    return item


class SourcePickerDialog(QDialog):
    """Popup "Choose sources..." dialog (2026-08-13, AC per Gal: "need to
    add option in log explorer to chose the source logs in more
    convenient window in this page" -- confirmed via follow-up question:
    "Popup dialog with search + select all/none").

    Replaces the old inline QScrollArea checkbox list in the filter
    sidebar, which had two real problems at scale: it truncated long
    source paths to whatever fit a 210px-wide sidebar (showing only the
    basename with no way to see the full path without hovering), and it
    only ever showed 140px of scrollable height no matter how many
    sources were ingested. This dialog is a full-size window instead, so
    it can show every source's full path, plus a search box to filter the
    list down when there are many sources, plus one-click Select all/
    Clear instead of clicking each checkbox individually."""

    def __init__(self, sources: List[str], selected: set, parent: QWidget = None) -> None:
        super().__init__(parent)
        self.setObjectName("explorer-source-picker")
        self.setWindowTitle("Choose sources")
        self.resize(520, 480)

        self._checks: Dict[str, QCheckBox] = {}

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        self.search_box = QLineEdit()
        self.search_box.setObjectName("source-picker-search")
        self.search_box.setPlaceholderText("Filter sources...")
        self.search_box.textChanged.connect(self._apply_filter)
        layout.addWidget(self.search_box)

        buttons_row = QHBoxLayout()
        self.select_all_button = QPushButton("Select all")
        self.select_all_button.setObjectName("source-picker-select-all")
        self.select_all_button.setProperty("stackToggle", True)
        self.select_all_button.clicked.connect(lambda: self._set_visible_checked(True))
        self.clear_button = QPushButton("Clear")
        self.clear_button.setObjectName("source-picker-clear")
        self.clear_button.setProperty("stackToggle", True)
        self.clear_button.clicked.connect(lambda: self._set_visible_checked(False))
        buttons_row.addWidget(self.select_all_button)
        buttons_row.addWidget(self.clear_button)
        buttons_row.addStretch(1)
        layout.addLayout(buttons_row)

        list_content = QWidget()
        self._list_layout = QVBoxLayout(list_content)
        self._list_layout.setContentsMargins(0, 0, 0, 0)

        list_scroll = QScrollArea()
        list_scroll.setObjectName("source-picker-scroll")
        list_scroll.setWidgetResizable(True)
        list_scroll.setFrameShape(QFrame.Shape.NoFrame)
        list_scroll.setWidget(list_content)
        layout.addWidget(list_scroll, stretch=1)

        for i, source in enumerate(sources):
            box = QCheckBox(os.path.basename(source) or source)
            box.setObjectName(f"source-picker-item-{i}")
            box.setToolTip(source)
            box.setChecked(source in selected)
            self._list_layout.addWidget(box)
            self._checks[source] = box

        button_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        button_box.accepted.connect(self.accept)
        button_box.rejected.connect(self.reject)
        layout.addWidget(button_box)

    def _apply_filter(self, text: str) -> None:
        needle = text.strip().lower()
        for source, box in self._checks.items():
            box.setVisible(needle in source.lower())

    def _set_visible_checked(self, checked: bool) -> None:
        # isHidden() rather than isVisible(): isVisible() also depends on
        # every ancestor (including this dialog's own top-level window)
        # actually being shown/mapped on screen, so it would read False
        # for everything if this method ever ran before the dialog is
        # shown. isHidden() reflects only whether THIS checkbox itself
        # was explicitly hidden by _apply_filter() below, which is what
        # "currently visible in the filtered list" really means here.
        for box in self._checks.values():
            if not box.isHidden():
                box.setChecked(checked)

    def selected_sources(self) -> set:
        return {source for source, box in self._checks.items() if box.isChecked()}


class ExplorerView(QWidget):
    """US-14's Log Explorer: real search/filter/timeline over every
    ingested record, or the US-13 placeholder shell when nothing's been
    ingested yet (this session or any prior one)."""

    def __init__(
        self,
        search_service: SearchService,
        store: Optional[IngestedStore] = None,
        parent: QWidget = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("view-explorer")
        self._search_service = search_service
        self._store = store
        self._rows: List[_DisplayRow] = []
        # Current time window, as (since_iso, until_iso) or (None, None) for
        # "All time" -- set by the preset combo, the since/until text
        # fields, or a histogram drag-zoom; all three write back into each
        # other so they can never silently disagree (AC1: histogram and
        # results list "stay in sync").
        self._since: Optional[str] = None
        self._until: Optional[str] = None
        self._severity_checks: Dict[str, QCheckBox] = {}
        # Replaces the old self._source_checks: Dict[str, QCheckBox] --
        # 2026-08-13, alongside the "Choose sources..." popup dialog (see
        # SourcePickerDialog above). Selection now has to persist across
        # search reruns/rebuilds independently of any checkbox widget
        # (the picker dialog's checkboxes are thrown away when the dialog
        # closes), so it's tracked as a plain set of source paths instead.
        self._selected_sources: set = set()
        self._tag_checks: Dict[str, QCheckBox] = {}
        self._known_sources: List[str] = []
        self._suppress_filter_signals = False
        # v4.9.10: guards SearchWorker re-entrancy -- see `_run_search()`/
        # `_start_search()`'s own docstrings for the full mechanism (the
        # search now runs genuinely asynchronously -- v4.9.116 -- so a NEW
        # filter trigger can fire at any point while one is still in
        # flight). `_search_pending_rerun` coalesces any triggers that
        # land mid-search into exactly one follow-up run with the latest
        # filter state, rather than starting overlapping SearchWorkers.
        self._search_in_flight = False
        self._search_pending_rerun = False
        self._search_started_at: float = 0.0
        # v4.9.116: live reference to the in-flight SearchWorker, if any --
        # see `_start_search()`'s own comment.
        self._current_search_worker = None
        # US-84 (2026-09-03, real evidence -- see _rebuild_sources()'s own
        # updated docstring for the full root-cause writeup): same
        # reentrancy-guard pair as `_search_in_flight`/
        # `_search_pending_rerun` just above (and AlertsView's/
        # DashboardView's/IssuesView's identical conversions) -- this
        # method was NOT part of the v4.9.116 pass and still used the
        # older blocking-nested-QEventLoop shape until now.
        self._sources_rebuilding = False
        self._sources_rebuild_pending = False
        self._current_distinct_sources_worker = None
        # v4.9.15: guards _render_detail() re-entrancy -- AC per Gal:
        # "UI stall again" (a logscan.log showing SEVEN overlapping
        # context_lines() calls piling up within the same second, each
        # taking longer than the last, while a 1,033,152-record file was
        # also actively storing) plus, in the same message, "the expand
        # action in log explorer not working can't enlarge record detail".
        # Root cause: _render_detail() calls _context_lines_for(), which
        # blocks (via ContextLinesWorker's nested QEventLoop) until the
        # background lookup returns -- but that nested loop PUMPS EVENTS,
        # so a second row click during the wait genuinely re-enters
        # _render_detail() a second time, on the same Python call stack.
        # Because Qt's nested event loops unwind innermost-first, the
        # SECOND (inner) click's _render_detail() call always finishes
        # completely -- including its own final addWidget()/setVisible()
        # -- before the FIRST (outer) call resumes. When the first call
        # then finishes its own now-stale context-lines lookup, it used to
        # go ahead and append ITS OWN (now-outdated) context panel onto
        # whatever the layout currently held -- silently corrupting the
        # second row's already-fully-rendered detail panel with mismatched
        # content from the first. This is very likely also the real
        # explanation for the long-unreproduced "expand button doesn't do
        # nothing" reports: a stale, late-finishing render can silently
        # overwrite whatever the collapse/expand button had just set.
        # `_detail_render_generation` lets a render recognize it's gone
        # stale (a newer row was clicked while it was still waiting) and
        # abandon itself instead of corrupting the newer render -- see
        # _render_detail() below.
        self._detail_render_generation = 0
        # 2026-08-29 (AC per Gal, real logscan.log: a rapid burst of row
        # clicks during heavy concurrent DB contention produced SEVEN
        # separate "_on_row_clicked: full click->detail cycle" lines,
        # 32-51s EACH, all finishing within the same second): v4.9.15's
        # `_detail_render_generation` guard above only fixed CORRECTNESS
        # (a stale render can no longer corrupt a newer one) -- it never
        # stopped every single click from starting its own brand-new
        # ContextLinesWorker + its own new database connection, even ones
        # superseded before their query ever ran. `_context_lookup_in_flight`
        # / `_pending_detail_row` fix the COST side: while one lookup is
        # already running, a newer click no longer starts a second one --
        # it just records itself as the row to show once the current
        # lookup finishes (see _render_detail()'s own comment below for the
        # full mechanism). A burst of N rapid clicks now costs at most two
        # real lookups (whichever was already running, plus one more for
        # wherever the burst settled) instead of N.
        self._context_lookup_in_flight = False
        self._pending_detail_row: Optional[_DisplayRow] = None
        # US-79 (2026-09-02), AC per Gal: "Please open US to add support in
        # sorting per any log lines tabs such as time/source/name etc. in
        # log explorer section", then, resolving the client-vs-server
        # design question raised in that US's notes: "re sort of the same
        # page not rerun the query". So this sorts only the page of rows
        # already fetched into self._rows -- it never re-runs SearchService
        # with a different ORDER BY (there is no sort-parameter plumbing in
        # search_service.py at all; every query path there uses one of a
        # handful of hardcoded `ORDER BY ... DESC` clauses -- adding
        # per-column server-side sort would mean new indexes per sortable
        # column, the same full-table-scan freeze risk this app has
        # repeatedly hit and fixed before, e.g. the NO-FILTER FIX and
        # COUNT(*) OVER() work). None = no column sorted yet (natural
        # result order, i.e. whatever SearchService returned -- newest
        # first per its own ORDER BY).
        self._sort_column: Optional[int] = None
        self._sort_ascending: bool = True

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)

        title = QLabel("Log Explorer")
        title.setObjectName("explorer-title")
        title.setProperty("viewTitle", True)
        layout.addWidget(title)

        # US-91 (2026-09-04, AC per Gal: "remove all the texts notes in all
        # the UI pages"): the page subtitle used to carry only a generic,
        # static descriptive sentence here (unlike Dashboard/Issues/Alert
        # Center, this page has no dynamic truncation warning ever worth
        # keeping), so it's removed entirely rather than left empty.

        search_row = QHBoxLayout()
        search_label = QLabel("Query:")
        self.search_box = QLineEdit()
        self.search_box.setObjectName("explorer-search")
        self.search_box.setPlaceholderText('e.g. severity:ERROR AND source:payment-service')
        self.search_box.setToolTip(_QUERY_SYNTAX_HINT)
        self.search_box.returnPressed.connect(self._run_search)
        search_row.addWidget(search_label)
        search_row.addWidget(self.search_box)

        # US-23 AC3: a visible "?" syntax hint next to the query box, so
        # AND/OR/NOT/IN-list/parentheses are discoverable without already
        # knowing this app has its own small query language -- added
        # alongside AC1 (IN-list shorthand) and AC2 (a clear error instead
        # of a silent 0-match result for unsupported symbols like `+`),
        # since a person who never sees this hint is exactly who'd hit AC2
        # in the first place. Same tooltip text as the search box's own
        # (redundant on purpose -- this small always-visible "?" is
        # discoverable by itself, without first hovering the query box).
        self.search_help_label = QLabel("?")
        self.search_help_label.setObjectName("explorer-search-help")
        self.search_help_label.setToolTip(_QUERY_SYNTAX_HINT)
        # US-90: color and border now come from theme.py's QSS rule for
        # this exact objectName (QLabel#explorer-search-help) instead of
        # being hardcoded here, so this badge repaints correctly on every
        # dark-mode toggle -- only the non-color layout properties stay
        # inline (sizing/alignment/font-weight-static, not palette-dependent).
        self.search_help_label.setStyleSheet(
            "font-weight: 600; border-radius: 9px; min-width: 16px; "
            "max-width: 16px; min-height: 16px; max-height: 16px; "
            "qproperty-alignment: AlignCenter;"
        )
        self.search_help_label.setCursor(Qt.CursorShape.WhatsThisCursor)
        search_row.addWidget(self.search_help_label)
        layout.addLayout(search_row)

        self.query_error_label = QLabel("")
        self.query_error_label.setObjectName("explorer-query-error")
        self.query_error_label.setStyleSheet("color: #e53935; font-size: 9pt;")
        self.query_error_label.setWordWrap(True)
        self.query_error_label.setVisible(False)
        layout.addWidget(self.query_error_label)

        # Hidden until there's at least one real ingested record -- see
        # _rebuild() and the module docstring's "Placeholder rows" note.
        self.filter_panel = self._build_filter_panel()
        self.filter_panel.setVisible(False)

        self.match_count_label = QLabel("")
        self.match_count_label.setObjectName("explorer-match-count")
        self.match_count_label.setStyleSheet("color: #b45309; font-size: 9pt;")
        self.match_count_label.setWordWrap(True)
        self.match_count_label.setVisible(False)

        self.histogram = HistogramWidget(testid_prefix="explorer")
        self.histogram.setVisible(False)
        self.histogram.rangeSelected.connect(self._on_histogram_range_selected)
        self.histogram.resetRequested.connect(self._on_histogram_reset)

        self.results_table = QTableWidget()
        self.results_table.setObjectName("explorer-results")
        self.results_table.setColumnCount(4)
        self.results_table.setHorizontalHeaderLabels(["Timestamp", "Severity", "Source", "Message"])
        self.results_table.horizontalHeader().setStretchLastSection(True)
        self.results_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.results_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.results_table.cellClicked.connect(self._on_row_clicked)
        # US-79: click-to-sort headers. Deliberately NOT
        # setSortingEnabled(True) -- that hands sorting over to Qt's own
        # QTableWidgetItem::operator< (plain string/text comparison per
        # cell), which would sort Severity alphabetically (ERROR before
        # FATAL before INFO...) rather than by real severity rank, and
        # would fight with this table's own full-teardown _populate_table()
        # rebuild on every search. Instead: sectionClicked drives our own
        # _on_header_clicked() -> _apply_sort() (see __init__'s
        # self._sort_column comment), and setSortIndicatorShown/
        # setSortIndicator below draw the arrow glyph purely visually.
        header = self.results_table.horizontalHeader()
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(True)
        header.sectionClicked.connect(self._on_header_clicked)

        results_column = QVBoxLayout()
        results_column.setSpacing(8)
        results_column.addWidget(self.match_count_label)
        results_column.addWidget(self.histogram)
        results_column.addWidget(self.results_table)

        # results_container wraps content_row in an actual QWidget (2026-08-13,
        # AC per Gal: "bottom window get cut need to enlarge it" -- a
        # screenshot showed "Surrounding log context" running off the
        # bottom of the window with no way to see the rest of it). Needed
        # because QSplitter below can only arrange real widgets, not bare
        # QHBoxLayouts -- this is otherwise the exact same filter-panel +
        # results-column row as before.
        content_row = QHBoxLayout()
        content_row.setSpacing(16)
        content_row.addWidget(self.filter_panel)
        content_row.addLayout(results_column, stretch=1)
        results_container = QWidget()
        results_container.setLayout(content_row)

        # Structure changed 2026-08-13 (AC per Gal: "need to fix the bottom
        # windows in log explorer to be expandable and collapsible" --
        # confirmed via follow-up question: "Whole panel needs a
        # collapse"). Previously _render_detail() rebuilt EVERYTHING in
        # this panel on every row click, including the "Record detail"
        # heading itself, so there was nothing persistent to attach a
        # collapse toggle to. Now the panel has a fixed header (heading +
        # collapse/expand button, built once here) and a separate
        # self.detail_content widget that _render_detail() clears/rebuilds
        # per row click -- collapsing/expanding only ever touches
        # detail_content's visibility, never the header.
        self.detail_panel = QFrame()
        self.detail_panel.setObjectName("explorer-detail")
        self.detail_panel.setFrameShape(QFrame.Shape.NoFrame)
        self.detail_panel.setVisible(False)
        detail_panel_layout = QVBoxLayout(self.detail_panel)
        detail_panel_layout.setContentsMargins(14, 14, 14, 14)
        detail_panel_layout.setSpacing(8)

        detail_header = QHBoxLayout()
        detail_heading = QLabel("Record detail")
        detail_heading.setObjectName("explorer-detail-heading")
        detail_heading.setStyleSheet("font-weight: 700; font-size: 13pt;")
        detail_header.addWidget(detail_heading)
        detail_header.addStretch(1)
        self.detail_collapse_button = QPushButton("▲ Collapse")
        self.detail_collapse_button.setObjectName("explorer-detail-collapse")
        self.detail_collapse_button.setProperty("stackToggle", True)
        self.detail_collapse_button.clicked.connect(self._toggle_detail_collapsed)
        detail_header.addWidget(self.detail_collapse_button)
        detail_panel_layout.addLayout(detail_header)

        # detail_content -- the actual per-row fields/stack-trace/context-lines
        # -- now lives inside a QScrollArea (self.detail_scroll) rather than
        # being added to detail_panel_layout directly. Previously, no matter
        # how much room the splitter below gave this panel, a long
        # "Surrounding log context" (context_panel can be 150 lines before
        # + after per ContextLinesPanel's own default) always rendered at
        # its FULL natural height -- if that was taller than whatever space
        # was actually available, Qt had nowhere to put the overflow except
        # off the bottom of the window, unreachable and unscrollable, which
        # is exactly what Gal's screenshot showed. A QScrollArea clips its
        # child to whatever height IT is given and scrolls internally
        # instead, so the content is always fully reachable regardless of
        # how small the splitter below ends up making this panel.
        self.detail_content = QWidget()
        self.detail_content.setObjectName("explorer-detail-content")
        self._detail_layout = QVBoxLayout(self.detail_content)
        self._detail_layout.setContentsMargins(0, 0, 0, 0)

        self.detail_scroll = QScrollArea()
        self.detail_scroll.setObjectName("explorer-detail-scroll")
        self.detail_scroll.setWidgetResizable(True)
        self.detail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.detail_scroll.setWidget(self.detail_content)
        detail_panel_layout.addWidget(self.detail_scroll)

        self._detail_collapsed = False

        # self._explorer_splitter (2026-08-13, same AC as detail_scroll
        # above): a draggable vertical splitter between the results table
        # and the Record detail panel, replacing the fixed layout.addWidget()
        # stack that gave the detail panel exactly its natural content
        # height and nothing more. Gal can now drag the handle between them
        # to give the detail panel (or the results table) more room -- the
        # literal "need to enlarge it" ask -- and setSizes() below just
        # picks a sensible initial split; it's freely adjustable afterwards,
        # and Qt remembers the user's drag until the app restarts. Collapse/
        # Expand (_toggle_detail_collapsed) is unchanged and still works
        # inside the splitter -- it hides detail_content's scroll area, not
        # the splitter arrangement itself, so the collapsed panel still
        # shows its header and can be dragged like any splitter section.
        self._explorer_splitter = QSplitter(Qt.Orientation.Vertical)
        self._explorer_splitter.setObjectName("explorer-splitter")
        self._explorer_splitter.setChildrenCollapsible(False)
        self._explorer_splitter.addWidget(results_container)
        self._explorer_splitter.addWidget(self.detail_panel)
        self._explorer_splitter.setStretchFactor(0, 3)
        self._explorer_splitter.setStretchFactor(1, 2)
        # Sensible initial split (results table gets more room than detail
        # by default, matching the old layout's rough proportions) -- purely
        # a starting point, Gal can drag the handle to any split he wants
        # from here, this just avoids an oddly-cramped first impression the
        # very first time a row is ever clicked.
        self._explorer_splitter.setSizes([600, 320])
        layout.addWidget(self._explorer_splitter, stretch=1)

        if self._store is not None:
            self._store.resultsChanged.connect(self._rebuild)
        self._rebuild()

    # ---- filter panel construction ----

    def _build_filter_panel(self) -> QWidget:
        """Outer, collapsible wrapper around the actual filter controls
        (severity/source/tags/time) -- v4.9.21 (Gal: "please also make all
        the bars and side bars expandable and collapsible"), mirroring the
        exact header+collapse-button pattern the "Record detail" panel
        already established below (see `self.detail_collapse_button`/
        `_toggle_detail_collapsed()`, itself from an earlier AC: "need to
        fix the bottom windows in log explorer to be expandable and
        collapsible"). This outer widget's own visibility
        (`self.filter_panel.setVisible(...)`) still gates real-vs-
        placeholder mode exactly as before (see `_rebuild()`) -- the NEW
        collapse toggle only shows/hides `self.filter_panel_content`
        underneath it, entirely independent of that."""
        panel = QFrame()
        panel.setObjectName("explorer-filter-panel")
        panel.setFrameShape(QFrame.Shape.NoFrame)
        panel.setFixedWidth(210)
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(0, 0, 0, 0)
        panel_layout.setSpacing(8)

        header = QHBoxLayout()
        heading = QLabel("Filters")
        heading.setObjectName("explorer-filter-heading")
        heading.setStyleSheet("font-weight: 700;")
        header.addWidget(heading)
        header.addStretch(1)
        self.filter_collapse_button = QPushButton("▲ Collapse")
        self.filter_collapse_button.setObjectName("explorer-filter-collapse")
        self.filter_collapse_button.setProperty("stackToggle", True)
        self.filter_collapse_button.clicked.connect(self._toggle_filter_panel_collapsed)
        header.addWidget(self.filter_collapse_button)
        panel_layout.addLayout(header)

        self._filter_panel_collapsed = False
        self.filter_panel_content = self._build_filter_panel_content()

        # self.filter_panel_scroll -- 2026-08-23 (AC per Gal: "please fix
        # the expand of record details window", clarified via follow-up
        # questions to mean: "the separator [between the results table and
        # the Record detail panel] -- nothing happens when I drag it").
        # Root-caused by measuring actual Qt size hints, not by guessing:
        # filter_panel_content (Severity + Source + all 7 Tag checkboxes +
        # Time range, all expanded, none scrollable) had grown to ~700px of
        # real minimum height. Because content_row (Filters beside the
        # results table) lives INSIDE the splitter's first pane
        # (results_container), that ~700px became part of
        # results_container's own minimumSizeHint -- and since
        # _explorer_splitter.setChildrenCollapsible(False) forbids
        # shrinking either pane below its minimum, once that minimum met
        # or exceeded the splitter's total available height there was NO
        # slack left to redistribute: dragging the handle to any position
        # produced the exact same sizes every time (verified directly --
        # results_container's minimumSizeHint was 723px against a 703px
        # splitter, so both panes were pinned to their bare minimums and
        # every moveSplitter() call was a no-op). This is the same class
        # of bug detail_content/detail_scroll (below) was already fixed for
        # on 2026-08-13 ("Surrounding log context" forcing everything else
        # off-screen) -- same fix here: wrap filter_panel_content in its
        # own QScrollArea so it can be given LESS than its full natural
        # height by the splitter (reachable via internal scrolling)
        # instead of demanding a giant reserved minimum no matter what.
        # Confirmed this actually restores real drag response: after this
        # wrap, results_container's minimumSizeHint dropped from 723px to
        # 220px, and moveSplitter() to different positions produced
        # correctly different, proportional sizes instead of the same
        # frozen pair every time.
        self.filter_panel_scroll = QScrollArea()
        self.filter_panel_scroll.setObjectName("explorer-filter-scroll")
        self.filter_panel_scroll.setWidgetResizable(True)
        self.filter_panel_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.filter_panel_scroll.setWidget(self.filter_panel_content)
        panel_layout.addWidget(self.filter_panel_scroll)

        return panel

    def _toggle_filter_panel_collapsed(self) -> None:
        """Collapses/expands the filter controls (severity/source/tags/
        time) independent of the results table -- same "header stays,
        content toggles" pattern as `_toggle_detail_collapsed()`."""
        self._filter_panel_collapsed = not self._filter_panel_collapsed
        self.filter_panel_content.setVisible(not self._filter_panel_collapsed)
        self.filter_collapse_button.setText("▼ Expand" if self._filter_panel_collapsed else "▲ Collapse")
        logger.info(
            "Explorer: filter panel %s",
            "collapsed" if self._filter_panel_collapsed else "expanded",
        )

    def _build_filter_panel_content(self) -> QWidget:
        panel = QWidget()
        panel.setObjectName("explorer-filter-panel-content")
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(0, 0, 0, 0)
        panel_layout.setSpacing(12)

        severity_box = QGroupBox("Severity")
        severity_layout = QVBoxLayout(severity_box)
        for sev in SEVERITY_OPTIONS:
            box = QCheckBox(sev)
            box.setObjectName(f"explorer-severity-{sev.lower()}")
            box.setChecked(True)
            box.stateChanged.connect(lambda _state, s=sev: self._log_filter_toggle("severity", s))
            box.stateChanged.connect(self._run_search)
            severity_layout.addWidget(box)
            self._severity_checks[sev] = box
        panel_layout.addWidget(severity_box)

        # Rebuilt 2026-08-13 (AC per Gal: "need to add option in log
        # explorer to chose the source logs in more convenient window in
        # this page" -- confirmed via follow-up question: "Popup dialog
        # with search + select all/none"). The old inline QScrollArea
        # checkbox list (140px tall, labels truncated to basenames with no
        # way to see a full path except hovering) is replaced with a
        # one-line summary label plus a "Choose sources..." button that
        # opens SourcePickerDialog -- a full-size window with a search box,
        # Select all/Clear, and every source's full path visible.
        source_box = QGroupBox("Source")
        source_box_layout = QVBoxLayout(source_box)
        source_box_layout.setContentsMargins(8, 4, 8, 4)
        source_box_layout.setSpacing(6)

        self.source_summary_label = QLabel("No sources yet")
        self.source_summary_label.setObjectName("explorer-source-summary")
        self.source_summary_label.setWordWrap(True)
        self.source_summary_label.setStyleSheet("font-size: 9pt;")
        self.source_summary_label.setProperty("secondaryText", True)
        source_box_layout.addWidget(self.source_summary_label)

        self.choose_sources_button = QPushButton("Choose sources...")
        self.choose_sources_button.setObjectName("explorer-choose-sources")
        self.choose_sources_button.setProperty("stackToggle", True)
        self.choose_sources_button.clicked.connect(self._open_source_picker)
        source_box_layout.addWidget(self.choose_sources_button)

        panel_layout.addWidget(source_box)

        tag_box = QGroupBox("Tags")
        tag_layout = QVBoxLayout(tag_box)
        tag_labels = {
            "unrecognized": "Unrecognized format",
            "multiline": "Multi-line entry",
            "timestamp_fallback": "Inferred timestamp",
            "reference_file": "Reference file (no log data found)",
            "timestamp_from_filename": "Date derived from filename",
            "blank_line": "Blank source line (hidden by default)",
            "no_native_severity": "No native severity in source format (hidden by default)",
            "own_log": "LogScan's own log (hidden by default)",
            "line_truncated": "Truncated line (source line was too large)",
        }
        for tag in KNOWN_TAGS:
            box = QCheckBox(tag_labels.get(tag, tag))
            box.setObjectName(f"explorer-tag-{tag}")
            box.setChecked(False)
            box.stateChanged.connect(lambda _state, t=tag: self._log_filter_toggle("tag", t))
            box.stateChanged.connect(self._run_search)
            tag_layout.addWidget(box)
            self._tag_checks[tag] = box
        panel_layout.addWidget(tag_box)

        time_box = QGroupBox("Time range")
        time_layout = QVBoxLayout(time_box)

        self.time_preset_combo = QComboBox()
        self.time_preset_combo.setObjectName("explorer-time-preset")
        self.time_preset_combo.addItems(_TIME_PRESETS)
        self.time_preset_combo.currentTextChanged.connect(self._on_time_preset_changed)
        time_layout.addWidget(self.time_preset_combo)

        since_row = QHBoxLayout()
        since_row.addWidget(QLabel("since"))
        self.since_input = QLineEdit()
        self.since_input.setObjectName("explorer-since")
        self.since_input.setPlaceholderText("2026-06-15")
        self.since_input.editingFinished.connect(self._on_time_fields_edited)
        since_row.addWidget(self.since_input)
        time_layout.addLayout(since_row)

        until_row = QHBoxLayout()
        until_row.addWidget(QLabel("until"))
        self.until_input = QLineEdit()
        self.until_input.setObjectName("explorer-until")
        self.until_input.setPlaceholderText("2026-06-16")
        self.until_input.editingFinished.connect(self._on_time_fields_edited)
        until_row.addWidget(self.until_input)
        time_layout.addLayout(until_row)

        panel_layout.addWidget(time_box)
        panel_layout.addStretch(1)
        return panel

    def _rebuild_sources(self) -> None:
        """Refreshes the known-sources list from the search index and
        keeps self._selected_sources in sync with it. Renamed 2026-08-13
        from _rebuild_source_checkboxes() now that there's no checkbox
        list living in the sidebar to rebuild -- but the same care around
        preserving state across rebuilds still applies: a newly-discovered
        source starts selected (matching the old "every checkbox defaults
        checked" behavior), and a source that no longer exists is dropped
        from the selection so it can't silently keep filtering forever.

        v4.9.21 (AC per Gal: "we need to find a solution for the long
        time waiting for db savings to finish till the UI return to be
        responsive"): `distinct_sources()` itself already had timing
        (v4.9.8), and Gal's own real log showed it taking up to 20.283s
        against his large database, on the UI thread, every time this
        method ran -- called from `_rebuild()` on every
        `IngestedStore.resultsChanged`.

        US-84 (2026-09-03, real evidence, per Gal: three routine-
        monitoring py-spy dumps he sent unprompted). Through v4.9.128 this
        blocked via a nested `QEventLoop` (`_fetch_distinct_sources()`
        below) -- which does keep Qt processing paint/input events, but a
        nested loop pumping events also lets a QUEUED "next file finished
        ingesting" signal get processed WHILE this method is still waiting
        on its own worker, reentering `_rebuild()` -> `_rebuild_sources()`
        from inside that same nested loop. A live py-spy dump caught
        exactly this shape stacked across Dashboard/Explorer/Issues (see
        claude/us-84-dashboard-rebuild-slowness-notes.md). This exact
        class of bug, and this exact fix, already has a precedent in this
        file: `_run_search()`/`_start_search()` (v4.9.116, whose own
        comment discloses a real py-spy dump once caught SIX nested search
        QEventLoops stacked this same way) -- this method was the one
        method NOT part of that pass, called out explicitly in its own
        pre-US-84 docstring as still using the older blocking shape.
        Converted now, following the identical pattern:
        `self._sources_rebuilding`/`self._sources_rebuild_pending` guard
        against a second worker ever starting while one is already in
        flight, coalescing any trigger that lands in the meantime into
        exactly one follow-up rebuild once the in-flight one finishes.

        Unlike `_run_search()`, `_rebuild()` needs the fresh source list
        BEFORE it can meaningfully run a search against it (a newly-
        discovered source must already be selected by the time
        `_run_search()` reads `self._selected_sources`) -- so this method
        itself now calls `_run_search()` from its own completion path
        (`_finish_rebuild_sources()`) once the fetch lands, rather than
        `_rebuild()` calling both in sequence and relying on the first one
        blocking until done. `_run_search()` is itself already async
        (v4.9.116) and self-guarded, so calling it from here, however many
        times a burst of `_rebuild_sources()` calls ends up doing so, is
        safe and correctly coalesced by its own `_search_in_flight`/
        `_search_pending_rerun` guard."""
        if self._sources_rebuilding:
            self._sources_rebuild_pending = True
            return
        self._sources_rebuilding = True
        self._start_fetch_distinct_sources()

    def _start_fetch_distinct_sources(self) -> None:
        # Same ":memory:" bypass as _start_search()/_context_lines_records()
        # -- a worker thread opening its own connection to ":memory:"
        # would see a separate, empty database. Production never hits
        # this; only tests use ":memory:". Still synchronous by design (no
        # thread involved at all), but now also routes through
        # `_finish_rebuild_sources()` like every other exit.
        if self._search_service.db_path == ":memory:":
            sources = self._search_service.distinct_sources()
            self._finish_rebuild_sources(sources, fetch_failed=False)
            return

        # US-84 (2026-09-03): genuinely non-blocking now, same conversion
        # as this file's own `_start_search()` -- the worker is started
        # and this method returns immediately; `_on_ok`/`_on_error` below
        # (connected to the worker's signals) are what actually finish the
        # rebuild, whenever the background thread gets there, via
        # `_finish_rebuild_sources()`.
        worker = DistinctSourcesWorker(self._search_service.db_path, self)

        def _on_ok(sources) -> None:
            self._finish_rebuild_sources(sources, fetch_failed=False)

        def _on_error(message: str) -> None:
            logger.warning(
                "_rebuild_sources: background lookup failed unexpectedly (%s) -- keeping previous source list",
                message,
            )
            self._finish_rebuild_sources(None, fetch_failed=True)

        worker.finished_ok.connect(_on_ok)
        worker.error.connect(_on_error)
        # Same "fire and forget" QThread shape as this file's own
        # _start_search() -- nothing after start() below ever touches
        # `worker` again, so `finished -> deleteLater()` is safe here too.
        worker.finished.connect(worker.deleteLater)
        self._current_distinct_sources_worker = worker
        worker.start()

    def _finish_rebuild_sources(self, sources: Optional[List[str]], fetch_failed: bool) -> None:
        """Shared completion path for every `_rebuild_sources()` exit --
        the `:memory:` synchronous test path and every real-worker outcome
        (success/failure) funnel through here exactly once. Applies the
        fresh source list (if any), always runs `_run_search()` afterward
        (matching `_rebuild()`'s old unconditional "sources, then search"
        sequencing), then loops back into another `_rebuild_sources()` if
        a new trigger landed while this one was still in flight -- the
        same "latest data always wins, never stacks" contract this
        project's other converted rebuilds already provide, now trivial
        since `_rebuild_sources()` always returns immediately: there is no
        stack frame for a follow-up call to pile onto."""
        self._sources_rebuilding = False

        if not fetch_failed and sources is not None and sources != self._known_sources:
            newly_discovered = set(sources) - set(self._known_sources)
            self._known_sources = sources
            self._selected_sources |= newly_discovered
            self._selected_sources &= set(sources)
            self._update_source_summary()

        self._run_search()

        if self._sources_rebuild_pending:
            self._sources_rebuild_pending = False
            self._rebuild_sources()

    def _update_source_summary(self) -> None:
        total = len(self._known_sources)
        selected = len(self._selected_sources)
        if total == 0:
            self.source_summary_label.setText("No sources yet")
        elif selected == total:
            self.source_summary_label.setText(f"All {total} source{'s' if total != 1 else ''}")
        else:
            self.source_summary_label.setText(f"{selected} of {total} selected")

    def _open_source_picker(self) -> None:
        logger.info("Source picker opened (%d of %d sources currently selected)",
                    len(self._selected_sources), len(self._known_sources))
        dialog = SourcePickerDialog(self._known_sources, self._selected_sources, parent=self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            chosen = dialog.selected_sources()
            # v4.9.13: logged as a count, not the full path list -- Gal's
            # real databases have hit 700+ distinct sources (see v4.9.8's
            # writeup), so a full path dump here would make logscan.log
            # harder to scan through, not easier, for exactly the files
            # most likely to matter (the ones already being filtered down).
            logger.info("Source picker: selection changed to %d of %d sources",
                        len(chosen), len(self._known_sources))
            self._selected_sources = chosen
            self._update_source_summary()
            self._run_search()
        else:
            logger.info("Source picker closed without changing the selection")

    # ---- external deep-link entry point (US-15 AC3: Dashboard widgets ----
    # "link through to the relevant filtered Log Explorer") ----

    def apply_external_filter(
        self,
        *,
        severities: Optional[Iterable[str]] = None,
        sources: Optional[Iterable[str]] = None,
        since: Optional[str] = None,
        until: Optional[str] = None,
        query: Optional[str] = None,
    ) -> None:
        """Public entry point for another view to land the user on Log
        Explorer pre-filtered to something specific -- e.g. Dashboard's
        "top sources" widget wants "Explorer, but only this one source",
        and its volume-over-time chart wants "Explorer, but only this time
        window". Only MainWindow calls this today (see
        `_dashboard_navigate()`), but it's a real public method, not a
        private one, since "another view deep-links into Explorer with a
        specific filter" is a general capability, not a Dashboard-only
        hack.

        Every argument is optional and independent -- omitting one leaves
        that filter dimension exactly as Explorer already had it, so a
        caller only needs to name the dimensions it actually wants to
        change. `severities`/`sources` REPLACE the current selection
        entirely (not toggle/merge) -- "show me only this source" is the
        whole point of the deep link, not "also include this source".

        Runs exactly one search at the end, however many of the five
        filters are set -- checkbox widgets normally trigger their own
        `_run_search()` per click (fine for a human clicking one box at a
        time; see `_search_in_flight`/`_search_pending_rerun` for why
        piling up several in one Python call would still be *correct*, via
        coalescing, but not free) -- `blockSignals()` around the
        checkbox-driven fields avoids paying for up to
        `len(SEVERITY_OPTIONS)` redundant searches before the one that
        actually matters."""
        if severities is not None:
            wanted = set(severities)
            for sev, box in self._severity_checks.items():
                box.blockSignals(True)
                box.setChecked(sev in wanted)
                box.blockSignals(False)
        if sources is not None:
            self._selected_sources = set(sources) & set(self._known_sources)
            self._update_source_summary()
        if since is not None or until is not None:
            self._set_time_range(since, until, preset_label="Custom")
        if query is not None:
            self.search_box.setText(query)
        logger.info(
            "apply_external_filter: severities=%s sources=%s since=%s until=%s query=%r",
            sorted(wanted) if severities is not None else None,
            len(self._selected_sources) if sources is not None else None,
            since,
            until,
            query,
        )
        self._run_search()

    # ---- top-level rebuild: switches between placeholder and real search mode ----

    def _rebuild(self) -> None:
        has_real_data = self._search_service.has_any_records()

        if not has_real_data:
            self.filter_panel.setVisible(False)
            self.histogram.setVisible(False)
            self.match_count_label.setVisible(False)
            self.search_box.setEnabled(False)
            self._rows = [_row_from_placeholder(row) for row in SAMPLE_LOG_ROWS]
            self._populate_table()
            return

        self.search_box.setEnabled(True)
        self.filter_panel.setVisible(True)
        # US-84 (2026-09-03): `_rebuild_sources()` now runs `_run_search()`
        # itself, from its own completion path, once the fresh source list
        # is actually in hand (see that method's own docstring for why a
        # direct second call here would run a search against a possibly-
        # stale source list) -- it is no longer safe or correct to call
        # both in sequence here the way the old, blocking `_rebuild_sources()`
        # allowed.
        self._rebuild_sources()

    # ---- filters -> search() -> table + histogram, all from one place,
    # so they can never fall out of sync with each other (AC1) ----

    def _checked(self, checks: Dict[str, QCheckBox]) -> List[str]:
        return [key for key, box in checks.items() if box.isChecked()]

    def _log_filter_toggle(self, kind: str, key: str) -> None:
        # v4.9.13 (AC per Gal: "add more logs for every step in the app
        # flow"). Deliberately separate from the resulting `search:` line
        # search_service.py already logs -- that line shows the RESULTING
        # filter state a query ran with, not which single control the user
        # just touched to get there. Reads the checkbox's own current state
        # back out (rather than trusting the signal's stale-during-toggle
        # `state` argument) so this is correct regardless of call order.
        checks = self._severity_checks if kind == "severity" else self._tag_checks
        box = checks.get(key)
        checked = box.isChecked() if box is not None else None
        logger.info("Filter changed: %s %r -> %s", kind, key, "checked" if checked else "unchecked")

    def _run_search(self) -> None:
        # v4.9.116 (2026-08-31, US-73 part 1 -- "make the UI responsive
        # anytime, no relation to backend actions"): this method used to
        # BLOCK until the search actually finished, via a nested
        # QEventLoop inside `_run_search_uninstrumented()` (kept the
        # window responsive to paint/input events, but the calling code
        # path -- and every test -- still waited synchronously for real
        # results before moving on). That in turn needed the "loop, not
        # recursion" rewrite below (2026-08-25, US-40 part 6) to stop a
        # burst of filter changes from stacking multiple live nested
        # QEventLoops on top of each other (a real py-spy dump once caught
        # SIX). Both of those were fixes to problems this design created
        # in the first place.
        #
        # This is now genuinely non-blocking: `_run_search()` starts the
        # search (or, for the "nothing selected"/`:memory:` cases, finishes
        # it outright -- see `_start_search()`) and returns immediately,
        # every time. There is no stack to grow anymore, so the old
        # explicit loop is gone -- `_search_in_flight`/`_search_pending_
        # rerun` still do exactly the same job they always did (coalesce
        # any trigger that lands while a search is already running into
        # exactly one follow-up run with the latest filter state), they
        # just hand off to `_finish_search()` instead of an inline retry
        # loop. See that method's own docstring.
        if self._suppress_filter_signals or not self._search_service.has_any_records():
            return

        # v4.9.116 (US-73 part 1) correctness fix: `_detail_render_generation`
        # used to only get bumped once `_populate_table()` actually ran (see
        # that method's own 2026-08-21 writeup) -- fine while `_run_search()`
        # itself blocked synchronously until results landed, since that
        # guaranteed any re-filter triggered from inside a context-lines
        # lookup's nested QEventLoop (see `_context_lines_records()`) fully
        # finished, generation bump included, before that lookup's own
        # nested loop could resume and let the stale render check run. Now
        # that a search is genuinely async (starts and returns immediately),
        # that ordering is no longer guaranteed -- a context-lines lookup
        # can finish, and its stale-render check can run, BEFORE the search
        # it raced against ever reaches `_populate_table()`. Bumping here,
        # the instant a new filter/search cycle is triggered (whether it
        # starts immediately or only lands once the current one finishes,
        # via `_search_pending_rerun`), makes any in-flight render stale
        # from the moment the user's intent changed, not from whenever the
        # new results happen to land -- closing that race regardless of
        # which finishes first.
        self._detail_render_generation += 1
        self._pending_detail_row = None

        if self._search_in_flight:
            self._search_pending_rerun = True
            return

        # Full pipeline timing (2026-08-12, AC per Gal: "still not
        # responding" -- a screenshot of Log Explorer frozen over a
        # 155,017-record file, right after add_records() was already
        # fixed). search_service.search() logs its own SQL-only timing;
        # this wraps the WHOLE cycle (search + table + histogram) so
        # logscan.log shows the full picture if this happens again.
        # `_search_started_at` is read back out in `_finish_search()`,
        # whichever exit path gets there and however long it takes to
        # arrive -- this is now real wall-clock time from trigger to
        # completion, not blocked-thread time, but numerically the same
        # thing this was already measuring.
        self._search_in_flight = True
        self._search_started_at = time.perf_counter()
        self._start_search()

    def _finish_search(self) -> None:
        """Shared completion path for every `_start_search()` exit --
        the empty-severities/empty-sources early returns, the `:memory:`
        synchronous test path, and every real-worker outcome (success/
        query-error/error) all funnel through here exactly once. Clears
        `_search_in_flight`, logs the full cycle duration, and loops back
        into another `_run_search()` if a new trigger landed while this
        one was still in flight -- the same "latest filter state always
        wins, never stacks" contract `_run_search()`'s old inline retry
        loop used to provide, now trivial since `_run_search()` always
        returns immediately: there is no stack frame for a follow-up call
        to pile onto."""
        self._search_in_flight = False
        elapsed = time.perf_counter() - self._search_started_at
        level = logger.warning if elapsed > 1.0 else logger.info
        level("_run_search: full filter->search->render cycle took %.3fs", elapsed)
        if self._search_pending_rerun:
            self._search_pending_rerun = False
            self._run_search()

    def _start_search(self) -> None:
        checked_severities = self._checked(self._severity_checks)
        checked_sources = list(self._selected_sources)
        checked_tags = self._checked(self._tag_checks)

        # A group with items but nothing checked/selected means "match
        # nothing", not "no filter" -- see module docstring's
        # filter-semantics note. Both branches finish synchronously (no
        # SQL involved at all), but still route through _finish_search()
        # -- the shared completion path -- rather than a bare `return`,
        # so the in-flight/pending-rerun bookkeeping and timing log stay
        # correct no matter which exit this call takes.
        if self._severity_checks and not checked_severities:
            self._show_results([], 0)
            self._finish_search()
            return
        if self._known_sources and not checked_sources:
            self._show_results([], 0)
            self._finish_search()
            return

        severities = checked_severities if len(checked_severities) < len(self._severity_checks) else None
        sources = checked_sources if len(checked_sources) < len(self._known_sources) else None
        tags = checked_tags if checked_tags else None
        # US-55 fix (2026-08-23, real bug per Gal: checking every Tag
        # checkbox still showed the "hidden by default -- check that tag"
        # message, as if no tag filter were applied at all). The OLD code
        # here was `checked_tags[0] if len(checked_tags) == 1 else None` --
        # checking more than one tag box silently fell back to "no filter"
        # (tag=None), which re-triggered the default-hide-noise behavior.
        # Gal's own logscan.log confirmed this exactly: every search logged
        # after checking multiple tag boxes showed `tag=None`.
        #
        # This view just passes every checked tag straight through --
        # search_service.py's SearchService.search()/`_search()` is what
        # decides what "some checked" vs "every checked" actually means
        # (a real OR-narrow for a partial selection; "no filter at all,
        # same as unchecked" once every known tag is checked -- see that
        # module's docstring for the full v4.9.61 writeup on why "every
        # box checked" ended up matching severities/sources' own
        # convention after all, despite an initial attempt to treat tags
        # differently). It now takes `tags` (plural, OR across whatever's
        # checked) instead of the old single `tag`.

        self.query_error_label.setVisible(False)

        # "Searching..." indicator (v4.9.11, AC per Gal: "there is delay in
        # log explorer while waiting for search results"). Before this, a
        # search that took any real time at all (now that it genuinely can
        # -- v4.9.10's background thread means it's no longer forced to be
        # near-instant just to avoid freezing the window) gave zero visual
        # feedback while it ran: the results table/histogram just sat there
        # showing the PREVIOUS search's results (or nothing, on the very
        # first search) until the new ones suddenly appeared, which reads
        # as "did my query even register?" rather than "it's working."
        # match_count_label already exists for exactly this spot in the
        # layout (right above the results table) and _show_results() below
        # always either overwrites this text with the real "Showing N of M"
        # message or hides the label outright -- so this is guaranteed to
        # be replaced with the true final state the moment a result (or
        # error) actually arrives, never left stuck reading "Searching...".
        self.match_count_label.setText("Searching…")
        self.match_count_label.setVisible(True)

        # v4.9.10 (AC per Gal: "still stall several seconds" -- root-caused
        # via v4.9.8's own diagnostic logging to a broad filtered query
        # ("error or skybox") taking 5.6-12+ seconds, entirely on the UI
        # thread). The actual SQL runs on SearchWorker's own background
        # thread/connection (see search_worker.py).
        #
        # v4.9.116 (2026-08-31, US-73 part 1): this used to wait for that
        # worker via a nested QEventLoop -- kept the window responsive to
        # paint/input events, but this method itself, and every caller,
        # still didn't return until real results (or an error) were in
        # hand. Per Gal: "we just need to make the UI responsive anytime
        # with no relation to backend actions" -- genuinely non-blocking
        # now: the worker is started and this method returns immediately;
        # `_on_ok`/`_on_query_error`/`_on_error` below (connected to the
        # worker's signals) are what actually finish the search, whenever
        # the background thread gets there, via `_finish_search()`.
        params = dict(
            query_text=self.search_box.text(),
            severities=severities,
            sources=sources,
            tags=tags,
            since=self._since,
            until=self._until,
        )

        if self._search_service.db_path == ":memory:":
            # `:memory:` databases are private to the connection that
            # created them -- a worker thread opening its OWN connection
            # (required, see search_worker.py's docstring) would see a
            # completely separate, empty database, not this view's data.
            # Production never hits this: default_db_path() always
            # returns a real file. Only tests use ":memory:" (for speed/
            # isolation), so this path exists purely to keep those exact,
            # already-passing, synchronous tests correct -- there's no
            # real freeze to fix for an in-memory test database anyway.
            # Still synchronous by design (no thread involved at all), but
            # now also routes through _finish_search() like every other
            # exit, rather than returning directly.
            try:
                result = self._search_service.search(**params)
            except QueryError as exc:
                # v4.9.151: same "log it, don't leave logscan.log silent
                # about why" fix as the real-worker `_on_query_error()`
                # below -- see that function's own comment.
                logger.info("_run_search: query_error shown to user: %s", exc)
                self.query_error_label.setText(str(exc))
                self.query_error_label.setVisible(True)
                self._show_results([], 0)
                # US-36's new "always show a count" default would otherwise
                # show a misleading "0 matching records" right alongside
                # this real error -- AC3 requires the two stay visually
                # distinct, not conflated.
                self.match_count_label.setVisible(False)
                self._finish_search()
                return
            self._show_results(result.records, result.total_matches, result.hidden_by_default_count)
            self._finish_search()
            return

        worker = SearchWorker(self._search_service.db_path, params, self)

        def _on_ok(result) -> None:
            # v4.9.148 diagnostic timing, per real evidence in Gal's own
            # logscan.log during a heavy concurrent-ingest stress test:
            # `_finish_search()`'s own full-cycle log showed a 64.337s
            # total against `search()`'s own internal timing of only
            # 1.622s for the SAME search -- see search_worker.py's own
            # docstring update for the full writeup and what's already
            # been ruled out. This measures the ONE remaining un-timed
            # segment: how long Qt's queued cross-thread signal delivery
            # itself took, from the moment SearchWorker.run() called
            # `finished_ok.emit()` (on ITS thread) to this callback
            # actually running (on the MAIN thread). Purely additive --
            # no behavior change.
            if worker.emitted_at is not None:
                delivery_delay = time.perf_counter() - worker.emitted_at
                level = logger.warning if delivery_delay > 1.0 else logger.info
                level(
                    "SearchWorker: signal delivery delay (emit -> _on_ok running on main thread): %.3fs",
                    delivery_delay,
                )
            self._show_results(result.records, result.total_matches, result.hidden_by_default_count)
            self._finish_search()

        def _on_query_error(message: str) -> None:
            # v4.9.151 (real evidence -- Gal's own logscan.log): this
            # handler used to log nothing at all, unlike its sibling
            # _on_error() just below -- so the ONE line logscan.log ever
            # showed for this outcome was the generic "_run_search: full
            # ... cycle took 90.011s" from _finish_search(), with nothing
            # to say WHY, or that this was the (working-as-designed)
            # 90-second search time limit rather than an unexplained
            # freeze. search_service.py's own _with_search_time_limit now
            # also logs the real query/timing detail at the moment it
            # aborts; this line is the view-level confirmation that the
            # friendly message was actually shown to the user, matching
            # _on_error()'s own existing pattern.
            logger.info("_run_search: query_error shown to user: %s", message)
            self.query_error_label.setText(message)
            self.query_error_label.setVisible(True)
            self._show_results([], 0)
            # Same US-36 override as the ":memory:" branch above -- keep
            # the error message and the count label from both being shown
            # at once (AC3).
            self.match_count_label.setVisible(False)
            self._finish_search()

        def _on_error(message: str) -> None:
            # Visible on-screen now (v4.9.11), not just a warning buried in
            # logscan.log -- AC per Gal: "there is delay in log explorer
            # while waiting for search results", investigated against a
            # real log showing this exact path hit repeatedly (SQLite
            # "database is locked", see schema.connect()'s own comment for
            # the fix to the underlying cause). Before this, a genuine
            # background failure rendered as an empty table with NO
            # indication anything went wrong -- indistinguishable from a
            # real "0 matches" result, which is actively misleading: the
            # user has no way to tell "nothing matched" apart from
            # "the search itself broke." This message makes that
            # distinction visible even though the underlying busy_timeout
            # fix should make this path rare going forward.
            logger.warning("_run_search: background search failed unexpectedly (%s) -- showing no results", message)
            self.query_error_label.setText(
                f"Search couldn't complete and was not able to show results -- try again. (details: {message})"
            )
            self.query_error_label.setVisible(True)
            self._show_results([], 0)
            # Same US-36 override as above -- keep the error message and
            # the count label from both being shown at once (AC3).
            self.match_count_label.setVisible(False)
            self._finish_search()

        worker.finished_ok.connect(_on_ok)
        worker.query_error.connect(_on_query_error)
        worker.error.connect(_on_error)
        # v4.9.12's old writeup here documented a crash from connecting
        # QThread's own `finished` signal to `deleteLater()` BEFORE a
        # synchronous `wait()` call later in this same method -- deleteLater()
        # is a deferred delete, and Qt was free to run it during that
        # `wait()`'s own event-loop pumping, so `worker` could already be a
        # dangling C++ object by the time this method reached `wait()`/
        # `_show_results()`. That specific crash can't happen anymore:
        # nothing after `start()` below ever touches `worker` again --
        # `_on_ok`/`_on_query_error`/`_on_error` above only use the values
        # each signal hands them -- so `finished -> deleteLater()` is now
        # the standard, safe "fire and forget" QThread shape (same pattern
        # add_logs_view.py's own IngestWorker already uses).
        worker.finished.connect(worker.deleteLater)
        # Keeps a live Python reference for the worker's lifetime, same as
        # add_logs_view.py's `self._current_worker` -- not strictly required
        # for correctness (the QObject parent=self passed to SearchWorker()
        # above already keeps it alive), but makes the in-flight worker
        # inspectable/cancellable later without hunting through Qt's own
        # object tree.
        self._current_search_worker = worker
        worker.start()

    def _show_results(self, records: List[Dict], total_matches: int, hidden_by_default_count: int = 0) -> None:
        self._rows = [_row_from_record(r) for r in records]
        # US-79: re-apply whatever column sort is currently active (if any)
        # to this fresh page of rows, BEFORE populating the table -- per
        # Gal's own instruction ("re sort of the same page not rerun the
        # query"), a sort Gal already set stays in effect across subsequent
        # searches/filter changes rather than silently resetting to newest-
        # first every time a filter checkbox is toggled.
        self._apply_sort()
        self._populate_table()

        # 2026-08-20 (US-36, AC per Gal: "add in log explorer for the query
        # results - add total counter per every single search query").
        # Before this, the branch below was the ONLY place this label ever
        # became visible -- an ordinary query that returned everything on
        # screen (the common case; Gal's own logscan.log shows plenty of
        # these, e.g. "190/190 matches") left match_count_label hidden, so
        # the total was silently shown only once a query got big enough to
        # be truncated. Now every completed, non-error search shows a real
        # count, including a genuine zero -- callers on an ERROR path
        # (query_error_label already visible) explicitly hide this label
        # again right after calling this method, so a real failure is never
        # shown alongside a misleading "0 matching records" (AC3).
        #
        # 2026-08-23 addendum (real bug, per Gal): `hidden_by_default_count`
        # (see SearchResult's own comment in search_service.py) reports how
        # many rows of THIS page got silently stripped by the "No native
        # severity in source" / "Blank source line" default-hide filter.
        # Without this, a query like `severity:N/A OR severity:unknown`
        # against a database with Mac.log-shaped rows showed "Showing 0 of
        # at least 191,862 matching records -- narrow your filters..." --
        # every one of the fetched rows WAS one of those 191,862, just
        # hidden, and "narrow your filters" is actively wrong advice for
        # that case (the fix is the opposite: reveal the tag, don't narrow
        # further). Handled as its own branch so this case gets an honest,
        # actionable message instead of silently looking identical to a
        # real zero-match search.
        if records or not hidden_by_default_count:
            hidden_note = (
                f" ({hidden_by_default_count:,} more of the fetched rows are hidden by default -- "
                "tagged \"No native severity in source\" and/or \"Blank source line\"; check that "
                "tag under Filters -> Tags to see them.)"
                if hidden_by_default_count
                else ""
            )
            if total_matches > len(records):
                self.match_count_label.setText(
                    f"Showing {len(records):,} of at least {total_matches:,} matching records -- "
                    f"narrow your filters or query to see more precisely.{hidden_note}"
                )
            elif total_matches == 1:
                self.match_count_label.setText(f"1 matching record{hidden_note}")
            else:
                self.match_count_label.setText(f"{total_matches:,} matching records{hidden_note}")
        else:
            # records is empty AND every fetched row was hidden -- the
            # exact "0 of at least N" trap described above. total_matches
            # here is still the real, honest total (see SearchResult), so
            # tell the user that plainly instead of implying zero matches.
            self.match_count_label.setText(
                f"0 shown, but at least {total_matches:,} records match -- all "
                f"{hidden_by_default_count:,} fetched here are hidden by default (tagged "
                "\"No native severity in source\" and/or \"Blank source line\"). Check that tag "
                "under Filters -> Tags to see them; narrowing your query further will not help."
            )
        self.match_count_label.setVisible(True)

        buckets = compute_histogram(records, since=self._since, until=self._until, bucket_count=_HISTOGRAM_BUCKETS)
        self.histogram.set_buckets(buckets)
        self.histogram.setVisible(True)

    def _on_header_clicked(self, column_index: int) -> None:
        """US-79: clicking a results-table column header sorts the
        currently-displayed page of rows by that column -- client-side
        only, per Gal's explicit direction (see self._sort_column's own
        comment in __init__). Clicking the SAME header again toggles
        ascending/descending, matching the familiar spreadsheet/file-
        explorer convention; clicking a DIFFERENT header switches to that
        column, starting ascending."""
        if column_index == self._sort_column:
            self._sort_ascending = not self._sort_ascending
        else:
            self._sort_column = column_index
            self._sort_ascending = True

        order = Qt.SortOrder.AscendingOrder if self._sort_ascending else Qt.SortOrder.DescendingOrder
        self.results_table.horizontalHeader().setSortIndicator(column_index, order)

        self._apply_sort()
        self._populate_table()

    def _sort_key_for_column(self, column_index: int):
        """Returns a key function for sorting self._rows by one results-
        table column, or None for a column with no defined sort (there
        currently isn't one -- all 4 columns are sortable -- kept as an
        explicit fallback rather than assuming every future column will be).

        Timestamp (0): sorts on the already-formatted display string
        (_format_display_timestamp()'s "YYYY-MM-DD HH:MM:SS.mmm", or the
        literal "unknown" for a record with no timestamp at all) rather
        than re-parsing it -- that format is fixed-width and zero-padded,
        so plain lexicographic order already matches chronological order;
        "unknown" sorts after any real date (all digits < 'u' in ASCII),
        landing timestamp-less rows at the end ascending / start
        descending, which reads the same as UNKNOWN severity's own
        placement below.

        Severity (1): via _SEVERITY_SORT_RANK, not a text sort -- see that
        constant's own comment for why (would otherwise sort FATAL before
        WARN, alphabetically).

        Source (2) / Message (3): case-insensitive text sort on the
        display value shown in that column (source_label is the basename
        already shown in the cell, not the full source_path)."""
        if column_index == 0:
            return lambda row: row.timestamp
        if column_index == 1:
            return lambda row: _SEVERITY_SORT_RANK.get(row.severity, 6)
        if column_index == 2:
            return lambda row: row.source_label.lower()
        if column_index == 3:
            return lambda row: row.message.lower()
        return None

    def _apply_sort(self) -> None:
        """Sorts self._rows in place per the active self._sort_column/
        self._sort_ascending state. A no-op while no column has been
        clicked yet (self._sort_column is None), leaving rows in
        SearchService's own natural order (newest-first)."""
        if self._sort_column is None:
            return
        key_fn = self._sort_key_for_column(self._sort_column)
        if key_fn is None:
            return
        # Python's sort is stable, so rows that tie on the sort key (e.g.
        # two rows with the exact same millisecond timestamp) keep their
        # prior relative order rather than jumping around unpredictably.
        self._rows.sort(key=key_fn, reverse=not self._sort_ascending)

    def _populate_table(self) -> None:
        # Full teardown before repopulating -- see v3's stale-cell-widget
        # bleed-through fix, still relevant since severity_table_item still
        # sets background/foreground per cell.
        #
        # NOTE (2026-08-12): deliberately NOT chunked with
        # QApplication.processEvents() the way add_logs_view.py's store
        # step is. Measured locally: populating all MAX_RESULTS (2,000)
        # rows takes ~18ms, nowhere near what would need mid-loop
        # yielding, and adding processEvents() here would open a real
        # reentrancy window (a checkbox click processed mid-rebuild could
        # call _run_search() -> _populate_table() again while this loop
        # is still iterating over the OLD self._rows, interleaving two
        # partial rebuilds into the same table). Not worth that risk for
        # an unconfirmed benefit -- see _run_search()'s new timing log
        # for how this gets diagnosed for real instead.
        self.results_table.setRowCount(0)
        self.results_table.setRowCount(len(self._rows))
        for row_index, row in enumerate(self._rows):
            self.results_table.setItem(row_index, 0, _timestamp_table_item(row))
            self.results_table.setItem(row_index, 1, severity_table_item(row.severity))
            self.results_table.setItem(row_index, 2, QTableWidgetItem(row.source_label))
            self.results_table.setItem(row_index, 3, QTableWidgetItem(row.message))
        self.detail_panel.setVisible(False)

        # 2026-08-21 fix ("record_details_display_bug", real Steps Recorder
        # repro from Gal: a `severity:unknown or severity:n/a` filter query
        # was run right after clicking a row elsewhere in the (unfiltered)
        # table -- his own logscan.log shows that row's context_lines()
        # lookup was still in flight (ContextLinesWorker, up to 2.4s under
        # concurrent heavy ingest -- same DB-contention class as US-40/the
        # Acknowledge-button delay) when the new, narrower search finished
        # and repopulated this table. _render_detail()'s existing
        # `_detail_render_generation` staleness guard (v4.9.15) was built to
        # catch a NEWER ROW CLICK superseding an older one -- but a
        # search/filter change never bumped that counter, so it looked like
        # nothing had changed. The old row's slow lookup then finished,
        # sailed past the guard, and called `self.detail_panel.setVisible
        # (True)` with content for a row that was no longer even part of the
        # just-refreshed result set (no row highlighted to match it) --
        # exactly the mismatched Record Detail content Gal's recording
        # shows. Bumping the SAME generation counter here means any
        # in-flight render started before this repopulation is recognized
        # as stale by that existing guard and abandons itself instead of
        # re-showing outdated content -- the panel simply stays hidden
        # (already set above) until the user clicks a row in the CURRENT
        # results.
        #
        # v4.9.116 (US-73 part 1): `_run_search()` now ALSO bumps this same
        # counter the instant a new filter/search cycle is triggered (see
        # that method's own comment) -- needed once search became async,
        # since this method's bump can no longer be counted on to happen
        # before a racing context-lines lookup's own stale-render check
        # runs. This bump stays here too, deliberately redundant: it's what
        # actually clears `_pending_detail_row` for a row that dropped out
        # of the just-refreshed result set, and costs nothing extra to keep.
        self._detail_render_generation += 1
        # 2026-08-29: a click queued via the coalescing guard below
        # (_context_lookup_in_flight) might be pending for a row that
        # isn't even part of the just-refreshed result set anymore --
        # drop it rather than rendering a stale row once the in-flight
        # lookup finishes.
        self._pending_detail_row = None

    # ---- time range: preset combo, since/until fields, and histogram
    # drag-zoom all write into the same (self._since, self._until) state ----

    def _on_time_preset_changed(self, label: str) -> None:
        if self._suppress_filter_signals:
            return
        if label == "Custom":
            return  # only reached by the code below re-selecting it -- no new bounds to compute
        since, until = self._preset_bounds(label)
        self._set_time_range(since, until, preset_label=label)
        self._run_search()

    def _preset_bounds(self, label: str) -> tuple:
        if label == "All time":
            return None, None
        bounds = self._search_service.time_bounds()
        anchor = datetime.fromisoformat(bounds[1]) if bounds else datetime.now(timezone.utc)
        deltas = {
            "Last 1 hour": timedelta(hours=1),
            "Last 24 hours": timedelta(hours=24),
            "Last 7 days": timedelta(days=7),
        }
        delta = deltas.get(label)
        if delta is None:
            return None, None
        # timespec="minutes" (2026-08-13, AC per Gal: two screenshots showing
        # the since/until boxes reading a nonsense "17.209182+00:00") --
        # anchor/anchor-delta are real datetimes, and plain .isoformat() on
        # one that happens to carry a nonzero microsecond component (e.g.
        # from a record's own sub-second timestamp used as the histogram's
        # max) renders as "...T14:52:17.209182+00:00": 32 characters, far
        # wider than since_input/until_input's field width. Since QLineEdit
        # scrolls to keep the cursor visible and setText() always leaves the
        # cursor at the END of the new text, Gal was seeing only the tail of
        # that string -- "17.209182+00:00" -- with no indication it was cut
        # off, not the actual bug it looked like. There's no legitimate use
        # for sub-minute precision on a *preset* boundary anyway (nobody
        # picks "Last 24 hours" and cares about the exact second), so this
        # rounds to the minute at the source instead of trying to special-
        # case display-vs-filtering later -- both since/until's SQL
        # comparison (compiler.py's _parse_time_value(), a straight
        # datetime.fromisoformat()) and the round-trip through
        # _on_time_fields_edited() (if Gal tabs through the field without
        # retyping it) handle a minute-precision ISO string exactly as well
        # as a microsecond-precision one.
        # since floors to the minute (widening the window earlier is always
        # safe) but until must CEIL, not floor -- flooring the upper bound
        # would silently exclude every record between :00 and the anchor's
        # real second/microsecond, which is exactly the regression this
        # caught in test_time_preset_all_time_then_last_1_hour_narrows_
        # results (5 sample records seconds apart all within the last hour
        # dropped to 1 once `until` got floored past their real timestamps).
        since_dt = (anchor - delta).replace(second=0, microsecond=0)
        until_floor = anchor.replace(second=0, microsecond=0)
        until_dt = until_floor if until_floor == anchor else until_floor + timedelta(minutes=1)
        return since_dt.isoformat(timespec="minutes"), until_dt.isoformat(timespec="minutes")

    def _on_time_fields_edited(self) -> None:
        since = self.since_input.text().strip() or None
        until = self.until_input.text().strip() or None
        self._set_time_range(since, until, preset_label="Custom")
        self._run_search()

    def _on_histogram_range_selected(self, since: str, until: str) -> None:
        self._set_time_range(since, until, preset_label="Custom")
        self._run_search()

    def _on_histogram_reset(self) -> None:
        self._set_time_range(None, None, preset_label="All time")
        self._run_search()

    def _set_time_range(self, since: Optional[str], until: Optional[str], preset_label: str) -> None:
        # v4.9.13: one log line covers all three real entry points (preset
        # combo, since/until fields typed directly, histogram drag-zoom/
        # double-click-reset) since they all funnel through here -- cheaper
        # and more reliable than logging each entry point separately and
        # risking one of them drifting out of sync later.
        if not self._suppress_filter_signals:
            logger.info("Time range changed: %s (since=%s until=%s)", preset_label, since, until)
        self._since = since
        self._until = until
        self._suppress_filter_signals = True
        self.since_input.setText(_format_time_for_field(since))
        self.until_input.setText(_format_time_for_field(until))
        index = self.time_preset_combo.findText(preset_label)
        if index >= 0:
            self.time_preset_combo.setCurrentIndex(index)
        self._suppress_filter_signals = False

    # ---- row click -> detail panel ----

    def _toggle_detail_collapsed(self) -> None:
        """Collapses/expands the WHOLE Record detail panel at once (2026-08-13,
        AC per Gal: "need to fix the bottom windows in log explorer to be
        expandable and collapsible" -- confirmed via follow-up question:
        "Whole panel needs a collapse"). Distinct from StackTracePanel's/
        ContextLinesPanel's own inner collapse toggles (those still work
        independently, per Gal: "the individual toggles work fine") -- this
        one hides ALL of detail_content (fields, source path, stack trace,
        context lines together) so the panel stops pushing the rest of the
        page down, while the header (heading + this button) stays visible
        so it's always obvious there's a record selected and how to bring
        the detail back.

        Toggles self.detail_scroll (the QScrollArea added 2026-08-13, same
        AC as the splitter this panel now lives in), not detail_content
        directly -- hiding detail_content alone would leave the now-empty
        scroll area's frame/scrollbar space visibly reserved."""
        # v4.9.13 (AC per Gal: "add more logs for every step in the app
        # flow" -- also directly useful for the still-open "expand button
        # doesn't do nothing" report: if a click on this button ever
        # doesn't produce this log line, that proves the click isn't
        # reaching this handler at all, rather than reaching it and doing
        # nothing visible -- two very different bugs to chase).
        self._detail_collapsed = not self._detail_collapsed
        logger.info("Detail panel toggled: now %s", "collapsed" if self._detail_collapsed else "expanded")
        self.detail_scroll.setVisible(not self._detail_collapsed)
        self.detail_collapse_button.setText("▼ Expand" if self._detail_collapsed else "▲ Collapse")

    def _on_row_clicked(self, row_index: int, _column: int) -> None:
        # Full cycle timing (2026-08-15, v4.9.8, AC per Gal: "again UI
        # freezing for long seconds" -- a screenshot showing a search
        # itself already completed and rendered (confirmed fast in his own
        # logscan.log: "97/97 matches in 0.119s"), so whatever froze next
        # happened somewhere AFTER that -- and clicking a row to see its
        # detail (this method) was, until now, completely uninstrumented,
        # same gap `_run_search()`'s own timing (added 2026-08-12, see
        # that method's comment) already closed for searching itself.
        # `SearchService.context_lines()` now times its own SQL query
        # (search_service.py, v4.9.8); this wraps the WHOLE click->detail
        # cycle (context_lines() + building StackTracePanel/
        # ContextLinesPanel's widgets) so a slow widget-construction step,
        # not just a slow query, would also show up here.
        started = time.perf_counter()
        try:
            self._render_detail(self._rows[row_index])
        finally:
            elapsed = time.perf_counter() - started
            level = logger.warning if elapsed > 1.0 else logger.info
            level("_on_row_clicked: full click->detail cycle took %.3fs", elapsed)

    def _context_lines_for(self, row: _DisplayRow) -> List[ContextLine]:
        if not row.is_real or row.record_id is None or row.line_number is None:
            return sample_context_lines(row.timestamp, row.severity, row.source_label, row.message)
        records = self._context_lines_records(row.source_path, row.line_number)
        if len(records) <= 1:
            return sample_context_lines(row.timestamp, row.severity, row.source_label, row.message)
        return [
            ContextLine(
                timestamp=_format_display_timestamp(r.get("timestamp")),
                severity=r.get("severity") or "UNKNOWN",
                source=os.path.basename(r.get("source") or "") or r.get("source") or "",
                message=r.get("message") or "",
                is_target=(r.get("id") == row.record_id),
            )
            for r in records
        ]

    def _context_lines_records(self, source_path: str, line_number: int) -> List[Dict]:
        # v4.9.13 (AC per Gal: "same UI not responding issue" -- root-
        # caused via his own logscan.log to context_lines() itself: this
        # method's SQL had been running fully synchronously on the UI
        # thread since it was first written, and now takes up to 47.175s
        # against his ~3.5M-record database -- long enough on its own to
        # make Windows mark the window "(Not Responding)", the exact
        # symptom in his screenshots). Mirrors the original (pre-v4.9.116)
        # _run_search_uninstrumented()'s SearchWorker wiring exactly,
        # including the same ":memory:" bypass -- this method was NOT part
        # of the v4.9.116 async conversion, still uses the original
        # blocking-nested-QEventLoop shape
        # (a worker thread opening its own connection to ":memory:" would
        # see a separate, empty database -- production never hits this,
        # only tests) and the same explicit-deleteLater()-after-wait()
        # care that fixed v4.9.12's "SearchWorker already deleted" crash --
        # that same race is just as possible here if `finished` were ever
        # wired straight to deleteLater() again.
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

    def _render_detail(self, row: _DisplayRow) -> None:
        """Coalescing wrapper around `_render_detail_once()` (2026-08-29,
        AC per Gal, real logscan.log: SEVEN overlapping "_on_row_clicked:
        full click->detail cycle" lines, 32-51s EACH, all finishing within
        the same second, while heavy concurrent DB activity was also
        going on). v4.9.15's `_detail_render_generation` guard (see
        `_render_detail_once()` below) already made this CORRECT -- a
        stale render can no longer corrupt a newer one -- but every single
        click, even ones superseded before their query ever ran, still
        started its own brand-new `ContextLinesWorker` + its own new
        database connection. That's real, and entirely avoidable, cost:
        `_context_lookup_in_flight` here means "a lookup is already
        running" -- a click that lands while one is in flight doesn't
        start a second one; it just records itself as `_pending_detail_row`
        and returns immediately (still bumping `_detail_render_generation`
        first, exactly as before, so the ALREADY-in-flight lookup still
        correctly recognizes it's gone stale once it finishes). Once the
        in-flight lookup returns, this wrapper's own loop notices the
        pending row and runs exactly one more lookup for it -- and keeps
        doing that for however many more clicks land in the meantime --
        so a burst of N rapid clicks costs at most one lookup per real
        "settle point" along the way, never one per click."""
        if self._context_lookup_in_flight:
            self._detail_render_generation += 1
            self._pending_detail_row = row
            return

        self._context_lookup_in_flight = True
        try:
            while True:
                self._render_detail_once(row)
                next_row = self._pending_detail_row
                self._pending_detail_row = None
                if next_row is None:
                    return
                row = next_row
        finally:
            self._context_lookup_in_flight = False

    def _render_detail_once(self, row: _DisplayRow) -> None:
        # v4.9.15: see _detail_render_generation's own comment in __init__
        # for the full mechanism/root-cause writeup. Every call claims the
        # NEXT generation number as soon as it starts -- this makes it the
        # "current" render immediately, so an OUTER call still waiting on
        # its own (now-superseded) context-lines lookup can tell, once
        # that lookup finally returns, whether it's still the current
        # render or has gone stale.
        self._detail_render_generation += 1
        my_generation = self._detail_render_generation

        while self._detail_layout.count():
            child = self._detail_layout.takeAt(0)
            if child.widget():
                child.widget().deleteLater()

        # A newly-clicked row now respects the user's own last explicit
        # collapse/expand choice (made via _toggle_detail_collapsed(),
        # the "▲ Collapse" / "▼ Expand" button) instead of always forcing
        # the panel back open. Originally (2026-08-13) every new row
        # forced self._detail_collapsed = False, on the theory that
        # collapsing was a "per-viewing convenience" that shouldn't
        # silently hide the NEXT record's detail without the user
        # noticing. That reasoning doesn't hold for Gal's actual usage:
        # rapidly clicking through many rows of a broad ERROR/UNKNOWN
        # query while the panel forcibly re-expands (eating ~14 rows'
        # worth of vertical space) on every single click -- reported
        # 2026-08-18, with screenshots: "please fix the expand window
        # for record detail, its interfere to my work." The detail
        # content itself is still fully rebuilt below regardless of
        # collapsed state (fields/stack trace/context lines, gated by
        # my_generation), so nothing about WHICH record is selected is
        # lost when collapsed -- only the panel's visibility follows the
        # user's last explicit choice now, same as any other
        # collapse/expand control in the app (sidebar, filter panel).
        self.detail_scroll.setVisible(not self._detail_collapsed)
        self.detail_collapse_button.setText("▼ Expand" if self._detail_collapsed else "▲ Collapse")

        fields = QLabel(f"{row.timestamp}    Severity: {row.severity}    Source: {row.source_label}")
        fields.setObjectName("explorer-detail-fields")
        fields.setProperty("secondaryText", True)
        self._detail_layout.addWidget(fields)

        if row.timestamp_is_inferred:
            inferred_note = QLabel(
                "~ Inferred timestamp -- this line's own timestamp didn't match a "
                "known log format, so this is the time the file was ingested instead, "
                "not the log's real time."
            )
            inferred_note.setObjectName("explorer-detail-timestamp-inferred")
            inferred_note.setStyleSheet("color: #b45309; font-size: 9pt; font-style: italic;")
            inferred_note.setWordWrap(True)
            self._detail_layout.addWidget(inferred_note)

        source_path_row = make_source_path_row(row.source_path, testid_prefix="explorer")
        self._detail_layout.addWidget(source_path_row)

        if row.stack_trace:
            stack_panel = StackTracePanel(row.stack_trace, testid_prefix="explorer")
            self._detail_layout.addWidget(stack_panel)
        elif row.is_real:
            no_trace = QLabel("No exception/stack trace for this record.")
            no_trace.setStyleSheet("color: #94a3b8; font-style: italic;")
            self._detail_layout.addWidget(no_trace)
        else:
            trace = sample_stack_trace(row.message)
            stack_panel = StackTracePanel(trace, testid_prefix="explorer")
            self._detail_layout.addWidget(stack_panel)

        context_lines = self._context_lines_for(row)

        # v4.9.15: this call may have just spent anywhere from a few
        # milliseconds to (under heavy concurrent load) tens of seconds
        # blocked inside _context_lines_for()'s nested QEventLoop -- which,
        # by pumping events, can let a NEW row click land while this call
        # was still waiting. 2026-08-29: that newer click no longer
        # re-enters this method directly (see `_render_detail()`'s own
        # coalescing wrapper above) -- it just bumps
        # `_detail_render_generation` and records itself as
        # `_pending_detail_row`, so THIS call's own generation is already
        # stale by the time it wakes up. Appending this STALE row's context
        # panel on top of whatever's currently in the layout would corrupt
        # it with mismatched content -- so a render that's gone stale
        # simply stops here instead of touching the layout further; the
        # wrapper's own loop picks up `_pending_detail_row` right after
        # this method returns.
        if self._detail_render_generation != my_generation:
            # 2026-08-21: this now also catches the case where the results
            # were re-filtered/re-searched (_populate_table() bumps this
            # same counter) while this row's context-lines lookup was still
            # in flight -- not just a newer row click superseding an older
            # one (the original v4.9.15 case this guard was built for).
            logger.info(
                "_render_detail: abandoning a stale render for %s -- a newer row was "
                "clicked, or the results were re-filtered, while its context-lines "
                "lookup was still in flight",
                row.source_path,
            )
            return

        context_panel = ContextLinesPanel(context_lines, testid_prefix="explorer")
        self._detail_layout.addWidget(context_panel)

        self.detail_panel.setVisible(True)
