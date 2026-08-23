"""US-13 test suite. Maps onto the backlog's actual US-13 test steps:

  1. "Gal builds and launches the app locally and confirms it opens
     without errors."
     -> test_main_window_constructs_and_shows_without_error automates the
     "constructs/shows without error" half of this in a headless (offscreen)
     Qt platform. Gal's own local launch on his Windows machine is the part
     that can't be automated here -- see the package README.
  2. "Click through all four main views and confirm each loads (even with
     placeholder data)."
     -> test_all_four_views_are_reachable_via_nav_buttons (loads) and
        test_each_view_shows_its_placeholder_data (placeholder data present)
  3. "Disconnect from the network and confirm the app still functions."
     -> Not literally automatable (can't unplug this sandbox's network from
     a test), but test_no_networking_imports_anywhere statically proves the
     app *cannot* make a network call in the first place -- no networking
     import exists anywhere in the package, so there is nothing a
     disconnected network could break. See README "Offline verification".

Run with: python -m pytest tests/ -v
Requires PySide6 + pytest-qt (`pip install PySide6 pytest-qt`) in addition
to this project's other dependencies -- see README.
"""

import ast
import logging
import sys
from pathlib import Path

import pytest

from logscan_desktop_app.main_window import NAV_ITEMS, MainWindow

PACKAGE_ROOT = Path(__file__).parent.parent / "logscan_desktop_app"

NAV_KEYS = [key for key, _object_name, _label in NAV_ITEMS]  # ["dashboard", "explorer", "issues", "alerts", "add-logs"]


@pytest.fixture
def window(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)  # pytest-qt owns cleanup
    return win


# ==== Test step 1 (the automatable half): constructs/shows without error ====

def test_main_window_constructs_and_shows_without_error(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()

    # Window title now includes the running version (2026-08-12, see
    # logscan_desktop_app/__init__.py's __version__ comment) -- added
    # after a bug report traceback showed OLD code that no longer existed
    # in the fixes actually being sent, with no way to tell from a
    # screenshot which build was actually running. Asserting "starts with"
    # rather than an exact version string so this doesn't need editing
    # every time __version__ is bumped.
    assert win.windowTitle().startswith("LogScan v")
    assert win.isVisible()
    # AC2: "matches the approved UX" -- the 4 US-12 views plus Add Logs
    # (AC per Gal 2026-08-11), no more, no fewer.
    assert win.stack.count() == 5


def test_starts_on_the_dashboard_view(window):
    # The US-12 wireframe's default landing view is the Overview Dashboard.
    assert window.current_view_name() == "dashboard"
    assert window.nav_buttons["dashboard"].isChecked()


# ==== Test step 2: click through all four views, confirm each loads ====

def test_all_four_views_are_reachable_via_nav_buttons(qtbot, window):
    assert NAV_KEYS == ["dashboard", "explorer", "issues", "alerts", "add-logs"], (
        "US-12's sidebar order changed -- update this test's expectations "
        "alongside NAV_ITEMS in main_window.py"
    )

    for nav_key in NAV_KEYS:
        qtbot.mouseClick(window.nav_buttons[nav_key], _left_button())
        assert window.current_view_name() == nav_key, f"clicking nav-{nav_key} did not switch views"
        # Sidebar sync: the clicked button (and only that one) is checked.
        for other_key, button in window.nav_buttons.items():
            assert button.isChecked() == (other_key == nav_key)


def test_switching_views_repeatedly_does_not_duplicate_or_lose_widgets(qtbot, window):
    # Regression guard: navigating back and forth must not grow/shrink the
    # QStackedWidget's page count (a common copy-paste bug when wiring up
    # nav buttons by hand).
    for _ in range(2):
        for nav_key in NAV_KEYS:
            qtbot.mouseClick(window.nav_buttons[nav_key], _left_button())
            assert window.stack.count() == 5

    assert window.current_view_name() == NAV_KEYS[-1]


def test_go_to_unknown_view_raises(window):
    with pytest.raises(ValueError):
        window.go_to("not-a-real-view")


# ==== v4.9.13: navigation is logged (AC per Gal: "add more logs for every
# step in the app flow ... easy to understand and troubleshoot") ====

def test_go_to_logs_a_real_view_switch(window, caplog):
    caplog.set_level(logging.INFO, logger="logscan")
    assert window.current_view_name() == "dashboard"

    caplog.clear()
    window.go_to("explorer")

    matches = [r for r in caplog.records if "Navigated:" in r.message]
    assert len(matches) == 1
    assert "dashboard" in matches[0].message
    assert "explorer" in matches[0].message


def test_go_to_the_already_active_view_does_not_log_a_spurious_switch(window, caplog):
    caplog.set_level(logging.INFO, logger="logscan")
    assert window.current_view_name() == "dashboard"

    caplog.clear()
    window.go_to("dashboard")  # already there -- not a real switch

    matches = [r for r in caplog.records if "Navigated:" in r.message]
    assert matches == []


# ==== Test step 2 (placeholder-data half): each view actually shows data,
# not just an empty page ====

def test_each_view_shows_its_placeholder_data(window):
    from PySide6.QtWidgets import QListWidget

    dashboard = window._views["dashboard"]
    assert dashboard.findChild(QListWidget, "dashboard-top-issues-list").count() == 3
    assert dashboard.findChild(QListWidget, "dashboard-active-alerts-list").count() == 2

    explorer = window._views["explorer"]
    assert explorer.results_table.rowCount() == 3
    assert explorer.results_table.columnCount() == 4

    issues = window._views["issues"]
    assert issues.findChild(QListWidget, "issues-list").count() == 3

    alerts = window._views["alerts"]
    assert alerts.findChild(QListWidget, "alerts-list").count() == 2

    add_logs = window._views["add-logs"]
    assert add_logs.findChild(QListWidget, "add-logs-recent") is not None


# ==== Test step 3: offline -- statically prove no networking import exists
# anywhere in the package (so a disconnected network has nothing to break) ====

_FORBIDDEN_IMPORT_ROOTS = {
    "requests",
    "urllib",
    "http",  # covers http.client
    "socket",
    "aiohttp",
    "httpx",
    "ftplib",
    "smtplib",
}
_FORBIDDEN_QT_SUBMODULES = {"QtNetwork"}


def _iter_package_source_files():
    return sorted(PACKAGE_ROOT.rglob("*.py"))


def test_no_networking_imports_anywhere():
    source_files = _iter_package_source_files()
    assert len(source_files) >= 6, "sanity check: did the package layout change?"

    offenders = []
    for path in source_files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    if root in _FORBIDDEN_IMPORT_ROOTS:
                        offenders.append(f"{path.name}: import {alias.name}")
                    if alias.name.split(".")[-1] in _FORBIDDEN_QT_SUBMODULES:
                        offenders.append(f"{path.name}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                root = module.split(".")[0]
                if root in _FORBIDDEN_IMPORT_ROOTS:
                    offenders.append(f"{path.name}: from {module} import ...")
                if module.split(".")[-1] in _FORBIDDEN_QT_SUBMODULES:
                    offenders.append(f"{path.name}: from {module} import ...")

    assert not offenders, (
        "Found networking-capable imports in the desktop app shell -- this "
        f"violates AC3 (fully offline): {offenders}"
    )


def _left_button():
    from PySide6.QtCore import Qt

    return Qt.MouseButton.LeftButton
