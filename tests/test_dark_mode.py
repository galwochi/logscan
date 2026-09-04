"""Tests for US-90 (2026-09-04, AC per Gal: "add dark mode option in the app
UI"). Two follow-up choices Gal made when asked:

  1. Persist across restarts (not reset-on-launch like the existing
     font-scale control) -> app_settings.py, and the tests here for it.
  2. A topbar button next to A-/A+ -> main_window.py's
     `dark_mode_button`/`toggle_dark_mode()`, and the tests here for it.

Three areas are covered:

  - theme.py: build_stylesheet(dark_mode=True) actually produces a
    DIFFERENT stylesheet than the light-mode default, using the new
    palette dicts, while every pre-existing call site (no `dark_mode`
    argument at all) keeps generating exactly the light-mode QSS it
    always has -- see test_theme.py's own existing suite, unchanged and
    still passing, for that guarantee. Also covers the new
    QLabel[secondaryText="true"] rule and the QLabel#explorer-search-help
    rule actually changing color (and, for the latter, border color too)
    between modes -- the whole point of moving those views' inline styles
    onto this shared mechanism in the first place.
  - app_settings.py: load/save round-trip, the documented light-mode
    default when nothing has ever been saved, and graceful fallback to
    that same default when the settings file is missing, empty, not a
    JSON object, or outright corrupted -- none of these are allowed to
    raise or crash the app (per the module's own docstring).
  - main_window.py: toggle_dark_mode() flips state, persists it (via a
    real app_settings round-trip, isolated by conftest.py's
    `_isolated_logscan_settings` fixture -- no real ~/.logscan touched),
    reapplies the stylesheet, and updates the button's own label/tooltip
    to describe what clicking it WILL do next (the existing
    sidebar-arrow convention, not the current state); also covers that a
    freshly-constructed MainWindow() picks up whatever was already saved
    on disk, so the persistence Gal asked for actually survives a
    (simulated) restart.

Run with: python -m pytest tests/test_dark_mode.py -v
"""

import json

from logscan_desktop_app import app_settings, theme
from logscan_desktop_app.main_window import MainWindow

# Captured at collection time, before conftest.py's autouse
# `_isolated_logscan_settings` fixture monkeypatches
# `app_settings.default_settings_path` per-test (to keep every other test
# in this file away from a real ~/.logscan/settings.json) -- this lets
# test_default_settings_path_lives_under_the_dotfile_home_directory below
# check the REAL, un-patched function, mirroring
# test_app_logging.py's own test_default_log_dir_is_a_logs_subfolder_...
_real_default_settings_path = app_settings.default_settings_path


def _left_button():
    from PySide6.QtCore import Qt

    return Qt.MouseButton.LeftButton


# ==== theme.py ====

def test_dark_mode_palette_differs_from_light_mode():
    light_css = theme.build_stylesheet(font_scale=1.0, nav_object_names=[])
    dark_css = theme.build_stylesheet(font_scale=1.0, nav_object_names=[], dark_mode=True)
    assert light_css != dark_css
    # The main window background is the clearest single marker of the two
    # palettes -- light mode's pale blue-gray vs. dark mode's near-black navy.
    assert theme._LIGHT_PALETTE["bg"] in light_css
    assert theme._DARK_PALETTE["bg"] in dark_css
    assert theme._LIGHT_PALETTE["bg"] not in dark_css


def test_light_mode_is_still_the_default_when_dark_mode_is_omitted():
    """Every pre-existing call site across the whole app/test suite calls
    build_stylesheet() with no `dark_mode` argument at all -- this must
    keep generating exactly the light theme, unchanged, or every one of
    those call sites (and test_theme.py's whole existing suite) would
    silently start rendering the wrong theme."""
    default_css = theme.build_stylesheet(font_scale=1.0, nav_object_names=[])
    explicit_light_css = theme.build_stylesheet(font_scale=1.0, nav_object_names=[], dark_mode=False)
    assert default_css == explicit_light_css


def test_accent_and_sidebar_colors_are_unchanged_between_modes():
    """Per theme.py's own module docstring: the brand accent and the
    sidebar are DELIBERATELY the same in both themes. Confirms that
    design choice actually holds in the generated CSS, not just in the
    docstring. (Severity badge colors are the third family the docstring
    names -- but severity_colors() takes no dark_mode argument at all and
    is applied inline by make_severity_badge(), not baked into this
    stylesheet, so there's nothing about it to check here; it's
    unconditionally theme-invariant by construction, and
    test_design_v2.py's test_severity_badge_colors_match_the_spec already
    covers its actual values.)"""
    light_css = theme.build_stylesheet(font_scale=1.0, nav_object_names=[])
    dark_css = theme.build_stylesheet(font_scale=1.0, nav_object_names=[], dark_mode=True)
    for shared in (theme.ACCENT, "#0f172a"):  # ACCENT, sidebar background
        assert shared in light_css
        assert shared in dark_css


def test_secondary_text_property_rule_uses_the_muted_token_per_mode():
    """US-90's shared `secondaryText` style class (widgets.py,
    issues_view.py, explorer_view.py, add_logs_view.py all moved their old
    hardcoded `color: #475569;` inline styles onto this) must resolve to
    each mode's own `text_muted` token, not stay pinned to the light-mode
    color."""
    light_css = theme.build_stylesheet(font_scale=1.0, nav_object_names=[])
    dark_css = theme.build_stylesheet(font_scale=1.0, nav_object_names=[], dark_mode=True)
    light_block = light_css.split('QLabel[secondaryText="true"]', 1)[1].split("}", 1)[0]
    dark_block = dark_css.split('QLabel[secondaryText="true"]', 1)[1].split("}", 1)[0]
    assert theme._LIGHT_PALETTE["text_muted"] in light_block
    assert theme._DARK_PALETTE["text_muted"] in dark_block


def test_explorer_search_help_badge_color_and_border_both_switch_with_mode():
    """The one secondaryText-adjacent conversion that also moved a
    hardcoded BORDER color (#cbd5e1, explorer_view.py's "?" syntax-hint
    badge) -- confirms both the text color and the border actually come
    from the per-mode palette, not just the text."""
    light_css = theme.build_stylesheet(font_scale=1.0, nav_object_names=[])
    dark_css = theme.build_stylesheet(font_scale=1.0, nav_object_names=[], dark_mode=True)
    light_block = light_css.split("QLabel#explorer-search-help", 1)[1].split("}", 1)[0]
    dark_block = dark_css.split("QLabel#explorer-search-help", 1)[1].split("}", 1)[0]
    assert theme._LIGHT_PALETTE["text_muted"] in light_block
    assert theme._LIGHT_PALETTE["border_strong"] in light_block
    assert theme._DARK_PALETTE["text_muted"] in dark_block
    assert theme._DARK_PALETTE["border_strong"] in dark_block


# ==== app_settings.py ====

def test_load_dark_mode_defaults_to_light_when_nothing_saved(tmp_path):
    settings_path = str(tmp_path / "settings.json")  # deliberately never created
    assert app_settings.load_dark_mode(settings_path) is False


def test_save_then_load_round_trips(tmp_path):
    settings_path = str(tmp_path / "settings.json")
    app_settings.save_dark_mode(True, settings_path)
    assert app_settings.load_dark_mode(settings_path) is True

    app_settings.save_dark_mode(False, settings_path)
    assert app_settings.load_dark_mode(settings_path) is False


def test_save_preserves_other_existing_keys(tmp_path):
    settings_path = str(tmp_path / "settings.json")
    with open(settings_path, "w", encoding="utf-8") as f:
        json.dump({"some_future_preference": "keep-me"}, f)

    app_settings.save_dark_mode(True, settings_path)

    with open(settings_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    assert data == {"some_future_preference": "keep-me", "dark_mode": True}


def test_load_falls_back_to_default_on_corrupted_file(tmp_path):
    settings_path = str(tmp_path / "settings.json")
    with open(settings_path, "w", encoding="utf-8") as f:
        f.write("{not valid json")
    assert app_settings.load_dark_mode(settings_path) is False  # never raises


def test_load_falls_back_to_default_when_file_is_not_a_json_object(tmp_path):
    settings_path = str(tmp_path / "settings.json")
    with open(settings_path, "w", encoding="utf-8") as f:
        json.dump([1, 2, 3], f)  # a JSON array, not an object
    assert app_settings.load_dark_mode(settings_path) is False


def test_load_falls_back_to_default_when_saved_value_is_not_a_bool(tmp_path):
    settings_path = str(tmp_path / "settings.json")
    with open(settings_path, "w", encoding="utf-8") as f:
        json.dump({"dark_mode": "yes-please"}, f)  # hand-edited, not a real bool
    assert app_settings.load_dark_mode(settings_path) is False


def test_default_settings_path_lives_under_the_dotfile_home_directory():
    """Same folder convention as search_service.default_db_path() and
    app_logging.default_log_dir() -- ~/.logscan/, not an OS-specific
    QSettings location. Uses the real, un-patched function (captured at
    collection time above) since this test's own point is to check the
    REAL path -- calling the module attribute directly here would only
    ever see this file's own autouse-fixture-redirected tmp_path stub."""
    path = _real_default_settings_path()
    assert path.endswith("settings.json")
    assert ".logscan" in path


# ==== main_window.py ====

def test_dark_mode_starts_off_by_default(qtbot):
    """conftest.py's `_isolated_logscan_settings` fixture points every test
    at a fresh, empty settings file -- so a freshly-constructed MainWindow
    must start in light mode, exactly like `load_dark_mode()`'s own
    documented default."""
    win = MainWindow()
    qtbot.addWidget(win)
    assert win.dark_mode is False
    assert "Dark" in win.dark_mode_button.text()


def test_toggle_dark_mode_flips_state_and_updates_button(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)

    win.toggle_dark_mode()
    assert win.dark_mode is True
    assert "Light" in win.dark_mode_button.text()  # describes the NEXT click
    assert win.dark_mode_button.toolTip() == "Switch to light mode"

    win.toggle_dark_mode()
    assert win.dark_mode is False
    assert "Dark" in win.dark_mode_button.text()
    assert win.dark_mode_button.toolTip() == "Switch to dark mode"


def test_dark_mode_button_click_toggles_state(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    assert win.dark_mode is False

    qtbot.mouseClick(win.dark_mode_button, _left_button())
    assert win.dark_mode is True


def test_toggle_dark_mode_persists_the_choice(qtbot):
    """The whole point of Gal's "persist across restarts" choice -- a
    second MainWindow() (simulating relaunching the app) must pick up
    whatever the first window last saved, unlike font_scale which always
    resets."""
    win = MainWindow()
    qtbot.addWidget(win)
    win.toggle_dark_mode()
    assert win.dark_mode is True

    win2 = MainWindow()
    qtbot.addWidget(win2)
    assert win2.dark_mode is True


def test_apply_theme_regenerates_stylesheet_for_the_current_mode(qtbot):
    from PySide6.QtWidgets import QApplication

    win = MainWindow()
    qtbot.addWidget(win)
    win.toggle_dark_mode()
    app_css = QApplication.instance().styleSheet()
    assert theme._DARK_PALETTE["bg"] in app_css
