"""Tests for the v4.9.21 collapsible sidebar/filter-panel fix (Gal:
"please also make all the bars and side bars expandable and
collapsible"). Log Explorer's "Record detail" panel already had this
exact collapse/expand affordance (see test_explorer_filters.py's own
`detail_collapse_button` tests, from an earlier AC: "need to fix the
bottom windows in log explorer to be expandable and collapsible") -- this
extends the same pattern to the main left navigation sidebar and Log
Explorer's severity/source/tags/time filter panel.

Run with: python -m pytest tests/test_collapsible_panels.py -v
"""

from logscan_desktop_app.ingest_pipeline import ingest_file
from logscan_desktop_app.main_window import MainWindow

_SAMPLE_LOG = """\
2026-08-11 09:14:00,000 INFO - starting up
2026-08-11 09:14:02,000 ERROR - java.lang.Exception: timeout calling gateway
"""


def _ingest(win, qtbot, tmp_path):
    path = tmp_path / "sample.log"
    path.write_text(_SAMPLE_LOG, encoding="utf-8")
    win._views["add-logs"].ingest_paths([str(path)])
    qtbot.waitUntil(lambda: win.search_service.count() > 0, timeout=15000)


# ==== Main sidebar ====

def test_sidebar_starts_expanded(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)

    assert win.sidebar.width() == win._sidebar_expanded_width
    assert not win.sidebar_app_label.isHidden()
    assert win.sidebar_collapse_button.text() == "◀"
    assert win.nav_buttons["dashboard"].text() == "\U0001F4CA  Overview Dashboard"


def test_collapsing_the_sidebar_shrinks_it_and_switches_buttons_to_icon_only(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)

    win.sidebar_collapse_button.click()

    assert win.sidebar.width() == win._sidebar_collapsed_width
    assert win.sidebar_app_label.isHidden()
    assert win.sidebar_collapse_button.text() == "▶"
    # Icon-only text -- the label/count are gone, but the full text is
    # still reachable via the tooltip, and the button is still clickable/
    # checkable (navigation itself is unaffected by collapsing).
    assert win.nav_buttons["dashboard"].text() == "\U0001F4CA"
    assert win.nav_buttons["dashboard"].toolTip() == "\U0001F4CA  Overview Dashboard"
    assert win.nav_buttons["issues"].text() == "\U0001F41E"


def test_expanding_the_sidebar_again_restores_full_labels(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)

    win.sidebar_collapse_button.click()
    win.sidebar_collapse_button.click()

    assert win.sidebar.width() == win._sidebar_expanded_width
    assert not win.sidebar_app_label.isHidden()
    assert win.sidebar_collapse_button.text() == "◀"
    assert win.nav_buttons["dashboard"].text() == "\U0001F4CA  Overview Dashboard"


def test_collapsed_sidebar_still_updates_the_issues_badge_count(qtbot, tmp_path):
    """The nav badge count (v4.9.20) must keep tracking real data even
    while the sidebar is collapsed -- it just shouldn't be VISIBLE on the
    icon-only button; the moment the sidebar re-expands, the up-to-date
    count should already be there, not stuck at whatever it was when
    collapsed."""
    win = MainWindow()
    qtbot.addWidget(win)
    win.sidebar_collapse_button.click()
    assert win.nav_buttons["issues"].text() == "\U0001F41E"

    _ingest(win, qtbot, tmp_path)
    assert win.nav_buttons["issues"].text() == "\U0001F41E", "still icon-only while collapsed"
    assert win._nav_full_labels["issues"] == "\U0001F41E  Issues (1)"

    win.sidebar_collapse_button.click()  # expand
    assert win.nav_buttons["issues"].text() == "\U0001F41E  Issues (1)"


def test_navigation_still_works_while_the_sidebar_is_collapsed(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.sidebar_collapse_button.click()

    win.nav_buttons["explorer"].click()

    assert win.current_view_name() == "explorer"


# ==== Log Explorer filter panel ====

def test_filter_panel_starts_expanded(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)

    assert not explorer.filter_panel_content.isHidden()
    assert explorer.filter_collapse_button.text() == "▲ Collapse"


def test_collapsing_the_filter_panel_hides_the_controls_but_keeps_the_header(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)

    explorer.filter_collapse_button.click()

    assert explorer.filter_panel_content.isHidden()
    assert not explorer.filter_panel.isHidden(), "the header (heading + toggle) must stay visible"
    assert not explorer.filter_collapse_button.isHidden()
    assert explorer.filter_collapse_button.text() == "▼ Expand"

    explorer.filter_collapse_button.click()
    assert not explorer.filter_panel_content.isHidden()
    assert explorer.filter_collapse_button.text() == "▲ Collapse"


def test_collapsed_filter_panel_does_not_break_search(qtbot, tmp_path):
    """Collapsing only hides the controls visually -- their checked state
    (and therefore search behavior) must be completely unaffected."""
    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]
    _ingest(win, qtbot, tmp_path)

    explorer.filter_collapse_button.click()
    assert explorer.results_table.rowCount() == 2  # both ingested records still shown

    explorer._severity_checks["ERROR"].setChecked(False)
    assert explorer.results_table.rowCount() == 1
