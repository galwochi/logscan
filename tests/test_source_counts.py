"""Regression tests for the 2026-09-03 (US-84, v4.9.129) `source_counts`
fix for `SearchService.top_sources()` -- see
`_vendored_storage/schema.py`'s `ensure_source_counts_backfilled()` for the
full root-cause/evidence writeup (a live py-spy dump plus logscan.log
catching `top_sources()` itself taking 46.888s, then 70.492s and still
climbing, as Gal's continuously-imported database grew -- disproving that
method's own prior "scales with distinct sources, not total record count"
docstring claim).

Fix: `source_counts` (source TEXT PRIMARY KEY, cnt INTEGER) is a small
summary table, one row per DISTINCT source, kept current automatically by
two triggers in `_DDL` (AFTER INSERT / AFTER DELETE -- no AFTER UPDATE
needed, since nothing in this codebase ever updates `log_records.source`
once a row is stored). `top_sources()` now reads straight from it instead
of a `GROUP BY`/`COUNT(*)` over the whole of `log_records`.
`ensure_source_counts_backfilled()` is the one-time migration piece for a
database that had rows before this table existed -- same
schema_meta-marker-guarded, run-once idiom as `ensure_reference_file_index()`
(see tests/test_reference_file_index.py for that precedent, mirrored
closely here).

Run with: python -m pytest tests/test_source_counts.py -v
"""

import sqlite3
import time

from logscan_desktop_app._vendored_storage import schema
from logscan_desktop_app._vendored_storage.store import LogStore
from logscan_desktop_app.search_service import SearchService


class _FakeRecord:
    """Duck-typed stand-in for NormalizedLogRecord -- same shape as
    test_reference_file_index.py's own helper."""

    def __init__(self, i: int, source: str = "app.log"):
        self.id = f"rec-{i}"
        self.timestamp = None
        self.severity = "UNKNOWN"
        self.source = source
        self.logger = None
        self.message = f"line {i}"
        self.stack_trace = None
        self.tags = []
        self.raw_line = f"line {i}"
        self.format = "unrecognized"
        self.redacted_fields = []
        self.file_offset = i * 10
        self.line_number = i
        self.ingested_at = time.time()


def _source_counts(conn) -> dict:
    return {row["source"]: row["cnt"] for row in conn.execute("SELECT source, cnt FROM source_counts")}


def test_connect_creates_the_table_and_triggers_unconditionally_even_on_a_fresh_db(tmp_path):
    """Unlike is_reference_file's lazy index (a real cost proportional to
    an EXISTING table's size), a brand-new/already-empty table and its
    triggers cost nothing regardless of how large log_records already is
    -- so, like log_records_fts's own triggers, these are safe directly in
    `_DDL`, created on every connect() call, no lazy deferral needed."""
    db_path = str(tmp_path / "fresh.db")
    conn = schema.connect(db_path)
    try:
        table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'source_counts'"
        ).fetchone()
        assert table is not None
        triggers = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'trigger' AND name LIKE 'log_records_source_count_%'"
            )
        }
        assert triggers == {"log_records_source_count_ai", "log_records_source_count_ad"}
    finally:
        conn.close()


def test_new_inserts_are_reflected_via_the_trigger(tmp_path):
    """Going forward (any row written by this version or later), the
    count must be correct immediately at INSERT time -- no dependency on
    the lazy backfill ever running for rows that arrive after it."""
    db_path = str(tmp_path / "inserts.db")
    store = LogStore(db_path)
    try:
        store.insert(_FakeRecord(1, source="a.log"))
        store.insert(_FakeRecord(2, source="a.log"))
        store.insert(_FakeRecord(3, source="b.log"))
        assert _source_counts(store.connection) == {"a.log": 2, "b.log": 1}
    finally:
        store.close()


def test_duplicate_insert_ignored_by_insert_or_ignore_does_not_double_count(tmp_path):
    """store.py's `_insert_row()` uses `INSERT OR IGNORE` for id-based
    dedup (US-40) -- SQLite never fires an AFTER INSERT trigger for a row
    that conflict-ignore skipped, so re-adding the same file must not
    inflate its source's count."""
    db_path = str(tmp_path / "dupes.db")
    store = LogStore(db_path)
    try:
        rec = _FakeRecord(1, source="a.log")
        assert store.insert(rec) is True
        assert store.insert(rec) is False  # same id -- ignored
        assert _source_counts(store.connection) == {"a.log": 1}
    finally:
        store.close()


def test_deleting_rows_decrements_via_the_trigger(tmp_path):
    """Any DELETE FROM log_records -- retention's age-based bulk delete,
    its oldest-first batch delete, or a raw statement -- must decrement
    the affected source(s) through the same AFTER DELETE trigger,
    regardless of which code path issued the DELETE."""
    db_path = str(tmp_path / "deletes.db")
    store = LogStore(db_path)
    try:
        store.insert(_FakeRecord(1, source="a.log"))
        store.insert(_FakeRecord(2, source="a.log"))
        store.insert(_FakeRecord(3, source="b.log"))
        assert _source_counts(store.connection) == {"a.log": 2, "b.log": 1}

        store.connection.execute("DELETE FROM log_records WHERE id = 'rec-1'")
        store.connection.commit()
        assert _source_counts(store.connection) == {"a.log": 1, "b.log": 1}
    finally:
        store.close()


def test_source_fully_retired_leaves_a_zeroed_row_not_a_removed_one(tmp_path):
    """The AFTER DELETE trigger decrements in place -- it never removes
    the source_counts row itself, even once a source's count reaches
    zero (e.g. every record from that source aged out via retention).
    top_sources()'s own `cnt > 0` filter is what hides it from the
    Dashboard widget; see the end-to-end test below."""
    db_path = str(tmp_path / "retired.db")
    store = LogStore(db_path)
    try:
        store.insert(_FakeRecord(1, source="a.log"))
        store.connection.execute("DELETE FROM log_records WHERE id = 'rec-1'")
        store.connection.commit()
        assert _source_counts(store.connection) == {"a.log": 0}
    finally:
        store.close()


def test_ensure_source_counts_backfilled_backfills_pre_existing_rows(tmp_path):
    """The exact scenario this fix exists for: Gal's real, already-huge
    database, created by an OLDER app version that never had this table.
    Simulated here by building a database with the OLD DDL shape (no
    source_counts, no triggers) via a raw connection -- rows inserted this
    way never fired the (nonexistent) trigger, so source_counts must be
    populated from scratch by the backfill, not just picked up empty."""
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
    for i, source in enumerate(["a.log", "a.log", "a.log", "b.log"], start=1):
        raw.execute(
            "INSERT INTO log_records (id, timestamp, severity, source, logger, message, stack_trace, "
            "tags, raw_line, format, redacted_fields, file_offset, line_number, ingested_at, stored_at) "
            f"VALUES ('old-{i}', NULL, 'UNKNOWN', '{source}', NULL, 'm', NULL, "
            "'[]', 'r', 'unrecognized', '[]', 0, 1, 0, 0)"
        )
    raw.commit()
    raw.close()

    conn = schema.connect(db_path)  # creates source_counts + triggers, still empty -- no backfill yet
    try:
        assert _source_counts(conn) == {}

        schema.ensure_source_counts_backfilled(conn)

        assert _source_counts(conn) == {"a.log": 3, "b.log": 1}
    finally:
        conn.close()


def test_ensure_source_counts_backfilled_is_not_reissued_once_done(tmp_path, monkeypatch):
    """Same read-first-write-once idiom as test_reference_file_index.py's
    own no-reissue test -- the backfill must run at most once ever per
    database file, not re-scan log_records on every startup forever."""
    db_path = str(tmp_path / "no_reissue.db")
    conn = schema.connect(db_path)
    conn.execute(
        "INSERT INTO log_records (id, timestamp, severity, source, logger, message, stack_trace, "
        "tags, raw_line, format, redacted_fields, file_offset, line_number, ingested_at, stored_at, "
        "is_reference_file, is_timestamp_fallback, is_own_log) "
        "VALUES ('r1', NULL, 'UNKNOWN', 'a.log', NULL, 'm', NULL, '[]', 'r', 'unrecognized', "
        "'[]', 0, 1, 0, 0, 0, 0, 0)"
    )
    conn.commit()
    schema.ensure_source_counts_backfilled(conn)  # first call -- real backfill work expected here
    conn.close()

    executed_sql = []
    real_connect = sqlite3.connect

    def spy_connect(path, *args, **kwargs):
        c = real_connect(path, *args, **kwargs)
        c.set_trace_callback(executed_sql.append)
        return c

    monkeypatch.setattr(schema.sqlite3, "connect", spy_connect)
    conn2 = schema.connect(db_path)  # second-ever connect() against this file
    schema.ensure_source_counts_backfilled(conn2)  # second call -- must be a cheap read, no rescan
    conn2.close()

    # Deliberately matched on the backfill's own distinctive
    # "... SELECT source, COUNT(*) ..." shape, not a bare "INSERT INTO
    # source_counts" substring -- _DDL's CREATE TRIGGER statement (re-run
    # harmlessly, IF NOT EXISTS, on every connect()) literally embeds an
    # "INSERT INTO source_counts (source, cnt) VALUES (...)" as its
    # trigger BODY text, which would otherwise false-positive here.
    backfill_writes = [sql for sql in executed_sql if "INSERT INTO source_counts" in sql and "SELECT source" in sql]
    assert backfill_writes == [], f"backfill was reissued on a second call: {backfill_writes}"


def test_top_sources_end_to_end_via_search_service(tmp_path):
    """SearchService.top_sources() itself, exercising the real call path
    (ensure_source_counts_backfilled() + the source_counts read) rather
    than poking source_counts directly."""
    db_path = str(tmp_path / "e2e.db")
    service = SearchService(db_path=db_path)
    try:
        service.add_records([_FakeRecord(i, source="a.log") for i in range(1, 6)])
        service.add_records([_FakeRecord(i, source="b.log") for i in range(6, 8)])
        assert service.top_sources() == [("a.log", 5), ("b.log", 2)]
        assert service.top_sources(limit=1) == [("a.log", 5)]
    finally:
        service.close()


def test_top_sources_excludes_a_fully_retired_source(tmp_path):
    """A source whose every record has since been deleted (retention, or
    any other DELETE path) must not appear in top_sources() -- its
    source_counts row lingers at cnt=0 (see the trigger test above), and
    the `cnt > 0` filter is what keeps it out of the Dashboard widget."""
    db_path = str(tmp_path / "e2e_retired.db")
    service = SearchService(db_path=db_path)
    try:
        service.add_records([_FakeRecord(1, source="a.log")])
        service.add_records([_FakeRecord(2, source="b.log")])
        assert service.top_sources() == [("a.log", 1), ("b.log", 1)]

        service.store.connection.execute("DELETE FROM log_records WHERE id = 'rec-1'")
        service.store.connection.commit()

        assert service.top_sources() == [("b.log", 1)]
    finally:
        service.close()
