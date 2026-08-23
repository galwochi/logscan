"""Tests for US-16's "Manage Rules" dialog (alert_rules_dialog.py).

Mirrors explorer_view.py's own SourcePickerDialog test pattern: dialogs
are constructed directly and driven programmatically (field values set,
internal handlers called) rather than via a real .exec() event loop,
which would block waiting for a human.

Run with: python -m pytest tests/test_alert_rules_dialog.py -v
"""

from PySide6.QtWidgets import QDialog

from logscan_desktop_app.alert_rules import ABSENCE, NEW_ERROR_TYPE, SPIKE, THRESHOLD, AlertRule
from logscan_desktop_app.alert_service import AlertService
from logscan_desktop_app.detection_service import DetectionService
from logscan_desktop_app.search_service import SearchService
from logscan_desktop_app.views.alert_rules_dialog import AlertRuleEditDialog, AlertRulesDialog


def _new_alert_service(tmp_path):
    db_path = str(tmp_path / "rules.db")
    search_service = SearchService(db_path=db_path)
    return AlertService(search_service, DetectionService(search_service))


# ==== AlertRuleEditDialog ====

def test_edit_dialog_defaults_to_threshold_with_sensible_values(qtbot):
    dialog = AlertRuleEditDialog(rule=None)
    qtbot.addWidget(dialog)
    rule = dialog.result_rule()
    assert rule.rule_type == THRESHOLD
    assert rule.params["severities"] == ["ERROR", "FATAL"]
    assert rule.params["count"] == 10
    assert rule.params["window_minutes"] == 5
    assert rule.id is None


def test_edit_dialog_builds_a_threshold_rule_from_entered_values(qtbot):
    dialog = AlertRuleEditDialog(rule=None)
    qtbot.addWidget(dialog)
    dialog.name_edit.setText("Custom threshold")
    dialog.severities_edit.setText("warn, error")
    dialog.count_spin.setValue(42)
    dialog.window_spin.setValue(15)
    dialog.cooldown_spin.setValue(30)

    rule = dialog.result_rule()
    assert rule.rule_type == THRESHOLD
    assert rule.name == "Custom threshold"
    assert rule.params["severities"] == ["WARN", "ERROR"]
    assert rule.params["count"] == 42
    assert rule.params["window_minutes"] == 15
    assert rule.cooldown_minutes == 30


def test_edit_dialog_switches_param_page_when_type_changes(qtbot):
    dialog = AlertRuleEditDialog(rule=None)
    qtbot.addWidget(dialog)

    absence_index = [dialog.type_combo.itemData(i) for i in range(dialog.type_combo.count())].index(ABSENCE)
    dialog.type_combo.setCurrentIndex(absence_index)
    dialog.source_edit.setText("app.log")
    dialog.silence_spin.setValue(120)

    rule = dialog.result_rule()
    assert rule.rule_type == ABSENCE
    assert rule.params["source"] == "app.log"
    assert rule.params["silence_minutes"] == 120


def test_edit_dialog_absence_blank_source_means_watch_every_source(qtbot):
    dialog = AlertRuleEditDialog(rule=None)
    qtbot.addWidget(dialog)
    absence_index = [dialog.type_combo.itemData(i) for i in range(dialog.type_combo.count())].index(ABSENCE)
    dialog.type_combo.setCurrentIndex(absence_index)
    dialog.source_edit.setText("   ")  # whitespace-only -- must normalize to None

    rule = dialog.result_rule()
    assert rule.params["source"] is None


def test_edit_dialog_spike_rule_has_no_extra_params(qtbot):
    dialog = AlertRuleEditDialog(rule=None)
    qtbot.addWidget(dialog)
    spike_index = [dialog.type_combo.itemData(i) for i in range(dialog.type_combo.count())].index(SPIKE)
    dialog.type_combo.setCurrentIndex(spike_index)

    rule = dialog.result_rule()
    assert rule.rule_type == SPIKE
    assert rule.params == {}


def test_edit_dialog_preloads_fields_from_an_existing_rule(qtbot):
    existing = AlertRule(
        id=7,
        rule_type=NEW_ERROR_TYPE,
        name="my new-error rule",
        params={"severities": ["FATAL"]},
        enabled=False,
        cooldown_minutes=99,
    )
    dialog = AlertRuleEditDialog(rule=existing)
    qtbot.addWidget(dialog)

    assert dialog.name_edit.text() == "my new-error rule"
    assert dialog.enabled_check.isChecked() is False
    assert dialog.cooldown_spin.value() == 99
    assert dialog.new_error_severities_edit.text() == "FATAL"

    rule = dialog.result_rule()
    assert rule.id == 7  # editing preserves the original id (update, not a new row)
    assert rule.rule_type == NEW_ERROR_TYPE


# ==== AlertRulesDialog ====

def test_rules_dialog_lists_every_default_rule(qtbot, tmp_path):
    alert_service = _new_alert_service(tmp_path)
    dialog = AlertRulesDialog(alert_service)
    qtbot.addWidget(dialog)
    assert dialog.rules_list.count() == 4


def test_rules_dialog_add_creates_a_persisted_rule(qtbot, tmp_path, monkeypatch):
    alert_service = _new_alert_service(tmp_path)
    dialog = AlertRulesDialog(alert_service)
    qtbot.addWidget(dialog)
    before = len(alert_service.list_rules())

    # Stand in for the user filling out AlertRuleEditDialog and clicking
    # OK -- same "don't actually call .exec()" approach as this file's
    # other tests, applied one level up: monkeypatch the sub-dialog's
    # exec()/result to skip the blocking event loop while still exercising
    # AlertRulesDialog's own real _on_add() wiring.
    def _fake_exec(self):
        self.name_edit.setText("added via test")
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr("logscan_desktop_app.views.alert_rules_dialog.AlertRuleEditDialog.exec", _fake_exec)
    dialog._on_add()

    rules = alert_service.list_rules()
    assert len(rules) == before + 1
    assert any(r.name == "added via test" for r in rules)
    assert dialog.rules_list.count() == len(rules)


def test_rules_dialog_edit_updates_the_selected_rule(qtbot, tmp_path, monkeypatch):
    alert_service = _new_alert_service(tmp_path)
    dialog = AlertRulesDialog(alert_service)
    qtbot.addWidget(dialog)
    dialog.rules_list.setCurrentRow(0)
    target_id = alert_service.list_rules()[0].id

    def _fake_exec(self):
        self.name_edit.setText("renamed via test")
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr("logscan_desktop_app.views.alert_rules_dialog.AlertRuleEditDialog.exec", _fake_exec)
    dialog._on_edit()

    updated = next(r for r in alert_service.list_rules() if r.id == target_id)
    assert updated.name == "renamed via test"


def test_rules_dialog_delete_removes_the_selected_rule(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    alert_service = _new_alert_service(tmp_path)
    dialog = AlertRulesDialog(alert_service)
    qtbot.addWidget(dialog)
    dialog.rules_list.setCurrentRow(0)
    target_id = alert_service.list_rules()[0].id
    before = len(alert_service.list_rules())

    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
    dialog._on_delete()

    rules = alert_service.list_rules()
    assert len(rules) == before - 1
    assert target_id not in {r.id for r in rules}


def test_rules_dialog_edit_with_nothing_selected_is_a_safe_no_op(qtbot, tmp_path):
    alert_service = _new_alert_service(tmp_path)
    dialog = AlertRulesDialog(alert_service)
    qtbot.addWidget(dialog)
    dialog.rules_list.setCurrentRow(-1)
    before = len(alert_service.list_rules())

    dialog._on_edit()  # must not raise
    dialog._on_delete()  # must not raise

    assert len(alert_service.list_rules()) == before


def test_add_edit_delete_run_via_a_background_worker_not_directly(qtbot, tmp_path, monkeypatch):
    """2026-08-19: confirms Add/Edit/Delete actually go through
    AlertRuleActionWorker.start() now, the same background-thread fix
    already proven for Acknowledge/Resolve (see
    test_alerts_view.py's own equivalent spy test) -- not that the
    behavior merely still works (the other tests in this file already
    prove that over a real on-disk db)."""
    from PySide6.QtWidgets import QMessageBox

    from logscan_desktop_app.views import alert_rules_dialog as module

    alert_service = _new_alert_service(tmp_path)
    dialog = AlertRulesDialog(alert_service)
    qtbot.addWidget(dialog)

    starts = []
    real_start = module.AlertRuleActionWorker.start

    def _spy_start(self):
        starts.append(self._action)
        return real_start(self)

    monkeypatch.setattr(module.AlertRuleActionWorker, "start", _spy_start)

    def _fake_exec(self):
        self.name_edit.setText("spy-added rule")
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr("logscan_desktop_app.views.alert_rules_dialog.AlertRuleEditDialog.exec", _fake_exec)
    dialog._on_add()
    assert starts == ["add_rule"]

    dialog.rules_list.setCurrentRow(0)
    dialog._on_edit()
    assert starts == ["add_rule", "update_rule"]

    # _on_edit()'s own _refresh() rebuilds the list (clear() + re-add),
    # which drops the prior selection -- re-select before delete, same
    # as a real user would click a row again before pressing Delete.
    dialog.rules_list.setCurrentRow(0)
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
    dialog._on_delete()
    assert starts == ["add_rule", "update_rule", "delete_rule"]
