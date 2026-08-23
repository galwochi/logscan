"""Vendored, byte-for-byte copy of US-10's Frequency Anomaly / Spike
Detection package (`logscan_anomaly`), as read from its own project
package on 2026-08-12 -- same reason `_vendored_detection/` exists (see
that package's own __init__.py) -- one self-contained app zip, no
dependency on Gal's local project layout.

No disclosed deviations -- `detector.py` below is unmodified from the
source package. `detection_service.py` (in this app, not here) adapts
real `SearchService` rows into the plain objects `detect_spikes()`
duck-types against (`.timestamp`/`.source`), the same pattern
`_vendored_detection/__init__.py` uses.

Do not hand-edit this file without disclosing it here the same way. If
the source package changes upstream, re-vendor it here rather than
patching this copy independently.
"""

from .detector import SpikeDetector, SpikeEvent, detect_spikes

__all__ = ["SpikeEvent", "detect_spikes", "SpikeDetector"]
