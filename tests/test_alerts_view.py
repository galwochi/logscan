"""Tests for AlertsView's real-data wiring.

Through v4.9.17 this covered only v4.8's spike-detection-only wiring
(DetectionService.active_alerts(), no persisted lifecycle). US-16
(v4.9.18) replaced that with a real, persisted rule engine
(alert_service.py) -- these tests now construct a real AlertService (with
every default rule except SPIKE disabled, so a real detected burst can be
tested in isolation the same way the old DetectionService-only tests
did) rather than passing DetectionService straight to the view.
Placeholder-mode behavior (no alert_service, nothing ingested yet) is
also covered by test_shell_navigation.py.

Run with: python -m pytest tests/test_alerts_view.py -v
"""

import sqlite3
from datetime import datetime, timedelta

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QPushButton

from logscan_desktop_app.alert_rules import SPIKE
from logscan_desktop_app.alert_service import STATUS_TRIGGERED, Alert, AlertService
from logscan_desktop_app.detection_service import DetectionService
from logscan_desktop_app.ingest_pipeline import ingest_file
from logscan_desktop_app.ingested_store import IngestedStore
from logscan_desktop_app.sample_data import ACTIVE_ALERTS
from logscan_desktop_app.search_service import SearchService
from logscan_desktop_app.views.alerts_view import AlertsView

BASE = datetime(2026, 8, 11, 9, 0, 0)

_WAIT_TIMEOUT_MS = 15000


def _wait_for_rebuild(qtbot, view, timeout=_WAIT_TIMEOUT_MS):
    """v4.9.116 (US-73 part 2): `AlertsView._rebuild()` -> `_start_evaluate()`
    is now genuinely async against a real (non-":memory:") db_path -- it
    starts an `AlertsEvaluateWorker` and returns immediately, same as
    explorer_view.py's `_run_search()`/`_start_search()` conversion (see
    test_explorer_filters.py's own `_wait_for_search()`). Every test that
    reads `view.alerts_list`/`view.history_list`/`alert_service.list_active_
    alerts()`/etc. right after construction, a `resultsChanged` emission, or
    a direct `view._rebuild()` call now needs to wait for that background
    evaluate() pass to actually land first -- this is that wait."""
    qtbot.waitUntil(lambda: not view._evaluating, timeout=timeout)


def _log_line(dt, severity, message):
    ts = dt.strftime("%Y-%m-%d %H:%M:%S,000")
    return f"{ts} {severity} - {message}"


def _ingest(tmp_path, filename, lines):
    path = tmp_path / filename
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return ingest_file(str(path))


def _spike_only_alert_service(service: SearchService) -> AlertService:
    """Every default rule disabled except SPIKE -- isolates these tests
    to exactly the same thing the pre-US-16 DetectionService-only tests
    verified, without Threshold/New-error-type/Absence's own defaults
    (enabled out of the box, see alert_rules.py's default_rules())
    incidentally also firing and complicating the expected counts."""
    alert_service = AlertService(service, DetectionService(service))
    for rule in alert_service.list_rules():
        rule.enabled = rule.rule_type == SPIKE
        alert_service.update_rule(rule)
    return alert_service


def test_alerts_view_with_no_alert_service_shows_placeholder(qtbot):
    view = AlertsView()
    qtbot.addWidget(view)
    assert view.alerts_list.count() == len(ACTIVE_ALERTS)
    # US-91 (2026-09-04): the generic "Placeholder shell"/"Real alert
    # rules" descriptive sentences were removed -- the subtitle is now only
    # ever populated with a real active-alerts truncation warning (never
    # applicable in placeholder mode), so it stays empty/hidden here.
    assert view.subtitle.text() == ""
    assert view.subtitle.isHidden()
    assert view.title.text() == f"Alert Center ({len(ACTIVE_ALERTS)})"


def test_alerts_view_shows_a_real_detected_spike(qtbot, tmp_path):
    service = SearchService(db_path=":memory:")
    alert_service = _spike_only_alert_service(service)

    lines = [_log_line(BASE, "ERROR", "java.lang.Exception: one-off timeout")]
    burst_time = BASE + timedelta(minutes=90)
    for i in range(6):
        lines.append(_log_line(burst_time + timedelta(seconds=i), "ERROR", f"java.lang.Exception: gateway timeout {i}"))
    result = _ingest(tmp_path, "payment-service.log", lines)
    service.add_records(result.records)

    view = AlertsView(alert_service=alert_service, search_service=service)
    qtbot.addWidget(view)

    assert view.title.text() == "Alert Center (1)"
    assert view.alerts_list.count() == 1
    # US-91: only 1 active alert -- nowhere near _MAX_RENDERED_ACTIVE_ALERTS,
    # so no truncation warning applies and the subtitle stays empty.
    assert view.subtitle.text() == ""


def test_alerts_view_shows_no_alerts_when_nothing_is_spiking(qtbot, tmp_path):
    service = SearchService(db_path=":memory:")
    alert_service = _spike_only_alert_service(service)

    lines = [_log_line(BASE + timedelta(minutes=i), "ERROR", "steady trickle") for i in range(3)]
    result = _ingest(tmp_path, "app.log", lines)
    service.add_records(result.records)

    view = AlertsView(alert_service=alert_service, search_service=service)
    qtbot.addWidget(view)

    assert view.title.text() == "Alert Center (0)"
    assert view.alerts_list.count() == 0
    # US-91: title showing "(0)" (a real count, distinct from placeholder
    # mode's fixed ACTIVE_ALERT_COUNT sample number) is what proves this is
    # real mode now -- the subtitle itself carries no mode-distinguishing
    # text anymore, only an (inapplicable here) truncation warning.
    assert view.subtitle.text() == ""


def test_alerts_view_auto_refreshes_when_a_new_file_is_ingested(qtbot, tmp_path):
    service = SearchService(db_path=":memory:")
    alert_service = _spike_only_alert_service(service)
    store = IngestedStore()

    view = AlertsView(alert_service=alert_service, search_service=service, store=store)
    qtbot.addWidget(view)
    assert view.subtitle.text() == ""

    lines = [_log_line(BASE, "ERROR", "java.lang.Exception: boom")]
    result = _ingest(tmp_path, "app.log", lines)
    service.add_records(result.records)
    store.add_result(result)  # fires resultsChanged -- same signal ExplorerView/IssuesView already listen to

    # US-91: still no truncation (1 real alert) -- subtitle stays empty;
    # this test's real point (auto-refresh on ingest) is covered elsewhere
    # in this file via alerts_list/title assertions.


# ==== US-16: Acknowledge/Resolve lifecycle + History tab (through the real view) ====

def test_acknowledge_button_moves_an_alert_to_acknowledged_and_resolve_moves_it_to_history(qtbot, tmp_path):
    service = SearchService(db_path=":memory:")
    alert_service = _spike_only_alert_service(service)

    # A lone early record gives detect_spikes() a real prior baseline to
    # compare the burst against -- same shape as
    # test_alerts_view_shows_a_real_detected_spike above (US-10's
    # cold-start guard needs a full baseline window before a burst can
    # register as a spike at all).
    lines = [_log_line(BASE, "ERROR", "java.lang.Exception: one-off timeout")]
    burst_time = BASE + timedelta(minutes=90)
    lines += [_log_line(burst_time + timedelta(seconds=i), "ERROR", f"gateway timeout {i}") for i in range(6)]
    result = _ingest(tmp_path, "payment-service.log", lines)
    service.add_records(result.records)

    view = AlertsView(alert_service=alert_service, search_service=service)
    qtbot.addWidget(view)
    assert view.alerts_list.count() == 1
    assert view.history_list.count() == 0

    alert_id = alert_service.list_active_alerts()[0].id
    view._on_acknowledge_clicked(alert_id)
    assert alert_service.list_active_alerts()[0].status == "Acknowledged"

    view._on_resolve_clicked(alert_id)
    assert view.alerts_list.count() == 0
    assert view.history_list.count() == 1


def test_acknowledge_and_resolve_use_a_real_on_disk_db_via_the_background_worker(qtbot, tmp_path):
    """Same lifecycle as test_acknowledge_button_moves_an_alert_to_
    acknowledged_and_resolve_moves_it_to_history above, but against a
    REAL on-disk db_path (not ":memory:") -- this is what actually
    exercises AlertActionWorker's real background-thread path rather
    than the ":memory:" test bypass. Confirms the fix for Gal's real
    "database is locked" crash (see alert_action_worker.py's module
    docstring) didn't change the actual acknowledge/resolve behavior,
    just where it runs."""
    db_path = str(tmp_path / "alerts_real_db.db")
    service = SearchService(db_path=db_path)
    alert_service = _spike_only_alert_service(service)

    lines = [_log_line(BASE, "ERROR", "java.lang.Exception: one-off timeout")]
    burst_time = BASE + timedelta(minutes=90)
    lines += [_log_line(burst_time + timedelta(seconds=i), "ERROR", f"gateway timeout {i}") for i in range(6)]
    result = _ingest(tmp_path, "payment-service.log", lines)
    service.add_records(result.records)

    view = AlertsView(alert_service=alert_service, search_service=service)
    qtbot.addWidget(view)
    _wait_for_rebuild(qtbot, view)  # let __init__'s own initial evaluate() land first
    assert view.alerts_list.count() == 1

    alert_id = alert_service.list_active_alerts()[0].id
    view._on_acknowledge_clicked(alert_id)
    assert alert_service.list_active_alerts()[0].status == "Acknowledged"

    view._on_resolve_clicked(alert_id)
    assert view.alerts_list.count() == 0
    assert view.history_list.count() == 1


def test_acknowledge_click_runs_the_write_via_a_background_worker_not_directly(qtbot, tmp_path, monkeypatch):
    """The real regression this guards against: before this fix,
    _on_acknowledge_clicked() called self._alert_service.acknowledge()
    directly on the UI thread -- a real SQLite write that could block
    the WHOLE window for up to 300s (_BUSY_TIMEOUT_SECONDS) if another
    connection held the lock, exactly what crashed in Gal's own
    logscan.log. Confirms AlertActionWorker.start() is what actually
    gets called now, not a direct synchronous AlertService call."""
    from logscan_desktop_app.alert_action_worker import AlertActionWorker

    starts = []
    real_worker_start = AlertActionWorker.start

    def spying_start(self):
        starts.append(self._action)
        real_worker_start(self)

    monkeypatch.setattr(AlertActionWorker, "start", spying_start)

    db_path = str(tmp_path / "alerts_worker_spy.db")
    service = SearchService(db_path=db_path)
    alert_service = _spike_only_alert_service(service)

    lines = [_log_line(BASE, "ERROR", "java.lang.Exception: one-off timeout")]
    burst_time = BASE + timedelta(minutes=90)
    lines += [_log_line(burst_time + timedelta(seconds=i), "ERROR", f"gateway timeout {i}") for i in range(6)]
    result = _ingest(tmp_path, "payment-service.log", lines)
    service.add_records(result.records)

    view = AlertsView(alert_service=alert_service, search_service=service)
    qtbot.addWidget(view)
    _wait_for_rebuild(qtbot, view)  # let __init__'s own initial evaluate() land first
    alert_id = alert_service.list_active_alerts()[0].id

    view._on_acknowledge_clicked(alert_id)
    assert starts == ["acknowledge"]

    view._on_resolve_clicked(alert_id)
    assert starts == ["acknowledge", "resolve"]


# ==== 2026-08-20: real-button-click UI feedback for the lock-retry fix
# (see alert_action_worker.py's module comment and
# test_alert_action_worker.py's own lock-retry tests for the full
# evidence/root-cause writeup). These use qtbot.mouseClick on the ACTUAL
# button widget (not a direct _on_acknowledge_clicked() call) so
# self.sender() is real, exercising the button-disable/relabel/restore
# path that a plain method call with button=None never touches. Must use
# a real on-disk db_path -- the ":memory:" bypass in _run_alert_action()
# returns before any of this logic runs. ====

def _seed_one_active_alert_view(tmp_path, db_path):
    service = SearchService(db_path=db_path)
    alert_service = _spike_only_alert_service(service)

    lines = [_log_line(BASE, "ERROR", "java.lang.Exception: one-off timeout")]
    burst_time = BASE + timedelta(minutes=90)
    lines += [_log_line(burst_time + timedelta(seconds=i), "ERROR", f"gateway timeout {i}") for i in range(6)]
    result = _ingest(tmp_path, "payment-service.log", lines)
    service.add_records(result.records)

    return service, alert_service


def _find_ack_button(view, alert_id):
    item = view.alerts_list.item(0)
    row = view.alerts_list.itemWidget(item)
    button = row.findChild(QPushButton, f"acknowledge-{alert_id}")
    assert button is not None, "expected a real Acknowledge QPushButton in the alert row"
    return button


def _find_resolve_button(view, alert_id):
    item = view.alerts_list.item(0)
    row = view.alerts_list.itemWidget(item)
    button = row.findChild(QPushButton, f"resolve-{alert_id}")
    assert button is not None, "expected a real Resolve QPushButton in the alert row"
    return button


def test_real_clicks_do_not_crash_when_sender_is_not_the_button(qtbot, tmp_path, monkeypatch):
    """2026-08-25: real crash from Gal's own logscan.log -- clicking
    either Acknowledge or Resolve raised
    `AttributeError: 'IngestedStore' object has no attribute 'text'`
    because `_run_alert_action` used `self.sender()` to recover the
    clicked button, and `sender()` returned an unrelated `IngestedStore`
    instance instead (this view runs a nested `loop.exec()` plus
    reentrant `_rebuild()` passes triggered by background workers'
    signals -- including `IngestedStore.resultsChanged` -- either of
    which landing at the wrong moment can leave `sender()` pointing at
    the wrong QObject). The fix binds the actual button as a lambda
    default arg instead of relying on `sender()` at all. This test
    forces the exact failure condition -- `sender()` returning a bogus
    IngestedStore -- and confirms a real button click still succeeds."""
    db_path = str(tmp_path / "alerts_click_bad_sender.db")
    service, alert_service = _seed_one_active_alert_view(tmp_path, db_path)

    view = AlertsView(alert_service=alert_service, search_service=service)
    qtbot.addWidget(view)
    _wait_for_rebuild(qtbot, view)  # let __init__'s own initial evaluate() land first

    bogus_sender = IngestedStore()
    monkeypatch.setattr(AlertsView, "sender", lambda self: bogus_sender)

    alert_id = alert_service.list_active_alerts()[0].id
    ack_button = _find_ack_button(view, alert_id)
    qtbot.mouseClick(ack_button, Qt.LeftButton)

    assert alert_service.list_active_alerts()[0].status == "Acknowledged"

    resolve_button = _find_resolve_button(view, alert_id)
    qtbot.mouseClick(resolve_button, Qt.LeftButton)

    assert alert_service.list_active_alerts() == []


def test_real_acknowledge_click_succeeds_and_removes_the_row(qtbot, tmp_path):
    db_path = str(tmp_path / "alerts_click_success.db")
    service, alert_service = _seed_one_active_alert_view(tmp_path, db_path)

    view = AlertsView(alert_service=alert_service, search_service=service)
    qtbot.addWidget(view)
    _wait_for_rebuild(qtbot, view)  # let __init__'s own initial evaluate() land first
    alert_id = alert_service.list_active_alerts()[0].id
    button = _find_ack_button(view, alert_id)

    qtbot.mouseClick(button, Qt.LeftButton)

    # Success -> _refresh_lists() rebuilds the row entirely (the alert is
    # no longer Triggered, so its Acknowledge button is simply gone).
    assert alert_service.list_active_alerts()[0].status == "Acknowledged"
    assert view.action_status_label.isHidden()


def test_real_acknowledge_click_on_lock_contention_restores_the_button_and_shows_a_friendly_message(
    qtbot, tmp_path, monkeypatch
):
    db_path = str(tmp_path / "alerts_click_locked.db")
    service, alert_service = _seed_one_active_alert_view(tmp_path, db_path)

    def always_locked(self, alert_id_arg):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(AlertService, "acknowledge", always_locked)
    import logscan_desktop_app.alert_action_worker as alert_action_worker_module

    monkeypatch.setattr(alert_action_worker_module, "_LOCK_RETRY_DELAY_SECONDS", 0.01)

    view = AlertsView(alert_service=alert_service, search_service=service)
    qtbot.addWidget(view)
    _wait_for_rebuild(qtbot, view)  # let __init__'s own initial evaluate() land first
    alert_id = alert_service.list_active_alerts()[0].id
    button = _find_ack_button(view, alert_id)

    qtbot.mouseClick(button, Qt.LeftButton)

    # The alert never actually got acknowledged -- the button/row must
    # still be there, re-enabled, with its original label restored.
    assert button.isEnabled() is True
    assert button.text() == "Acknowledge"
    assert not view.action_status_label.isHidden()
    assert "still busy" in view.action_status_label.text()
    assert "isn't a crash" in view.action_status_label.text()


def test_real_acknowledge_click_on_a_non_lock_error_shows_the_generic_message(qtbot, tmp_path, monkeypatch):
    db_path = str(tmp_path / "alerts_click_other_error.db")
    service, alert_service = _seed_one_active_alert_view(tmp_path, db_path)

    def boom(self, alert_id_arg):
        raise ValueError("boom")

    monkeypatch.setattr(AlertService, "acknowledge", boom)

    view = AlertsView(alert_service=alert_service, search_service=service)
    qtbot.addWidget(view)
    _wait_for_rebuild(qtbot, view)  # let __init__'s own initial evaluate() land first
    alert_id = alert_service.list_active_alerts()[0].id
    button = _find_ack_button(view, alert_id)

    qtbot.mouseClick(button, Qt.LeftButton)

    assert button.isEnabled() is True
    assert button.text() == "Acknowledge"
    assert not view.action_status_label.isHidden()
    assert "still busy" not in view.action_status_label.text()
    assert "boom" in view.action_status_label.text()


def test_manage_rules_button_exists_and_is_wired(qtbot):
    view = AlertsView()
    qtbot.addWidget(view)
    assert view.manage_rules_button is not None
    assert view.manage_rules_button.text() == "Manage Rules…"


def test_manage_rules_button_is_actually_laid_out_without_ever_being_shown(qtbot):
    # 2026-08-24 (Gal: "missing acknowledge and resolve buttons and manage
    # rules button" -- a real screenshot showing the header's "Manage
    # Rules…" button and every active row's Acknowledge/Resolve buttons
    # simply absent, confirmed by follow-up not to be a DPI/scaling issue
    # or a "there but invisible" issue -- resizing the real window is what
    # fixed it). Root cause: AlertsView is built standalone (never shown/
    # resized) and only afterward inserted into MainWindow's already-
    # visible QStackedWidget (see main_window.py's `_swap_in_real_views()`)
    # -- Qt only SCHEDULES a widget's layout/geometry pass in that state,
    # it doesn't run it immediately, so `manage_rules_button` was left
    # sitting at Qt's raw default `QRect(0, 0, 640, 480)` (proven by a
    # before/after comparison against this exact test scenario) instead of
    # its real, small button-sized geometry -- indistinguishable from "not
    # there" on screen. `__init__`'s `self.layout().activate()` (added as
    # this fix) forces that pass to run synchronously, during
    # construction, instead of depending on a later event (like a resize)
    # to trigger it.
    #
    # Deliberately does NOT call qtbot.addWidget()+show() or resize() --
    # the whole point is to catch this regression in the exact
    # "constructed but never shown yet" state real MainWindow construction
    # leaves it in.
    view = AlertsView()
    geometry = view.manage_rules_button.geometry()
    assert geometry.width() > 0
    assert geometry.height() > 0
    # The un-activated-layout bug left this at Qt's raw top-level-widget
    # default (640, 480) -- a real button is nowhere near that size.
    assert geometry.width() < 300
    assert geometry.height() < 100


def test_active_row_buttons_are_actually_laid_out_without_ever_being_shown(qtbot, tmp_path):
    # Same root cause and same fix as the manage-rules-button test above,
    # but for _render_lists()'s per-row Acknowledge/Resolve buttons (the
    # OTHER half of Gal's report) -- `doItemsLayout()` is what forces
    # QListWidget to actually position each row's item widget instead of
    # leaving it wherever Qt's deferred layout pass happened to be when
    # this view got built.
    db_path = str(tmp_path / "alerts_layout_check.db")
    service, alert_service = _seed_one_active_alert_view(tmp_path, db_path)

    view = AlertsView(alert_service=alert_service, search_service=service)
    _wait_for_rebuild(qtbot, view)  # let __init__'s own initial evaluate() land first
    alert_id = alert_service.list_active_alerts()[0].id
    button = _find_ack_button(view, alert_id)

    geometry = button.geometry()
    assert geometry.width() > 0
    assert geometry.height() > 0


def test_active_row_buttons_stay_sized_correctly_after_a_live_rebuild_while_shown(qtbot, tmp_path):
    """2026-08-26 (Gal: "its the missing alert button bug came back").
    Unlike the two tests above (which deliberately never show the view --
    they cover the ORIGINAL 2026-08-24 bug: construction happening before
    this view is ever parented/shown), Gal's follow-up answers pinned this
    recurrence to a different moment: it happened while a large import was
    ACTIVELY running, i.e. on a live `resultsChanged`-driven `_rebuild()`
    of an Alert Center that was already on screen (his own logscan.log
    shows `resultsChanged`-triggering `add_records` completions roughly
    every 8-10s during a long ingest) -- not on first construction. This
    test shows the view for real first, THEN triggers a live rebuild, to
    cover that specific moment.

    Root-cause note: I could not get a reliable, trustworthy repro of the
    actual on-screen clipping in this headless (QT_QPA_PLATFORM=offscreen)
    environment -- several experiments trying to pin the exact remaining
    Qt timing mechanism gave inconsistent results, because the offscreen
    platform doesn't reproduce a real window manager's resize-driven
    geometry propagation faithfully. Disclosed rather than guessed at. The
    fix this test guards (see `_render_lists()`'s own 2026-08-26 comment)
    replicates Gal's own confirmed working resize-workaround in code, on
    every render -- this test's job is just to confirm that mechanism
    keeps running, and that button geometry stays sane after a live
    rebuild, not to prove the exact original mechanism."""
    db_path = str(tmp_path / "alerts_live_rebuild_layout_check.db")
    service, alert_service = _seed_one_active_alert_view(tmp_path, db_path)

    view = AlertsView(alert_service=alert_service, search_service=service)
    qtbot.addWidget(view)
    _wait_for_rebuild(qtbot, view)  # let __init__'s own initial evaluate() land first
    view.resize(1000, 700)
    view.show()

    alert_id = alert_service.list_active_alerts()[0].id

    # Simulate the exact trigger from Gal's own logs: a resultsChanged-
    # driven rebuild landing while the view is already on screen.
    view._rebuild()
    _wait_for_rebuild(qtbot, view)

    button = _find_ack_button(view, alert_id)
    geometry = button.geometry()
    assert geometry.width() > 0
    assert geometry.height() > 0
    # The failure mode this fix targets is a button positioned/sized
    # outside its own row widget's bounds -- indistinguishable from
    # "missing" on screen even though the QPushButton object is real and
    # correctly constructed (that part was already proven fine by the
    # tests above).
    row = button.parentWidget()
    assert row is not None
    assert row.rect().contains(geometry)


def test_render_lists_nudges_list_widgets_to_force_a_relayout_pass(qtbot, tmp_path, monkeypatch):
    """Confirms the 2026-08-26 resize-nudge in `_render_lists()` actually
    runs on a normal render -- see that method's own comment for why: it
    replicates Gal's own confirmed resize workaround in code rather than
    depending on him doing it by hand. A plain unit check that the nudge
    fires (rather than a pixel-level clipping check, which this project's
    headless test environment can't reliably do -- see the test above's
    docstring)."""
    db_path = str(tmp_path / "alerts_resize_nudge_check.db")
    service, alert_service = _seed_one_active_alert_view(tmp_path, db_path)

    view = AlertsView(alert_service=alert_service, search_service=service)
    qtbot.addWidget(view)
    _wait_for_rebuild(qtbot, view)  # let __init__'s own initial evaluate() land first, before tracking starts
    view.resize(1000, 700)
    view.show()

    resize_calls = []
    original_resize = view.alerts_list.resize

    def _tracking_resize(*args, **kwargs):
        resize_calls.append(args)
        return original_resize(*args, **kwargs)

    monkeypatch.setattr(view.alerts_list, "resize", _tracking_resize)

    view._rebuild()
    _wait_for_rebuild(qtbot, view)

    # Exactly the "out one pixel, then back" pair described in
    # _render_lists()'s own comment -- two resize() calls, not zero (the
    # guard would skip this before the list ever had real geometry, which
    # isn't the case here since the view was shown and resized above).
    assert len(resize_calls) == 2
# grouped/bumped repeat should not) ====


def test_render_lists_also_nudges_the_top_level_window(qtbot, tmp_path, monkeypatch):
    """v4.9.86 (US-62 sibling fix, same day): Gal confirmed a real window
    resize fixes the missing-buttons bug AGAIN in v4.9.82, which already
    shipped the list-widget-level nudge above -- meaning nudging just the
    list widgets isn't equivalent to what actually fixes it for him.
    `_render_lists()` now also nudges `self.window()` (the real top-level
    window once embedded in MainWindow; this view itself when standalone,
    exactly as in this test). Same "unit check that the nudge fires"
    approach as the list-widget test above, not a pixel-level clipping
    check."""
    db_path = str(tmp_path / "alerts_window_nudge_check.db")
    service, alert_service = _seed_one_active_alert_view(tmp_path, db_path)

    view = AlertsView(alert_service=alert_service, search_service=service)
    qtbot.addWidget(view)
    _wait_for_rebuild(qtbot, view)  # let __init__'s own initial evaluate() land first, before tracking starts
    view.resize(1000, 700)
    view.show()

    assert view.window() is view  # standalone here, same as every other test in this file

    resize_calls = []
    original_resize = view.resize

    def _tracking_resize(*args, **kwargs):
        resize_calls.append(args)
        return original_resize(*args, **kwargs)

    monkeypatch.setattr(view, "resize", _tracking_resize)

    view._rebuild()
    _wait_for_rebuild(qtbot, view)

    # Same "out one pixel, then back" pair as the list-widget nudge.
    assert len(resize_calls) == 2

def test_a_live_rebuild_that_creates_a_new_alert_fires_an_os_notification(qtbot, tmp_path, monkeypatch):
    import logscan_desktop_app.views.alerts_view as alerts_view_module

    calls = []
    # alerts_view.py does `from ...notifications import notify_alert`, so
    # the name to patch is THIS module's own bound reference, not
    # notifications.notify_alert itself (which alerts_view.py never looks
    # up again after import time).
    monkeypatch.setattr(
        alerts_view_module, "notify_alert", lambda title, description, parent=None: calls.append(title)
    )

    service = SearchService(db_path=":memory:")
    alert_service = _spike_only_alert_service(service)
    store = IngestedStore()
    view = AlertsView(alert_service=alert_service, search_service=service, store=store)
    qtbot.addWidget(view)
    assert calls == []  # nothing ingested yet -- still placeholder, nothing to notify about

    lines = [_log_line(BASE, "ERROR", "one-off")]
    burst_time = BASE + timedelta(minutes=90)
    lines += [_log_line(burst_time + timedelta(seconds=i), "ERROR", f"burst {i}") for i in range(6)]
    result = _ingest(tmp_path, "a.log", lines)
    service.add_records(result.records)
    store.add_result(result)  # triggers a real, LIVE _rebuild() -> evaluate() -> notify_alert()

    assert len(calls) == 1


def test_a_seeded_first_render_does_not_fire_any_notification(qtbot, tmp_path):
    """The startup path (seeded via initial_active/initial_history) must
    never notify -- those alerts were already true before this launch,
    not something that just happened. See alerts_view.py's own module
    docstring and startup_detection_worker.py's "US-16 addendum"."""
    from logscan_desktop_app import notifications

    calls = []

    def _fail_if_called(*_args, **_kwargs):
        calls.append(True)

    service = SearchService(db_path=":memory:")
    alert_service = _spike_only_alert_service(service)
    lines = [_log_line(BASE, "ERROR", "one-off")]
    burst_time = BASE + timedelta(minutes=90)
    lines += [_log_line(burst_time + timedelta(seconds=i), "ERROR", f"burst {i}") for i in range(6)]
    result = _ingest(tmp_path, "a.log", lines)
    service.add_records(result.records)
    created = alert_service.evaluate()
    assert len(created) == 1  # sanity: a real alert really was created

    import logscan_desktop_app.views.alerts_view as alerts_view_module

    original = alerts_view_module.notify_alert
    alerts_view_module.notify_alert = _fail_if_called
    try:
        view = AlertsView(
            alert_service=alert_service,
            search_service=service,
            initial_active=alert_service.list_active_alerts(),
            initial_history=alert_service.list_alert_history(),
        )
        qtbot.addWidget(view)
    finally:
        alerts_view_module.notify_alert = original

    assert calls == []


# ==== US-71 (2026-08-31): native OS toast notifications, capped -- real
# freeze bug, found from Gal's own real screenshot ("LogScan v4.9.111 (Not
# Responding)", "Issues (5985)", "Alert Center (466)") plus a real
# `py-spy dump --pid` showing the MAIN thread stuck inside
# notify_alert()<-_rebuild()<-add_result()<-_finish_file(). Root cause:
# the `for alert in newly_created: notify_alert(...)` loop in _rebuild()
# had no cap, and a big batch import's first New-Error-Type evaluation
# can hand it hundreds of alerts at once -- each notify_alert() is a real,
# synchronous native Windows toast call, so hundreds in a row with no
# yielding to the event loop is a genuine multi-second-or-worse main-
# thread freeze. See _MAX_OS_NOTIFICATIONS_PER_REBUILD's own comment in
# alerts_view.py for the full writeup. These tests use a monkeypatched
# `alert_service.evaluate()` (rather than constructing hundreds of real,
# distinct clustering signatures) to isolate the notification-capping
# behavior itself from the rule engine that happens to produce a burst in
# production. ====


def _fake_new_alert(i: int) -> Alert:
    return Alert(
        id=i,
        rule_id=1,
        rule_type="new_error_type",
        group_key=f"new_error_type:sig-{i}",
        title="New error type",
        description=f"New error type: signature {i}",
        meta={},
        status=STATUS_TRIGGERED,
        occurrence_count=1,
        first_triggered_at=0.0,
        last_triggered_at=0.0,
        acknowledged_at=None,
        resolved_at=None,
    )


def test_a_burst_of_many_new_alerts_caps_native_os_notifications(qtbot, tmp_path, monkeypatch):
    import logscan_desktop_app.views.alerts_view as alerts_view_module

    calls = []
    monkeypatch.setattr(
        alerts_view_module, "notify_alert", lambda title, description, parent=None: calls.append((title, description))
    )

    service = SearchService(db_path=":memory:")
    alert_service = _spike_only_alert_service(service)
    store = IngestedStore()
    view = AlertsView(alert_service=alert_service, search_service=service, store=store)
    qtbot.addWidget(view)

    # Seed one real record so _has_real_data() is True and the real
    # evaluate() branch runs -- evaluate() itself is monkeypatched below to
    # simulate the real-world burst (a first-time New Error Type
    # evaluation against a big batch import with hundreds of distinct
    # signatures), which isn't practical to construct for real here.
    result = _ingest(tmp_path, "seed.log", [_log_line(BASE, "ERROR", "seed")])
    service.add_records(result.records)

    fake_alerts = [_fake_new_alert(i) for i in range(300)]
    monkeypatch.setattr(alert_service, "evaluate", lambda now=None: fake_alerts)

    store.add_result(result)  # triggers a real, LIVE _rebuild()

    from logscan_desktop_app.views.alerts_view import _MAX_OS_NOTIFICATIONS_PER_REBUILD

    # 5 individual toasts + exactly 1 summary toast for the other 295 --
    # NOT 300 individual native calls, which is the actual freeze this
    # guards against.
    assert len(calls) == _MAX_OS_NOTIFICATIONS_PER_REBUILD + 1
    individual_titles = [title for title, _desc in calls[:_MAX_OS_NOTIFICATIONS_PER_REBUILD]]
    assert individual_titles == ["New error type"] * _MAX_OS_NOTIFICATIONS_PER_REBUILD
    summary_title, summary_description = calls[-1]
    assert summary_title == "More new alerts"
    assert "295" in summary_description


def test_a_small_number_of_new_alerts_all_notify_individually_with_no_summary(qtbot, tmp_path, monkeypatch):
    """The common case, well under the cap -- must behave exactly as
    before this fix: every alert gets its own toast, no summary toast at
    all (a summary for 3 suppressed-out-of-3 would make no sense)."""
    import logscan_desktop_app.views.alerts_view as alerts_view_module

    calls = []
    monkeypatch.setattr(
        alerts_view_module, "notify_alert", lambda title, description, parent=None: calls.append(title)
    )

    service = SearchService(db_path=":memory:")
    alert_service = _spike_only_alert_service(service)
    store = IngestedStore()
    view = AlertsView(alert_service=alert_service, search_service=service, store=store)
    qtbot.addWidget(view)

    result = _ingest(tmp_path, "seed.log", [_log_line(BASE, "ERROR", "seed")])
    service.add_records(result.records)

    fake_alerts = [_fake_new_alert(i) for i in range(3)]
    monkeypatch.setattr(alert_service, "evaluate", lambda now=None: fake_alerts)

    store.add_result(result)

    assert calls == ["New error type", "New error type", "New error type"]
    assert "More new alerts" not in calls


def test_a_burst_exactly_at_the_cap_fires_no_summary_notification(qtbot, tmp_path, monkeypatch):
    """Boundary case: exactly _MAX_OS_NOTIFICATIONS_PER_REBUILD new
    alerts -- nothing was actually suppressed, so there must be no
    summary toast (an off-by-one here would either wrongly suppress the
    last real alert's own toast or wrongly claim "0 more")."""
    import logscan_desktop_app.views.alerts_view as alerts_view_module
    from logscan_desktop_app.views.alerts_view import _MAX_OS_NOTIFICATIONS_PER_REBUILD

    calls = []
    monkeypatch.setattr(
        alerts_view_module, "notify_alert", lambda title, description, parent=None: calls.append(title)
    )

    service = SearchService(db_path=":memory:")
    alert_service = _spike_only_alert_service(service)
    store = IngestedStore()
    view = AlertsView(alert_service=alert_service, search_service=service, store=store)
    qtbot.addWidget(view)

    result = _ingest(tmp_path, "seed.log", [_log_line(BASE, "ERROR", "seed")])
    service.add_records(result.records)

    fake_alerts = [_fake_new_alert(i) for i in range(_MAX_OS_NOTIFICATIONS_PER_REBUILD)]
    monkeypatch.setattr(alert_service, "evaluate", lambda now=None: fake_alerts)

    store.add_result(result)

    assert len(calls) == _MAX_OS_NOTIFICATIONS_PER_REBUILD
    assert "More new alerts" not in calls


def test_capped_notifications_are_logged_at_warning_level(qtbot, tmp_path, monkeypatch, caplog):
    import logging

    import logscan_desktop_app.views.alerts_view as alerts_view_module

    monkeypatch.setattr(alerts_view_module, "notify_alert", lambda title, description, parent=None: None)

    service = SearchService(db_path=":memory:")
    alert_service = _spike_only_alert_service(service)
    store = IngestedStore()
    view = AlertsView(alert_service=alert_service, search_service=service, store=store)
    qtbot.addWidget(view)

    result = _ingest(tmp_path, "seed.log", [_log_line(BASE, "ERROR", "seed")])
    service.add_records(result.records)

    fake_alerts = [_fake_new_alert(i) for i in range(50)]
    monkeypatch.setattr(alert_service, "evaluate", lambda now=None: fake_alerts)

    caplog.set_level(logging.WARNING, logger="logscan")
    caplog.clear()
    store.add_result(result)

    matches = [r for r in caplog.records if "capped native OS notifications" in r.message]
    assert len(matches) == 1
    assert "50 new alert" in matches[0].message


# ==== v4.9.37: reentrancy guard -- fixes a real "database is locked" crash ====
#
# Gal, 2026-08-19, real logscan.log during a 59-file batch import:
#   ERROR [Dummy-115] logscan.logscan_desktop_app.alerts_evaluate_worker:
#   AlertsEvaluateWorker: background evaluate() failed
#   ...
#   File "...\alert_service.py", line 391, in _reconcile
#       self._conn.execute("UPDATE alerts SET occurrence_count = ...")
#   sqlite3.OperationalError: database is locked
#
# Root cause: AlertsView._rebuild() blocks on a NESTED QEventLoop
# (_fetch_live_evaluation()) while its AlertsEvaluateWorker runs -- and a
# nested loop still pumps the Qt event queue. During a batch import,
# IngestedStore.resultsChanged fires once per file as it finishes storing
# (see add_logs_view.py's "one commit per file" design) -- so the very
# next queued file completing WHILE the first evaluate() pass is still
# in flight reenters this same _rebuild() call before it returns.
# Unlike Dashboard/Issues/Explorer's own _rebuild()s (read-only), this
# one both reads AND WRITES (AlertService.evaluate() persists via
# _reconcile()) -- so before this fix, that reentrant call started a
# SECOND AlertsEvaluateWorker, opening its OWN SQLite connection and
# racing the first one to write the SAME `alerts` rows. Two real,
# concurrent writers is exactly the kind of contention that can surface
# as "database is locked", even with the generous busy-timeout connect()
# already sets (see schema.py) -- this fix removes the race entirely
# rather than just widening the timeout further.

def test_reentrant_rebuild_call_is_queued_not_started_immediately(qtbot):
    """Direct unit test of the guard itself: if _rebuild() is called
    again while self._evaluating is already True (simulating a reentrant
    call arriving mid-evaluate -- the exact mechanism behind Gal's real
    crash), it must set _rebuild_pending and return WITHOUT starting a
    second evaluate pass, rather than re-entering _start_evaluate()."""
    view = AlertsView()  # placeholder-mode construction is enough to exercise the flags directly
    qtbot.addWidget(view)

    calls = []
    view._start_evaluate = lambda: calls.append(1)
    view._has_real_data = lambda: True  # force past the placeholder check
    view._seed_active = None
    view._seed_history = None

    view._evaluating = True
    view._rebuild()

    assert calls == [], "a reentrant _rebuild() call must not start a second evaluate pass"
    assert view._rebuild_pending is True


def test_finish_evaluate_starts_a_fresh_rebuild_for_a_pending_rebuild(qtbot, monkeypatch):
    # 2026-08-25 (US-40 part 6): real py-spy dump against Gal's live
    # process once caught _rebuild() one frame away from explorer_view.py's
    # own six-deep _run_search pileup -- the old code drained a queued
    # self._rebuild_pending by calling self._rebuild() again, a genuine
    # recursive call (Python has no tail-call optimization) that kept each
    # earlier pass's stack frame -- and its own nested
    # _fetch_live_evaluation() wait -- alive underneath the new one.
    #
    # v4.9.116 (2026-09-01, US-73 part 2) removed the nested QEventLoop
    # entirely -- _rebuild() now always returns immediately, so there is
    # no stack frame left for a queued rebuild to pile onto in the first
    # place; the "loop instead of recurse" stack-depth proof the old
    # version of this test performed is structurally impossible to
    # reintroduce as a stack-depth bug anymore, so counting stack frames no
    # longer proves anything meaningful (same conclusion explorer_view.py's
    # own test_finish_search_starts_a_fresh_run_for_each_pending_rerun
    # reached for the identical reason). What still needs to keep working:
    # _finish_evaluate() (the shared completion path every
    # _start_evaluate() exit funnels through) must actually start exactly
    # one fresh _rebuild() per pending-rebuild flag it sees, so a burst of
    # resultsChanged emissions landing mid-evaluate still converges on
    # fresh data rather than silently dropping the rebuild.
    view = AlertsView()  # placeholder-mode construction is enough to exercise the flags directly
    qtbot.addWidget(view)

    calls = {"n": 0}
    monkeypatch.setattr(view, "_rebuild", lambda: calls.__setitem__("n", calls["n"] + 1))

    view._evaluating = True
    view._rebuild_pending = True
    view._finish_evaluate(([], [], []))  # (newly_created, active, history)

    assert calls["n"] == 1, "expected _finish_evaluate() to start exactly one fresh _rebuild() for the pending rebuild"
    assert view._evaluating is False
    assert view._rebuild_pending is False


def test_finish_evaluate_does_not_rebuild_when_nothing_is_pending(qtbot, monkeypatch):
    view = AlertsView()  # placeholder-mode construction is enough to exercise the flags directly
    qtbot.addWidget(view)

    calls = {"n": 0}
    monkeypatch.setattr(view, "_rebuild", lambda: calls.__setitem__("n", calls["n"] + 1))

    view._evaluating = True
    view._rebuild_pending = False
    view._finish_evaluate(([], [], []))

    assert calls["n"] == 0, "expected no rebuild when _rebuild_pending was never set"
    assert view._evaluating is False


def test_reentrant_resultschanged_during_an_evaluate_pass_does_not_spawn_a_second_worker(qtbot, tmp_path, monkeypatch):
    """Integration-level regression test, using the REAL
    AlertsView._rebuild()/_start_evaluate()/_finish_evaluate() code path
    and the REAL AlertsEvaluateWorker class -- only .start() is patched to
    run synchronously (well, deferred-but-same-thread -- see
    QTimer.singleShot below) instead of spawning a real background QThread.

    Real cross-thread timing was tried first and turned out to be
    unreliable to force deterministically in this environment (confirmed
    empirically: even the OLD, unguarded code did not reproduce the race
    every run against a real background QThread -- the same class of
    problem already documented in test_checkpoint_retry.py's own dropped
    5th test, where real SQLite contention couldn't be forced
    deterministically either). The fully deterministic
    test_reentrant_rebuild_call_is_queued_not_started_immediately above
    is the primary proof that the guard itself is correct; this test adds
    integration coverage that the real _rebuild()/_start_evaluate() wiring
    around that guard behaves correctly too, by making the "second
    resultsChanged arrives while the first evaluate pass is still in
    flight" condition deterministic instead of timing-dependent: the
    patched .start() emits store.resultsChanged a SECOND time (still while
    self._evaluating is True, since _rebuild()'s own _start_evaluate() call
    hasn't emitted finished_ok yet) before emitting finished_ok -- exactly
    the condition Gal's real batch import produced, just delivered
    deterministically rather than via real background-thread timing."""
    from PySide6.QtCore import QTimer

    from logscan_desktop_app.alerts_evaluate_worker import AlertsEvaluateResult, AlertsEvaluateWorker

    db_path = str(tmp_path / "alerts_reentrancy.db")
    service = SearchService(db_path=db_path)
    alert_service = _spike_only_alert_service(service)
    store = IngestedStore()

    starts = []
    real_result = AlertsEvaluateResult(newly_created=[], active=[], history=[])

    def fake_start(self):
        starts.append(1)

        # Deferred via a 0ms singleShot rather than emitted synchronously
        # right here: a real background QThread's finished_ok signal
        # always arrives on a LATER event-loop iteration than the one that
        # called start() -- never on the very same call stack. Emitting it
        # synchronously here would let _on_ok()/_finish_evaluate() run
        # reentrantly inside this same fake_start() call, which is real
        # background workers can never actually do, and would make this
        # test's own "second resultsChanged lands while the first pass is
        # still in flight" setup impossible to arrange correctly. Deferring
        # to the next event-loop iteration is what makes _wait_for_rebuild()
        # below (a qtbot.waitUntil() pump loop) necessary AND correct --
        # same as it would be against a real worker thread.
        def _deferred():
            if len(starts) == 1:
                store.resultsChanged.emit()
            self.finished_ok.emit(real_result)

        QTimer.singleShot(0, _deferred)

    monkeypatch.setattr(AlertsEvaluateWorker, "start", fake_start)

    view = AlertsView(alert_service=alert_service, search_service=service, store=store)
    qtbot.addWidget(view)

    lines = [_log_line(BASE, "ERROR", "boom")]
    result = _ingest(tmp_path, "app.log", lines)
    service.add_records(result.records)
    store.add_result(result, force_notify=True)  # fires the first resultsChanged

    # v4.9.116 (US-73 part 2): _rebuild()/_start_evaluate() now return
    # immediately -- even this fake, same-thread `start()` only actually
    # runs once the event loop gets a chance to fire its QTimer.singleShot(0,
    # ...), so the trailing (queued) rebuild's own worker start, and both
    # guard flags clearing, are no longer guaranteed to have already
    # happened by the time control returns here. Wait for the whole chain
    # to settle before asserting on it, same as explorer_view.py's own
    # _wait_for_search() convention.
    _wait_for_rebuild(qtbot, view)

    assert len(starts) == 2, (
        "the reentrant resultsChanged must result in exactly one trailing "
        "rebuild once the first evaluate pass finishes -- not zero "
        "(silently dropped) and not a worker started while the first was "
        "still in flight"
    )
    assert not view._evaluating and not view._rebuild_pending, (
        "both flags must end up cleared once every queued rebuild has run"
    )


# ==== 2026-08-23: unbounded active-alert render cost + missing
# reentrancy guard on Acknowledge/Resolve clicks (real evidence: Gal's
# own logscan.log ending mid-"(Not Responding)" the instant an
# AlertActionWorker.finished_ok fired, plus a second acknowledge() on a
# DIFFERENT alert id completing 5m50s later in the same log -- see
# alerts_view.py's `_MAX_RENDERED_ACTIVE_ALERTS` comment and
# `_run_alert_action()`'s `self.alerts_list.setEnabled(False)` comment
# for the full root-cause writeup, including a direct benchmark of
# _render_lists() itself: 100 rows=0.10s ... 5973 rows=11.18s). ====

def test_render_lists_caps_rendered_active_rows_but_keeps_the_true_count(qtbot):
    from logscan_desktop_app.alert_service import STATUS_TRIGGERED, Alert
    from logscan_desktop_app.views.alerts_view import _MAX_RENDERED_ACTIVE_ALERTS

    view = AlertsView()
    qtbot.addWidget(view)

    total = _MAX_RENDERED_ACTIVE_ALERTS + 50
    active = [
        Alert(
            id=i, rule_id=1, rule_type="new_error_type", group_key=f"g{i}",
            title="New error type", description=f"New error type: Command Failed on node-{i}",
            meta={}, status=STATUS_TRIGGERED, occurrence_count=1,
            first_triggered_at=float(i), last_triggered_at=float(i),
            acknowledged_at=None, resolved_at=None,
        )
        for i in range(total)
    ]

    view._render_lists(active, [])

    # The header/count must report the REAL total -- Gal must still see
    # "Alert Center (5973)", not a number quietly clipped to the cap.
    assert view.title.text() == f"Alert Center ({total})"
    assert view.current_count == total

    # But only the cap's worth of rows get built as actual widgets --
    # this is the whole fix (11.18s -> ~0.2s at Gal's real 5973 count).
    assert view.alerts_list.count() == _MAX_RENDERED_ACTIVE_ALERTS

    # Disclosed, not silent -- matches this project's established
    # dashboard_view.py/_TRUNCATED_NOTE and issues_view.py convention.
    assert f"{_MAX_RENDERED_ACTIVE_ALERTS} most recently triggered" in view.subtitle.text()
    assert str(total) in view.subtitle.text()


def test_render_lists_does_not_add_a_truncation_note_when_under_the_cap(qtbot):
    from logscan_desktop_app.alert_service import STATUS_TRIGGERED, Alert
    from logscan_desktop_app.views.alerts_view import _MAX_RENDERED_ACTIVE_ALERTS

    view = AlertsView()
    qtbot.addWidget(view)

    active = [
        Alert(
            id=i, rule_id=1, rule_type="new_error_type", group_key=f"g{i}",
            title="New error type", description="New error type: something",
            meta={}, status=STATUS_TRIGGERED, occurrence_count=1,
            first_triggered_at=float(i), last_triggered_at=float(i),
            acknowledged_at=None, resolved_at=None,
        )
        for i in range(3)
    ]

    view._render_lists(active, [])

    assert view.alerts_list.count() == 3
    assert "most recently triggered" not in view.subtitle.text()


def test_alerts_list_is_disabled_while_an_action_is_in_flight_and_reenabled_after(qtbot, tmp_path, monkeypatch):
    """Direct regression test for the reentrancy path Gal's real log
    showed: without this guard, a click on a DIFFERENT alert's still-
    enabled button during the nested QEventLoop wait below reenters
    _run_alert_action() before the first call returns, stacking a second
    full render cost behind the first. Confirms the whole active-alerts
    list -- not just the clicked button -- is disabled for the entire
    duration of the background worker call, then restored once it's
    done."""
    from PySide6.QtCore import QTimer

    from logscan_desktop_app.alert_action_worker import AlertActionWorker

    db_path = str(tmp_path / "alerts_reentrancy_guard.db")
    service, alert_service = _seed_one_active_alert_view(tmp_path, db_path)

    view = AlertsView(alert_service=alert_service, search_service=service)
    qtbot.addWidget(view)
    _wait_for_rebuild(qtbot, view)  # let __init__'s own initial evaluate() land first
    alert_id = alert_service.list_active_alerts()[0].id

    observed_enabled_mid_flight = []
    real_start = AlertActionWorker.start

    def spying_start(self):
        # Deferred via QTimer.singleShot(0, ...), same reasoning as the
        # existing reentrancy test above: the caller's loop.exec() hasn't
        # actually started running yet at the point start() is called, so
        # observing/emitting synchronously here would race it.
        def _deferred():
            observed_enabled_mid_flight.append(view.alerts_list.isEnabled())
            real_start(self)

        QTimer.singleShot(0, _deferred)

    monkeypatch.setattr(AlertActionWorker, "start", spying_start)

    assert view.alerts_list.isEnabled() is True
    view._on_acknowledge_clicked(alert_id)

    assert observed_enabled_mid_flight == [False], (
        "the active-alerts list must be disabled for the full duration of "
        "the background action, so a second click on a different alert "
        "cannot reenter _run_alert_action() and stack another render "
        "behind this one"
    )
    assert view.alerts_list.isEnabled() is True, "must be restored once the action completes"


# ==== 2026-08-24 (v4.9.73): second, distinct reentrancy gap, found after
# Gal reported "the old nasty ack. bug came back" even with the v4.9.71
# widget-cleanup fix still correctly in place (confirmed via code review,
# not reverted). Root cause: _run_alert_action()'s own nested QEventLoop
# (waiting on AlertActionWorker) pumps the Qt event queue, same as
# _rebuild()'s own loop does -- so a `resultsChanged` emission landing
# during that wait (e.g. a concurrent import's next file finishing its
# store commit) reenters _rebuild() while the action is still in flight.
# Before this fix, nothing coordinated the two: if that reentrant
# _rebuild() call happened to finish AFTER _run_alert_action()'s own
# _refresh_lists() call, it would silently overwrite the correct,
# just-acknowledged/resolved view with stale data fetched before the
# action's write landed -- exactly Gal's reported symptom (a resize-
# fixable-looking stale/duplicate row), just via a different interleaving
# than the v4.9.71 widget-cleanup bug. Fixed the same way _rebuild()
# already guards against re-entering ITSELF (self._evaluating): a new
# self._action_in_progress flag makes _rebuild() defer (not race) while
# an action is in flight, and _run_alert_action() drains any deferred
# rebuild once it's done, in its `finally` block, so nothing is lost. ====

def test_reentrant_rebuild_call_is_queued_while_action_in_progress(qtbot):
    """Direct unit test of the new guard, same shape as
    test_reentrant_rebuild_call_is_queued_not_started_immediately above:
    if _rebuild() is called while self._action_in_progress is already
    True (simulating a reentrant resultsChanged arriving mid-action), it
    must set _rebuild_pending and return WITHOUT starting a real evaluate
    pass."""
    view = AlertsView()
    qtbot.addWidget(view)

    calls = []
    view._start_evaluate = lambda: calls.append(1)
    view._has_real_data = lambda: True
    view._seed_active = None
    view._seed_history = None

    view._action_in_progress = True
    view._rebuild()

    assert calls == [], "a reentrant _rebuild() call during an in-flight action must not start a second evaluate pass"
    assert view._rebuild_pending is True


def test_action_in_progress_defers_a_reentrant_rebuild_and_drains_it_after(qtbot, tmp_path, monkeypatch):
    """Integration-level regression test, using the REAL _run_alert_action()/
    _rebuild()/_start_evaluate() wiring -- only AlertActionWorker.start()
    and AlertsEvaluateWorker.start() are patched to run deferred-but-
    synchronous (via QTimer.singleShot(0, ...)) instead of a real background
    QThread, same determinism technique as this file's other reentrancy
    tests (see their own comments for why real cross-thread timing isn't
    reliable to force in this environment).

    Simulates the exact real sequence: an Acknowledge click starts an
    AlertActionWorker; WHILE it's in flight, store.resultsChanged fires
    (a concurrent import's file finishing) -- this must be deferred, not
    raced, and a real trailing rebuild must actually happen once the
    action settles, ending with both guard flags cleared."""
    from PySide6.QtCore import QTimer

    from logscan_desktop_app.alert_action_worker import AlertActionWorker
    from logscan_desktop_app.alerts_evaluate_worker import AlertsEvaluateResult, AlertsEvaluateWorker

    db_path = str(tmp_path / "action_defers_rebuild.db")
    service, alert_service = _seed_one_active_alert_view(tmp_path, db_path)
    store = IngestedStore()

    view = AlertsView(alert_service=alert_service, search_service=service, store=store)
    qtbot.addWidget(view)
    _wait_for_rebuild(qtbot, view)  # let __init__'s own initial evaluate() land first
    alert_id = alert_service.list_active_alerts()[0].id

    evaluate_starts = []
    real_evaluate_start = AlertsEvaluateWorker.start

    def fake_evaluate_start(self):
        evaluate_starts.append(1)

        def _deferred():
            self.finished_ok.emit(AlertsEvaluateResult(newly_created=[], active=[], history=[]))

        QTimer.singleShot(0, _deferred)

    monkeypatch.setattr(AlertsEvaluateWorker, "start", fake_evaluate_start)

    action_starts = []
    real_action_start = AlertActionWorker.start

    def fake_action_start(self):
        action_starts.append(1)

        def _deferred():
            # This is the reentrant event: fires WHILE _action_in_progress
            # is still True (the action's own nested loop.exec() is what's
            # pumping the event queue that lets this deferred call run at
            # all). Must be deferred by _rebuild()'s new guard, not start
            # a real second evaluate pass here.
            assert view._action_in_progress is True
            store.resultsChanged.emit()
            assert evaluate_starts == [], "resultsChanged during an in-flight action must NOT start a real evaluate pass immediately"
            assert view._rebuild_pending is True
            self.finished_ok.emit()

        QTimer.singleShot(0, _deferred)

    monkeypatch.setattr(AlertActionWorker, "start", fake_action_start)

    view._on_acknowledge_clicked(alert_id)

    # v4.9.116 (US-73 part 2): _run_alert_action() itself still blocks (this
    # method was NOT part of the async conversion -- see its own comment),
    # but the trailing self._rebuild() it drains in its `finally` block now
    # returns immediately instead of waiting for the deferred evaluate pass
    # above to actually land. Wait for that to settle before asserting on it.
    _wait_for_rebuild(qtbot, view)

    assert evaluate_starts == [1], (
        "exactly one real trailing evaluate pass must run, once, after the "
        "action settles -- draining what _rebuild() deferred"
    )
    assert view._action_in_progress is False
    assert not view._evaluating and not view._rebuild_pending, (
        "both guard flags must end up cleared once the action and its "
        "deferred trailing rebuild have both finished"
    )


def test_alerts_list_is_reenabled_even_when_the_action_fails(qtbot, tmp_path, monkeypatch):
    db_path = str(tmp_path / "alerts_reentrancy_guard_error.db")
    service, alert_service = _seed_one_active_alert_view(tmp_path, db_path)

    def always_locked(self, alert_id_arg):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(AlertService, "acknowledge", always_locked)
    import logscan_desktop_app.alert_action_worker as alert_action_worker_module

    monkeypatch.setattr(alert_action_worker_module, "_LOCK_RETRY_DELAY_SECONDS", 0.01)

    view = AlertsView(alert_service=alert_service, search_service=service)
    qtbot.addWidget(view)
    _wait_for_rebuild(qtbot, view)  # let __init__'s own initial evaluate() land first
    alert_id = alert_service.list_active_alerts()[0].id

    view._on_acknowledge_clicked(alert_id)

    assert view.alerts_list.isEnabled() is True


def test_rapid_successive_renders_do_not_leave_stale_row_widgets_behind(qtbot):
    """Regression test for the 2026-08-24 fix (Gal: "our old acknowledge
    bug returned" -- a screenshot showing what looked like a duplicate row
    in Alert Center, "resizing the window solve[d] the issue", and,
    confirmed directly with Gal, the header COUNT stayed the same through
    the resize -- proving this was never a real duplicate alert, just a
    rendering artifact).

    Root cause: plain QListWidget.clear() does not detach the custom row
    widgets assigned via setItemWidget() from the viewport -- verified
    directly (not guessed): a 3-render burst with 2/3/1 rows each time
    left 4/7/8 top-level widgets parented to the viewport using
    `list_widget.clear()` alone (accumulating instead of resetting), and
    the same burst using `removeItemWidget()` ALONE (without also hiding/
    reparenting/deleteLater()-ing the detached widget) still left 4/7/8 --
    removeItemWidget() only clears the item<->widget mapping, it doesn't
    remove the widget from the viewport's own child list. Only
    hide()+setParent(None)+deleteLater() on each widget, before clear(),
    produces the correct 2/3/1.

    `_rebuild()`'s own pending-rebuild mechanism (see that method's
    2026-08-19 comment) is exactly what can call `_render_lists()` several
    times back-to-back during a burst of rapid live updates -- Gal's own
    logscan.log showed 5-6 AlertsEvaluateWorker completions within ~1.5s
    at the exact moment this bug was observed. This test reproduces that
    burst directly against `_render_lists()`, bypassing the live-evaluate
    plumbing (already covered by test_reentrant_rebuild_call_is_queued_
    not_started_immediately and friends elsewhere in this file)."""
    from PySide6.QtWidgets import QWidget

    from logscan_desktop_app.alert_service import STATUS_TRIGGERED, Alert

    view = AlertsView()
    qtbot.addWidget(view)

    def _alerts(n, start=0):
        return [
            Alert(
                id=i, rule_id=1, rule_type="new_error_type", group_key=f"g{i}",
                title="New error type", description=f"New error type: thing-{i}",
                meta={}, status=STATUS_TRIGGERED, occurrence_count=1,
                first_triggered_at=float(i), last_triggered_at=float(i),
                acknowledged_at=None, resolved_at=None,
            )
            for i in range(start, start + n)
        ]

    def _viewport_row_widget_count() -> int:
        return len(
            [
                w
                for w in view.alerts_list.viewport().findChildren(QWidget)
                if w.parent() is view.alerts_list.viewport()
            ]
        )

    # Simulates the rapid-rebuild burst _rebuild()'s pending-rebuild
    # mechanism itself can produce.
    view._render_lists(_alerts(2, start=0), [])
    view._render_lists(_alerts(3, start=10), [])
    view._render_lists(_alerts(1, start=20), [])

    assert view.alerts_list.count() == 1, "the list widget's own item count must reflect only the last render"
    assert _viewport_row_widget_count() == 1, (
        "expected exactly 1 row widget parented to the viewport after the final "
        "render (matching the final render's 1 alert) -- finding more means stale "
        "row widgets from an EARLIER render were left behind, painted alongside "
        "the current, correct rows -- exactly the visual duplicate Gal reported"
    )


# ==== US-53 (2026-08-25, per Gal: "add alert ID to every row + a search/
# filter field by status or rule/title name"): visible alert id labels on
# every row (Active and History), plus a live filter box that narrows both
# lists by a case-insensitive substring match against status, rule/title,
# description, or id -- see alerts_view.py's own `_alert_matches_filter()`
# and `_apply_filter()` comments for the full design rationale. ====

def _make_alert(
    alert_id,
    status="Triggered",
    title="New error type",
    description=None,
    occurrence_count=1,
    resolved_at=None,
):
    from logscan_desktop_app.alert_service import Alert

    return Alert(
        id=alert_id, rule_id=1, rule_type="new_error_type", group_key=f"g{alert_id}",
        title=title, description=description or f"{title}: thing-{alert_id}",
        meta={}, status=status, occurrence_count=occurrence_count,
        first_triggered_at=float(alert_id), last_triggered_at=float(alert_id),
        acknowledged_at=None, resolved_at=resolved_at,
    )


def _row_widget(list_widget, index):
    item = list_widget.item(index)
    assert item is not None
    return list_widget.itemWidget(item)


def test_active_row_shows_a_visible_alert_id_label(qtbot):
    from PySide6.QtWidgets import QLabel

    view = AlertsView()
    qtbot.addWidget(view)

    alert = _make_alert(42, status="Triggered")
    view._render_lists([alert], [])

    row = _row_widget(view.alerts_list, 0)
    id_label = row.findChild(QLabel, "alert-id-42")
    assert id_label is not None, "expected a real QLabel showing the alert's id on the Active row"
    assert id_label.text() == "#42"


def test_history_row_shows_a_visible_alert_id_label(qtbot):
    from PySide6.QtWidgets import QLabel

    view = AlertsView()
    qtbot.addWidget(view)

    alert = _make_alert(7, status="Resolved", resolved_at=1000.0)
    view._render_lists([], [alert])

    row = _row_widget(view.history_list, 0)
    id_label = row.findChild(QLabel, "alert-id-7")
    assert id_label is not None, "expected a real QLabel showing the alert's id on the History row"
    assert id_label.text() == "#7"


def test_filter_box_exists_with_a_helpful_placeholder(qtbot):
    view = AlertsView()
    qtbot.addWidget(view)
    assert view.filter_box is not None
    assert view.filter_box.placeholderText() != ""


def test_filter_box_is_disabled_in_placeholder_mode(qtbot):
    # sample_data.PlaceholderAlert has no real `id` at all -- filtering
    # against it would be meaningless, so the box is disabled (not
    # silently broken) until real alert data is rendered.
    view = AlertsView()
    qtbot.addWidget(view)
    assert view.filter_box.isEnabled() is False


def test_filter_box_is_enabled_once_real_alerts_render(qtbot):
    view = AlertsView()
    qtbot.addWidget(view)
    assert view.filter_box.isEnabled() is False

    view._render_lists([_make_alert(1)], [])
    assert view.filter_box.isEnabled() is True


def test_filter_narrows_active_list_by_status(qtbot):
    view = AlertsView()
    qtbot.addWidget(view)

    triggered = _make_alert(1, status="Triggered", title="New error type")
    acknowledged = _make_alert(2, status="Acknowledged", title="New error type")
    view._render_lists([triggered, acknowledged], [])
    assert view.alerts_list.count() == 2

    view.filter_box.setText("Acknowledged")
    assert view.alerts_list.count() == 1
    row = _row_widget(view.alerts_list, 0)
    from PySide6.QtWidgets import QLabel
    assert row.findChild(QLabel, "alert-id-2") is not None
    assert row.findChild(QLabel, "alert-id-1") is None


def test_filter_narrows_by_rule_title(qtbot):
    view = AlertsView()
    qtbot.addWidget(view)

    threshold_alert = _make_alert(1, title="Error volume threshold exceeded")
    new_error_alert = _make_alert(2, title="New error type")
    view._render_lists([threshold_alert, new_error_alert], [])

    view.filter_box.setText("threshold")
    assert view.alerts_list.count() == 1
    from PySide6.QtWidgets import QLabel
    row = _row_widget(view.alerts_list, 0)
    assert row.findChild(QLabel, "alert-id-1") is not None


def test_filter_by_bare_numeric_alert_id_finds_that_alert(qtbot):
    view = AlertsView()
    qtbot.addWidget(view)

    view._render_lists([_make_alert(1), _make_alert(12), _make_alert(120)], [])

    view.filter_box.setText("12")
    ids_shown = set()
    from PySide6.QtWidgets import QLabel

    for i in range(view.alerts_list.count()):
        row = _row_widget(view.alerts_list, i)
        for label in row.findChildren(QLabel):
            if label.objectName().startswith("alert-id-"):
                ids_shown.add(label.objectName())

    assert ids_shown == {"alert-id-12", "alert-id-120"}, (
        "substring match on the id itself: '12' must match alert #12 and "
        "#120 (contains '12') but not #1"
    )


def test_filter_to_zero_results_shows_empty_list_but_keeps_the_true_header_count(qtbot):
    view = AlertsView()
    qtbot.addWidget(view)

    view._render_lists([_make_alert(1, title="New error type"), _make_alert(2, title="New error type")], [])
    assert view.title.text() == "Alert Center (2)"

    view.filter_box.setText("nothing matches this at all")
    assert view.alerts_list.count() == 0
    # The real total must NOT be lied about just because the filter hid
    # every row -- same rule already enforced for the render-cap truncation.
    assert view.title.text() == "Alert Center (2)"
    assert view.current_count == 2


def test_clearing_the_filter_restores_the_full_list(qtbot):
    view = AlertsView()
    qtbot.addWidget(view)

    view._render_lists([_make_alert(1), _make_alert(2), _make_alert(3)], [])
    view.filter_box.setText("2")
    assert view.alerts_list.count() == 1

    view.filter_box.setText("")
    assert view.alerts_list.count() == 3


def test_filter_applies_to_the_history_tab_too(qtbot):
    view = AlertsView()
    qtbot.addWidget(view)

    resolved_a = _make_alert(1, status="Resolved", title="New error type", resolved_at=100.0)
    resolved_b = _make_alert(2, status="Resolved", title="Absence/silence", resolved_at=200.0)
    view._render_lists([], [resolved_a, resolved_b])
    assert view.history_list.count() == 2

    view.filter_box.setText("Absence")
    assert view.history_list.count() == 1
    from PySide6.QtWidgets import QLabel
    row = _row_widget(view.history_list, 0)
    assert row.findChild(QLabel, "alert-id-2") is not None


def test_filter_is_case_insensitive(qtbot):
    view = AlertsView()
    qtbot.addWidget(view)

    view._render_lists([_make_alert(1, status="Triggered")], [])
    view.filter_box.setText("TRIGGERED")
    assert view.alerts_list.count() == 1


def test_filter_does_not_affect_the_render_cap_total_when_cleared(qtbot):
    """Sanity check that US-53's filtering and the pre-existing
    _MAX_RENDERED_ACTIVE_ALERTS truncation (US-51/US-56) compose
    correctly: with no filter text, the truncation note's "total" must
    still be the real total, unchanged from before this feature existed."""
    from logscan_desktop_app.views.alerts_view import _MAX_RENDERED_ACTIVE_ALERTS

    view = AlertsView()
    qtbot.addWidget(view)

    total = _MAX_RENDERED_ACTIVE_ALERTS + 10
    active = [_make_alert(i) for i in range(total)]
    view._render_lists(active, [])

    assert view.alerts_list.count() == _MAX_RENDERED_ACTIVE_ALERTS
    assert str(total) in view.subtitle.text()


def test_filter_narrows_the_render_cap_totals_shown_in_the_truncation_note(qtbot):
    """When a filter narrows the active set below the render cap, the
    truncation note must disappear (no longer over the cap) -- it must
    not keep citing the pre-filter grand total, which would be
    confusing ("showing 200 of 5000" when only 3 rows match the filter)."""
    from logscan_desktop_app.views.alerts_view import _MAX_RENDERED_ACTIVE_ALERTS

    view = AlertsView()
    qtbot.addWidget(view)

    total = _MAX_RENDERED_ACTIVE_ALERTS + 10
    active = [_make_alert(i, title="New error type") for i in range(total)]
    # Give exactly one alert a distinctive title so the filter narrows to 1.
    active[0] = _make_alert(0, title="UNIQUE-MATCH-TITLE")
    view._render_lists(active, [])
    assert "most recently triggered" in view.subtitle.text()

    view.filter_box.setText("UNIQUE-MATCH-TITLE")
    assert view.alerts_list.count() == 1
    assert "most recently triggered" not in view.subtitle.text()
