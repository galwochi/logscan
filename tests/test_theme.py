"""Regression test for the 2026-08-31 QComboBox black-background fix
(theme.py's `build_stylesheet()`).

Per Gal: "Please open new bug to fix the black background in the date
and time picker" -- a real screenshot of Log Explorer's "Time range"
preset dropdown (a QComboBox) open, showing "All time"/"Last 1 hour"/
"Last 24 hours"/"Last 7 days" rendered on a near-black background with
barely-visible text.

Root cause, confirmed from the code: `QComboBox` had never been styled
anywhere in `theme.py` -- the exact same "unstyled widget falls back to
the OS/Qt default dark palette" bug class this file has already hit
(and fixed) for QLineEdit, QScrollArea, QTableCornerButton, QScrollBar,
QDialog, and QSplitter. Two real QComboBox widgets exist in this app:
`explorer_view.py`'s Time range preset picker (the one in Gal's
screenshot) and `alert_rules_dialog.py`'s rule-type picker -- both rely
on this one app-wide stylesheet rule, so neither needs its own styling.

Qt's combo-box popup is a genuinely separate top-level widget (not a
plain stylesheet-inheriting child), so styling just the closed box is
not enough -- it needs its own `QComboBox QAbstractItemView` selector,
which is what actually controls the open dropdown list's background.
This test asserts BOTH selectors are present, so a future edit can't
silently drop the popup-specific rule and reintroduce the exact bug
from the screenshot while leaving the closed box looking fine.

theme.py has no Qt import at all (pure string generation), so this
suite is plain pytest -- no QApplication/qtbot required, same as the
module itself.

Run with: python -m pytest tests/test_theme.py -v
"""

from logscan_desktop_app.theme import ACCENT, build_stylesheet


def test_combobox_closed_state_is_styled_not_left_to_the_os_default():
    css = build_stylesheet(font_scale=1.0, nav_object_names=[])
    assert "QComboBox {" in css, "the closed/collapsed QComboBox must have an explicit rule"
    assert "background: #ffffff" in css.split("QComboBox {", 1)[1].split("}", 1)[0]


def test_combobox_popup_is_styled_via_its_own_selector():
    """The actual regression this bug was about -- the OPEN dropdown
    list, not just the closed box. QComboBox's popup is a separate
    top-level widget in Qt and needs its own `QAbstractItemView`
    selector to avoid falling back to a dark OS palette."""
    css = build_stylesheet(font_scale=1.0, nav_object_names=[])
    assert "QComboBox QAbstractItemView" in css, (
        "the popup list needs its own selector -- styling the closed box alone "
        "leaves the open dropdown on the OS/Qt default dark palette, exactly "
        "reproducing the reported bug"
    )
    popup_block = css.split("QComboBox QAbstractItemView", 1)[1].split("}", 1)[0]
    assert "background: #ffffff" in popup_block
    assert "#1f2937" in popup_block  # readable dark text, not left to inherit


def test_combobox_rules_present_across_font_scales():
    """The stylesheet is regenerated at every font-scale change (A-/A+) --
    confirms the fix isn't accidentally scale-dependent."""
    for scale in (1.0, 1.2, 1.5):
        css = build_stylesheet(font_scale=scale, nav_object_names=[])
        assert "QComboBox {" in css
        assert "QComboBox QAbstractItemView" in css


def test_combobox_uses_the_same_accent_as_the_rest_of_the_theme():
    """Not a hardcoded color duplicated by hand -- shares the same ACCENT
    constant every other themed control uses, so a future palette change
    stays consistent automatically."""
    css = build_stylesheet(font_scale=1.0, nav_object_names=[])
    combo_block = css.split("QComboBox {", 1)[1].split("QComboBox:focus", 1)[0]
    assert ACCENT in combo_block


def test_build_stylesheet_still_returns_a_non_empty_string():
    # Defensive completeness check -- the new block must not break the
    # function's basic contract.
    css = build_stylesheet(font_scale=1.0, nav_object_names=["nav-explorer"])
    assert isinstance(css, str)
    assert len(css) > 0
