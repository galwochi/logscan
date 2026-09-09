"""Tests for the 2026-09-08 retention-wiring fix (AC per Gal, real
incident: `enforce_retention()` -- this project's own "hard,
non-configurable" (US-01) 30-day-age/5GB-free-disk policy -- had ZERO
callers anywhere in the running application, confirmed by grepping the
whole source tree. A real ~5-hour continuous import on Gal's machine
(`HDFS_v1.zip`, 16994.94s) ran the disk all the way to a genuine
`DiskFullError` as a direct result. Asked which fix to ship, Gal said:
"13 gb disk space, both" -- both halves are tested here.

See claude/2026-09-08-enforce-retention-never-called-disk-full-notes.md
for the full incident writeup.

Three layers, each with its own tests below:

1. `_vendored_storage/store.py` -- `LogStore._maybe_enforce_retention_
   opportunistically()`, called from `insert_many()`'s existing
   `progress_every` checkpoints: fires `enforce_retention()` when free
   disk space is within `_RETENTION_CHECK_MARGIN_BYTES` of the hard
   floor, respects `_RETENTION_CHECK_COOLDOWN_SECONDS`, never fires when
   disk space is healthy, reports its own time as a `retention=` segment
   in the `insert_many: took ...` breakdown (not folded into
   `row_inserts=`), and never lets a retention failure break an
   in-progress import.
2. `retention_worker.py` -- `RetentionWorker` runs ONE
   `enforce_retention()` pass on a background thread and emits
   `finished_ok`/`error`, same convention as every other worker in this
   project (AlertsEvaluateWorker, StoreWorker, ...).
3. `main_window.py` -- the periodic `QTimer` that spawns a
   `RetentionWorker` independent of active ingest, reentrancy-guarded the
   same way AlertsView/DashboardView/IssuesView's own rebuild triggers
   are, plus `closeEvent()` stopping it cleanly.

Run with: python -m pytest tests/test_retention_wiring.py -v
"""

import logging
import re
import sqlite3
import time

import pytest

from logscan_desktop_app._vendored_storage.store import LogStore, RetentionResult

_WAIT_TIMEOUT_MS = 15000  # matches this project's other worker-driven tests


class _FakeRecord:
    """Same duck-typed stand-in used throughout this project's own store
    tests (test_disk_full_handling.py, test_insert_many_timing_breakdown.py,
    test_store_batched_insert.py) -- see any of those for which 14
    attributes LogStore actually reads."""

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
def store(tmp_path):
    db_path = tmp_path / "retention_wiring.db"
    s = LogStore(str(db_path))
    yield s
    s.close()


def _empty_retention_result() -> RetentionResult:
    return RetentionResult(deleted_by_age=0, deleted_by_disk_pressure=0, remaining=0, free_bytes_after=None)


# =========================================================================
# Level 1: _vendored_storage/store.py -- the opportunistic in-ingest check
# =========================================================================


def test_insert_many_calls_enforce_retention_when_disk_space_is_low(store, monkeypatch):
    """The core fix: when free disk space is within `_RETENTION_CHECK_
    MARGIN_BYTES` of the hard floor, insert_many()'s own checkpoint must
    proactively call enforce_retention() -- this is what would have
    prevented Gal's real HDFS_v1.zip incident."""
    calls = []

    def spy(self, now):
        calls.append(now)
        return _empty_retention_result()

    monkeypatch.setattr(LogStore, "enforce_retention", spy)
    monkeypatch.setattr(store, "_disk_free_bytes_fn", lambda: 1)  # far below any real margin

    records = [_FakeRecord(i) for i in range(10)]
    store.insert_many(records, progress_every=5)

    assert len(calls) >= 1, "enforce_retention() must be called at least once when disk space is critically low"


def test_insert_many_does_not_call_enforce_retention_when_disk_space_is_healthy(store, monkeypatch):
    """Regression guard: the overwhelming majority of real imports happen
    with plenty of free disk space -- this must stay a true no-op then,
    not add a DELETE+commit to every ordinary import."""
    calls = []
    monkeypatch.setattr(LogStore, "enforce_retention", lambda self, now: calls.append(now))
    monkeypatch.setattr(store, "_disk_free_bytes_fn", lambda: LogStore.MIN_FREE_DISK_BYTES * 100)

    records = [_FakeRecord(i) for i in range(10)]
    store.insert_many(records, progress_every=5)

    assert calls == [], "enforce_retention() must never be called when free space is comfortably above the margin"


def test_maybe_enforce_retention_respects_the_cooldown(store, monkeypatch):
    """Without a cooldown, a long import with free space parked just
    under the margin would call the real DELETE+commit enforce_retention()
    at EVERY checkpoint for the rest of the import -- this proves the
    second call within the cooldown window is a no-op."""
    calls = []
    monkeypatch.setattr(LogStore, "enforce_retention", lambda self, now: calls.append(now) or _empty_retention_result())
    monkeypatch.setattr(store, "_disk_free_bytes_fn", lambda: 1)

    first_elapsed = store._maybe_enforce_retention_opportunistically()
    second_elapsed = store._maybe_enforce_retention_opportunistically()

    assert len(calls) == 1, "the second call, immediately after the first, must be suppressed by the cooldown"
    assert second_elapsed == 0.0


def test_maybe_enforce_retention_runs_again_after_the_cooldown_elapses(store, monkeypatch):
    """Sibling regression guard: the cooldown must eventually release --
    this isn't a one-shot latch."""
    calls = []
    monkeypatch.setattr(LogStore, "enforce_retention", lambda self, now: calls.append(now) or _empty_retention_result())
    monkeypatch.setattr(store, "_disk_free_bytes_fn", lambda: 1)

    store._maybe_enforce_retention_opportunistically()
    # Simulate the cooldown having already elapsed rather than sleeping
    # 60 real seconds in a test.
    store._last_retention_check_ts -= LogStore._RETENTION_CHECK_COOLDOWN_SECONDS + 1
    store._maybe_enforce_retention_opportunistically()

    assert len(calls) == 2


def test_slow_retention_is_reported_as_its_own_segment_not_folded_into_row_inserts(store, monkeypatch, caplog):
    """The honesty fix inside the fix: without subtracting retention's own
    time back out, a slow opportunistic enforce_retention() call would
    silently inflate row_inserts=, making that diagnostic (added in
    v4.9.155 for exactly this kind of misattribution) lie about what was
    actually slow. Mirrors test_insert_many_timing_breakdown.py's own
    monkeypatch-a-real-segment-slow technique."""

    def slow_enforce(self, now):
        time.sleep(1.2)
        return _empty_retention_result()

    monkeypatch.setattr(LogStore, "enforce_retention", slow_enforce)
    monkeypatch.setattr(store, "_disk_free_bytes_fn", lambda: 1)
    caplog.set_level(logging.WARNING, logger="logscan.logscan_desktop_app._vendored_storage.store")
    caplog.clear()

    records = [_FakeRecord(i) for i in range(5)]
    inserted = store.insert_many(records, progress_every=5)
    assert inserted == 5

    matches = [r for r in caplog.records if r.message.startswith("insert_many: took")]
    assert len(matches) == 1, f"expected exactly one consolidated breakdown line, got {matches}"
    message = matches[0].message

    retention_match = re.search(r"retention=([\d.]+)s", message)
    assert retention_match is not None, "the breakdown must report retention as its own named segment"
    assert float(retention_match.group(1)) > 1.0, "the artificially slow enforce_retention() call must show up here"

    row_inserts_match = re.search(r"row_inserts=([\d.]+)s", message)
    assert row_inserts_match is not None
    assert float(row_inserts_match.group(1)) < 0.5, (
        f"row_inserts unexpectedly slow ({row_inserts_match.group(1)}s) -- retention's own 1.2s sleep "
        "must be subtracted back out, not folded into this number"
    )


def test_opportunistic_retention_failure_does_not_break_the_import(store, monkeypatch):
    """Retention is a safety net, not a hard dependency -- a failure
    inside enforce_retention() (e.g. a transient sqlite3 error) must never
    take down an otherwise-healthy import. The next checkpoint, or the
    periodic RetentionWorker backstop, gets another chance."""

    def failing_enforce(self, now):
        raise sqlite3.OperationalError("simulated failure")

    monkeypatch.setattr(LogStore, "enforce_retention", failing_enforce)
    monkeypatch.setattr(store, "_disk_free_bytes_fn", lambda: 1)

    records = [_FakeRecord(i) for i in range(5)]
    inserted = store.insert_many(records, progress_every=5)

    assert inserted == 5, "all 5 records must still be stored even though the opportunistic retention check failed"


def test_free_disk_stat_failure_does_not_break_the_import(store, monkeypatch):
    """Sibling regression guard: failing to even STAT free disk space
    (e.g. a transient OSError) must be just as harmless as
    enforce_retention() itself failing."""

    def failing_stat():
        raise OSError("simulated stat failure")

    monkeypatch.setattr(store, "_disk_free_bytes_fn", failing_stat)

    records = [_FakeRecord(i) for i in range(5)]
    inserted = store.insert_many(records, progress_every=5)

    assert inserted == 5


# =========================================================================
# Level 2: retention_worker.py
# =========================================================================


def test_retention_worker_emits_finished_ok_with_result(qtbot, tmp_path):
    from logscan_desktop_app.retention_worker import RetentionWorker

    db_path = str(tmp_path / "worker.db")
    LogStore(db_path).close()  # create the file so the worker's own LogStore(...) opens a real, existing db

    worker = RetentionWorker(db_path)
    results = []
    errors = []
    worker.finished_ok.connect(lambda r: results.append(r))
    worker.error.connect(lambda m: errors.append(m))

    worker.run()  # called directly (synchronous), same convention as this project's other worker.run() tests

    assert errors == []
    assert len(results) == 1
    assert isinstance(results[0], RetentionResult)
    assert results[0].total_deleted == 0, "a fresh, empty database has nothing to delete"


def test_retention_worker_emits_error_on_failure(qtbot, tmp_path, monkeypatch):
    import logscan_desktop_app.retention_worker as retention_worker_module

    class _FailingLogStore:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("simulated failure opening store")

    monkeypatch.setattr(retention_worker_module, "LogStore", _FailingLogStore)

    worker = retention_worker_module.RetentionWorker(str(tmp_path / "whatever.db"))
    results = []
    errors = []
    worker.finished_ok.connect(lambda r: results.append(r))
    worker.error.connect(lambda m: errors.append(m))

    worker.run()

    assert results == []
    assert len(errors) == 1
    assert "simulated failure opening store" in errors[0]


# =========================================================================
# Level 3: main_window.py -- the periodic timer + reentrancy guard
# =========================================================================


def test_main_window_starts_a_recurring_retention_timer(qtbot, tmp_path):
    from logscan_desktop_app.main_window import _RETENTION_TIMER_INTERVAL_MS, MainWindow

    win = MainWindow(db_path=str(tmp_path / "mw.db"))
    qtbot.addWidget(win)

    assert win._retention_timer.isActive()
    assert win._retention_timer.interval() == _RETENTION_TIMER_INTERVAL_MS
    assert win._retention_worker is None


def test_main_window_close_stops_the_retention_timer(qtbot, tmp_path):
    from logscan_desktop_app.main_window import MainWindow

    win = MainWindow(db_path=str(tmp_path / "mw2.db"))
    qtbot.addWidget(win)

    win.close()

    assert not win._retention_timer.isActive()


def test_run_periodic_retention_skips_when_a_previous_worker_is_still_running(qtbot, tmp_path):
    """Reentrancy guard, same principle as AlertsView._rebuild()'s
    `_evaluating`/DashboardView's `_rebuilding`: a still-running previous
    cycle must not get a second, overlapping writer connection."""
    from logscan_desktop_app.main_window import MainWindow

    win = MainWindow(db_path=str(tmp_path / "mw3.db"))
    qtbot.addWidget(win)

    class _FakeRunningWorker:
        def isRunning(self):
            return True

        def wait(self, *_args, **_kwargs):
            # closeEvent() (exercised at the end of this test) calls
            # .wait() on whatever's left in self._retention_worker --
            # harmless no-op here, this fake never actually runs anything.
            return True

    fake_worker = _FakeRunningWorker()
    win._retention_worker = fake_worker

    win._run_periodic_retention()

    assert win._retention_worker is fake_worker, "a still-running worker must not be replaced by a new one"
    win.close()


def test_run_periodic_retention_spawns_a_real_worker_that_completes(qtbot, tmp_path):
    from logscan_desktop_app.main_window import MainWindow

    win = MainWindow(db_path=str(tmp_path / "mw4.db"))
    qtbot.addWidget(win)

    win._run_periodic_retention()
    worker = win._retention_worker
    assert worker is not None

    qtbot.waitUntil(lambda: not worker.isRunning(), timeout=_WAIT_TIMEOUT_MS)
    win.close()
