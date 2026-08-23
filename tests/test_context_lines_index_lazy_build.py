"""Regression tests for the 2026-08-16 (v4.9.14) EMERGENCY fix to v4.9.13's
own "same UI not responding issue" fix.

v4.9.13 added a new composite index, idx_log_records_source_line, to make
context_lines() fast (see that version's own writeup). It put the
`CREATE INDEX IF NOT EXISTS` statement directly in schema.py's `_DDL`
block, which `connect()` runs UNCONDITIONALLY on every single call --
including the very first one, made synchronously on the main thread,
before MainWindow's window is ever shown (`MainWindow.__init__` builds
`self.search_service = SearchService(...)` directly -- the `lazy=`
parameter only defers building Explorer/Issues/Alerts' VIEWS, not this
call itself). Building a brand-new index over an already-large table is
real, proportional-to-table-size work with no way to show progress or
stay responsive while it runs -- and it ran BEFORE the window could
appear at all.

Real evidence, from Gal directly, within minutes of v4.9.13 being pushed:
"from some reason the UI fails to open" followed by his own
KeyboardInterrupt traceback, landing exactly on
`conn.executescript(_DDL)` in `schema.py`'s `connect()` -- and THREE
separate launch attempts in his logscan.log (17:04:03, 17:05:02, 17:07:17),
each producing zero further log output after the startup WAL checkpoint
line, meaning each one hung at the same spot until he force-quit it. His
WAL file had grown to 1400.1MB by this point -- roughly 3x larger than
the WAL size used to justify v4.9.13's "a few seconds, one time" estimate
via a synthetic Linux benchmark, which badly underestimated the real cost
on his actual (much larger, much slower) real machine.

Fixed: the index is no longer part of `_DDL` at all (see schema.py's own
comment, right where the line used to be). A new function,
`ensure_context_lines_index()`, builds it lazily -- checked (cheap) and
built (potentially slow, but only when genuinely missing) -- and is
called ONLY from `ContextLinesWorker.run()` (context_lines_worker.py),
which already runs on its own background QThread, consumed via a nested
QEventLoop that keeps the window responsive no matter how long the
underlying work takes -- the exact mechanism v4.9.13 built for
context_lines() itself. This means the index build can never again block
the window from appearing, at any database size, on any machine.

Run with: python -m pytest tests/test_context_lines_index_lazy_build.py -v
"""

import sqlite3

from logscan_desktop_app._vendored_storage import schema

_INDEX_NAME = "idx_log_records_source_line"


def _index_exists(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?", (_INDEX_NAME,)
    ).fetchone()
    return row is not None


def test_connect_never_builds_the_context_lines_index(tmp_path):
    """The core regression test: a plain connect() -- the exact call that
    used to hang Gal's launch -- must NOT create this index at all, no
    matter how many times it's called."""
    db_path = str(tmp_path / "no_auto_index.db")
    conn = schema.connect(db_path)
    assert not _index_exists(conn)
    conn.close()

    # A second connect() (the "every subsequent launch" case) must also
    # never create it -- this index is opt-in only, via
    # ensure_context_lines_index(), never a side effect of connect() itself.
    conn2 = schema.connect(db_path)
    assert not _index_exists(conn2)
    conn2.close()


def test_ensure_context_lines_index_builds_it_when_missing(tmp_path):
    db_path = str(tmp_path / "lazy_build.db")
    conn = schema.connect(db_path)
    assert not _index_exists(conn)

    schema.ensure_context_lines_index(conn)

    assert _index_exists(conn)
    conn.close()


def test_ensure_context_lines_index_is_idempotent_and_does_not_rebuild(tmp_path, monkeypatch):
    """A second call, once the index already exists, must be a cheap no-op
    (a single sqlite_master read) -- not a second CREATE INDEX attempt.
    Verified via SQLite's own set_trace_callback (same technique
    test_connect_lock_avoidance.py uses), not just timing."""
    db_path = str(tmp_path / "idempotent.db")
    conn = schema.connect(db_path)
    schema.ensure_context_lines_index(conn)
    assert _index_exists(conn)

    executed = []
    conn.set_trace_callback(lambda sql: executed.append(sql))
    schema.ensure_context_lines_index(conn)
    conn.set_trace_callback(None)

    assert not any("CREATE INDEX" in sql for sql in executed), (
        "a second ensure_context_lines_index() call must not re-issue CREATE INDEX "
        f"-- statements executed: {executed}"
    )
    conn.close()


def test_ensure_context_lines_index_actually_makes_the_index_usable(tmp_path):
    """Not just "a row exists in sqlite_master" -- confirms SQLite's own
    query planner will actually use the new index for the exact query
    context_lines() runs, via EXPLAIN QUERY PLAN."""
    db_path = str(tmp_path / "usable.db")
    conn = schema.connect(db_path)
    schema.ensure_context_lines_index(conn)

    plan_rows = conn.execute(
        "EXPLAIN QUERY PLAN SELECT * FROM log_records WHERE source = ? AND line_number BETWEEN ? AND ? "
        "ORDER BY line_number, rowid",
        ("some/file.log", 100, 400),
    ).fetchall()
    plan_text = " ".join(str(tuple(r)) for r in plan_rows)
    assert _INDEX_NAME in plan_text, f"query plan doesn't mention the new index: {plan_text}"
    conn.close()
