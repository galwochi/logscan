"""Anomaly / frequency spike detection (US-10).

Implements the Detection Engine's second piece: "notify when error volume
spikes above its normal baseline" -- separate from US-09's clustering,
which groups errors by *identity* (is this the same bug). This module
looks at *rate* (is this bug/source producing errors unusually fast right
now), regardless of whether US-09 would cluster them together.

Algorithm, per AC1/AC2:

  1. Time is divided into fixed-size buckets (default 60s) per group key
     (default: record.source -- "per source/tag" per AC1; pass a custom
     group_key_fn to group by tag or anything else -- see module docstring
     example below).
  2. For each bucket, the "baseline" is the average count-per-bucket over
     the trailing baseline_window_seconds (default 1 hour) *ending just
     before* that bucket -- the bucket being evaluated is never part of
     its own baseline, or a spike would inflate the average it's being
     compared against.
  3. A bucket is a spike if its count is at least `threshold_multiplier`
     (default 3x, per AC2's own example) times the baseline, AND at least
     `min_current_count` in absolute terms (a floor that keeps near-zero
     baselines -- e.g. 0.1/bucket -- from turning a single stray error
     into a "10x spike").
  4. Consecutive spiking buckets for the same group are merged into one
     SpikeEvent spanning the whole burst, rather than one event per
     bucket -- matches how a burst that lasts several minutes should read
     as one incident, not a flood of near-duplicate alerts.
  5. No group is evaluated until it has a FULL baseline window of history
     -- a cold-start guard so "the first 5 errors ever seen for a brand
     new source" can't be flagged as a spike against a baseline of
     nothing.

Per-tag grouping example (AC1's "per source/tag"):

    # one record can belong to multiple tag-groups at once
    events = detect_spikes(records, group_key_fn=lambda r: [f"tag:{t}" for t in r.tags] or ["untagged"])
"""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable, Iterable, List, Optional, Union

__all__ = ["SpikeEvent", "detect_spikes", "SpikeDetector"]


@dataclass(frozen=True)
class SpikeEvent:
    group_key: str
    bucket_start: datetime
    bucket_end: datetime
    current_count: int
    baseline_avg: float
    threshold_multiplier: float
    ratio: float  # current_count / baseline_avg, or float('inf') when baseline_avg == 0

    def to_dict(self) -> dict:
        d = dict(self.__dict__)
        d["bucket_start"] = self.bucket_start.isoformat()
        d["bucket_end"] = self.bucket_end.isoformat()
        return d


def _default_group_key(record) -> str:
    return record.source


def _finalize_burst(group_key, burst, bucket_time_fn, bucket_seconds, threshold_multiplier) -> SpikeEvent:
    start = bucket_time_fn(burst["start_idx"])
    end = bucket_time_fn(burst["end_idx"]) + timedelta(seconds=bucket_seconds)
    baseline = burst["baseline"]
    ratio = (burst["total"] / baseline) if baseline > 0 else float("inf")
    return SpikeEvent(
        group_key=group_key,
        bucket_start=start,
        bucket_end=end,
        current_count=burst["total"],
        baseline_avg=baseline,
        threshold_multiplier=threshold_multiplier,
        ratio=ratio,
    )


def detect_spikes(
    records: Iterable[Any],
    bucket_seconds: int = 60,
    baseline_window_seconds: int = 3600,
    threshold_multiplier: float = 3.0,
    min_current_count: int = 5,
    group_key_fn: Optional[Callable[[Any], Union[str, List[str]]]] = None,
) -> List[SpikeEvent]:
    """Batch spike detection over a (not necessarily pre-sorted) collection of
    Normalized Log Record-like objects with `.timestamp` and `.source` (or
    whatever group_key_fn reads). Records with `timestamp is None` are skipped
    -- a spike needs real chronology, not an ingestion-time fallback."""
    group_key_fn = group_key_fn or _default_group_key
    window_buckets = max(1, baseline_window_seconds // bucket_seconds)

    per_group_records = defaultdict(list)
    for r in records:
        if r.timestamp is None:
            continue
        keys = group_key_fn(r)
        if isinstance(keys, (list, tuple, set)):
            for k in keys:
                per_group_records[k].append(r)
        else:
            per_group_records[keys].append(r)

    events: List[SpikeEvent] = []
    for group, recs in per_group_records.items():
        recs = sorted(recs, key=lambda r: r.timestamp)
        first_ts = recs[0].timestamp

        counts = Counter()
        for r in recs:
            idx = int((r.timestamp - first_ts).total_seconds() // bucket_seconds)
            counts[idx] += 1
        max_idx = max(counts)
        full_counts = [counts.get(i, 0) for i in range(max_idx + 1)]

        def bucket_time(idx, _first_ts=first_ts):
            return _first_ts + timedelta(seconds=idx * bucket_seconds)

        open_burst = None
        for idx in range(max_idx + 1):
            current = full_counts[idx]
            have_enough_history = idx >= window_buckets
            baseline_slice = full_counts[max(0, idx - window_buckets):idx]
            baseline_avg = (sum(baseline_slice) / len(baseline_slice)) if baseline_slice else 0.0

            is_spike = False
            if have_enough_history and current >= min_current_count:
                if baseline_avg <= 0 or current >= threshold_multiplier * baseline_avg:
                    is_spike = True

            if is_spike:
                if open_burst is None:
                    open_burst = {"start_idx": idx, "end_idx": idx, "total": current, "baseline": baseline_avg}
                else:
                    open_burst["end_idx"] = idx
                    open_burst["total"] += current
            elif open_burst is not None:
                events.append(_finalize_burst(group, open_burst, bucket_time, bucket_seconds, threshold_multiplier))
                open_burst = None

        if open_burst is not None:
            events.append(_finalize_burst(group, open_burst, bucket_time, bucket_seconds, threshold_multiplier))

    return sorted(events, key=lambda e: e.bucket_start)


class SpikeDetector:
    """Incremental wrapper for live use (matches the add()-one-at-a-time shape
    used elsewhere in this project -- US-05's watcher callback, US-06's parser
    layer, US-09's ClusterEngine). Buffers records and re-runs detect_spikes()
    on demand; for this story's data volumes a full re-scan on each check() is
    simple and fast enough -- an incremental/streaming baseline (e.g. an
    exponential moving average) would avoid the O(n) rescan but is unneeded
    complexity until real-time volume actually requires it."""

    def __init__(self, **detect_spikes_kwargs):
        self._records: List[Any] = []
        self._kwargs = detect_spikes_kwargs

    def add(self, record) -> None:
        self._records.append(record)

    def check(self) -> List[SpikeEvent]:
        return detect_spikes(self._records, **self._kwargs)
