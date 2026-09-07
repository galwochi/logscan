"""Regression tests for the 2026-08-13 (v4.9.4) startup WAL-checkpoint fix.

Real numbers from Gal's machine: `logscan.db` had grown to 3.57GB and
`logscan.db-wal` to 1.6GB (left over from before v4.9.3's post-large-insert
checkpoint existed). MainWindow.__init__() does a synchronous database read
while building its views, and with a WAL that large still sitting there
un-checkpointed, that first read alone took long enough that the app
window never appeared at all -- four separate launch attempts each logged
"starting" and then nothing else, no crash, no error, just silence.

v4.9.3's checkpoint (search_service.py's add_records()) only runs AFTER a
single insert of 50,000+ records completes, inside a session that's
already running -- it does nothing for WAL bloat that already existed
BEFORE the app starts, and does nothing if the app never gets far enough
to run an insert at all. v4.9.4 closes that gap: schema.connect() now
checks the on-disk WAL file's size immediately after opening (before the
caller's first real query) and checkpoints it right there if it's already
over the threshold -- this is the actual code path MainWindow's startup
hits.

These tests use real, file-backed databases (tmp_path, not ":memory:") --
WAL mode has no meaning for an in-memory database, so a WAL-checkpoint
test against one would prove nothing (same lesson as every other WAL/
storage test in this suite).

v4.9.152 (2026-09-08): `_checkpoint_if_wal_already_bloated()` switched from
`PRAGMA wal_checkpoint(TRUNCATE)` to `PRAGMA wal_checkpoint(PASSIVE)` --
real evidence (Gal's logscan.log) showed a single TRUNCATE call at this
exact call site blocking for 136.5 real seconds, and, in the same session,
contributing to a `sqlite3.OperationalError: database is locked` once
contention got severe enough to exceed even this app's 300s busy-timeout
ceiling. PASSIVE never blocks -- but it also never truncates (shrinks) the
on-disk `-wal` file the way TRUNCATE does, confirmed directly with a real
verification script before touching these tests: against a real,
file-backed WAL, PASSIVE checkpointed every page (`checkpointed=717/717`)
yet left the file's on-disk size completely unchanged, and -- confirmed
again while fixing these very tests -- calling PASSIVE a second time
afterward reports the exact same `(busy=0, log_pages=717,
checkpointed=717)` rather than resetting to 0/0 (a `PRAGMA
wal_checkpoint` result's `log_pages` is the WAL's current total frame
count, which PASSIVE never resets; only a subsequent TRUNCATE -- which
physically empties the file -- reports `0/0` afterward). That means the
three tests below that used to assert "the WAL file shrinks" no longer
can -- they've been rewritten to instead assert checkpoint
*effectiveness* (a follow-up `PRAGMA wal_checkpoint(PASSIVE)` reporting
`checkpointed == log_pages`, proving every frame the function under test
saw is already backed up, with nothing left pending) while explicitly
documenting the new, correct expectation that the on-disk file size is
now UNCHANGED via this call site. `search_service.py`'s own
post-large-insert checkpoint is unrelated and unchanged -- it still uses
TRUNCATE and still reclaims on-disk WAL space after big writes.

Run with: python -m pytest tests/test_startup_wal_checkpoint.py -v
"""

import os

from logscan_desktop_app._vendored_storage import schema


def _grow_wal_without_checkpointing(conn, n_rows: int = 2000) -> None:
    """Insert enough rows, with SQLite's own automatic checkpointing
    disabled on this connection, that the WAL file grows to a real,
    measurable size on disk -- standing in for "a database that's been
    written to across a long real session without ever being cleanly
    checkpointed", which is exactly what Gal's real 1.6GB WAL was."""
    conn.execute("PRAGMA wal_autocheckpoint=0")
    now = 1_700_000_000.0
    rows = [
        (
            f"id-{i}", None, "INFO", "src", "logger",
            "padding message text " * 20, None, "[]",
            "padding raw line text " * 20, "fmt", "[]",
            0, i, now, now,
        )
        for i in range(n_rows)
    ]
    conn.executemany(
        "INSERT INTO log_records (id, timestamp, severity, source, logger, message, "
        "stack_trace, tags, raw_line, format, redacted_fields, file_offset, line_number, "
        "ingested_at, stored_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    conn.commit()


def test_startup_checkpoint_flushes_an_already_bloated_wal(tmp_path, monkeypatch):
    # v4.9.152: PASSIVE never shrinks the on-disk WAL file (see module
    # docstring), so this no longer asserts file-size shrinkage. Instead it
    # proves the checkpoint was *effective* -- a follow-up PASSIVE checkpoint
    # reports nothing left to do -- while explicitly documenting that the
    # file size itself is unchanged via this call site.
    monkeypatch.setattr(schema, "_STARTUP_WAL_CHECKPOINT_THRESHOLD_BYTES", 1000)
    db_path = str(tmp_path / "bloated.db")
    conn = schema.connect(db_path)
    _grow_wal_without_checkpointing(conn)

    wal_path = db_path + "-wal"
    wal_size_before = os.path.getsize(wal_path)
    assert wal_size_before >= 1000, (
        "test setup should have produced a real WAL file over the (patched-down) "
        f"threshold, got {wal_size_before} bytes"
    )

    schema._checkpoint_if_wal_already_bloated(conn, db_path)

    # A `PRAGMA wal_checkpoint(...)` result is (busy, log_pages, checkpointed),
    # where `log_pages` is the WAL's current total frame count and
    # `checkpointed` is how many of those are already backed up into the main
    # db file -- confirmed empirically: calling PASSIVE again after a fully
    # successful PASSIVE checkpoint reports the SAME (busy=0, log_pages=N,
    # checkpointed=N) every time (log_pages does not reset to 0 the way it
    # would after a successful TRUNCATE), so "fully flushed" means
    # checkpointed == log_pages, not that the numbers go to zero.
    busy, log_pages, checkpointed = conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
    assert busy == 0 and checkpointed == log_pages and log_pages > 0, (
        "a follow-up PASSIVE checkpoint should confirm every WAL frame is already "
        "backed up (checkpointed == log_pages), proving "
        "_checkpoint_if_wal_already_bloated already flushed every frame -- got "
        f"busy={busy} log_pages={log_pages} checkpointed={checkpointed}"
    )

    wal_size_after = os.path.getsize(wal_path)
    assert wal_size_after == wal_size_before, (
        "PASSIVE mode (v4.9.152) never truncates the on-disk WAL file, unlike the "
        "old TRUNCATE behavior this test used to assert -- the file staying the same "
        "size is the new, correct, documented tradeoff (see module docstring), "
        f"got before={wal_size_before} after={wal_size_after}"
    )


def test_startup_checkpoint_leaves_a_small_wal_alone(tmp_path):
    # Default (production) threshold is 10,000,000 bytes -- a handful of
    # rows' worth of WAL growth is nowhere near that, so no checkpoint
    # statement should run at all.
    db_path = str(tmp_path / "small.db")
    conn = schema.connect(db_path)
    _grow_wal_without_checkpointing(conn, n_rows=5)

    statements = []
    conn.set_trace_callback(statements.append)
    try:
        schema._checkpoint_if_wal_already_bloated(conn, db_path)
    finally:
        conn.set_trace_callback(None)

    assert not any("wal_checkpoint" in s.lower() for s in statements), (
        "a small WAL, well under the threshold, should never pay for a checkpoint -- "
        f"got: {statements}"
    )


def test_connect_runs_the_startup_checkpoint_automatically(tmp_path, monkeypatch):
    """End-to-end through the real public entry point (not just the private
    helper) -- this is the exact code path MainWindow hits on every launch,
    via SearchService/StoreWorker opening their own connections.

    v4.9.152: PASSIVE never shrinks the on-disk WAL file (see module
    docstring), so this checks effectiveness via a follow-up PASSIVE
    checkpoint reporting nothing left to do, rather than file-size
    shrinkage."""
    monkeypatch.setattr(schema, "_STARTUP_WAL_CHECKPOINT_THRESHOLD_BYTES", 1000)
    db_path = str(tmp_path / "bloated2.db")
    conn1 = schema.connect(db_path)
    _grow_wal_without_checkpointing(conn1)

    wal_path = db_path + "-wal"
    wal_size_before = os.path.getsize(wal_path)
    assert wal_size_before >= 1000

    conn2 = schema.connect(db_path)  # simulates the next app launch opening a fresh connection

    # See test_startup_checkpoint_flushes_an_already_bloated_wal's comment above
    # for why "fully flushed" means checkpointed == log_pages, not that the
    # numbers go to zero (PASSIVE never resets the WAL's reported frame count).
    busy, log_pages, checkpointed = conn2.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
    assert busy == 0 and checkpointed == log_pages and log_pages > 0, (
        "a follow-up PASSIVE checkpoint should confirm every WAL frame is already "
        "backed up (checkpointed == log_pages), proving connect()'s own startup "
        f"checkpoint already flushed every frame -- got busy={busy} "
        f"log_pages={log_pages} checkpointed={checkpointed}"
    )

    wal_size_after = os.path.getsize(wal_path)
    assert wal_size_after == wal_size_before, (
        "PASSIVE mode (v4.9.152) never truncates the on-disk WAL file via this call "
        f"site -- got before={wal_size_before} after={wal_size_after}"
    )


def test_connect_with_check_wal_bloat_false_skips_the_startup_checkpoint(tmp_path, monkeypatch):
    """2026-08-24 fix (Gal: "still looking slow" -- a real 2.72GB conn.log
    ingest whose logscan.log showed repeated "WAL checkpoint busy ...
    retrying" storms directly overlapping search/context_lines calls).
    search_worker.py/context_lines_worker.py/distinct_sources_worker.py/
    ranked_issues_worker.py now pass check_wal_bloat=False when opening
    their own short-lived, read-only SearchService -- see schema.connect()'s
    own docstring for the full root-cause writeup. This is the direct,
    end-to-end regression guard: connect(db_path, check_wal_bloat=False)
    against an already-bloated WAL must NOT run any checkpoint statement
    at all, unlike the default (True) behavior every test above this one
    already protects."""
    monkeypatch.setattr(schema, "_STARTUP_WAL_CHECKPOINT_THRESHOLD_BYTES", 1000)
    db_path = str(tmp_path / "bloated_but_skipped.db")
    conn1 = schema.connect(db_path)
    _grow_wal_without_checkpointing(conn1)

    wal_path = db_path + "-wal"
    wal_size_before = os.path.getsize(wal_path)
    assert wal_size_before >= 1000, "test setup should have produced a real bloated WAL"

    conn2 = schema.connect(db_path, check_wal_bloat=False)

    wal_size_after = os.path.getsize(wal_path)
    assert wal_size_after == wal_size_before, (
        "check_wal_bloat=False must skip the startup checkpoint entirely -- the WAL "
        f"size must be completely unchanged (before={wal_size_before}, after={wal_size_after})"
    )
    assert conn2 is not None  # the connection itself must still open and work normally


def test_connect_default_still_runs_the_startup_checkpoint_unchanged(tmp_path, monkeypatch):
    """Companion to the test above: confirms adding `check_wal_bloat` as a
    new parameter did NOT change connect()'s default (True) behavior for
    every existing caller that doesn't pass it -- same exact assertion
    test_connect_runs_the_startup_checkpoint_automatically above already
    makes, repeated here so the two "with the new param" tests sit next to
    each other and are obviously a true/false pair.

    v4.9.152: PASSIVE never shrinks the on-disk WAL file (see module
    docstring), so this checks effectiveness via a follow-up PASSIVE
    checkpoint reporting nothing left to do, rather than file-size
    shrinkage."""
    monkeypatch.setattr(schema, "_STARTUP_WAL_CHECKPOINT_THRESHOLD_BYTES", 1000)
    db_path = str(tmp_path / "bloated_default.db")
    conn1 = schema.connect(db_path)
    _grow_wal_without_checkpointing(conn1)

    wal_path = db_path + "-wal"
    wal_size_before = os.path.getsize(wal_path)
    assert wal_size_before >= 1000

    conn2 = schema.connect(db_path)  # no check_wal_bloat passed -- must default to True

    # See test_startup_checkpoint_flushes_an_already_bloated_wal's comment above
    # for why "fully flushed" means checkpointed == log_pages, not that the
    # numbers go to zero (PASSIVE never resets the WAL's reported frame count).
    busy, log_pages, checkpointed = conn2.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
    assert busy == 0 and checkpointed == log_pages and log_pages > 0, (
        "a follow-up PASSIVE checkpoint should confirm every WAL frame is already "
        "backed up (checkpointed == log_pages), proving connect()'s default (True) "
        f"startup checkpoint already flushed every frame -- got busy={busy} "
        f"log_pages={log_pages} checkpointed={checkpointed}"
    )

    wal_size_after = os.path.getsize(wal_path)
    assert wal_size_after == wal_size_before, (
        "connect() with no check_wal_bloat argument must still default to True "
        "(unchanged pre-existing behavior) -- but PASSIVE mode (v4.9.152) never "
        f"truncates the on-disk WAL file via this call site, got before={wal_size_before} "
        f"after={wal_size_after}"
    )


def test_startup_checkpoint_failure_does_not_raise(tmp_path, monkeypatch):
    # A checkpoint that can't complete (e.g. a concurrent reader briefly
    # holding a lock) must never turn app startup into a crash -- the
    # helper wraps the checkpoint PRAGMA in try/except for exactly this
    # reason. Same "proxy that raises only for the checkpoint statement"
    # pattern already used in test_search_service.py's equivalent test.
    monkeypatch.setattr(schema, "_STARTUP_WAL_CHECKPOINT_THRESHOLD_BYTES", 1000)
    db_path = str(tmp_path / "bloated3.db")
    real_conn = schema.connect(db_path)
    _grow_wal_without_checkpointing(real_conn)

    class _RaisingOnCheckpoint:
        def execute(self, sql, *args, **kwargs):
            if "wal_checkpoint" in sql.lower():
                raise RuntimeError("simulated checkpoint failure")
            return real_conn.execute(sql, *args, **kwargs)

    schema._checkpoint_if_wal_already_bloated(_RaisingOnCheckpoint(), db_path)  # must not raise
