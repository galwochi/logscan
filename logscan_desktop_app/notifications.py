"""OS notification helper for US-16's Alert Center rule engine.

Wraps `QSystemTrayIcon.showMessage()` -- PySide6's own native OS
notification mechanism. No extra dependency, no network call: this stays
within main_window.py's AC3 "runs fully offline" requirement the same way
every other Qt-only feature in this app already does (a tray-icon toast
is drawn by the OS itself, not fetched from anywhere).

Guarded by `isSystemTrayAvailable()`: some environments -- this project's
own test suite included, since `QT_QPA_PLATFORM=offscreen` has no real
desktop shell -- have no system tray at all. `showMessage()` would either
silently no-op or behave unpredictably there, so every call site here
checks first and simply skips the OS notification (the in-app Alert
Center still shows the alert either way, unaffected) rather than crashing
or logging a scary-looking error for something that was never a real
problem. This also means: on a real desktop where the tray genuinely
isn't available (some minimal Linux window managers, for example),
LogScan degrades gracefully to "in-app only" instead of failing.

v4.9.19 fix -- real bug found on Gal's Windows machine, invisible in this
project's own offscreen test sandbox: `_get_tray_icon()` used to parent
the singleton tray icon to whichever `parent` widget the FIRST caller
happened to pass in (`alerts_view.py` passes its own `AlertsView`
instance) instead of the QApplication, despite this module's own
docstring already claiming otherwise -- a straightforward operand-order
bug (`parent or QApplication.instance()` instead of
`QApplication.instance() or parent`). Once that first AlertsView was torn
down (a real widget getting replaced/closed, or -- reliably, every single
time -- one pytest-qt test finishing and the next one starting), Qt's
parent-child ownership deleted the tray icon's C++ object along with it,
but the module-level `_tray_icon` Python reference was never cleared, so
the next call reused a dangling reference and crashed with `libshiboken:
Internal C++ object (PySide6.QtWidgets.QSystemTrayIcon) already deleted`
the instant it tried to actually call the real, un-mocked
`showMessage()`. This project's own sandbox never caught it because (a)
`QT_QPA_PLATFORM=offscreen` reports no system tray at all, so
`_get_tray_icon()` returns `None` before ever reaching the buggy
parenting line, and (b) the handful of tests that DO force
`isSystemTrayAvailable()` True also monkeypatch `showMessage()` itself
(necessary to test headlessly at all), which happens to bypass the real
native call that's what actually raises. Fixed two ways: (1) the operand
order is corrected -- the singleton is now unconditionally parented to
`QApplication.instance()`, `parent` is only ever a fallback for the
practically-impossible case that no QApplication exists yet; (2) belt and
suspenders, every reuse of the singleton is now checked with
`shiboken6.isValid()` first and silently rebuilt if it's gone stale, so
even a future regression of (1) degrades to "sends a fresh notification"
rather than crashing the whole event loop. See
`test_notify_alert_survives_its_original_parent_widget_being_destroyed`
in test_notifications.py, which reproduces the exact crash (using
`shiboken6.delete()` to simulate a torn-down parent, WITHOUT
monkeypatching `showMessage()` away) and proves it no longer happens.
"""

from __future__ import annotations

from typing import Optional

import shiboken6
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QSystemTrayIcon, QWidget

from logscan_desktop_app.app_logging import get_logger

logger = get_logger(__name__)

__all__ = ["notify_alert", "reset_tray_icon_for_tests"]

_tray_icon: Optional[QSystemTrayIcon] = None


def _get_tray_icon(parent: Optional[QWidget]) -> Optional[QSystemTrayIcon]:
    global _tray_icon
    if not QSystemTrayIcon.isSystemTrayAvailable():
        return None
    if _tray_icon is not None and not shiboken6.isValid(_tray_icon):
        # Defensive rebuild -- see this module's "v4.9.19 fix" docstring
        # paragraph. Should be unreachable now that construction below
        # always parents to the QApplication rather than a transient
        # widget, but a dangling Python reference to an already-deleted
        # C++ object is exactly the failure mode that crashed real
        # showMessage() calls on Gal's machine, so this check stays as a
        # second line of defense rather than trusting (1) alone.
        _tray_icon = None
    if _tray_icon is None:
        # Parented to the QApplication (not `parent`, a caller-supplied
        # widget that may be far shorter-lived than the app itself -- see
        # this module's "v4.9.19 fix" docstring paragraph for the bug this
        # replaced) so it survives for the app's whole lifetime, not just
        # one view's -- mirrors every other app-lifetime-scoped object in
        # this codebase (search_service, detection_service) living on
        # MainWindow rather than a shorter-lived widget. `parent` is only
        # ever used as a fallback, for the practically-impossible case
        # that no QApplication exists yet.
        _tray_icon = QSystemTrayIcon(QIcon(), QApplication.instance() or parent)
        _tray_icon.setToolTip("LogScan")
        _tray_icon.show()
    return _tray_icon


def notify_alert(title: str, description: str, parent: Optional[QWidget] = None) -> bool:
    """Shows an OS notification for a newly-created alert (see
    alert_service.py's `evaluate()` -- only ever called for alerts that
    method returns, never for a merely-bumped/re-opened one, so a still-
    firing condition doesn't spam a fresh OS toast every rebuild).

    Returns True if a real OS notification was actually shown, False if
    it was skipped because no system tray is available -- callers/tests
    can use this to confirm the attempt genuinely happened without
    depending on a real desktop environment existing."""
    tray = _get_tray_icon(parent)
    if tray is None:
        logger.info("notify_alert: no system tray available -- skipping OS notification (%r)", title)
        return False
    tray.showMessage(title, description, QSystemTrayIcon.MessageIcon.Warning, 8000)
    return True


def reset_tray_icon_for_tests() -> None:
    """Test-only: clears the module-level singleton so each test gets a
    fresh mock/monkeypatch of `isSystemTrayAvailable()`/`showMessage()`
    rather than reusing whatever the first test that ran happened to
    construct."""
    global _tray_icon
    _tray_icon = None
