"""Benchmark for the 2026-08-25 ANALYZE fix (ensure_query_planner_stats /
_ANALYZE_REFRESH_THRESHOLD). Builds a synthetic database shaped like Gal's
real one (~11M rows, same severity mix that produced the 631.615s search:
93% of rows severity IN (ERROR, WARN, UNKNOWN) or is_reference_file=1),
using the real SearchService/LogStore code path (not a toy schema), then:

  1. Times the exact reported query BEFORE any ANALYZE has ever run.
  2. Times ANALYZE log_records itself.
  3. Times the exact same query AFTER ANALYZE.

Run: python3 bench_analyze_fix.py [--rows N]
"""
import argparse
import os
import random
import sys
import time
import types

sys.path.insert(0, os.path.join(os.path.dirname(__file__)))

from logscan_desktop_app.search_service import SearchService  # noqa: E402


def make_record(i: int, severity: str, is_ref: bool) -> types.SimpleNamespace:
    return types.SimpleNamespace(
        id=f"rec-{i}",
        timestamp=None,
        severity=severity,
        source=f"C:/LocalLOGS/file{i % 50}.log",
        logger="bench.logger",
        message=f"synthetic message body number {i} with some words in it for FTS",
        stack_trace=None,
        tags=["reference_file"] if is_ref else [],
        raw_line=f"synthetic raw line {i}",
        format="log4j_style_level_bracket_thread",
        redacted_fields=[],
        file_offset=i * 80,
        line_number=i,
        ingested_at=1_700_000_000.0 + i,
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", type=int, default=11_000_000)
    ap.add_argument("--db", default="/tmp/bench_analyze.db")
    ap.add_argument("--chunk", type=int, default=20_000)
    args = ap.parse_args()

    if os.path.exists(args.db):
        os.remove(args.db)
    for ext in ("-wal", "-shm"):
        p = args.db + ext
        if os.path.exists(p):
            os.remove(p)

    service = SearchService(db_path=args.db)

    # Same real shape as Gal's log: ~93% severity in (ERROR, WARN, UNKNOWN) or
    # tagged reference_file; ~7% INFO/DEBUG (never matches the query).
    rng = random.Random(42)
    weighted = (
        ["ERROR"] * 30 + ["WARN"] * 30 + ["UNKNOWN"] * 25 + ["REF"] * 8 + ["INFO"] * 5 + ["DEBUG"] * 2
    )

    print(f"=== Building {args.rows:,} synthetic rows into {args.db} ===")
    started = time.perf_counter()
    buf = []
    stored = 0
    i = 0
    while i < args.rows:
        choice = weighted[rng.randrange(len(weighted))]
        is_ref = choice == "REF"
        severity = "INFO" if is_ref else choice
        buf.append(make_record(i, severity, is_ref))
        i += 1
        if len(buf) >= args.chunk:
            stored += service.add_records(buf)
            buf = []
            if stored % (args.chunk * 25) == 0:
                print(f"  ...{stored:,} stored ({time.perf_counter() - started:.1f}s elapsed)")
    if buf:
        stored += service.add_records(buf)
    build_elapsed = time.perf_counter() - started
    print(f"Build done: {stored:,} rows in {build_elapsed:.1f}s")

    query = " severity:error or severity:warn or severity:unknown or severity:n/a"

    print("\n=== Query BEFORE any ANALYZE has ever run ===")
    started = time.perf_counter()
    result = service.search(query, None, None, None, None, None, 2000)
    before_elapsed = time.perf_counter() - started
    print(f"BEFORE: {len(result.records)}/{result.total_matches} matches in {before_elapsed:.3f}s")

    print("\n=== Running ANALYZE log_records ===")
    started = time.perf_counter()
    service.store.connection.execute("ANALYZE log_records")
    service.store.connection.commit()
    analyze_elapsed = time.perf_counter() - started
    print(f"ANALYZE took {analyze_elapsed:.3f}s")

    print("\n=== Query AFTER ANALYZE ===")
    started = time.perf_counter()
    result = service.search(query, None, None, None, None, None, 2000)
    after_elapsed = time.perf_counter() - started
    print(f"AFTER: {len(result.records)}/{result.total_matches} matches in {after_elapsed:.3f}s")

    print("\n=== Summary ===")
    print(f"Rows: {stored:,}")
    print(f"Query before ANALYZE: {before_elapsed:.3f}s")
    print(f"ANALYZE cost:         {analyze_elapsed:.3f}s")
    print(f"Query after ANALYZE:  {after_elapsed:.3f}s")
    if after_elapsed > 0:
        print(f"Speedup: {before_elapsed / after_elapsed:.1f}x")

    service.close()


if __name__ == "__main__":
    main()
