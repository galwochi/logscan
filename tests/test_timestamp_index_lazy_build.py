"""Regression tests for the 2026-08-16 (v4.9.17) fix to Gal's report
"Can't choose last hour logs or last 24 hours logs" (2026-08-16, reported
right after v4.9.16/US-15 was delivered).

Root cause: `log_records` has never had an index on `timestamp` -- only
`ingested_at`/`severity`/`source`/`format` (see schema.py's `_DDL`).
`ExplorerView._preset_bounds()` (the "Last 1 hour"/"Last 24 hours"/
"Last 7 days" presets) is the ONLY caller of `SearchService.time_bounds()`
in this codebase, and it calls it SYNCHRONOUSLY on the main/GUI thread
every time the preset combo changes -- unlike the search that follows,
which already runs on SearchWorker's own background thread (v4.9.10).
Without an index, `time_bounds()`'s `SELECT MIN(timestamp), MAX(timestamp)
... ` is a full table scan: instant on the small databases used to build
and test this feature, but real, proportional-to-table-size work on Gal's
actual ~2.8 million record database -- long enough, right on the thread
that draws the window, to make the app appear to not respond to the click
at all. This is the exact same failure shape (and the exact same fix
shape) as v4.9.13/v4.9.14's `idx_log_records_source_line` incident -- see
test_context_lines_index_lazy_build.py for that history.

Fix: `ensure_timestamp_index()` builds `idx_log_records_timestamp` lazily
-- NEVER as part of `_DDL` (which would run it unconditionally,
synchronously, on `connect()`'s very first call, before the window can
even appear -- the exact mistake that broke Gal's launch outright last
time). It's called from `StartupDetectionWorker.run()`, which already
runs on its own background QThread on every startup where
`has_any_records()` is true, so the one-time cost of building this index
over Gal's EXISTING data happens off the main thread. Every launch after
the first one post-upgrade starts with the index already in place.

Run with: python -m pytest tests/test_timestamp_index_lazy_build.py -v
"""

import sqlite3

from logscan_desktop_app._vendored_storage import schema

_INDEX_NAME = "idx_log_records_timestamp"


def _index_exists(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?", (_INDEX_NAME,)
    ).fetchone()
    return row is not None


def test_connect_never_builds_the_timestamp_index(tmp_path):
    """The core regression test: a plain connect() must NOT create this
    index at all, no matter how many times it's called -- it must only
    ever be built explicitly, off the main thread, via
    ensure_timestamp_index()."""
    db_path = str(tmp_path / "no_auto_index.db")
    conn = schema.connect(db_path)
    assert not _index_exists(conn)
    conn.close()

    conn2 = schema.connect(db_path)
    assert not _index_exists(conn2)
    conn2.close()


def test_ensure_timestamp_index_builds_it_when_missing(tmp_path):
    db_path = str(tmp_path / "lazy_build.db")
    conn = schema.connect(db_path)
    assert not _index_exists(conn)

    schema.ensure_timestamp_index(conn)

    assert _index_exists(conn)
    conn.close()


def test_ensure_timestamp_index_is_idempotent_and_does_not_rebuild(tmp_path):
    """A second call, once the index already exists, must be a cheap no-op
    (a single sqlite_master read) -- not a second CREATE INDEX attempt."""
    db_path = str(tmp_path / "idempotent.db")
    conn = schema.connect(db_path)
    schema.ensure_timestamp_index(conn)
    assert _index_exists(conn)

    executed = []
    conn.set_trace_callback(lambda sql: executed.append(sql))
    schema.ensure_timestamp_index(conn)
    conn.set_trace_callback(None)

    assert not any("CREATE INDEX" in sql for sql in executed), (
        "a second ensure_timestamp_index() call must not re-issue CREATE INDEX "
        f"-- statements executed: {executed}"
    )
    conn.close()


def test_ensure_timestamp_index_actually_makes_the_index_usable(tmp_path):
    """Not just "a row exists in sqlite_master" -- confirms SQLite's own
    query planner will actually use the new index for the exact query
    time_bounds() runs."""
    db_path = str(tmp_path / "usable.db")
    conn = schema.connect(db_path)
    schema.ensure_timestamp_index(conn)

    plan_rows = conn.execute(
        "EXPLAIN QUERY PLAN SELECT MIN(timestamp) AS earliest, MAX(timestamp) AS latest "
        "FROM log_records WHERE timestamp IS NOT NULL"
    ).fetchall()
    plan_text = " ".join(str(tuple(r)) for r in plan_rows)
    assert _INDEX_NAME in plan_text, f"query plan doesn't mention the new index: {plan_text}"
    conn.close()
