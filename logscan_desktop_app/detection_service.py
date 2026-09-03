"""Wires US-09's clustering (`_vendored_detection`), US-11's ranking
(`_vendored_ranking`), and US-10's spike detection (`_vendored_anomaly`)
into a single app-level object the UI talks to: `DetectionService` --
the Issues/Alert Center analogue of `search_service.py`'s `SearchService`
for Log Explorer.

Why this module exists (v4.8, 2026-08-12): US-09/US-10/US-11 were each
built and tested as standalone packages, and Issues/Alert Center have
shown real numbers from this project's own real error.log in their
sample placeholder data since US-13 -- but nothing actually called any of
the three packages against real ingested records until now. `main_window.py`
constructed `IssuesView()`/`AlertsView()` with no arguments at all;
`sample_data.py`'s `TOP_ISSUES`/`ACTIVE_ALERTS` were the entire "Issues"/
"Alert Center" experience regardless of what was actually ingested. This
module is what closes that gap: it reads real records back out of the
same `SearchService`/database `AddLogsView` already writes to, and runs
them through the three detection packages to produce real ranked issues
and real spike alerts.

Kept Qt-free on purpose (same reasoning as search_service.py's own module
docstring): pure Python, unit-testable without a QApplication/qtbot.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import List, Optional, Tuple

from logscan_desktop_app._vendored_anomaly import SpikeEvent, detect_spikes
from logscan_desktop_app._vendored_detection import Issue, cluster_records
from logscan_desktop_app._vendored_ranking import IssueScore, rank_issues
from logscan_desktop_app.app_logging import get_logger
from logscan_desktop_app.search_service import SearchService

logger = get_logger(__name__)

__all__ = ["DetectionService", "DetectionRecord"]

# Only ERROR/FATAL records feed both clustering and spike detection here.
# This matches logscan_detection.cluster.DEFAULT_SEVERITIES (US-09 AC1's
# own "errors/exceptions" wording -- cluster_records() would apply this
# same filter internally even if we didn't pre-filter, since it defaults
# severities=("ERROR","FATAL")) and keeps Alert Center's "error volume
# spike" (AC1's own worked example) about actual errors, not WARN/INFO
# noise that would otherwise be free to trigger a false "spike". Filtering
# in the SQL query (records_for_detection), not just in-process, also
# means DETECTION_MAX_RECORDS' cap is spent entirely on records that
# actually matter for detection, not diluted by INFO/DEBUG noise.
_DETECTION_SEVERITIES = ("ERROR", "FATAL")

# US-50 (2026-08-23, per Gal: real logscan.log evidence of a "(Not
# Responding)" freeze after a large multi-file import -- HPC.log's
# 433,393 lines plus two ~52K/137K-line OpenStack files pushed the total
# record count well past DETECTION_MAX_RECORDS). Real timings from that
# log: dashboard_rebuild_worker 12-23s, alerts_evaluate_worker 16-23s,
# ranked_issues_worker 5-7s -- each one climbing as more data was added,
# several firing back-to-back. Root cause: DashboardRebuildWorker,
# AlertsEvaluateWorker, and RankedIssuesWorker each construct their OWN
# throwaway `DetectionService(search_service)` per run (see each
# worker's own run() method) -- so the per-INSTANCE cache below
# (`self._cache_count`/`self._cache_records`, added back in v4.8 for a
# different but related freeze) never actually helps across workers, only
# within a single call chain of one worker's own run. All three workers'
# public methods (ranked_issues/clustered_issues/active_alerts) share the
# exact same underlying `_detection_records()` call -- a
# DETECTION_MAX_RECORDS=200,000-row SQL fetch plus per-row
# DetectionRecord conversion -- so when several workers run against the
# SAME total record count (exactly what happens when Dashboard/Alerts/
# Issues all want to refresh around the same ingest event), they were
# each redundantly paying for that same expensive fetch from scratch.
#
# This module-level, cross-thread cache is deliberately a DIFFERENT class
# of fix than the earlier signal-debouncing attempt this file's own
# DetectionService.__init__ comment already discloses as having caused a
# stale-data regression and a crash in testing -- it doesn't touch when
# or how often a rebuild is triggered at all, only what happens once one
# starts: if the total record count hasn't changed since the last
# computation (from ANY worker, on ANY thread), reuse that result instead
# of paying for a second or third identical fetch+convert. Safe to share
# across threads under the GIL since the cached value is a plain,
# immutable list of DetectionRecord dataclass instances -- no live SQLite
# handle or Qt object ever crosses a thread boundary. Deliberately keyed
# on `db_path` and SKIPPED entirely for ":memory:" (every test in this
# codebase uses one): each ":memory:" connection is its own isolated,
# unrelated database that happens to share that literal path string, so
# caching across instances by that string alone would silently leak one
# test's/instance's records into an unrelated one. A real, file-backed
# database path (production) doesn't have that ambiguity.
_shared_detection_cache_lock = threading.Lock()
_shared_detection_cache = {"db_path": None, "count": None, "records": [], "truncated": False, "computed_at": None}

# US-84 part 3 (2026-09-03, Gal's own real evidence -- a fresh logscan.log
# plus a py-spy dump from a heavy, sustained batch-import session: 13
# large files queued back to back, 600K+ records stored in ~10 minutes):
# the exact-count-match caching above essentially never actually HIT
# during active import. DashboardRebuildWorker/AlertsEvaluateWorker/
# RankedIssuesWorker each construct their own throwaway DetectionService
# per run (see the comment above), and by the time one worker's own
# detection pass finished -- a synthetic benchmark
# (bench_detection_cache_tolerance_fix.py) confirmed records_for_detection()
# itself plateaus around ~5s once DETECTION_MAX_RECORDS is hit, regardless
# of how large the table grows past that -- thousands of new rows had
# already landed from OTHER files still importing concurrently, so the
# row count had already moved on and the next call (a different worker,
# or even the SAME AlertsEvaluateWorker's own `_evaluate_new_error_type()`
# followed by `_evaluate_spike()`) missed the cache and re-paid the full
# cost for what is, in substance, the same underlying data. Gal's own log
# showed AlertsEvaluateWorker.evaluate() alone taking up to 52.9s in one
# call -- worse than a single Dashboard rebuild -- for exactly this
# reason: two back-to-back cache misses (clustered_issues() then
# active_alerts()) within the same evaluate() cycle.
#
# Fix: tolerate a BOUNDED amount of staleness on cache reuse -- both a
# max age and a max row-count drift -- instead of requiring an exact
# count match. This is deliberately a bounded-staleness CACHING change,
# not a change to when or how often a rebuild/evaluate() is triggered --
# the same distinction the original shared-cache comment above already
# draws, and the reason the EARLIER signal-debouncing attempt's stale-
# data-and-crash regression (also referenced above) doesn't apply here:
# every real call still runs and still returns a real, recent answer --
# it may just be a few thousand rows and a couple of seconds behind the
# absolute latest insert, which is already within the noise of
# DETECTION_MAX_RECORDS' own truncation (a result that only ever covers
# "the N most recent records" to begin with, never literally every row
# ever ingested). Numbers chosen conservatively and disclosed here so
# they're easy to revisit: 2,000 rows is 1% of
# DETECTION_MAX_RECORDS=200,000, and 3.0s is comfortably under the 5-25s+
# a single real detection pass was observed taking on Gal's own machine
# -- so this can only ever skip a fetch that was about to reproduce a
# result the cache already effectively has, never leave genuinely new
# data unpicked-up for long.
DETECTION_CACHE_MAX_AGE_SECONDS = 3.0
DETECTION_CACHE_COUNT_TOLERANCE = 2000


def _cache_is_fresh_enough(cached_count: Optional[int], cached_at: Optional[float], current_count: int) -> bool:
    """True if a cached detection result (computed at `cached_count` rows,
    at monotonic time `cached_at`) is close enough to `current_count` --
    in both row-count drift and elapsed time -- to reuse instead of
    paying for a fresh records_for_detection()+cluster+rank/spike-detect
    pass. See DETECTION_CACHE_MAX_AGE_SECONDS/DETECTION_CACHE_COUNT_TOLERANCE
    above for the bounds and the real evidence behind them. Uses
    `time.monotonic()` (not `datetime.now()`), same reasoning as
    ingested_store.py's own `_THROTTLE_SECONDS` mechanism -- immune to
    wall-clock/DST adjustments, and referenced as `time.monotonic()`
    (not aliased at import time) so tests can monkeypatch this module's
    `time.monotonic` directly."""
    if cached_count is None or cached_at is None:
        return False
    if abs(current_count - cached_count) > DETECTION_CACHE_COUNT_TOLERANCE:
        return False
    return (time.monotonic() - cached_at) <= DETECTION_CACHE_MAX_AGE_SECONDS


@dataclass
class DetectionRecord:
    """Adapts one SearchService row (a plain dict; `timestamp` is an ISO
    8601 string, or None) into the attribute shape logscan_detection /
    logscan_anomaly / logscan_ranking duck-type against -- id / timestamp
    / severity / source / message / stack_trace / format / tags. Same
    reasoning as explorer_view.py's own `_DisplayRow` adapter, just for
    the detection packages' shape instead of the UI's.

    `timestamp` here is a real `datetime`, not a string -- both
    detect_spikes() (bucket math: `r.timestamp - first_ts`) and
    rank_issues() (recency/new scoring: `now - last_seen`) subtract two
    timestamps, which a plain ISO string can't do.
    """

    id: str
    timestamp: Optional[datetime]
    severity: str
    source: str
    message: str
    stack_trace: Optional[str]
    format: str
    tags: List[str]


def _parse_timestamp(value: Optional[str]) -> Optional[datetime]:
    """Best-effort ISO 8601 -> datetime, defaulting to UTC when the stored
    string has no timezone info (matches search_service.py's own
    `_parse_iso` helper for the histogram). Never raises -- a single
    unparseable timestamp should drop that one record from
    spike/recency-sensitive math (both detect_spikes() and rank_issues()
    already treat `timestamp=None`/`last_seen=None` as "no chronology
    signal", not an error), not crash the whole Issues/Alert Center
    rebuild."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _to_detection_record(row: dict) -> DetectionRecord:
    return DetectionRecord(
        id=row.get("id"),
        timestamp=_parse_timestamp(row.get("timestamp")),
        severity=row.get("severity") or "UNKNOWN",
        source=row.get("source") or "",
        message=row.get("message") or "",
        stack_trace=row.get("stack_trace"),
        format=row.get("format") or "generic",
        tags=row.get("tags") or [],
    )


class DetectionService:
    """One instance lives on MainWindow (same lifetime pattern as
    SearchService/IngestedStore), sharing the same SearchService -- and so
    the same underlying database -- that AddLogsView writes to and
    Explorer reads from. Issues/Alert Center are read-only consumers of
    the exact same persisted records, not a separate store: nothing here
    ever writes to the database. Reads ARE cached (see
    `_detection_records()`/`_cache_is_fresh_enough()`), bounded to a few
    seconds and a small row-count drift (US-84 parts 1-3) purely to avoid
    redundantly re-paying an expensive detection pass for what is, in
    substance, the same underlying data -- a rebuild always reflects
    everything stored so far within that small, disclosed bound, never
    indefinitely stale.
    """

    def __init__(self, search_service: SearchService) -> None:
        self._search_service = search_service
        # Added 2026-08-13 (AC per Gal: "again UI stall" -- a real
        # logscan.log from a big import showed "(Not Responding)").
        # IssuesView and AlertsView are both wired to the SAME
        # IngestedStore.resultsChanged signal, and each independently
        # calls into this service on every rebuild: ranked_issues() ->
        # _detection_records() -> records_for_detection() (a fresh
        # DETECTION_MAX_RECORDS=200,000-row query + per-row object
        # conversion), and active_alerts() does the exact same fetch
        # again, completely independently -- two full 200K-row round
        # trips to SQLite for the SAME underlying data, back to back, on
        # every single file that finishes storing. Since both views
        # rebuild off the same resultsChanged emission, the record set
        # hasn't changed between the two calls -- caching keyed by a
        # cheap `SearchService.count()` (a single `SELECT COUNT(*)`, far
        # cheaper than re-fetching and re-converting 200,000 full rows)
        # collapses that pair of fetches into one per rebuild, cutting
        # this service's own cost roughly in half without changing what
        # either view sees. This does NOT address the separate, larger
        # issue of a big batch import triggering many back-to-back
        # rebuilds in the first place -- see
        # claude/us-05-ingestion-module-notes.md / the backlog for that
        # follow-up, deliberately not rushed into this same change after
        # an earlier signal-debouncing attempt introduced a stale-data
        # regression and a crash in testing.
        self._cache_count: Optional[int] = None
        self._cache_computed_at: Optional[float] = None
        self._cache_records: List[DetectionRecord] = []
        self._cache_truncated: bool = False

    def _detection_records(self) -> Tuple[List[DetectionRecord], bool]:
        current_count = self._search_service.count()
        # This instance's own opportunistic short-circuit stays an EXACT
        # count match, deliberately unchanged from before US-84 part 3 --
        # it's what every ":memory:" test in this codebase relies on
        # (no shared-cache path exists for ":memory:" at all, see
        # `share_cache` below, so this exact check is the ONLY thing
        # that would otherwise make a test's second call, one record
        # later, wrongly reuse a stale result). The bounded-staleness
        # TOLERANCE (see DETECTION_CACHE_MAX_AGE_SECONDS/
        # DETECTION_CACHE_COUNT_TOLERANCE's own module comment) lives
        # entirely in the SHARED cross-thread cache check just below --
        # which still covers the same-instance-two-calls-with-a-
        # concurrent-insert-in-between case (e.g. AlertsEvaluateWorker's
        # own clustered_issues() then active_alerts()) just as well:
        # this instance's own prior fetch already wrote itself into the
        # shared cache too, so falling through to that check on an exact-
        # match miss still finds it, tolerantly, without this outer gate
        # needing to know about tolerance itself.
        if current_count != self._cache_count:
            db_path = self._search_service.db_path
            share_cache = db_path != ":memory:"
            if share_cache:
                with _shared_detection_cache_lock:
                    if _shared_detection_cache["db_path"] == db_path and _cache_is_fresh_enough(
                        _shared_detection_cache["count"], _shared_detection_cache["computed_at"], current_count
                    ):
                        self._cache_records = _shared_detection_cache["records"]
                        self._cache_truncated = _shared_detection_cache["truncated"]
                        self._cache_count = _shared_detection_cache["count"]
                        self._cache_computed_at = _shared_detection_cache["computed_at"]
                        return self._cache_records, self._cache_truncated
            # Cache miss (this instance's own cache AND the shared
            # cross-thread cache) -- pay for the real fetch+convert.
            # Deliberately done OUTSIDE the lock above so one thread's
            # slow fetch never blocks another thread's cheap cache-hit
            # check; two threads racing to fill the shared cache for the
            # same count just means the expensive fetch happens (at most)
            # twice instead of three times, not a correctness issue.
            rows, truncated = self._search_service.records_for_detection(severities=_DETECTION_SEVERITIES)
            self._cache_records = [_to_detection_record(r) for r in rows]
            self._cache_truncated = truncated
            self._cache_count = current_count
            self._cache_computed_at = time.monotonic()
            if share_cache:
                with _shared_detection_cache_lock:
                    _shared_detection_cache["db_path"] = db_path
                    _shared_detection_cache["count"] = current_count
                    _shared_detection_cache["computed_at"] = self._cache_computed_at
                    _shared_detection_cache["records"] = self._cache_records
                    _shared_detection_cache["truncated"] = self._cache_truncated
        return self._cache_records, self._cache_truncated

    def ranked_issues(self, now: Optional[datetime] = None) -> Tuple[List[IssueScore], bool]:
        """US-09 clustering -> US-11 ranking, worst/most-important first.

        Returns (ranked, truncated): `truncated` is True when
        records_for_detection() hit its cap (see that method's and
        DETECTION_MAX_RECORDS' own docstrings) -- callers should show an
        honest "based on the N most recent records" note rather than
        presenting a partial ranking as if it covered everything ever
        ingested.
        """
        records, truncated = self._detection_records()
        issues: List[Issue] = cluster_records(records)
        ranked = rank_issues(issues, now or datetime.now(timezone.utc))
        return ranked, truncated

    def clustered_issues(self, severities: Tuple[str, ...] = _DETECTION_SEVERITIES) -> Tuple[List[Issue], bool]:
        """US-16's New-error-type alert rule needs the same US-09
        clustering `ranked_issues()` already runs, but the raw `Issue`
        list (with each one's stable `.signature` key) rather than the
        scored/sorted `IssueScore` wrapper US-11 produces -- exposed as
        its own small public method (reusing the same cached
        `_detection_records()` fetch, not a second database round trip)
        rather than alert_service.py reaching into this class's private
        `_detection_records()` directly."""
        records, truncated = self._detection_records()
        return cluster_records(records, severities=severities), truncated

    def active_alerts(self) -> Tuple[List[SpikeEvent], bool]:
        """US-10 spike detection over the same ERROR/FATAL records,
        grouped by source (AC1's "per source/tag" -- source, since that's
        the field every record always has populated; per-tag grouping is
        available in logscan_anomaly via a custom group_key_fn, but no
        Alert Center AC has asked for it yet, so it's left for a future
        story rather than added speculatively here).

        Every SpikeEvent returned here reflects a real, currently-active
        burst as of the records read this call -- there is no persisted
        Triggered -> Acknowledged -> Resolved lifecycle yet (that's
        US-16's own rule-engine/lifecycle work, explicitly out of scope
        for this story; see alerts_view.py's module docstring). Returns
        (events, truncated), same truncation contract as ranked_issues().
        """
        records, truncated = self._detection_records()
        return detect_spikes(records), truncated
