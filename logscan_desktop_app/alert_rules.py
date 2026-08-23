"""US-16: alert rule definitions -- pure data, no Qt, no database access.

Four rule types, per the backlog's own US-16 AC1 (Section 5.5 of the
original requirements doc -- not itself stored in this project, see
us-15-dashboard-notes.md's own note on that same gap; this is a
documented, defensible reading of the AC's own wording, not a verbatim
spec):

  THRESHOLD       -- "at least N records of these severities within the
                      last M minutes" (e.g. >=10 ERROR/FATAL in 5 min).
                      Anchored on the DATA's own most recent `timestamp`
                      (via SearchService.time_bounds()), not real
                      wall-clock time -- see alert_service.py's own
                      `_evaluate_threshold()` docstring for why: this app
                      is used for both live-tailed AND bulk-imported
                      historical logs, and anchoring on wall-clock "now"
                      would make Threshold rules silently never fire
                      against a bulk-imported old file, no matter how bad
                      the burst it contains actually was.
  NEW_ERROR_TYPE  -- "an error/exception signature (US-09's clustering
                      key) never seen before in this database". Fires (at
                      most) once per signature, ever -- see
                      alert_service.py's `_evaluate_new_error_type()`.
  SPIKE           -- US-10's own anomaly/frequency spike detection,
                      unchanged. This rule type doesn't add a new
                      detection algorithm -- it means "give what Alert
                      Center already detects a real Triggered ->
                      Acknowledged -> Resolved lifecycle with cooldown
                      grouping", closing the exact gap alerts_view.py's
                      pre-US-16 docstring called out.
  ABSENCE         -- "no new records ingested from this source in the
                      last M minutes". Anchored on REAL wall-clock time
                      via `ingested_at` (the watcher-observed time a line
                      was actually seen), not `timestamp` -- this is
                      genuinely a live-monitoring question ("has the
                      watcher gone quiet"), unlike Threshold above.

Each AlertRule is a small, JSON-serializable config row (persisted by
alert_service.py's AlertService); evaluating one against current data
produces zero or more AlertTrigger objects, which AlertService then
reconciles against already-open/recently-resolved alerts (grouping and
cooldown, AC3) before deciding whether anything new needs to be created,
persisted, and (for a genuinely new alert only) notified about.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

THRESHOLD = "THRESHOLD"
NEW_ERROR_TYPE = "NEW_ERROR_TYPE"
SPIKE = "SPIKE"
ABSENCE = "ABSENCE"

RULE_TYPES = (THRESHOLD, NEW_ERROR_TYPE, SPIKE, ABSENCE)

RULE_TYPE_LABELS = {
    THRESHOLD: "Threshold",
    NEW_ERROR_TYPE: "New error type",
    SPIKE: "Anomaly / spike",
    ABSENCE: "Absence / silence",
}

__all__ = [
    "THRESHOLD",
    "NEW_ERROR_TYPE",
    "SPIKE",
    "ABSENCE",
    "RULE_TYPES",
    "RULE_TYPE_LABELS",
    "AlertRule",
    "AlertTrigger",
    "default_rules",
]


@dataclass
class AlertRule:
    """One configured rule. `id` is None until AlertService.add_rule()
    persists it (mirrors ingest_pipeline.py's own "None until saved"
    convention for anything DB-assigned)."""

    rule_type: str
    name: str
    params: Dict[str, Any] = field(default_factory=dict)
    enabled: bool = True
    cooldown_minutes: int = 15
    id: Optional[int] = None


@dataclass
class AlertTrigger:
    """One rule evaluation firing -- not yet a persisted `alerts` row.
    AlertService turns this into a brand new Triggered row, or folds it
    into an already-open (or recently-resolved, still-within-cooldown)
    one sharing the same (rule_id, group_key) -- see that module's
    `_reconcile()`."""

    rule_id: Optional[int]
    rule_type: str
    group_key: str
    title: str
    description: str
    meta: Dict[str, Any] = field(default_factory=dict)


def default_rules() -> List[AlertRule]:
    """Seeded once by AlertService, the first time it ever runs against a
    database with no rules configured yet -- one enabled rule per type,
    sensible defaults, freely editable/removable by Gal via the "Manage
    Rules" dialog. Exists so US-16's own test step 1 ("configure one rule
    of each type against sample/synthetic data") has something real to
    verify immediately, and so Alert Center isn't silently empty-by-
    default on a fresh install or upgrade.

    ABSENCE's `source: None` means "watch every source that has ever had
    at least one record" -- not configured to one specific file -- so the
    default rule is useful without Gal having to name a source by hand
    first."""
    return [
        AlertRule(
            rule_type=THRESHOLD,
            name="High error volume",
            params={"severities": ["ERROR", "FATAL"], "count": 10, "window_minutes": 5},
            cooldown_minutes=15,
        ),
        AlertRule(
            rule_type=NEW_ERROR_TYPE,
            name="New error type seen",
            params={"severities": ["ERROR", "FATAL"]},
            cooldown_minutes=15,
        ),
        AlertRule(
            rule_type=SPIKE,
            name="Error volume spike",
            params={},
            cooldown_minutes=15,
        ),
        AlertRule(
            rule_type=ABSENCE,
            name="Source gone quiet",
            params={"source": None, "silence_minutes": 60},
            cooldown_minutes=60,
        ),
    ]
