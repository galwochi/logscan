"""
LogScan Ingestion Module — File Watcher / Tailer (US-05)

Implements the "File Watcher / Tailer" component from the approved US-04
architecture doc (LogScan_US04_Architecture.docx, Section 2):

    Input:  ingestion config (file/dir paths, up to 10 simultaneous sources)
    Output: raw line events: {source_id, file_path, line_number,
                               byte_offset, raw_text, detected_at}
    Responsibilities: static import + tailing, rotation handling,
                       unreadable-file warnings (US-01 Section 2)

Design decision — polling, not OS file-event APIs (e.g. `watchdog`):
US-01 confirmed a 30-second tailing latency budget, which a 1-second poll
interval clears with enormous margin (30x). Polling is simpler, has zero
external dependencies, and behaves identically on Windows/macOS/Linux,
whereas OS-native file-event APIs (inotify/FSEvents/ReadDirectoryChangesW)
have real platform-specific quirks. If a future story ever needs
sub-second latency, swapping the poll loop for `watchdog` is a contained
change — it would only replace `run()`'s scheduling, not `_check_and_read`.

Rotation handling: each source keeps one open file handle for its whole
lifetime rather than reopening the path every poll. On each poll, LogScan
first drains whatever is newly available on the OPEN handle (even if the
path has already been renamed/replaced underneath it — POSIX keeps the old
inode's data readable via an open fd), THEN checks whether the path now
points to a different file. Draining before switching is what prevents
losing the last few lines written to the old file right before rotation —
reopening by path on every poll (a simpler but weaker design) cannot
distinguish "rotated" from "read the last lines already".
"""

from __future__ import annotations

import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterator, Optional, TextIO


MAX_SOURCES = 10  # US-01 confirmed decision: max simultaneous tailed sources

# 2026-09-04 (real live incident, AC per Gal: "UI is not responsive several
# minutes already", screenshotted as "LogScan v4.9.136 (Not Responding)").
# Root-caused by directly measuring Gal's real, uploaded file
# (thunderbird_test_abnormal, 842MB, extracted from a .tar.gz he'd imported
# expecting real Thunderbird syslog content): one single "line" in that
# file is ~44.5MB (46,716,330 bytes at line 4303 of 4309) -- not a real log
# line at all, but the file itself turned out to be the same ML anomaly-
# detection training/testing sequence data already flagged for a different
# story (US-93's own Thunderbird investigation), never genuine log text.
# That one line flowing whole through every downstream stage -- per-line
# format-detection regex, normalizer.py's multi-pass redaction regex, FTS5
# indexing, and ultimately Explorer's table/detail-panel rendering -- is
# what actually froze the Qt UI thread; ingestion of the SAME file was
# already independently confirmed catastrophically slow before that (4309
# records took 637s, 55.5s of which was just the SQLite store phase).
#
# No genuine log line -- even an unusually large one (a big stack trace, a
# verbose JSON blob) -- is remotely this size; real-world log lines this
# project has ever seen top out at a few KB. Capping raw_text here means a
# future pathological file (whether truly malformed, or -- like this one --
# simply not a log file at all) can never again single-handedly blow up
# every downstream stage the way this one did, while a normal line (even a
# generously large one) is completely unaffected: 64 KiB is roughly 1,000x
# a typical single log line.
#
# Deliberately NOT silently dropping the rest of the line (this project's
# established "every line is accounted for" principle -- see
# _readlines_available()'s own 2026-08-21 fix above for the precedent):
# the line is truncated, not discarded, and tagged (RawLineEvent.truncated
# below, threaded through to normalizer.py's new "line_truncated" tag) so
# it's still visible and honestly labeled in Log Explorer instead of just
# vanishing.
MAX_RAW_LINE_CHARS = 65536  # 64 KiB


@dataclass(frozen=True)
class RawLineEvent:
    """One line handed off from the File Watcher/Tailer to the Parser Layer."""
    source_id: str
    file_path: str
    line_number: int
    byte_offset: int
    raw_text: str
    detected_at: float  # unix timestamp (seconds)
    # 2026-09-04 (see MAX_RAW_LINE_CHARS above for the full incident this
    # exists to prevent): True when raw_text was cut short of the real
    # line's full length because it exceeded MAX_RAW_LINE_CHARS. Defaults
    # to False so every pre-existing call site/test that constructs a
    # RawLineEvent without this argument keeps working unchanged.
    truncated: bool = False


class FileWatcherError(Exception):
    pass


@dataclass
class _SourceState:
    path: str
    source_id: str
    line_number: int = 0
    handle: Optional[TextIO] = field(default=None, repr=False)
    sig: Optional[tuple] = None  # (st_dev, st_ino) of the currently open handle, POSIX only
    # Resume support (2026-08-29, see ingest_pipeline.py's own writeup for
    # the full root-cause/design). Only the very FIRST successful open for
    # this source honors these (see _open()'s own comment) -- a LATER
    # reopen (e.g. this class's own rotation-detection logic in
    # _check_and_read() finding a genuinely different file at the same
    # path) always starts fresh at 0, never re-applies a stale position
    # meant for the original file.
    _pending_start_byte_offset: int = 0
    _pending_start_line_number: int = 0
    _has_applied_start_position: bool = False
    # US-89 (2026-09-04, AC per Gal -- real traceback: "Ingest failed
    # unexpectedly for Throughput.csv -- skipping this file (OverflowError:
    # Python int too large to convert to SQLite INTEGER)"). This is the
    # REAL byte offset this class hands out as RawLineEvent.byte_offset,
    # maintained by our own running count of bytes actually consumed --
    # see _drain()'s own comment for why `state.handle.tell()` itself is
    # NOT safe to use for this (or for the rotation-detection comparison
    # in _check_and_read()) for every file shape.
    _byte_offset: int = 0


def _identity(st: os.stat_result) -> Optional[tuple]:
    """(device, inode) pair, or None on platforms without a meaningful st_ino (e.g. some Windows setups)."""
    if getattr(st, "st_ino", 0):
        return (st.st_dev, st.st_ino)
    return None


class FileWatcher:
    """
    Watches up to MAX_SOURCES files, ingesting existing content once and
    then tailing for new lines across repeated poll() calls. Emits
    RawLineEvent objects via the on_line callback; surfaces problems
    (permission errors, missing files, rotation) via on_warning instead of
    raising, per US-01's "never a silent failure or crash" requirement.
    """

    def __init__(
        self,
        on_line: Callable[[RawLineEvent], None],
        on_warning: Optional[Callable[[str, str], None]] = None,
    ):
        self._on_line = on_line
        self._on_warning = on_warning or (lambda path, msg: None)
        self._sources: Dict[str, _SourceState] = {}

    # ---- public API ----

    @property
    def source_count(self) -> int:
        return len(self._sources)

    def add_source(self, path: str, start_byte_offset: int = 0, start_line_number: int = 0) -> str:
        """Register a file for ingestion/tailing. Opens it immediately (at offset 0, unless
        start_byte_offset says otherwise) but does not read yet — call poll() (or ingest_once())
        to actually read its current content.

        start_byte_offset/start_line_number (2026-08-29, resume support -- see
        ingest_pipeline.py's own docstring for the full design): when start_byte_offset is
        non-zero, the very first successful open of this source seeks to that byte position
        before anything is read, and its line-number counter starts from start_line_number
        instead of 0. The caller is responsible for only ever passing a non-zero value once
        it has confirmed (via an exact, unchanged size+mtime match against a previous
        checkpoint) that this is genuinely resuming a previous, interrupted read of the SAME
        file content -- this class has no way to verify that itself, it just seeks where told."""
        if len(self._sources) >= MAX_SOURCES:
            raise FileWatcherError(
                f"Cannot add source: {MAX_SOURCES} simultaneous sources already active "
                "(US-01 confirmed limit)"
            )
        source_id = str(uuid.uuid4())
        state = _SourceState(
            path=path,
            source_id=source_id,
            _pending_start_byte_offset=start_byte_offset,
            _pending_start_line_number=start_line_number,
        )
        try:
            self._open(state)
        except FileNotFoundError:
            self._on_warning(path, "source file not found at registration time — will retry on poll()")
        except PermissionError:
            self._on_warning(path, "permission denied opening source file — will retry on poll()")
        except OSError as exc:
            # Added 2026-08-19, after a real crash Gal caught live in
            # PyCharm's debugger: open() raised "OSError: [Errno 22]
            # Invalid argument" for a freshly-extracted archive-member temp
            # file (archive_ingest.py's own extraction -- a DIFFERENT call
            # site than the 2026-08-13 OneDrive-placeholder fix in
            # _drain() below, which covers *reading* an already-open
            # existing file, not *opening* a brand new local temp file).
            # Confirmed against Gal's own logscan.log: this exact,
            # previously-uncaught OSError silently killed the whole
            # background import thread -- no error was ever shown, the
            # import just looked "stuck" forever, and every file queued
            # behind it silently never started either (see
            # ingest_worker.py's run() and add_logs_view.py's
            # _on_worker_error() for the rest of this fix). Treated the
            # same as FileNotFoundError/PermissionError above: a real,
            # recoverable "couldn't open it (yet)" warning, never a reason
            # to blow up the whole ingest.
            self._on_warning(path, f"could not open source file ({exc}) — will retry on poll()")
        self._sources[source_id] = state
        return source_id

    def remove_source(self, source_id: str) -> None:
        state = self._sources.pop(source_id, None)
        if state and state.handle:
            try:
                state.handle.close()
            except OSError:
                pass

    def ingest_once(self, source_id: str) -> int:
        """One-pass read of everything currently in the file. Returns the number of lines read.
        This alone satisfies AC1 (static file ingestion) — poll() reuses the same code path for
        ongoing tailing (AC2).

        2026-08-21 fix ("blank message line" investigation, real evidence: Gal's
        anomaly_labels.txt): passes flush_partial_line=True, since a one-shot static-file
        read has no future poll() that will ever come back to pick up a trailing line with
        no newline at EOF -- see _readlines_available()'s docstring for the full writeup and
        real-file evidence."""
        return self._check_and_read(self._sources[source_id], flush_partial_line=True)

    def poll(self) -> int:
        """Check every registered source once for new content or rotation. Returns total new lines
        read across all sources. Call this repeatedly (see run()) to tail. Deliberately does NOT
        flush a trailing no-newline line (unlike ingest_once() above) -- during live tailing the
        file may genuinely still be mid-write, and the rest of that line may show up on the very
        next poll()."""
        total = 0
        for state in list(self._sources.values()):
            total += self._check_and_read(state)
        return total

    def run(self, interval: float = 1.0, stop_after: Optional[float] = None) -> None:
        """Blocking poll loop. interval=1.0s comfortably clears the 30s tailing-latency budget
        (US-01) with large margin. stop_after (seconds) is for tests/demos; omit to run forever."""
        start = time.monotonic()
        while stop_after is None or (time.monotonic() - start) < stop_after:
            self.poll()
            time.sleep(interval)

    # ---- internals ----

    def _open(self, state: _SourceState) -> None:
        f = open(state.path, "r", encoding="utf-8", errors="replace", newline="")
        st = os.fstat(f.fileno())
        state.handle = f
        state.sig = _identity(st)
        # Resume support (2026-08-29): apply a pending start position at
        # most once per source, on whichever open first succeeds (the
        # immediate one from add_source(), or a later retry from
        # _check_and_read() if the file wasn't available yet at
        # add_source() time -- see that method's own comment). Any
        # SUBSEQUENT reopen of this same _SourceState (this class's own
        # rotation handling in _check_and_read(), which discards and
        # reopens on a genuinely different file) already has
        # _has_applied_start_position=True by then, so it always starts
        # fresh at 0 -- a rotated-in file is not the same content this
        # resume position was ever meant for.
        if not state._has_applied_start_position:
            state._has_applied_start_position = True
            if state._pending_start_byte_offset > 0:
                f.seek(state._pending_start_byte_offset)
                state.line_number = state._pending_start_line_number
                # US-89: our own running byte counter (see _drain()) has to
                # resume from the same real position we just seek()'d to,
                # not 0 -- otherwise the very first line read after a
                # resume would be counted as if it started at byte 0 of
                # this run, undercounting every offset from here on by
                # exactly the resumed-past amount.
                state._byte_offset = state._pending_start_byte_offset
        else:
            # US-89: any OTHER open of this _SourceState is either the very
            # first open of a fresh (non-resuming) source, or a rotation-
            # triggered reopen of a genuinely different file at the same
            # path (_check_and_read()'s own rotation handling) -- either
            # way this is new content starting at its own byte 0, so the
            # running counter must restart at 0 too, never carry over a
            # previous file's count.
            state._byte_offset = 0

    def _check_and_read(self, state: _SourceState, flush_partial_line: bool = False) -> int:
        count = 0

        # Source was never successfully opened (e.g. missing/locked at add_source time) — retry now.
        if state.handle is None:
            try:
                self._open(state)
            except FileNotFoundError:
                self._on_warning(state.path, "source file still not found — will retry")
                return 0
            except PermissionError:
                self._on_warning(state.path, "permission denied opening source file — will retry")
                return 0
            except OSError as exc:
                # See add_source()'s matching except OSError above for the
                # full 2026-08-19 writeup -- ingest_once() (US-05's
                # single-pass read, used by every ingest_file() call) drives
                # _check_and_read() directly, so this retry-open here is
                # actually the FIRST place a freshly-added source's real
                # open attempt lands, not just a later poll() retry.
                self._on_warning(state.path, f"could not open source file ({exc}) — will retry")
                return 0

        # 1. Drain whatever is newly available on the currently-open handle FIRST — this is what
        #    is safe to read even if the path has already been rotated underneath it.
        count += self._drain(state, flush_partial_line=flush_partial_line)

        # _drain() may have hit an OSError mid-read (see its own comment --
        # e.g. a OneDrive placeholder file briefly failing readline()) and
        # discarded state.handle so the next poll() reopens fresh. Nothing
        # below here can run against a None handle -- bail out for this
        # poll cycle now that the warning's already been reported; a normal
        # retry-on-next-poll, exactly like the missing/permission-denied
        # cases above.
        if state.handle is None:
            return count

        # 2. Now check whether the path points to a different file than our open handle (rotation).
        try:
            path_st = os.stat(state.path)
        except FileNotFoundError:
            self._on_warning(state.path, "source file not found (may be mid-rotation) — will retry")
            return count
        except PermissionError:
            self._on_warning(state.path, "permission denied stat-ing source file — will retry")
            return count

        path_sig = _identity(path_st)
        # US-89 (2026-09-04): this used to be `state.handle.tell()`, which
        # is exactly the same unsafe "opaque cookie, not a real byte
        # count" value discussed in _drain()'s comment above -- comparing
        # it against `path_st.st_size` produced a FALSE "log rotation
        # detected (rename/truncate)" warning for Throughput.csv (a real,
        # never-rotated file), since its huge cookie value made
        # `path_st.st_size < handle_pos` true every single time this ran.
        # `state._byte_offset` is our own real running byte count (see
        # _drain()), so this comparison now means what it always was
        # meant to mean: "does the file on disk now report FEWER bytes
        # than we've actually read from our open handle so far".
        handle_pos = state._byte_offset
        renamed_or_replaced = path_sig is not None and path_sig != state.sig
        truncated_in_place = not renamed_or_replaced and path_st.st_size < handle_pos

        if renamed_or_replaced or truncated_in_place:
            self._on_warning(
                state.path,
                "log rotation detected (rename/truncate) — draining old handle, then reopening",
            )
            count += self._drain(state)  # final catch-up read in case anything landed just before rotation
            try:
                state.handle.close()
            except OSError:
                pass
            state.handle = None
            state.sig = None
            try:
                self._open(state)
            except (FileNotFoundError, PermissionError, OSError) as exc:
                # OSError added 2026-08-19 alongside the other two _open()
                # call sites in this file -- see add_source()'s comment for
                # the full writeup (a bare OSError, e.g. Errno 22, is not a
                # FileNotFoundError/PermissionError subclass and was falling
                # through uncaught here too before this fix).
                self._on_warning(state.path, f"rotation handling: could not reopen new file yet ({exc})")
                return count
            count += self._drain(state)  # read the new file's initial content, if any

        return count

    def _drain(self, state: _SourceState, flush_partial_line: bool = False) -> int:
        assert state.handle is not None
        n = 0
        try:
            for raw in _readlines_available(state.handle, flush_partial_line=flush_partial_line):
                state.line_number += 1
                # US-89 (2026-09-04): byte_offset used to be
                # `state.handle.tell()`, taken right after this exact
                # line's readline() call -- which is unsafe here. Real
                # evidence: for Throughput.csv (bare-"\r"-terminated
                # lines), `tell()` returns an opaque, encoding/decoder-
                # state-dependent "cookie" for every line except the one
                # that lands exactly on true EOF -- confirmed directly,
                # values like 340282367000166625996085689099021713419,
                # vastly larger than SQLite's 64-bit INTEGER range. That
                # huge value flowed straight into NormalizedLogRecord.
                # file_offset (normalizer.py) and, at the end of a chunk,
                # into search_service.record_resume_checkpoint()'s
                # "byte_offset" column -- the latter has no OverflowError
                # guard (unlike store.py's own row insert, which does),
                # so THAT write is what raised Gal's uncaught "OverflowError:
                # Python int too large to convert to SQLite INTEGER" and
                # killed the whole import. Using our own running count of
                # real bytes actually consumed (`raw` re-encoded the same
                # way the file was decoded) sidesteps tell()'s opaque-
                # cookie behavior entirely -- confirmed directly this
                # matches the true file size at EOF, and that a later
                # `f.seek()` to one of these computed offsets correctly
                # lands back at the right line boundary, so this stays
                # fully compatible with the resume-checkpoint feature that
                # depends on seeking back to a previously-recorded offset.
                state._byte_offset += len(raw.encode("utf-8", errors="replace"))
                # MAX_RAW_LINE_CHARS (see its own comment above): the byte-
                # offset accounting just above already used the FULL,
                # untruncated `raw` string -- this must stay that way (the
                # resume-checkpoint/seek-back feature depends on real file
                # positions, not the length of whatever we chose to keep
                # in memory) -- only raw_text, what actually flows to
                # format-matching/redaction/storage/UI from here on, is
                # ever capped.
                raw_text = raw.rstrip("\r\n")
                full_len = len(raw_text)
                truncated = full_len > MAX_RAW_LINE_CHARS
                if truncated:
                    raw_text = (
                        raw_text[:MAX_RAW_LINE_CHARS]
                        + f" …[LogScan TRUNCATED this line: {full_len:,} chars total, "
                        f"kept the first {MAX_RAW_LINE_CHARS:,} — see the 'Truncated line' tag filter]"
                    )
                event = RawLineEvent(
                    source_id=state.source_id,
                    file_path=state.path,
                    line_number=state.line_number,
                    byte_offset=state._byte_offset,
                    raw_text=raw_text,
                    detected_at=time.time(),
                    truncated=truncated,
                )
                self._on_line(event)
                n += 1
        except OSError as exc:
            # Added 2026-08-13, after a real crash Gal caught live in
            # PyCharm's debugger: f.readline() raised "OSError: [Errno 22]
            # Invalid argument" reading a file under a OneDrive-synced
            # folder (C:/Users/.../OneDrive/Desktop/Scan_logs/.../debug.log)
            # -- a known Windows/OneDrive "Files On-Demand" quirk where a
            # cloud-placeholder file that isn't fully hydrated yet can
            # briefly fail a read with EINVAL even though the path/handle
            # are otherwise fine. Before this fix, NOTHING between here and
            # ingest_pipeline.ingest_file() caught OSError, so this
            # propagated all the way out and broke ingest_file()'s own
            # documented "never raises" contract -- exactly the "silent
            # failure or crash" this module's docstring above says it
            # exists to prevent. Handled the same way as the
            # FileNotFoundError/PermissionError cases elsewhere in this
            # class: warn and let the next poll()/retry pick it back up,
            # rather than crashing the ingest worker thread over one bad
            # read. The handle is discarded (not just left half-broken) so
            # the next attempt reopens fresh, in case OneDrive has finished
            # hydrating the file by then.
            self._on_warning(
                state.path,
                f"error reading from source file ({exc}) -- will retry",
            )
            try:
                state.handle.close()
            except OSError:
                pass
            state.handle = None
            state.sig = None
        return n


def _readlines_available(f: TextIO, flush_partial_line: bool = False) -> Iterator[str]:
    """Yield only complete (newline-terminated) lines currently available in f, leaving any
    trailing partial line (still being written) unconsumed for the next poll -- UNLESS
    flush_partial_line is True, in which case a trailing line with no newline at EOF is
    yielded anyway instead of being withheld.

    2026-08-21 fix ("blank message line" investigation, real evidence: Gal's
    anomaly_labels.txt). Gal reported blank Message cells in Log Explorer for
    anomaly_labels.txt and debug.log and asked to "fill it with the message in the
    compatible log". Getting the actual raw anomaly_labels.txt bytes (not just a
    logscan.log excerpt) showed two DIFFERENT things going on, only one of which is a bug:

      1. Line 2 of the real file is genuinely, completely empty (a blank line between the
         header sentence and the first UUID). LogScan showing a blank Message for THAT row
         is correct, expected behavior -- a blank source line legitimately has no message
         to show, and this fix deliberately leaves that behavior unchanged.

      2. The file's LAST line -- `1643649d-2f42-4303-bfcd-7798baec19f9`, one of only four
         VM instances the file flags as having injected anomalies -- has no trailing
         newline (confirmed via `cat -A`/`wc -l` on the real uploaded file: 6 real content
         lines, `wc -l` reports 5 because the last one isn't newline-terminated). Before
         this fix, this line was silently and PERMANENTLY dropped every single time this
         file was ingested via "Add Logs" -- not a blank-message display issue, real data
         loss: this VM instance ID has never appeared anywhere in LogScan across any of
         Gal's 6 historical ingestions of this file (confirmed via logscan.log: every one
         reported 5 records, never the correct 6).

    Root cause of #2: this function was withholding ANY line that doesn't end in "\n",
    reasoning that it might still be mid-write (correct for live tailing via poll(), where
    the rest of that line could show up on the very next poll). But ingest_file()'s one-shot
    static-file path (ingest_once(), used by "Add Logs") reuses this exact same function --
    and for a one-shot read, there IS no next poll() that will ever come back to pick up
    that withheld line. It was being silently discarded forever, every time.

    Fix: ingest_once() now passes flush_partial_line=True (poll()/live tailing still
    default to False, unchanged) so a trailing no-newline line is treated as complete and
    read on a one-shot ingest, while live-tailing behavior is completely unaffected.

    2026-08-24 perf fix (Gal: "still looking slow" -- a real 2.72GB conn.log ingest,
    logscan.log showing each 20,000-record chunk's DB insert taking only ~15% of the
    wall-clock gap between chunks; the other ~85% happens here, before add_records() is
    ever called). Root cause: `pos = f.tell()` was called before EVERY SINGLE readline()
    -- but `pos` is only ever used on the ONE line above (`f.seek(pos)`), which is
    UNREACHABLE whenever flush_partial_line=True. ingest_once() (US-05, the function this
    module's docstring says is used by every "Add Logs" import, including the one-shot
    streaming path added in US-40) always passes flush_partial_line=True -- so for that
    entire code path, every single tell() call was pure overhead, computed and then
    discarded, never once actually used. Confirmed directly: `TextIOWrapper.tell()` is
    documented to require reconstructing decoder state, not just returning a cached
    counter, and a benchmark reading 200,000 plain lines showed the tell()-every-line
    pattern this function used running ~8x slower than a plain readline() loop with no
    tell() at all (0.729s vs 0.089s in-sandbox) -- and `_drain()` below calls
    `state.handle.tell()` a SECOND time per line on top of this one (for byte_offset),
    so real streamed ingests were paying this cost twice over. This fix only skips the
    now-provably-dead call when flush_partial_line=True; poll()/live-tailing (which
    still needs `pos` for the real seek-back below) is completely unchanged -- same
    tell()-per-line behavior as before, zero behavior change, zero risk there. The
    second, still-live tell() in `_drain()` (needed for the dedup-ID hash's byte_offset)
    is NOT touched by this fix -- see search_service.py's/schema.py's own 2026-08-24
    WAL-checkpoint fix for the other, separate root cause behind Gal's original ingest-
    speed report; this is an additional, independent bottleneck in the parsing/reading
    stage, not the database-write stage that fix addressed."""
    while True:
        pos = None if flush_partial_line else f.tell()
        line = f.readline()
        if not line:
            break  # EOF for now
        # US-89 (2026-09-04, AC per Gal -- real evidence: Throughput.csv, a
        # genuine old-Mac-style CSV using bare "\r" line endings for every
        # line except its very last, confirmed via raw-byte inspection: 30
        # "\r" separators, one trailing "\n"). `f` is opened with
        # newline="" (see _open()), which puts readline() in "universal
        # newlines" RECOGNITION mode -- it already correctly splits on any
        # of "\r", "\n", or "\r\n" as a complete line terminator, it just
        # returns that terminator untranslated instead of normalizing it
        # to "\n". Before this fix, this check only accepted a line ending
        # in "\n" as "complete" -- so EVERY bare-"\r"-terminated line (all
        # 30 real data rows in Throughput.csv) was wrongly treated as a
        # still-being-written PARTIAL line, and since flush_partial_line=
        # True (ingest_once()'s one-shot "Add Logs" read), this loop
        # yielded that one line and then immediately `break`'d -- meaning
        # only the file's first line (the header) was EVER read, no matter
        # how many times the source was reopened. Confirmed directly:
        # ingest_file() against the real file returned only 1 record
        # before this fix. Accepting "\r" here too (in addition to "\n")
        # fixes this for any bare-CR file without changing behavior for
        # ordinary "\n"- or "\r\n"-terminated files at all -- readline()
        # already resolved the "is this \r standalone, or the start of
        # \r\n" ambiguity internally before ever returning the line, so a
        # returned line ending in "\r" is always a genuine, complete line,
        # never a guess.
        if not line.endswith(("\n", "\r")):
            if flush_partial_line:
                yield line
            else:
                f.seek(pos)  # partial line at EOF — rewind and wait for the rest to be written
            break
        yield line
