"""Tests for the "surrounding log context" follow-up requirement (Gal,
2026-08-11): "add 25 lines of the trace before and after the errors/
exception ... to give the person who debugs the issue to understand
what occurred before and after." Confirmed with Gal to mean 25 raw log
lines from the surrounding log stream (not more stack-trace frames),
shown in both the Explorer and Issues detail panels, collapsed by
default behind a toggle -- same pattern as the existing StackTracePanel.

Widened to 150 before / 150 after (301-line window) per Gal 2026-08-12:
"Please change the number of surrounding lines to 150 instead of 50" ->
clarified via follow-up question that Gal wants the larger split, 150
before + 150 after = 300 total (not the smaller 75/75 option).

Run with: python -m pytest tests/ -v
"""

from logscan_desktop_app.main_window import MainWindow
from logscan_desktop_app.sample_data import sample_context_lines
from logscan_desktop_app.widgets import ContextLinesPanel


# ==== sample_context_lines() ====

def test_sample_context_lines_returns_150_before_and_150_after_by_default():
    lines = sample_context_lines("2026-08-11 09:14:02", "ERROR", "payment-service", "boom")
    assert len(lines) == 301  # 150 before + the target line + 150 after

    before = lines[:150]
    target = lines[150]
    after = lines[151:]

    assert len(before) == 150
    assert len(after) == 150
    assert all(not line.is_target for line in before)
    assert all(not line.is_target for line in after)
    assert target.is_target
    assert target.timestamp == "2026-08-11 09:14:02"
    assert target.severity == "ERROR"
    assert target.message == "boom"


def test_sample_context_lines_before_lines_precede_and_after_lines_follow_the_target():
    lines = sample_context_lines("2026-08-11 09:14:02", "ERROR", "payment-service", "boom")
    before = lines[:150]
    after = lines[151:]

    # Chronological: each "before" line's timestamp <= the target's, each
    # "after" line's timestamp >= the target's -- otherwise this isn't
    # actually "what happened before/after."
    assert all(line.timestamp <= "2026-08-11 09:14:02" for line in before)
    assert all(line.timestamp >= "2026-08-11 09:14:02" for line in after)
    # And they're in increasing order overall (oldest -> newest).
    all_timestamps = [line.timestamp for line in lines]
    assert all_timestamps == sorted(all_timestamps)


def test_sample_context_lines_respects_custom_before_after_counts():
    lines = sample_context_lines("2026-08-11 09:14:02", "ERROR", "payment-service", "boom", before=5, after=3)
    assert len(lines) == 9  # 5 + target + 3


def test_sample_context_lines_falls_back_gracefully_on_an_unparseable_timestamp():
    # Must not raise even if a caller passes a timestamp string in an
    # unexpected format -- a bad timestamp shouldn't crash the detail panel.
    lines = sample_context_lines("not-a-real-timestamp", "ERROR", "payment-service", "boom")
    assert len(lines) == 301
    assert lines[150].is_target


# ==== ContextLinesPanel ====

def test_context_panel_starts_collapsed(qtbot):
    # qtbot is required here (even though unused beyond fixture setup) to
    # guarantee a QApplication exists before constructing a QWidget --
    # without it, this can crash the whole test process if it happens to
    # run before any other test has created one (pytest-qt creates the
    # QApplication lazily, keyed off qtbot use).
    lines = sample_context_lines("2026-08-11 09:14:02", "ERROR", "payment-service", "boom")
    panel = ContextLinesPanel(lines, testid_prefix="test")
    qtbot.addWidget(panel)
    assert not panel.is_expanded()
    assert panel.text_edit.maximumHeight() == ContextLinesPanel.COLLAPSED_HEIGHT
    assert "Show surrounding log context (301 lines)" in panel.toggle_button.text()


def test_context_panel_toggle_expands_and_collapses(qtbot):
    lines = sample_context_lines("2026-08-11 09:14:02", "ERROR", "payment-service", "boom")
    panel = ContextLinesPanel(lines, testid_prefix="test")
    qtbot.addWidget(panel)

    qtbot.mouseClick(panel.toggle_button, _left_button())
    assert panel.is_expanded()
    assert panel.text_edit.maximumHeight() > ContextLinesPanel.COLLAPSED_HEIGHT
    assert "Show less" in panel.toggle_button.text()

    qtbot.mouseClick(panel.toggle_button, _left_button())
    assert not panel.is_expanded()
    assert panel.text_edit.maximumHeight() == ContextLinesPanel.COLLAPSED_HEIGHT


def test_context_panel_target_line_is_findable_and_highlighted_in_the_html(qtbot):
    lines = sample_context_lines("2026-08-11 09:14:02", "ERROR", "payment-service", "boom")
    panel = ContextLinesPanel(lines, testid_prefix="test")
    qtbot.addWidget(panel)
    assert panel.target_index() == 150
    # The rendered HTML must contain the target line's own text and mark
    # it distinctly (>>> marker) so it's visually findable inside 301 lines.
    html = panel.text_edit.toHtml()
    assert "boom" in html
    assert "&gt;&gt;&gt;" in html or ">>>" in html


# ==== Wired into the Explorer/Issues detail panels ====

def test_explorer_row_click_shows_a_context_panel(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.go_to("explorer")
    explorer = win._views["explorer"]

    explorer._on_row_clicked(0, 0)
    context_panel = explorer.detail_panel.findChild(ContextLinesPanel, "explorer-context-panel")
    assert context_panel is not None
    assert not context_panel.is_expanded()


def test_issue_row_click_shows_a_context_panel(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.go_to("issues")
    issues = win._views["issues"]

    first_item = issues.issues_list.item(0)
    issues._on_row_clicked(first_item)
    context_panel = issues.detail_panel.findChild(ContextLinesPanel, "issue-context-panel")
    assert context_panel is not None
    assert not context_panel.is_expanded()


def _left_button():
    from PySide6.QtCore import Qt

    return Qt.MouseButton.LeftButton
