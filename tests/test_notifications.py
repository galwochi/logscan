"""Tests for US-16's OS notification helper (notifications.py).

Run with: python -m pytest tests/test_notifications.py -v
"""

import pytest

from logscan_desktop_app import notifications


@pytest.fixture(autouse=True)
def _reset_tray(qtbot):
    notifications.reset_tray_icon_for_tests()
    yield
    notifications.reset_tray_icon_for_tests()


def test_notify_alert_skips_gracefully_with_no_system_tray(monkeypatch):
    """This project's own test sandbox (QT_QPA_PLATFORM=offscreen) has no
    real system tray -- the core regression this guards against is
    notify_alert() ever crashing or raising in that situation, since a
    real user's desktop could plausibly hit the same "no tray available"
    case (some minimal Linux window managers, for example)."""
    from PySide6.QtWidgets import QSystemTrayIcon

    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: False))
    result = notifications.notify_alert("Test title", "Test description")
    assert result is False


def test_notify_alert_shows_a_real_message_when_tray_is_available(monkeypatch, qtbot):
    from PySide6.QtWidgets import QSystemTrayIcon

    calls = []
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: True))
    monkeypatch.setattr(
        QSystemTrayIcon, "showMessage", lambda self, title, msg, icon, timeout: calls.append((title, msg))
    )

    result = notifications.notify_alert("New error type seen", "java.lang.Exception: boom")
    assert result is True
    assert calls == [("New error type seen", "java.lang.Exception: boom")]


def test_notify_alert_reuses_the_same_tray_icon_across_calls(monkeypatch, qtbot):
    from PySide6.QtWidgets import QSystemTrayIcon

    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: True))
    monkeypatch.setattr(QSystemTrayIcon, "showMessage", lambda self, *a, **k: None)

    notifications.notify_alert("first", "d1")
    tray_after_first = notifications._tray_icon
    notifications.notify_alert("second", "d2")
    assert notifications._tray_icon is tray_after_first


def test_notify_alert_is_parented_to_the_app_not_the_caller_supplied_widget(monkeypatch, qtbot):
    """v4.9.19 regression guard, part 1: the actual root-cause bug was an
    operand-order mistake -- `parent or QApplication.instance()` picked
    the caller's (short-lived) widget over the app whenever one was
    passed, instead of the other way around. This asserts the fix
    directly: even when a real widget is passed as `parent`,
    QApplication -- not that widget -- must own the singleton."""
    from PySide6.QtWidgets import QApplication, QSystemTrayIcon, QWidget

    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: True))
    monkeypatch.setattr(QSystemTrayIcon, "showMessage", lambda self, *a, **k: None)

    view = QWidget()
    qtbot.addWidget(view)
    notifications.notify_alert("first", "d1", parent=view)
    assert notifications._tray_icon.parent() is QApplication.instance()


def test_notify_alert_survives_its_original_parent_widget_being_destroyed(monkeypatch, qtbot):
    """v4.9.19 regression guard, part 2: reproduces the exact crash Gal
    hit on his real machine -- `RuntimeError: libshiboken: Internal C++
    object (PySide6.QtWidgets.QSystemTrayIcon) already deleted` -- which
    this project's own test sandbox could never catch on its own, for two
    independent reasons: (1) QT_QPA_PLATFORM=offscreen reports no system
    tray at all, so `_get_tray_icon()` used to return None before ever
    reaching the buggy parenting line; (2) every other test here
    monkeypatches `showMessage()` itself (required to test headlessly),
    which happens to bypass the real native call that's what actually
    raises. This test deliberately does NOT monkeypatch `showMessage()`,
    and uses `shiboken6.delete()` to simulate a parent widget being torn
    down (exactly what happens between two real pytest-qt tests, or in
    production if a view were ever recreated) -- proving the crash itself
    is fixed, not just working around why it went undetected."""
    import shiboken6
    from PySide6.QtWidgets import QSystemTrayIcon, QWidget

    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: True))

    # Force the pre-fix code path once, to prove this test would have
    # caught the original bug: construct the tray icon parented directly
    # to a transient widget (bypassing today's QApplication-first fix),
    # exactly like the buggy `parent or QApplication.instance()` used to.
    view = QWidget()
    notifications._tray_icon = QSystemTrayIcon(view)
    notifications._tray_icon.show()
    stale_ref = notifications._tray_icon

    shiboken6.delete(view)  # simulates the parent widget's teardown
    assert not shiboken6.isValid(stale_ref)

    # A later call, from an entirely different (transient) view -- must
    # not raise, and must transparently rebuild instead of reusing the
    # now-dangling reference.
    result = notifications.notify_alert("second", "d2", parent=QWidget())
    assert result is True
    assert notifications._tray_icon is not stale_ref
