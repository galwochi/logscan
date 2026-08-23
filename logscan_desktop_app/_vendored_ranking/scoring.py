"""Severity scoring & issue ranking (US-11).

Implements the third Detection Engine piece: turn the deduplicated Issues
that US-09's clustering produces into an ordered list, worst/most-important
first, so the top of the Issues view surfaces what actually matters instead
of whatever happened most recently or alphabetically.

Duck-typed on Issue-like objects (US-09's Issue dataclass, or anything else
exposing four attributes -- `occurrence_count`, `first_seen`, `last_seen`,
`highest_severity` -- optionally `signature`/`fingerprint`/`error_type`/
`sample_message` for tie-breaking) -- no hard dependency on
logscan_detection, matching the pattern used everywhere else in this
project (US-07/08/09/10 duck-type on each other's record shapes instead of
importing concrete classes).
"""

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable, List, Optional

__all__ = [
    "ScoringWeights",
    "DEFAULT_WEIGHTS",
    "IssueScore",
    "SEVERITY_SCORE",
    "score_issue",
    "rank_issues",
]

# AC1: "Scoring factors documented" -- an explicit table, not a formula
# derived from an ordinal rank, so each level's contribution can be reasoned
# about and tuned on its own (e.g. "should WARN really be worth half of
# ERROR?") without reverse-engineering a multiplier. Same seven levels as
# US-06's Severity enum (TRACE/DEBUG/INFO/WARN/ERROR/FATAL/UNKNOWN).
SEVERITY_SCORE = {
    "TRACE": 0.0,
    "DEBUG": 10.0,
    "INFO": 25.0,
    "UNKNOWN": 25.0,  # treated the same as INFO -- no evidence it's noise or critical
    "WARN": 50.0,
    "ERROR": 85.0,
    "FATAL": 100.0,
}
_DEFAULT_SEVERITY_SCORE = 25.0  # unrecognized/missing severity string -- same as INFO/UNKNOWN


@dataclass(frozen=True)
class ScoringWeights:
    """AC1's tunable weights, and the exact knob test-step-3 ("Gal reviews
    the ranked list and confirms/adjusts scoring weights") is meant to turn.
    Weights don't need to sum to 1.0 -- score_issue() normalizes by whatever
    sum is actually used, so doubling every weight is a no-op and zeroing one
    factor out entirely is safe."""

    severity: float = 0.35
    occurrence: float = 0.25
    recency: float = 0.25
    new: float = 0.15
    # Decay/window knobs -- also tunable, kept alongside the four weights
    # since they shape the recency/new factors AC1 also asks to be documented.
    recency_half_life_hours: float = 24.0
    new_window_hours: float = 24.0


DEFAULT_WEIGHTS = ScoringWeights()


@dataclass(frozen=True)
class IssueScore:
    """One issue's score plus its full breakdown -- AC2's "explainable":
    understanding *why* an issue ranked where it did shouldn't require
    reading the scoring code, just this object's fields."""

    issue: Any
    total: float
    severity_score: float
    occurrence_score: float
    recency_score: float
    new_score: float
    weights: ScoringWeights


def _severity_score(highest_severity: Optional[str]) -> float:
    if not highest_severity:
        return _DEFAULT_SEVERITY_SCORE
    return SEVERITY_SCORE.get(str(highest_severity).upper(), _DEFAULT_SEVERITY_SCORE)


def _occurrence_score(occurrence_count: Optional[int]) -> float:
    # Log-scaled with diminishing returns -- AC1's "occurrence count" factor
    # shouldn't let one 10,000x cluster crowd out everything else the way a
    # linear scale would; the gap between 1 and 10 occurrences should matter
    # far more than the gap between 1000 and 1010.
    count = occurrence_count or 0
    if count <= 0:
        return 0.0
    return min(100.0, 15.0 * math.log2(count + 1))


def _recency_score(last_seen: Optional[datetime], now: datetime, half_life_hours: float) -> float:
    # Exponential decay -- AC1's "recency" factor. An issue last seen one
    # half-life ago scores 50; two half-lives ago, 25; and so on. Takes an
    # explicit `now` rather than reading the real clock, for the same
    # determinism/testability reason US-10's spike detector takes a fixed
    # synthetic timeline instead of wall-clock time.
    if last_seen is None:
        return 0.0
    hours_since = max(0.0, (now - last_seen).total_seconds() / 3600.0)
    if half_life_hours <= 0:
        return 0.0
    return 100.0 * (0.5 ** (hours_since / half_life_hours))


def _new_score(first_seen: Optional[datetime], now: datetime, window_hours: float) -> float:
    # Binary bonus -- AC1's "new vs. recurring" factor. A first occurrence
    # inside the window is "new" (100); anything older is just "recurring"
    # (0). Kept binary, rather than another decay curve, so it reads as a
    # single explainable yes/no signal distinct from the continuous recency
    # factor above.
    if first_seen is None:
        return 0.0
    hours_since_first = (now - first_seen).total_seconds() / 3600.0
    if hours_since_first < 0:
        return 0.0  # first_seen in the future relative to `now` -- treat as not-new, not an error
    return 100.0 if hours_since_first <= window_hours else 0.0


def score_issue(issue: Any, now: datetime, weights: ScoringWeights = DEFAULT_WEIGHTS) -> IssueScore:
    """Scores a single Issue-like object. A pure function of (issue, now,
    weights) -- no randomness, no real-clock read -- so identical inputs
    always produce an identical IssueScore (AC2; test step 2)."""
    sev = _severity_score(getattr(issue, "highest_severity", None))
    occ = _occurrence_score(getattr(issue, "occurrence_count", None))
    rec = _recency_score(getattr(issue, "last_seen", None), now, weights.recency_half_life_hours)
    new = _new_score(getattr(issue, "first_seen", None), now, weights.new_window_hours)

    weight_sum = weights.severity + weights.occurrence + weights.recency + weights.new
    if weight_sum <= 0:
        total = 0.0
    else:
        total = (
            sev * weights.severity + occ * weights.occurrence + rec * weights.recency + new * weights.new
        ) / weight_sum

    return IssueScore(
        issue=issue,
        total=total,
        severity_score=sev,
        occurrence_score=occ,
        recency_score=rec,
        new_score=new,
        weights=weights,
    )


def _tie_break_key(issue: Any) -> str:
    # Deterministic, input-order-independent tie-break for equal scores
    # (AC2's "deterministic" applies to the whole ranking, not just each
    # issue's own score) -- prefers a stable identity field over anything
    # positional (list index, object id) that would vary run to run.
    for attr in ("signature", "fingerprint", "error_type", "sample_message"):
        value = getattr(issue, attr, None)
        if value:
            return str(value)
    return ""


def rank_issues(
    issues: Iterable[Any], now: datetime, weights: ScoringWeights = DEFAULT_WEIGHTS
) -> List[IssueScore]:
    """Scores every issue and returns them ranked worst/most-important
    first. Highest total first; ties broken by occurrence count, then by
    the deterministic identity key above -- never by input order, so
    shuffling the input list doesn't change the output order (AC2)."""
    scored = [score_issue(issue, now, weights) for issue in issues]
    scored.sort(
        key=lambda s: (
            -s.total,
            -(getattr(s.issue, "occurrence_count", 0) or 0),
            _tie_break_key(s.issue),
        )
    )
    return scored
