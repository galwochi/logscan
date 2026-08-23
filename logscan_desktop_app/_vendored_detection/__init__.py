"""Vendored, byte-for-byte copy of US-09's Error Pattern Matching &
Clustering package (`logscan_detection`), as read from its own project
package on 2026-08-12 -- same reason `_vendored_ingestion/`/
`_vendored_storage/`/`_vendored_query/` exist: this app ships as one
self-contained zip Gal can run without also having every upstream
project's repo checked out alongside it.

No disclosed deviations -- `signature.py`/`normalize.py`/`cluster.py`
below are unmodified from the source package. `detection_service.py` (in
this app, not here) is the new glue code that adapts real
`SearchService` rows into the plain objects this package's
`cluster_records()` duck-types against (`.id`/`.timestamp`/`.severity`/
`.source`/`.message`/`.stack_trace`/`.format`) -- kept as app-level code,
not a hand-edit to the vendored copy, so this package stays a clean
drop-in replacement if US-09's real project ever needs to be re-vendored.

Do not hand-edit these files without disclosing it here the same way. If
the source package changes upstream, re-vendor it here rather than
patching this copy independently.
"""

from .cluster import ClusterEngine, Issue, cluster_records
from .normalize import extract_error_type, normalize_stack_trace, normalize_text
from .signature import Signature, compute_signature

__all__ = [
    "ClusterEngine",
    "Issue",
    "cluster_records",
    "compute_signature",
    "Signature",
    "normalize_text",
    "extract_error_type",
    "normalize_stack_trace",
]
