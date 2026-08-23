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
from logscan_desktop_app.alert_service import AlertService
from logscan_desktop_app.detection_service import DetectionService
from logscan_desktop_app.ingest_pipeline import ingest_file
from logscan_desktop_app.ingested_store import IngestedStore
from logscan_desktop_app.sample_data import ACTIVE_ALERTS
from logscan_desktop_app.search_service import SearchService
from logscan_desktop_app.views.alerts_view import AlertsView

BASE = datetime(2026, 8, 11, 9, 0, 0)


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
    assert "Placeholder shell" in view.subtitle.text()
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
    assert "Real alert rules" in view.subtitle.text()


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
    assert "Real alert rules" in view.subtitle.text(), "must still be real mode, just with zero current alerts"


def test_alerts_view_auto_refreshes_when_a_new_file_is_ingested(qtbot, tmp_path):
    service = SearchService(db_path=":memory:")
    alert_service = _spike_only_alert_service(service)
    store = IngestedStore()

    view = AlertsView(alert_service=alert_service, search_service=service, store=store)
    qtbot.addWidget(view)
    assert "Placeholder shell" in view.subtitle.text()

    lines = [_log_line(BASE, "ERROR", "java.lang.Exception: boom")]
    result = _ingest(tmp_path, "app.log", lines)
    service.add_records(result.records)
    store.add_result(result)  # fires resultsChanged -- same signal ExplorerView/IssuesView already listen to

    assert "Real alert rules" in view.subtitle.text()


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


def test_real_acknowledge_click_succeeds_and_removes_the_row(qtbot, tmp_path):
    db_path = str(tmp_path / "alerts_click_success.db")
    service, alert_service = _seed_one_active_alert_view(tmp_path, db_path)

    view = AlertsView(alert_service=alert_service, search_service=service)
    qtbot.addWidget(view)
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


# ==== OS notifications (AC3: a genuinely NEW alert should notify; a
# grouped/bumped repeat should not) ====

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
    second evaluate pass, rather than re-entering _fetch_live_evaluation()."""
    view = AlertsView()  # placeholder-mode construction is enough to exercise the flags directly
    qtbot.addWidget(view)

    calls = []
    view._fetch_live_evaluation = lambda: calls.append(1)
    view._has_real_data = lambda: True  # force past the placeholder check
    view._seed_active = None
    view._seed_history = None

    view._evaluating = True
    view._rebuild()

    assert calls == [], "a reentrant _rebuild() call must not start a second evaluate pass"
    assert view._rebuild_pending is True


def test_reentrant_resultschanged_during_an_evaluate_pass_does_not_spawn_a_second_worker(qtbot, tmp_path, monkeypatch):
    """Integration-level regression test, using the REAL
    AlertsView._rebuild()/_fetch_live_evaluation() code path and the REAL
    AlertsEvaluateWorker class -- only .start() is patched to run
    synchronously on the calling thread instead of spawning a real
    background QThread.

    Real cross-thread timing was tried first and turned out to be
    unreliable to force deterministically in this environment (confirmed
    empirically: even the OLD, unguarded code did not reproduce the race
    every run against a real background QThread -- the same class of
    problem already documented in test_checkpoint_retry.py's own dropped
    5th test, where real SQLite contention couldn't be forced
    deterministically either). The fully deterministic
    test_reentrant_rebuild_call_is_queued_not_started_immediately above
    is the primary proof that the guard itself is correct; this test adds
    integration coverage that the real _rebuild()/_fetch_live_evaluation()
    wiring around that guard behaves correctly too, by making the
    "second resultsChanged arrives while the first evaluate pass is still
    in flight" condition deterministic instead of timing-dependent: the
    patched .start() emits store.resultsChanged a SECOND time (still
    while self._evaluating is True, since _rebuild() hasn't returned from
    _fetch_live_evaluation() yet) before emitting finished_ok -- exactly
    the condition Gal's real batch import produced, just delivered
    synchronously rather than via a real background thread."""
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
        # right here: _fetch_live_evaluation()'s nested loop.exec() call
        # hasn't started running yet at this point (we're still inside
        # worker.start() itself) -- QEventLoop.quit() is a documented
        # no-op when called before exec() has actually started, so an
        # immediate synchronous finished_ok.emit() here would make the
        # subsequent loop.exec() hang forever (confirmed empirically
        # while writing this test). Deferring to the next event-loop
        # iteration lets the real loop.exec() actually start first, the
        # same way a real background QThread's genuinely-later signal
        # emission would.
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
    alert_id = alert_service.list_active_alerts()[0].id

    view._on_acknowledge_clicked(alert_id)

    assert view.alerts_list.isEnabled() is True
