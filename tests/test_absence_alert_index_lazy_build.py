"""Regression tests for the 2026-08-31 follow-up fix to
`latest_ingested_at_by_source()`'s own N+1 fix (see that function's own
docstring, search_service.py, and `ensure_absence_alert_index()`'s own
docstring, `_vendored_storage/schema.py`, for the full root-cause
writeup).

Short version: batching the Absence/silence alert rule's per-source
queries into one `SELECT source, MAX(ingested_at) FROM log_records GROUP
BY source` (the earlier fix, already on Gal's machine as of v4.9.107)
eliminated the "roughly 1000 queries per evaluation cycle" problem, but a
SECOND real logscan.log Gal sent, captured AFTER that fix was already
running, showed the single batched query itself still taking 149.839s
against his real ~6.8 million row table, with no concurrent ingest
running at the time -- dragging one `AlertsEvaluateWorker.evaluate()`
cycle out to 186.283s. Root cause, confirmed via `EXPLAIN QUERY PLAN`:
the existing `idx_log_records_source` index lets SQLite group by source
without a separate sort, but `ingested_at` isn't in that index, so
computing MAX(ingested_at) per group still needs a real table-row lookup
for every row. A genuine covering index on `(source, ingested_at)` lets
SQLite answer the whole query straight from the index, touching the
`log_records` table not at all.

Fix: `ensure_absence_alert_index()` builds
`idx_log_records_source_ingested` (source, ingested_at) lazily -- NEVER
as part of `_DDL` (the v4.9.13/v4.9.14 "never build a new index
synchronously on the startup path" lesson this whole family of fixes
follows). Called from `StartupDetectionWorker.run()` (once per startup,
off the main thread) AND defensively from
`latest_ingested_at_by_source()` itself (self-healing, cheap once the
index already exists).

Run with: python -m pytest tests/test_absence_alert_index_lazy_build.py -v
"""

import sqlite3
import time
from datetime import datetime

from logscan_desktop_app._vendored_storage import schema
from logscan_desktop_app.ingest_pipeline import ingest_file
from logscan_desktop_app.search_service import SearchService

_INDEX_NAME = "idx_log_records_source_ingested"
_BASE = datetime(2026, 8, 31, 9, 0, 0)


def _write_log(tmp_path, filename, message):
    path = tmp_path / filename
    ts = _BASE.strftime("%Y-%m-%d %H:%M:%S,000")
    path.write_text(f"{ts} INFO - {message}\n", encoding="utf-8")
    return str(path)


def _index_exists(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?", (_INDEX_NAME,)
    ).fetchone()
    return row is not None


def test_connect_never_builds_the_absence_alert_index(tmp_path):
    """The core regression test: a plain connect() must NOT create this
    index at all -- it must only ever be built explicitly, off the main
    thread, via ensure_absence_alert_index()."""
    db_path = str(tmp_path / "no_auto_index.db")
    conn = schema.connect(db_path)
    assert not _index_exists(conn)
    conn.close()

    conn2 = schema.connect(db_path)
    assert not _index_exists(conn2)
    conn2.close()


def test_ensure_absence_alert_index_builds_it_when_missing(tmp_path):
    db_path = str(tmp_path / "lazy_build.db")
    conn = schema.connect(db_path)
    assert not _index_exists(conn)

    schema.ensure_absence_alert_index(conn)

    assert _index_exists(conn)
    conn.close()


def test_ensure_absence_alert_index_is_idempotent_and_does_not_rebuild(tmp_path):
    """A second call, once the index already exists, must be a cheap no-op
    (a single sqlite_master read) -- not a second CREATE INDEX attempt."""
    db_path = str(tmp_path / "idempotent.db")
    conn = schema.connect(db_path)
    schema.ensure_absence_alert_index(conn)
    assert _index_exists(conn)

    executed = []
    conn.set_trace_callback(lambda sql: executed.append(sql))
    schema.ensure_absence_alert_index(conn)
    conn.set_trace_callback(None)

    assert not any("CREATE INDEX" in sql for sql in executed), (
        "a second ensure_absence_alert_index() call must not re-issue CREATE INDEX "
        f"-- statements executed: {executed}"
    )
    conn.close()


def test_ensure_absence_alert_index_actually_makes_the_index_a_covering_scan(tmp_path):
    """Not just "a row exists in sqlite_master" -- confirms SQLite's own
    query planner uses this as a COVERING index for the exact query
    latest_ingested_at_by_source() runs (i.e. never touches the
    log_records table itself), matching the real EXPLAIN QUERY PLAN
    evidence this fix is based on."""
    db_path = str(tmp_path / "usable.db")
    conn = schema.connect(db_path)
    schema.ensure_absence_alert_index(conn)

    plan_rows = conn.execute(
        "EXPLAIN QUERY PLAN SELECT source, MAX(ingested_at) AS latest "
        "FROM log_records GROUP BY source"
    ).fetchall()
    plan_text = " ".join(str(tuple(r)) for r in plan_rows)
    assert _INDEX_NAME in plan_text, f"query plan doesn't mention the new index: {plan_text}"
    assert "COVERING INDEX" in plan_text, (
        f"query plan uses the index but not as a covering scan (still touches the table): {plan_text}"
    )
    conn.close()


def test_latest_ingested_at_by_source_builds_the_index_itself_if_missing(tmp_path):
    """Self-healing coverage: latest_ingested_at_by_source() must build
    the index on its own if StartupDetectionWorker hasn't had a turn yet
    -- not just rely on being called after StartupDetectionWorker."""
    db_path = str(tmp_path / "self_heal.db")
    service = SearchService(db_path=db_path)
    assert not _index_exists(service.store.connection)

    result = service.latest_ingested_at_by_source()

    assert result == {}
    assert _index_exists(service.store.connection)


def test_latest_ingested_at_by_source_returns_correct_values_with_the_index(tmp_path):
    """Correctness, not just plan shape -- the index must not change the
    actual answer: each source's real, watcher-observed latest
    ingested_at, same contract as before this fix. Uses real ingestion
    (ingest_file()/add_records()), same pattern as test_alert_service.py
    -- ingested_at is real wall-clock time at ingest, never fabricated,
    so two sources are told apart by ingesting them a beat apart."""
    db_path = str(tmp_path / "correctness.db")
    service = SearchService(db_path=db_path)

    app_path = _write_log(tmp_path, "app.log", "first message")
    service.add_records(ingest_file(app_path).records)
    before_second = time.time()
    time.sleep(0.05)
    other_path = _write_log(tmp_path, "other.log", "second message")
    service.add_records(ingest_file(other_path).records)

    result = service.latest_ingested_at_by_source()

    assert set(result.keys()) == {app_path, other_path}
    assert result[app_path] < before_second
    assert result[other_path] > before_second
