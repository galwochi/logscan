"""US-16: local alerting -- rule engine + persisted Triggered ->
Acknowledged -> Resolved lifecycle, built on top of the same
SearchService/DetectionService this app already uses for Log Explorer
and Issues/Alert Center's own real-data reads.

Why this is a separate service from DetectionService (2026-08-16):
DetectionService is a pure, stateless, read-only wrapper -- every call
re-derives its answer from current records, nothing is ever written back
to the database, and there is no concept of "the same issue as last
time". Alert Center's pre-US-16 behavior inherited that: every alert
shown was always "Triggered", every render started from a blank slate.
US-16 needs the opposite -- persisted state that survives a rebuild (or
an app restart): has this exact condition already been raised and not
yet resolved? Was it resolved recently enough that a fresh trigger should
be treated as "still within cooldown" rather than a brand new incident?
That's real, mutable, must-survive-a-restart state, which is why it lives
in its own two tables (`alert_rules`, `alerts` -- see schema.py) rather
than being bolted onto DetectionService's stateless design.

Kept Qt-free on purpose, same reasoning as detection_service.py's own
module docstring: pure Python, unit-testable without a QApplication.
OS notifications (a genuinely Qt-only concern -- QSystemTrayIcon) live in
notifications.py instead, called by the UI layer (alerts_view.py) with
whichever alerts THIS module's evaluate() reports as newly created --
this module never imports Qt, and never decides on its own whether a
notification "should" pop up on screen.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from logscan_desktop_app.alert_rules import (
    ABSENCE,
    NEW_ERROR_TYPE,
    SPIKE,
    THRESHOLD,
    AlertRule,
    AlertTrigger,
    default_rules,
)
from logscan_desktop_app._vendored_storage.schema import ensure_new_error_type_alert_index
from logscan_desktop_app.app_logging import get_logger
from logscan_desktop_app.detection_service import DetectionService
from logscan_desktop_app.search_service import SearchService

logger = get_logger(__name__)

__all__ = ["Alert", "AlertService", "STATUS_TRIGGERED", "STATUS_ACKNOWLEDGED", "STATUS_RESOLVED"]

STATUS_TRIGGERED = "Triggered"
STATUS_ACKNOWLEDGED = "Acknowledged"
STATUS_RESOLVED = "Resolved"


@dataclass
class Alert:
    """One persisted `alerts` row, deserialized."""

    id: int
    rule_id: Optional[int]
    rule_type: str
    group_key: str
    title: str
    description: str
    meta: Dict[str, Any]
    status: str
    occurrence_count: int
    first_triggered_at: float
    last_triggered_at: float
    acknowledged_at: Optional[float]
    resolved_at: Optional[float]


def _row_to_alert(row) -> Alert:
    return Alert(
        id=row["id"],
        rule_id=row["rule_id"],
        rule_type=row["rule_type"],
        group_key=row["group_key"],
        title=row["title"],
        description=row["description"],
        meta=json.loads(row["meta"]),
        status=row["status"],
        occurrence_count=row["occurrence_count"],
        first_triggered_at=row["first_triggered_at"],
        last_triggered_at=row["last_triggered_at"],
        acknowledged_at=row["acknowledged_at"],
        resolved_at=row["resolved_at"],
    )


def _row_to_rule(row) -> AlertRule:
    return AlertRule(
        id=row["id"],
        rule_type=row["rule_type"],
        name=row["name"],
        enabled=bool(row["enabled"]),
        params=json.loads(row["params"]),
        cooldown_minutes=row["cooldown_minutes"],
    )


class AlertService:
    """One instance lives on MainWindow (same lifetime pattern as
    DetectionService), sharing the same SearchService connection --
    reads/writes the two new `alert_rules`/`alerts` tables through
    `search_service.store.connection`, the exact same connection-sharing
    approach StartupDetectionWorker already uses for its OWN, separate
    connection on the background thread (see that module for why a
    second connection to the same on-disk db_path is safe under WAL
    mode)."""

    def __init__(self, search_service: SearchService, detection_service: Optional[DetectionService] = None) -> None:
        self._search_service = search_service
        self._detection_service = detection_service or DetectionService(search_service)
        self._conn = search_service.store.connection
        self._ensure_default_rules()

    @property
    def db_path(self) -> str:
        """Added 2026-08-19, alongside `AlertRuleActionWorker`: lets a
        caller (alert_rules_dialog.py) get to the underlying database
        path without reaching into a "private" `_search_service`
        attribute -- needed so rule Add/Edit/Delete can be run on a
        background thread the same way acknowledge()/resolve() already
        are (see alert_action_worker.py's module docstring for the real
        crash that pattern fixes)."""
        return self._search_service.db_path

    # ---- rule CRUD ----

    def _ensure_default_rules(self) -> None:
        row = self._conn.execute("SELECT COUNT(*) AS cnt FROM alert_rules").fetchone()
        if row["cnt"] > 0:
            return
        seeded = default_rules()
        for rule in seeded:
            self.add_rule(rule)
        logger.info("AlertService: seeded %d default alert rules (fresh database)", len(seeded))

    def list_rules(self) -> List[AlertRule]:
        rows = self._conn.execute("SELECT * FROM alert_rules ORDER BY id").fetchall()
        return [_row_to_rule(r) for r in rows]

    def add_rule(self, rule: AlertRule) -> AlertRule:
        cur = self._conn.execute(
            "INSERT INTO alert_rules (rule_type, name, enabled, params, cooldown_minutes) "
            "VALUES (?, ?, ?, ?, ?)",
            (rule.rule_type, rule.name, int(rule.enabled), json.dumps(rule.params), rule.cooldown_minutes),
        )
        self._conn.commit()
        rule.id = cur.lastrowid
        return rule

    def update_rule(self, rule: AlertRule) -> None:
        if rule.id is None:
            raise ValueError("update_rule() requires an already-persisted rule.id -- use add_rule() for a new one")
        self._conn.execute(
            "UPDATE alert_rules SET rule_type=?, name=?, enabled=?, params=?, cooldown_minutes=? WHERE id=?",
            (rule.rule_type, rule.name, int(rule.enabled), json.dumps(rule.params), rule.cooldown_minutes, rule.id),
        )
        self._conn.commit()

    def delete_rule(self, rule_id: int) -> None:
        self._conn.execute("DELETE FROM alert_rules WHERE id=?", (rule_id,))
        self._conn.commit()

    # ---- alert reads ----

    def list_active_alerts(self) -> List[Alert]:
        """Triggered + Acknowledged, most-recently-triggered first -- the
        Active Alerts panel (AC2)."""
        rows = self._conn.execute(
            "SELECT * FROM alerts WHERE status IN (?, ?) ORDER BY last_triggered_at DESC",
            (STATUS_TRIGGERED, STATUS_ACKNOWLEDGED),
        ).fetchall()
        return [_row_to_alert(r) for r in rows]

    def list_alert_history(self, limit: int = 200) -> List[Alert]:
        """Resolved only, most-recently-resolved first -- the History
        panel (AC2's "... in both Active Alerts panel and Alert Center
        history")."""
        rows = self._conn.execute(
            "SELECT * FROM alerts WHERE status = ? ORDER BY resolved_at DESC LIMIT ?",
            (STATUS_RESOLVED, limit),
        ).fetchall()
        return [_row_to_alert(r) for r in rows]

    # ---- lifecycle (AC2) ----

    def acknowledge(self, alert_id: int) -> None:
        self._conn.execute(
            "UPDATE alerts SET status=?, acknowledged_at=? WHERE id=? AND status=?",
            (STATUS_ACKNOWLEDGED, time.time(), alert_id, STATUS_TRIGGERED),
        )
        self._conn.commit()

    def resolve(self, alert_id: int) -> None:
        """Reachable directly from Triggered OR from Acknowledged --
        "acknowledge, then resolve" and "resolve straight away" are both
        valid real-world flows; nothing about AC2's wording requires
        Acknowledged as a mandatory waypoint."""
        self._conn.execute(
            "UPDATE alerts SET status=?, resolved_at=? WHERE id=? AND status IN (?, ?)",
            (STATUS_RESOLVED, time.time(), alert_id, STATUS_TRIGGERED, STATUS_ACKNOWLEDGED),
        )
        self._conn.commit()

    # ---- evaluation ----

    def evaluate(self, now: Optional[datetime] = None) -> List[Alert]:
        """Runs every enabled rule against current data, reconciles each
        resulting AlertTrigger against already-open (or recently-
        resolved, still-cooling-down) alerts, and returns ONLY the alerts
        genuinely CREATED by this call -- not ones merely bumped/re-
        opened. Callers (alerts_view.py) use that returned list to decide
        what to fire an OS notification for (AC3: "repeated triggers
        within a cool-down window are grouped, not re-notified
        individually" -- a bumped/re-opened alert is exactly that kind of
        repeat, so it's deliberately excluded from this return value)."""
        now = now or datetime.now(timezone.utc)
        newly_created: List[Alert] = []
        for rule in self.list_rules():
            if not rule.enabled:
                continue
            for trigger in self._evaluate_rule(rule, now):
                alert = self._reconcile(rule, trigger, now)
                if alert is not None:
                    newly_created.append(alert)
        return newly_created

    def _evaluate_rule(self, rule: AlertRule, now: datetime) -> List[AlertTrigger]:
        if rule.rule_type == THRESHOLD:
            return self._evaluate_threshold(rule)
        if rule.rule_type == NEW_ERROR_TYPE:
            return self._evaluate_new_error_type(rule)
        if rule.rule_type == SPIKE:
            return self._evaluate_spike(rule)
        if rule.rule_type == ABSENCE:
            return self._evaluate_absence(rule, now)
        logger.warning("AlertService: unknown rule_type %r (rule id=%s) -- skipping", rule.rule_type, rule.id)
        return []

    def _evaluate_threshold(self, rule: AlertRule) -> List[AlertTrigger]:
        """Anchored on the DATA's own most recent `timestamp`
        (SearchService.time_bounds()), NOT real wall-clock `datetime.now()`
        -- see alert_rules.py's module docstring for why. Uses
        count_in_range() (v4.9.17: benefits from idx_log_records_timestamp),
        not a full row fetch -- this is a pure count, no records needed."""
        severities = rule.params.get("severities") or ["ERROR", "FATAL"]
        count_needed = int(rule.params.get("count", 10))
        window_minutes = int(rule.params.get("window_minutes", 5))
        bounds = self._search_service.time_bounds()
        if bounds is None:
            return []
        anchor = datetime.fromisoformat(bounds[1])
        since = (anchor - timedelta(minutes=window_minutes)).isoformat()
        actual = self._search_service.count_in_range(since=since, until=bounds[1], severities=severities)
        if actual < count_needed:
            return []
        return [
            AlertTrigger(
                rule_id=rule.id,
                rule_type=THRESHOLD,
                group_key=f"threshold:{rule.id}",
                title=rule.name,
                description=(
                    f"{actual} {'/'.join(severities)} record(s) in the last {window_minutes} "
                    f"minute(s) of log activity (threshold: {count_needed})"
                ),
                meta={"count": actual, "window_minutes": window_minutes, "severities": severities},
            )
        ]

    def _evaluate_new_error_type(self, rule: AlertRule) -> List[AlertTrigger]:
        """Fires at most once per US-09 clustering signature, ever -- once
        a signature has ever produced an `alerts` row (any status,
        including long-since Resolved), it's skipped permanently ("A NEW
        kind of error" isn't something that should re-fire on a cooldown
        timer the way Threshold/Spike/Absence can; it either has been seen
        before or it hasn't).

        2026-09-07 (per Gal: a fresh logscan.log, no accompanying message,
        a ~57-minute sustained batch-import session -- `AlertsEvaluateWorker:
        computed evaluate()` climbing steadily from 2.680s to 90.716s over
        that session): this used to call a separate `_group_key_
        ever_alerted()` query PER clustered issue -- the exact same
        "N separate SQL queries every evaluation cycle" anti-pattern
        `_evaluate_absence()`'s own 2026-08-31 fix already eliminated for
        sources, just not yet applied here for issues. Batched into ONE
        `WHERE group_key IN (...)` query below, same "N-queries -> 1"
        precedent. See `ensure_new_error_type_alert_index()`'s own
        docstring (`_vendored_storage/schema.py`) for the complementary
        indexing half of this fix (the existing `(rule_id, group_key)`
        index doesn't serve a `group_key`-only lookup, batched or not)."""
        ensure_new_error_type_alert_index(self._conn)
        severities = tuple(rule.params.get("severities") or ["ERROR", "FATAL"])
        issues, _truncated = self._detection_service.clustered_issues(severities=severities)
        if not issues:
            return []
        group_keys = [f"new_error_type:{issue.signature}" for issue in issues]
        already_alerted = self._group_keys_ever_alerted(group_keys)
        triggers = []
        for issue, group_key in zip(issues, group_keys):
            if group_key in already_alerted:
                continue
            triggers.append(
                AlertTrigger(
                    rule_id=rule.id,
                    rule_type=NEW_ERROR_TYPE,
                    group_key=group_key,
                    title=rule.name,
                    description=f"New error type: {issue.error_type or issue.sample_message[:80]}",
                    meta={
                        "signature": issue.signature,
                        "sample_message": issue.sample_message,
                        "occurrence_count": issue.occurrence_count,
                    },
                )
            )
        return triggers

    def _group_keys_ever_alerted(self, group_keys: List[str]) -> set:
        """Batched replacement for a per-`group_key` `_group_key_ever_
        alerted()` call -- one round trip regardless of how many issues
        `_evaluate_new_error_type()` found this cycle. SQLite's default
        `SQLITE_MAX_VARIABLE_NUMBER` (999 on the vendored/most builds) can
        be smaller than a single evaluate() cycle's issue count on a large
        enough dataset, so this chunks the `IN (...)` list defensively
        rather than assuming it always fits in one statement."""
        if not group_keys:
            return set()
        found: set = set()
        chunk_size = 900  # comfortably under SQLite's default 999-variable limit
        for i in range(0, len(group_keys), chunk_size):
            chunk = group_keys[i : i + chunk_size]
            placeholders = ",".join("?" for _ in chunk)
            rows = self._conn.execute(
                f"SELECT DISTINCT group_key FROM alerts WHERE group_key IN ({placeholders})",
                chunk,
            ).fetchall()
            found.update(row["group_key"] for row in rows)
        return found

    def _evaluate_spike(self, rule: AlertRule) -> List[AlertTrigger]:
        """Wraps US-10's existing detect_spikes() (via DetectionService,
        unchanged) in the same rule/trigger/reconcile shape as the other
        three types -- this is what actually gives volume spikes a real
        Triggered -> Acknowledged -> Resolved lifecycle and cooldown
        grouping for the first time (pre-US-16, every detected spike was
        shown as "Triggered" fresh on every single rebuild)."""
        events, _truncated = self._detection_service.active_alerts()
        triggers = []
        for event in events:
            ratio_text = "no prior baseline" if event.ratio == float("inf") else f"{event.ratio:.1f}x baseline"
            triggers.append(
                AlertTrigger(
                    rule_id=rule.id,
                    rule_type=SPIKE,
                    group_key=f"spike:{rule.id}:{event.group_key}",
                    title=rule.name,
                    description=f"Error volume spike -- {event.group_key} ({ratio_text})",
                    meta={
                        "source": event.group_key,
                        "current_count": event.current_count,
                        "ratio": None if event.ratio == float("inf") else event.ratio,
                    },
                )
            )
        return triggers

    def _evaluate_absence(self, rule: AlertRule, now: datetime) -> List[AlertTrigger]:
        """Anchored on REAL wall-clock `now` vs `latest_ingested_at()`
        (the watcher-observed time, not the log's own claimed event time)
        -- see alert_rules.py's module docstring. Only ever considers
        sources that have had at least one record, ever (a source that's
        never sent anything isn't "silent", it's simply not in use).

        UI-freeze fix, 2026-08-31 (real py-spy evidence from Gal's own
        machine -- see search_service.latest_ingested_at_by_source()'s
        own docstring for the full root-cause writeup): a rule with no
        `source` configured used to call latest_ingested_at(source=...)
        ONCE PER DISTINCT SOURCE (Gal's own database had 998 of them --
        confirmed via his own Explorer screenshot the same session),
        i.e. roughly a thousand separate SQL queries every evaluation
        cycle, each one contending with whatever import is concurrently
        writing to the same database. Now a single batched query
        (`latest_ingested_at_by_source()`) does the exact same job --
        same table, same MAX(ingested_at), same "only sources with at
        least one record" contract -- in one round trip instead of N.
        The `configured_source` (single-source rule) path is unaffected
        -- it was already O(1) and stays exactly as it was."""
        silence_minutes = int(rule.params.get("silence_minutes", 60))
        configured_source = rule.params.get("source") or None
        if configured_source:
            latest_by_source = {configured_source: self._search_service.latest_ingested_at(source=configured_source)}
        else:
            latest_by_source = self._search_service.latest_ingested_at_by_source()
        now_unix = now.timestamp()
        triggers = []
        for source, latest in latest_by_source.items():
            if latest is None:
                continue
            silent_minutes = (now_unix - latest) / 60.0
            if silent_minutes < silence_minutes:
                continue
            triggers.append(
                AlertTrigger(
                    rule_id=rule.id,
                    rule_type=ABSENCE,
                    group_key=f"absence:{rule.id}:{source}",
                    title=rule.name,
                    description=(
                        f"No new records from {source} in over {int(silent_minutes)} minute(s) "
                        f"(threshold: {silence_minutes})"
                    ),
                    meta={"source": source, "silent_minutes": round(silent_minutes, 1)},
                )
            )
        return triggers

    # ---- trigger -> persisted alert reconciliation (AC3) ----

    def _reconcile(self, rule: AlertRule, trigger: AlertTrigger, now: datetime) -> Optional[Alert]:
        """Three outcomes, in order:

        1. An alert for this exact (rule_id, group_key) is already open
           (Triggered or Acknowledged) -- bump it (occurrence_count+=1,
           last_triggered_at=now, refreshed description/meta) and return
           None. This is the common "still firing" case, and the whole
           reason AC3 exists: a Threshold/Spike/Absence condition that
           stays true across many rebuilds must not spam a fresh alert
           (and a fresh OS notification) every single time.
        2. No open alert, but the last one for this (rule_id, group_key)
           was Resolved within `cooldown_minutes` -- silently re-open
           that SAME row rather than starting a new one, still no new
           notification. This is what "cool-down window" actually means:
           a condition that clears and reappears quickly is still "the
           same incident", not two.
        3. Otherwise (never seen, or resolved long enough ago) -- a
           genuinely new alert: insert, commit, and return it so the
           caller can notify."""
        now_unix = now.timestamp()

        open_row = self._conn.execute(
            "SELECT * FROM alerts WHERE rule_id IS ? AND group_key=? AND status IN (?, ?) "
            "ORDER BY last_triggered_at DESC LIMIT 1",
            (rule.id, trigger.group_key, STATUS_TRIGGERED, STATUS_ACKNOWLEDGED),
        ).fetchone()
        if open_row is not None:
            self._conn.execute(
                "UPDATE alerts SET occurrence_count = occurrence_count + 1, last_triggered_at=?, "
                "description=?, meta=? WHERE id=?",
                (now_unix, trigger.description, json.dumps(trigger.meta), open_row["id"]),
            )
            self._conn.commit()
            return None

        recent_resolved = self._conn.execute(
            "SELECT * FROM alerts WHERE rule_id IS ? AND group_key=? AND status=? "
            "ORDER BY resolved_at DESC LIMIT 1",
            (rule.id, trigger.group_key, STATUS_RESOLVED),
        ).fetchone()
        if recent_resolved is not None and recent_resolved["resolved_at"] is not None:
            cooldown_seconds = rule.cooldown_minutes * 60
            if now_unix - recent_resolved["resolved_at"] < cooldown_seconds:
                self._conn.execute(
                    "UPDATE alerts SET status=?, occurrence_count = occurrence_count + 1, "
                    "last_triggered_at=?, acknowledged_at=NULL, resolved_at=NULL, "
                    "description=?, meta=? WHERE id=?",
                    (STATUS_TRIGGERED, now_unix, trigger.description, json.dumps(trigger.meta), recent_resolved["id"]),
                )
                self._conn.commit()
                return None

        cur = self._conn.execute(
            "INSERT INTO alerts (rule_id, rule_type, group_key, title, description, meta, status, "
            "occurrence_count, first_triggered_at, last_triggered_at) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
            (
                rule.id,
                trigger.rule_type,
                trigger.group_key,
                trigger.title,
                trigger.description,
                json.dumps(trigger.meta),
                STATUS_TRIGGERED,
                now_unix,
                now_unix,
            ),
        )
        self._conn.commit()
        row = self._conn.execute("SELECT * FROM alerts WHERE id=?", (cur.lastrowid,)).fetchone()
        return _row_to_alert(row)
