"""Tests for DetectionService (v4.8: wiring US-09 clustering + US-11
ranking + US-10 spike detection to real ingested records for the first
time -- see detection_service.py's own module docstring for the "why",
and search_service.py's `records_for_detection`/`DETECTION_MAX_RECORDS`
for the read-side piece this depends on).

Pure Python/pytest, no qtbot -- DetectionService, like SearchService, has
zero Qt imports (see its module docstring) so this layer is testable
without a QApplication. Uses real ingested records (via ingest_file(),
same as test_search_service.py) rather than hand-built objects wherever
practical, matching this project's own "a real bug caught via real data"
precedent (US-09's own project notes) -- the one exception is the perf
sanity check at the bottom, which times the three vendored detection
packages directly against synthetic objects (storage/parsing throughput
is already covered/timed elsewhere -- see test_store_worker.py and
test_ingest_pipeline.py).

Run with: python -m pytest tests/test_detection_service.py -v
"""

import time
from datetime import datetime, timedelta, timezone

from logscan_desktop_app.detection_service import DetectionService
from logscan_desktop_app.ingest_pipeline import ingest_file
from logscan_desktop_app.search_service import SearchService

BASE = datetime(2026, 8, 11, 9, 0, 0)


def _log_line(dt, severity, message, stack=None):
    ts = dt.strftime("%Y-%m-%d %H:%M:%S,000")
    line = f"{ts} {severity} - {message}"
    if stack:
        line += "\n" + "\n".join(f"\tat {frame}" for frame in stack)
    return line


def _write_and_ingest(service, tmp_path, filename, lines):
    path = tmp_path / filename
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    result = ingest_file(str(path))
    return service.add_records(result.records)


# ==== clustering + ranking (US-09 + US-11) ====

def test_ranked_issues_clusters_repeated_errors_into_one_issue(tmp_path):
    service = SearchService(db_path=":memory:")
    lines = []
    # Same underlying bug, 5 occurrences, each with a slightly different
    # per-call user id in the message -- exactly what normalize_text()'s
    # <NUM> placeholder exists to collapse (US-09 AC1: "ignoring variable
    # data like IDs/timestamps").
    for i in range(5):
        lines.append(
            _log_line(
                BASE + timedelta(minutes=i),
                "ERROR",
                f"java.lang.Exception: timeout calling gateway for user {1000 + i}",
                stack=["com.example.Foo.bar(Foo.java:10)", "com.example.Foo.baz(Foo.java:20)"],
            )
        )
    # A different, unrelated error, occurring only once -- must NOT be
    # folded into the cluster above.
    lines.append(_log_line(BASE + timedelta(minutes=10), "ERROR", "java.io.IOException: disk full"))
    _write_and_ingest(service, tmp_path, "app.log", lines)

    detection = DetectionService(service)
    # No explicit `now` -- ranked_issues() defaults to the real current
    # time (tz-aware UTC), matching how the app actually calls it; BASE's
    # ~10-minute spread is negligible next to any real "now" far in the
    # future relative to it, so the occurrence-count factor (the thing
    # this test actually checks) still dominates cleanly.
    ranked, truncated = detection.ranked_issues()

    assert truncated is False
    assert len(ranked) == 2

    cluster = next(r for r in ranked if r.issue.occurrence_count == 5)
    singleton = next(r for r in ranked if r.issue.occurrence_count == 1)
    assert cluster.issue.error_type == "java.lang.Exception"
    assert singleton.issue.error_type == "java.io.IOException"
    assert cluster.total > singleton.total, (
        "5 occurrences of the same bug should outrank a single occurrence of a "
        "different one (US-11 AC1's occurrence-count factor)"
    )


def test_ranked_issues_ignores_non_error_severities_by_default(tmp_path):
    service = SearchService(db_path=":memory:")
    lines = [
        _log_line(BASE, "INFO", "server started"),
        _log_line(BASE + timedelta(seconds=1), "WARN", "slow response"),
    ]
    _write_and_ingest(service, tmp_path, "app.log", lines)

    detection = DetectionService(service)
    ranked, _truncated = detection.ranked_issues(now=BASE + timedelta(hours=1))
    assert ranked == [], (
        "clustering is ERROR/FATAL-only by default (US-09 AC1: \"errors/exceptions\") "
        "-- INFO/WARN records must not create issues"
    )


def test_ranked_issues_is_empty_with_no_ingested_data():
    service = SearchService(db_path=":memory:")
    detection = DetectionService(service)
    ranked, truncated = detection.ranked_issues()
    assert ranked == []
    assert truncated is False


# ==== spike detection (US-10) ====

def test_active_alerts_detects_a_real_volume_spike(tmp_path):
    service = SearchService(db_path=":memory:")
    lines = []
    # One lone error far in the past, purely to anchor detect_spikes()'s
    # per-group `first_ts` more than a full 60-bucket baseline window
    # before the burst below -- detector.py's own docstring calls this the
    # "cold-start guard": a group needs a FULL baseline window of history
    # before it's eligible to be flagged as spiking at all.
    lines.append(_log_line(BASE, "ERROR", "java.lang.Exception: one-off timeout"))
    # A burst of 6 errors within the same one-minute bucket, 90 minutes
    # later (comfortably past the default 60-bucket/60-minute baseline
    # window). baseline_avg for that bucket is ~0 (nothing in between), so
    # 6 >= min_current_count(5) alone is enough to trigger (detector.py:
    # "baseline_avg <= 0 or current >= threshold_multiplier * baseline_avg").
    burst_time = BASE + timedelta(minutes=90)
    for i in range(6):
        lines.append(
            _log_line(burst_time + timedelta(seconds=i), "ERROR", f"java.lang.Exception: gateway timeout {i}")
        )
    _write_and_ingest(service, tmp_path, "payment-service.log", lines)

    detection = DetectionService(service)
    events, truncated = detection.active_alerts()

    assert truncated is False
    assert len(events) == 1
    event = events[0]
    assert event.current_count == 6
    assert event.group_key.endswith("payment-service.log")


def test_active_alerts_is_empty_with_no_spike(tmp_path):
    service = SearchService(db_path=":memory:")
    lines = [_log_line(BASE + timedelta(minutes=i), "ERROR", "steady trickle") for i in range(3)]
    _write_and_ingest(service, tmp_path, "app.log", lines)

    detection = DetectionService(service)
    events, _truncated = detection.active_alerts()
    assert events == []


# ==== records_for_detection() caching (2026-08-13, AC per Gal: "again UI
# stall" -- IssuesView and AlertsView are both wired to the same
# resultsChanged signal, and each independently called ranked_issues()/
# active_alerts(), each doing its own full DETECTION_MAX_RECORDS-row fetch
# for the SAME underlying data. Caching keyed by SearchService.count()
# collapses that pair of fetches into one per rebuild cycle. ====

def test_ranked_issues_then_active_alerts_share_one_records_for_detection_call(tmp_path):
    service = SearchService(db_path=":memory:")
    lines = [_log_line(BASE, "ERROR", "java.lang.Exception: timeout")]
    _write_and_ingest(service, tmp_path, "app.log", lines)

    call_count = {"n": 0}
    real_records_for_detection = service.records_for_detection

    def counting_records_for_detection(*args, **kwargs):
        call_count["n"] += 1
        return real_records_for_detection(*args, **kwargs)

    service.records_for_detection = counting_records_for_detection

    detection = DetectionService(service)
    detection.ranked_issues()  # real tz-aware "now" default -- see other tests' own note on this
    detection.active_alerts()

    assert call_count["n"] == 1, (
        "ranked_issues() and active_alerts() must share one "
        "records_for_detection() fetch when nothing changed in between, "
        "not each do their own independent 200,000-row query"
    )


def test_records_for_detection_cache_refreshes_after_new_records_are_stored(tmp_path):
    service = SearchService(db_path=":memory:")
    _write_and_ingest(service, tmp_path, "app.log", [_log_line(BASE, "ERROR", "first error")])

    detection = DetectionService(service)
    first_ranked, _ = detection.ranked_issues()
    assert len(first_ranked) == 1

    # New data arrives (e.g. the next file in a batch import finishes
    # storing) -- the cache must NOT keep serving the stale pre-ingest
    # snapshot just because it happens to already hold a cached result.
    _write_and_ingest(
        service, tmp_path, "app2.log", [_log_line(BASE + timedelta(minutes=1), "ERROR", "second, different error")]
    )
    second_ranked, _ = detection.ranked_issues()
    assert len(second_ranked) == 2, "the cache must refresh once the underlying record count changes"


# ==== SearchService.records_for_detection()'s own truncation contract ====

def test_records_for_detection_reports_truncation_honestly(tmp_path):
    service = SearchService(db_path=":memory:")
    lines = [_log_line(BASE + timedelta(seconds=i), "ERROR", f"error number {i}") for i in range(10)]
    _write_and_ingest(service, tmp_path, "app.log", lines)

    records, truncated = service.records_for_detection(severities=("ERROR", "FATAL"), limit=10)
    assert len(records) == 10
    assert truncated is False

    records, truncated = service.records_for_detection(severities=("ERROR", "FATAL"), limit=5)
    assert len(records) == 5
    assert truncated is True


def test_records_for_detection_filters_by_severity(tmp_path):
    service = SearchService(db_path=":memory:")
    lines = [
        _log_line(BASE, "ERROR", "boom"),
        _log_line(BASE + timedelta(seconds=1), "INFO", "fine"),
        _log_line(BASE + timedelta(seconds=2), "WARN", "hmm"),
    ]
    _write_and_ingest(service, tmp_path, "app.log", lines)

    records, _truncated = service.records_for_detection(severities=("ERROR", "FATAL"))
    assert len(records) == 1
    assert records[0]["severity"] == "ERROR"


# ==== perf sanity check justifying DETECTION_MAX_RECORDS (search_service.py) ====


class _FakeRecord:
    """Duck-typed stand-in matching test_store_worker.py's own
    _FakeRecord pattern -- exercises cluster_records()/rank_issues()/
    detect_spikes() directly, bypassing SQLite/ingestion (already timed
    separately elsewhere) so this measures only what
    records_for_detection()'s cap is actually meant to bound."""

    def __init__(self, i: int, ts):
        self.id = f"rec-{i}"
        self.timestamp = ts
        self.severity = "ERROR"
        self.source = f"source-{i % 20}"
        # 500 distinct exception CLASS NAMES (not just a number inside an
        # otherwise-identical message) -- normalize_text() collapses bare
        # numbers to <NUM>, so "failure number {i % 500}" alone would
        # normalize to the SAME message for every record and defeat the
        # whole point of this test (caught during test-writing: an
        # earlier version of this fixture produced exactly 1 cluster
        # instead of the intended 500).
        self.message = f"com.example.Error{i % 500}Exception: failure"
        self.stack_trace = "\tat com.example.Foo.bar(Foo.java:10)"
        self.format = "generic"
        self.tags = []


def test_detection_pipeline_handles_200k_records_in_reasonable_time():
    """Justifies DETECTION_MAX_RECORDS's value (search_service.py's own
    comment references this test by name). Not a strict/tight benchmark
    -- a generous ceiling, just enough to catch a real regression (e.g.
    an accidentally-quadratic change to one of the three packages) rather
    than pin down an exact number that would make this test flaky on a
    loaded CI box."""
    n = 200_000
    base = datetime(2026, 8, 11, 9, 0, 0, tzinfo=timezone.utc)
    records = [_FakeRecord(i, base + timedelta(seconds=i)) for i in range(n)]

    from logscan_desktop_app._vendored_anomaly import detect_spikes
    from logscan_desktop_app._vendored_detection import cluster_records
    from logscan_desktop_app._vendored_ranking import rank_issues

    started = time.perf_counter()
    issues = cluster_records(records)
    ranked = rank_issues(issues, base + timedelta(days=3))
    events = detect_spikes(records)
    elapsed = time.perf_counter() - started

    assert len(issues) == 500, "500 distinct normalized messages (i % 500) should cluster into 500 issues"
    assert ranked
    assert isinstance(events, list)
    assert elapsed < 15.0, (
        f"clustering+ranking+spike-detection over {n:,} records took {elapsed:.1f}s on this "
        "machine -- if this creeps up over time, DETECTION_MAX_RECORDS (search_service.py) "
        "may need to come down to keep Issues/Alert Center responsive"
    )


# ==== US-50 (2026-08-23): shared cross-instance/cross-thread detection
# cache -- real evidence: Gal's own logscan.log showed
# DashboardRebuildWorker/AlertsEvaluateWorker/RankedIssuesWorker each
# construct their OWN throwaway DetectionService per run(), so the
# existing per-instance cache (added v4.8, exercised implicitly by the
# tests above) never helped across workers -- each redundantly re-fetched
# and re-clustered the SAME `records_for_detection()` result. See
# detection_service.py's module-level `_shared_detection_cache` comment
# for the full root-cause writeup. These tests spy directly on
# `SearchService.records_for_detection` (the expensive DB round trip
# `_detection_records()` exists to collapse) rather than timing anything,
# so they're deterministic and fast regardless of machine speed. ====

def test_two_detection_services_sharing_a_real_db_path_only_fetch_once(tmp_path, monkeypatch):
    db_path = str(tmp_path / "shared_detection_cache.db")

    fetch_calls = []
    real_records_for_detection = SearchService.records_for_detection

    def spying_records_for_detection(self, *args, **kwargs):
        fetch_calls.append(1)
        return real_records_for_detection(self, *args, **kwargs)

    monkeypatch.setattr(SearchService, "records_for_detection", spying_records_for_detection)

    # Two SEPARATE SearchService instances against the same real,
    # file-backed db_path -- exactly what DashboardRebuildWorker and
    # AlertsEvaluateWorker each independently construct (see their own
    # run() methods: `SearchService(db_path=self._db_path)`), not two
    # views sharing one Python object.
    service_a = SearchService(db_path=db_path)
    _write_and_ingest(service_a, tmp_path, "app.log", [_log_line(BASE, "ERROR", "boom")])
    detection_a = DetectionService(service_a)
    detection_b = DetectionService(SearchService(db_path=db_path))

    ranked, _ = detection_a.ranked_issues()
    assert len(ranked) == 1
    assert len(fetch_calls) == 1

    # A different service instance, different DetectionService, same
    # db_path and the same record count -- must reuse the shared cache,
    # not pay for a second identical fetch.
    events, _ = detection_b.active_alerts()
    assert len(fetch_calls) == 1, (
        "a second DetectionService against the same db_path/count must hit "
        "the shared cache, not re-fetch records_for_detection()"
    )

    # Once the record count actually changes, the cache must be
    # invalidated and a fresh fetch must happen -- this is not "always
    # return the first answer forever".
    _write_and_ingest(service_a, tmp_path, "app2.log", [_log_line(BASE, "ERROR", "bang")])
    clustered, _ = detection_b.clustered_issues()
    assert len(clustered) == 2
    assert len(fetch_calls) == 2, "a real count change must invalidate the shared cache and re-fetch"


def test_memory_db_detection_services_never_share_the_cache(monkeypatch):
    """Every test in this file (and most of this codebase) uses
    db_path=":memory:" -- each such SearchService connection is its own
    isolated, empty database that merely happens to share that literal
    path string. Caching across instances keyed only on that string would
    silently leak one instance's records into a completely unrelated one
    the moment their counts happened to match (e.g. both 0). Confirms
    _detection_records() deliberately skips the shared cache entirely
    for ":memory:", falling back to each instance's own per-instance
    cache only."""
    fetch_calls = []
    real_records_for_detection = SearchService.records_for_detection

    def spying_records_for_detection(self, *args, **kwargs):
        fetch_calls.append(1)
        return real_records_for_detection(self, *args, **kwargs)

    monkeypatch.setattr(SearchService, "records_for_detection", spying_records_for_detection)

    service_a = SearchService(db_path=":memory:")
    service_b = SearchService(db_path=":memory:")
    detection_a = DetectionService(service_a)
    detection_b = DetectionService(service_b)

    # Both start empty (count=0) -- if the shared cache were (incorrectly)
    # keyed on ":memory:" too, detection_b's call below would wrongly
    # reuse detection_a's cached (empty) result instead of hitting its
    # own, separate, also-empty database.
    detection_a.ranked_issues()
    detection_b.ranked_issues()
    assert len(fetch_calls) == 2, (
        "two separate ':memory:' instances must never share the detection "
        "cache, even when their counts happen to match"
    )
