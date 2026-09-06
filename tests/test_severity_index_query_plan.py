"""Regression tests for the 2026-09-06 (v4.9.139) `severity_counts` fix for
`SearchService.timestamps_for_volume()`/`records_for_detection()` -- see
`_vendored_storage/schema.py`'s `ensure_severity_counts_backfilled()` and
`search_service.py`'s `_should_force_severity_index()` for the full
root-cause/evidence writeup.

Real evidence: Gal's own logscan.log caught
`timestamps_for_volume(severities=('ERROR', 'FATAL'))` taking 1625.824s to
return only 15,666 rows (truncated=False -- it had walked the ENTIRE
table). Root cause: with no statistics on how rare the requested
severities are, SQLite's planner always chose `idx_log_records_timestamp`
(free ORDER BY) over `idx_log_records_severity` for this query shape, the
wrong choice whenever the requested severities are rare relative to the
whole table.

Fix: `severity_counts` (severity TEXT PRIMARY KEY, cnt INTEGER) -- one row
per DISTINCT severity, kept current by two triggers, exact same shape as
`source_counts` (see test_source_counts.py, closely mirrored here) --
lets `_should_force_severity_index()` cheaply compare the requested
severities' real matching-row count against the table's total row count
and the query's own `limit`, and force `INDEXED BY idx_log_records_severity`
only when that's predicted cheaper.

Run with: python -m pytest tests/test_severity_index_query_plan.py -v
"""

import sqlite3
import time
from datetime import datetime, timedelta, timezone

from logscan_desktop_app._vendored_storage import schema
from logscan_desktop_app._vendored_storage.store import LogStore
from logscan_desktop_app.search_service import SearchService, _should_force_severity_index

_BASE_TS = datetime(2024, 1, 1, tzinfo=timezone.utc)


class _FakeRecord:
    """Duck-typed stand-in for NormalizedLogRecord -- same shape as
    test_source_counts.py's own helper, except `timestamp` is a real
    datetime (store.py's `_insert_row()` calls `.isoformat()` on it) that
    strictly increases with `i`, so most-recent-first ordering is
    unambiguous in the correctness tests below."""

    def __init__(self, i: int, severity: str = "INFO", source: str = "app.log"):
        self.id = f"rec-{i}"
        self.timestamp = _BASE_TS + timedelta(seconds=i)
        self.severity = severity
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


def _severity_counts(conn) -> dict:
    return {row["severity"]: row["cnt"] for row in conn.execute("SELECT severity, cnt FROM severity_counts")}


def test_connect_creates_the_table_and_triggers_unconditionally_even_on_a_fresh_db(tmp_path):
    """Same "brand-new/already-empty table costs nothing" reasoning as
    source_counts -- created directly in _DDL, every connect() call, no
    lazy deferral needed."""
    db_path = str(tmp_path / "fresh.db")
    conn = schema.connect(db_path)
    try:
        table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'severity_counts'"
        ).fetchone()
        assert table is not None
        triggers = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'trigger' AND name LIKE 'log_records_severity_count_%'"
            )
        }
        assert triggers == {"log_records_severity_count_ai", "log_records_severity_count_ad"}
    finally:
        conn.close()


def test_new_inserts_are_reflected_via_the_trigger(tmp_path):
    db_path = str(tmp_path / "inserts.db")
    store = LogStore(db_path)
    try:
        store.insert(_FakeRecord(1, severity="INFO"))
        store.insert(_FakeRecord(2, severity="INFO"))
        store.insert(_FakeRecord(3, severity="ERROR"))
        assert _severity_counts(store.connection) == {"INFO": 2, "ERROR": 1}
    finally:
        store.close()


def test_duplicate_insert_ignored_by_insert_or_ignore_does_not_double_count(tmp_path):
    db_path = str(tmp_path / "dupes.db")
    store = LogStore(db_path)
    try:
        rec = _FakeRecord(1, severity="ERROR")
        assert store.insert(rec) is True
        assert store.insert(rec) is False  # same id -- ignored
        assert _severity_counts(store.connection) == {"ERROR": 1}
    finally:
        store.close()


def test_deleting_rows_decrements_via_the_trigger(tmp_path):
    db_path = str(tmp_path / "deletes.db")
    store = LogStore(db_path)
    try:
        store.insert(_FakeRecord(1, severity="INFO"))
        store.insert(_FakeRecord(2, severity="INFO"))
        store.insert(_FakeRecord(3, severity="ERROR"))
        assert _severity_counts(store.connection) == {"INFO": 2, "ERROR": 1}

        store.connection.execute("DELETE FROM log_records WHERE id = 'rec-1'")
        store.connection.commit()
        assert _severity_counts(store.connection) == {"INFO": 1, "ERROR": 1}
    finally:
        store.close()


def test_severity_fully_retired_leaves_a_zeroed_row_not_a_removed_one(tmp_path):
    db_path = str(tmp_path / "retired.db")
    store = LogStore(db_path)
    try:
        store.insert(_FakeRecord(1, severity="FATAL"))
        store.connection.execute("DELETE FROM log_records WHERE id = 'rec-1'")
        store.connection.commit()
        assert _severity_counts(store.connection) == {"FATAL": 0}
    finally:
        store.close()


def test_ensure_severity_counts_backfilled_backfills_pre_existing_rows(tmp_path):
    """The exact scenario this fix exists for: Gal's real, already-huge
    database, created by an OLDER app version that never had this table.
    Built with the OLD DDL shape (no severity_counts/triggers) via a raw
    connection, same precedent as test_source_counts.py's own version of
    this test."""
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
    for i, severity in enumerate(["INFO", "INFO", "INFO", "ERROR"], start=1):
        raw.execute(
            "INSERT INTO log_records (id, timestamp, severity, source, logger, message, stack_trace, "
            "tags, raw_line, format, redacted_fields, file_offset, line_number, ingested_at, stored_at) "
            f"VALUES ('old-{i}', NULL, '{severity}', 's.log', NULL, 'm', NULL, "
            "'[]', 'r', 'unrecognized', '[]', 0, 1, 0, 0)"
        )
    raw.commit()
    raw.close()

    conn = schema.connect(db_path)  # creates severity_counts + triggers, still empty -- no backfill yet
    try:
        assert _severity_counts(conn) == {}

        schema.ensure_severity_counts_backfilled(conn)

        assert _severity_counts(conn) == {"INFO": 3, "ERROR": 1}
    finally:
        conn.close()


def test_ensure_severity_counts_backfilled_is_not_reissued_once_done(tmp_path, monkeypatch):
    """Same read-first-write-once idiom as test_source_counts.py's own
    no-reissue test -- the backfill must run at most once ever per
    database file."""
    db_path = str(tmp_path / "no_reissue.db")
    conn = schema.connect(db_path)
    conn.execute(
        "INSERT INTO log_records (id, timestamp, severity, source, logger, message, stack_trace, "
        "tags, raw_line, format, redacted_fields, file_offset, line_number, ingested_at, stored_at, "
        "is_reference_file, is_timestamp_fallback, is_own_log) "
        "VALUES ('r1', NULL, 'INFO', 's.log', NULL, 'm', NULL, '[]', 'r', 'unrecognized', "
        "'[]', 0, 1, 0, 0, 0, 0, 0)"
    )
    conn.commit()
    schema.ensure_severity_counts_backfilled(conn)  # first call -- real backfill work expected here
    conn.close()

    executed_sql = []
    real_connect = sqlite3.connect

    def spy_connect(path, *args, **kwargs):
        c = real_connect(path, *args, **kwargs)
        c.set_trace_callback(executed_sql.append)
        return c

    monkeypatch.setattr(schema.sqlite3, "connect", spy_connect)
    conn2 = schema.connect(db_path)
    schema.ensure_severity_counts_backfilled(conn2)  # second call -- must be a cheap read, no rescan
    conn2.close()

    # Matched on the backfill's own distinctive "... SELECT severity,
    # COUNT(*) ..." shape, not a bare "INSERT INTO severity_counts"
    # substring -- _DDL's CREATE TRIGGER statement embeds one of those as
    # its trigger BODY text, re-run harmlessly on every connect().
    backfill_writes = [
        sql for sql in executed_sql if "INSERT INTO severity_counts" in sql and "SELECT severity" in sql
    ]
    assert backfill_writes == [], f"backfill was reissued on a second call: {backfill_writes}"


def test_should_force_severity_index_true_when_rare(tmp_path):
    """The exact regime the real incident hit: matching severities are a
    tiny fraction of a large table -- forcing must win."""
    db_path = str(tmp_path / "rare.db")
    store = LogStore(db_path)
    try:
        for i in range(1, 1001):
            store.insert(_FakeRecord(i, severity="INFO"))
        store.insert(_FakeRecord(1001, severity="ERROR"))
        assert _should_force_severity_index(store.connection, ("ERROR",), limit=500) is True
    finally:
        store.close()


def test_should_force_severity_index_false_when_common(tmp_path):
    """The opposite regime -- matching severities make up most of the
    table -- must NOT force, since walking the timestamp index and
    stopping at `limit` is cheaper than fetching almost the whole table
    via the severity index just to sort it."""
    db_path = str(tmp_path / "common.db")
    store = LogStore(db_path)
    try:
        for i in range(1, 1001):
            store.insert(_FakeRecord(i, severity="INFO"))
        assert _should_force_severity_index(store.connection, ("INFO",), limit=10) is False
    finally:
        store.close()


def test_should_force_severity_index_true_when_no_rows_match(tmp_path):
    """Edge case: the requested severities don't exist at all in this
    database yet. Forcing is always at least as cheap here (an empty
    severity-index probe vs. potentially walking the whole timestamp
    index to confirm there's nothing), and this must never divide by
    zero."""
    db_path = str(tmp_path / "no_match.db")
    store = LogStore(db_path)
    try:
        store.insert(_FakeRecord(1, severity="INFO"))
        assert _should_force_severity_index(store.connection, ("FATAL",), limit=500) is True
    finally:
        store.close()


def test_should_force_severity_index_true_on_empty_table(tmp_path):
    """Edge case: no rows stored at all yet -- total=0 must not divide by
    zero either."""
    db_path = str(tmp_path / "empty.db")
    conn = schema.connect(db_path)
    try:
        assert _should_force_severity_index(conn, ("ERROR",), limit=500) is True
    finally:
        conn.close()


def test_timestamps_for_volume_correct_with_rare_severity_filter(tmp_path):
    """End-to-end correctness (not just plan choice) via SearchService --
    a rare severity filter must return the right rows, most-recent-first,
    regardless of which index the query plan used."""
    db_path = str(tmp_path / "e2e_timestamps.db")
    service = SearchService(db_path=db_path)
    try:
        records = [_FakeRecord(i, severity="INFO") for i in range(1, 51)]
        records.append(_FakeRecord(51, severity="ERROR"))
        records.append(_FakeRecord(52, severity="FATAL"))
        service.add_records(records)

        assert _should_force_severity_index(service.store.connection, ("ERROR", "FATAL"), limit=200_000) is True

        timestamps, truncated = service.timestamps_for_volume(severities=("ERROR", "FATAL"))
        assert truncated is False
        assert len(timestamps) == 2
        expected = {records[-1].timestamp.isoformat(), records[-2].timestamp.isoformat()}
        assert set(timestamps) == expected
    finally:
        service.close()


def test_records_for_detection_correct_with_rare_severity_filter(tmp_path):
    """Same end-to-end correctness check for records_for_detection(),
    which shares the identical query shape/bug."""
    db_path = str(tmp_path / "e2e_detection.db")
    service = SearchService(db_path=db_path)
    try:
        records = [_FakeRecord(i, severity="INFO") for i in range(1, 51)]
        records.append(_FakeRecord(51, severity="ERROR"))
        service.add_records(records)

        rows, truncated = service.records_for_detection(severities=("ERROR",))
        assert truncated is False
        assert len(rows) == 1
        assert rows[0]["id"] == "rec-51"
        assert rows[0]["severity"] == "ERROR"
    finally:
        service.close()


def test_timestamps_for_volume_correct_with_common_severity_filter(tmp_path):
    """Same correctness check on the OTHER side of the decision (severity
    is common, so the plain timestamp-index plan is used) -- must still
    return every matching row, most-recent-first, truncated honestly."""
    db_path = str(tmp_path / "e2e_common.db")
    service = SearchService(db_path=db_path)
    try:
        records = [_FakeRecord(i, severity="INFO") for i in range(1, 11)]
        service.add_records(records)

        assert _should_force_severity_index(service.store.connection, ("INFO",), limit=5) is False

        timestamps, truncated = service.timestamps_for_volume(severities=("INFO",), limit=5)
        assert truncated is True
        assert len(timestamps) == 5
        # most-recent-first: the 5 latest of the 10 inserted timestamps
        assert timestamps == [r.timestamp.isoformat() for r in records[:4:-1]]
    finally:
        service.close()
