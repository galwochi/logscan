"""Regression tests for v4.9.155's `LogStore.insert_many()` per-segment
timing breakdown (row-insert loop vs. final commit).

Real evidence this was needed (Gal's own logscan.log, AC "yes there was a
short freeze"): `search_service.add_records()`'s own timing line has
shown numbers this function's simple "loop then commit once" shape can't
explain on its own -- most strikingly `stored 259/259 records in
131.820s`, landing at the exact same second as a 130.404s `connect()`
`open=` stall (see schema.py's v4.9.150 breakdown, and
`test_connect_lock_avoidance.py`'s own tests for that half of this same
investigation) while a large concurrent `a.zip` import was mid-flight and
had just been cancelled. 259 rows cannot plausibly take 131.8s in either
the pure-Python insert loop or the SQLite commit alone under normal
conditions -- but which of the two it actually is changes what the next
fix would even target. This mirrors schema.connect()'s own v4.9.150
diagnostic exactly: stay silent below 1.0s, log a segment breakdown
above it, so the *next* occurrence names the real slow segment directly
instead of needing a fresh multi-log investigation to guess.

Run with: python -m pytest tests/test_insert_many_timing_breakdown.py -v
"""

import logging
import re
import time

import pytest

from logscan_desktop_app._vendored_storage.store import LogStore


class _FakeRecord:
    """Same duck-typed stand-in as test_store_batched_insert.py -- see
    that file's own docstring for why a real NormalizedLogRecord isn't
    needed to exercise LogStore at this level."""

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
    """A REAL on-disk database (not :memory:) -- timing a commit against
    an in-memory database wouldn't exercise anything real."""
    db_path = tmp_path / "insert_timing.db"
    store = LogStore(str(db_path))
    yield store
    store.close()


def test_fast_insert_many_does_not_log_a_breakdown(file_backed_store, caplog):
    """The ordinary (fast) case must stay exactly as quiet as every other
    purely-additive diagnostic in this project (connect()'s own v4.9.150
    breakdown chief among them) -- this guards against the new
    instrumentation becoming log spam on every single file import."""
    caplog.set_level(logging.INFO, logger="logscan.logscan_desktop_app._vendored_storage.store")
    caplog.clear()

    records = [_FakeRecord(i) for i in range(50)]
    inserted = file_backed_store.insert_many(records)

    assert inserted == 50
    matches = [r for r in caplog.records if r.message.startswith("insert_many: took")]
    assert matches == [], f"insert_many() logged a slow-call breakdown despite being fast: {matches}"


def test_slow_commit_logs_a_breakdown_attributing_the_delay_to_commit(file_backed_store, monkeypatch, caplog):
    """Confirms the breakdown fires and correctly attributes the delay
    when the COMMIT itself is what's slow (the real-world hypothesis for
    Gal's 131.820s/259-row incident: OS/lock-level contention at flush
    time, the same class of Windows mandatory-file-locking contention
    already confirmed at the connect()/open() call site)."""
    real_commit = file_backed_store._commit_or_raise_disk_full

    def _slow_commit():
        time.sleep(1.2)
        real_commit()

    monkeypatch.setattr(file_backed_store, "_commit_or_raise_disk_full", _slow_commit)
    caplog.set_level(logging.WARNING, logger="logscan.logscan_desktop_app._vendored_storage.store")
    caplog.clear()

    records = [_FakeRecord(i) for i in range(10)]
    inserted = file_backed_store.insert_many(records)
    assert inserted == 10

    matches = [r for r in caplog.records if r.message.startswith("insert_many: took")]
    assert len(matches) == 1, f"expected exactly one consolidated breakdown line, got {matches}"
    message = matches[0].message

    total_match = re.search(r"insert_many: took ([\d.]+)s total", message)
    assert total_match is not None
    assert float(total_match.group(1)) > 1.0, "the logged total must reflect the real >1s delay"

    commit_match = re.search(r"commit=([\d.]+)s", message)
    assert commit_match is not None
    assert float(commit_match.group(1)) > 1.0, (
        "the breakdown must attribute the delay to commit specifically, not just report an unattributed total"
    )

    row_inserts_match = re.search(r"row_inserts=([\d.]+)s", message)
    assert row_inserts_match is not None
    assert float(row_inserts_match.group(1)) < 1.0, (
        f"row_inserts unexpectedly slow ({row_inserts_match.group(1)}s) -- "
        "only the commit was made artificially slow in this test"
    )

    rows_match = re.search(r"\(rows=(\d+)\)", message)
    assert rows_match is not None
    assert int(rows_match.group(1)) == 10


def test_slow_row_insert_loop_logs_a_breakdown_attributing_the_delay_to_row_inserts(file_backed_store, monkeypatch, caplog):
    """The other half of the same proof: when the per-row insert LOOP
    itself is what's slow (not the commit), the breakdown must attribute
    the delay there instead -- confirms this is a genuine two-way
    breakdown, not a total just repeated under a different label."""
    real_insert_row = file_backed_store._insert_row

    def _slow_insert_row(record):
        time.sleep(0.15)
        return real_insert_row(record)

    monkeypatch.setattr(file_backed_store, "_insert_row", _slow_insert_row)
    caplog.set_level(logging.WARNING, logger="logscan.logscan_desktop_app._vendored_storage.store")
    caplog.clear()

    # 10 rows * 0.15s = 1.5s total in the loop alone, comfortably over
    # the 1.0s threshold without making this test slow to run.
    records = [_FakeRecord(i) for i in range(10)]
    inserted = file_backed_store.insert_many(records)
    assert inserted == 10

    matches = [r for r in caplog.records if r.message.startswith("insert_many: took")]
    assert len(matches) == 1, f"expected exactly one consolidated breakdown line, got {matches}"
    message = matches[0].message

    row_inserts_match = re.search(r"row_inserts=([\d.]+)s", message)
    assert row_inserts_match is not None
    assert float(row_inserts_match.group(1)) > 1.0, (
        "the breakdown must attribute the delay to row_inserts specifically when the loop itself is slow"
    )

    commit_match = re.search(r"commit=([\d.]+)s", message)
    assert commit_match is not None
    assert float(commit_match.group(1)) < 0.5, (
        f"commit unexpectedly slow ({commit_match.group(1)}s) -- "
        "only the row-insert loop was made artificially slow in this test"
    )
