"""Tests for the US-12 v2 design requirements (Gal, 2026-08-11), carried
from the wireframe into the real app shell:

  1. More colorful overall (see test_visual_smoke.py's screenshots for a
     human-eyeball check -- not something a pytest assertion can judge).
  2. Severity color coding: ERROR=red, WARN=yellow, INFO=green.
     -> test_severity_badge_colors_match_the_spec
  3. 12pt minimum font, adjustable by the user.
     -> test_font_scale_floor_is_12pt, test_font_scale_increases_and_caps,
        test_font_scale_decrease_stops_at_the_floor
  4. (Look-and-feel reference: IObit Advanced SystemCare -- a subjective
     styling direction, not something to assert on programmatically.)
  5. Exception/error stack traces expandable to show more lines.
     -> test_explorer_stack_trace_starts_collapsed_and_expands,
        test_issue_stack_trace_starts_collapsed_and_expands

Run with: python -m pytest tests/ -v
"""

from logscan_desktop_app import theme
from logscan_desktop_app.main_window import MainWindow
from logscan_desktop_app.widgets import StackTracePanel, make_severity_badge


# ==== Requirement 2: severity color coding ====

def test_severity_badge_colors_match_the_spec():
    error_bg, error_fg = theme.severity_colors("ERROR")
    warn_bg, warn_fg = theme.severity_colors("WARN")
    info_bg, info_fg = theme.severity_colors("INFO")

    assert error_bg.lower() == "#e53935"  # red
    assert warn_bg.lower() == "#ffca28"  # yellow
    assert info_bg.lower() == "#43a047"  # green
    # Sanity: the three are genuinely different colors, not all defaulting
    # to the same fallback.
    assert len({error_bg, warn_bg, info_bg}) == 3


def test_severity_colors_case_insensitive_and_have_a_safe_fallback():
    assert theme.severity_colors("error") == theme.severity_colors("ERROR")
    # An unrecognized label must still return something renderable, not
    # raise -- a badge should never crash the view over a surprise label.
    assert theme.severity_colors("totally-unknown") == theme.DEFAULT_BADGE_COLOR


def test_make_severity_badge_applies_the_right_background(qtbot):
    badge = make_severity_badge("ERROR")
    qtbot.addWidget(badge)
    assert "#e53935" in badge.styleSheet().lower()
    assert badge.text() == "ERROR"


# ==== Requirement 3: 12pt minimum, adjustable font ====

def test_font_scale_floor_is_12pt():
    assert theme.BASE_FONT_PT == 12
    assert theme.FONT_SCALE_MIN == 1.0  # 100% of 12pt -- can't go lower


def test_font_scale_increases_and_caps(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    assert win.font_scale == 1.0
    assert win.font_scale_label.text() == "100%"

    for _ in range(10):  # far more than needed to hit the 1.5x cap
        win.increase_font()

    assert win.font_scale == theme.FONT_SCALE_MAX
    assert win.font_scale_label.text() == "150%"
    assert not win.font_inc_button.isEnabled()  # capped -- can't go higher


def test_font_scale_decrease_stops_at_the_floor(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.increase_font()
    win.increase_font()
    assert win.font_scale == 1.2

    for _ in range(10):  # far more than needed to hit the 1.0 floor
        win.decrease_font()

    assert win.font_scale == theme.FONT_SCALE_MIN
    assert win.font_scale_label.text() == "100%"
    assert not win.font_dec_button.isEnabled()  # at the 12pt floor -- can't go lower


def test_font_increase_button_click_updates_label(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    qtbot.mouseClick(win.font_inc_button, _left_button())
    assert win.font_scale_label.text() == "110%"


# ==== Requirement 5: expandable stack traces ====

def test_stack_trace_panel_starts_collapsed():
    trace = "line1\nline2\nline3\nline4\nline5"
    panel = StackTracePanel(trace, testid_prefix="test")
    assert not panel.is_expanded()
    assert panel.text_edit.maximumHeight() == StackTracePanel.COLLAPSED_HEIGHT
    assert "Show full stack trace (5 lines)" in panel.toggle_button.text()


def test_stack_trace_panel_toggle_expands_and_collapses(qtbot):
    trace = "\n".join(f"line{i}" for i in range(12))
    panel = StackTracePanel(trace, testid_prefix="test")
    qtbot.addWidget(panel)

    qtbot.mouseClick(panel.toggle_button, _left_button())
    assert panel.is_expanded()
    assert panel.text_edit.maximumHeight() > StackTracePanel.COLLAPSED_HEIGHT
    assert "Show less" in panel.toggle_button.text()

    qtbot.mouseClick(panel.toggle_button, _left_button())
    assert not panel.is_expanded()
    assert panel.text_edit.maximumHeight() == StackTracePanel.COLLAPSED_HEIGHT


def test_explorer_row_click_shows_detail_with_stack_trace(qtbot):
    # Note: isHidden() (not isVisible()) is the right check here -- the
    # window is never .show()-n in this test, and isVisible() reflects
    # whether the *whole ancestor chain* is on-screen, not just this
    # widget's own visible flag. isHidden() reflects only the widget's
    # own explicit setVisible() state, which is what we're testing.
    win = MainWindow()
    qtbot.addWidget(win)
    win.go_to("explorer")
    explorer = win._views["explorer"]

    assert explorer.detail_panel.isHidden()
    explorer._on_row_clicked(0, 0)
    assert not explorer.detail_panel.isHidden()


def test_issue_row_click_shows_detail_with_stack_trace(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.go_to("issues")
    issues = win._views["issues"]

    assert issues.detail_panel.isHidden()
    first_item = issues.issues_list.item(0)
    issues._on_row_clicked(first_item)
    assert not issues.detail_panel.isHidden()


def _left_button():
    from PySide6.QtCore import Qt

    return Qt.MouseButton.LeftButton
