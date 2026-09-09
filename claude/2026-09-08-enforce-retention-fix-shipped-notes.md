# 2026-09-08 -- enforce_retention() wiring shipped ("13 gb disk space, both")

Follow-up to `2026-09-08-enforce-retention-never-called-disk-full-notes.md`
(the disk-full incident + zero-callers discovery). Gal's answer when asked
which of the three fix options to ship: **"13 gb disk space, both"** --
both the opportunistic in-ingest check AND the periodic background timer.
This doc covers what shipped, two bugs found and fixed along the way, and
full regression results.

## What shipped

### 1. Opportunistic check during active ingest

`LogStore.insert_many()`'s existing `progress_every` checkpoint loop (the
same one already used for `on_progress`/`should_cancel`) now also calls a
new `_maybe_enforce_retention_opportunistically()` at every checkpoint:

- Cheap on the common path: if free disk space is comfortably above a
  10GB margin (`_RETENTION_CHECK_MARGIN_BYTES = 2 * MIN_FREE_DISK_BYTES`),
  it does nothing beyond one `shutil.disk_usage()` stat call.
- A 60-second cooldown (`_RETENTION_CHECK_COOLDOWN_SECONDS`) stops it from
  re-running the (real DELETE + commit) `enforce_retention()` at every
  single checkpoint for the rest of a long import once space is tight.
- `insert_many()`'s existing "stay silent below 1.0s, log a breakdown
  above it" timing pattern now has a third segment:
  `row_inserts=... commit=... retention=...` -- so a slow import caused by
  retention running mid-ingest is visible in the logs, not folded
  invisibly into `row_inserts`.
- Catches exactly the failure mode from the incident: one very long
  streamed import (Gal's HDFS_v1.zip ran 16994.94s) that would otherwise
  run for hours with nobody checking free space at all.

### 2. Periodic background timer

New `RetentionWorker(QThread)` (`retention_worker.py`), spawned from a
recurring `QTimer` in `MainWindow` (every 30 minutes -- chosen to sit well
above the opportunistic check's 60s cooldown, since its job is different:
catching the 30-day age cutoff and disk pressure from sources OTHER than
LogScan's own imports -- the OS, other applications -- while the app is
simply open with nothing being actively ingested, which the opportunistic
check would never see since it only runs from inside `insert_many()`).
Same pattern as every other background worker in this project
(`AlertsEvaluateWorker`, `DashboardRebuildWorker`, `StartupDetectionWorker`):
its own SQLite connection (`check_wal_bloat=False`, same reasoning as
`AlertsEvaluateWorker`), `finished_ok`/`error` signals, a reentrancy guard
so a new timer tick never overlaps a still-running previous one, and
`closeEvent()` stops the timer and waits (5s) for an in-flight worker
before the window closes.

## Bug #1 found and fixed: `enforce_retention()`'s disk-pressure loop had no upper bound

While wiring this up, found that `enforce_retention()`'s disk-pressure
branch (delete oldest-first, 100 rows at a time, until free space clears
`MIN_FREE_DISK_BYTES`) had **no cap on how many batches it would run**.
Harmless as long as deleting from LogScan's own table actually reclaims
disk space -- but if free space is low for a reason that has NOTHING to
do with this database (the OS, another application, a disk that's
genuinely just small), the loop would keep deleting forever, one row-batch
at a time, and could empty the entire table trying to satisfy a condition
its own deletions can never fix.

Fixed with a new cap, `_MAX_DISK_PRESSURE_BATCHES_PER_CALL = 100` (100
batches x 100 rows/batch = 10,000 rows max deleted per call). If the cap
is hit and free space is still short, it logs a clear warning explaining
that something other than LogScan's own data may be filling the disk, and
that the next check (next ingest checkpoint, or the next 30-minute timer
tick) will pick up where this one stopped -- rather than silently
continuing to delete on the next call too, forever, in a tight loop across
calls. This is a real, independent safety fix worth keeping regardless of
the specific numbers above; it was latent since `enforce_retention()` was
first written and nothing had ever called it until today.

## Bug #2 found and fixed: the new check was reading REAL disk space in every test

This one only affects the test suite, not production, but it's worth
understanding because it caused a real, measured regression during
verification. `_maybe_enforce_retention_opportunistically()`'s disk-free
read defaults to the real filesystem (`shutil.disk_usage()`) unless a test
explicitly overrides it. The sandbox this was built and tested in has
free disk space that sits right around the new 10GB margin (as low as
~7GB during this session) -- well below it. That means, in this sandbox,
**every single test's `insert_many()` calls** -- not just tests that mean
to exercise retention -- would trigger a REAL `enforce_retention()` call
on their very first checkpoint. Because most tests' fixtures use a fixed,
long-past synthetic `ingested_at` timestamp (a common pattern across this
suite), that real call's age-based deletion would silently delete rows
mid-test, purely because the machine running the tests happened to be
low on disk that day -- nothing to do with what the test itself was doing.

Caught via `test_query_planner_stats.py::
test_add_records_analyze_counter_resets_after_firing` (inserts 3,000,000
synthetic records, twice): it ran in 465.71s with the retention wiring
absent (confirmed via `git stash`), but 18+ minutes (more than 2x) with
the wiring present and unpatched -- from repeated real
DELETE + `PRAGMA incremental_vacuum` + commit cycles firing every ~60
real seconds throughout the import, not the cheap "we're fine" stat check
the design intends for the common case.

Fixed with a new autouse fixture in `tests/conftest.py`,
`_isolated_logscan_disk_free`, following the same pattern already
established there for the in-memory DB path and the settings-file path:
it patches `LogStore._real_disk_free_bytes` to report abundant free space
(100GB) by default for every test, so ordinary tests are deterministic and
isolated from whatever the real test-runner's disk happens to look like.
Tests that specifically want to exercise disk-pressure behavior (all of
`test_disk_full_handling.py`, and the new `test_retention_wiring.py`)
already pass their own `disk_free_bytes_fn` to `LogStore`'s constructor or
override the instance attribute directly -- both continue to work exactly
as before, since an explicit override always takes priority over this
new default.

Confirmed the fix: re-ran the same test in isolation with the new
fixture in place -- **464.89s**, matching the original baseline almost
exactly (465.71s), fully accounting for the earlier 2x+ slowdown.

## New tests

`tests/test_retention_wiring.py` -- 13 new tests, three levels:

- **store.py**: opportunistic check fires when disk space is low and
  skips when healthy, respects its 60s cooldown and resumes after it
  elapses, a slow retention pass is reported as its own `retention=`
  timing segment (not folded into `row_inserts`), and a failure in either
  the disk-space stat or `enforce_retention()` itself is caught and
  logged without breaking the import.
- **retention_worker.py**: `RetentionWorker` emits `finished_ok` with the
  real `RetentionResult` on success, and `error` with a message on
  failure.
- **main_window.py**: `MainWindow` starts a recurring 30-minute retention
  timer on construction, stops it on `closeEvent()`, a new timer tick
  is skipped while a previous worker is still running (no overlap), and a
  real worker spawned this way actually runs to completion.

## Status: shipped, tested, verified

All code changes and tests are complete. Full regression results (run in
the cloud sandbox this fix was built and verified in):

- Targeted subset (retention wiring + insert timing + disk-full handling +
  lazy window construction + batched insert + connect lock avoidance): 55
  passed.
- Full suite: **1556 passed, 0 failed**, in 1262.88s (~21 min). This is
  longer than an earlier-recorded full-suite time of ~906s/15m06s
  elsewhere in this project's history; the isolated single-test
  comparison above (464.89s vs. 465.71s baseline) shows the retention
  wiring itself is not the cause of that gap, so it's most likely ordinary
  sandbox variance (shared CPU/disk, consistent with the GIL-contention
  and shared-container-disk behavior already documented in this project's
  other notes) rather than a regression -- flagged here for visibility,
  not claimed as fully explained.

This same code was then re-applied directly to Gal's real repo (this
copy) via the desktop bridge, since the code had originally been built
and tested against a disconnected sandbox clone rather than this repo
directly -- see this repo's own commit history for the exact result. Gal
should re-run the full suite on his own machine (test steps below) before
relying on the sandbox numbers above as representative of his environment.

## Test steps (for Gal)

1. **Run the test suite on your own machine** to confirm everything
   passes here too, not just in the sandbox it was built in:
   `python -m pytest -q`. Expect all tests to pass (1556+ in the sandbox
   run, though your exact count may differ slightly depending on your
   Python/PySide6 versions) -- report back anything that fails.
2. **Confirm the opportunistic check runs and is cheap when disk space is
   healthy.** Import logs as normal. In your `logscan.log`, you should
   never see a `retention=` segment appear in an `insert_many: took ...`
   line unless your free disk space is genuinely within ~10GB (twice the
   5GB floor) -- if you see one appear while you have plenty of free
   space, that's unexpected and worth telling me about.
3. **Confirm the fix actually prevents a repeat of the incident.** The
   real test is time: keep an eye on free disk space during your next
   long continuous import (Task Manager / `df`, whichever you'd normally
   use). It should stop shrinking indefinitely the way it did during the
   HDFS_v1.zip import -- once you're within the 10GB margin, you should
   start seeing `retention=` segments in the logs and/or `RetentionWorker:
   enforce_retention() deleted N row(s)` lines, and free space should
   stabilize rather than keep dropping.
4. **Confirm the periodic timer runs even when idle.** Leave LogScan open
   without importing anything for 30+ minutes. You shouldn't need to see
   anything in the UI (this runs silently, same as the other background
   workers) -- but if you'd like to confirm it's alive, you can check your
   log file for `RetentionWorker: enforce_retention() found nothing to
   delete` (or `deleted N row(s)`) appearing roughly every 30 minutes.
5. **Confirm the app still closes cleanly.** Close LogScan normally,
   including once right after triggering a big import (so a retention
   check might be in-flight). It should close within a few seconds either
   way, never hang.
6. **If anything looks off**, the most useful thing to send is your
   `logscan.log` from around the time it happened, same as every other
   investigation in this project.
