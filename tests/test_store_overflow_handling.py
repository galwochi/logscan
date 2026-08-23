"""Regression tests for the 2026-08-12 fix to LogStore._insert_row() (Gal
hit `OverflowError: Python int too large to convert to SQLite INTEGER`
partway through storing a real ingested file).

Root cause / symptom: a single record whose file_offset or line_number
falls outside SQLite's signed-64-bit INTEGER range made the underlying
`sqlite3.Connection.execute()` call raise OverflowError *before* the
statement ran. That exception used to propagate straight up through
insert_many() -> SearchService.add_records() -> AddLogsView.
_on_worker_finished(), which meant: the whole file's ingest aborted with
none of its (otherwise perfectly good) records stored, the Add Logs
progress bar stayed stuck on "Saving..." forever since _start_next() was
never reached, and every other file already queued behind it never got
processed either. From Gal's side this was indistinguishable from a real
freeze -- the traceback only surfaced because it happened to print to a
visible console.

The fix: _insert_row() now catches OverflowError (and sqlite3.Error more
broadly, for the same class of single-row problem) around the INSERT,
logs a warning identifying the offending record, and returns False --
treated exactly like a duplicate: skipped, not stored, but NOT fatal to
the rest of the batch.

Run with: python -m pytest tests/test_store_overflow_handling.py -v
"""

import time

import pytest

from logscan_desktop_app._vendored_storage.store import LogStore

# SQLite's signed 64-bit INTEGER column range -- one past the max is the
# smallest value guaranteed to raise OverflowError on insert.
_SQLITE_INT64_MAX = 2**63 - 1
_TOO_BIG = _SQLITE_INT64_MAX + 1


class _FakeRecord:
    """Same duck-typed stand-in as test_store_batched_insert.py -- see
    that file's copy for which 14 attributes LogStore actually reads."""

    def __init__(self, i: int, file_offset: int = None, line_number: int = None):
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
        self.file_offset = i * 10 if file_offset is None else file_offset
        self.line_number = i if line_number is None else line_number
        self.ingested_at = time.time()


@pytest.fixture
def store(tmp_path):
    db_path = tmp_path / "overflow.db"
    s = LogStore(str(db_path))
    yield s
    s.close()


def test_a_record_with_an_out_of_range_file_offset_is_skipped_not_fatal(store):
    """The exact regression: insert() must not raise OverflowError -- it
    should report the record as not-inserted, same as a duplicate would."""
    bad = _FakeRecord(1, file_offset=_TOO_BIG)

    inserted = store.insert(bad)

    assert inserted is False
    assert store.count() == 0


def test_a_record_with_an_out_of_range_line_number_is_skipped_not_fatal(store):
    bad = _FakeRecord(1, line_number=_TOO_BIG)

    inserted = store.insert(bad)

    assert inserted is False
    assert store.count() == 0


def test_one_bad_record_in_a_batch_does_not_lose_the_good_records_around_it(store):
    """This is the actual user-visible fix: Gal's real file had tens of
    thousands of good records and (at most) a handful of pathological
    ones. Before this fix, the whole file was lost. Now only the bad
    row(s) are skipped."""
    records = [_FakeRecord(i) for i in range(100)]
    records[42].file_offset = _TOO_BIG  # poison one record in the middle
    records[77].line_number = _TOO_BIG  # and a second, different field

    inserted = store.insert_many(records)

    assert inserted == 98, "98 good records should still be stored despite 2 poisoned ones"
    assert store.count() == 98


def test_insert_many_does_not_raise_when_every_record_is_bad(store):
    """Degenerate case: even if nothing in the batch is storable, the
    call must return cleanly (0 stored), never raise."""
    records = [_FakeRecord(i, file_offset=_TOO_BIG) for i in range(5)]

    inserted = store.insert_many(records)

    assert inserted == 0
    assert store.count() == 0


def test_a_skipped_bad_record_logs_a_warning_identifying_it(store, caplog):
    import logging

    caplog.set_level(logging.WARNING, logger="logscan")

    bad = _FakeRecord(999, file_offset=_TOO_BIG)
    store.insert(bad)

    assert any("rec-999" in record.message for record in caplog.records), (
        "the warning should name the offending record's id so it's diagnosable from logscan.log, "
        f"actual messages: {[r.message for r in caplog.records]}"
    )
