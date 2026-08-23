"""Regression tests for the 2026-08-12 fix to LogStore.insert_many()
(Gal: "UI got stuck again when adding log of 51Mb please check it and
fix").

Root cause: insert_many() called insert() once per record, and insert()
commits after every single row -- for a real 51MB/~150,000-record file,
that was ~150,000 synchronous disk-flushing commits run synchronously on
the Qt UI thread (see search_service.SearchService.add_records() and
views/add_logs_view.py's _store_records_with_progress()), which is what
re-froze the app ("Not Responding") even though parsing itself already
runs on a background thread (v3.1's fix).

These tests use a REAL, file-backed database (tmp_path, not ":memory:")
on purpose -- the existing test suite's autouse ":memory:" fixture (see
conftest.py) is exactly why this class of bug wasn't caught before it
shipped to Gal: ":memory:" has no real disk I/O per commit, so a
one-commit-per-row bug is invisible there no matter how many records are
inserted.

Run with: python -m pytest tests/test_store_batched_insert.py -v
"""

import time

import pytest

from logscan_desktop_app._vendored_storage.store import LogStore


class _FakeRecord:
    """Duck-typed stand-in for NormalizedLogRecord -- LogStore.insert()
    only reads these 14 attributes (see store.py's module docstring), so
    a real ingest_file() run isn't needed to exercise it at scale."""

    def __init__(self, i: int):
        self.id = f"rec-{i}"
        self.timestamp = None
        self.severity = "INFO"
        self.source = "debug.log"
        self.logger = "app"
        self.message = f"message number {i}"
        self.stack_trace = None
        self.tags = []
        self.raw_line = f"line {i}"
        self.format = "generic"
        self.redacted_fields = []
        self.file_offset = i * 10
        self.line_number = i
        self.ingested_at = time.time()


@pytest.fixture
def file_backed_store(tmp_path):
    """A REAL on-disk database (not :memory:) -- the whole point of this
    test file, see module docstring."""
    db_path = tmp_path / "regression.db"
    store = LogStore(str(db_path))
    yield store
    store.close()


def _count_commits(conn):
    """sqlite3.Connection is a C-extension type -- its methods (including
    commit()) are read-only and can't be monkeypatched on the instance,
    so this counts actual "COMMIT" statements via set_trace_callback
    instead, which fires for every SQL statement the connection executes
    (including the implicit ones commit() issues)."""
    commits = []
    conn.set_trace_callback(lambda sql: commits.append(sql) if sql.strip() == "COMMIT" else None)
    return commits


def test_insert_many_commits_exactly_once_regardless_of_record_count(file_backed_store):
    """The deterministic version of this regression test: count actual
    COMMIT statements rather than timing wall-clock (timing is real and
    covered below too, but a commit-count assertion can't be flaky on a
    slow CI box the way a millisecond budget could be)."""
    commit_calls = _count_commits(file_backed_store.connection)

    records = [_FakeRecord(i) for i in range(10_000)]
    inserted = file_backed_store.insert_many(records)

    assert inserted == 10_000
    assert len(commit_calls) == 1, (
        f"insert_many() committed {len(commit_calls)} times for 10,000 records -- "
        "expected exactly 1 (batched transaction). One commit per record is the "
        "exact regression that froze the UI on Gal's 51MB file."
    )


def test_insert_many_still_dedupes_by_id_within_one_batch(file_backed_store):
    """Batching commits must not change insert_many()'s documented dedup
    behavior -- re-ingesting the same file (same ids) is still a safe,
    counted no-op, not a crash or a silent double-insert."""
    records = [_FakeRecord(i) for i in range(500)]
    first = file_backed_store.insert_many(records)
    second = file_backed_store.insert_many(records)  # same ids again

    assert first == 500
    assert second == 0
    assert file_backed_store.count() == 500


def test_insert_many_of_150k_records_completes_in_a_few_seconds_not_minutes(file_backed_store):
    """A generous wall-clock ceiling as a second, belt-and-suspenders
    check on top of the commit-count assertion above -- 150,000 records
    is roughly what Gal's real 51MB file produced. Before this fix this
    routinely took multiple minutes (one fsync-class commit per row); a
    single-transaction batch should be single-digit seconds even on a
    slow disk. 30s is a deliberately loose ceiling so this isn't flaky on
    a busy CI box -- it only needs to catch a regression back to
    per-row commits, not enforce a tight performance budget."""
    records = [_FakeRecord(i) for i in range(150_000)]

    started = time.perf_counter()
    inserted = file_backed_store.insert_many(records)
    elapsed = time.perf_counter() - started

    assert inserted == 150_000
    assert elapsed < 30.0, (
        f"insert_many(150,000 records) took {elapsed:.1f}s -- expected well under "
        "30s with batched commits. This is the exact scenario that froze the UI "
        "for minutes when insert_many() committed once per row."
    )


# ==== on_progress/progress_every (2026-08-12, second pass same day --
# real logscan.log from Gal proved the batched-commit fix above wasn't
# enough on its own: add_logs_view.py used to call insert_many() once per
# 5,000-record CHUNK, and each chunk's own commit took 1.6-6.5s on Gal's
# real machine, ~30 times per file. These tests cover the fix: a single
# insert_many() call can report progress mid-batch WITHOUT losing the
# "exactly one commit" guarantee the tests above exist to protect. ====

def test_on_progress_fires_at_every_checkpoint_and_a_final_call_with_the_true_total(file_backed_store):
    records = [_FakeRecord(i) for i in range(1_050)]
    seen = []

    file_backed_store.insert_many(records, on_progress=seen.append, progress_every=500)

    assert seen == [500, 1000, 1050], (
        "checkpoints every 500, plus one final call reflecting the true total (1050), "
        "not just the last multiple of progress_every -- same convention as "
        "ingest_file()'s reading/parsing progress contract"
    )


def test_on_progress_final_call_is_not_duplicated_when_total_lands_on_a_checkpoint(file_backed_store):
    """1000 records with progress_every=500 lands exactly on a checkpoint
    at the end -- on_progress must not fire a redundant extra call for
    the same total."""
    records = [_FakeRecord(i) for i in range(1_000)]
    seen = []

    file_backed_store.insert_many(records, on_progress=seen.append, progress_every=500)

    assert seen == [500, 1000]


def test_insert_many_with_on_progress_still_commits_exactly_once(file_backed_store):
    """The actual regression: reporting progress mid-batch must NOT bring
    back one-commit-per-chunk. This is the single most important
    assertion in this file -- it's exactly what real disk-flush cost on
    Gal's machine (1.6-6.5s per commit) makes expensive."""
    commit_calls = _count_commits(file_backed_store.connection)
    records = [_FakeRecord(i) for i in range(10_000)]

    inserted = file_backed_store.insert_many(records, on_progress=lambda n: None, progress_every=250)

    assert inserted == 10_000
    assert len(commit_calls) == 1, (
        f"insert_many() with on_progress committed {len(commit_calls)} times for 10,000 records -- "
        "expected exactly 1. Progress reporting must be free of extra fsyncs, or it reintroduces "
        "the exact multi-second-per-checkpoint stall real logscan.log evidence showed."
    )


def test_on_progress_defaulting_to_none_is_unaffected(file_backed_store):
    """Not passing on_progress at all (existing call sites, e.g. a bare
    insert_many(records)) must behave exactly as before -- no crash from
    the new parameters, no behavior change."""
    records = [_FakeRecord(i) for i in range(100)]
    inserted = file_backed_store.insert_many(records)
    assert inserted == 100


def test_insert_still_commits_immediately_for_a_single_record(file_backed_store):
    """insert() itself is untouched by this fix (only insert_many()'s
    commit granularity changed) -- a standalone insert() call still
    commits right away, so a caller relying on that (e.g. "insert one
    record, then read it back with a fresh connection") isn't affected."""
    commit_calls = _count_commits(file_backed_store.connection)

    assert file_backed_store.insert(_FakeRecord(1)) is True
    assert len(commit_calls) == 1
