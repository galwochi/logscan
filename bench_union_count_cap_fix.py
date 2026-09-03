"""Benchmark for the 2026-09-03 UNION-count fix (US-83,
_union_severity_search()/_union_severity_text_search()).

Real motivation: a real logscan.log from Gal's live v4.9.127 run showed
the exact same query, matching the exact same 344,125 rows, take 55.628s
at one moment and 2.972s three seconds later -- the only difference was
a concurrently-running import's WAL checkpoint contention at that
instant. Investigating why the search itself was ever slow enough for
that contention window to matter led here: both UNION rewrite methods
computed `true_total` via an UNBOUNDED `SELECT COUNT(*) FROM (UNION ...)`
-- correct, but real, avoidable, uncapped work that scales with
true_total (UNION's own duplicate-removal step needs to see every
candidate row before it can return a count; a trailing LIMIT can't make
it early-exit the way `_bounded_count()`'s plain, unordered LIMIT can).
Every second spent there is a second this connection's own read
transaction stays open, directly widening the checkpoint-contention
window `_ADD_RECORDS_WRITE_LOCK`'s own 2026-08-25 comment already
documents.

Fix: compute the COUNT via `_bounded_count()` against a plain OR'd WHERE
clause FIRST (a row satisfying more than one OR'd branch is still only
counted once -- no dedup step needed, unlike UNION) -- the UNION is now
only ever built in the narrow (below-cap) case, where it was already
fast.

This script isolates just the COUNT step (the part that changed) against
a synthetic database shaped like Gal's real one, run with the OLD
(unbounded UNION) approach vs. the NEW (`_bounded_count()`) approach.

Run: python3 bench_union_count_cap_fix.py [--rows N]
"""
import argparse
import os
import random
import sys
import time
import types

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from logscan_desktop_app.search_service import (  # noqa: E402
    SearchService,
    _TOTAL_MATCHES_SCAN_CAP,
    _compile_field,
)
from logscan_desktop_app._vendored_query.ast_nodes import Field, Or, Text  # noqa: E402
from logscan_desktop_app._vendored_query.compiler import compile_ast  # noqa: E402


def make_record(i: int, severity: str, is_ref: bool, critical: bool) -> types.SimpleNamespace:
    msg = f"synthetic message body number {i} with some words in it for FTS"
    if critical:
        msg += " critical"
    return types.SimpleNamespace(
        id=f"rec-{i}", timestamp=None, severity=severity,
        source=f"C:/LocalLOGS/file{i % 50}.log", logger="bench.logger", message=msg,
        stack_trace=None, tags=["reference_file"] if is_ref else [], raw_line=f"synthetic raw line {i}",
        format="log4j_style_level_bracket_thread", redacted_fields=[], file_offset=i * 80,
        line_number=i, ingested_at=1_700_000_000.0 + i,
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", type=int, default=600_000)
    ap.add_argument("--db", default="/tmp/bench_union_count_cap_fix.db")
    ap.add_argument("--chunk", type=int, default=20_000)
    args = ap.parse_args()

    if os.path.exists(args.db):
        os.remove(args.db)
    for ext in ("-wal", "-shm"):
        p = args.db + ext
        if os.path.exists(p):
            os.remove(p)

    service = SearchService(db_path=args.db)
    rng = random.Random(42)
    severities = ["UNKNOWN", "ERROR", "FATAL", "WARN", "INFO", "DEBUG"]
    t0 = time.time()
    batch = []
    for i in range(args.rows):
        sev = rng.choices(severities, weights=[20, 20, 10, 15, 20, 15])[0]
        is_ref = rng.random() < 0.05
        critical = rng.random() < 0.08
        batch.append(make_record(i, sev, is_ref, critical))
        if len(batch) >= args.chunk:
            service.add_records(batch)
            batch = []
    if batch:
        service.add_records(batch)
    print(f"Inserted {args.rows} rows in {time.time() - t0:.1f}s")

    severity_values = ["unknown", "n/a", "error", "fatal", "warn"]
    text_values = ["critical"]

    # ---- OLD: unbounded UNION dedup COUNT (the pre-fix code path) ----
    branch_sqls = []
    branch_params = []
    for value in severity_values:
        leaf_sql, leaf_params = _compile_field(Field("severity", value))
        branch_sqls.append(f"SELECT rowid FROM log_records lr WHERE {leaf_sql}")
        branch_params.extend(leaf_params)
    for value in text_values:
        leaf_sql, leaf_params = compile_ast(Text(value))
        branch_sqls.append(f"SELECT rowid FROM log_records lr WHERE {leaf_sql}")
        branch_params.extend(leaf_params)
    union_sql = " UNION ".join(branch_sqls)

    t0 = time.time()
    true_total = service.store.connection.execute(
        f"SELECT COUNT(*) FROM ({union_sql})", branch_params
    ).fetchone()[0]
    old_elapsed = time.time() - t0
    print(f"OLD (unbounded UNION dedup COUNT):        {old_elapsed:.3f}s, true_total={true_total}")

    # ---- NEW: _bounded_count() against the combined OR'd WHERE (the
    #      fix, as actually called from _union_severity_text_search()) ----
    leaves = [Field("severity", v) for v in severity_values] + [Text(v) for v in text_values]
    combined_ast = leaves[0]
    for leaf in leaves[1:]:
        combined_ast = Or(combined_ast, leaf)
    combined_where_sql, combined_params = compile_ast(combined_ast)

    t0 = time.time()
    new_total = service._bounded_count(combined_where_sql, combined_params)
    new_elapsed = time.time() - t0
    print(f"NEW (_bounded_count(), cap={_TOTAL_MATCHES_SCAN_CAP}):    {new_elapsed:.3f}s, capped_total={new_total}")

    print(f"\nSpeedup this sandbox: {old_elapsed / max(new_elapsed, 0.0001):.1f}x")
    print(
        f"Correctness: new capped_total ({new_total}) == cap ({_TOTAL_MATCHES_SCAN_CAP})? "
        f"{new_total == _TOTAL_MATCHES_SCAN_CAP} -- expected True since true_total={true_total} >> cap.\n"
        "NOTE: wall-clock parity in this fast sandbox understates the real benefit -- Gal's own\n"
        "logscan.log showed the SAME query/match-count take 55.628s vs. 2.972s three seconds\n"
        "apart, purely from concurrent WAL-checkpoint contention this COUNT's own duration was\n"
        "widening. Shortening the COUNT shortens how long the search's read transaction stays\n"
        "open, which shortens that contention window directly -- this project's own history\n"
        "(the ANALYZE fix, the BROAD-FILTER fix) repeatedly found this same 'small ratio in dev\n"
        "sandbox, large real-world win under Gal's real disk + concurrent-write load' gap."
    )
    # Also verify the end-to-end search() call itself now avoids the UNION
    # for a broad query entirely.
    statements = []
    service.store.connection.set_trace_callback(statements.append)
    try:
        result = service.search(
            query_text='severity:unknown or severity:n/a or severity:error or severity:fatal or severity:warn or "critical"',
            limit=2000,
        )
    finally:
        service.store.connection.set_trace_callback(None)
    top_level = [s for s in statements if not s.strip().startswith("--")]
    ran_union = any("union" in s.lower() for s in top_level)
    print(f"\nEnd-to-end search(): total_matches={result.total_matches}, UNION SQL executed? {ran_union} (expected False)")
    assert not ran_union, "expected the broad end-to-end search to never run a UNION statement"
    assert result.total_matches == _TOTAL_MATCHES_SCAN_CAP


if __name__ == "__main__":
    main()
