"""Regression tests for the 2026-09-02 (US-81) real-indexed-column fix for
Log Explorer's default "latest" view (and any/all "Last N hours/days" time-
range preset) getting permanently dominated by LogScan's own operational
log while the app is actively running -- real evidence: Gal's own
screenshot of Log Explorer's default view showing 18 straight rows all
from `logscan.log` itself, which Gal separately watches as a Source to
help debug the app.

Root cause: normalizer.py's `_is_own_log_source()` tags a row "own_log"
purely from its source path matching LogScan's own documented log
location (`app_logging.py`'s `default_log_dir()`, "~/.logscan/logs/
logscan.log", rotated as logscan.log.1 .. .5). Unlike a fabricated
timestamp_fallback value (US-77), these rows carry a genuinely-parsed,
real timestamp -- but since the app is actively writing that file live,
it is always the current wall-clock second, so it unconditionally
outranks real historical content in every "most recent" ranking for as
long as the app keeps running.

Fixed the same way US-77 fixed the analogous is_timestamp_fallback
flooding problem: a real, indexed `is_own_log` column on `log_records`,
kept in sync at write time (store.py's `_insert_row()`), added cheaply
and unconditionally by schema.connect(), with its backfill and index
build both staying lazy in `ensure_own_log_index()`.

Run with: python -m pytest tests/test_own_log_index.py -v
"""

import sqlite3
import time

from logscan_desktop_app._vendored_storage import schema
from logscan_desktop_app._vendored_storage.store import LogStore


class _FakeRecord:
    """Duck-typed stand-in for NormalizedLogRecord -- same shape as
    test_timestamp_fallback_index.py's own helper."""

    def __init__(self, i: int, tags=None, source="alert.full"):
        self.id = f"rec-{i}"
        self.timestamp = None
        self.severity = "UNKNOWN"
        self.source = source
        self.logger = None
        self.message = f"line {i}"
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
    never be possible for a connection to exist without it."""
    db_path = str(tmp_path / "fresh.db")
    conn = schema.connect(db_path)
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(log_records)")}
        assert "is_own_log" in columns
    finally:
        conn.close()


def test_connect_adds_the_column_to_a_pre_existing_database(tmp_path):
    """The exact scenario this fix exists for: Gal's real, already-huge
    database, created by an OLDER app version that never had this column."""
    db_path = str(tmp_path / "pre_existing.db")
    raw = sqlite3.connect(db_path)
    raw.execute(
        """
        CREATE TABLE log_records (
            rowid INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, timestamp TEXT,
            severity TEXT NOT NULL, source TEXT NOT NULL, logger TEXT, message TEXT NOT NULL,
            stack_trace TEXT, tags TEXT NOT NULL, raw_line TEXT NOT NULL, format TEXT NOT NULL,
            redacted_fields TEXT NOT NULL, file_offset INTEGER NOT NULL, line_number INTEGER NOT NULL,
            ingested_at REAL NOT NULL, stored_at REAL NOT NULL, is_reference_file INTEGER NOT NULL DEFAULT 0,
            is_timestamp_fallback INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    raw.execute(
        "INSERT INTO log_records (id, timestamp, severity, source, logger, message, stack_trace, "
        "tags, raw_line, format, redacted_fields, file_offset, line_number, ingested_at, stored_at, "
        "is_reference_file, is_timestamp_fallback) "
        "VALUES ('old-1', '2026-09-02T15:00:00+00:00', 'INFO', "
        "'C:/Users/galwo/.logscan/logs/logscan.log', NULL, 'm', NULL, "
        "'[\"own_log\"]', 'r', 'unrecognized', '[]', 0, 1, 0, 0, 0, 0)"
    )
    raw.commit()
    raw.close()

    conn = schema.connect(db_path)
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(log_records)")}
        assert "is_own_log" in columns
        # A pre-existing row must default to 0 -- connect() only adds the
        # column; backfilling the CORRECT value is ensure_own_log_index()'s
        # job, tested separately below.
        value = conn.execute("SELECT is_own_log FROM log_records WHERE id = 'old-1'").fetchone()[0]
        assert value == 0
    finally:
        conn.close()


def test_new_inserts_get_is_own_log_set_correctly(tmp_path):
    """Going forward, the column must be correct at INSERT time -- no
    dependency on the lazy backfill ever running for rows that arrive
    after it."""
    db_path = str(tmp_path / "inserts.db")
    store = LogStore(db_path)
    try:
        store.insert(_FakeRecord(1, tags=["own_log"]))
        store.insert(_FakeRecord(2, tags=[]))
        store.insert(_FakeRecord(3, tags=["multiline", "own_log"]))

        rows = {
            row["id"]: row["is_own_log"]
            for row in store.connection.execute("SELECT id, is_own_log FROM log_records")
        }
        assert rows["rec-1"] == 1
        assert rows["rec-2"] == 0
        assert rows["rec-3"] == 1
    finally:
        store.close()


def test_ensure_own_log_index_backfills_pre_existing_rows(tmp_path):
    """The disclosed, self-correcting gap this function closes: rows
    written before this column existed (is_own_log defaults to 0 from
    connect()'s ALTER TABLE) must get corrected to the real value, derived
    from their existing tags, exactly once."""
    db_path = str(tmp_path / "backfill.db")
    store = LogStore(db_path)
    try:
        store.insert(_FakeRecord(1, tags=["own_log"]))
        # Simulate a pre-migration row: tags already say own_log, but
        # is_own_log is still the ALTER TABLE default (0), because this row
        # predates ensure_own_log_index() ever running.
        store.connection.execute("UPDATE log_records SET is_own_log = 0 WHERE id = 'rec-1'")
        store.connection.commit()
        assert store.connection.execute(
            "SELECT is_own_log FROM log_records WHERE id = 'rec-1'"
        ).fetchone()[0] == 0  # confirm the simulated pre-migration state

        schema.ensure_own_log_index(store.connection)

        assert store.connection.execute(
            "SELECT is_own_log FROM log_records WHERE id = 'rec-1'"
        ).fetchone()[0] == 1
    finally:
        store.close()


def test_ensure_own_log_index_builds_the_index(tmp_path):
    db_path = str(tmp_path / "index_build.db")
    conn = schema.connect(db_path)
    try:
        exists_before = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_log_records_is_own_log'"
        ).fetchone()
        assert exists_before is None

        schema.ensure_own_log_index(conn)

        exists_after = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_log_records_is_own_log'"
        ).fetchone()
        assert exists_after is not None
    finally:
        conn.close()


def _spy_on_executed_sql(monkeypatch):
    """sqlite3.Connection is an immutable C type -- its methods can't be
    monkeypatched directly. set_trace_callback() is sqlite3's own built-in
    hook for exactly this. Same helper as test_timestamp_fallback_index.py's
    own, kept duplicated rather than shared, matching this project's
    existing convention."""
    executed_sql = []
    real_connect = sqlite3.connect

    def spy_connect(path, *args, **kwargs):
        conn = real_connect(path, *args, **kwargs)
        conn.set_trace_callback(executed_sql.append)
        return conn

    monkeypatch.setattr(schema.sqlite3, "connect", spy_connect)
    return executed_sql


def test_ensure_own_log_index_backfill_is_not_reissued_once_done(tmp_path, monkeypatch):
    """Same read-first-write-once idiom as test_timestamp_fallback_index.py's
    own no-reissue test -- the backfill UPDATE and CREATE INDEX must each
    run at most once ever per database file, not on every startup forever."""
    db_path = str(tmp_path / "no_reissue.db")
    conn = schema.connect(db_path)
    schema.ensure_own_log_index(conn)  # first call -- real backfill+index work expected here
    conn.close()

    executed_sql = _spy_on_executed_sql(monkeypatch)
    conn2 = schema.connect(db_path)  # second-ever connect() against this file
    schema.ensure_own_log_index(conn2)  # second call -- must be all cheap reads
    conn2.close()

    backfill_writes = [sql for sql in executed_sql if "UPDATE log_records" in sql and "is_own_log" in sql]
    index_writes = [sql for sql in executed_sql if "CREATE INDEX" in sql and "is_own_log" in sql]
    assert backfill_writes == [], f"backfill UPDATE was reissued on a second call: {backfill_writes}"
    assert index_writes == [], f"CREATE INDEX was reissued on a second call: {index_writes}"
