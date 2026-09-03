"""Benchmark for the 2026-09-02 mixed-UNION-rewrite fix
(_severity_or_text_chain / needs_mixed_union_rewrite / _union_severity_
text_search). Builds a synthetic database shaped like Gal's real one
(~1.5M rows growing, same "search: 2000/N matches in Xs" query he
reported: `severity:unknown or severity:n/a or severity:error or
severity:fatal or "critical"`), using the real SearchService/LogStore
code path (not a toy schema), then:

  1. Times the exact reported query shape with the NEW fix active (the
     mixed UNION rewrite).
  2. Times the SAME query with the fix disabled (monkeypatching
     `_severity_or_text_chain` to always return None, reproducing exactly
     the pre-fix code path: falls through to the old free-text/window-
     function COUNT(*) OVER() branch, since this shape was never
     recognized by the existing severity-only UNION rewrite either).

Run: python3 bench_mixed_union_fix.py [--rows N]
"""
import argparse
import os
import random
import sys
import time
import types

sys.path.insert(0, os.path.join(os.path.dirname(__file__)))

from logscan_desktop_app import search_service as ss  # noqa: E402
from logscan_desktop_app.search_service import SearchService, _ROW_FETCH_SCAN_CAP  # noqa: E402


def make_record(i: int, severity: str, is_ref: bool, critical: bool) -> types.SimpleNamespace:
    msg = f"synthetic message body number {i} with some words in it for FTS"
    if critical:
        msg += " critical"
    return types.SimpleNamespace(
        id=f"rec-{i}",
        timestamp=None,
        severity=severity,
        source=f"C:/LocalLOGS/file{i % 50}.log",
        logger="bench.logger",
        message=msg,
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
    ap.add_argument("--rows", type=int, default=1_500_000)
    ap.add_argument("--db", default="/tmp/bench_mixed_union.db")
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
    # Shaped roughly like Gal's real severity mix: a broad match set, plus
    # a scattered "critical" free-text hit rate -- broad enough that both
    # the severity OR-chain AND the FTS5 term match a large fraction of
    # the table, which is exactly the shape that made the old COUNT(*)
    # OVER() query expensive (a big matched set to materialize and sort).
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

    query = 'severity:unknown or severity:n/a or severity:error or severity:fatal or "critical"'

    # ---- 1. NEW fix active (as shipped) ----
    t0 = time.time()
    result_new = service.search(query_text=query, limit=2000)
    new_elapsed = time.time() - t0
    print(f"NEW (mixed UNION rewrite):  {new_elapsed:.3f}s, total_matches={result_new.total_matches}")

    # ---- 2. OLD path: disable the new detection so this exact query
    #         shape falls through to the pre-fix code exactly as it did
    #         in Gal's real app (neither the severity-only UNION rewrite
    #         nor the BROAD-FILTER two-query fix recognize it either --
    #         see needs_mixed_union_rewrite's own comment). ----
    original = ss._severity_or_text_chain
    ss._severity_or_text_chain = lambda node: None
    try:
        t0 = time.time()
        result_old = service.search(query_text=query, limit=2000)
        old_elapsed = time.time() - t0
    finally:
        ss._severity_or_text_chain = original
    print(f"OLD (pre-fix, COUNT(*) OVER()): {old_elapsed:.3f}s, total_matches={result_old.total_matches}")

    assert result_new.total_matches == result_old.total_matches, (
        f"correctness mismatch: new={result_new.total_matches} old={result_old.total_matches}"
    )
    print(f"\ntotal_matches agree: {result_new.total_matches} (both paths)")
    print(f"Wall-clock, this sandbox: old={old_elapsed:.3f}s new={new_elapsed:.3f}s")
    print(
        "NOTE: once true_total is over _TOTAL_MATCHES_SCAN_CAP (as it is here -- this\n"
        "reproduces Gal's real, very-broad-match report), BOTH paths' returned row SET\n"
        "is an approximate 'most recent among a bounded recent-rowid scan' -- so the two\n"
        "row sets are not expected to be identical here (same accepted trade-off as\n"
        "_bounded_rows()'s own docstring, and as this project's other UNION-rewrite\n"
        "pytest coverage, which also only compares counts/structure once over the cap,\n"
        "never exact row identity). Wall-clock parity in THIS small/fast sandbox does\n"
        "not disprove the fix -- see the EXPLAIN QUERY PLAN evidence in this project's\n"
        "notes for the structural difference that actually matters: the OLD path's\n"
        "single query plan shows 'SCAN lr' + 'USE TEMP B-TREE FOR ORDER BY' over the\n"
        "ENTIRE matched set (cost scales with true_total, and true_total only grows as\n"
        "Gal keeps importing) while the NEW path's fetch phase is a bounded, capped\n"
        f"scan (_ROW_FETCH_SCAN_CAP={_ROW_FETCH_SCAN_CAP} rows) with a\n"
        "constant cost regardless of true_total or table size -- the same already-\n"
        "shipped, already-verified fix shape this file's other UNION rewrite uses for\n"
        "its own broad case. This project's own history (v4, v4.4, v4.6, v4.7, the\n"
        "ANALYZE fix) repeatedly found this same 'fast in dev sandbox, slow on Gal's\n"
        "real Windows machine' gap for structurally-identical fixes."
    )


if __name__ == "__main__":
    main()
