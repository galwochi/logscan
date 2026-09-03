"""Tests for HistogramWidget (US-14 AC1: "Time histogram + matching log
list render together and stay in sync"), its click-and-drag-to-zoom
behavior (US-14 test step 2: "Click-and-drag on the histogram to zoom;
confirm the log list narrows to that window"), and US-66's single-bar
click-to-navigate (2026-08-27, AC per Gal: "every record in graph will
be able to be clicked and the relevant logs lines appear in log
explorer").

A plain click on a bar is deferred by `QApplication.doubleClickInterval()`
before it emits `rangeSelected` (see histogram_widget.py's own comment on
mouseReleaseEvent() for why: it must stay cancellable in case a second
click turns this into a double-click/reset instead). Tests below that
need to observe the deferred emit use `qtbot.wait()` past that interval.

Run with: python -m pytest tests/ -v
"""

from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from logscan_desktop_app.histogram_widget import HistogramWidget
from logscan_desktop_app.search_service import HistogramBucket


def _past_click_interval_ms() -> int:
    # Called from inside a test body (after qtbot has guaranteed a
    # QApplication exists), never at import time.
    return QApplication.doubleClickInterval() + 100


def _buckets(n=10):
    return [
        HistogramBucket(start=f"2026-08-11T09:{14 + i:02d}:00+00:00", end=f"2026-08-11T09:{15 + i:02d}:00+00:00", count=i)
        for i in range(n)
    ]


def test_starts_empty_and_does_not_crash_on_paint(qtbot):
    widget = HistogramWidget()
    qtbot.addWidget(widget)
    widget.resize(300, 100)
    assert widget._buckets == []
    widget.repaint()  # must not raise on an empty bucket list


def test_set_buckets_stores_them(qtbot):
    widget = HistogramWidget()
    qtbot.addWidget(widget)
    widget.resize(400, 120)

    buckets = _buckets()
    widget.set_buckets(buckets)
    assert widget._buckets == buckets


def test_drag_across_the_widget_emits_range_selected(qtbot):
    widget = HistogramWidget()
    qtbot.addWidget(widget)
    widget.resize(400, 120)
    widget.set_buckets(_buckets(10))

    received = []
    widget.rangeSelected.connect(lambda since, until: received.append((since, until)))

    QTest.mousePress(widget, Qt.MouseButton.LeftButton, pos=QPointF(20, 60).toPoint())
    QTest.mouseMove(widget, pos=QPointF(380, 60).toPoint())
    QTest.mouseRelease(widget, Qt.MouseButton.LeftButton, pos=QPointF(380, 60).toPoint())

    assert len(received) == 1
    since, until = received[0]
    # A near-full-width drag should span close to the first bucket's start
    # to the last bucket's end.
    assert since == widget._buckets[0].start
    assert until == widget._buckets[-1].end


def test_a_tiny_drag_is_treated_as_a_click_not_a_drag_zoom(qtbot):
    """A sub-threshold drag must never be treated as a genuine
    drag-zoom (which would span an arbitrary, jitter-sized range) --
    it's a click, so (per US-66) it schedules a single-bucket
    navigation instead. Confirmed here by the fact that nothing is
    emitted synchronously (a real drag-zoom emits immediately); the
    deferred click-navigation itself is covered by the dedicated
    US-66 tests below."""
    widget = HistogramWidget()
    qtbot.addWidget(widget)
    widget.resize(400, 120)
    widget.set_buckets(_buckets(10))

    received = []
    widget.rangeSelected.connect(lambda since, until: received.append((since, until)))

    QTest.mousePress(widget, Qt.MouseButton.LeftButton, pos=QPointF(100, 60).toPoint())
    QTest.mouseMove(widget, pos=QPointF(101, 60).toPoint())  # 1px -- below _MIN_DRAG_PIXELS
    QTest.mouseRelease(widget, Qt.MouseButton.LeftButton, pos=QPointF(101, 60).toPoint())

    assert received == []  # not yet -- the click-navigation is deferred


# ==== US-66 (2026-08-27, AC per Gal: "every record in graph will be able
# to be clicked and the relevant logs lines appear in log explorer") --
# a plain click on a single bar now also navigates, scoped to just that
# bucket's own time span. ====


def test_a_plain_click_on_a_bar_navigates_to_just_that_buckets_range(qtbot):
    widget = HistogramWidget()
    qtbot.addWidget(widget)
    widget.resize(400, 120)
    widget.set_buckets(_buckets(10))

    received = []
    widget.rangeSelected.connect(lambda since, until: received.append((since, until)))

    # A bar near the middle -- bucket index 5 of 10 across a 400px-wide
    # plot area (40px per bar): x=220 lands inside bucket 5.
    QTest.mouseClick(widget, Qt.MouseButton.LeftButton, pos=QPointF(220, 60).toPoint())
    assert received == []  # deferred -- not yet, see module docstring

    qtbot.wait(_past_click_interval_ms())

    assert len(received) == 1
    since, until = received[0]
    assert since == widget._buckets[5].start
    assert until == widget._buckets[5].end


def test_clicking_different_bars_navigates_to_each_ones_own_range(qtbot):
    widget = HistogramWidget()
    qtbot.addWidget(widget)
    widget.resize(400, 120)
    widget.set_buckets(_buckets(10))

    received = []
    widget.rangeSelected.connect(lambda since, until: received.append((since, until)))

    QTest.mouseClick(widget, Qt.MouseButton.LeftButton, pos=QPointF(20, 60).toPoint())  # bucket 0
    qtbot.wait(_past_click_interval_ms())

    assert received == [(widget._buckets[0].start, widget._buckets[0].end)]


def test_a_click_with_no_buckets_does_not_emit_or_crash(qtbot):
    widget = HistogramWidget()
    qtbot.addWidget(widget)
    widget.resize(400, 120)

    received = []
    widget.rangeSelected.connect(lambda since, until: received.append((since, until)))

    QTest.mouseClick(widget, Qt.MouseButton.LeftButton, pos=QPointF(200, 60).toPoint())
    qtbot.wait(_past_click_interval_ms())

    assert received == []


def test_double_click_does_not_also_fire_a_stray_bucket_click_navigation(qtbot):
    """The critical regression this fix must never cause: a double-click
    (which resets the zoom) is built from the SAME press/release events
    as two single clicks -- without the suppression logic in
    mouseReleaseEvent()/mouseDoubleClickEvent(), a double-click would
    also schedule (and, after waiting, fire) a spurious single-bucket
    navigation, immediately undoing its own reset."""
    widget = HistogramWidget()
    qtbot.addWidget(widget)
    widget.resize(400, 120)
    widget.set_buckets(_buckets(10))

    range_received = []
    reset_received = []
    widget.rangeSelected.connect(lambda since, until: range_received.append((since, until)))
    widget.resetRequested.connect(lambda: reset_received.append(True))

    QTest.mouseDClick(widget, Qt.MouseButton.LeftButton, pos=QPointF(200, 60).toPoint())
    assert reset_received == [True]
    assert range_received == []  # nothing scheduled survives the double-click

    qtbot.wait(_past_click_interval_ms())  # let any (wrongly) pending timer fire

    assert range_received == []  # ... and still nothing, even after waiting


def test_drag_with_no_buckets_does_not_emit_or_crash(qtbot):
    widget = HistogramWidget()
    qtbot.addWidget(widget)
    widget.resize(400, 120)

    received = []
    widget.rangeSelected.connect(lambda since, until: received.append((since, until)))

    QTest.mousePress(widget, Qt.MouseButton.LeftButton, pos=QPointF(20, 60).toPoint())
    QTest.mouseMove(widget, pos=QPointF(380, 60).toPoint())
    QTest.mouseRelease(widget, Qt.MouseButton.LeftButton, pos=QPointF(380, 60).toPoint())

    assert received == []


def test_double_click_emits_reset_requested(qtbot):
    widget = HistogramWidget()
    qtbot.addWidget(widget)
    widget.resize(400, 120)
    widget.set_buckets(_buckets(10))

    received = []
    widget.resetRequested.connect(lambda: received.append(True))

    QTest.mouseDClick(widget, Qt.MouseButton.LeftButton, pos=QPointF(200, 60).toPoint())
    assert received == [True]


def test_set_buckets_clears_any_in_progress_drag_selection(qtbot):
    widget = HistogramWidget()
    qtbot.addWidget(widget)
    widget.resize(400, 120)
    widget.set_buckets(_buckets(10))

    QTest.mousePress(widget, Qt.MouseButton.LeftButton, pos=QPointF(50, 60).toPoint())
    QTest.mouseMove(widget, pos=QPointF(150, 60).toPoint())
    assert widget._drag_start_x is not None

    widget.set_buckets(_buckets(5))  # a fresh dataset arriving mid-drag
    assert widget._drag_start_x is None
