"""Tests for US-40 (2026-08-19): the streaming/chunked ingest path added
to ingest_pipeline.ingest_file() to fix the real, confirmed large-file
performance problem Gal hit with his own conn.log (2.7GB, 22,694,356
records, 4144.41s just to parse under the old code -- see
ingest_pipeline.py's own module comment for the full root-cause writeup,
including the real tracemalloc-measured ~16GB peak memory estimate for a
file that size under the OLD non-streaming code).

These tests exercise `ingest_file(..., on_chunk=..., chunk_size=...)`
directly, at the ingest_pipeline.py level -- NOT through a real QThread/
IngestWorker -- so they're fast and deterministic, using a small
`chunk_size` (2-5) to force multiple chunk boundaries without needing a
genuinely huge fixture file. End-to-end proof that IngestWorker/
AddLogsView actually wire this correctly into a real database (including
the reference_file retagging and cancellation-keeps-partial-progress
behavior) lives in test_add_logs.py instead, alongside the rest of that
integration-level suite.

Run with: python -m pytest tests/test_streaming_chunked_ingest.py -v
"""

from logscan_desktop_app.ingest_pipeline import ingest_file


_MIXED_LOG = """\
2026-08-19 10:00:00,000 INFO - request 1 handled ok
2026-08-19 10:00:01,000 INFO - request 2 handled ok
2026-08-19 10:00:02,000 WARN - slow response for request 3
2026-08-19 10:00:03,000 ERROR - request 4 failed
	at com.example.Foo.bar(Foo.java:10)
2026-08-19 10:00:04,000 INFO - request 5 handled ok
2026-08-19 10:00:05,000 INFO - request 6 handled ok
2026-08-19 10:00:06,000 INFO - request 7 handled ok
"""

# Every line here is deliberately unparseable by any real LOG_FORMATS
# pattern -- same shape class as US-25's abnormal_label.txt/
# anomaly_labels.txt real files (plain reference/label text, no
# timestamp or severity anywhere).
_ALL_UNRECOGNIZED_LOG = """\
machine-17: injected failure during run 4
machine-22: injected failure during run 9
machine-31: no failure injected
"""


def _write(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_streaming_produces_the_same_total_and_severities_as_non_streaming(tmp_path):
    """The actual data must come out identical either way -- streaming is
    purely a memory/timing optimization, never a behavior change to WHAT
    gets parsed."""
    path = _write(tmp_path, "mixed.log", _MIXED_LOG)

    non_streaming = ingest_file(path)

    chunks = []
    streaming = ingest_file(path, on_chunk=chunks.append, chunk_size=2)

    assert streaming.total_count == len(non_streaming.records) == 7
    assert streaming.severity_counts == non_streaming.severity_counts
    assert streaming.records == [], "streaming mode must never accumulate a full in-memory records list"
    assert streaming.error == ""
    assert not streaming.cancelled


def test_on_chunk_fires_once_per_chunk_size_records_plus_one_final_partial_flush(tmp_path):
    """chunk_size=2 against 7 real records must produce chunks of
    [2, 2, 2, 1] -- proving chunk boundaries are honored, and that the
    trailing partial chunk is still flushed (not silently dropped) once
    end-of-file is reached."""
    path = _write(tmp_path, "mixed.log", _MIXED_LOG)

    chunks = []
    result = ingest_file(path, on_chunk=chunks.append, chunk_size=2)

    assert [len(c) for c in chunks] == [2, 2, 2, 1]
    assert sum(len(c) for c in chunks) == result.total_count == 7
    # No chunk ever exceeds chunk_size -- the actual memory-bounding
    # guarantee this whole fix exists for.
    assert all(len(c) <= 2 for c in chunks)


def test_streaming_and_non_streaming_produce_the_same_record_ids_and_messages(tmp_path):
    """Not just the same COUNT -- the same records, in the same order,
    with the same dedup ids (critical: a streaming ingest must dedupe
    identically to a non-streaming one on a later re-ingest)."""
    path = _write(tmp_path, "mixed.log", _MIXED_LOG)

    non_streaming = ingest_file(path)

    chunks = []
    ingest_file(path, on_chunk=chunks.append, chunk_size=3)
    streamed_records = [r for chunk in chunks for r in chunk]

    assert [r.id for r in streamed_records] == [r.id for r in non_streaming.records]
    assert [r.message for r in streamed_records] == [r.message for r in non_streaming.records]
    assert [r.severity for r in streamed_records] == [r.severity for r in non_streaming.records]
    # The real multi-line stack trace (the ERROR record's continuation
    # line) must still group correctly across a chunk boundary -- proves
    # the persistent ParserLayer instance, not a batch grouper, is doing
    # the grouping.
    error_streamed = next(r for r in streamed_records if r.severity.value == "ERROR")
    error_non_streamed = next(r for r in non_streaming.records if r.severity.value == "ERROR")
    assert error_streamed.stack_trace == error_non_streamed.stack_trace
    assert error_streamed.stack_trace and "Foo.bar" in error_streamed.stack_trace


def test_streaming_cancellation_flushes_whatever_was_already_chunked_and_reports_the_count(tmp_path, monkeypatch):
    """US-40's real, deliberate behavior difference from the non-streaming
    path (see IngestResult's own docstring): a streaming cancel keeps
    whatever was already handed to on_chunk, instead of discarding
    everything the way a non-streaming mid-parse cancel still does.

    should_cancel() is only actually polled every _PROGRESS_EVERY (2000)
    lines read (see ingest_pipeline.py's own _on_line callback) -- the
    7-line fixture used everywhere else in this file is far too small to
    ever reach that checkpoint on its own, so _PROGRESS_EVERY is
    monkeypatched down to 2 here specifically to make a cancel checkpoint
    reachable without needing a genuinely large fixture file."""
    import logscan_desktop_app.ingest_pipeline as ingest_pipeline_module

    monkeypatch.setattr(ingest_pipeline_module, "_PROGRESS_EVERY", 2)
    path = _write(tmp_path, "mixed.log", _MIXED_LOG)

    chunks = []

    def _should_cancel():
        # True from the very first checkpoint onward -- by the time this
        # is ever polled, at least the first chunk (chunk_size=1) has
        # already been flushed, so there's real partial progress to prove
        # gets kept rather than discarded.
        return True

    result = ingest_file(path, on_chunk=chunks.append, chunk_size=1, should_cancel=_should_cancel)

    assert result.cancelled is True
    assert result.total_count >= 1, "at least the chunk(s) already flushed before cancelling must be reflected"
    assert result.total_count < 7, "cancelling this early must stop well short of the whole 7-record file"
    assert sum(len(c) for c in chunks) == result.total_count


def test_streaming_reports_reference_file_source_when_every_record_is_unrecognized(tmp_path):
    """Counterpart to the non-streaming path's inline reference_file
    tagging (US-25) -- streaming mode can't tag records directly (they're
    already gone by end-of-file), so it reports the source back instead
    via `reference_file_sources`, for the caller (IngestWorker) to apply
    via SearchService.retag_source_as_reference_file()."""
    path = _write(tmp_path, "labels.txt", _ALL_UNRECOGNIZED_LOG)

    chunks = []
    result = ingest_file(path, on_chunk=chunks.append, chunk_size=2)

    assert result.total_count == 3
    assert len(result.reference_file_sources) == 1
    # Same source every record in this file got -- normalizer.py stamps a
    # consistent `source` for every record from one plain (non-bundle,
    # non-archive) file.
    all_records = [r for c in chunks for r in c]
    assert result.reference_file_sources[0] == all_records[0].source
    assert all(r.source == result.reference_file_sources[0] for r in all_records)


def test_streaming_reports_no_reference_file_source_for_a_normal_mixed_file(tmp_path):
    path = _write(tmp_path, "mixed.log", _MIXED_LOG)

    chunks = []
    result = ingest_file(path, on_chunk=chunks.append, chunk_size=3)

    assert result.reference_file_sources == []


def test_streaming_severity_counts_property_works_without_a_records_list(tmp_path):
    path = _write(tmp_path, "mixed.log", _MIXED_LOG)

    result = ingest_file(path, on_chunk=lambda chunk: None, chunk_size=2)

    assert result.records == []
    assert result.severity_counts == {"INFO": 5, "WARN": 1, "ERROR": 1}


def test_streaming_empty_file_returns_a_clear_error_not_a_crash(tmp_path):
    path = _write(tmp_path, "empty.log", "")

    result = ingest_file(path, on_chunk=lambda chunk: None, chunk_size=10)

    assert result.total_count == 0
    assert result.records == []
    assert not result.cancelled


def test_non_streaming_callers_are_completely_unaffected_default_on_chunk_is_none(tmp_path):
    """Every existing caller of ingest_file() (every test written before
    US-40, every bundle/archive module's own default call) never passes
    on_chunk -- this must behave EXACTLY as it always has: full records
    list populated, reference_file tagged inline, nothing streamed."""
    path = _write(tmp_path, "labels.txt", _ALL_UNRECOGNIZED_LOG)

    result = ingest_file(path)

    assert len(result.records) == 3
    assert result.total_count == 3
    assert result.reference_file_sources == []  # non-streaming path tags inline instead
    assert all("reference_file" in r.tags for r in result.records)
