"""Error pattern matching & exception clustering (US-09).

Implements the "Detection Engine" component's first piece from the
approved architecture doc: groups Normalized Log Records (US-06 output,
whether read live off a LogStore or fed directly) into "Issues" -- one
entry per distinct underlying bug, each carrying occurrence count and
first/last-seen timestamps (AC2), instead of showing every raw
occurrence as its own line.

Duck-typed on NormalizedLogRecord's attributes (id, timestamp, severity,
source, message, stack_trace, format), matching the pattern already used
between US-05/06/07/08 -- no hard dependency on logscan_parsing.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Set

from .signature import compute_signature

__all__ = ["Issue", "ClusterEngine", "cluster_records"]

DEFAULT_SEVERITIES = ("ERROR", "FATAL")


def _severity_str(value: Any) -> str:
    return value.value if hasattr(value, "value") else str(value)


# Low-to-high importance, used to track the worst severity seen for an issue (US-11
# needs this to score by "severity level" -- most clusters are pure ERROR/FATAL under
# the default ClusterEngine severities filter, but severities=None can mix levels).
SEVERITY_RANK = {"TRACE": 0, "DEBUG": 1, "INFO": 2, "UNKNOWN": 3, "WARN": 4, "ERROR": 5, "FATAL": 6}


@dataclass
class Issue:
    signature: str
    error_type: Optional[str]
    fingerprint: str
    sample_message: str
    occurrence_count: int = 0
    first_seen: Optional[datetime] = None
    last_seen: Optional[datetime] = None
    record_ids: List[str] = field(default_factory=list)
    sources: Set[str] = field(default_factory=set)
    highest_severity: Optional[str] = None  # worst severity among this issue's occurrences

    def to_dict(self) -> dict:
        d = dict(self.__dict__)
        d["sources"] = sorted(self.sources)
        d["first_seen"] = self.first_seen.isoformat() if self.first_seen else None
        d["last_seen"] = self.last_seen.isoformat() if self.last_seen else None
        return d


class ClusterEngine:
    """Stateful, incremental clusterer: feed records one at a time (fits the same
    on_line/feed-style callback pattern as US-05's watcher / US-06's parser
    layer), or use cluster_records() below for a one-shot batch pass."""

    def __init__(self, severities: Optional[Iterable[str]] = DEFAULT_SEVERITIES, max_stack_frames: int = 6):
        self._issues: Dict[str, Issue] = {}
        self.max_stack_frames = max_stack_frames
        # None means "cluster every severity" -- explicit opt-in, not the default,
        # since "errors/exceptions" (AC1's own wording) implies error-level records.
        self.severities = {s.upper() for s in severities} if severities is not None else None

    def _eligible(self, record) -> bool:
        if self.severities is None:
            return True
        return _severity_str(record.severity).upper() in self.severities

    def add(self, record) -> Optional[Issue]:
        """Feeds one record in. Returns the Issue it was folded into, or None if
        this record's severity isn't in scope for clustering."""
        if not self._eligible(record):
            return None

        sig = compute_signature(record, self.max_stack_frames)
        issue = self._issues.get(sig.key)
        if issue is None:
            issue = Issue(
                signature=sig.key,
                error_type=sig.error_type,
                fingerprint=sig.fingerprint,
                sample_message=record.message,
            )
            self._issues[sig.key] = issue

        issue.occurrence_count += 1
        issue.record_ids.append(record.id)
        issue.sources.add(record.source)

        rec_severity = _severity_str(record.severity).upper()
        rec_rank = SEVERITY_RANK.get(rec_severity, -1)
        cur_rank = SEVERITY_RANK.get((issue.highest_severity or "").upper(), -1)
        if issue.highest_severity is None or rec_rank > cur_rank:
            issue.highest_severity = rec_severity

        ts = record.timestamp
        if ts is not None:
            if issue.first_seen is None or ts < issue.first_seen:
                issue.first_seen = ts
            if issue.last_seen is None or ts > issue.last_seen:
                issue.last_seen = ts

        return issue

    @property
    def issues(self) -> List[Issue]:
        """All issues, most-frequent-occurrence first."""
        return sorted(self._issues.values(), key=lambda i: i.occurrence_count, reverse=True)

    def get(self, signature_key: str) -> Optional[Issue]:
        return self._issues.get(signature_key)

    def __len__(self) -> int:
        return len(self._issues)


def cluster_records(
    records: Iterable[Any],
    severities: Optional[Iterable[str]] = DEFAULT_SEVERITIES,
    max_stack_frames: int = 6,
) -> List[Issue]:
    """One-shot batch clustering over an iterable of NormalizedLogRecord-like
    objects. Convenience wrapper around ClusterEngine, mirroring US-06's
    group_into_records() batch/test helper."""
    engine = ClusterEngine(severities=severities, max_stack_frames=max_stack_frames)
    for record in records:
        engine.add(record)
    return engine.issues
