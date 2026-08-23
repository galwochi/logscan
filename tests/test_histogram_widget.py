"""Tests for HistogramWidget (US-14 AC1: "Time histogram + matching log
list render together and stay in sync") and its click-and-drag-to-zoom
behavior (US-14 test step 2: "Click-and-drag on the histogram to zoom;
confirm the log list narrows to that window").

Run with: python -m pytest tests/ -v
"""

from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest

from logscan_desktop_app.histogram_widget import HistogramWidget
from logscan_desktop_app.search_service import HistogramBucket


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


def test_a_tiny_drag_is_treated_as_a_click_and_does_not_zoom(qtbot):
    widget = HistogramWidget()
    qtbot.addWidget(widget)
    widget.resize(400, 120)
    widget.set_buckets(_buckets(10))

    received = []
    widget.rangeSelected.connect(lambda since, until: received.append((since, until)))

    QTest.mousePress(widget, Qt.MouseButton.LeftButton, pos=QPointF(100, 60).toPoint())
    QTest.mouseMove(widget, pos=QPointF(101, 60).toPoint())  # 1px -- below _MIN_DRAG_PIXELS
    QTest.mouseRelease(widget, Qt.MouseButton.LeftButton, pos=QPointF(101, 60).toPoint())

    assert received == []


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
