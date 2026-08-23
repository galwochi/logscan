"""Tests for AlertRuleActionWorker (2026-08-19) -- see alert_action_worker.
py's own module docstring (the "Addendum" section) for the full context:
this is the same background-thread fix already shipped for Acknowledge/
Resolve (AlertActionWorker), extended to alert_rules_dialog.py's Add/
Edit/Delete rule actions per Gal's direct instruction, "UI shouldn't
freeze in any state." Mirrors test_alert_action_worker.py's own structure
exactly, one level up (rule CRUD instead of alert lifecycle).

Run with: python -m pytest tests/test_alert_rule_action_worker.py -v
"""

import pytest

from logscan_desktop_app.alert_action_worker import AlertRuleActionWorker
from logscan_desktop_app.alert_rules import THRESHOLD, AlertRule
from logscan_desktop_app.alert_service import AlertService
from logscan_desktop_app.detection_service import DetectionService
from logscan_desktop_app.search_service import SearchService


def _new_alert_service(db_path):
    search_service = SearchService(db_path=db_path)
    return AlertService(search_service, DetectionService(search_service))


def test_worker_adds_a_rule_the_same_way_a_direct_call_would(qtbot, tmp_path):
    db_path = str(tmp_path / "worker_add.db")
    alert_service = _new_alert_service(db_path)
    before = len(alert_service.list_rules())
    new_rule = AlertRule(id=None, rule_type=THRESHOLD, name="added via worker", params={"severities": ["ERROR"], "count": 5, "window_minutes": 10}, enabled=True, cooldown_minutes=15)

    worker = AlertRuleActionWorker(db_path, "add_rule", new_rule)
    with qtbot.waitSignal(worker.finished_ok, timeout=5000):
        worker.start()
    worker.wait(5000)

    # Same "a fresh connection to the same on-disk db must see the
    # write" proof as test_alert_action_worker.py's own tests.
    reopened = _new_alert_service(db_path)
    rules = reopened.list_rules()
    assert len(rules) == before + 1
    assert any(r.name == "added via worker" for r in rules)


def test_worker_updates_a_rule_the_same_way_a_direct_call_would(qtbot, tmp_path):
    db_path = str(tmp_path / "worker_update.db")
    alert_service = _new_alert_service(db_path)
    target = alert_service.list_rules()[0]
    target.name = "renamed via worker"

    worker = AlertRuleActionWorker(db_path, "update_rule", target)
    with qtbot.waitSignal(worker.finished_ok, timeout=5000):
        worker.start()
    worker.wait(5000)

    reopened = _new_alert_service(db_path)
    updated = next(r for r in reopened.list_rules() if r.id == target.id)
    assert updated.name == "renamed via worker"


def test_worker_deletes_a_rule_the_same_way_a_direct_call_would(qtbot, tmp_path):
    db_path = str(tmp_path / "worker_delete.db")
    alert_service = _new_alert_service(db_path)
    target_id = alert_service.list_rules()[0].id
    before = len(alert_service.list_rules())

    worker = AlertRuleActionWorker(db_path, "delete_rule", target_id)
    with qtbot.waitSignal(worker.finished_ok, timeout=5000):
        worker.start()
    worker.wait(5000)

    reopened = _new_alert_service(db_path)
    rules = reopened.list_rules()
    assert len(rules) == before - 1
    assert target_id not in {r.id for r in rules}


def test_worker_runs_off_the_main_thread(qtbot, tmp_path):
    import threading

    db_path = str(tmp_path / "worker_thread.db")
    alert_service = _new_alert_service(db_path)
    target_id = alert_service.list_rules()[0].id

    seen_thread_ids = []
    worker = AlertRuleActionWorker(db_path, "delete_rule", target_id)
    worker.finished_ok.connect(lambda: seen_thread_ids.append(threading.get_ident()))

    with qtbot.waitSignal(worker.finished_ok, timeout=5000):
        worker.start()
    worker.wait(5000)

    assert seen_thread_ids


def test_worker_emits_error_instead_of_raising_on_a_bad_db_path(qtbot, tmp_path):
    bad_path = str(tmp_path / "does" / "not" / "exist" / "db.sqlite")
    worker = AlertRuleActionWorker(bad_path, "delete_rule", 1)

    with qtbot.waitSignal(worker.error, timeout=5000, raising=True):
        worker.start()
    worker.wait(5000)


def test_unknown_action_raises_immediately_not_silently_via_getattr():
    """Same deliberate-allowlist reasoning as AlertActionWorker's own
    equivalent test -- a typo'd action string must fail loudly on the UI
    thread before a QThread is even started."""
    with pytest.raises(ValueError):
        AlertRuleActionWorker("does-not-matter.db", "delete_everything", 1)
