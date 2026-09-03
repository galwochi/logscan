"""HistogramWidget: the time histogram half of US-14's AC1 ("Time
histogram + matching log list render together and stay in sync") and the
click-and-drag-to-zoom test step ("Click-and-drag on the histogram to
zoom; confirm the log list narrows to that window").

A custom-painted QWidget rather than QtCharts or matplotlib -- this
project has stayed dependency-light throughout (US-03's stack decision,
and e.g. `severity_table_item()` choosing plain QTableWidgetItems over
per-row custom widgets for performance); a bar chart with a draggable
selection is simple enough to draw directly with QPainter, and doing so
means no new dependency risk on whatever subset of PySide6 add-ons ends up
installed on Gal's machine.

This widget is deliberately "dumb": it draws whatever list of
`search_service.HistogramBucket` it's handed via `set_buckets()`, and
reports a drag-selected time range back via the `rangeSelected` signal --
it does not know about SearchService, filters, or the results table.
ExplorerView owns turning `rangeSelected` into a new search() call and a
freshly recomputed bucket list, which is what keeps the chart and the
table showing the exact same window rather than two views that could
silently drift apart.

US-66 (2026-08-27, AC per Gal: "every record in graph will be able to be
clicked and the relevant logs lines appear in log explorer") extends this:
a plain click on a single bar -- not just a dragged range -- now ALSO
emits `rangeSelected`, scoped to just that one bucket's own (start, end).
DashboardView already wires `rangeSelected` on its two histograms straight
to "navigate to Log Explorer with this time range" (and severities, for
the error-rate chart), so this one widget-level change is what makes
every bar on Dashboard clickable with no DashboardView changes needed --
see mouseReleaseEvent()'s own comment for how this is disambiguated from
a double-click (which resets the zoom, an unrelated existing gesture).
"""

from __future__ import annotations

from typing import List, Optional

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import QApplication, QToolTip, QWidget

from logscan_desktop_app import theme
from logscan_desktop_app.search_service import HistogramBucket

# Below this drag distance (pixels), a press-drag-release is treated as a
# click, not a zoom gesture -- otherwise an ordinary click (0px of actual
# drag, but mouse hardware jitter can register 1-2px) would zoom to a
# near-zero time window every time.
_MIN_DRAG_PIXELS = 4

_AXIS_COLOR = "#94a3b8"
_BAR_COLOR = theme.ACCENT
_SELECTION_COLOR = "#2563eb55"  # accent blue, translucent (alpha in hex)
_EMPTY_TEXT_COLOR = "#94a3b8"


class HistogramWidget(QWidget):
    # Emitted on a completed drag-select: (since_iso, until_iso).
    rangeSelected = Signal(str, str)
    # Emitted on a double-click anywhere on the chart -- ExplorerView
    # treats this as "clear the zoom / go back to the active time-range
    # preset", the natural undo for a drag-zoom.
    resetRequested = Signal()

    def __init__(self, testid_prefix: str = "histogram", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName(f"{testid_prefix}-histogram")
        self.setMinimumHeight(110)
        self.setMouseTracking(True)
        self._buckets: List[HistogramBucket] = []
        self._drag_start_x: Optional[float] = None
        self._drag_current_x: Optional[float] = None
        # US-66 (2026-08-27): a plain click on a single bar now also
        # navigates -- see mouseReleaseEvent()'s own comment for the full
        # double-click disambiguation this requires.
        self._pending_click_timer: Optional[QTimer] = None
        self._suppress_next_click = False

    def set_buckets(self, buckets: List[HistogramBucket]) -> None:
        self._buckets = list(buckets)
        self._drag_start_x = None
        self._drag_current_x = None
        self._cancel_pending_click()
        self.update()

    # ---- geometry helpers ----

    def _plot_rect(self) -> QRectF:
        margin_bottom = 18  # room for the since/until axis labels
        return QRectF(0, 0, self.width(), max(0, self.height() - margin_bottom))

    def _bucket_index_for_x(self, x: float) -> Optional[int]:
        if not self._buckets:
            return None
        rect = self._plot_rect()
        if rect.width() <= 0:
            return None
        fraction = min(1.0, max(0.0, (x - rect.left()) / rect.width()))
        index = int(fraction * len(self._buckets))
        return min(index, len(self._buckets) - 1)

    # ---- painting ----

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 (Qt override)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        rect = self._plot_rect()

        if not self._buckets:
            painter.setPen(QColor(_EMPTY_TEXT_COLOR))
            painter.drawText(rect.toRect(), Qt.AlignmentFlag.AlignCenter, "No data to chart yet")
            painter.end()
            return

        max_count = max((b.count for b in self._buckets), default=0)
        bar_width = rect.width() / len(self._buckets)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(_BAR_COLOR))
        for i, bucket in enumerate(self._buckets):
            if max_count > 0 and bucket.count > 0:
                bar_height = max(1.0, (bucket.count / max_count) * (rect.height() - 4))
            else:
                bar_height = 0
            x = rect.left() + i * bar_width
            y = rect.bottom() - bar_height
            painter.drawRect(QRectF(x + 0.5, y, max(1.0, bar_width - 1), bar_height))

        # Baseline.
        painter.setPen(QPen(QColor(_AXIS_COLOR), 1))
        painter.drawLine(QPointF(rect.left(), rect.bottom()), QPointF(rect.right(), rect.bottom()))

        # Selection overlay while dragging.
        if self._drag_start_x is not None and self._drag_current_x is not None:
            left = min(self._drag_start_x, self._drag_current_x)
            right = max(self._drag_start_x, self._drag_current_x)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(_SELECTION_COLOR))
            painter.drawRect(QRectF(left, rect.top(), right - left, rect.height()))

        # since/until axis labels.
        painter.setPen(QColor(_AXIS_COLOR))
        font = painter.font()
        font.setPointSize(max(7, font.pointSize() - 2))
        painter.setFont(font)
        since_label = _short_label(self._buckets[0].start)
        until_label = _short_label(self._buckets[-1].end)
        painter.drawText(
            QRectF(rect.left(), rect.bottom() + 2, rect.width() / 2, 16),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            since_label,
        )
        painter.drawText(
            QRectF(rect.left() + rect.width() / 2, rect.bottom() + 2, rect.width() / 2, 16),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            until_label,
        )
        painter.end()

    # ---- click-and-drag-to-zoom (US-14 test step 2) ----

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._buckets:
            self._drag_start_x = event.position().x()
            self._drag_current_x = self._drag_start_x

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._drag_start_x is not None:
            self._drag_current_x = event.position().x()
            self.update()
        else:
            self._show_hover_tooltip(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._drag_start_x is None:
            return
        start_x, end_x = self._drag_start_x, event.position().x()
        self._drag_start_x = None
        self._drag_current_x = None
        self.update()

        if abs(end_x - start_x) >= _MIN_DRAG_PIXELS:
            left_index = self._bucket_index_for_x(min(start_x, end_x))
            right_index = self._bucket_index_for_x(max(start_x, end_x))
            if left_index is None or right_index is None:
                return
            since = self._buckets[left_index].start
            until = self._buckets[right_index].end
            self.rangeSelected.emit(since, until)
            return

        # US-66 (2026-08-27, AC per Gal: "every record in graph will be
        # able to be clicked and the relevant logs lines appear in log
        # explorer") -- a plain click (0px of drag) on a single bar now
        # also navigates, to just that one bucket's own time span,
        # instead of being a pure no-op as it was before this fix.
        #
        # This release is ALSO the first half of every double-click
        # (Qt's real event order for a double-click is: press, release,
        # press, doubleClick, release) -- there is no way to tell, at
        # this first release, whether a second click is about to follow
        # it. So instead of emitting immediately, the navigation is
        # deferred by exactly Qt's own double-click interval and
        # cancelled in mouseDoubleClickEvent() below if a real double-
        # click does land -- otherwise a double-click (meant to reset
        # the zoom, see resetRequested below) would always fire a
        # spurious single-bucket zoom just before undoing it.
        #
        # `_suppress_next_click` handles the SECOND release of a genuine
        # double-click: mouseDoubleClickEvent() fires (and emits
        # resetRequested) before that second release is delivered, so
        # without this flag that release would schedule yet another
        # pending click of its own, right after the reset.
        if self._suppress_next_click:
            self._suppress_next_click = False
            return
        index = self._bucket_index_for_x(end_x)
        if index is None:
            return
        bucket = self._buckets[index]
        self._cancel_pending_click()
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(lambda: self.rangeSelected.emit(bucket.start, bucket.end))
        timer.start(QApplication.doubleClickInterval())
        self._pending_click_timer = timer

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self._cancel_pending_click()
        self._suppress_next_click = True
        self.resetRequested.emit()

    def _cancel_pending_click(self) -> None:
        if self._pending_click_timer is not None:
            self._pending_click_timer.stop()
            self._pending_click_timer = None

    def _show_hover_tooltip(self, event: QMouseEvent) -> None:
        index = self._bucket_index_for_x(event.position().x())
        if index is None:
            QToolTip.hideText()
            return
        bucket = self._buckets[index]
        record_word = "record" if bucket.count == 1 else "records"
        QToolTip.showText(
            event.globalPosition().toPoint(),
            f"{bucket.count:,} {record_word}\n{_short_label(bucket.start)} – {_short_label(bucket.end)}",
            self,
        )


def _short_label(iso_timestamp: str) -> str:
    # "2026-08-11T09:14:02+00:00" -> "2026-08-11 09:14" -- enough precision
    # to orient by, without crowding the axis with seconds/microseconds/
    # timezone offset.
    text = iso_timestamp.replace("T", " ")
    return text[:16]
