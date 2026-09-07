"""Regression tests for the 2026-09-07 fix to
`AlertService._evaluate_new_error_type()` (see that method's own
docstring, alert_service.py, and `ensure_new_error_type_alert_index()`'s
own docstring, `_vendored_storage/schema.py`, for the full root-cause
writeup).

Short version: per-clustered-issue lookups (`_group_key_ever_alerted()`,
one query per issue) hit the existing `idx_alerts_group_key (rule_id,
group_key)` index only as a full COVERING-INDEX SCAN, not a SEARCH/seek --
that composite index's leading column (`rule_id`) isn't constrained by a
`group_key`-only query, so SQLite can't binary-search into it. A real
logscan.log Gal sent 2026-09-07 (no accompanying message, ~57 minutes of
sustained batch-import) showed `AlertsEvaluateWorker: computed evaluate()`
climb from 2.680s to 90.716s over that session -- both the number of
clustered issues (one query each) and the size of the `alerts` table
itself (what each query scans through) grow together over a long ingest
session, which is exactly why this degrades roughly monotonically.

Fix, mirroring the exact `ensure_absence_alert_index()`/
`latest_ingested_at_by_source()` precedent (test_absence_alert_index_
lazy_build.py): a dedicated `idx_alerts_group_key_lookup (group_key)`
index, built lazily (never as part of `_DDL`), from
`StartupDetectionWorker.run()` (once per startup, off the main thread)
AND self-healing from `AlertService._evaluate_new_error_type()` itself --
PLUS batching all of a cycle's lookups into one `WHERE group_key IN
(...)` query instead of one query per issue (see test_alert_service.py's
own batching-specific tests for that half).

Run with: python -m pytest tests/test_new_error_type_alert_index_lazy_build.py -v
"""

import sqlite3

from logscan_desktop_app._vendored_storage import schema

_INDEX_NAME = "idx_alerts_group_key_lookup"


def _index_exists(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?", (_INDEX_NAME,)
    ).fetchone()
    return row is not None


def test_connect_never_builds_the_new_error_type_alert_index(tmp_path):
    """The core regression test: a plain connect() must NOT create this
    index at all -- it must only ever be built explicitly, off the main
    thread, via ensure_new_error_type_alert_index()."""
    db_path = str(tmp_path / "no_auto_index.db")
    conn = schema.connect(db_path)
    assert not _index_exists(conn)
    conn.close()

    conn2 = schema.connect(db_path)
    assert not _index_exists(conn2)
    conn2.close()


def test_ensure_new_error_type_alert_index_builds_it_when_missing(tmp_path):
    db_path = str(tmp_path / "lazy_build.db")
    conn = schema.connect(db_path)
    assert not _index_exists(conn)

    schema.ensure_new_error_type_alert_index(conn)

    assert _index_exists(conn)
    conn.close()


def test_ensure_new_error_type_alert_index_is_idempotent_and_does_not_rebuild(tmp_path):
    """A second call, once the index already exists, must be a cheap no-op
    (a single sqlite_master read) -- not a second CREATE INDEX attempt."""
    db_path = str(tmp_path / "idempotent.db")
    conn = schema.connect(db_path)
    schema.ensure_new_error_type_alert_index(conn)
    assert _index_exists(conn)

    executed = []
    conn.set_trace_callback(lambda sql: executed.append(sql))
    schema.ensure_new_error_type_alert_index(conn)
    conn.set_trace_callback(None)

    assert not any("CREATE INDEX" in sql for sql in executed), (
        "a second ensure_new_error_type_alert_index() call must not re-issue CREATE INDEX "
        f"-- statements executed: {executed}"
    )
    conn.close()


def test_ensure_new_error_type_alert_index_actually_makes_a_seek_not_a_scan(tmp_path):
    """Not just "a row exists in sqlite_master" -- confirms SQLite's own
    query planner uses this as a SEARCH/seek (not merely a full covering
    SCAN, which is what the existing (rule_id, group_key) index alone
    produces for a group_key-only query) for the exact query shape
    `_group_keys_ever_alerted()` runs, matching the real EXPLAIN QUERY
    PLAN evidence this fix is based on."""
    db_path = str(tmp_path / "usable.db")
    conn = schema.connect(db_path)
    schema.ensure_new_error_type_alert_index(conn)

    plan_rows = conn.execute(
        "EXPLAIN QUERY PLAN SELECT DISTINCT group_key FROM alerts WHERE group_key IN (?,?)",
        ("a", "b"),
    ).fetchall()
    plan_text = " ".join(str(tuple(r)) for r in plan_rows)
    assert _INDEX_NAME in plan_text, f"query plan doesn't mention the new index: {plan_text}"
    assert "SEARCH" in plan_text and "COVERING INDEX" in plan_text, (
        f"query plan doesn't use the new index as a covering seek: {plan_text}"
    )
    conn.close()


def test_without_the_new_index_the_same_query_is_only_a_full_scan(tmp_path):
    """Negative control: confirms the ORIGINAL (rule_id, group_key) index
    alone -- without this fix -- really does plan as a full scan, not a
    seek, for a group_key-only query. Proves the root-cause claim, not
    just the fix's own effect."""
    db_path = str(tmp_path / "without_fix.db")
    conn = schema.connect(db_path)
    # Deliberately do NOT call ensure_new_error_type_alert_index() here --
    # only the pre-existing (rule_id, group_key) index from _DDL applies.
    plan_rows = conn.execute(
        "EXPLAIN QUERY PLAN SELECT DISTINCT group_key FROM alerts WHERE group_key IN (?,?)",
        ("a", "b"),
    ).fetchall()
    plan_text = " ".join(str(tuple(r)) for r in plan_rows)
    assert "SCAN" in plan_text
    assert "SEARCH" not in plan_text, f"expected a full scan without the fix, got: {plan_text}"
    conn.close()
