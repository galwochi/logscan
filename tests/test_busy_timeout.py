"""Regression tests for the 2026-08-16 (v4.9.11) connect() busy_timeout fix.

Real evidence from Gal's logscan.log after v4.9.10 shipped (AC per Gal:
"there is delay in log explorer while waiting for search results"):
SearchWorker's own fresh connection (a NEW sqlite3 connection opened for
every single search, see search_worker.py) repeatedly failed outright with

    sqlite3.OperationalError: database is locked

right on schema.connect()'s very first statement (`PRAGMA
auto_vacuum=INCREMENTAL`), every time a search happened to start while a
StoreWorker was mid-commit on a large file -- confirmed by timing: each
failure took ~5.5-5.7s (Python's sqlite3 module default 5.0s busy wait,
plus overhead) and landed inside an 11-17s `add_records()` storing window
logged moments earlier in the same file. Log Explorer then silently
rendered "0 matches" -- indistinguishable on screen from a real empty
result, and the actual root cause of the reported "delay."

Fixed: schema.connect() now passes a much longer `timeout` (120s, bumped
to 300s in v4.9.12 -- see test_connect_lock_avoidance.py for that whole
story) to sqlite3.connect(), so a new connection WAITS for a contended
lock to clear and retries automatically, instead of giving up after only
5 seconds. Safe specifically because search runs off the UI thread as of
v4.9.10 -- a longer wait costs delay, not a frozen window.

IMPORTANT (updated 2026-08-16, v4.9.12): the two tests below originally
exercised this timeout via schema.connect() itself contending on its own
setup PRAGMAs (auto_vacuum/schema_meta). v4.9.12's separate fix (see
test_connect_lock_avoidance.py) made connect() skip both of those writes
entirely once a database is already correctly initialized -- which is
GOOD (it's the real fix for most of Gal's real "database is locked"
failures) but means connect() itself no longer contends for the lock in
that case, so it can no longer be used to exercise busy_timeout. These
two tests now exercise the SAME `timeout=` mechanism the way it's still
genuinely needed in production: a real INSERT via a connection connect()
already returned, racing another connection's real write -- exactly like
two StoreWorkers, or a StoreWorker and a real record insert, racing for
SQLite's single-writer lock. The mechanism under test (does `timeout=`
make a contended statement wait-and-retry instead of failing after 5s)
is identical either way.

These tests use real, file-backed databases (tmp_path, not ":memory:") --
SQLite's locking model (and so this whole class of bug) has no meaning
for an in-memory, single-connection-only database.

Run with: python -m pytest tests/test_busy_timeout.py -v
"""

import sqlite3
import threading
import time

import pytest

from logscan_desktop_app._vendored_storage import schema


def test_connect_passes_a_generous_busy_timeout_to_sqlite(tmp_path, monkeypatch):
    """Proves the parameter is actually wired through to sqlite3.connect(),
    not just declared as a constant somewhere and never used."""
    captured = {}
    real_connect = sqlite3.connect

    def spy_connect(path, *args, **kwargs):
        captured["timeout"] = kwargs.get("timeout")
        return real_connect(path, *args, **kwargs)

    monkeypatch.setattr(schema.sqlite3, "connect", spy_connect)

    schema.connect(str(tmp_path / "spy.db"))

    assert captured["timeout"] == schema._BUSY_TIMEOUT_SECONDS
    # Sanity floor, not just "some value was passed" -- Python's sqlite3
    # module default is 5.0s, which is exactly what caused Gal's real
    # failures; this must be meaningfully longer than that.
    assert captured["timeout"] >= 60.0


_PROBE_INSERT = (
    "INSERT INTO log_records "
    "(id, severity, source, message, raw_line, format, redacted_fields, tags, "
    " file_offset, line_number, ingested_at, stored_at) "
    "VALUES (?, 'INFO', 'x', 'm', 'r', 'fmt', '[]', '[]', 0, 0, 0, 0)"
)


def test_connect_waits_out_a_lock_shorter_than_its_timeout_instead_of_failing(tmp_path, monkeypatch):
    """The functional proof, not just "a parameter was passed": a real
    write lock held on another connection, released partway through the
    configured timeout window, must not make a write on the connection
    connect() returns raise -- it should simply wait, exactly like a
    StoreWorker racing another StoreWorker's commit should now wait
    instead of failing outright."""
    monkeypatch.setattr(schema, "_BUSY_TIMEOUT_SECONDS", 2.0)
    db_path = str(tmp_path / "waits.db")
    schema.connect(db_path).close()  # create the file + schema first (already-initialized from here on)

    holder = sqlite3.connect(db_path)
    holder.execute("BEGIN IMMEDIATE")
    holder.execute(_PROBE_INSERT, ("holder-probe",))

    result = {}

    def waiter():
        conn = schema.connect(db_path)  # instant: v4.9.12's fix means this no longer contends
        started = time.perf_counter()
        conn.execute(_PROBE_INSERT, ("waiter-probe",))
        result["elapsed"] = time.perf_counter() - started
        conn.close()

    thread = threading.Thread(target=waiter)
    thread.start()
    time.sleep(0.4)  # hold the lock briefly -- well under the 2.0s patched timeout
    holder.commit()
    holder.close()
    thread.join(timeout=5)

    assert "elapsed" in result, "the write should have succeeded once the lock was released, not hung or crashed"
    assert result["elapsed"] >= 0.3, "the write should have genuinely waited for the lock, not returned instantly"


def test_connect_still_raises_once_a_lock_outlasts_the_configured_timeout(tmp_path, monkeypatch):
    """The timeout must still be a real ceiling, not an infinite wait --
    a lock held longer than the configured timeout should still surface
    as sqlite3.OperationalError, same as it always has, just after a
    longer (configurable) wait instead of always exactly 5s."""
    monkeypatch.setattr(schema, "_BUSY_TIMEOUT_SECONDS", 0.3)
    db_path = str(tmp_path / "times_out.db")
    schema.connect(db_path).close()

    holder = sqlite3.connect(db_path)
    holder.execute("BEGIN IMMEDIATE")
    holder.execute(_PROBE_INSERT, ("holder-probe",))
    try:
        conn = schema.connect(db_path)  # instant: v4.9.12's fix means this no longer contends
        with pytest.raises(sqlite3.OperationalError, match="database is locked"):
            conn.execute(_PROBE_INSERT, ("waiter-probe",))
        conn.close()
    finally:
        holder.commit()
        holder.close()
