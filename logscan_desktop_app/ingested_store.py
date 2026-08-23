"""Shared in-memory store of real ingested log files (AC per Gal
2026-08-11: dropped/browsed files should run through the real US-05/US-06
pipeline, not a UI mock). One instance lives on MainWindow and is handed
to both AddLogsView (writes) and ExplorerView (reads) -- the two views
stay in sync via the resultsChanged signal rather than being wired
directly to each other, the same decoupling reasoning as NAV_ITEMS being
the single source of truth for the sidebar/stack pairing.
"""

from __future__ import annotations

import time
from typing import List, Optional

from PySide6.QtCore import QObject, Signal

from logscan_desktop_app.ingest_pipeline import IngestResult

# Added 2026-08-13 (AC per Gal: "not responding again", with a real
# logscan.log showing a 245-file batch import of C:/Users/.../AppData/Local
# -- root-caused this time, not just the Issues/Alert Center half of it
# fixed earlier the same day in detection_service.py). Every single file
# finishing ingestion -- even a 0-byte, 0-record one -- called add_result()
# below, which emitted resultsChanged synchronously, which
# ExplorerView/IssuesView/AlertsView ALL rebuild fully and synchronously
# from, on the main thread, before the next queued file is even started
# (see add_logs_view.py's _finish_file -> _start_next ordering). Gal's own
# log showed individual Explorer re-render cycles taking over 2 seconds
# once enough records had accumulated -- because _run_search() re-fetches
# and re-renders the WHOLE current result set every time, not just the
# newly-added file's rows. 245 files x up to ~2s of blocked main thread
# each is easily minutes of "Not Responding", not a one-off hiccup.
#
# The fix has to be careful: a QTimer-based debounce was already tried and
# reverted the same day (see detection_service.py's own comment) after it
# broke a production assumption (has_any_records() being true before the
# UI reflects it) AND caused a real segfault in test teardown (a
# QTimer.singleShot most likely outliving a destroyed widget). This
# version deliberately uses no timer, no async callback, and no new Qt
# object at all -- just a synchronous wall-clock check made at the moment
# add_result() is already being called (always on the main thread, since
# that's where AddLogsView's worker-finished signal handlers run). That
# means there is nothing left alive to leak or fire after a widget is
# destroyed.
#
# _THROTTLE_SECONDS is deliberately short enough that a single dropped
# file (the common case) always looks instant, but long enough that a
# large folder import collapses many back-to-back file completions into
# one rebuild roughly every third of a second instead of one rebuild per
# file. The very first ever emit, and the last file in a caller-known
# batch (force_notify=True -- see add_logs_view.py's _finish_file, which
# passes this based on whether anything is still queued), always notify
# for real, so a single add always shows up immediately and a batch never
# ends on stale-looking data even if its last file arrived mid-throttle.
_THROTTLE_SECONDS = 0.3


class IngestedStore(QObject):
    resultsChanged = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._results: List[IngestResult] = []
        self._last_emit_monotonic: Optional[float] = None

    def add_result(self, result: IngestResult, force_notify: bool = False) -> None:
        self._results.append(result)
        now = time.monotonic()
        due = (
            force_notify
            or self._last_emit_monotonic is None
            or (now - self._last_emit_monotonic) >= _THROTTLE_SECONDS
        )
        if not due:
            return
        self._last_emit_monotonic = now
        self.resultsChanged.emit()

    @property
    def results(self) -> List[IngestResult]:
        """Most-recently-added file first, so a freshly dropped file's
        records surface at the top of Log Explorer."""
        return list(reversed(self._results))

    def has_any_records(self) -> bool:
        # US-40 (2026-08-19): `result.total_count`, not `result.records` --
        # a streaming (merged-worker, real on-disk database) ingest
        # deliberately leaves `records` empty even on a fully successful
        # finish (every record already went to storage via on_chunk
        # instead of being accumulated here -- see ingest_pipeline.py's
        # IngestResult docstring), so checking `records` truthiness would
        # wrongly say "no records" for every large real-file import.
        # `total_count` is always correct in both modes.
        return any(result.total_count for result in self._results)
