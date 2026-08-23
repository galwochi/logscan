"""US-16: "Manage Rules" dialog -- lets Gal configure alert rules of all
four types (Threshold / New error type / Anomaly-spike / Absence) rather
than being stuck with whatever `alert_rules.py`'s `default_rules()`
seeded. Opened from Alert Center (alerts_view.py)'s "Manage Rules"
button.

Two dialogs:

  AlertRuleEditDialog -- add or edit ONE rule. The parameter fields shown
  change with the selected rule type (a QStackedWidget, one page per
  type) -- e.g. Threshold shows severities/count/window fields, Absence
  shows source/silence-minutes, Spike shows neither (it has no extra
  parameters of its own; it's just US-10's existing detection wrapped
  with a real lifecycle).

  AlertRulesDialog -- the list of currently-configured rules, with
  Add/Edit/Delete, each item showing type/name/enabled/cooldown at a
  glance.
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QEventLoop, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from logscan_desktop_app.alert_action_worker import AlertRuleActionWorker
from logscan_desktop_app.alert_rules import ABSENCE, NEW_ERROR_TYPE, RULE_TYPE_LABELS, SPIKE, THRESHOLD, AlertRule
from logscan_desktop_app.alert_service import AlertService
from logscan_desktop_app.app_logging import get_logger

logger = get_logger(__name__)

_TYPE_ORDER = [THRESHOLD, NEW_ERROR_TYPE, SPIKE, ABSENCE]
_RULE_ID_ROLE = Qt.ItemDataRole.UserRole


def _parse_severities(text: str) -> list:
    return [s.strip().upper() for s in text.split(",") if s.strip()]


class AlertRuleEditDialog(QDialog):
    """Add (rule=None) or edit (rule=<existing AlertRule>) one rule."""

    def __init__(self, rule: Optional[AlertRule] = None, parent: QWidget = None) -> None:
        super().__init__(parent)
        self.setObjectName("alert-rule-edit-dialog")
        self.setWindowTitle("Add alert rule" if rule is None else "Edit alert rule")
        self._editing_id = rule.id if rule is not None else None

        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)

        self.type_combo = QComboBox()
        self.type_combo.setObjectName("rule-type-combo")
        for rule_type in _TYPE_ORDER:
            self.type_combo.addItem(RULE_TYPE_LABELS[rule_type], rule_type)
        self.type_combo.currentIndexChanged.connect(self._on_type_changed)
        form.addRow("Rule type:", self.type_combo)

        self.name_edit = QLineEdit()
        self.name_edit.setObjectName("rule-name-edit")
        form.addRow("Name:", self.name_edit)

        self.enabled_check = QCheckBox("Enabled")
        self.enabled_check.setObjectName("rule-enabled-check")
        self.enabled_check.setChecked(True)
        form.addRow("", self.enabled_check)

        self.cooldown_spin = QSpinBox()
        self.cooldown_spin.setObjectName("rule-cooldown-spin")
        self.cooldown_spin.setRange(1, 10080)  # up to a week, in minutes
        self.cooldown_spin.setValue(15)
        self.cooldown_spin.setSuffix(" min")
        form.addRow("Cool-down:", self.cooldown_spin)

        # ---- type-specific parameter pages (AC1: 4 rule types, each
        # with its own real parameters) ----
        self.param_stack = QStackedWidget()
        self.param_stack.setObjectName("rule-param-stack")
        layout.addWidget(self.param_stack)

        self._threshold_page, self.severities_edit, self.count_spin, self.window_spin = self._build_threshold_page()
        self.param_stack.addWidget(self._threshold_page)  # index matches _TYPE_ORDER

        self._new_error_page, self.new_error_severities_edit = self._build_new_error_page()
        self.param_stack.addWidget(self._new_error_page)

        self._spike_page = QLabel(
            "Uses LogScan's existing anomaly/frequency spike detection (US-10) -- "
            "no extra parameters needed here."
        )
        self._spike_page.setWordWrap(True)
        self.param_stack.addWidget(self._spike_page)

        self._absence_page, self.source_edit, self.silence_spin = self._build_absence_page()
        self.param_stack.addWidget(self._absence_page)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.setObjectName("rule-edit-buttons")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        if rule is not None:
            self._load_rule(rule)
        else:
            self._on_type_changed(self.type_combo.currentIndex())

    def _build_threshold_page(self):
        page = QWidget()
        form = QFormLayout(page)
        severities_edit = QLineEdit("ERROR,FATAL")
        severities_edit.setObjectName("rule-threshold-severities")
        form.addRow("Severities (comma-separated):", severities_edit)
        count_spin = QSpinBox()
        count_spin.setObjectName("rule-threshold-count")
        count_spin.setRange(1, 1_000_000)
        count_spin.setValue(10)
        form.addRow("At least this many:", count_spin)
        window_spin = QSpinBox()
        window_spin.setObjectName("rule-threshold-window")
        window_spin.setRange(1, 10080)
        window_spin.setValue(5)
        window_spin.setSuffix(" min")
        form.addRow("Within the last:", window_spin)
        return page, severities_edit, count_spin, window_spin

    def _build_new_error_page(self):
        page = QWidget()
        form = QFormLayout(page)
        severities_edit = QLineEdit("ERROR,FATAL")
        severities_edit.setObjectName("rule-new-error-severities")
        form.addRow("Severities (comma-separated):", severities_edit)
        return page, severities_edit

    def _build_absence_page(self):
        page = QWidget()
        form = QFormLayout(page)
        source_edit = QLineEdit()
        source_edit.setObjectName("rule-absence-source")
        source_edit.setPlaceholderText("leave blank to watch every source")
        form.addRow("Source (optional):", source_edit)
        silence_spin = QSpinBox()
        silence_spin.setObjectName("rule-absence-silence")
        silence_spin.setRange(1, 10080)
        silence_spin.setValue(60)
        silence_spin.setSuffix(" min")
        form.addRow("Silent for at least:", silence_spin)
        return page, source_edit, silence_spin

    def _on_type_changed(self, index: int) -> None:
        self.param_stack.setCurrentIndex(index)

    def _load_rule(self, rule: AlertRule) -> None:
        index = _TYPE_ORDER.index(rule.rule_type) if rule.rule_type in _TYPE_ORDER else 0
        self.type_combo.setCurrentIndex(index)
        self.name_edit.setText(rule.name)
        self.enabled_check.setChecked(rule.enabled)
        self.cooldown_spin.setValue(rule.cooldown_minutes)
        params = rule.params or {}
        if rule.rule_type == THRESHOLD:
            self.severities_edit.setText(",".join(params.get("severities", ["ERROR", "FATAL"])))
            self.count_spin.setValue(int(params.get("count", 10)))
            self.window_spin.setValue(int(params.get("window_minutes", 5)))
        elif rule.rule_type == NEW_ERROR_TYPE:
            self.new_error_severities_edit.setText(",".join(params.get("severities", ["ERROR", "FATAL"])))
        elif rule.rule_type == ABSENCE:
            self.source_edit.setText(params.get("source") or "")
            self.silence_spin.setValue(int(params.get("silence_minutes", 60)))
        self._on_type_changed(index)

    def result_rule(self) -> AlertRule:
        """Builds the AlertRule this dialog currently represents -- call
        after exec() returns Accepted. Preserves the original `id` when
        editing, so the caller can tell add vs. update apart."""
        rule_type = self.type_combo.currentData()
        if rule_type == THRESHOLD:
            params = {
                "severities": _parse_severities(self.severities_edit.text()) or ["ERROR", "FATAL"],
                "count": self.count_spin.value(),
                "window_minutes": self.window_spin.value(),
            }
        elif rule_type == NEW_ERROR_TYPE:
            params = {"severities": _parse_severities(self.new_error_severities_edit.text()) or ["ERROR", "FATAL"]}
        elif rule_type == ABSENCE:
            params = {
                "source": self.source_edit.text().strip() or None,
                "silence_minutes": self.silence_spin.value(),
            }
        else:  # SPIKE
            params = {}
        return AlertRule(
            id=self._editing_id,
            rule_type=rule_type,
            name=self.name_edit.text().strip() or RULE_TYPE_LABELS[rule_type],
            params=params,
            enabled=self.enabled_check.isChecked(),
            cooldown_minutes=self.cooldown_spin.value(),
        )


class AlertRulesDialog(QDialog):
    """Lists every configured rule; Add/Edit/Delete operate directly on
    `alert_service` (no separate "Save"/"Apply" step -- each action
    commits immediately, matching how Acknowledge/Resolve already work
    in alerts_view.py, so there's never a "did my rule change actually
    save?" ambiguity)."""

    def __init__(self, alert_service: AlertService, parent: QWidget = None) -> None:
        super().__init__(parent)
        self.setObjectName("alert-rules-dialog")
        self.setWindowTitle("Manage alert rules")
        self.resize(520, 420)
        self._alert_service = alert_service

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Alert rules -- Threshold, New error type, Anomaly/spike, Absence/silence:"))

        self.rules_list = QListWidget()
        self.rules_list.setObjectName("alert-rules-list")
        layout.addWidget(self.rules_list, stretch=1)

        button_row = QHBoxLayout()
        self.add_button = QPushButton("Add rule…")
        self.add_button.setObjectName("rule-add-button")
        self.add_button.clicked.connect(self._on_add)
        button_row.addWidget(self.add_button)

        self.edit_button = QPushButton("Edit…")
        self.edit_button.setObjectName("rule-edit-button")
        self.edit_button.clicked.connect(self._on_edit)
        button_row.addWidget(self.edit_button)

        self.delete_button = QPushButton("Delete")
        self.delete_button.setObjectName("rule-delete-button")
        self.delete_button.clicked.connect(self._on_delete)
        button_row.addWidget(self.delete_button)

        button_row.addStretch(1)
        layout.addLayout(button_row)

        close_buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close_buttons.setObjectName("rules-dialog-close")
        close_buttons.rejected.connect(self.accept)
        close_buttons.button(QDialogButtonBox.StandardButton.Close).clicked.connect(self.accept)
        layout.addWidget(close_buttons)

        self._refresh()

    def _refresh(self) -> None:
        self.rules_list.clear()
        for rule in self._alert_service.list_rules():
            status = "enabled" if rule.enabled else "disabled"
            item = QListWidgetItem(
                f"[{RULE_TYPE_LABELS.get(rule.rule_type, rule.rule_type)}] {rule.name} "
                f"({status}, cooldown {rule.cooldown_minutes}m)"
            )
            item.setData(_RULE_ID_ROLE, rule.id)
            self.rules_list.addItem(item)

    def _selected_rule(self) -> Optional[AlertRule]:
        item = self.rules_list.currentItem()
        if item is None:
            return None
        rule_id = item.data(_RULE_ID_ROLE)
        for rule in self._alert_service.list_rules():
            if rule.id == rule_id:
                return rule
        return None

    def _on_add(self) -> None:
        dialog = AlertRuleEditDialog(rule=None, parent=self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._run_rule_action("add_rule", dialog.result_rule())
            self._refresh()

    def _on_edit(self) -> None:
        rule = self._selected_rule()
        if rule is None:
            return
        dialog = AlertRuleEditDialog(rule=rule, parent=self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._run_rule_action("update_rule", dialog.result_rule())
            self._refresh()

    def _on_delete(self) -> None:
        rule = self._selected_rule()
        if rule is None:
            return
        confirm = QMessageBox.question(
            self,
            "Delete alert rule?",
            f'Delete "{rule.name}"? Already-triggered alerts from it stay in history.',
        )
        if confirm == QMessageBox.StandardButton.Yes:
            self._run_rule_action("delete_rule", rule.id)
            self._refresh()

    def _run_rule_action(self, action: str, payload) -> None:
        # 2026-08-19: same fix, same reasoning, as AlertsView._run_alert_
        # action() -- these three calls used to write directly on the UI
        # thread against the same shared connection every main-thread
        # read in this app uses. Not part of the crash Gal's own log
        # evidenced (see alert_action_worker.py's module docstring), but
        # flagged as the identical theoretical risk and fixed per his
        # direct instruction: "UI shouldn't freeze in any state." Same
        # ":memory:" test bypass, same nested-QEventLoop pattern.
        db_path = self._alert_service.db_path
        if db_path == ":memory:":
            getattr(self._alert_service, action)(payload)
            return

        worker = AlertRuleActionWorker(db_path, action, payload, self)
        outcome: dict = {}
        loop = QEventLoop(self)

        def _on_ok() -> None:
            outcome["ok"] = True
            loop.quit()

        def _on_error(message: str) -> None:
            outcome["error"] = message
            loop.quit()

        worker.finished_ok.connect(_on_ok)
        worker.error.connect(_on_error)
        worker.start()
        loop.exec()
        # Same explicit-deleteLater()-after-wait() ordering as every
        # other worker call site in this project.
        worker.wait()
        worker.deleteLater()

        if "error" in outcome:
            logger.warning(
                "AlertRulesDialog: background %s failed unexpectedly (%s) -- rule change may not have saved",
                action, outcome["error"],
            )
