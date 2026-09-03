"""US-84 part 3 benchmark: how many redundant records_for_detection()
fetches happen when several "worker" threads (simulating Dashboard/
Issues/Alerts, each with its own DetectionService) repeatedly call in
against a REAL db_path while another thread keeps inserting new rows
concurrently (simulating a heavy batch import) -- OLD (exact-count-match
cache) vs NEW (bounded-staleness tolerant cache)."""
import os
import sys
import threading
import time

sys.path.insert(0, "/root/logscan_desktop_app")

from logscan_desktop_app import detection_service
from logscan_desktop_app.detection_service import DetectionService
from logscan_desktop_app.search_service import SearchService
from logscan_desktop_app._vendored_ingestion.normalizer import NormalizedLogRecord, Severity
from datetime import datetime, timedelta, timezone

BASE_TS = datetime(2020, 1, 1, tzinfo=timezone.utc)


def make_records(n, start_id):
    out = []
    for i in range(n):
        rid = start_id + i
        out.append(NormalizedLogRecord(
            id=f"rec-{rid}",
            timestamp=BASE_TS + timedelta(seconds=rid),
            severity=Severity.ERROR,
            source="a.log",
            logger=None,
            message=f"error message {rid % 50}",
            stack_trace=None,
            tags=[],
            raw_line="raw",
            format="generic",
            redacted_fields=[],
            file_offset=rid * 50,
            line_number=rid,
            ingested_at=time.time(),
        ))
    return out


def run_scenario(label, count_tolerance, max_age):
    db_path = f"/tmp/bench_cache_tolerance_{label}.db"
    for p in (db_path, db_path + "-wal", db_path + "-shm"):
        if os.path.exists(p):
            os.remove(p)

    detection_service.DETECTION_CACHE_COUNT_TOLERANCE = count_tolerance
    detection_service.DETECTION_CACHE_MAX_AGE_SECONDS = max_age
    # Reset shared cache between scenarios.
    detection_service._shared_detection_cache.update(
        {"db_path": None, "count": None, "records": [], "truncated": False, "computed_at": None}
    )

    seed_service = SearchService(db_path=db_path)
    seed_service.add_records(make_records(1000, 0))  # seed so first calls have real data
    seed_service.close()

    fetch_calls = []
    real_records_for_detection = SearchService.records_for_detection

    def spying(self, *args, **kwargs):
        fetch_calls.append(1)
        return real_records_for_detection(self, *args, **kwargs)

    SearchService.records_for_detection = spying

    stop = threading.Event()
    next_id = [1000]
    lock = threading.Lock()

    def inserter():
        # Mimics a real, fast, back-to-back batch import: ~2000 rows/sec.
        # Own SearchService/connection -- sqlite3 connections are not
        # shareable across threads.
        svc = SearchService(db_path=db_path)
        while not stop.is_set():
            with lock:
                batch = make_records(200, next_id[0])
                next_id[0] += 200
            svc.add_records(batch)
            time.sleep(0.1)
        svc.close()

    def worker(name):
        # Mimics Dashboard/Issues/Alerts each independently constructing
        # their own DetectionService per run and calling in every ~0.4s
        # (roughly IngestedStore's own 0.3s throttle plus real work time).
        svc = SearchService(db_path=db_path)
        det = DetectionService(svc)
        while not stop.is_set():
            det.ranked_issues()
            det.active_alerts()
            time.sleep(0.4)
        svc.close()

    threads = [threading.Thread(target=inserter, daemon=True)]
    for name in ("dashboard", "issues", "alerts"):
        threads.append(threading.Thread(target=worker, args=(name,), daemon=True))
    for t in threads:
        t.start()

    time.sleep(6.0)
    stop.set()
    for t in threads:
        t.join(timeout=2)

    SearchService.records_for_detection = real_records_for_detection
    print(f"{label}: {len(fetch_calls)} real records_for_detection() calls over 6s "
          f"(tolerance={count_tolerance}, max_age={max_age}s)")
    return len(fetch_calls)


old = run_scenario("old_exact_match", count_tolerance=0, max_age=0.0)
new = run_scenario("new_tolerant", count_tolerance=2000, max_age=3.0)
print(f"\nReduction: {old} -> {new} real fetches ({(1 - new / old) * 100:.0f}% fewer)" if old else "n/a")
