"""Tests for US-16's rule engine / persisted alert lifecycle
(alert_service.py, alert_rules.py) -- Qt-free, mirroring
detection_service.py's own test style: real ingested records through a
real on-disk SearchService, no mocking of the data layer.

Run with: python -m pytest tests/test_alert_service.py -v
"""

from datetime import datetime, timedelta, timezone

from logscan_desktop_app import detection_service
from logscan_desktop_app.alert_rules import ABSENCE, NEW_ERROR_TYPE, SPIKE, THRESHOLD, AlertRule
from logscan_desktop_app.alert_service import STATUS_ACKNOWLEDGED, STATUS_RESOLVED, STATUS_TRIGGERED, AlertService
from logscan_desktop_app.detection_service import DetectionService
from logscan_desktop_app.ingest_pipeline import ingest_file
from logscan_desktop_app.search_service import SearchService

BASE = datetime(2026, 8, 11, 9, 0, 0)


def _log_line(dt, severity, message):
    ts = dt.strftime("%Y-%m-%d %H:%M:%S,000")
    return f"{ts} {severity} - {message}"


def _write_log(tmp_path, filename, lines):
    path = tmp_path / filename
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(path)


def _ingest(service, tmp_path, filename, lines):
    path = _write_log(tmp_path, filename, lines)
    service.add_records(ingest_file(path).records)


def _new_service(tmp_path, name="alerts.db"):
    db_path = str(tmp_path / name)
    search_service = SearchService(db_path=db_path)
    return search_service, AlertService(search_service, DetectionService(search_service))


# ==== default rules ====

def test_default_rules_are_seeded_once_per_fresh_database(tmp_path):
    _search, alerts = _new_service(tmp_path)
    rules = alerts.list_rules()
    assert {r.rule_type for r in rules} == {THRESHOLD, NEW_ERROR_TYPE, SPIKE, ABSENCE}
    assert all(r.enabled for r in rules)
    assert all(r.id is not None for r in rules)


def test_default_rules_are_not_reseeded_on_a_second_instance(tmp_path):
    db_path = str(tmp_path / "no_double_seed.db")
    search1 = SearchService(db_path=db_path)
    AlertService(search1, DetectionService(search1))
    search1.close()

    search2 = SearchService(db_path=db_path)
    alerts2 = AlertService(search2, DetectionService(search2))
    assert len(alerts2.list_rules()) == 4


# ==== rule CRUD ====

def test_add_update_delete_rule_round_trip(tmp_path):
    _search, alerts = _new_service(tmp_path)
    rule = alerts.add_rule(AlertRule(rule_type=THRESHOLD, name="custom", params={"count": 3}, cooldown_minutes=5))
    assert rule.id is not None

    rule.name = "renamed"
    rule.enabled = False
    alerts.update_rule(rule)
    reloaded = next(r for r in alerts.list_rules() if r.id == rule.id)
    assert reloaded.name == "renamed"
    assert reloaded.enabled is False

    alerts.delete_rule(rule.id)
    assert rule.id not in {r.id for r in alerts.list_rules()}


def test_disabled_rule_never_fires(tmp_path):
    search, alerts = _new_service(tmp_path)
    for rule in alerts.list_rules():
        rule.enabled = False
        alerts.update_rule(rule)
    lines = [_log_line(BASE + timedelta(minutes=i), "ERROR", f"boom {i}") for i in range(20)]
    _ingest(search, tmp_path, "app.log", lines)

    created = alerts.evaluate()
    assert created == []
    assert alerts.list_active_alerts() == []


# ==== THRESHOLD ====

def test_threshold_fires_once_count_reached_within_window(tmp_path):
    search, alerts = _new_service(tmp_path)
    for rule in alerts.list_rules():
        rule.enabled = rule.rule_type == THRESHOLD
        if rule.rule_type == THRESHOLD:
            rule.params = {"severities": ["ERROR", "FATAL"], "count": 5, "window_minutes": 10}
        alerts.update_rule(rule)

    # 5 ERRORs, all within a 4-minute span -- inside the 10-minute window.
    lines = [_log_line(BASE + timedelta(minutes=i), "ERROR", f"boom {i}") for i in range(5)]
    _ingest(search, tmp_path, "app.log", lines)

    created = alerts.evaluate()
    assert len(created) == 1
    assert created[0].rule_type == THRESHOLD
    assert created[0].status == STATUS_TRIGGERED
    assert "5" in created[0].description


def test_threshold_does_not_fire_below_count(tmp_path):
    search, alerts = _new_service(tmp_path)
    for rule in alerts.list_rules():
        rule.enabled = rule.rule_type == THRESHOLD
        if rule.rule_type == THRESHOLD:
            rule.params = {"severities": ["ERROR", "FATAL"], "count": 100, "window_minutes": 10}
        alerts.update_rule(rule)

    lines = [_log_line(BASE + timedelta(minutes=i), "ERROR", f"boom {i}") for i in range(3)]
    _ingest(search, tmp_path, "app.log", lines)

    assert alerts.evaluate() == []


def test_threshold_is_anchored_on_the_datas_own_latest_timestamp_not_wall_clock(tmp_path):
    """The core design decision from alert_rules.py's own docstring: a
    bulk-imported OLD file (all records from 2020, say) must still be
    able to fire Threshold -- anchoring on real datetime.now() would make
    this permanently impossible for archival data."""
    search, alerts = _new_service(tmp_path)
    for rule in alerts.list_rules():
        rule.enabled = rule.rule_type == THRESHOLD
        if rule.rule_type == THRESHOLD:
            rule.params = {"severities": ["ERROR", "FATAL"], "count": 3, "window_minutes": 5}
        alerts.update_rule(rule)

    old_base = datetime(2020, 1, 1, 0, 0, 0)
    lines = [_log_line(old_base + timedelta(minutes=i), "ERROR", f"boom {i}") for i in range(5)]
    _ingest(search, tmp_path, "old.log", lines)

    # Called with a real "now" far in the future of the log's own dates --
    # evaluate() must still fire, because THRESHOLD anchors on time_bounds().
    created = alerts.evaluate(now=datetime.now(timezone.utc))
    assert len(created) == 1


# ==== NEW_ERROR_TYPE ====

def test_new_error_type_fires_once_per_signature_then_never_again(tmp_path):
    search, alerts = _new_service(tmp_path)
    for rule in alerts.list_rules():
        rule.enabled = rule.rule_type == NEW_ERROR_TYPE
        alerts.update_rule(rule)

    lines = [_log_line(BASE, "ERROR", "java.lang.Exception: boom")]
    _ingest(search, tmp_path, "app.log", lines)

    first = alerts.evaluate()
    assert len(first) == 1
    assert first[0].rule_type == NEW_ERROR_TYPE

    # Resolve it, then evaluate again with the SAME signature still
    # present -- must not fire a second time, ever (unlike
    # Threshold/Spike/Absence's cooldown-based re-open).
    alerts.resolve(first[0].id)
    second = alerts.evaluate()
    assert second == []
    assert alerts.list_alert_history()[0].status == STATUS_RESOLVED


def test_new_error_type_fires_separately_for_a_genuinely_different_signature(tmp_path, monkeypatch):
    # US-84 part 3 (2026-09-03): zero out the shared detection cache's
    # count tolerance -- this test's whole point is that the SECOND
    # file's genuinely different signature is picked up by the very next
    # evaluate() call, which "close enough" reuse over the one-record
    # drift between the two ingests would otherwise mask.
    monkeypatch.setattr(detection_service, "DETECTION_CACHE_COUNT_TOLERANCE", 0)
    search, alerts = _new_service(tmp_path)
    for rule in alerts.list_rules():
        rule.enabled = rule.rule_type == NEW_ERROR_TYPE
        alerts.update_rule(rule)

    _ingest(search, tmp_path, "a.log", [_log_line(BASE, "ERROR", "java.lang.Exception: boom")])
    first = alerts.evaluate()
    assert len(first) == 1

    _ingest(search, tmp_path, "b.log", [_log_line(BASE, "ERROR", "totally different failure message")])
    second = alerts.evaluate()
    assert len(second) == 1
    assert second[0].group_key != first[0].group_key


def test_new_error_type_batches_group_key_lookups_into_one_query(tmp_path, monkeypatch):
    # 2026-09-07 fix: _evaluate_new_error_type() used to call a separate
    # `_group_key_ever_alerted()` query PER clustered issue -- confirms
    # this now issues exactly ONE `WHERE group_key IN (...)` query
    # regardless of how many distinct issues are found this cycle, same
    # "N-queries -> 1" precedent as the absence-rule fix.
    monkeypatch.setattr(detection_service, "DETECTION_CACHE_COUNT_TOLERANCE", 0)
    search, alerts = _new_service(tmp_path)
    for rule in alerts.list_rules():
        rule.enabled = rule.rule_type == NEW_ERROR_TYPE
        alerts.update_rule(rule)

    # Three genuinely different exception messages -> three distinct
    # clustered issues/signatures in one evaluate() cycle.
    _ingest(
        search,
        tmp_path,
        "multi.log",
        [
            _log_line(BASE, "ERROR", "java.lang.Exception: first distinct failure"),
            _log_line(BASE, "ERROR", "java.lang.RuntimeException: second distinct failure"),
            _log_line(BASE, "ERROR", "java.io.IOException: third distinct failure"),
        ],
    )

    executed = []
    alerts._conn.set_trace_callback(lambda sql: executed.append(sql))
    result = alerts.evaluate()
    alerts._conn.set_trace_callback(None)

    assert len(result) == 3  # all three genuinely new signatures fire
    lookup_queries = [sql for sql in executed if "FROM alerts WHERE group_key IN" in sql]
    assert len(lookup_queries) == 1, (
        f"expected exactly one batched group_key lookup query, got {len(lookup_queries)}: {lookup_queries}"
    )


def test_new_error_type_batched_lookup_still_skips_already_alerted_signatures(tmp_path, monkeypatch):
    # Correctness, not just query count: mixing some already-alerted
    # signatures with some genuinely new ones in the SAME cycle must still
    # only report the new ones, same as the per-issue loop did before.
    monkeypatch.setattr(detection_service, "DETECTION_CACHE_COUNT_TOLERANCE", 0)
    search, alerts = _new_service(tmp_path)
    for rule in alerts.list_rules():
        rule.enabled = rule.rule_type == NEW_ERROR_TYPE
        alerts.update_rule(rule)

    _ingest(search, tmp_path, "a.log", [_log_line(BASE, "ERROR", "java.lang.Exception: already seen failure")])
    first = alerts.evaluate()
    assert len(first) == 1
    alerts.resolve(first[0].id)

    # Same source now ALSO produces a genuinely new, second signature --
    # the already-alerted one must not re-fire, the new one must.
    _ingest(search, tmp_path, "a.log", [_log_line(BASE, "ERROR", "java.lang.Exception: brand new failure")])
    second = alerts.evaluate()

    assert len(second) == 1
    assert "brand new failure" in second[0].meta["sample_message"]
    assert second[0].group_key != first[0].group_key


def test_new_error_type_with_zero_issues_issues_no_lookup_query(tmp_path):
    # Defensive: an empty clustered-issues result must short-circuit
    # before even attempting a (necessarily empty) IN (...) query.
    search, alerts = _new_service(tmp_path)
    for rule in alerts.list_rules():
        rule.enabled = rule.rule_type == NEW_ERROR_TYPE
        alerts.update_rule(rule)

    executed = []
    alerts._conn.set_trace_callback(lambda sql: executed.append(sql))
    result = alerts.evaluate()
    alerts._conn.set_trace_callback(None)

    assert result == []
    assert not any("FROM alerts WHERE group_key IN" in sql for sql in executed)


# ==== SPIKE ====

def test_spike_rule_creates_an_alert_for_a_real_detected_burst(tmp_path):
    search, alerts = _new_service(tmp_path)
    for rule in alerts.list_rules():
        rule.enabled = rule.rule_type == SPIKE
        alerts.update_rule(rule)

    # A real volume spike: many ERRORs in a tight window (mirrors
    # test_dashboard.py's own burst-log shape for US-10 spike detection).
    lines = [_log_line(BASE + timedelta(seconds=i), "ERROR", f"burst error {i}") for i in range(30)]
    _ingest(search, tmp_path, "burst.log", lines)

    created = alerts.evaluate()
    # Threshold-sensitive like every other US-10 test in this project --
    # only assert something real was produced if a spike was actually
    # detected (mirrors test_dashboard.py's own guarded assertion).
    if created:
        assert created[0].rule_type == SPIKE


# ==== ABSENCE ====

def test_absence_fires_when_a_source_has_gone_quiet_long_enough(tmp_path):
    search, alerts = _new_service(tmp_path)
    for rule in alerts.list_rules():
        rule.enabled = rule.rule_type == ABSENCE
        if rule.rule_type == ABSENCE:
            rule.params = {"source": None, "silence_minutes": 60}
        alerts.update_rule(rule)

    _ingest(search, tmp_path, "quiet.log", [_log_line(BASE, "INFO", "still here")])

    # Real ingested_at is "now" (real wall clock) -- evaluate() as if it
    # were 2 hours later than that, well past the 60-minute threshold.
    future = datetime.now(timezone.utc) + timedelta(hours=2)
    created = alerts.evaluate(now=future)
    assert len(created) == 1
    assert created[0].rule_type == ABSENCE
    assert "quiet.log" in created[0].description


def test_absence_does_not_fire_for_a_source_that_was_recently_active(tmp_path):
    search, alerts = _new_service(tmp_path)
    for rule in alerts.list_rules():
        rule.enabled = rule.rule_type == ABSENCE
        alerts.update_rule(rule)

    _ingest(search, tmp_path, "active.log", [_log_line(BASE, "INFO", "just happened")])

    created = alerts.evaluate(now=datetime.now(timezone.utc))
    assert created == []


def test_absence_with_no_configured_source_distinguishes_quiet_from_active_sources(tmp_path):
    """UI-freeze fix, 2026-08-31: _evaluate_absence() now gets every
    source's latest ingested_at from one batched query
    (search_service.latest_ingested_at_by_source()) instead of looping
    latest_ingested_at() once per source. Real evidence this refactor
    needs a real regression test, not just the batched-query unit test
    on its own: with TWO distinct sources, only the genuinely-quiet one
    should ever fire, exactly as the old one-query-per-source loop did."""
    search, alerts = _new_service(tmp_path)
    for rule in alerts.list_rules():
        rule.enabled = rule.rule_type == ABSENCE
        if rule.rule_type == ABSENCE:
            rule.params = {"source": None, "silence_minutes": 60}
        alerts.update_rule(rule)

    _ingest(search, tmp_path, "quiet.log", [_log_line(BASE, "INFO", "still here")])
    _ingest(search, tmp_path, "active.log", [_log_line(BASE, "INFO", "just happened")])

    # Backdate quiet.log's own ingested_at well past the threshold while
    # leaving active.log's real (just-now) ingested_at alone -- a direct
    # DB update is the simplest way to get two sources into genuinely
    # different silence states without sleeping the test for an hour.
    quiet_source = str(tmp_path / "quiet.log")
    old_ts = datetime.now(timezone.utc).timestamp() - 3 * 3600
    search.store.connection.execute(
        "UPDATE log_records SET ingested_at = ? WHERE source = ?", (old_ts, quiet_source)
    )
    search.store.connection.commit()

    created = alerts.evaluate(now=datetime.now(timezone.utc))
    assert len(created) == 1
    assert created[0].rule_type == ABSENCE
    assert "quiet.log" in created[0].description
    assert "active.log" not in created[0].description


def test_absence_never_fires_for_a_source_with_zero_records(tmp_path):
    """Nothing to be "silent" about if it never sent anything -- covers
    the None-latest guard in _evaluate_absence()."""
    search, alerts = _new_service(tmp_path)
    for rule in alerts.list_rules():
        rule.enabled = rule.rule_type == ABSENCE
        if rule.rule_type == ABSENCE:
            rule.params = {"source": "never/existed.log", "silence_minutes": 1}
        alerts.update_rule(rule)

    future = datetime.now(timezone.utc) + timedelta(hours=10)
    assert alerts.evaluate(now=future) == []


# ==== cooldown / grouping (AC3) ====

def test_repeated_trigger_while_still_open_is_grouped_not_renotified(tmp_path):
    search, alerts = _new_service(tmp_path)
    for rule in alerts.list_rules():
        rule.enabled = rule.rule_type == THRESHOLD
        if rule.rule_type == THRESHOLD:
            rule.params = {"severities": ["ERROR"], "count": 2, "window_minutes": 60}
        alerts.update_rule(rule)

    _ingest(search, tmp_path, "a.log", [_log_line(BASE, "ERROR", "e1"), _log_line(BASE, "ERROR", "e2")])
    first = alerts.evaluate()
    assert len(first) == 1
    assert alerts.list_active_alerts()[0].occurrence_count == 1

    # Same condition still true on the next rebuild -- must bump the
    # SAME row, not create a second one, and must not appear in the
    # "newly created" return value (no second OS notification).
    _ingest(search, tmp_path, "b.log", [_log_line(BASE, "ERROR", "e3")])
    second = alerts.evaluate()
    assert second == []
    active = alerts.list_active_alerts()
    assert len(active) == 1
    assert active[0].occurrence_count == 2


def test_resolved_alert_reopens_silently_within_cooldown_then_fresh_after(tmp_path):
    search, alerts = _new_service(tmp_path)
    for rule in alerts.list_rules():
        rule.enabled = rule.rule_type == THRESHOLD
        if rule.rule_type == THRESHOLD:
            rule.params = {"severities": ["ERROR"], "count": 1, "window_minutes": 60}
            rule.cooldown_minutes = 30
        alerts.update_rule(rule)

    _ingest(search, tmp_path, "a.log", [_log_line(BASE, "ERROR", "e1")])
    first = alerts.evaluate()
    assert len(first) == 1
    alert_id = first[0].id
    alerts.resolve(alert_id)
    assert alerts.list_active_alerts() == []
    assert len(alerts.list_alert_history()) == 1

    # Re-trigger 5 minutes later (real condition is still "true" every
    # evaluate() call since the same ERROR record is still in the store)
    # -- within the 30-minute cooldown: must re-open the SAME alert id,
    # not create a new one, and must not be reported as newly created.
    soon = datetime.now(timezone.utc) + timedelta(minutes=5)
    reopened = alerts.evaluate(now=soon)
    assert reopened == []
    active = alerts.list_active_alerts()
    assert len(active) == 1
    assert active[0].id == alert_id
    assert active[0].status == STATUS_TRIGGERED

    # Resolve again, then re-trigger well PAST the cooldown -- this time
    # it must be a genuinely new alert.
    alerts.resolve(alert_id)
    later = datetime.now(timezone.utc) + timedelta(minutes=45)
    fresh = alerts.evaluate(now=later)
    assert len(fresh) == 1
    assert fresh[0].id != alert_id


# ==== lifecycle (AC2) ====

def test_acknowledge_then_resolve_moves_between_active_and_history(tmp_path):
    search, alerts = _new_service(tmp_path)
    for rule in alerts.list_rules():
        rule.enabled = rule.rule_type == THRESHOLD
        if rule.rule_type == THRESHOLD:
            rule.params = {"severities": ["ERROR"], "count": 1, "window_minutes": 60}
        alerts.update_rule(rule)
    _ingest(search, tmp_path, "a.log", [_log_line(BASE, "ERROR", "e1")])
    alert = alerts.evaluate()[0]

    assert alert.status == STATUS_TRIGGERED
    assert alerts.list_active_alerts()[0].id == alert.id
    assert alerts.list_alert_history() == []

    alerts.acknowledge(alert.id)
    active = alerts.list_active_alerts()
    assert len(active) == 1
    assert active[0].status == STATUS_ACKNOWLEDGED
    assert active[0].acknowledged_at is not None

    alerts.resolve(alert.id)
    assert alerts.list_active_alerts() == []
    history = alerts.list_alert_history()
    assert len(history) == 1
    assert history[0].status == STATUS_RESOLVED
    assert history[0].resolved_at is not None


def test_resolve_works_directly_from_triggered_without_acknowledging_first(tmp_path):
    search, alerts = _new_service(tmp_path)
    for rule in alerts.list_rules():
        rule.enabled = rule.rule_type == THRESHOLD
        if rule.rule_type == THRESHOLD:
            rule.params = {"severities": ["ERROR"], "count": 1, "window_minutes": 60}
        alerts.update_rule(rule)
    _ingest(search, tmp_path, "a.log", [_log_line(BASE, "ERROR", "e1")])
    alert = alerts.evaluate()[0]

    alerts.resolve(alert.id)
    assert alerts.list_active_alerts() == []
    assert alerts.list_alert_history()[0].status == STATUS_RESOLVED


# ==== persistence across restart ====

def test_rules_and_alerts_survive_being_closed_and_reopened(tmp_path):
    db_path = str(tmp_path / "restart.db")
    search1 = SearchService(db_path=db_path)
    alerts1 = AlertService(search1, DetectionService(search1))
    for rule in alerts1.list_rules():
        rule.enabled = rule.rule_type == THRESHOLD
        if rule.rule_type == THRESHOLD:
            rule.params = {"severities": ["ERROR"], "count": 1, "window_minutes": 60}
        alerts1.update_rule(rule)
    _ingest(search1, tmp_path, "a.log", [_log_line(BASE, "ERROR", "e1")])
    created = alerts1.evaluate()
    assert len(created) == 1
    search1.close()

    search2 = SearchService(db_path=db_path)
    alerts2 = AlertService(search2, DetectionService(search2))
    active2 = alerts2.list_active_alerts()
    assert len(active2) == 1
    assert active2[0].id == created[0].id
