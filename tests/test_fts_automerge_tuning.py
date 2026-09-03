"""Regression tests for the 2026-08-24 (v4.9.72) FTS5 automerge-tuning fix
(AC per Gal, repeated live: "still slow storing", confirmed against his own
py-spy dumps showing `insert_many` as `(active)` -- CPU-bound, not
`(idle)`/disk-blocked -- during his real ~2.7GB Zeek conn.log import, plus
his own logscan.log showing periodic 13-17s store spikes riding on top of a
steadier ~7-11s baseline).

Root cause, isolated via a controlled benchmark BEFORE touching production
code (same schema -- same 6 indexes, same `log_records_fts` FTS5 table +
AFTER-INSERT triggers -- and the same 20,000-row chunk size as the real
ingest path): the spikes are FTS5 "automerge" events. FTS5 writes to
append-only internal segments; once 4+ accumulate (SQLite's own default
automerge threshold), it automatically merges them -- real, CPU-bound work
bunched into whichever single `insert_many()` call happens to trigger it.
Raising the threshold to 16 eliminated every >3s spike over a 1,000,000-row
benchmark run (vs. one clear 4.47s spike at the default of 4), with no
measurable change to steady-state chunk cost. A much bigger `cache_size` +
`mmap_size` was also tried and had no meaningful effect (confirms this is
CPU-bound tokenization/merge work, not disk-cache-bound) -- and a *lower*
automerge (1) made things measurably worse. See schema.py's own
`_FTS_AUTOMERGE_TARGET` comment for the full writeup.

Fixed: `schema.connect()` now reads the current automerge value from
`log_records_fts_config` FIRST and only issues the
`INSERT INTO log_records_fts(log_records_fts, rank) VALUES('automerge', N)`
config write when it's not already at the target -- same avoidable-lock
idiom as the auto_vacuum/schema_version checks in the same function (see
test_connect_lock_avoidance.py), since this config write also needs
SQLite's single writer lock, and (like those two) is a persistent,
whole-database-file setting stored in a shadow table, not something that
needs re-setting on every connection.

Run with: python -m pytest tests/test_fts_automerge_tuning.py -v
"""

import sqlite3

from logscan_desktop_app._vendored_storage import schema


def _spy_on_executed_sql(monkeypatch):
    """sqlite3.Connection is an immutable C type -- its methods can't be
    monkeypatched directly. `set_trace_callback()` is sqlite3's own
    built-in hook for exactly this: it's invoked with the literal SQL text
    of every statement executed on a connection. Patches schema.sqlite3.
    connect() to register this on every connection it opens from here on,
    and returns the shared list every one of those statements gets
    appended to. (Same helper as test_connect_lock_avoidance.py -- kept
    duplicated rather than shared to keep each test file independently
    readable, matching this project's existing convention.)"""
    executed_sql = []
    real_connect = sqlite3.connect

    def spy_connect(path, *args, **kwargs):
        conn = real_connect(path, *args, **kwargs)
        conn.set_trace_callback(executed_sql.append)
        return conn

    monkeypatch.setattr(schema.sqlite3, "connect", spy_connect)
    return executed_sql


def test_a_fresh_database_gets_automerge_set_to_the_target_value(tmp_path):
    """A brand new .db file must end up with automerge tuned to
    schema._FTS_AUTOMERGE_TARGET (16, not SQLite's own default of 4) --
    the whole point of this fix."""
    db_path = str(tmp_path / "fresh.db")
    conn = schema.connect(db_path)
    try:
        automerge = conn.execute(
            "SELECT v FROM log_records_fts_config WHERE k = 'automerge'"
        ).fetchone()
        assert automerge is not None, "automerge must be explicitly configured, not left at the default"
        assert automerge[0] == schema._FTS_AUTOMERGE_TARGET
    finally:
        conn.close()


def test_automerge_config_write_is_not_reissued_once_already_at_target(tmp_path, monkeypatch):
    """Narrower unit-level proof, same shape as
    test_auto_vacuum_pragma_is_not_reset_once_already_incremental: the
    config INSERT is only ever issued on the very FIRST connect() against
    a given db file, never on a second one -- this write needs the same
    writer lock a real store's commit needs, so re-issuing it on every
    connect() would reintroduce exactly the kind of avoidable contention
    v4.9.12's auto_vacuum/schema_version fix already eliminated for the
    other two persistent settings."""
    db_path = str(tmp_path / "automerge_once.db")
    schema.connect(db_path).close()  # first connect -- config write is expected here (not spied on)

    executed_sql = _spy_on_executed_sql(monkeypatch)
    schema.connect(db_path).close()  # second connect -- config write must NOT be reissued

    automerge_writes = [
        sql for sql in executed_sql
        if "INSERT INTO log_records_fts" in sql and "automerge" in sql
    ]
    assert automerge_writes == [], (
        f"the automerge config INSERT was re-issued on a second connect() ({automerge_writes}) -- "
        "this is an avoidable write that needs the same writer lock a real store commit needs"
    )


def test_an_existing_database_with_a_different_automerge_value_gets_corrected(tmp_path):
    """If a database was ever set to some other automerge value (e.g. by
    hand, or by a future experiment), the next connect() must correct it
    back to the target -- the read-first check compares VALUES, not just
    presence of the config row."""
    db_path = str(tmp_path / "wrong_value.db")
    schema.connect(db_path).close()  # initializes the db, sets automerge to the target

    # Simulate some other value having been set (e.g. manually, or by an
    # older build) -- a fresh connection, bypassing schema.connect()'s own
    # logic, to avoid this test depending on the very code it's testing.
    conn = sqlite3.connect(db_path)
    conn.execute("INSERT INTO log_records_fts(log_records_fts, rank) VALUES('automerge', ?)", (4,))
    conn.commit()
    conn.close()

    conn = schema.connect(db_path)
    try:
        automerge = conn.execute(
            "SELECT v FROM log_records_fts_config WHERE k = 'automerge'"
        ).fetchone()
        assert automerge[0] == schema._FTS_AUTOMERGE_TARGET, (
            "connect() must correct an existing database back to the target automerge value, "
            "not just skip the write whenever ANY value is already present"
        )
    finally:
        conn.close()


def test_automerge_target_is_higher_than_sqlites_own_default():
    """Sanity guard: the whole fix only makes sense if the target is above
    FTS5's own default automerge threshold of 4 -- this pins that
    assumption so a future accidental edit can't silently regress it back
    to (or below) the default."""
    assert schema._FTS_AUTOMERGE_TARGET > 4
