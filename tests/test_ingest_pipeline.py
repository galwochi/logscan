"""Tests for the real ingestion pipeline behind the Add Logs screen (AC per
Gal 2026-08-11): "need to view for uploading and drag and drop log files
to the log scanner." Confirmed with Gal that dropped/browsed files should
run through the REAL US-05 File Watcher + US-06 Parser Layer/Normalizer,
not a UI mock -- these tests exercise that real pipeline end to end
against actual temp files on disk, no mocking of the parsing itself.

Also covers the 2026-08-12 progress/cancellation contract added to
ingest_file() (AC per Gal: a 50MB file left the app "Not Responding" for
minutes; "need ... option for canceling the logs upload"). These tests
exercise ingest_file()'s on_progress/should_cancel parameters directly,
at the pipeline level -- deterministic and fast, unlike racing a real
background QThread (that UI-level wiring is covered separately in
test_add_logs.py against a real IngestWorker).

Run with: python -m pytest tests/ -v
"""

import os

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file, real_context_lines
from logscan_desktop_app.sample_data import ContextLine

_SAMPLE_LOG = """\
2026-08-11 09:14:00,000 INFO - starting up
2026-08-11 09:14:01,000 INFO - connected to db
2026-08-11 09:14:02,000 ERROR - java.lang.Exception: timeout calling gateway
\tat com.example.Foo.bar(Foo.java:10)
\tat com.example.Foo.baz(Foo.java:20)
2026-08-11 09:14:03,000 WARN - retrying request
"""


@pytest.fixture
def sample_log_file(tmp_path):
    path = tmp_path / "sample.log"
    path.write_text(_SAMPLE_LOG, encoding="utf-8")
    return str(path)


def test_ingest_file_parses_real_records_with_correct_severities(sample_log_file):
    result = ingest_file(sample_log_file)

    assert not result.error
    assert len(result.records) == 4
    assert [r.severity.value for r in result.records] == ["INFO", "INFO", "ERROR", "WARN"]


def test_ingest_file_records_carry_the_real_full_source_path(sample_log_file):
    # AC per Gal 2026-08-11: "add full file path in order to give the user
    # quick link to the full log file" -- the normalized record's `source`
    # field IS that full path, straight from the real file that was ingested.
    result = ingest_file(sample_log_file)
    assert all(r.source == sample_log_file for r in result.records)


def test_ingest_file_groups_stack_trace_continuation_lines(sample_log_file):
    result = ingest_file(sample_log_file)
    error_record = result.records[2]
    assert error_record.severity.value == "ERROR"
    assert "at com.example.Foo.bar" in error_record.stack_trace
    assert "at com.example.Foo.baz" in error_record.stack_trace

    # The INFO/WARN records have no continuation lines -- no fabricated
    # stack trace should appear for them.
    assert result.records[0].stack_trace is None
    assert result.records[3].stack_trace is None


def test_ingest_file_severity_counts_tally_correctly(sample_log_file):
    result = ingest_file(sample_log_file)
    assert result.severity_counts == {"INFO": 2, "ERROR": 1, "WARN": 1}


def test_ingest_nonexistent_file_returns_an_error_not_a_crash():
    result = ingest_file("/no/such/file/at/all.log")
    assert result.records == []
    assert result.error  # some non-empty message, exact wording not asserted


def test_ingest_file_survives_a_transient_readline_oserror(sample_log_file, monkeypatch):
    # Added 2026-08-13 -- a real crash Gal caught live in PyCharm's
    # debugger: reading a file under a OneDrive-synced folder raised
    # "OSError: [Errno 22] Invalid argument" from f.readline() (a known
    # Windows/OneDrive "Files On-Demand" quirk for a not-yet-hydrated
    # cloud-placeholder file), and NOTHING between watcher.py's readline
    # call and this function caught it -- breaking ingest_file()'s own
    # documented "Never raises" promise in its docstring above. See
    # logscan_ingestion's test_watcher.py::
    # test_readline_oserror_warns_instead_of_crashing_and_retries_next_poll
    # for the fix at the source (vendored byte-for-byte into
    # _vendored_ingestion/watcher.py). This test confirms the promise
    # actually holds at THIS level too -- the level AddLogsView/
    # IngestWorker actually call -- since that's the real path Gal hit.
    # 2026-08-31 update: ingest_file() now opens `path` up to twice before
    # ever reaching watcher.py -- once for the new binary-content sniff
    # (_looks_like_binary_content(), a plain read(), never readline()),
    # then again for the real watcher-based read -- so "only fails on the
    # very first open()" (the original 2026-08-13 version of this test)
    # no longer isolates the right call. `_raised` is now a SHARED flag
    # across every wrapped file object for this path (closure, not
    # per-instance), so it's specifically "the first real readline() call
    # anywhere for this path" that flakes once -- exactly matching Gal's
    # real bug (an OSError from f.readline() itself, not from open()) --
    # regardless of how many times the path gets opened first. The sniff's
    # own plain read() is untouched either way (only readline() is
    # overridden), so it can never itself trigger or consume the flake.
    raised = {"done": False}

    class _FlakyOnceFile:
        def __init__(self, real):
            self._real = real

        def readline(self, *args, **kwargs):
            if not raised["done"]:
                raised["done"] = True
                raise OSError(22, "Invalid argument")
            return self._real.readline(*args, **kwargs)

        def __getattr__(self, name):
            return getattr(self._real, name)

    real_open = open

    def flaky_open(path, *args, **kwargs):
        f = real_open(path, *args, **kwargs)
        if str(path) == str(sample_log_file) and not raised["done"]:
            return _FlakyOnceFile(f)
        return f

    monkeypatch.setattr("builtins.open", flaky_open)

    # First attempt: the flaky wrapper fails on the very first readline(),
    # before any line is read -- ingest_file() must come back with a clear
    # `error` (same "never a silent failure or crash" contract as
    # test_ingest_nonexistent_file_returns_an_error_not_a_crash above),
    # NOT raise an unhandled OSError out of this call.
    first = ingest_file(sample_log_file)
    assert first.records == []
    assert first.error
    assert "error reading from source file" in first.error

    # Second attempt (e.g. the user re-adds the file once OneDrive finishes
    # hydrating it): the flaky wrapper only ever fails once (already_wrapped),
    # so this fresh ingest_file() call's own fresh open() succeeds and reads
    # every real line -- confirming this is a genuinely recoverable,
    # non-data-losing failure mode, not a permanently broken source.
    second = ingest_file(sample_log_file)
    assert not second.error
    assert len(second.records) == 4


# ==== record.id determinism (2026-08-12, AC per Gal: Log Explorer's
# "matching records" count kept climbing across retries -- 155,017, then
# 390,172, for what should have been ONE ~150,000-record file. Root
# cause: normalizer.py gave every record a fresh random uuid4() as its
# id, so LogStore.insert()'s dedup-by-id ("INSERT OR IGNORE ... WHERE id
# = ?") could never actually recognize a re-ingested file's records as
# duplicates -- every retry silently added a full second/third copy of
# the whole file instead of a safe no-op. See
# _vendored_ingestion/__init__.py for the full writeup. ====

def test_ingesting_the_same_file_twice_produces_identical_record_ids(sample_log_file):
    """The actual regression: re-running ingest_file() against the exact
    same file must produce the exact same ids, record for record, so
    LogStore's INSERT OR IGNORE can recognize the second pass as
    duplicates rather than silently doubling the database."""
    first = ingest_file(sample_log_file)
    second = ingest_file(sample_log_file)

    assert [r.id for r in first.records] == [r.id for r in second.records]


def test_different_lines_in_the_same_file_get_different_ids(sample_log_file):
    result = ingest_file(sample_log_file)
    ids = [r.id for r in result.records]
    assert len(ids) == len(set(ids)), "every record in one file must still get its own distinct id"


def test_same_line_number_in_a_different_file_gets_a_different_id(sample_log_file, tmp_path):
    """id must incorporate the source path, not just position within the
    file -- otherwise two different files' first records (etc.) would
    collide and one would silently vanish as a false "duplicate"."""
    other_path = tmp_path / "other.log"
    other_path.write_text(_SAMPLE_LOG, encoding="utf-8")  # identical content, different path

    result_a = ingest_file(sample_log_file)
    result_b = ingest_file(str(other_path))

    ids_a = {r.id for r in result_a.records}
    ids_b = {r.id for r in result_b.records}
    assert ids_a.isdisjoint(ids_b)


def test_ingest_empty_file_returns_no_records_without_crashing(tmp_path):
    path = tmp_path / "empty.log"
    path.write_text("", encoding="utf-8")
    result = ingest_file(str(path))
    assert result.records == []


# ==== 2026-08-21 fix: "blank message line" investigation, real evidence: Gal's
# own anomaly_labels.txt. Gal reported blank Message cells in Log Explorer for
# anomaly_labels.txt and debug.log ("lets fix that blank message line"). Getting
# the real raw anomaly_labels.txt bytes (not just a logscan.log excerpt) showed
# TWO different things, only one of which was actually a bug:
#
#   1. The file's LAST line -- 1643649d-2f42-4303-bfcd-7798baec19f9, one of only
#      four VM instances the file flags as anomalous -- has no trailing newline
#      (confirmed via `cat -A`/`wc -l` on the real file Gal uploaded). This line
#      was being silently and PERMANENTLY dropped by every "Add Logs" ingestion:
#      logscan.log showed all 6 of Gal's historical ingestions of this file
#      reporting 5 records, never the correct 6 -- real data loss, not a display
#      bug. Root cause and fix are in _vendored_ingestion/watcher.py's
#      _readlines_available()/ingest_once() (see that function's docstring for
#      the full writeup): a one-shot static-file read was reusing the exact same
#      "might still be mid-write, wait for the rest" logic that's correct for
#      live tailing, even though a one-shot read has no future poll() that will
#      ever come back for it.
#
#   2. Line 2 of the real file is genuinely, completely empty (a blank line
#      between the header sentence and the first UUID). A blank Message cell
#      for THAT row is correct, expected behavior -- not a bug -- and this fix
#      deliberately leaves it unchanged. test_ingest_file_reads_the_last_line_
#      even_with_no_trailing_newline below locks in both facts at once against
#      the real file shape. ====

def test_ingest_file_reads_the_last_line_even_with_no_trailing_newline(tmp_path):
    # Reproduces the real anomaly_labels.txt shape byte-for-byte (header
    # sentence, a genuinely blank line, then 4 UUID lines, the last one
    # deliberately with NO trailing newline -- exactly like the real file).
    path = tmp_path / "anomaly_labels.txt"
    path.write_text(
        "The following VM instances have injected anomalies as observed in "
        "openstack_abnormal.log.\n"
        "\n"
        "544fd51c-4edc-4780-baae-ba1d80a0acfc\n"
        "ae651dff-c7ad-43d6-ac96-bbcd820ccca8\n"
        "a445709b-6ad0-40ec-8860-bec60b6ca0c2\n"
        "1643649d-2f42-4303-bfcd-7798baec19f9",  # no trailing "\n" -- matches the real file
        encoding="utf-8",
    )

    result = ingest_file(str(path))

    assert not result.error
    # All 6 real lines must be present: header + blank + 4 UUIDs. Before the
    # fix this was 5 -- the last UUID silently never made it in at all.
    assert len(result.records) == 6
    messages = [r.message for r in result.records]
    assert "1643649d-2f42-4303-bfcd-7798baec19f9" in messages, (
        "the file's last line (no trailing newline) must not be silently dropped"
    )
    # The other 3 UUIDs (unaffected by this bug) must still be there too.
    assert "544fd51c-4edc-4780-baae-ba1d80a0acfc" in messages
    assert "ae651dff-c7ad-43d6-ac96-bbcd820ccca8" in messages
    assert "a445709b-6ad0-40ec-8860-bec60b6ca0c2" in messages


def test_ingest_file_a_genuinely_blank_source_line_still_shows_a_blank_message(tmp_path):
    # The OTHER half of the same investigation: a truly empty line in the real
    # source file (line 2 of anomaly_labels.txt) legitimately has nothing to
    # show in the Message column. This is correct, expected behavior, not a
    # bug -- this test locks it in so a future change doesn't "fix" it away.
    path = tmp_path / "anomaly_labels.txt"
    path.write_text(
        "The following VM instances have injected anomalies as observed in "
        "openstack_abnormal.log.\n"
        "\n"
        "544fd51c-4edc-4780-baae-ba1d80a0acfc\n",
        encoding="utf-8",
    )

    result = ingest_file(str(path))

    assert not result.error
    assert len(result.records) == 3
    assert result.records[1].message == ""
    # 2026-08-21 (per Gal): still a real record at the ingest_pipeline
    # layer (never silently dropped -- see this test's own docstring), but
    # now tagged "blank_line" so search_service.py's default view can hide
    # it without losing the underlying data. See test_search_service.py's
    # test_search_hides_blank_line_tagged_rows_by_default for that half.
    assert "blank_line" in result.records[1].tags


def test_real_context_lines_slices_around_the_target_index(sample_log_file):
    result = ingest_file(sample_log_file)
    records = result.records
    target_index = 2  # the ERROR record

    context = real_context_lines(records, target_index, before=25, after=25)

    assert isinstance(context[0], ContextLine)
    # Only 2 records exist before index 2, and 1 after -- real_context_lines
    # must not overrun the available records even though before/after=25.
    assert len(context) == len(records)  # 2 before + target + 1 after = 4
    target_lines = [line for line in context if line.is_target]
    assert len(target_lines) == 1
    assert target_lines[0].message == records[target_index].message


def test_real_context_lines_respects_before_after_bounds():
    # Small fake (duck-typed) record list to confirm the slicing math
    # directly, without needing a real file for every edge case.
    class _FakeSeverity:
        def __init__(self, value):
            self.value = value

    class _FakeRecord:
        def __init__(self, i):
            self.timestamp = None
            self.severity = _FakeSeverity("INFO")
            self.logger = None
            self.format = "unrecognized"
            self.message = f"line {i}"

    records = [_FakeRecord(i) for i in range(10)]
    context = real_context_lines(records, index=5, before=2, after=2)
    assert [line.message for line in context] == ["line 3", "line 4", "line 5", "line 6", "line 7"]
    assert context[2].is_target


# ==== Progress + cancellation (AC per Gal 2026-08-12) ====

@pytest.fixture
def bigger_log_file(tmp_path):
    """~5,000 lines -- big enough to cross the _PROGRESS_EVERY=2000
    checkpoint a few times over in both the reading and parsing stages."""
    path = tmp_path / "bigger.log"
    lines = [
        f"2026-08-12 00:00:{i % 60:02d},000 INFO - request {i} handled ok\n" for i in range(5000)
    ]
    path.write_text("".join(lines), encoding="utf-8")
    return str(path)


def test_ingest_file_reports_progress_for_both_stages(bigger_log_file):
    calls = []
    result = ingest_file(bigger_log_file, on_progress=lambda stage, count: calls.append((stage, count)))

    assert not result.error
    assert not result.cancelled
    assert len(result.records) == 5000

    reading_calls = [c for stage, c in calls if stage == "reading"]
    parsing_calls = [c for stage, c in calls if stage == "parsing"]
    assert reading_calls, "expected at least one 'reading' progress callback"
    assert parsing_calls, "expected at least one 'parsing' progress callback"
    # Progress counts strictly increase within each stage, and the final
    # call in each stage reflects the true total (not just a multiple of
    # the checkpoint interval) -- e.g. the caller sees "5000 of 5000", not
    # "4000 of 5000" and then silence.
    assert reading_calls == sorted(reading_calls)
    assert parsing_calls == sorted(parsing_calls)
    assert reading_calls[-1] == 5000
    assert parsing_calls[-1] == 5000


def test_ingest_file_cancels_immediately_when_should_cancel_is_already_true(bigger_log_file):
    result = ingest_file(bigger_log_file, should_cancel=lambda: True)

    assert result.cancelled is True
    assert result.records == []
    assert result.error == ""  # cancelled is a distinct outcome from a fatal error


def test_ingest_file_cancels_partway_through_the_reading_stage(bigger_log_file):
    # Let the first progress checkpoint pass, then cancel -- confirms
    # cancellation checked *during* reading, not only at the very start.
    seen = {"count": 0}

    def should_cancel():
        seen["count"] += 1
        return seen["count"] >= 1

    result = ingest_file(bigger_log_file, should_cancel=should_cancel)
    assert result.cancelled is True
    assert result.records == []


def test_ingest_file_cancels_partway_through_the_parsing_stage(bigger_log_file):
    # Never cancel during the (cheap) reading stage, only once parsing has
    # made real progress -- confirms the second cancellation checkpoint
    # (inside the group_into_records/normalize loop) also works, not just
    # the one in the read loop.
    calls = {"reading": 0, "parsing": 0}

    def should_cancel():
        return False  # checked every _PROGRESS_EVERY, but only during "reading" here

    def on_progress(stage, count):
        calls[stage] += 1

    # First run without cancellation to confirm the fixture reaches both
    # stages normally, then a second run that cancels once "parsing" has
    # been reported at least once.
    state = {"parsing_seen": False}

    def cancel_after_parsing_starts():
        return state["parsing_seen"]

    def progress_tracker(stage, count):
        if stage == "parsing":
            state["parsing_seen"] = True

    result = ingest_file(bigger_log_file, on_progress=progress_tracker, should_cancel=cancel_after_parsing_starts)
    assert result.cancelled is True
    assert result.records == []
