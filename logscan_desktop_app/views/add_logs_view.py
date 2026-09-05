"""Add Logs view (US-12 wireframe carry-over item, nav-add-logs).

AC per Gal (2026-08-11): "need to view for uploading and drag and drop
log files to the log scanner." Confirmed with Gal: this is its own
dedicated screen (not folded into Log Explorer or the Dashboard), and
files dropped/browsed here run through the REAL US-05 File Watcher +
US-06 Parser Layer/Normalizer pipeline (`ingest_pipeline.ingest_file`) --
not a UI mock. The resulting records are pushed into the shared
`IngestedStore`, which Log Explorer reads from, so dropping a real log
file here makes it show up as real rows there.

Background ingestion + Cancel (added 2026-08-12, AC per Gal: "50MB log
file ... still working after 3 min", "need ... option for canceling the
logs upload ... to keep working after the add logs is stuck"): ingestion
used to run directly on this call -- on the UI thread -- so a big file
froze the entire app (Windows literally showed "Not Responding") with no
way to stop it. Files are now ingested one at a time on a background
IngestWorker (ingest_worker.py); this view stays fully responsive the
whole time, shows live progress ("reading"/"parsing" counts), and a
Cancel button can abort the file currently in flight. (Originally, any
other files already queued behind it were dropped too -- see the US-57
note below for why that changed.) ingest_paths() -- the seam tests drive
directly -- is now fire-and-forget: it queues the paths and returns
immediately; callers (including tests) watch the IngestedStore's
resultsChanged signal or poll has_any_records() to know when a file has
actually landed.

Persistent search index (US-14, 2026-08-12): every successfully-ingested
record is now ALSO written into `SearchService` (US-07's SQLite store),
not just `IngestedStore`. `IngestedStore` still drives this screen's own
"Recently Added" list and is still what Log Explorer listens to for
"something changed, refresh yourself" -- but the actual record data
Explorer searches/filters/charts comes from `SearchService`, which is
what makes it persist across app restarts. See search_service.py's
module docstring for the full picture.

Background storing (v4.7, 2026-08-12, AC per Gal: "UI still laggy while
importing several logs files"): the STORE step (writing parsed records
into `SearchService`) now also runs on its own background thread
(`StoreWorker`, see store_worker.py) whenever a real database file is in
use -- the same "don't block the UI thread" treatment already given to
parsing above. See `_start_storing()`'s docstring for the full history:
this is the fourth round of the same underlying class of freeze/lag bug,
and the first one that actually removes the UI-thread stall for storing
instead of shrinking or explaining it.

Skip already-imported, unchanged files (2026-08-16, AC per Gal: "we need
to add check for already imported logs that won't enter duplications to
the db"): duplicate ROWS were already impossible before this -- see
search_service.py's "already imported" section for why -- but re-adding
an unchanged file still paid the full cost of re-reading and re-parsing
it from disk just to discard every record at the database layer.
`ingest_paths()` now checks each path's current (size, mtime) against
`SearchService.file_fingerprint()` before queuing it at all; an exact
match (nothing about the file has changed since it was last fully
imported) is skipped straight to a "already imported" recent-list entry
instead of being queued for parsing. See `_should_skip_unchanged()` and
`_add_skipped_item()` below.

Content-hash fallback for the skip check (2026-08-23, AC per Gal: "IS
THIS NOEMAL?" against a real logscan.log showing a 220MB, OneDrive-synced
access.log being fully re-parsed for ~7 minutes, storing 0/20000 new
records every single chunk, even though Gal confirmed he'd only re-added
files already imported before -- no data was lost, but the exact-match
(size, mtime) check above was supposed to prevent exactly this wasted
work, and didn't). Root cause: cloud-sync clients like OneDrive can touch
a file's mtime during their own sync/hydration cycle without changing a
single byte of its real content, which silently defeats an exact mtime
match every time it happens. `_should_skip_unchanged()` now falls back,
when size still matches but mtime doesn't, to comparing the file's actual
content via a whole-file hash (`search_service.hash_file_contents()`)
against the hash recorded the last time this file was fully imported --
real content, not just metadata. See that method's own comment for the
full mechanism, including why this fallback is a real (if much smaller)
synchronous cost rather than a free check like the one above it.

Cross-path duplicate CONTENT detection (US-70, 2026-08-31, per Gal:
"Please open a bug for fixing duplications files parsing when the same
file import from different path logscan reimport and reparse it" --
backed by two real pairs in his own logscan.log,
`network_log_samples.txt`/`network_log_samples (1).txt` and
`abnormal_label.txt`/`abnormal_label(1).txt`, each imported minutes
apart with identical size and record count). Distinct from the
already-imported/unchanged check right above this note: that check is
about the SAME path re-seeing itself; this is two genuinely DIFFERENT
paths (the classic Windows/browser "keep both" duplicate-download
naming pattern) that happen to hold identical bytes -- nothing above
ever compares content ACROSS two different paths. Gal's own confirmed
scope (asked directly, three questions, one follow-up): exact whole-
file content hash match, same size, same base name (loosened to ignore
a " (1)"/"(1)"-style suffix -- see search_service._normalized_
basename()), and -- unlike the silent skip above -- ASK the user each
time via a real `QMessageBox.question()` prompt rather than silently
skipping or silently importing. See `_check_cross_path_duplicate()` and
`search_service.SearchService.find_cross_path_duplicate()` for the
mechanism (a cheap size+name SQL lookup first, real file hashing only
when a plausible candidate already exists).

Cancel now only stops the current file, not the whole queue (US-57,
2026-08-25, per Gal: "canceling one import cancels all the imports in
q" -- confirmed against his own logscan.log, which showed a Cancel
click during file 1 of a 14-file queue silently dropping the other 13,
with zero log line for any of them). This is a deliberate reversal of
the original 2026-08-1x behavior documented above (dropping the rest of
the queue on Cancel was itself an intentional AC at the time, per Gal's
"keep working" framing) -- his later, more specific report supersedes
that earlier reading. See `_on_cancel_clicked()`'s own comment for the
mechanics: none of its three cancel branches clear `self._queue` any
longer, so the `_start_next()` call each one already ends with (via
`_on_worker_cancelled()`/`_finish_file()`) simply picks up whatever's
still queued instead of finding it emptied out. The "Cancelled..."
status message now also says "Any other queued files will continue
processing." whenever the queue is non-empty at cancel time, so this
is never a silent surprise.
"""

from __future__ import annotations

import os
from typing import List

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from logscan_desktop_app.app_logging import get_logger
from logscan_desktop_app.ingest_pipeline import IngestResult
from logscan_desktop_app.ingest_worker import IngestWorker
from logscan_desktop_app.ingested_store import IngestedStore
from logscan_desktop_app.search_service import SearchService, hash_file_contents
from logscan_desktop_app.store_worker import StoreWorker, _STORE_PROGRESS_EVERY
from logscan_desktop_app.widgets import make_badge_row

logger = get_logger(__name__)

# _STORE_PROGRESS_EVERY now lives in store_worker.py (its new home as of
# the v4.7 background-storing fix -- see that module's docstring for the
# full history of this number, starting from a wrong first assumption in
# v3.1 through v4.4's real fix). Re-imported under the same name here
# since that's the path existing tests already use
# (`from ...views.add_logs_view import _STORE_PROGRESS_EVERY`), and it's
# still directly relevant to this file's own _store_records_sync().


class AddLogsView(QWidget):
    """Drag-and-drop + browse entry point for adding new log files.

    `search_service`, if given (US-14, 2026-08-12), also persists every
    ingested record into the real SQLite-backed store Log Explorer
    searches -- optional (defaults to None) so tests that only care about
    the IngestedStore-driven "Recently Added" list, and don't need real
    persistence/search wired up, don't have to construct one."""

    def __init__(
        self,
        store: IngestedStore,
        search_service: SearchService = None,
        parent: QWidget = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("view-add-logs")
        self._store = store
        self._search_service = search_service
        self.setAcceptDrops(True)

        self._queue: List[str] = []
        self._current_worker: IngestWorker = None
        # The STORE phase's own worker (added 2026-08-12, v4.7 -- see
        # store_worker.py's module docstring for the full "still laggy on
        # a multi-file import" root cause this fixes). None whenever no
        # file's records are currently being written to SearchService --
        # either because nothing is queued, or because the storing is
        # going through _store_records_sync() instead (the ":memory:"
        # test-only fallback, which doesn't use a StoreWorker at all).
        self._current_store_worker: StoreWorker = None
        # True while EITHER storing path (StoreWorker OR the
        # _store_records_sync() fallback) is in progress for one file --
        # _current_worker is already None by then (parsing already
        # finished), so this is its own flag rather than reusing
        # _current_worker to mean "busy, don't start another file yet"
        # during that window. See ingest_paths()'s guard.
        self._storing = False
        # Cooperative cancel flag for the ":memory:"-only synchronous
        # store fallback specifically (added 2026-08-12, v4.6; see
        # _store_records_sync()'s docstring). StoreWorker has its own
        # equivalent (StoreWorker.request_cancel()/_cancel_requested,
        # thread-safe by the same "just a bool" reasoning) since it can't
        # share this one across threads.
        self._store_cancel_requested = False
        # (size, mtime) of whichever file is currently in flight (parsing
        # OR storing), captured once in _start_next() right before that
        # file's worker starts, and consumed exactly once in _finish_file()
        # -- see this class's module docstring, "Skip already-imported,
        # unchanged files" -- to record a fresh fingerprint once (and only
        # once) that file has been fully, successfully stored. None
        # whenever no file is in flight, or the in-flight file's os.stat()
        # itself failed (in which case no fingerprint is ever recorded for
        # it -- a file that can't even be stat'd shouldn't be silently
        # skipped next time either).
        self._current_file_stat = None
        # 2026-09-05 (AC per Gal, real disk-full incident -- see
        # ingest_worker.py's disk_full Signal / store.py's DiskFullError
        # for the full writeup): True from the moment a worker reports
        # disk-full until Gal clicks Resume. While True, nothing in this
        # view is allowed to auto-advance the queue -- not
        # _on_worker_disk_full() itself, and not ingest_paths() reacting
        # to more files being dropped in while paused (its own existing
        # "start immediately if nothing's in flight" guard below is
        # extended to also check this flag, otherwise dropping in even one
        # more file while paused would silently un-pause the queue).
        self._disk_full_paused = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)

        title = QLabel("Add Logs")
        title.setObjectName("add-logs-title")
        title.setProperty("viewTitle", True)
        layout.addWidget(title)

        # US-91 (2026-09-04, AC per Gal: "remove all the texts notes in all
        # the UI pages"): the page subtitle used to carry a static
        # descriptive sentence here explaining drag-and-drop usage -- this
        # page has no dynamic/functional content that ever needs to live in
        # a subtitle, so it's removed entirely rather than left empty. The
        # drop zone's own "Drop log files here"/"or" labels below are
        # functional UI labels for the drag-and-drop control itself, not a
        # descriptive text note, and are unaffected by this.

        self.drop_zone = QFrame()
        self.drop_zone.setObjectName("drop-zone")
        self.drop_zone.setProperty("dropZone", True)
        self.drop_zone.setMinimumHeight(140)
        drop_layout = QVBoxLayout(self.drop_zone)
        drop_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        drop_layout.setSpacing(4)

        drop_hint = QLabel("📁  Drop log files here")
        drop_hint.setObjectName("drop-zone-hint")
        drop_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        drop_layout.addWidget(drop_hint)

        drop_subhint = QLabel("or")
        drop_subhint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        drop_subhint.setStyleSheet("color: #94a3b8;")
        drop_layout.addWidget(drop_subhint)

        self.browse_button = QPushButton("Browse files…")
        self.browse_button.setObjectName("add-logs-browse")
        self.browse_button.clicked.connect(self._on_browse_clicked)
        drop_layout.addWidget(self.browse_button, alignment=Qt.AlignmentFlag.AlignCenter)

        layout.addWidget(self.drop_zone)

        # Busy row: progress label + Cancel button, hidden unless a file
        # is currently being ingested (AC per Gal 2026-08-12).
        self.progress_row = QWidget()
        self.progress_row.setObjectName("add-logs-progress-row")
        progress_layout = QHBoxLayout(self.progress_row)
        progress_layout.setContentsMargins(0, 0, 0, 0)
        progress_layout.setSpacing(10)

        self.progress_label = QLabel("")
        self.progress_label.setObjectName("add-logs-progress-label")
        self.progress_label.setProperty("secondaryText", True)
        progress_layout.addWidget(self.progress_label, stretch=1)

        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setObjectName("add-logs-cancel")
        self.cancel_button.setProperty("stackToggle", True)
        self.cancel_button.clicked.connect(self._on_cancel_clicked)
        progress_layout.addWidget(self.cancel_button)

        self.progress_row.setVisible(False)
        layout.addWidget(self.progress_row)

        self.status_label = QLabel("")
        self.status_label.setObjectName("add-logs-status")
        self.status_label.setStyleSheet("color: #e53935;")
        self.status_label.setWordWrap(True)
        self.status_label.setVisible(False)
        layout.addWidget(self.status_label)

        # 2026-09-05 (disk-full pause -- see _disk_full_paused's own
        # comment above). Hidden unless the queue is currently paused for
        # this specific reason; a plain per-file error (_on_worker_error())
        # never shows this, since that case keeps advancing the queue on
        # its own and has nothing for Gal to manually resume.
        self.resume_button = QPushButton("Resume import")
        self.resume_button.setObjectName("add-logs-resume")
        self.resume_button.clicked.connect(self._on_resume_clicked)
        self.resume_button.setVisible(False)
        layout.addWidget(self.resume_button, alignment=Qt.AlignmentFlag.AlignLeft)

        recent_heading = QLabel("Recently added")
        recent_heading.setStyleSheet("font-weight: 600;")
        recent_heading.setProperty("secondaryText", True)
        layout.addWidget(recent_heading)

        self.recent_list = QListWidget()
        self.recent_list.setObjectName("add-logs-recent")
        layout.addWidget(self.recent_list, stretch=1)

    # ---- drag and drop (real OS events -- ingest_paths() below is the
    # seam automated tests drive directly, since simulating a genuine OS
    # drag-and-drop or native file-picker dialog isn't practical headlessly) ----

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        event.acceptProposedAction()
        if paths:
            self.ingest_paths(paths)

    # ---- browse ----

    def _on_browse_clicked(self) -> None:
        paths, _filter = QFileDialog.getOpenFileNames(
            self, "Select log files", "", "Log files (*.log *.txt);;All files (*)"
        )
        if paths:
            self.ingest_paths(paths)

    # ---- shared ingest path: queues files and returns immediately -- the
    # actual work happens on a background IngestWorker (see module docstring) ----

    def ingest_paths(self, paths: List[str]) -> None:
        # v4.9.13 (AC per Gal: "add more logs for every step in the app
        # flow ... easy to understand and troubleshoot"). Before this, the
        # queue itself was invisible in logscan.log -- ingest/store timing
        # for a file already in flight was logged (see ingest_worker.py/
        # store_worker.py), but nothing recorded a drag-and-drop or Browse
        # action actually happening, or how many files/what queue depth it
        # produced, which matters for reconstructing a batch-import bug
        # report after the fact.
        logger.info("ingest_paths: %d path(s) submitted (queue depth before: %d)", len(paths), len(self._queue))
        skipped = 0
        for path in paths:
            if self._should_skip_unchanged(path):
                self._add_skipped_item(path)
                skipped += 1
                continue
            duplicate_of = self._check_cross_path_duplicate(path)
            if duplicate_of is not None and not self._confirm_import_despite_duplicate(path, duplicate_of):
                self._add_duplicate_skipped_item(path, duplicate_of)
                skipped += 1
                continue
            self._queue.append(path)
        if skipped:
            logger.info("ingest_paths: %d of %d path(s) skipped as already-imported/unchanged", skipped, len(paths))
        # _storing guards the same "already busy" window _current_worker
        # normally guards -- see its definition in __init__ for why a
        # newly-dropped/browsed file during the post-parse store phase
        # must be queued, not started immediately. Needed for BOTH storing
        # paths: the real StoreWorker case (this method can be called from
        # a totally different call stack while a background thread is
        # running) and the ":memory:" fallback (_store_records_sync()'s
        # processEvents() calls mean this method can be re-entered while a
        # previous file is still being stored, synchronously, on this
        # same thread).
        if self._current_worker is None and not self._storing and not self._disk_full_paused:
            self._start_next()

    def _should_skip_unchanged(self, path: str) -> bool:
        """True if `path` was already fully imported, and nothing about it
        has changed since (2026-08-16, AC per Gal -- see module docstring's
        "Skip already-imported, unchanged files"). `search_service` being
        None (some tests only exercise the IngestedStore-driven recent
        list, with no persistence wired up) always returns False -- there's
        nowhere to look up a fingerprint, so "unknown" means "don't skip".
        A path that can't even be stat'd (missing/permission denied) also
        always returns False -- let the normal pipeline run and surface
        that as a real, visible error the way it already does, rather than
        silently skipping it."""
        if self._search_service is None:
            return False
        try:
            stat = os.stat(path)
        except OSError:
            return False
        fingerprint = self._search_service.file_fingerprint(path)
        if fingerprint is None:
            return False
        size, mtime = fingerprint
        if stat.st_size == size and stat.st_mtime == mtime:
            return True

        # 2026-08-23 (AC per Gal -- see module docstring and
        # search_service.hash_file_contents()'s own docstring for the
        # full root-cause writeup). Fallback for exactly the case the
        # exact-match check above can't handle: a cloud-sync client
        # (OneDrive, confirmed in Gal's own logscan.log path) touched
        # this file's mtime without changing a byte of its content. Only
        # even attempted when the SIZE still matches exactly -- a real
        # content change to any log file this project has ever seen
        # always changes its size (lines get appended, never silently
        # rewritten byte-for-byte at the same length), so a size
        # mismatch is treated as a real change, same as before, with no
        # hashing needed.
        if stat.st_size != size:
            return False
        previous_hash = self._search_service.file_content_hash(path)
        if previous_hash is None:
            # Recorded before this fix existed, or hashing failed last
            # time it was imported -- nothing to compare against, so fall
            # through to a real re-parse exactly like before this fix.
            # That re-parse's own _finish_file() call below records a
            # hash this time, so this exact file won't need a full
            # re-parse again the next time only its mtime drifts.
            return False
        current_hash = hash_file_contents(path)
        if current_hash is not None and current_hash == previous_hash:
            logger.info(
                "Skipping already-imported file (mtime changed but content "
                "did not -- confirmed via content hash, likely a cloud-sync "
                "touch): %s",
                path,
            )
            # Refresh the recorded mtime (keeping the same hash) so the
            # NEXT check on this file hits the cheap size/mtime path
            # above directly, without hashing again.
            self._search_service.record_file_fingerprint(path, stat.st_size, stat.st_mtime, previous_hash)
            return True
        return False

    def _add_skipped_item(self, path: str) -> None:
        logger.info("Skipping already-imported, unchanged file: %s", path)
        filename = os.path.basename(path) or path
        item = QListWidgetItem()
        row = make_badge_row(
            "INFO",
            f"{filename} — {path}",
            meta="already imported -- unchanged since last import, skipped",
        )
        item.setSizeHint(row.sizeHint())
        self.recent_list.insertItem(0, item)
        self.recent_list.setItemWidget(item, row)

    # ---- US-70 (2026-08-31): cross-path duplicate CONTENT detection --
    # see module docstring's own section above for the full origin story
    # and Gal's confirmed scope.

    def _check_cross_path_duplicate(self, path: str) -> str | None:
        """Returns the OTHER already-imported path `path`'s content
        exactly duplicates, or None if there's no such duplicate (the
        common case). `search_service` being None, or `path` failing to
        `os.stat()`, both mean "can't check" -- same "unknown means don't
        flag" principle `_should_skip_unchanged()` already uses right
        above, never a false positive prompt."""
        if self._search_service is None:
            return None
        try:
            stat = os.stat(path)
        except OSError:
            return None
        return self._search_service.find_cross_path_duplicate(path, stat.st_size)

    def _confirm_import_despite_duplicate(self, path: str, duplicate_of: str) -> bool:
        """Gal's explicitly confirmed UX for this (his own answer, #2 of
        3): ASK every time a cross-path duplicate is found, never silently
        skip and never silently import -- most control, most interruption,
        by his own deliberate choice over the other two options offered.
        Returns True (import anyway) only on an explicit Yes."""
        filename = os.path.basename(path) or path
        other_filename = os.path.basename(duplicate_of) or duplicate_of
        answer = QMessageBox.question(
            self,
            "Duplicate file content detected",
            f'"{filename}" has the exact same content as an already-imported '
            f'file, "{other_filename}" ({duplicate_of}).\n\n'
            "Import it anyway? Its records will be added again, which can "
            "double-count toward Alert Center rules that read off stored "
            "record counts.\n\n"
            "Choose No to skip this file.",
        )
        return answer == QMessageBox.StandardButton.Yes

    def _add_duplicate_skipped_item(self, path: str, duplicate_of: str) -> None:
        logger.info(
            "Skipping cross-path duplicate (declined by user): %s -- identical content already imported as %s",
            path,
            duplicate_of,
        )
        filename = os.path.basename(path) or path
        other_filename = os.path.basename(duplicate_of) or duplicate_of
        item = QListWidgetItem()
        row = make_badge_row(
            "INFO",
            f"{filename} — {path}",
            meta=f"duplicate content of {other_filename} -- skipped by user choice",
        )
        item.setSizeHint(row.sizeHint())
        self.recent_list.insertItem(0, item)
        self.recent_list.setItemWidget(item, row)

    def _uses_merged_worker(self) -> bool:
        """US-40 (2026-08-19): True whenever a real, on-disk database is in
        use -- the case where IngestWorker itself parses AND stores in one
        continuous streaming pass (see ingest_worker.py's own module
        docstring), rather than this view starting a completely separate
        StoreWorker afterward. False for the ":memory:" test-only case
        (see _store_records_sync()'s docstring for why storing there MUST
        stay on the UI thread) and for any AddLogsView constructed without
        a search_service at all (some tests only care about the
        IngestedStore-driven "Recently Added" list). Recomputed from
        `self._search_service` rather than cached anywhere, since which
        mode a given file used never changes mid-flight."""
        return self._search_service is not None and self._search_service.db_path != ":memory:"

    def _start_next(self) -> None:
        if not self._queue:
            self.progress_row.setVisible(False)
            return

        path = self._queue.pop(0)
        filename = os.path.basename(path) or path
        try:
            stat = os.stat(path)
            self._current_file_stat = (stat.st_size, stat.st_mtime)
        except OSError:
            self._current_file_stat = None

        if self._uses_merged_worker():
            worker = IngestWorker(path, self, search_service_db_path=self._search_service.db_path)
        else:
            worker = IngestWorker(path, self)
        worker.progress.connect(self._on_progress)
        worker.finished_ok.connect(self._on_worker_finished)
        worker.cancelled.connect(self._on_worker_cancelled)
        worker.error.connect(self._on_worker_error)
        worker.disk_full.connect(self._on_worker_disk_full)
        worker.finished.connect(worker.deleteLater)  # QThread's own signal -- releases the thread object
        self._current_worker = worker

        self.cancel_button.setEnabled(True)
        self.cancel_button.setText("Cancel")
        queued_note = f" ({len(self._queue)} more queued)" if self._queue else ""
        verb = "Importing" if self._uses_merged_worker() else "Reading"
        self.progress_label.setText(f"{verb} {filename}…{queued_note}")
        self.progress_row.setVisible(True)

        worker.start()

    def _on_progress(self, stage: str, count: int) -> None:
        if self._current_worker is None:
            return
        filename = os.path.basename(self._current_worker.path) or self._current_worker.path
        queued_note = f" ({len(self._queue)} more queued)" if self._queue else ""
        if stage == "processing":
            # US-40: the merged streaming path -- reading, parsing, and
            # storing are now interleaved rather than three sequential
            # phases, so one running counter is both simpler AND more
            # honest than the old "Reading"/"Parsing"/"Saving" split
            # (which implied storing hadn't even started until parsing
            # was 100% done -- no longer true here, and was part of why a
            # huge file used to look stuck for so long even once parsing
            # itself was progressing normally).
            self.progress_label.setText(f"Importing {filename}… {count:,} processed{queued_note}")
        else:
            verb = "Reading" if stage == "reading" else "Parsing"
            self.progress_label.setText(f"{verb} {filename}… {count:,} {stage}{queued_note}")

    def _on_worker_finished(self, result: IngestResult) -> None:
        self._current_worker = None
        if self._uses_merged_worker():
            # US-40: already fully stored by the time this fired -- see
            # ingest_worker.py's _run_streaming(). No separate STORE phase
            # to start here at all anymore for this case.
            self._finish_file(result, stored=result.total_count, cancelled=False)
            return
        if self._search_service is None or not result.records:
            # Nothing to store: either this AddLogsView was constructed
            # without a search_service at all (some tests only care about
            # the IngestedStore-driven "Recently Added" list), or the file
            # genuinely had zero parsed records (_add_recent_item() below
            # already shows a clear "no records found" message for that
            # case). Either way, storing is skipped entirely rather than
            # starting a worker/fallback for nothing.
            self._finish_file(result, stored=0, cancelled=False)
            return
        self._start_storing(result)

    def _start_storing(self, result: IngestResult) -> None:
        """Kicks off the STORE phase for one already-parsed file's records
        (AC per Gal, 2026-08-12, through several rounds the same day:
        "UI got stuck again when adding log of 51Mb" -> "UI is stuck
        several seconds" -> "The UI is freezing again while add file
        runs" -> "UI still laggy while importing several logs files").

        Real `logscan.log` evidence from Gal's machine showed each round
        of "fixes" was correct as far as it went but not sufficient:
        v4.4 cut the store step down to exactly ONE commit per file
        (down from ~30), v4.6 added a way to cancel that one commit if it
        ran long (up to 4.5 minutes seen for a single very large file) --
        but both of those still ran that one commit *synchronously on the
        UI thread*, via QApplication.processEvents() pumping. Pumping
        keeps the UI responsive DURING the insert loop, but the actual
        disk flush (commit(), after the loop) is one atomic, un-pumpable
        syscall -- and a real ~30-file batch import showed roughly a
        dozen of those individual commits taking anywhere from a few
        seconds up to ~27 seconds each on Gal's machine, back to back,
        which reads as "still laggy" even though no single file was
        catastrophic.

        Fix: the store step now runs on its own background thread
        (StoreWorker, mirroring IngestWorker -- see that module's
        docstring for the full writeup) whenever `search_service`'s
        db_path is a real file, which is always true in production. Its
        commit() blocking that thread no longer blocks the UI thread at
        all, so this eliminates the stall instead of just explaining it.
        The one exception is ":memory:" databases (this project's own
        test suite only, via conftest.py's autouse fixture -- see
        _store_records_sync()'s docstring for why that case can't use a
        background thread), which fall back to the same synchronous,
        cancellable approach v4.6 already had and already tested."""
        filename = os.path.basename(result.file_path) or result.file_path
        records = result.records
        total = len(records)

        self._storing = True
        self._store_cancel_requested = False
        self.cancel_button.setEnabled(True)
        self.cancel_button.setText("Cancel")
        queued_note = f" ({len(self._queue)} more queued)" if self._queue else ""
        self.progress_label.setText(f"Saving {filename}… 0 of {total:,} stored{queued_note}")

        db_path = self._search_service.db_path
        if db_path == ":memory:":
            # Caught here, not left to propagate: this runs directly
            # inside a Qt slot (_on_worker_finished's call chain), and an
            # uncaught exception escaping a slot doesn't reach a normal
            # Python try/except anywhere -- it surfaces as an "exception
            # caught in Qt event loop" and, same as the old bug this
            # class of fix addresses, would leave the queue stuck with
            # _start_next() never reached. The threaded path below gets
            # this same safety net "for free" via StoreWorker.run()'s own
            # try/except -> error signal.
            try:
                stored, cancelled = self._store_records_sync(filename, records)
            except Exception as exc:
                logger.exception("failed to store records for %s", filename)
                self._reset_storing_state()
                self._on_store_error(result, str(exc))
                return
            self._reset_storing_state()
            self._finish_file(result, stored, cancelled)
            return

        worker = StoreWorker(db_path, filename, records, self)
        worker.progress.connect(
            lambda stored_so_far, total, filename=filename: self._on_store_progress(filename, stored_so_far, total)
        )
        worker.finished_ok.connect(
            lambda stored, cancelled, result=result: self._on_store_finished(result, stored, cancelled)
        )
        worker.error.connect(lambda message, result=result: self._on_store_error(result, message))
        worker.finished.connect(worker.deleteLater)  # QThread's own signal -- releases the thread object
        self._current_store_worker = worker
        worker.start()

    def _store_records_sync(self, filename: str, records: List) -> tuple:
        """Synchronous, UI-thread fallback used ONLY when `search_service`'s
        db_path is ":memory:" -- exclusively a test-suite scenario (see
        conftest.py's autouse `_isolated_logscan_db` fixture), never
        production (`search_service.default_db_path()` always returns a
        real file, which always goes through StoreWorker in
        `_start_storing()` above instead).

        A background StoreWorker can't be used here: SQLite ":memory:"
        databases are private to the single connection that created them
        -- a worker thread opening its own connection to ":memory:" would
        silently write into a totally separate, empty database that the
        rest of the app (and this test) could never see, losing every
        "stored" record. This is the same processEvents()-pumped loop
        v4.4/v4.6 used for every store before StoreWorker existed; see
        store_worker.StoreWorker's own module docstring for why real
        (file-backed) usage no longer goes through this path.

        Returns (stored_count, was_cancelled)."""
        total = len(records)

        def _on_progress(stored_so_far: int) -> None:
            queued_note = f" ({len(self._queue)} more queued)" if self._queue else ""
            self.progress_label.setText(f"Saving {filename}… {stored_so_far:,} of {total:,} stored{queued_note}")
            QApplication.processEvents()

        stored = self._search_service.add_records(
            records,
            on_progress=_on_progress,
            progress_every=_STORE_PROGRESS_EVERY,
            should_cancel=lambda: self._store_cancel_requested,
        )
        cancelled = self._store_cancel_requested
        if cancelled:
            logger.info(
                "Store cancelled for %s -- %d/%d records stored before cancelling (kept, not rolled back)",
                filename,
                stored,
                total,
            )
        else:
            logger.info("Stored %d records for %s", total, filename)
        return stored, cancelled

    def _on_store_progress(self, filename: str, stored_so_far: int, total: int) -> None:
        if self._current_store_worker is None:
            return  # stale signal from a worker that's already finished/been superseded
        queued_note = f" ({len(self._queue)} more queued)" if self._queue else ""
        self.progress_label.setText(f"Saving {filename}… {stored_so_far:,} of {total:,} stored{queued_note}")

    def _on_store_finished(self, result: IngestResult, stored: int, cancelled: bool) -> None:
        self._current_store_worker = None
        self._reset_storing_state()
        self._finish_file(result, stored, cancelled)

    def _on_store_error(self, result: IngestResult, message: str) -> None:
        # Mirrors the try/except this used to be (disclosed alongside the
        # OverflowError fix in _vendored_storage/__init__.py): storing can
        # still fail outright (store.py already isolates single-bad-record
        # failures on its own, so this is the outer safety net for
        # anything else going wrong) -- whatever happens, it must not be
        # able to stop every file after it in the queue from processing.
        filename = os.path.basename(result.file_path) or result.file_path
        logger.error("failed to store ingested records for %s -- skipping this file (%s)", filename, message)
        self._current_store_worker = None
        self._current_file_stat = None
        self._reset_storing_state()
        self.status_label.setStyleSheet("color: #e53935;")
        self.status_label.setText(
            f"Couldn't fully save {filename} -- see the Logs folder (top bar) for details. "
            "Any other queued files will still be processed."
        )
        self.status_label.setVisible(True)
        self._start_next()

    def _reset_storing_state(self) -> None:
        self._storing = False
        self._store_cancel_requested = False
        self.cancel_button.setEnabled(False)

    def _finish_file(self, result: IngestResult, stored: int, cancelled: bool) -> None:
        filename = os.path.basename(result.file_path) or result.file_path
        # Record this file's fingerprint (2026-08-16, AC per Gal -- see
        # module docstring's "Skip already-imported, unchanged files") so a
        # future unchanged re-drop of the SAME file can be skipped without
        # re-parsing it. Only when the file genuinely finished cleanly:
        # never on cancel (only part of it was attempted) and never when
        # `result.error` is set (a fatal read error -- e.g. a permissions
        # problem that might be fixed before the next try; recording a
        # fingerprint for that would silently skip retrying it later).
        # `self._current_file_stat` is None if this file's own os.stat()
        # in _start_next() failed, in which case there's nothing to record
        # either.
        if not cancelled and not result.error and self._search_service is not None and self._current_file_stat is not None:
            size, mtime = self._current_file_stat
            # result.content_hash (2026-08-23) is computed by IngestWorker
            # on its own background thread, never here -- see that
            # method's own comment for why. `None` is a normal, safe value
            # here too (e.g. a non-streaming/":memory:" test path that
            # never went through IngestWorker.run() at all) -- passing it
            # through never wipes out a real hash recorded earlier
            # (see record_file_fingerprint()'s own COALESCE).
            self._search_service.record_file_fingerprint(result.file_path, size, mtime, result.content_hash)
        self._current_file_stat = None
        # search_service MUST be populated before _store.add_result()
        # below: that call synchronously emits IngestedStore.resultsChanged
        # (throttled -- see ingested_store.py's 2026-08-13 comment for why),
        # which ExplorerView listens to in order to refresh itself FROM
        # search_service -- doing it in the other order would have
        # ExplorerView rebuild against a search_service that doesn't have
        # this file's records yet. By the time this is called (from either
        # _on_worker_finished()'s no-op path or _on_store_finished()),
        # storing has already fully completed.
        #
        # force_notify=True when self._queue is already empty at this point
        # (checked BEFORE _start_next() below pops anything else off it) --
        # i.e. this is the last file in whatever batch is currently running.
        # That guarantees a batch import never leaves Explorer/Issues/Alert
        # Center showing a throttled-away, stale mid-batch state once
        # everything has actually finished, even though most of the files
        # in a large batch have their own individual notification collapsed
        # into one shared rebuild per ingested_store.py's throttle window.
        self._store.add_result(result, force_notify=(len(self._queue) == 0))
        self._add_recent_item(result)
        if cancelled:
            # Overrides whatever _add_recent_item() just set -- a
            # cancelled store is neither a clean success nor an error, it
            # needs its own message saying what actually happened (some
            # records kept, not all of them, not rolled back).
            self.status_label.setStyleSheet("color: #b45309;")
            # US-57: same "continuing" disclosure as the parse-phase cancel
            # message above -- self._queue at this point (before
            # _start_next() below) still reflects whatever's left behind
            # this file.
            continuing_note = " Any other queued files will continue processing." if self._queue else ""
            self.status_label.setText(
                f"Cancelled saving {filename} partway through -- records already stored were "
                f"kept, not rolled back. Re-add the file later to store the rest.{continuing_note}"
            )
            self.status_label.setVisible(True)
        self._start_next()

    def _on_worker_cancelled(self, path: str, stored_count: int = 0) -> None:
        # US-40 (2026-08-19): `stored_count` is always 0 in non-streaming/
        # ":memory:" mode -- unchanged "no records were added" message. In
        # the new merged streaming mode (a real, on-disk database), a
        # cancel partway through a large file now genuinely can have
        # already durably stored some records (whatever chunks were
        # handed off before the cancellation landed -- see
        # ingest_pipeline.py's IngestResult docstring for why this is a
        # deliberate improvement, not just a renamed field): those stay
        # stored, not rolled back, so the message needs to say so instead
        # of claiming nothing was added when something really was.
        self._current_worker = None
        self._current_file_stat = None
        filename = os.path.basename(path) or path
        logger.info("Ingest cancelled during parsing: %s -- %d record(s) already stored, kept", path, stored_count)
        self.status_label.setStyleSheet("color: #b45309;")
        # US-57: cancel only ever stops this one file now -- say so
        # whenever anything else is still queued, so it's never a surprise
        # that the next file starts automatically right after this message.
        continuing_note = " Any other queued files will continue processing." if self._queue else ""
        if stored_count > 0:
            self.status_label.setText(
                f"Cancelled ingesting {filename} after {stored_count:,} record(s) were already saved -- "
                f"kept, not rolled back. Re-add the file later to store the rest.{continuing_note}"
            )
        else:
            self.status_label.setText(f"Cancelled ingesting {filename} -- no records were added.{continuing_note}")
        self.status_label.setVisible(True)
        self._start_next()

    def _on_worker_error(self, path: str, message: str) -> None:
        # Added 2026-08-19 -- mirrors _on_store_error()'s existing "outer
        # safety net" pattern above: whatever went wrong, it must not be
        # able to leave self._current_worker stuck non-None forever (which
        # would silently stall every file queued behind this one -- see
        # ingest_worker.py's error Signal comment for the full, real bug
        # this closes: an uncaught OSError from opening a freshly-
        # extracted archive-member temp file was doing exactly that,
        # confirmed against Gal's own logscan.log).
        filename = os.path.basename(path) or path
        logger.error("Ingest failed unexpectedly for %s -- skipping this file (%s)", filename, message)
        self._current_worker = None
        self._current_file_stat = None
        self.status_label.setStyleSheet("color: #e53935;")
        self.status_label.setText(
            f"Couldn't import {filename} -- see the Logs folder (top bar) for details. "
            "Any other queued files will still be processed."
        )
        self.status_label.setVisible(True)
        self._start_next()

    def _on_worker_disk_full(self, path: str) -> None:
        """2026-09-05, AC per Gal (real logscan.log: a disk-full event mid-
        import silently skipped 1,983 records across 8 files over ~23
        minutes, with every subsequent queued file hammering the same
        unwinnable retry). Unlike _on_worker_error() just above, this
        does NOT call _start_next() -- Gal's own explicit choice, when
        asked, over keeping US-57's normal "one file's problem never stops
        the others" behavior: every other queued file would fail this
        exact same way until disk space is actually freed, so silently
        continuing would just repeat the incident file-by-file. The
        queue itself is left untouched (not cleared) -- Resume picks up
        exactly where this left off, once Gal has actually freed space."""
        filename = os.path.basename(path) or path
        self._current_worker = None
        self._current_file_stat = None
        self._disk_full_paused = True
        self.status_label.setStyleSheet("color: #e53935;")
        queued_note = (
            f" {len(self._queue)} file(s) are still queued and will resume from where they left off."
            if self._queue
            else ""
        )
        self.status_label.setText(
            f"Import stopped -- your disk is full (while importing {filename}). Some of its records may not "
            f"have been saved -- re-add it later, once space is free, to store the rest (already-stored "
            f"records won't be duplicated). Free up space, then click Resume import to continue.{queued_note}"
        )
        self.status_label.setVisible(True)
        self.progress_row.setVisible(False)
        self.resume_button.setVisible(True)

    def _on_resume_clicked(self) -> None:
        """Manual resume for the disk-full pause above -- deliberately not
        automatic: retrying immediately after the exact same condition
        that just stopped the queue would almost certainly just repeat it.
        If space genuinely wasn't freed, the very next file simply hits
        _on_worker_disk_full() again with the same clear message -- an
        honest outcome, not a bug."""
        self._disk_full_paused = False
        self.resume_button.setVisible(False)
        self.status_label.setVisible(False)
        self._start_next()

    def _on_cancel_clicked(self) -> None:
        # Three different things can be in flight when Cancel is clicked,
        # each with its own cooperative-cancel mechanism (STORE-via-
        # StoreWorker added 2026-08-12, v4.7 -- see store_worker.py's
        # module docstring for why storing moved to a background thread).
        #
        # US-57 (2026-08-25, per Gal: "canceling one import cancels all the
        # imports in q" -- confirmed against Gal's own logscan.log, which
        # showed a single Cancel click during file 1 of 14 silently
        # dropping the other 13 with zero log line each, and the very next
        # ingest_paths() call showing "queue depth before: 0"). Cancel now
        # ONLY stops the file currently in flight -- it deliberately no
        # longer clears self._queue. This REVERSES the original 2026-08-1x
        # AC ("keep working" was read at the time as "stop and move on, not
        # silently continue with the next file"); Gal's own later report is
        # the new, current AC superseding that reading. Each of the three
        # branches below already ends (via _on_worker_cancelled() or
        # _finish_file()) by calling self._start_next() regardless of
        # whether anything was cancelled -- simply no longer clearing the
        # queue first is sufficient to make that call pick up the next
        # queued file instead of finding an empty queue.
        logger.info(
            "Cancel clicked (phase=%s, queue depth=%d)",
            "storing" if (self._current_store_worker is not None or self._storing) else
            ("parsing" if self._current_worker is not None else "idle"),
            len(self._queue),
        )
        if self._current_store_worker is not None:
            # STORE phase, real file (background thread): cooperative --
            # the worker thread checks its own flag at the same
            # progress_every checkpoints the "Saving..." label updates at,
            # so it stops within a fraction of a second. Whatever was
            # already stored before cancelling is KEPT, not rolled back
            # (see StoreWorker/insert_many()'s should_cancel docstrings
            # for why) -- re-adding the same file later picks up only the
            # records that didn't make it in yet, via the existing
            # id-based dedup.
            self._current_store_worker.request_cancel()
            self.cancel_button.setEnabled(False)
            self.cancel_button.setText("Cancelling…")
            return
        if self._storing:
            # STORE phase, ":memory:" test-only synchronous fallback (see
            # _store_records_sync()'s docstring) -- same cooperative-cancel
            # idea, just polled from the UI thread's processEvents() loop
            # instead of a worker thread, since there is no worker here.
            self._store_cancel_requested = True
            self.cancel_button.setEnabled(False)
            self.cancel_button.setText("Cancelling…")
            return
        if self._current_worker is None:
            return
        # PARSE phase: cooperative -- the worker thread checks this flag
        # every ~2000 lines/records (see ingest_pipeline._PROGRESS_EVERY),
        # so it stops within a fraction of a second rather than instantly,
        # and never mid-write to shared state.
        self._current_worker.request_cancel()
        self.cancel_button.setEnabled(False)
        self.cancel_button.setText("Cancelling…")

    def _add_recent_item(self, result: IngestResult) -> None:
        filename = os.path.basename(result.file_path) or result.file_path

        # US-40: `result.total_count` (not `len(result.records)`) is the
        # correct check/count in BOTH modes -- `records` is deliberately
        # left empty by a streaming (merged-worker) ingest even on a
        # clean, successful finish, since every record already went
        # through on_chunk instead of being accumulated here. See
        # ingest_pipeline.py's IngestResult docstring.
        if not result.total_count:
            self.status_label.setStyleSheet("color: #e53935;")
            self.status_label.setText(f"Couldn't add {filename}: {result.error or 'no records found'}")
            self.status_label.setVisible(True)
            return

        self.status_label.setVisible(False)
        counts = result.severity_counts
        error_count = counts.get("ERROR", 0) + counts.get("FATAL", 0)
        meta = f"{result.total_count} records"
        if error_count:
            meta += f" · {error_count} errors"
        if result.warnings:
            meta += f" · {len(result.warnings)} warnings"

        item = QListWidgetItem()
        row = make_badge_row(
            "ERROR" if error_count else "INFO",
            f"{filename} — {result.file_path}",
            meta=meta,
        )
        item.setSizeHint(row.sizeHint())
        self.recent_list.insertItem(0, item)
        self.recent_list.setItemWidget(item, row)
