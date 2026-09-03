"""Benchmark: does records_for_detection()'s SQL query itself get slower
as total log_records table size grows, independent of the 200K LIMIT?
Synthetic dataset: mix of INFO/WARN/ERROR/FATAL, growing table size."""
import random
import string
import sys
import time
import os
from datetime import datetime, timedelta, timezone

sys.path.insert(0, "/root/logscan_desktop_app")

from logscan_desktop_app.search_service import SearchService
from logscan_desktop_app._vendored_ingestion.normalizer import NormalizedLogRecord
from logscan_desktop_app._vendored_ingestion.normalizer import Severity

random.seed(42)
base_ts = datetime(2020, 1, 1, tzinfo=timezone.utc)

db_path = "/tmp/bench_detection_scale.db"
for p in (db_path, db_path + "-wal", db_path + "-shm"):
    if os.path.exists(p):
        os.remove(p)

svc = SearchService(db_path=db_path)

SEVERITIES = [Severity.INFO] * 60 + [Severity.WARN] * 20 + [Severity.ERROR] * 15 + [Severity.FATAL] * 5
SOURCES = [f"source_{i}.log" for i in range(10)]

def make_batch(n, start_id):
    records = []
    for i in range(n):
        rid = start_id + i
        records.append(NormalizedLogRecord(
            id=f"rec-{rid}",
            timestamp=base_ts + timedelta(seconds=rid),
            severity=random.choice(SEVERITIES),
            source=random.choice(SOURCES),
            logger=None,
            message="synthetic message " + "".join(random.choices(string.ascii_lowercase, k=20)),
            stack_trace=None,
            tags=[],
            raw_line="raw synthetic line",
            format="generic",
            redacted_fields=[],
            file_offset=i * 100,
            line_number=i,
            ingested_at=time.time(),
        ))
    return records

BATCH = 50_000
TOTAL_TARGET = 2_000_000
inserted = 0
next_id = 0

while inserted < TOTAL_TARGET:
    batch = make_batch(BATCH, next_id)
    next_id += BATCH
    svc.add_records(batch)
    inserted += BATCH

    started = time.perf_counter()
    rows, truncated = svc.records_for_detection(severities=("ERROR", "FATAL"))
    elapsed = time.perf_counter() - started
    print(f"total_rows={inserted:>9}  records_for_detection={elapsed:6.3f}s  returned={len(rows):>7} truncated={truncated}")

svc.close()
