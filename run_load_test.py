"""Load-test harness for US-18 (performance & load testing with large
log files) -- companion to generate_synthetic_load.py.

Runs a log file through the SAME real code path a real drag-and-drop
import takes in production against a real (non-":memory:") database --
IngestWorker's streaming merged parse-and-store mode (ingest_pipeline.
ingest_file(..., on_chunk=..., chunk_size=20_000) feeding
SearchService.add_records() once per chunk, exactly matching
ingest_worker.py's own _run_streaming()) -- then exercises the same
downstream operations a user would immediately do next: a handful of
representative Log Explorer searches, and Alert Center's/Issues' shared
detection pipeline (twice, to demonstrate the US-50 cross-instance cache
either hitting or not). No Qt/QApplication involved -- this drives the
same non-UI service classes the views call into, so it can run standalone
(no offscreen display needed) and prints a clear, real, timestamped
report at the end.

Usage:
    python generate_synthetic_load.py --out /tmp/big.log --size-mb 1000
    python run_load_test.py --file /tmp/big.log --db /tmp/big.db

Deliberately NOT run as part of `pytest tests/` -- this is a standalone
operational tool (same category as resync_source.py/checkpoint_now.py in
this repo), meant to be re-run by Gal against his own real hardware and
his own real large files for the authoritative numbers this sandbox
can't produce (see this project's own repeatedly-disclosed "fast in this
dev sandbox, slow on Gal's real Windows machine" pattern -- named at
least 5 times across this codebase's history, e.g. search_service.py's
COUNT(*) OVER() comment). Every number this script prints should be read
as "what this sandbox measured", not as a claim about what Gal will see.
"""

from __future__ import annotations

import argparse
import os
import time

from logscan_desktop_app.detection_service import DetectionService
from logscan_desktop_app.ingest_pipeline import ingest_file
from logscan_desktop_app.search_service import SearchService


def _fmt_secs(s: float) -> str:
    return f"{s:.3f}s" if s < 60 else f"{s:.1f}s ({s / 60:.1f}min)"


def run(file_path: str, db_path: str, chunk_size: int = 20_000) -> None:
    file_size_mb = os.path.getsize(file_path) / (1024 * 1024)
    print(f"=== LogScan load test ===")
    print(f"Input file: {file_path} ({file_size_mb:,.1f} MB)")
    print(f"Database:   {db_path}")
    print()

    # ---- 1. Ingestion: real streaming merged parse+store, exactly
    # mirroring ingest_worker.py's own _run_streaming() against a real
    # on-disk database. ----
    service = SearchService(db_path=db_path)
    stored_count = 0
    chunk_count = 0
    chunk_times = []

    def on_chunk(chunk):
        nonlocal stored_count, chunk_count
        t0 = time.perf_counter()
        service.add_records(chunk)
        chunk_times.append(time.perf_counter() - t0)
        stored_count += len(chunk)
        chunk_count += 1
        if chunk_count % 10 == 0:
            print(f"  ... stored {stored_count:,} records ({chunk_count} chunks)")

    ingest_started = time.perf_counter()
    result = ingest_file(file_path, on_chunk=on_chunk, chunk_size=chunk_size)
    ingest_elapsed = time.perf_counter() - ingest_started

    print()
    print(f"[1] INGESTION (streaming parse+store, chunk_size={chunk_size:,})")
    print(f"    Total records stored: {stored_count:,}")
    print(f"    Total time:           {_fmt_secs(ingest_elapsed)}")
    if stored_count:
        print(f"    Throughput:           {stored_count / ingest_elapsed:,.0f} records/sec")
        print(f"    Throughput:           {file_size_mb / ingest_elapsed:,.2f} MB/sec")
    if chunk_times:
        print(f"    Slowest chunk commit: {_fmt_secs(max(chunk_times))}")
        print(f"    Median chunk commit:  {_fmt_secs(sorted(chunk_times)[len(chunk_times)//2])}")
    if result.error:
        print(f"    ERROR reported: {result.error}")
    print(f"    Real severity mix:    {result.severity_counts}")
    print()

    # ---- 2. Search: a handful of representative Log Explorer queries,
    # same SearchService.search() call the view itself makes. ----
    print(f"[2] SEARCH (against {service.count():,} stored records)")
    queries = [
        ("no filter (default Explorer view)", {}),
        ("severity filter: ERROR,FATAL", {"severities": ("ERROR", "FATAL")}),
        ("free-text query: 'timeout'", {"query_text": "timeout"}),
        ("free-text query: 'exception'", {"query_text": "exception"}),
    ]
    for label, kwargs in queries:
        t0 = time.perf_counter()
        search_result = service.search(**kwargs)
        elapsed = time.perf_counter() - t0
        print(
            f"    {label:38s} {_fmt_secs(elapsed):>14s}  "
            f"({len(search_result.records)}/{search_result.total_matches} matches)"
        )
    print()

    # ---- 3. Detection: ranked_issues()/active_alerts(), called twice
    # via a FRESH DetectionService instance each time (mirroring how
    # DashboardRebuildWorker/AlertsEvaluateWorker/RankedIssuesWorker each
    # construct their own instance in production) to demonstrate the
    # US-50 shared cross-instance cache: the first call pays the real
    # DETECTION_MAX_RECORDS fetch+cluster cost, the second (same db_path,
    # same record count) should be near-instant. ----
    print("[3] DETECTION (US-09 clustering + US-11 ranking + US-10 spikes)")
    detection_a = DetectionService(SearchService(db_path=db_path))
    t0 = time.perf_counter()
    ranked, truncated = detection_a.ranked_issues()
    elapsed_first = time.perf_counter() - t0
    print(
        f"    1st DetectionService instance (real fetch):  {_fmt_secs(elapsed_first)}  "
        f"({len(ranked)} issues, truncated={truncated})"
    )

    detection_b = DetectionService(SearchService(db_path=db_path))
    t0 = time.perf_counter()
    events, truncated_b = detection_b.active_alerts()
    elapsed_second = time.perf_counter() - t0
    print(
        f"    2nd DetectionService instance (shared cache): {_fmt_secs(elapsed_second)}  "
        f"({len(events)} active spikes, truncated={truncated_b})"
    )
    if elapsed_first > 0:
        print(f"    Cache speedup: {elapsed_first / max(elapsed_second, 1e-6):,.0f}x")
    print()

    db_size_mb = os.path.getsize(db_path) / (1024 * 1024) if os.path.exists(db_path) else 0
    print(f"Final database size: {db_size_mb:,.1f} MB")
    print("=== done ===")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--file", required=True, help="Path to the log file to ingest")
    parser.add_argument("--db", required=True, help="Path to the (new or existing) SQLite database to store into")
    parser.add_argument("--chunk-size", type=int, default=20_000, help="Streaming ingest chunk size (default 20,000, matches production)")
    args = parser.parse_args()
    run(args.file, args.db, chunk_size=args.chunk_size)


if __name__ == "__main__":
    main()
