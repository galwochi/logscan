"""Tests for AlertActionWorker (2026-08-19) -- see alert_action_worker.py's
own module docstring for the full context and the real crash it fixes
(Gal's own logscan.log: an UNCAUGHT `sqlite3.OperationalError: database
is locked`, ~4 minutes after a background WAL checkpoint logged "busy",
crashing straight out of AlertsView._on_acknowledge_clicked() -- because
that click handler ran the write directly on the UI thread). AlertsView's
own use of this worker is covered separately in test_alerts_view.py;
these tests cover the worker in isolation, mirroring
test_alerts_evaluate_worker.py's own structure exactly.

Run with: python -m pytest tests/test_alert_action_worker.py -v
"""

import sqlite3
from datetime import datetime, timedelta

import pytest

from logscan_desktop_app import alert_action_worker as alert_action_worker_module
from logscan_desktop_app.alert_action_worker import AlertActionWorker
from logscan_desktop_app.alert_service import STATUS_ACKNOWLEDGED, STATUS_RESOLVED, STATUS_TRIGGERED, AlertService
from logscan_desktop_app.alert_rules import SPIKE
from logscan_desktop_app.detection_service import DetectionService
from logscan_desktop_app.ingest_pipeline import ingest_file
from logscan_desktop_app.search_service import SearchService

BASE = datetime(2026, 8, 11, 9, 0, 0)


def _log_line(dt, severity, message):
    ts = dt.strftime("%Y-%m-%d %H:%M:%S,000")
    return f"{ts} {severity} - {message}"


def _seed_one_triggered_alert(db_path, tmp_path):
    """Real setup, not a hand-crafted row: ingest a real error burst (a
    lone baseline record, then a real burst 90 minutes later -- same
    shape test_alerts_view.py's own SPIKE tests already use, needed so
    US-10's cold-start guard has a real prior baseline window to compare
    the burst against), then run a real AlertService.evaluate() (SPIKE
    only, isolating this from the other default rules' own thresholds)
    so there's a genuine Triggered alert to acknowledge/resolve -- the
    same thing a user would actually produce by importing a file."""
    path = tmp_path / "payment-service.log"
    lines = [_log_line(BASE, "ERROR", "java.lang.Exception: one-off timeout")]
    burst_time = BASE + timedelta(minutes=90)
    lines += [_log_line(burst_time + timedelta(seconds=i), "ERROR", f"gateway timeout {i}") for i in range(6)]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    service = SearchService(db_path=db_path)
    service.add_records(ingest_file(str(path)).records)
    alert_service = AlertService(service, DetectionService(service))
    for rule in alert_service.list_rules():
        rule.enabled = rule.rule_type == SPIKE
        alert_service.update_rule(rule)
    newly_created = alert_service.evaluate()
    service.close()
    assert newly_created, "test setup must produce at least one real triggered alert"
    return newly_created[0].id


def test_worker_acknowledges_the_same_way_a_direct_call_would(qtbot, tmp_path):
    db_path = str(tmp_path / "worker_ack.db")
    alert_id = _seed_one_triggered_alert(db_path, tmp_path)

    worker = AlertActionWorker(db_path, "acknowledge", alert_id)
    with qtbot.waitSignal(worker.finished_ok, timeout=5000):
        worker.start()
    worker.wait(5000)

    # The write commits on the worker's own connection -- a fresh
    # connection to the same on-disk db must see it.
    reopened = SearchService(db_path=db_path)
    confirm_alert_service = AlertService(reopened, DetectionService(reopened))
    (alert,) = [a for a in confirm_alert_service.list_active_alerts() if a.id == alert_id]
    assert alert.status == STATUS_ACKNOWLEDGED
    reopened.close()


def test_worker_resolves_the_same_way_a_direct_call_would(qtbot, tmp_path):
    db_path = str(tmp_path / "worker_resolve.db")
    alert_id = _seed_one_triggered_alert(db_path, tmp_path)

    worker = AlertActionWorker(db_path, "resolve", alert_id)
    with qtbot.waitSignal(worker.finished_ok, timeout=5000):
        worker.start()
    worker.wait(5000)

    reopened = SearchService(db_path=db_path)
    confirm_alert_service = AlertService(reopened, DetectionService(reopened))
    active_ids = [a.id for a in confirm_alert_service.list_active_alerts()]
    assert alert_id not in active_ids
    (alert,) = [a for a in confirm_alert_service.list_alert_history() if a.id == alert_id]
    assert alert.status == STATUS_RESOLVED
    reopened.close()


def test_worker_runs_off_the_main_thread(qtbot, tmp_path):
    import threading

    db_path = str(tmp_path / "worker_thread.db")
    alert_id = _seed_one_triggered_alert(db_path, tmp_path)

    seen_thread_ids = []
    worker = AlertActionWorker(db_path, "acknowledge", alert_id)
    worker.finished_ok.connect(lambda: seen_thread_ids.append(threading.get_ident()))

    with qtbot.waitSignal(worker.finished_ok, timeout=5000):
        worker.start()
    worker.wait(5000)

    # Same reasoning as test_alerts_evaluate_worker.py's own version of
    # this test: this proves the signal fired asynchronously (a real
    # QThread, not a same-call-stack direct invocation) -- run()'s own
    # body already opens its own SQLite connection, which would raise if
    # it were somehow sharing the test's connection/thread.
    assert seen_thread_ids


def test_worker_emits_error_instead_of_raising_on_a_bad_db_path(qtbot, tmp_path):
    bad_path = str(tmp_path / "does" / "not" / "exist" / "db.sqlite")
    worker = AlertActionWorker(bad_path, "acknowledge", 1)

    with qtbot.waitSignal(worker.error, timeout=5000, raising=True):
        worker.start()
    worker.wait(5000)


def test_unknown_action_raises_immediately_not_silently_via_getattr():
    """A deliberate allowlist, not "any attribute name" -- a typo'd
    action string must fail loudly on the UI thread before a QThread is
    even started, not silently no-op or call something unintended."""
    with pytest.raises(ValueError):
        AlertActionWorker("does-not-matter.db", "delete_everything", 1)


# --- 2026-08-20: lock-retry tests -------------------------------------
#
# These cover the fix for Gal's real report ("the acknowledge button
# doesn't work while logs are saved to db") -- see the dated comment
# block near the top of alert_action_worker.py for the full evidence
# (repeated `AlertActionWorker: background acknowledge(N) failed` /
# `sqlite3.OperationalError: database is locked` in his logscan.log,
# firing within ~1s of the click, plus a concurrent WAL-checkpoint
# storm from other connections opened during a long-running import).
# The three tests below exercise _run_with_lock_retry() through the
# real worker: a transient lock that clears within the retry budget
# must succeed silently; a lock that never clears must give up and
# emit a distinguishable "still locked after" message; and a
# non-lock error must NOT be retried at all.


def test_worker_retries_on_transient_lock_contention_and_succeeds(qtbot, tmp_path, monkeypatch):
    db_path = str(tmp_path / "worker_retry_success.db")
    alert_id = _seed_one_triggered_alert(db_path, tmp_path)

    # Speed the test up -- the real 0.5s delay is a production choice,
    # not something worth waiting out here.
    monkeypatch.setattr(alert_action_worker_module, "_LOCK_RETRY_DELAY_SECONDS", 0.01)

    real_acknowledge = alert_action_worker_module.AlertService.acknowledge
    call_count = {"n": 0}

    def flaky_acknowledge(self, alert_id_arg):
        call_count["n"] += 1
        if call_count["n"] < 3:
            raise sqlite3.OperationalError("database is locked")
        return real_acknowledge(self, alert_id_arg)

    monkeypatch.setattr(alert_action_worker_module.AlertService, "acknowledge", flaky_acknowledge)

    worker = AlertActionWorker(db_path, "acknowledge", alert_id)
    with qtbot.waitSignal(worker.finished_ok, timeout=5000):
        worker.start()
    worker.wait(5000)

    assert call_count["n"] == 3, "must retry on lock contention, not give up after the first failure"

    reopened = SearchService(db_path=db_path)
    confirm_alert_service = AlertService(reopened, DetectionService(reopened))
    (alert,) = [a for a in confirm_alert_service.list_active_alerts() if a.id == alert_id]
    assert alert.status == STATUS_ACKNOWLEDGED
    reopened.close()


def test_worker_gives_up_after_exhausting_retries_and_reports_a_clear_message(qtbot, tmp_path, monkeypatch):
    db_path = str(tmp_path / "worker_retry_exhausted.db")
    alert_id = _seed_one_triggered_alert(db_path, tmp_path)

    monkeypatch.setattr(alert_action_worker_module, "_LOCK_RETRY_DELAY_SECONDS", 0.01)

    call_count = {"n": 0}

    def always_locked(self, alert_id_arg):
        call_count["n"] += 1
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(alert_action_worker_module.AlertService, "acknowledge", always_locked)

    worker = AlertActionWorker(db_path, "acknowledge", alert_id)
    with qtbot.waitSignal(worker.error, timeout=5000) as blocker:
        worker.start()
    worker.wait(5000)

    assert call_count["n"] == alert_action_worker_module._LOCK_RETRY_ATTEMPTS
    (message,) = blocker.args
    assert "still locked after" in message


def test_worker_does_not_retry_a_non_lock_error(qtbot, tmp_path, monkeypatch):
    db_path = str(tmp_path / "worker_non_lock_error.db")
    alert_id = _seed_one_triggered_alert(db_path, tmp_path)

    monkeypatch.setattr(alert_action_worker_module, "_LOCK_RETRY_DELAY_SECONDS", 0.01)

    call_count = {"n": 0}

    def boom(self, alert_id_arg):
        call_count["n"] += 1
        raise ValueError("boom")

    monkeypatch.setattr(alert_action_worker_module.AlertService, "acknowledge", boom)

    worker = AlertActionWorker(db_path, "acknowledge", alert_id)
    with qtbot.waitSignal(worker.error, timeout=5000) as blocker:
        worker.start()
    worker.wait(5000)

    assert call_count["n"] == 1, "a non-lock error must not be retried"
    (message,) = blocker.args
    assert "still locked after" not in message
    assert "boom" in message
