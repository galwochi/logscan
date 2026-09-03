"""Regression tests for the 2026-08-24 (v4.9.73) real-indexed-column fix
for the `severity:N/A or severity:unknown` search slowdown (AC per Gal,
who lifted the "hold until import finishes" freeze on this and 3 other
deferred items with "please proceed with the fixes" -- real evidence from
his own live logscan.log across this whole session: `search:
2000/22650 matches in 4.126s`, growing to 7.727s as his live conn.log
import grew the table further, this being his own default Log Explorer
view).

Root cause (see `_vendored_query/compiler.py`'s `_REFERENCE_FILE_TAG_SQL`
and `_vendored_storage/schema.py`'s `ensure_reference_file_index()` for
the full writeup): `severity:N/A` used to compile to
`EXISTS(SELECT 1 FROM json_each(lr.tags) WHERE json_each.value =
'reference_file')` -- structurally un-indexable (no way to index a JSON
array column for membership), which poisoned the whole
`severity:N/A or severity:unknown` OR into a full table scan even though
the `severity:unknown` half alone is indexed.

Fixed with a real, indexed `is_reference_file` column on `log_records`,
kept in sync at write time (`store.py`'s `_insert_row()` and
`retag_source_as_reference_file()`), added cheaply and unconditionally by
`schema.connect()` (an O(1) `ALTER TABLE ... ADD COLUMN`, safe on the
startup path), with its backfill (over any pre-existing rows) and its
index build both staying lazy in `ensure_reference_file_index()` -- same
"never run an O(n) operation synchronously on the startup path"
precedent as `ensure_context_lines_index()`/`ensure_timestamp_index()`.

Run with: python -m pytest tests/test_reference_file_index.py -v
"""

import sqlite3
import time

import pytest

from logscan_desktop_app._vendored_storage import schema
from logscan_desktop_app._vendored_storage.store import LogStore


class _FakeRecord:
    """Duck-typed stand-in for NormalizedLogRecord -- same shape as
    test_store_batched_insert.py's own helper."""

    def __init__(self, i: int, tags=None):
        self.id = f"rec-{i}"
        self.timestamp = None
        self.severity = "UNKNOWN"
        self.source = "anomaly_labels.txt"
        self.logger = None
        self.message = f"unrecognized line {i}"
        self.stack_trace = None
        self.tags = tags if tags is not None else []
        self.raw_line = f"line {i}"
        self.format = "unrecognized"
        self.redacted_fields = []
        self.file_offset = i * 10
        self.line_number = i
        self.ingested_at = time.time()


def test_connect_adds_the_column_unconditionally_even_on_a_fresh_db(tmp_path):
    """The column must exist immediately after the very first connect() --
    inserts (store.py's _insert_row()) always write to it, so it must
    never be possible for a connection to exist without it, at any point,
    for any database (fresh or pre-existing)."""
    db_path = str(tmp_path / "fresh.db")
    conn = schema.connect(db_path)
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(log_records)")}
        assert "is_reference_file" in columns
    finally:
        conn.close()


def test_connect_adds_the_column_to_a_pre_existing_database(tmp_path):
    """The exact scenario this fix exists for: Gal's real, already-huge
    database, created by an OLDER app version that never had this column.
    Simulated here by building a database with schema.py's OLD DDL shape
    (no is_reference_file) via a raw connection, then confirming the next
    schema.connect() against that same file adds it."""
    db_path = str(tmp_path / "pre_existing.db")
    raw = sqlite3.connect(db_path)
    raw.execute(
        """
        CREATE TABLE log_records (
            rowid INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, timestamp TEXT,
            severity TEXT NOT NULL, source TEXT NOT NULL, logger TEXT, message TEXT NOT NULL,
            stack_trace TEXT, tags TEXT NOT NULL, raw_line TEXT NOT NULL, format TEXT NOT NULL,
            redacted_fields TEXT NOT NULL, file_offset INTEGER NOT NULL, line_number INTEGER NOT NULL,
            ingested_at REAL NOT NULL, stored_at REAL NOT NULL
        )
        """
    )
    raw.execute(
        "INSERT INTO log_records (id, timestamp, severity, source, logger, message, stack_trace, "
        "tags, raw_line, format, redacted_fields, file_offset, line_number, ingested_at, stored_at) "
        "VALUES ('old-1', NULL, 'UNKNOWN', 'legacy.log', NULL, 'm', NULL, "
        "'[\"reference_file\"]', 'r', 'unrecognized', '[]', 0, 1, 0, 0)"
    )
    raw.commit()
    raw.close()

    conn = schema.connect(db_path)
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(log_records)")}
        assert "is_reference_file" in columns
        # A pre-existing row must default to 0 -- connect() only adds the
        # column; backfilling the CORRECT value for existing rows is
        # ensure_reference_file_index()'s job, tested separately below.
        value = conn.execute("SELECT is_reference_file FROM log_records WHERE id = 'old-1'").fetchone()[0]
        assert value == 0
    finally:
        conn.close()


def test_new_inserts_get_is_reference_file_set_correctly(tmp_path):
    """Going forward (any row written by this version or later), the
    column must be correct at INSERT time -- no dependency on the lazy
    backfill ever running for rows that arrive after it."""
    db_path = str(tmp_path / "inserts.db")
    store = LogStore(db_path)
    try:
        store.insert(_FakeRecord(1, tags=["reference_file"]))
        store.insert(_FakeRecord(2, tags=[]))
        store.insert(_FakeRecord(3, tags=["multiline", "reference_file"]))

        rows = {
            row["id"]: row["is_reference_file"]
            for row in store.connection.execute("SELECT id, is_reference_file FROM log_records")
        }
        assert rows["rec-1"] == 1
        assert rows["rec-2"] == 0
        assert rows["rec-3"] == 1
    finally:
        store.close()


def test_retag_source_as_reference_file_keeps_the_column_in_sync(tmp_path):
    """store.py's retag_source_as_reference_file() (US-40's streaming-tag-
    after-the-fact path) must set is_reference_file=1 in the SAME UPDATE
    as the tags JSON change -- not a separate statement (see that
    function's own comment for why: a second statement risks the two
    silently diverging under a crash between them)."""
    db_path = str(tmp_path / "retag.db")
    store = LogStore(db_path)
    try:
        store.insert(_FakeRecord(1, tags=[]))
        assert store.connection.execute(
            "SELECT is_reference_file FROM log_records WHERE id = 'rec-1'"
        ).fetchone()[0] == 0

        updated = store.retag_source_as_reference_file("anomaly_labels.txt")
        assert updated == 1
        assert store.connection.execute(
            "SELECT is_reference_file FROM log_records WHERE id = 'rec-1'"
        ).fetchone()[0] == 1
    finally:
        store.close()


def test_ensure_reference_file_index_backfills_pre_existing_rows(tmp_path):
    """The disclosed, self-correcting gap this function closes: rows
    written before this column existed (is_reference_file defaults to 0
    from connect()'s ALTER TABLE) must get corrected to the real value,
    derived from their existing tags, exactly once."""
    db_path = str(tmp_path / "backfill.db")
    store = LogStore(db_path)
    try:
        # Simulate a pre-migration row: tags already say reference_file,
        # but is_reference_file is still the ALTER TABLE default (0),
        # because this row predates ensure_reference_file_index() ever
        # running -- same shape connect()'s own migration leaves behind.
        store.connection.execute(
            "UPDATE log_records SET is_reference_file = 0 WHERE 1=1"
        )
        store.insert(_FakeRecord(1, tags=["reference_file"]))
        store.connection.execute(
            "UPDATE log_records SET is_reference_file = 0 WHERE id = 'rec-1'"
        )
        store.connection.commit()
        assert store.connection.execute(
            "SELECT is_reference_file FROM log_records WHERE id = 'rec-1'"
        ).fetchone()[0] == 0  # confirm the simulated pre-migration state

        schema.ensure_reference_file_index(store.connection)

        assert store.connection.execute(
            "SELECT is_reference_file FROM log_records WHERE id = 'rec-1'"
        ).fetchone()[0] == 1
    finally:
        store.close()


def test_ensure_reference_file_index_builds_the_index(tmp_path):
    db_path = str(tmp_path / "index_build.db")
    conn = schema.connect(db_path)
    try:
        exists_before = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_log_records_is_reference_file'"
        ).fetchone()
        assert exists_before is None

        schema.ensure_reference_file_index(conn)

        exists_after = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_log_records_is_reference_file'"
        ).fetchone()
        assert exists_after is not None
    finally:
        conn.close()


def _spy_on_executed_sql(monkeypatch):
    """sqlite3.Connection is an immutable C type -- its methods can't be
    monkeypatched directly. `set_trace_callback()` is sqlite3's own
    built-in hook for exactly this. Same helper as test_fts_automerge_
    tuning.py/test_connect_lock_avoidance.py -- kept duplicated rather
    than shared, matching this project's existing convention."""
    executed_sql = []
    real_connect = sqlite3.connect

    def spy_connect(path, *args, **kwargs):
        conn = real_connect(path, *args, **kwargs)
        conn.set_trace_callback(executed_sql.append)
        return conn

    monkeypatch.setattr(schema.sqlite3, "connect", spy_connect)
    return executed_sql


def test_ensure_reference_file_index_backfill_is_not_reissued_once_done(tmp_path, monkeypatch):
    """Same read-first-write-once idiom as test_fts_automerge_tuning.py's
    own no-reissue test -- the backfill UPDATE and CREATE INDEX must each
    run at most once ever per database file, not on every startup
    forever."""
    db_path = str(tmp_path / "no_reissue.db")
    conn = schema.connect(db_path)
    schema.ensure_reference_file_index(conn)  # first call -- real backfill+index work expected here
    conn.close()

    executed_sql = _spy_on_executed_sql(monkeypatch)
    conn2 = schema.connect(db_path)  # second-ever connect() against this file
    schema.ensure_reference_file_index(conn2)  # second call -- must be all cheap reads
    conn2.close()

    backfill_writes = [sql for sql in executed_sql if "UPDATE log_records" in sql and "is_reference_file" in sql]
    index_writes = [sql for sql in executed_sql if "CREATE INDEX" in sql and "is_reference_file" in sql]
    assert backfill_writes == [], f"backfill UPDATE was reissued on a second call: {backfill_writes}"
    assert index_writes == [], f"CREATE INDEX was reissued on a second call: {index_writes}"


def test_severity_na_query_finds_backfilled_rows_via_the_new_column(tmp_path):
    """End-to-end: the exact compiler.py change (_REFERENCE_FILE_TAG_SQL
    now `lr.is_reference_file = 1`) must still find reference_file-tagged
    rows correctly, including ones that only became correct after a
    backfill -- not just newly-inserted ones."""
    from logscan_desktop_app._vendored_query.compiler import compile_ast
    from logscan_desktop_app._vendored_query.parser import parse

    db_path = str(tmp_path / "e2e.db")
    store = LogStore(db_path)
    try:
        store.insert(_FakeRecord(1, tags=["reference_file"]))
        # Simulate a pre-migration row that needs the backfill to be found.
        store.connection.execute("UPDATE log_records SET is_reference_file = 0 WHERE id = 'rec-1'")
        store.connection.commit()
        schema.ensure_reference_file_index(store.connection)

        ast = parse("severity:N/A")
        where_sql, params = compile_ast(ast)
        rows = store.connection.execute(
            f"SELECT id FROM log_records lr WHERE {where_sql}", params
        ).fetchall()
        assert [r[0] for r in rows] == ["rec-1"]
    finally:
        store.close()
