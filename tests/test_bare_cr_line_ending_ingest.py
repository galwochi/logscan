"""Tests for the US-89 (2026-09-04) fix to bare-"\\r"-only line endings,
AC per Gal: a pasted traceback --

    2026-09-04 16:00:14 ERROR   [MainThread] logscan.logscan_desktop_app.
    views.add_logs_view: Ingest failed unexpectedly for Throughput.csv --
    skipping this file (OverflowError: Python int too large to convert to
    SQLite INTEGER)

-- followed by Gal uploading the real `Throughput.csv` (1425 bytes, 31
real lines: 1 header + 30 daily data rows, columns `Date,Throughput,
Mitigation Time,Rule Latency,Redundancy`).

Real evidence (confirmed via raw-byte inspection of Gal's own upload):
this file uses old-Mac-style bare "\\r" line endings for every line
separator except its very last, which is "\\r\\n" -- 31 "\\r" bytes total,
1 "\\n" (`b"...5,0.6999324,0.0975\\r\\n"` at true EOF). Real, disclosed
data-quality quirk in the source file, not corruption.

Two real, compounding bugs in `_vendored_ingestion/watcher.py`, both
fixed here (see that file's own "US-89" comments at each site for the
full root-cause writeup):

  1. `_readlines_available()` treated ANY line not ending in "\\n" as a
     still-being-written partial line -- so every bare-"\\r"-terminated
     line (all 30 real data rows) was wrongly withheld, and since
     `ingest_once()` (used by every "Add Logs" import) passes
     flush_partial_line=True, this yielded the file's first line (the
     header) and then immediately stopped. Confirmed directly: before
     this fix, `ingest_file()` against the real file returned only 1
     record, no matter how many times the source was reopened.

  2. Even once #1 is fixed, `_drain()`'s per-line `byte_offset` (and
     `_check_and_read()`'s rotation-detection check) used to come from
     `state.handle.tell()` -- which, for a stream that just read a line
     ending in a bare "\\r" (CPython has to hold a "pending lookahead,
     unresolved \\r" decoder state until it knows whether a "\\n" follows),
     returns an opaque, encoding/decoder-state-dependent "cookie" instead
     of a real byte count. Confirmed directly: a value like
     340282367000166625996085689099021713419 -- vastly beyond SQLite's
     64-bit INTEGER range. That flowed into `NormalizedLogRecord.
     file_offset` (stored per record) and, at each chunk boundary, into
     `search_service.record_resume_checkpoint()`'s `byte_offset` column,
     which (unlike `store.py`'s own row insert) had no `OverflowError`
     guard -- exactly the uncaught crash Gal hit. Fixed by having
     `_SourceState` track its own real running byte count (each line
     re-encoded the same way it was decoded) instead of trusting
     `tell()`'s value as a comparable/storable number -- confirmed this
     still round-trips correctly through `f.seek()` for the resume
     feature, and matches the true file size at EOF.

`record_resume_checkpoint()` also picked up a defense-in-depth
`OverflowError` guard (matching `store.py`'s `_insert_row()` precedent),
independent of fix #2 above, in case some other unforeseen scenario ever
again hands it a too-large integer.

Run with: python -m pytest tests/test_bare_cr_line_ending_ingest.py -v
"""

import os
import sqlite3
import tempfile

import pytest

from logscan_desktop_app._vendored_ingestion.watcher import FileWatcher
from logscan_desktop_app.ingest_pipeline import ingest_file
from logscan_desktop_app.search_service import SearchService

# Verbatim shape of Gal's real Throughput.csv: a header plus 3 data rows
# (trimmed from the real 30 for a fast, deterministic fixture), every
# separator a bare "\r" except the very last, which is "\r\n" -- exactly
# matching the real file's own byte-for-byte pattern (31 "\r", 1 "\n", 1
# "\r\n", confirmed via raw-byte inspection of the real upload).
_HEADER = "Date,Throughput,Mitigation Time,Rule Latency,Redundancy"
_ROWS = [
    "01/11/2023,0.28929595,0.8917,0.7962881,0.8917",
    "02/11/2023,0.98387161,0.0875,0.0341269,0.0875",
    "03/11/2023,0.38698068,0.6517,0.9855579,0.6517",
]
_BARE_CR_CSV_BYTES = ("\r".join([_HEADER] + _ROWS[:-1]) + "\r" + _ROWS[-1] + "\r\n").encode("utf-8")


@pytest.fixture
def bare_cr_csv_file(tmp_path):
    path = tmp_path / "Throughput.csv"
    path.write_bytes(_BARE_CR_CSV_BYTES)
    return str(path)


def test_no_line_is_dropped_for_bare_cr_endings(bare_cr_csv_file):
    # Before the fix, this returned only 1 record (the header) -- every
    # bare-"\r"-terminated line was wrongly treated as an unfinished
    # partial line and withheld.
    result = ingest_file(bare_cr_csv_file)
    assert not result.error
    assert len(result.records) == 4  # header + 3 data rows
    assert result.records[0].message == _HEADER
    assert result.records[-1].message == _ROWS[-1]


def test_no_warnings_and_no_false_rotation_detected(bare_cr_csv_file):
    # Before fix #2, the huge tell()-cookie byte offset made
    # `_check_and_read()` believe the file had been truncated out from
    # under it (a real file, never touched again after ingest started),
    # emitting a spurious "log rotation detected (rename/truncate)"
    # warning on every single read.
    result = ingest_file(bare_cr_csv_file)
    assert result.warnings == []


def test_file_offsets_are_real_and_sqlite_storable(bare_cr_csv_file):
    # Confirms fix #2 directly: every record's file_offset must be a
    # genuine, small, monotonically-increasing byte position (not an
    # opaque tell() cookie), and must actually fit in SQLite's signed
    # 64-bit INTEGER range.
    result = ingest_file(bare_cr_csv_file)
    real_size = os.path.getsize(bare_cr_csv_file)
    sqlite_int_max = 2**63 - 1

    offsets = [r.file_offset for r in result.records]
    assert offsets == sorted(offsets), "file_offset must increase monotonically, line by line"
    assert all(0 < off <= real_size for off in offsets), (
        f"expected every file_offset to be a real position within the {real_size}-byte file, got {offsets}"
    )
    assert offsets[-1] == real_size, "the last record's offset should land exactly on the true EOF byte count"
    assert all(off <= sqlite_int_max for off in offsets)


def test_streaming_ingest_with_real_resume_checkpoint_does_not_raise(bare_cr_csv_file):
    """The exact end-to-end path Gal's real crash came through: the
    merged parse-AND-store streaming mode (ingest_worker._run_streaming's
    design), with a real on-disk SearchService and a real
    record_resume_checkpoint() call at the final chunk boundary. Before
    the fix, this raised an uncaught OverflowError."""
    db_path = tempfile.mktemp(suffix=".sqlite3")
    service = SearchService(db_path=db_path)
    try:
        stored = []

        def on_chunk(chunk):
            stored.extend(chunk)
            service.add_records(chunk)

        checkpoints = []

        def on_checkpoint(byte_offset, line_number, stored_in_chunk):
            checkpoints.append((byte_offset, line_number, stored_in_chunk))
            st = os.stat(bare_cr_csv_file)
            service.record_resume_checkpoint(
                bare_cr_csv_file, st.st_size, st.st_mtime, byte_offset, line_number, stored_in_chunk
            )

        result = ingest_file(bare_cr_csv_file, on_chunk=on_chunk, on_checkpoint=on_checkpoint)

        assert not result.error
        assert len(stored) == 4
        # Exactly the shape of Gal's real crash: one final checkpoint at
        # true EOF, with a real, SQLite-safe byte_offset.
        assert len(checkpoints) == 1
        final_byte_offset, final_line_number, final_stored_count = checkpoints[0]
        assert final_byte_offset == os.path.getsize(bare_cr_csv_file)
        assert final_line_number == 4
        assert final_stored_count == 4

        # And the checkpoint really did make it into the database (no
        # exception was swallowed silently instead of actually writing).
        row = service.resume_checkpoint(bare_cr_csv_file)
        assert row is not None
        assert row[2] == final_byte_offset  # byte_offset column
    finally:
        service.close()
        if os.path.exists(db_path):
            os.remove(db_path)


def test_filewatcher_running_byte_offset_matches_real_tell_for_ordinary_newline_files(tmp_path):
    """Regression guard: ordinary "\\n"-terminated files must keep getting
    exactly the same byte_offset as before this fix (this project has
    many existing passing tests that already assume that) -- the new
    hand-computed running counter must never drift from the real
    tell()-based value for the common, unaffected case."""
    path = tmp_path / "ordinary.log"
    text = "line one\nline two\nline three\n"
    # 2026-09-09: pin newline="\n" explicitly. Without it, Python's default
    # text-mode write applies platform-specific newline translation -- on
    # Windows, every "\n" becomes "\r\n" on disk, silently inflating the
    # real byte count by 1 per line. FileWatcher (see watcher.py's _open(),
    # which itself uses newline="" to read the file's bytes untranslated)
    # then correctly reports the CRLF-inflated offsets, but this test's
    # hardcoded expected values ([9, 18, 29]) were computed from the
    # pre-translation string length, so they only matched on Linux/macOS.
    # Confirmed as the root cause of a real Windows-only failure Gal hit:
    # got [10, 20, 32] (exactly +1 byte per line) instead of [9, 18, 29].
    path.write_text(text, encoding="utf-8", newline="\n")

    events = []
    watcher = FileWatcher(on_line=lambda e: events.append(e))
    source_id = watcher.add_source(str(path))
    watcher.ingest_once(source_id)

    assert [e.byte_offset for e in events] == [9, 18, 29]
    assert [e.byte_offset for e in events][-1] == os.path.getsize(str(path))


def test_genuine_truncation_is_still_detected_after_switching_off_tell(tmp_path):
    """Regression guard for the OTHER half of _check_and_read()'s
    rotation-detection logic: switching its comparison from
    `state.handle.tell()` to our own running byte counter must not break
    real truncation detection for an ordinary file that actually shrinks
    underneath an open handle."""
    path = tmp_path / "growing.log"
    path.write_text("line one\nline two\nline three\n", encoding="utf-8")

    warnings = []
    watcher = FileWatcher(on_line=lambda e: None, on_warning=lambda p, m: warnings.append((p, m)))
    source_id = watcher.add_source(str(path))
    watcher.poll()  # reads all 3 lines, handle now positioned at byte 30

    # Genuinely truncate the file in place (not a rename/replace).
    path.write_text("x\n", encoding="utf-8")
    watcher.poll()

    assert any("rotation detected" in msg for _p, msg in warnings), (
        "a real in-place truncation must still be detected as rotation"
    )


def test_record_resume_checkpoint_survives_an_overflow_defensively(tmp_path):
    """Defense-in-depth guard added directly to record_resume_checkpoint()
    itself: even if some future, different bug ever again hands it a
    byte_offset too large for SQLite, this must degrade to a logged
    warning (matching store.py's own _insert_row() precedent for the
    exact same exception type), never an uncaught crash."""
    db_path = tempfile.mktemp(suffix=".sqlite3")
    service = SearchService(db_path=db_path)
    try:
        too_large = 2**100  # nowhere close to fitting in SQLite's INTEGER
        # Must not raise.
        service.record_resume_checkpoint("/some/fake/path.log", 100, 0.0, too_large, 5, 5)
        # And must not have left a bad row behind either.
        assert service.resume_checkpoint("/some/fake/path.log") is None
    finally:
        service.close()
        if os.path.exists(db_path):
            os.remove(db_path)
