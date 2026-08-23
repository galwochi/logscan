"""Vendored, byte-for-byte copy of US-11's Severity Scoring & Ranking
package (`logscan_ranking`), as read from its own project package on
2026-08-12 -- same reason `_vendored_detection/` exists (see that
package's own __init__.py) -- one self-contained app zip, no dependency
on Gal's local project layout.

No disclosed deviations -- `scoring.py` below is unmodified from the
source package. `detection_service.py` (in this app, not here) feeds it
US-09's real clustered `Issue` objects (via `_vendored_detection`) plus a
real `now` timestamp, the same pattern `_vendored_detection/__init__.py`
and `_vendored_anomaly/__init__.py` use for their own inputs.

US-11's AC3 ("Gal reviews the ranked list and confirms/adjusts scoring
weights") is explicitly blocked on Gal per `claude/us-11-severity-
scoring-notes.md` -- `DEFAULT_WEIGHTS` below is used as-is, unmodified,
until Gal does that review against real ranked output (this wiring is
what makes that review possible for the first time).

Do not hand-edit this file without disclosing it here the same way. If
the source package changes upstream, re-vendor it here rather than
patching this copy independently.
"""

from .scoring import DEFAULT_WEIGHTS, SEVERITY_SCORE, IssueScore, ScoringWeights, rank_issues, score_issue

__all__ = [
    "ScoringWeights",
    "DEFAULT_WEIGHTS",
    "IssueScore",
    "SEVERITY_SCORE",
    "score_issue",
    "rank_issues",
]
