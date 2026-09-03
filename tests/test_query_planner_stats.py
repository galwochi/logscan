"""Regression tests for the 2026-08-25 (v4.9.80) fix to Gal's real
logscan.log at ~11 million records: `search: 2000/10406254 matches in
631.615s` for his own default problem view (`severity:error or
severity:warn or severity:unknown or severity:n/a`), immediately followed
by `add_records: WAL checkpoint after large insert finished in 608.872s`
-- the post-insert checkpoint had to wait almost that entire duration for
the search's own read snapshot to clear.

Root cause, confirmed by grepping this whole codebase: `ANALYZE` had
never been run anywhere, ever -- SQLite's query planner has always been
guessing at column selectivity with zero real statistics to go on. Fix:
`ensure_query_planner_stats()` runs a one-time `ANALYZE log_records`
bootstrap for a database that's never had one (same lazy,
background-thread-only precedent as `ensure_context_lines_index()`/
`ensure_timestamp_index()`/`ensure_reference_file_index()`, see the
v4.9.14 postmortem those all reference), and `SearchService.
_add_records_locked()` re-runs it periodically (every
`_ANALYZE_REFRESH_THRESHOLD` records) so a single long streaming ingest
that keeps growing the table doesn't leave stats stale for its whole
duration.

Run with: python -m pytest tests/test_query_planner_stats.py -v
"""

import sqlite3
import types

from logscan_desktop_app._vendored_storage import schema
from logscan_desktop_app.search_service import _ANALYZE_REFRESH_THRESHOLD, SearchService


def _has_stats_for_log_records(conn: sqlite3.Connection) -> bool:
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sqlite_stat1'"
    ).fetchone()
    if exists is None:
        return False
    return conn.execute("SELECT 1 FROM sqlite_stat1 WHERE tbl = 'log_records'").fetchone() is not None


def _make_record(i: int, severity: str = "INFO", id_prefix: str = "rec") -> types.SimpleNamespace:
    return types.SimpleNamespace(
        id=f"{id_prefix}-{i}",
        timestamp=None,
        severity=severity,
        source="C:/LocalLOGS/test.log",
        logger="test.logger",
        message=f"message {i}",
        stack_trace=None,
        tags=[],
        raw_line=f"raw line {i}",
        format="log4j_style_level_bracket_thread",
        redacted_fields=[],
        file_offset=i * 10,
        line_number=i,
        ingested_at=1_700_000_000.0 + i,
    )


def test_connect_never_runs_analyze(tmp_path):
    """The core regression test, same shape as every other lazy-index
    fix in this file's own history: a plain connect() must NOT run
    ANALYZE at all, no matter how many times it's called -- only
    ensure_query_planner_stats() (called from a background-thread
    worker) may do that."""
    db_path = str(tmp_path / "no_auto_analyze.db")
    conn = schema.connect(db_path)
    assert not _has_stats_for_log_records(conn)
    conn.close()

    conn2 = schema.connect(db_path)
    assert not _has_stats_for_log_records(conn2)
    conn2.close()


def test_ensure_query_planner_stats_builds_stats_when_missing(tmp_path):
    db_path = str(tmp_path / "bootstrap.db")
    conn = schema.connect(db_path)
    conn.execute(
        "INSERT INTO log_records (id, severity, source, message, tags, raw_line, format, "
        "redacted_fields, file_offset, line_number, ingested_at, stored_at) "
        "VALUES ('r1', 'ERROR', 's', 'm', '[]', 'raw', 'fmt', '[]', 0, 1, 0.0, 0.0)"
    )
    conn.commit()
    assert not _has_stats_for_log_records(conn)

    schema.ensure_query_planner_stats(conn)

    assert _has_stats_for_log_records(conn)
    conn.close()


def test_ensure_query_planner_stats_bounds_analyze_cost_via_analysis_limit(tmp_path):
    """2026-08-26 (v4.9.82) regression test -- real evidence from Gal's
    own logscan.log showed the UNBOUNDED `ANALYZE log_records` this
    function ran through v4.9.81 taking 1068.7s, then 337.8s, on his real
    machine at ~11M records (a synthetic 11M-row benchmark in this
    sandbox measured the same unbounded call at 29.671s -- confirming the
    real disk-I/O gap this fix's own original write-up had flagged as an
    unconfirmed risk). Fix: `PRAGMA analysis_limit=1000` set immediately
    before `ANALYZE`, verified in that same sandbox benchmark to cut the
    11M-row cost to 0.002s while still producing real statistics. This
    test confirms the pragma is actually issued, in the right order,
    every time `ensure_query_planner_stats()` runs its bootstrap ANALYZE."""
    db_path = str(tmp_path / "bounded_bootstrap.db")
    conn = schema.connect(db_path)
    conn.execute(
        "INSERT INTO log_records (id, severity, source, message, tags, raw_line, format, "
        "redacted_fields, file_offset, line_number, ingested_at, stored_at) "
        "VALUES ('r1', 'ERROR', 's', 'm', '[]', 'raw', 'fmt', '[]', 0, 1, 0.0, 0.0)"
    )
    conn.commit()
    assert not _has_stats_for_log_records(conn)

    executed = []
    conn.set_trace_callback(lambda sql: executed.append(sql))
    schema.ensure_query_planner_stats(conn)
    conn.set_trace_callback(None)

    assert _has_stats_for_log_records(conn)
    analysis_limit_calls = [sql for sql in executed if "analysis_limit" in sql.lower()]
    analyze_calls = [sql for sql in executed if sql.strip().upper().startswith("ANALYZE")]
    assert analysis_limit_calls, f"expected a PRAGMA analysis_limit call -- executed: {executed}"
    assert analyze_calls, f"expected an ANALYZE call -- executed: {executed}"
    # Order matters -- analysis_limit must be set BEFORE ANALYZE runs, or
    # it has no effect on that ANALYZE call at all.
    assert executed.index(analysis_limit_calls[0]) < executed.index(analyze_calls[0])
    conn.close()


def test_ensure_query_planner_stats_is_a_cheap_noop_once_present(tmp_path):
    """A second call, once stats already exist, must not re-run ANALYZE
    -- same idempotent, avoid-the-write-lock idiom as every other
    `ensure_*` function in schema.py."""
    db_path = str(tmp_path / "idempotent.db")
    conn = schema.connect(db_path)
    conn.execute(
        "INSERT INTO log_records (id, severity, source, message, tags, raw_line, format, "
        "redacted_fields, file_offset, line_number, ingested_at, stored_at) "
        "VALUES ('r1', 'ERROR', 's', 'm', '[]', 'raw', 'fmt', '[]', 0, 1, 0.0, 0.0)"
    )
    conn.commit()
    schema.ensure_query_planner_stats(conn)
    assert _has_stats_for_log_records(conn)

    executed = []
    conn.set_trace_callback(lambda sql: executed.append(sql))
    schema.ensure_query_planner_stats(conn)
    conn.set_trace_callback(None)

    assert not any("ANALYZE" in sql.upper() for sql in executed), (
        f"a second ensure_query_planner_stats() call must not re-run ANALYZE -- executed: {executed}"
    )
    conn.close()


def test_add_records_runs_analyze_once_threshold_is_crossed(tmp_path):
    """SearchService.add_records() must periodically re-run ANALYZE once
    enough cumulative records have been stored, so a single long
    streaming ingest doesn't leave stats stale for its whole duration --
    see `_ANALYZE_REFRESH_THRESHOLD`'s own comment."""
    db_path = str(tmp_path / "periodic.db")
    service = SearchService(db_path=db_path)

    # One record short of the threshold: no ANALYZE yet.
    first_batch = [_make_record(i) for i in range(_ANALYZE_REFRESH_THRESHOLD - 1)]
    service.add_records(first_batch)
    assert not _has_stats_for_log_records(service.store.connection)

    # Crossing the threshold triggers it.
    service.add_records([_make_record(_ANALYZE_REFRESH_THRESHOLD)])
    assert _has_stats_for_log_records(service.store.connection)
    service.close()


def test_add_records_periodic_analyze_bounds_cost_via_analysis_limit(tmp_path):
    """2026-08-26 (v4.9.82) regression test, companion to
    `test_ensure_query_planner_stats_bounds_analyze_cost_via_analysis_limit`
    above -- the periodic re-ANALYZE inside `_add_records_locked()` must
    ALSO set `PRAGMA analysis_limit=1000` before its `ANALYZE` call, not
    just the one-time bootstrap. This is the exact call site real evidence
    showed taking 1068.7s, then 337.8s, on Gal's real machine."""
    db_path = str(tmp_path / "periodic_bounded.db")
    service = SearchService(db_path=db_path)

    service.add_records([_make_record(i) for i in range(_ANALYZE_REFRESH_THRESHOLD - 1)])

    executed = []
    service.store.connection.set_trace_callback(lambda sql: executed.append(sql))
    service.add_records([_make_record(_ANALYZE_REFRESH_THRESHOLD)])
    service.store.connection.set_trace_callback(None)

    assert _has_stats_for_log_records(service.store.connection)
    analysis_limit_calls = [sql for sql in executed if "analysis_limit" in sql.lower()]
    analyze_calls = [sql for sql in executed if sql.strip().upper().startswith("ANALYZE")]
    assert analysis_limit_calls, f"expected a PRAGMA analysis_limit call -- executed: {executed}"
    assert analyze_calls, f"expected an ANALYZE call -- executed: {executed}"
    assert executed.index(analysis_limit_calls[0]) < executed.index(analyze_calls[0])
    service.close()


def test_add_records_analyze_counter_resets_after_firing(tmp_path):
    """After the threshold fires once, the counter must reset -- a second
    crossing later in the same long ingest must fire again, not be a
    one-time-ever event (that's ensure_query_planner_stats()'s job, this
    is the complementary PERIODIC one)."""
    db_path = str(tmp_path / "resets.db")
    service = SearchService(db_path=db_path)

    service.add_records([_make_record(i, id_prefix="batch1") for i in range(_ANALYZE_REFRESH_THRESHOLD)])
    assert service._records_since_analyze == 0

    # Drop the stats table to prove the NEXT crossing re-creates it, i.e.
    # this really re-runs ANALYZE rather than just checking a stale flag.
    service.store.connection.execute("DROP TABLE sqlite_stat1")
    service.store.connection.commit()
    assert not _has_stats_for_log_records(service.store.connection)

    # A distinct id_prefix -- insert_many() dedupes by id (INSERT OR
    # IGNORE), so reusing batch1's ids here would insert 0 new rows,
    # never crossing the threshold a second time and never re-firing.
    service.add_records([_make_record(i, id_prefix="batch2") for i in range(_ANALYZE_REFRESH_THRESHOLD)])
    assert _has_stats_for_log_records(service.store.connection)
    service.close()


def test_startup_and_dashboard_workers_call_ensure_query_planner_stats():
    """Confirms both background-thread call sites actually wire this up
    -- a plain source-text check, same style already used elsewhere in
    this codebase for "is the fix actually wired in" regression coverage."""
    import inspect

    import logscan_desktop_app.dashboard_rebuild_worker as dashboard_rebuild_worker
    import logscan_desktop_app.startup_detection_worker as startup_detection_worker

    assert "ensure_query_planner_stats" in inspect.getsource(startup_detection_worker)
    assert "ensure_query_planner_stats" in inspect.getsource(dashboard_rebuild_worker)
