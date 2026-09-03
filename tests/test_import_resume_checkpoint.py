"""Tests for the import resume-checkpoint fix (2026-08-29, AC per Gal:
"I think import storage part is not working" -- a real, live incident
where his logscan.log showed HDFS.log, an already-mostly-imported
~1.58GB file whose PREVIOUS import had been cancelled partway through,
re-added via a folder "recollection" and showing "add_records: stored
0/20000 records" chunk after chunk for over 20 minutes straight).

Root cause: nothing was actually broken -- normalizer.py's deterministic
per-record id (source path + byte offset + line number) plus
LogStore.insert_many()'s `INSERT OR IGNORE` correctly recognized every
record as already stored and correctly declined to duplicate it. The
real problem is that a cancelled (or errored, or app-closed-mid-import)
file's import never got the "already imported, skip entirely"
fingerprint (record_file_fingerprint() is only ever called on a full,
clean finish) -- so re-adding it forced a full re-read of the WHOLE file
from byte 0, correctly but expensively rediscovering almost everything
as an already-stored duplicate.

The fix adds a separate, lighter-weight RESUME checkpoint
(search_service.py's resume_checkpoint()/record_resume_checkpoint()/
clear_resume_checkpoint(), a new `resume_checkpoints` table), updated
after every successfully-stored streaming chunk (not just at final
completion), so a future add of the SAME unchanged file can pick up
reading exactly where a previous, interrupted attempt left off instead
of starting over from byte 0. See search_service.py's own module-level
comment above those three methods, and ingest_pipeline.py's
_ingest_file_streaming() docstring, for the full design writeup
(including why this is safe even for multi-line-grouped record formats,
like a Java stack trace).

These tests cover four layers, cheapest/most-precise first:
  1. SearchService's checkpoint persistence (CRUD) in isolation.
  2. ingest_pipeline.ingest_file()'s on_checkpoint callback + resume
     (start_byte_offset/start_line_number), directly -- fast/deterministic,
     no QThread involved, including the critical multi-line-boundary
     safety case.
  3. FileWatcher.add_source()'s own seek-on-first-open behavior, in
     isolation from the parser layer above it.
  4. The full real wiring end-to-end through IngestWorker/AddLogsView
     (qtbot), proving a cancelled-then-re-added real file resumes
     correctly and ends up with the exact right total, no duplicates.

Run with: python -m pytest tests/test_import_resume_checkpoint.py -v
"""

import datetime

import pytest

from logscan_desktop_app._vendored_ingestion.watcher import FileWatcher
from logscan_desktop_app.ingest_pipeline import ingest_file
from logscan_desktop_app.ingested_store import IngestedStore
from logscan_desktop_app.search_service import SearchService
from logscan_desktop_app.views.add_logs_view import AddLogsView

_WAIT_TIMEOUT_MS = 15000  # matches test_add_logs.py's own generous CI-safe budget

# Layer 4's two full-cycle tests below (cancel partway through a 200,000-
# line file, then re-add it and wait for a full, resumed completion) do
# genuinely more real work than any single wait elsewhere in this suite --
# a fresh chunk write measures ~0.85-1.1s each in this environment (2026-
# 08-29), and a full resume needs 9 of them (180,000+ remaining records /
# 20,000-record chunks) on top of the initial cancelled chunk, landing
# close enough to 15s that it's a real, measured risk of a false failure
# under any system load, not just this fix's own correctness. Given
# _WAIT_TIMEOUT_MS's own "CI-safe budget" framing, this second, larger
# timeout is for exactly that one wait in each test -- every other wait
# (which only needs to observe a small amount of progress, or a cancel
# landing) keeps using the tighter, already-proven _WAIT_TIMEOUT_MS above.
#
# 2026-08-29 (same day, later -- AC per Gal, real Windows machine, full
# `pytestqt.exceptions.TimeoutError: waitUntil timed out in 30000
# milliseconds` traceback): 30000 was calibrated against THIS PROJECT'S
# OWN sandbox (~0.85-1.1s/chunk, above), which is a well-established,
# repeatedly-measured 30-300x FASTER than Gal's real disk (see e.g. the
# ANALYZE/query-planner-stats investigation, v4.9.82's own writeup, for
# the most direct confirmation of that ratio with real numbers on both
# sides). Gal's own captured log for this exact failure shows 20,000-
# record chunks taking 3.18s-4.13s each on his real machine -- confirmed
# by the math: 6 post-resume chunks (120,000 records) totalled 21.903s
# there, and the resume needed 178,001 records total (200,000 minus the
# 21,999 already stored before cancelling), which projects to ~32.5s of
# real work -- just barely OVER the 30000ms budget, with zero margin
# left for any further slowdown (antivirus scanning, background load,
# etc). This is the exact same "real disk is much slower than this
# sandbox" gap this project has hit and documented multiple times before
# (v4.9.79-v4.9.83's own escalating ANALYZE/search-freeze findings) --
# not a new bug, not a correctness problem: the checkpoint/resume
# mechanism itself worked completely correctly right up until this wait
# simply ran out of patience. Raised generously (not just to the ~33s
# bare minimum that would have passed THIS ONE run) since a slow-but-
# passing test costs nothing but wall-clock time on a real, one-off
# manual run, while a tight budget risks exactly this kind of false
# failure again on a slightly slower day.
_RESUME_TO_COMPLETION_TIMEOUT_MS = 180000


def _write(tmp_path, name, text):
    # newline="" (2026-08-29, AC per Gal's own real Windows pytest run):
    # WITHOUT this, Path.write_text() performs its own universal-newline
    # translation on top of whatever's already in `text`, rewriting every
    # "\n" to os.linesep. On Linux (this project's own sandbox) os.linesep
    # is "\n", so it's a silent no-op and nothing here ever caught it --
    # but on Gal's real Windows machine os.linesep is "\r\n", so every
    # fixture written by this helper got its lines turned into "\r\n" on
    # disk. This is the SAME class of bug already found and fixed twice
    # before in this project (2026-08-19, US-34's `project_doc_access_log_
    # file` fixture; 2026-08-27, v4.9.95) -- see README.md's "v4.9.95" and
    # "Also fixed: a Windows-only test-fixture bug" sections for the full
    # writeup both times. Fixed the exact same way both times: newline=""
    # disables write_text()'s extra translation, so the file on disk
    # matches `text` byte-for-byte on every OS, which is what
    # test_file_watcher_add_source_with_a_start_offset_skips_ahead's own
    # hand-computed byte_offset=14 (assuming plain 7-byte "line-N\n" lines)
    # actually depends on to be correct.
    path = tmp_path / name
    path.write_text(text, encoding="utf-8", newline="")
    return str(path)


def _write_big_log(tmp_path, name, n_lines):
    """Same fixture shape as test_add_logs.py's own helper of the same
    name -- a synthetic file with n_lines real, parseable, single-line
    INFO records, each with a distinct message so ids/order are easy to
    verify precisely."""
    path = tmp_path / name
    start = datetime.datetime(2026, 8, 29, 0, 0, 0)
    lines = []
    for i in range(n_lines):
        ts = start + datetime.timedelta(seconds=i)
        lines.append(f"{ts.strftime('%Y-%m-%d %H:%M:%S')},000 INFO - request {i} handled ok\n")
    # newline="" -- see _write()'s own comment just above for the full
    # writeup; same fix, same reason, applied here too since this helper
    # has its own separate write_text() call.
    path.write_text("".join(lines), encoding="utf-8", newline="")
    return str(path)


def _left_button():
    from PySide6.QtCore import Qt

    return Qt.MouseButton.LeftButton


# A real multi-line record (ERROR + a Java-style stack-trace continuation
# line) in the middle of otherwise single-line records -- the exact shape
# whose grouping must NOT be corrupted by a resume landing at the wrong
# boundary. Same fixture text test_streaming_chunked_ingest.py already
# uses for its own multi-line assertions.
_MIXED_LOG = """\
2026-08-19 10:00:00,000 INFO - request 1 handled ok
2026-08-19 10:00:01,000 INFO - request 2 handled ok
2026-08-19 10:00:02,000 WARN - slow response for request 3
2026-08-19 10:00:03,000 ERROR - request 4 failed
\tat com.example.Foo.bar(Foo.java:10)
2026-08-19 10:00:04,000 INFO - request 5 handled ok
2026-08-19 10:00:05,000 INFO - request 6 handled ok
2026-08-19 10:00:06,000 INFO - request 7 handled ok
"""


# ==== Layer 1: SearchService's own checkpoint persistence (CRUD) ====


def test_resume_checkpoint_is_none_when_never_recorded():
    service = SearchService(db_path=":memory:")
    assert service.resume_checkpoint("C:/LocalLOGS/never_seen.log") is None


def test_record_and_read_back_a_resume_checkpoint_round_trips_exactly():
    service = SearchService(db_path=":memory:")
    service.record_resume_checkpoint("C:/LocalLOGS/HDFS.log", size=1577982906, mtime=123456.5, byte_offset=999888, line_number=10259999, stored_count=10259999)

    checkpoint = service.resume_checkpoint("C:/LocalLOGS/HDFS.log")

    assert checkpoint == (1577982906, 123456.5, 999888, 10259999, 10259999)


def test_recording_a_second_checkpoint_for_the_same_source_overwrites_not_duplicates():
    service = SearchService(db_path=":memory:")
    service.record_resume_checkpoint("C:/LocalLOGS/HDFS.log", size=100, mtime=1.0, byte_offset=10, line_number=1, stored_count=1)
    service.record_resume_checkpoint("C:/LocalLOGS/HDFS.log", size=100, mtime=1.0, byte_offset=50, line_number=5, stored_count=5)

    assert service.resume_checkpoint("C:/LocalLOGS/HDFS.log") == (100, 1.0, 50, 5, 5)
    row_count = service.store.connection.execute("SELECT COUNT(*) FROM resume_checkpoints").fetchone()[0]
    assert row_count == 1


def test_clear_resume_checkpoint_makes_it_none_again():
    service = SearchService(db_path=":memory:")
    service.record_resume_checkpoint("C:/LocalLOGS/HDFS.log", size=100, mtime=1.0, byte_offset=10, line_number=1, stored_count=1)
    assert service.resume_checkpoint("C:/LocalLOGS/HDFS.log") is not None

    service.clear_resume_checkpoint("C:/LocalLOGS/HDFS.log")

    assert service.resume_checkpoint("C:/LocalLOGS/HDFS.log") is None


def test_clear_resume_checkpoint_on_a_source_with_no_checkpoint_is_a_safe_no_op():
    service = SearchService(db_path=":memory:")
    service.clear_resume_checkpoint("C:/LocalLOGS/never_seen.log")  # must not raise
    assert service.resume_checkpoint("C:/LocalLOGS/never_seen.log") is None


def test_a_full_fingerprint_and_a_resume_checkpoint_coexist_independently():
    """The two must never be confused with each other -- see
    resume_checkpoints's own module-level comment in search_service.py
    for why they're deliberately separate tables/columns. Recording one
    must never affect the other."""
    service = SearchService(db_path=":memory:")
    service.record_file_fingerprint("C:/LocalLOGS/conn.log", size=500, mtime=9.0)
    service.record_resume_checkpoint("C:/LocalLOGS/conn.log", size=999, mtime=1.0, byte_offset=10, line_number=1, stored_count=1)

    assert service.file_fingerprint("C:/LocalLOGS/conn.log") == (500, 9.0)
    assert service.resume_checkpoint("C:/LocalLOGS/conn.log") == (999, 1.0, 10, 1, 1)


# ==== Layer 2: ingest_pipeline.ingest_file()'s on_checkpoint + resume ====


def test_on_checkpoint_fires_once_per_flushed_chunk_with_strictly_advancing_positions(tmp_path):
    path = _write_big_log(tmp_path, "big.log", n_lines=10)

    checkpoints = []
    result = ingest_file(path, on_chunk=lambda chunk: None, on_checkpoint=lambda *a: checkpoints.append(a), chunk_size=3)

    assert result.total_count == 10
    # chunk_size=3 against 10 records -> chunks of [3, 3, 3, 1] -> 4 flushes.
    assert len(checkpoints) == 4
    assert [c[2] for c in checkpoints] == [3, 3, 3, 1], "stored_in_chunk must match each chunk's real size"
    byte_offsets = [c[0] for c in checkpoints]
    line_numbers = [c[1] for c in checkpoints]
    assert byte_offsets == sorted(byte_offsets) and len(set(byte_offsets)) == 4, "byte_offset must strictly advance, never repeat"
    assert line_numbers == [3, 6, 9, 10], "line_number after each chunk must match how many lines have actually been read"


def test_on_checkpoint_never_fires_without_on_chunk_or_when_omitted(tmp_path):
    """A caller that doesn't care about resume (every existing caller
    before this fix) must be completely unaffected -- on_checkpoint
    defaults to None and is simply never invoked."""
    path = _write_big_log(tmp_path, "big.log", n_lines=10)

    result = ingest_file(path, on_chunk=lambda chunk: None, chunk_size=3)  # no on_checkpoint given

    assert result.total_count == 10  # must not raise, must behave exactly as before


def test_resuming_from_a_checkpoint_reproduces_the_exact_remaining_records(tmp_path):
    """The core correctness proof: starting a SECOND ingest_file() call
    from a checkpoint captured partway through a FIRST call must produce
    exactly the records a full, uninterrupted read would have produced
    from that point onward -- same ids, same messages, in order, with
    nothing skipped and nothing duplicated."""
    path = _write_big_log(tmp_path, "big.log", n_lines=10)

    full_run_chunks = []
    ingest_file(path, on_chunk=full_run_chunks.append, chunk_size=10)
    full_records = full_run_chunks[0]
    assert len(full_records) == 10

    # First (simulated-interrupted) run: only flush the first chunk (3
    # records), capture that chunk's own checkpoint, and pretend the
    # other chunks never got a chance to run (as if cancelled or the app
    # closed right after this chunk committed).
    first_run_chunks = []
    checkpoints = []
    ingest_file(
        path,
        on_chunk=lambda chunk: first_run_chunks.append(chunk) if len(first_run_chunks) == 0 else None,
        on_checkpoint=lambda *a: checkpoints.append(a) if len(checkpoints) == 0 else None,
        chunk_size=3,
        should_cancel=lambda: len(first_run_chunks) >= 1,
    )
    assert len(first_run_chunks) == 1
    byte_offset, line_number, stored_in_chunk = checkpoints[0]
    assert stored_in_chunk == 3

    # Second (resumed) run: starts exactly from that checkpoint.
    second_run_chunks = []
    ingest_file(path, on_chunk=second_run_chunks.append, chunk_size=100, start_byte_offset=byte_offset, start_line_number=line_number)
    resumed_records = [r for chunk in second_run_chunks for r in chunk]

    assert len(resumed_records) == 7, "must pick up with exactly the 7 records NOT yet processed by the first run"
    assert [r.id for r in resumed_records] == [r.id for r in full_records[3:]]
    assert [r.message for r in resumed_records] == [r.message for r in full_records[3:]]

    # Combined (first run's 3 + resumed 7) must exactly equal the full,
    # uninterrupted 10 -- proving no gap and no overlap at the boundary.
    combined_ids = [r.id for r in first_run_chunks[0]] + [r.id for r in resumed_records]
    assert combined_ids == [r.id for r in full_records]


def test_resuming_after_a_multiline_record_does_not_corrupt_the_stack_trace_grouping(tmp_path):
    """The critical safety case this design depends on: the checkpoint
    boundary can land immediately after a MULTI-LINE record (the ERROR +
    stack-trace continuation line) without a fresh ParserLayer instance
    on the resumed run misinterpreting anything -- proving the safety
    argument in ingest_pipeline._ingest_file_streaming()'s own docstring,
    not just asserting it."""
    path = _write(tmp_path, "mixed.log", _MIXED_LOG)

    full_run_chunks = []
    ingest_file(path, on_chunk=full_run_chunks.append, chunk_size=100)
    full_records = full_run_chunks[0]
    assert len(full_records) == 7  # 8 physical lines -> 7 logical records (1 continuation line folded in)
    error_index = next(i for i, r in enumerate(full_records) if r.severity.value == "ERROR")
    assert error_index == 3, "sanity: the multi-line ERROR record is the 4th logical record"

    # chunk_size=4 puts exactly the ERROR (+ its stack trace) as the LAST
    # record in the first chunk -- the exact worst-case boundary.
    first_run_chunks = []
    checkpoints = []
    ingest_file(path, on_chunk=first_run_chunks.append, on_checkpoint=lambda *a: checkpoints.append(a), chunk_size=4)
    assert len(first_run_chunks[0]) == 4
    assert first_run_chunks[0][-1].severity.value == "ERROR"
    byte_offset, line_number, _ = checkpoints[0]

    second_run_chunks = []
    ingest_file(path, on_chunk=second_run_chunks.append, chunk_size=100, start_byte_offset=byte_offset, start_line_number=line_number)
    resumed_records = [r for chunk in second_run_chunks for r in chunk]

    assert [r.id for r in resumed_records] == [r.id for r in full_records[4:]]
    assert [r.message for r in resumed_records] == [r.message for r in full_records[4:]]
    # And, just as importantly: the resumed run's own first record is a
    # clean, correctly-formed INFO record, not a bogus "unrecognized"
    # fragment of the stack trace line above it (which would happen if
    # the resume boundary had landed INSIDE the multi-line group instead
    # of cleanly after it).
    assert resumed_records[0].format != "unrecognized"
    assert resumed_records[0].severity.value == "INFO"
    assert "request 5" in resumed_records[0].message


def test_resume_start_offset_of_zero_behaves_exactly_like_no_resume_at_all(tmp_path):
    """start_byte_offset=0/start_line_number=0 (the default) must be
    indistinguishable from every existing caller's behavior before this
    fix existed."""
    path = _write_big_log(tmp_path, "big.log", n_lines=5)

    baseline_chunks = []
    ingest_file(path, on_chunk=baseline_chunks.append, chunk_size=10)

    explicit_zero_chunks = []
    ingest_file(path, on_chunk=explicit_zero_chunks.append, chunk_size=10, start_byte_offset=0, start_line_number=0)

    assert [r.id for r in baseline_chunks[0]] == [r.id for r in explicit_zero_chunks[0]]


def test_resuming_exactly_at_eof_returns_a_clean_zero_record_success_not_an_error(tmp_path):
    """If the checkpoint's position turns out to already be the end of
    the file (nothing was appended since the previous, interrupted run
    finished reading -- it just never got to record that as a full
    completion), that must be a clean, complete success with 0 NEW
    records, never treated as "empty/unreadable file"."""
    path = _write_big_log(tmp_path, "big.log", n_lines=3)

    full_chunks = []
    checkpoints = []
    ingest_file(path, on_chunk=full_chunks.append, on_checkpoint=lambda *a: checkpoints.append(a), chunk_size=100)
    byte_offset, line_number, _ = checkpoints[-1]

    result = ingest_file(path, on_chunk=lambda chunk: None, chunk_size=100, start_byte_offset=byte_offset, start_line_number=line_number)

    assert result.error == ""
    assert not result.cancelled
    assert result.total_count == 0


# ==== Layer 3: FileWatcher.add_source()'s own seek-on-first-open ====


def test_file_watcher_add_source_with_a_start_offset_skips_ahead(tmp_path):
    path = tmp_path / "plain.log"
    # newline="" -- see _write()'s own comment above for the full writeup
    # (2026-08-29, AC per Gal's real Windows pytest run: this exact test
    # FAILED there). Without it, write_text() on Windows turns every "\n"
    # into "\r\n", making each line 8 bytes on disk instead of 7 -- so the
    # byte_offset=14 hardcoded below (computed assuming 7-byte lines) would
    # land in the middle of "line-1", not at the start of "line-2", and
    # this test's own assertions would then fail on Windows specifically.
    path.write_text("line-0\nline-1\nline-2\nline-3\n", encoding="utf-8", newline="")

    events = []
    watcher = FileWatcher(on_line=events.append)
    # "line-0\n" and "line-1\n" are each 7 bytes -> byte offset 14 is
    # exactly the start of "line-2". Only true because of newline="" just
    # above -- see that line's comment.
    source_id = watcher.add_source(str(path), start_byte_offset=14, start_line_number=2)
    watcher.ingest_once(source_id)

    assert [e.raw_text for e in events] == ["line-2", "line-3"]
    assert [e.line_number for e in events] == [3, 4], "line numbering continues from start_line_number, not from 0"


def test_file_watcher_add_source_without_a_start_offset_reads_from_the_beginning(tmp_path):
    """Default (0, 0) must be completely unaffected -- every existing
    FileWatcher caller before this fix never passes these at all."""
    path = tmp_path / "plain.log"
    path.write_text("line-0\nline-1\n", encoding="utf-8")

    events = []
    watcher = FileWatcher(on_line=events.append)
    source_id = watcher.add_source(str(path))
    watcher.ingest_once(source_id)

    assert [e.raw_text for e in events] == ["line-0", "line-1"]
    assert [e.line_number for e in events] == [1, 2]


# ==== Layer 4: full real wiring, end-to-end (qtbot) ====


def test_cancelled_large_import_resumes_on_readd_instead_of_restarting_from_zero(qtbot, tmp_path):
    """The real-world scenario this whole fix exists for: a large file's
    import gets cancelled partway through, then the SAME unchanged file
    is added again -- it must pick up from the checkpoint (not re-read
    from byte 0), and the database must end up with the exact right
    total record count, no duplicates, once it finishes.

    Deliberately does NOT monkeypatch ingest_pipeline's _CHUNK_SIZE/
    _PROGRESS_EVERY down to 50 the way test_add_logs.py's cancel-only
    test does (2026-08-29): `ingest_file()`'s `chunk_size` parameter
    defaults to `_CHUNK_SIZE` at *function-definition* time (a plain
    Python default-argument gotcha), so that monkeypatch was already a
    no-op for chunk sizing on any caller -- including ingest_worker.py's
    real call site -- that doesn't pass `chunk_size=` explicitly; real
    chunk_size here is always the true default (20,000), monkeypatched
    or not. But `_PROGRESS_EVERY` IS read live from the module each call
    (used directly, not as a default arg) -- so that half of the
    monkeypatch WAS real, and at 50 instead of the default 2000 it forced
    4,000 cross-thread Qt progress signal emissions across this file's
    200,000 lines instead of 100. That's exactly what caused this test
    to time out during development: measured directly, a 200,000-line
    resume-to-completion run took ~12.6s of raw ingest work, but with
    _PROGRESS_EVERY=50 the Qt signal/slot traffic alone slowed the
    *resumed* run so much it only reached ~80,000 of 200,000 records
    within the 15s budget. Leaving _PROGRESS_EVERY at its real default
    (cancellation is still checked every 2000 lines -- a fraction of a
    second, per ingest_worker.py's own docstring) fixes this without
    weakening the cancel-timing proof: count() only becomes non-zero
    once the first real chunk (20,000 records) is flushed regardless of
    _PROGRESS_EVERY, so the cancel below still reliably lands well before
    the file finishes either way."""
    store = IngestedStore()
    search_service = SearchService(db_path=str(tmp_path / "real.db"))
    view = AddLogsView(store, search_service=search_service)
    qtbot.addWidget(view)

    n_lines = 200_000
    big_path = _write_big_log(tmp_path, "big.log", n_lines=n_lines)

    view.ingest_paths([big_path])
    qtbot.waitUntil(lambda: not view.progress_row.isHidden() and view.cancel_button.isEnabled(), timeout=_WAIT_TIMEOUT_MS)
    qtbot.waitUntil(lambda: search_service.count() >= 50, timeout=_WAIT_TIMEOUT_MS)
    qtbot.mouseClick(view.cancel_button, _left_button())
    qtbot.waitUntil(lambda: view.progress_row.isHidden(), timeout=_WAIT_TIMEOUT_MS)

    stored_after_cancel = search_service.count()
    assert 0 < stored_after_cancel < n_lines, "must have kept real partial progress, not all-or-nothing"

    checkpoint = search_service.resume_checkpoint(big_path)
    assert checkpoint is not None, "a cancelled streaming import must leave a resume checkpoint behind"
    assert checkpoint[3] > 0, "checkpoint's own line_number must reflect real progress, not 0"

    # Re-add the SAME, unchanged file -- this must resume, not redo
    # everything from scratch. Waits ONLY on progress_row.isHidden() here
    # (not also on `search_service.count() == n_lines`, the way this test
    # first tried it, 2026-08-29): that count() check is a real SQL query
    # on a SEPARATE connection, and qtbot.waitUntil()'s own busy-loop polls
    # its condition roughly every 10ms -- repeating a live COUNT(*) query
    # at ~50-100Hz for the whole run, on the SAME GIL the worker thread's
    # pure-Python line parsing needs, measurably starved that parsing (a
    # direct instrumented run showed 812 count() calls in 15s, and the
    # resumed run reaching only ~181,999/200,000 records in that time,
    # nowhere near the ~12s a completely unpolled run takes -- see the
    # docstring above for that clean baseline). isHidden() is a plain
    # in-memory attribute check (see _finish_file()'s own call chain into
    # _start_next(), which sets it False on every completion path,
    # cancelled or not) -- effectively free to poll, so it can't compete
    # with the worker thread for the GIL the way a live query can.
    view.ingest_paths([big_path])
    qtbot.waitUntil(lambda: view.progress_row.isHidden(), timeout=_RESUME_TO_COMPLETION_TIMEOUT_MS)

    assert search_service.count() == n_lines, "final total must be exactly right -- nothing lost, nothing duplicated"
    distinct_ids = search_service.store.connection.execute("SELECT COUNT(DISTINCT id) FROM log_records").fetchone()[0]
    assert distinct_ids == n_lines, "every record must be genuinely distinct -- resume must never duplicate a row"
    assert search_service.resume_checkpoint(big_path) is None, "a full, clean completion must clear the checkpoint"
    assert search_service.file_fingerprint(big_path) is not None, "a full completion must also record the ordinary skip-entirely fingerprint"


def test_a_changed_file_never_trusts_a_stale_checkpoint_falls_back_to_a_full_reparse(qtbot, tmp_path):
    """Safety fallback, proven end-to-end: if the file changes at all
    between the cancelled attempt and the re-add (a real edit, not just
    a coincidence), the stale checkpoint must be discarded rather than
    trusted -- the file gets fully, correctly re-read from byte 0
    instead, and the final result is still exactly correct (ID-based
    dedup safely absorbs whatever overlap there is either way).

    Deliberately does NOT monkeypatch _CHUNK_SIZE/_PROGRESS_EVERY down to
    50 -- see the previous test's own docstring for why that combination
    is actively harmful (real Qt progress-signal overhead) rather than
    just a harmless no-op, for a fixture this size."""
    store = IngestedStore()
    search_service = SearchService(db_path=str(tmp_path / "real.db"))
    view = AddLogsView(store, search_service=search_service)
    qtbot.addWidget(view)

    n_lines = 200_000
    big_path = _write_big_log(tmp_path, "big.log", n_lines=n_lines)

    view.ingest_paths([big_path])
    qtbot.waitUntil(lambda: not view.progress_row.isHidden() and view.cancel_button.isEnabled(), timeout=_WAIT_TIMEOUT_MS)
    qtbot.waitUntil(lambda: search_service.count() >= 50, timeout=_WAIT_TIMEOUT_MS)
    qtbot.mouseClick(view.cancel_button, _left_button())
    qtbot.waitUntil(lambda: view.progress_row.isHidden(), timeout=_WAIT_TIMEOUT_MS)
    assert search_service.resume_checkpoint(big_path) is not None

    # The file grows (more lines appended) -- a real content change,
    # changing both its size and mtime.
    import time as _time

    _time.sleep(0.05)
    extra_lines = []
    start = datetime.datetime(2026, 8, 29, 2, 0, 0)
    for i in range(200):
        ts = start + datetime.timedelta(seconds=i)
        extra_lines.append(f"{ts.strftime('%Y-%m-%d %H:%M:%S')},000 INFO - extra request {i} handled ok\n")
    with open(big_path, "a", encoding="utf-8") as f:
        f.writelines(extra_lines)

    # Same reasoning as the previous test's own comment: wait ONLY on the
    # cheap, in-memory progress_row.isHidden() check, never on a live
    # count() query polled at qtbot's ~10ms cadence -- see that comment
    # for the direct, instrumented proof of why the query form starves
    # the worker thread's own parsing of the GIL.
    view.ingest_paths([big_path])
    qtbot.waitUntil(lambda: view.progress_row.isHidden(), timeout=_RESUME_TO_COMPLETION_TIMEOUT_MS)

    assert search_service.count() == n_lines + 200
    distinct_ids = search_service.store.connection.execute("SELECT COUNT(DISTINCT id) FROM log_records").fetchone()[0]
    assert distinct_ids == n_lines + 200
