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
import threading
import time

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


# US-62 (2026-08-26, v4.9.85): two ContextLinesWorker threads, each with its
# own connection to the SAME on-disk database (exactly how production
# actually calls this -- see context_lines_worker.py), used to both pay the
# full index-build cost when their row clicks landed close together, because
# each one's cheap sqlite_master pre-check could pass before the other had
# committed. Confirmed directly from Gal's own live logscan.log: the same
# index built twice back to back, ~0.2s apart, each logged at ~214.5-214.7s.
# These tests confirm the new per-db-path lock actually prevents the SECOND
# concurrent caller from ever reaching CREATE INDEX at all, rather than just
# trusting the (already-tested) "IF NOT EXISTS" no-crash behavior above.


def test_context_lines_index_lock_is_shared_across_connections_to_the_same_db_path(tmp_path):
    db_path = str(tmp_path / "shared_lock.db")
    conn_a = schema.connect(db_path)
    conn_b = schema.connect(db_path)
    try:
        assert schema._context_lines_index_lock_for(conn_a) is schema._context_lines_index_lock_for(conn_b)
    finally:
        conn_a.close()
        conn_b.close()


def test_context_lines_index_lock_is_separate_for_different_db_paths(tmp_path):
    conn_a = schema.connect(str(tmp_path / "db_a.db"))
    conn_b = schema.connect(str(tmp_path / "db_b.db"))
    try:
        assert schema._context_lines_index_lock_for(conn_a) is not schema._context_lines_index_lock_for(conn_b)
    finally:
        conn_a.close()
        conn_b.close()


def test_concurrent_ensure_context_lines_index_calls_build_it_only_once(tmp_path):
    """The core US-62 regression test: two threads, two separate connections
    to the same on-disk db, both calling ensure_context_lines_index() while
    the FIRST one's build is still in flight -- the SECOND must never reach
    CREATE INDEX at all (it waits on the lock, then finds the index already
    built), not just avoid crashing.

    sqlite3.Connection is an immutable C type -- monkeypatching its
    `execute` method directly isn't possible (`monkeypatch.setattr` raises
    TypeError). A small subclass with an instrumented `execute()`,
    constructed via `sqlite3.connect(..., factory=...)`, gets the same
    effect: every real call still runs against the same on-disk file
    (schema already applied via a throwaway `schema.connect()` first), but
    lets this test detect and delay the specific CREATE INDEX statement."""
    db_path = str(tmp_path / "concurrent.db")
    schema.connect(db_path).close()  # apply schema once; nothing else needed from this connection

    create_index_calls = []

    class _SlowConnection(sqlite3.Connection):
        def execute(self, sql, *args, **kwargs):  # noqa: D102 - test instrumentation
            if "CREATE INDEX IF NOT EXISTS idx_log_records_source_line" in sql:
                create_index_calls.append(self)
                # Simulate the real, slow build Gal's machine actually sees --
                # long enough that a second call starting ~50ms later is
                # guaranteed to still find this one in flight.
                time.sleep(0.3)
            return super().execute(sql, *args, **kwargs)

    conn_a = sqlite3.connect(db_path, factory=_SlowConnection, timeout=30, check_same_thread=False)
    conn_b = sqlite3.connect(db_path, factory=_SlowConnection, timeout=30, check_same_thread=False)

    errors = []

    def run(conn):
        try:
            schema.ensure_context_lines_index(conn)
        except Exception as exc:  # pragma: no cover - surfaced via `errors`
            errors.append(exc)

    thread_a = threading.Thread(target=run, args=(conn_a,))
    thread_a.start()
    time.sleep(0.05)  # let thread_a pass its pre-check and enter the slow CREATE INDEX
    thread_b = threading.Thread(target=run, args=(conn_b,))
    thread_b.start()

    thread_a.join(timeout=5)
    thread_b.join(timeout=5)

    assert not errors, f"ensure_context_lines_index raised: {errors}"
    assert not thread_a.is_alive() and not thread_b.is_alive(), "a thread never finished -- possible deadlock"
    assert len(create_index_calls) == 1, (
        "the index was built more than once concurrently -- the per-db-path lock "
        f"did not prevent the redundant build (CREATE INDEX executed {len(create_index_calls)} times)"
    )
    assert _index_exists(conn_a)

    conn_a.close()
    conn_b.close()
