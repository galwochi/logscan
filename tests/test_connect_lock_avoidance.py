"""Regression tests for the 2026-08-16 (v4.9.12) "more resilient solution
for the db locks" fix (AC per Gal, after v4.9.11's longer busy_timeout
still wasn't enough for him in practice).

Real evidence this was needed, from TWO separate sources in the same
session, both landing on the exact same line:

1. Gal's own PyCharm debugger screenshot: a StoreWorker's brand-new
   connection stopped dead at `connect, schema.py:185` with "database is
   locked" showing in the debugger's variables panel, called from
   store_worker.py -> search_service.py -> store.py -> schema.py. Line 185
   (pre-fix) was `conn.execute("PRAGMA auto_vacuum=INCREMENTAL")`.
2. His logscan.log from the same session: even with v4.9.11's 120s
   busy_timeout in place, `_run_search: full filter->search->render cycle
   took 134.324s` before genuinely failing with "database is locked" --
   134s > 120s, so a real search once again wasn't just slow, it FAILED,
   under heavy concurrent load (several 50MB+ files plus one 208MB file
   all importing at once, WAL grown to 373.4MB).

Root cause (confirmed directly, see the two "before"/"after" tests below):
`schema.connect()` used to run `PRAGMA auto_vacuum=INCREMENTAL` and
`INSERT OR IGNORE INTO schema_meta (...)` UNCONDITIONALLY on every single
call -- i.e. on every search, every store, every startup check. Both are
writes (a PRAGMA that changes a persisted mode counts as one; INSERT OR
IGNORE has to attempt the write before it can find out it's a no-op), so
both need SQLite's single writer lock -- even though, after the very
first connection ever made to a given .db file, BOTH are guaranteed
no-ops forever (auto_vacuum's mode never needs changing again;
schema_version's row, once written, never changes). Every one of Gal's
searches and stores was fighting over this same entirely avoidable lock,
on top of whatever real contention a concurrent write actually needed.

Fixed: connect() now reads the current value/checks for the existing row
FIRST (a plain read, verified below to need no lock at all, even while
another connection holds the write lock) and only performs the write when
it's genuinely still needed -- i.e. at most once per .db file, ever, not
once per connection. v4.9.11's longer busy_timeout (bumped again here, to
300s) remains in place as a safety net for genuine remaining contention
(the actual record-insert commits), not as the primary fix.

These tests use real, file-backed databases (tmp_path, not ":memory:") --
this whole class of bug has no meaning for an in-memory, single-
connection-only database.

v4.9.150 (2026-09-07) adds two more tests, covering connect()'s new
per-segment timing breakdown -- see that function's own docstring for the
real evidence that motivated it (SearchWorker's "SearchService()
construction took" diagnostic, from v4.9.148, has since logged two
genuinely large numbers -- 12.324s and 28.285s -- each ending almost
exactly when a concurrent add_records() insert finished, with no way to
tell which of connect()'s several statements actually ate that time).

Run with: python -m pytest tests/test_connect_lock_avoidance.py -v
"""

import logging
import re
import sqlite3
import threading
import time

from logscan_desktop_app._vendored_storage import schema


def _hold_write_lock(db_path, ready_evt, release_evt):
    """Runs on a background thread: opens its own connection, takes a real
    BEGIN IMMEDIATE write lock (the same kind a StoreWorker mid-commit
    holds), signals `ready_evt` once it has it, then waits for
    `release_evt` before committing/releasing -- lets the test control
    exactly how long the lock is held."""
    conn = sqlite3.connect(db_path, timeout=30)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("INSERT INTO log_records "
                  "(id, severity, source, message, raw_line, format, redacted_fields, tags, "
                  " file_offset, line_number, ingested_at, stored_at) "
                  "VALUES ('lock-holder-probe', 'INFO', 'x', 'm', 'r', 'fmt', '[]', '[]', 0, 0, 0, 0)")
    ready_evt.set()
    release_evt.wait()
    conn.commit()
    conn.close()


def test_a_second_connect_on_an_already_initialized_db_never_waits_for_a_concurrent_writer(tmp_path):
    """The direct proof of the fix: once a .db file has been connect()-ed
    to even once (schema + auto_vacuum + schema_version already settled),
    every LATER connect() -- exactly what every new search and every new
    store does -- must complete instantly, even while another connection
    holds the real write lock. Before the fix, this same scenario is what
    made Gal's StoreWorker connections and SearchWorker connections both
    fail/hang on "database is locked", on ordinary, everyday concurrent
    ingestion, not just extreme edge cases."""
    db_path = str(tmp_path / "already_initialized.db")
    schema.connect(db_path).close()  # first-ever connect -- allowed to do real setup work

    ready = threading.Event()
    release = threading.Event()
    holder = threading.Thread(target=_hold_write_lock, args=(db_path, ready, release))
    holder.start()
    ready.wait(timeout=5)
    assert ready.is_set(), "test setup failed: lock-holder thread never acquired its lock"

    try:
        started = time.perf_counter()
        conn = schema.connect(db_path)
        elapsed = time.perf_counter() - started
        conn.close()
    finally:
        release.set()
        holder.join(timeout=5)

    assert elapsed < 0.5, (
        f"connect() on an already-initialized db took {elapsed:.3f}s while a writer held the lock -- "
        "it should need no lock at all in this case, not wait for one"
    )


def _spy_on_executed_sql(monkeypatch):
    """sqlite3.Connection is an immutable C type -- its methods can't be
    monkeypatched directly. `set_trace_callback()` is sqlite3's own
    built-in hook for exactly this: it's invoked with the literal SQL text
    of every statement executed on a connection. Patches schema.sqlite3.
    connect() to register this on every connection it opens from here on,
    and returns the shared list every one of those statements gets
    appended to."""
    executed_sql = []
    real_connect = sqlite3.connect

    def spy_connect(path, *args, **kwargs):
        conn = real_connect(path, *args, **kwargs)
        conn.set_trace_callback(executed_sql.append)
        return conn

    monkeypatch.setattr(schema.sqlite3, "connect", spy_connect)
    return executed_sql


def test_auto_vacuum_pragma_is_not_reset_once_already_incremental(tmp_path, monkeypatch):
    """Narrower unit-level proof for the auto_vacuum half of the fix:
    confirms the SET form ('PRAGMA auto_vacuum=INCREMENTAL') is only ever
    issued on the very FIRST connect() against a given db file, never on
    a second one."""
    db_path = str(tmp_path / "auto_vacuum_once.db")
    schema.connect(db_path).close()  # first connect -- SET is expected here (not spied on)

    executed_sql = _spy_on_executed_sql(monkeypatch)
    schema.connect(db_path).close()  # second connect -- SET must NOT be re-issued

    set_calls = [sql for sql in executed_sql if "auto_vacuum=INCREMENTAL" in sql]
    assert set_calls == [], (
        f"'PRAGMA auto_vacuum=INCREMENTAL' was re-issued on a second connect() ({set_calls}) -- "
        "this is the exact avoidable write that caused real 'database is locked' failures"
    )


def test_schema_version_insert_is_not_reattempted_once_already_present(tmp_path, monkeypatch):
    """Same proof, for the schema_meta/schema_version half of the fix."""
    db_path = str(tmp_path / "schema_version_once.db")
    schema.connect(db_path).close()  # first connect -- INSERT is expected here (not spied on)

    executed_sql = _spy_on_executed_sql(monkeypatch)
    schema.connect(db_path).close()  # second connect -- INSERT must NOT be reattempted

    insert_calls = [sql for sql in executed_sql if "INSERT OR IGNORE INTO schema_meta" in sql]
    assert insert_calls == [], (
        f"'INSERT OR IGNORE INTO schema_meta' was re-attempted on a second connect() ({insert_calls}) -- "
        "this is the second avoidable write that caused real 'database is locked' failures"
    )


def test_a_genuinely_fresh_database_still_gets_correctly_initialized(tmp_path):
    """Guards against the fix breaking the fresh-database path: a brand
    new .db file must still end up with auto_vacuum=INCREMENTAL and a
    recorded schema_version, exactly as before -- the fix only skips the
    writes when they're already correct, it must never skip real setup."""
    db_path = str(tmp_path / "fresh.db")
    conn = schema.connect(db_path)
    try:
        auto_vacuum = conn.execute("PRAGMA auto_vacuum").fetchone()[0]
        assert auto_vacuum == 2, "a fresh database must still end up with auto_vacuum=INCREMENTAL"

        version_row = conn.execute(
            "SELECT value FROM schema_meta WHERE key = 'schema_version'"
        ).fetchone()
        assert version_row is not None, "a fresh database must still get its schema_version row written"
        assert version_row["value"] == str(schema.SCHEMA_VERSION)
    finally:
        conn.close()


# ==== v4.9.150: connect() now times each of its own internal segments,
# logging ONE consolidated breakdown -- but only when the whole call
# genuinely takes long enough to matter -- see connect()'s own docstring
# for the real-evidence writeup this exists to close out (Gal's own
# logscan.log: "SearchService() construction took" 12.324s/28.285s, each
# ending almost exactly when a concurrent add_records() insert finished,
# with no way to tell WHICH of connect()'s several statements actually ate
# that time from that single number alone). ====

def test_fast_connect_does_not_log_a_breakdown(tmp_path, caplog):
    """The ordinary (fast) case must stay exactly as quiet as every other
    purely-additive diagnostic in this project (thread scheduling delay,
    SearchService() construction time, signal delivery delay) -- this
    guards against the new instrumentation becoming log spam on every
    single connect() call, which happens on every search, every
    context_lines lookup, every ranked-issues/alerts/dashboard fetch."""
    db_path = str(tmp_path / "fast_connect.db")
    caplog.set_level(logging.INFO, logger="logscan.logscan_desktop_app._vendored_storage.schema")
    caplog.clear()

    schema.connect(db_path).close()  # first-ever connect -- does real setup work, still fast
    schema.connect(db_path).close()  # second connect -- the ordinary, already-initialized case

    matches = [r for r in caplog.records if r.message.startswith("connect: took")]
    assert matches == [], f"connect() logged a slow-call breakdown despite being fast: {matches}"


def test_slow_connect_logs_a_consolidated_per_segment_breakdown(tmp_path, monkeypatch, caplog):
    """Confirms the new breakdown actually fires, and names the real slow
    segment, when connect() genuinely takes long enough to matter. Rather
    than guess which of connect()'s several real statements to force slow
    (a real held-open-writer benchmark against this exact function did NOT
    reproduce any blocking at this project's own sandbox scale -- see
    connect()'s own docstring), this makes ONE segment
    (`_checkpoint_if_wal_already_bloated`) genuinely take real wall-clock
    time, and confirms the resulting log line both fires and correctly
    attributes the delay to that segment specifically -- proving the
    breakdown mechanism itself is correct and will name the real culprit
    whichever segment turns out to be slow on Gal's own machine."""
    db_path = str(tmp_path / "slow_connect.db")
    schema.connect(db_path).close()  # first connect -- establish the schema for real

    def _slow_fake(conn, db_path):
        time.sleep(1.2)

    monkeypatch.setattr(schema, "_checkpoint_if_wal_already_bloated", _slow_fake)
    caplog.set_level(logging.WARNING, logger="logscan.logscan_desktop_app._vendored_storage.schema")
    caplog.clear()

    conn = schema.connect(db_path, check_wal_bloat=True)
    conn.close()

    matches = [r for r in caplog.records if r.message.startswith("connect: took")]
    assert len(matches) == 1, f"expected exactly one consolidated breakdown line, got {matches}"
    message = matches[0].message

    total_match = re.search(r"connect: took ([\d.]+)s total", message)
    assert total_match is not None
    assert float(total_match.group(1)) > 1.0, "the logged total must reflect the real >1s delay"

    wal_bloat_match = re.search(r"wal_bloat_check=([\d.]+)s", message)
    assert wal_bloat_match is not None
    assert float(wal_bloat_match.group(1)) > 1.0, (
        "the breakdown must attribute the delay to the segment that was actually slow "
        "(wal_bloat_check), not just report an unattributed total"
    )

    # Every other segment named in the breakdown must still be present and
    # small -- confirms this is a genuine per-segment breakdown, not just
    # the total repeated under different labels.
    for label in ("open", "auto_vacuum", "journal_mode", "synchronous+foreign_keys",
                  "executescript(DDL)", "automerge", "schema_version",
                  "column_backfills", "commit"):
        segment_match = re.search(rf"{re.escape(label)}=([\d.]+)s", message)
        assert segment_match is not None, f"breakdown is missing the {label!r} segment"
        assert float(segment_match.group(1)) < 1.0, (
            f"segment {label!r} unexpectedly slow ({segment_match.group(1)}s) -- "
            "only wal_bloat_check was made artificially slow in this test"
        )


def test_busy_timeout_was_increased_again_for_v4_9_12(monkeypatch):
    """v4.9.11 shipped with 120s; Gal's own logscan.log from the very next
    session showed a real search taking 134.324s before genuinely failing
    -- 120s wasn't quite enough margin under heavy concurrent load. This
    just confirms the constant was actually raised, as defense in depth
    alongside the lock-avoidance fix above (which addresses the far more
    common, entirely avoidable cause -- this timeout is now purely a
    safety net for genuine remaining contention)."""
    assert schema._BUSY_TIMEOUT_SECONDS >= 300.0
    assert schema._BUSY_TIMEOUT_SECONDS > 134.324, (
        "must comfortably exceed the real 134.324s failure seen in Gal's own logscan.log"
    )
