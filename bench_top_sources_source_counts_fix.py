"""Benchmark for the 2026-09-03 `source_counts` fix (US-84,
SearchService.top_sources()).

Real motivation: a py-spy dump Gal sent caught DashboardRebuildWorker's
background thread idle inside top_sources() -- the accompanying
logscan.log showed that single call had been running 70.492s at that
instant (18:37:59), and the SAME call, earlier the SAME day at a smaller
row count, had already taken 46.888s (15:18:36). top_sources()'s own prior
docstring claimed its plain `GROUP BY source ORDER BY COUNT(*) DESC` query
"scales with the number of DISTINCT sources... not with total record
count" -- untrue even with `idx_log_records_source` covering the scan: a
GROUP BY/COUNT(*) still has to walk every entry in that index once, so the
real cost has always scaled with total record count, not distinct
sources. It only looked cheap against the small databases this method was
built and tested against.

Fix: `source_counts` (source, cnt) is a small summary table -- one row per
DISTINCT source -- kept current automatically at write time by two
triggers (`_DDL`'s AFTER INSERT / AFTER DELETE on log_records).
top_sources() now reads straight from it: genuinely O(distinct sources),
typically tens to low hundreds of rows, regardless of how large
log_records grows.

This script isolates just the query top_sources() runs: the OLD raw
`GROUP BY`/`COUNT(*)` over log_records vs. the NEW `source_counts` read,
against a synthetic database shaped like Gal's real one (same 50-distinct-
source shape as bench_union_count_cap_fix.py).

Run: python3 bench_top_sources_source_counts_fix.py [--rows N]
"""
import argparse
import os
import random
import sys
import time
import types

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from logscan_desktop_app.search_service import SearchService  # noqa: E402


def make_record(i: int, severity: str) -> types.SimpleNamespace:
    return types.SimpleNamespace(
        id=f"rec-{i}", timestamp=None, severity=severity,
        source=f"C:/LocalLOGS/file{i % 50}.log", logger="bench.logger",
        message=f"synthetic message body number {i}",
        stack_trace=None, tags=[], raw_line=f"synthetic raw line {i}",
        format="log4j_style_level_bracket_thread", redacted_fields=[], file_offset=i * 80,
        line_number=i, ingested_at=1_700_000_000.0 + i,
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", type=int, default=600_000)
    ap.add_argument("--db", default="/tmp/bench_top_sources_source_counts_fix.db")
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
        batch.append(make_record(i, sev))
        if len(batch) >= args.chunk:
            service.add_records(batch)
            batch = []
    if batch:
        service.add_records(batch)
    print(f"Inserted {args.rows} rows across 50 distinct sources in {time.time() - t0:.1f}s")

    # ---- OLD: raw GROUP BY/COUNT(*) over the whole of log_records
    #      (the pre-fix top_sources() query, run directly here since the
    #      real method no longer executes it) ----
    t0 = time.time()
    old_rows = service.store.connection.execute(
        "SELECT source, COUNT(*) AS cnt FROM log_records "
        "GROUP BY source ORDER BY cnt DESC, source LIMIT ?",
        (5,),
    ).fetchall()
    old_elapsed = time.time() - t0
    old_result = [(r["source"], r["cnt"]) for r in old_rows]
    print(f"OLD (GROUP BY/COUNT(*) over log_records): {old_elapsed:.3f}s, top5={old_result}")

    # ---- NEW: SearchService.top_sources() itself (reads source_counts) ----
    t0 = time.time()
    new_result = service.top_sources(limit=5)
    new_elapsed = time.time() - t0
    print(f"NEW (top_sources() via source_counts):    {new_elapsed:.3f}s, top5={new_result}")

    print(f"\nSpeedup this sandbox: {old_elapsed / max(new_elapsed, 0.0001):.1f}x")
    print(
        f"Correctness: NEW == OLD? {new_result == old_result}\n"
        "NOTE: wall-clock parity in this fast sandbox likely understates the real benefit --\n"
        "Gal's own logscan.log showed this SAME query take 46.888s, then 70.492s and still\n"
        "climbing, purely as his continuously-imported database grew larger -- the exact 'small\n"
        "ratio in dev sandbox, large real-world win on Gal's real disk at his real row count' gap\n"
        "this project's history (US-83's UNION-count fix, the ANALYZE fix, the BROAD-FILTER fix)\n"
        "has repeatedly found. Unlike those, this fix changes the ALGORITHMIC shape (O(distinct\n"
        "sources) instead of O(total rows)), so the gap should only widen further as Gal's\n"
        "database keeps growing -- the OLD query's cost was unbounded upward with no cap of any\n"
        "kind, the way US-83's capped COUNT was; this one needed the actual query shape changed."
    )
    assert new_result == old_result, "top_sources() via source_counts must match the raw GROUP BY exactly"


if __name__ == "__main__":
    main()
