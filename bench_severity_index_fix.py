"""Benchmark: v4.9.139 fix for timestamps_for_volume()/records_for_detection()
choosing a catastrophic query plan when the requested severities are RARE
relative to the whole table -- the exact regime Gal's real logscan.log hit
(timestamps_for_volume(severities=('ERROR', 'FATAL')) took 1625.824s to
return only 15,666 rows out of a much larger table).

Unlike bench_detection_query_scale.py (US-84, 2026-09-03), which used a
20% ERROR+FATAL mix and never dropped below DETECTION_MAX_RECORDS as a
fraction of the table, this benchmark deliberately uses a ~0.5% ERROR/
FATAL mix -- Gal's real database, dominated by a single mostly-INFO HDFS
import, is much closer to this regime. Prints OLD (planner default) vs.
NEW (cost-based INDEXED BY choice) timing for the identical query/data."""
import os
import random
import string
import sys
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, "/root/logscan_desktop_app")

from logscan_desktop_app.search_service import SearchService, _should_force_severity_index
from logscan_desktop_app._vendored_ingestion.normalizer import NormalizedLogRecord, Severity

random.seed(7)
base_ts = datetime(2020, 1, 1, tzinfo=timezone.utc)

db_path = "/tmp/bench_severity_index_fix.db"
for p in (db_path, db_path + "-wal", db_path + "-shm"):
    if os.path.exists(p):
        os.remove(p)

svc = SearchService(db_path=db_path)

# ~0.5% ERROR/FATAL, the rest a realistic INFO/WARN/DEBUG mix -- close to
# Gal's real HDFS-dominated database, not US-84's 20% synthetic mix.
SEVERITIES = (
    [Severity.INFO] * 800 + [Severity.DEBUG] * 150 + [Severity.WARN] * 45
    + [Severity.ERROR] * 4 + [Severity.FATAL] * 1
)
SOURCES = [f"source_{i}.log" for i in range(10)]


def make_batch(n, start_id):
    records = []
    for i in range(n):
        rid = start_id + i
        records.append(
            NormalizedLogRecord(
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
            )
        )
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

print(f"total rows inserted: {inserted}")

conn = svc.store.connection

# Warm up every self-heal index BEFORE timing anything -- calling
# timestamps_for_volume() cold (first call on a fresh connection) would
# fold idx_log_records_timestamp/is_timestamp_fallback/is_own_log's
# one-time index-BUILD cost (several seconds, paid exactly once ever)
# into the very first measurement, swamping the actual per-query cost
# this benchmark is trying to isolate. Real callers pay that build cost
# once per database's lifetime, not once per Dashboard rebuild.
timestamps, truncated = svc.timestamps_for_volume(severities=("ERROR", "FATAL"))

row = conn.execute(
    "SELECT (SELECT COALESCE(SUM(cnt),0) FROM severity_counts WHERE severity IN ('ERROR','FATAL')) AS matching, "
    "(SELECT COALESCE(SUM(cnt),0) FROM severity_counts) AS total"
).fetchone()
print(f"matching ERROR/FATAL rows: {row['matching']}  total rows: {row['total']}")
print("would force severity index:", _should_force_severity_index(conn, ("ERROR", "FATAL"), 200_000))

sql_old = (
    "SELECT timestamp FROM log_records WHERE severity IN ('ERROR','FATAL') "
    "AND is_timestamp_fallback = 0 AND is_own_log = 0 ORDER BY timestamp DESC LIMIT ?"
)
sql_new = (
    "SELECT timestamp FROM log_records INDEXED BY idx_log_records_severity "
    "WHERE severity IN ('ERROR','FATAL') AND is_timestamp_fallback = 0 AND is_own_log = 0 "
    "ORDER BY timestamp DESC LIMIT ?"
)

# Timed twice each, alternating order, to rule out cache-warming bias.
for label, sql in [
    ("OLD (planner default, no hint)", sql_old),
    ("NEW (forced idx_log_records_severity)", sql_new),
    ("NEW (forced idx_log_records_severity) rerun", sql_new),
    ("OLD (planner default, no hint) rerun", sql_old),
]:
    t0 = time.perf_counter()
    rows = conn.execute(sql, (200_001,)).fetchall()
    t1 = time.perf_counter()
    print(f"{label}: {t1 - t0:.3f}s  rows={len(rows)}")

old_rows = conn.execute(sql_old, (200_001,)).fetchall()
new_rows = conn.execute(sql_new, (200_001,)).fetchall()
print("results match:", [r[0] for r in old_rows] == [r[0] for r in new_rows] == timestamps[:len(new_rows)])

svc.close()
