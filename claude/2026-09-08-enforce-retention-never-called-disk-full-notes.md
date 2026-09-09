# 2026-09-08 -- enforce_retention() is fully built but never called anywhere: real disk-full incident tonight

## What Gal's new ~5-hour log shows

New `logscan.log` covering 16:04:08 -> 22:01:19 (717 `insert_many` samples
across ~5 real hours of continuous importing from
`C:/Users/galwo/OneDrive/Documents/Log_examples/`). At the very end:

```
2026-09-08 21:02:50 ERROR [Dummy-205] logscan.logscan_desktop_app.ingest_worker:
  Ingest stopped: C:/Users/galwo/OneDrive/Documents/Log_examples/HDFS_v1.zip
  after 16994.94s -- disk is full (pausing the whole import queue)
```

**The good news first:** this is exactly the behavior `DiskFullError`
was designed to produce (see `store.py`'s own docstring, shipped
2026-09-05) -- one clear ERROR line, the whole import queue paused
cleanly, no silent per-record skipping, no crash. That part of this
project's prior work held up correctly under a genuine real-world
disk-full event. Gal came back ~58 minutes later (22:00:45) and resumed
queueing more files -- so this didn't lose data or corrupt anything.

## Why the disk filled up in the first place: `enforce_retention()` has zero callers

`LogStore.enforce_retention()` (`store.py`, confirmed by reading the
class docstring) implements a "hard, non-configurable" policy per this
project's own US-01 decision: delete records older than 30 days, OR
delete oldest-first whenever free disk space drops below 5GB
(`MIN_FREE_DISK_BYTES`), whichever fires. It's fully implemented,
tested, exported (`RetentionResult`/`LogStore` in
`_vendored_storage/__init__.py`'s `__all__`) -- and, confirmed by
grepping the entire application source tree:

```
$ grep -rln "enforce_retention" --include="*.py" .
./logscan_desktop_app/_vendored_storage/store.py
```

**Zero callers outside the file that defines it.** Not from a startup
hook, not from a periodic `QTimer`, not from the ingest worker, not from
`search_service.py` (its own "retention" mentions are just a comment
about aged-out sources, not a call). This is fully-built, tested
functionality that the actual running app never invokes. Practically:
nothing in LogScan has EVER freed disk space on its own, on any of
Gal's machines, at any point -- the 5GB-free-disk safety net this
project's own architecture calls "hard, non-configurable" is dead code
from the user's perspective.

Tonight's incident is the direct, predictable consequence: a ~5-hour
continuous import (HDFS_v1.zip alone ran 16994.94s -- ~4.7 hours --
before hitting the wall) had nothing checking free disk space or
deleting anything old along the way, so the database just grew until
the OS genuinely ran out of room. This isn't a rare edge case -- it's
guaranteed to eventually happen to anyone who imports enough data,
exactly as it did here.

## Secondary, likely-related finding: performance degraded over the session

The same 717 samples show two patterns not present in the earlier
(shorter) investigation:

1. **A new commit-dominant population.** Earlier: 52/52 samples were
   row_inserts-dominant. Tonight: 556/717 (77.5%) still row_inserts-
   dominant, but 161/717 (22.5%) are now commit-dominant, with the 10
   worst commit times running 58.7s-98.6s (!) -- e.g. `18:17:00 ...
   row_inserts=11.919s commit=98.600s`.
2. **A climbing baseline.** Splitting the session into 10 equal time
   buckets, median row_inserts cost rises from ~520-580us/row in the
   first ~70% of the session to ~760-780us/row in the last two buckets
   (worst-case tails climbing from ~1-2ms/row to 4-4.7ms/row).

Both point the same direction: as the disk filled up over those ~5
hours (with nothing ever reclaiming space), both the row-insert loop
and -- especially -- the WAL commit got progressively slower, right up
until the literal `disk is full` error. This is a plausible, additional
real-world cost of the same root cause above (never-run retention), on
top of the GIL-contention mechanism already confirmed in
`2026-09-08-insert-many-row-insert-loop-root-cause-confirmed.md` --
not yet proven to the same rigor (no direct free-space reading is
logged anywhere to correlate against), but consistent with well-known
NTFS/SQLite behavior as free space gets scarce, and flagged as such
rather than claimed as certain.

## Recommended fix (not yet shipped -- needs Gal's go-ahead)

Wire `LogStore.enforce_retention()` into the app somewhere it will
actually run during normal use. Concrete options, roughly in order of
how directly they address tonight's incident:

1. **Opportunistic, during ingest:** check free disk space (Gal's own
   `_disk_free_bytes_fn`) at the same `progress_every` checkpoints
   `insert_many()` already uses for `on_progress`/`should_cancel`, and
   call `enforce_retention()` proactively once it drops within some
   margin of `MIN_FREE_DISK_BYTES` -- catches exactly the "one very
   long continuous import slowly fills the disk" case that bit Gal
   tonight, without needing a UI timer at all.
2. **Periodic background timer:** a `QTimer` (app-lifetime, e.g. every
   N minutes) that calls `enforce_retention()` off the main thread --
   covers the case even when nothing is actively importing (e.g. the
   30-day age cutoff, which has nothing to do with active ingest).
3. **Both** -- (1) for the active-import case, (2) as a backstop for
   long-running idle sessions. This matches the "hard,
   non-configurable" framing already established for this policy: it
   should genuinely always be running, not just theoretically available.

Trade-off to flag explicitly, same as any retention/deletion feature:
this WILL delete Gal's own real log data (oldest-first, or anything
past 30 days) once wired in -- worth his explicit confirmation on
timing/placement before it ships, given it's destructive by design
(unlike the GIL-contention fix from the other doc, which only changes
UI refresh timing).

## Status

Confirmed via direct source-tree grep (zero callers) + a real production
incident tonight. No code changed yet -- needs Gal's sign-off on where
to wire `enforce_retention()` in before implementing, given it deletes
real data.

## Test steps (for Gal)

1. No update needed yet -- nothing has shipped from this stage.
2. Confirm: how much free disk space do you have available now (after
   tonight's pause)? If you're still near the 5GB `MIN_FREE_DISK_BYTES`
   threshold, importing more before a fix ships risks hitting the same
   wall again -- worth knowing before you resume the 154-182 files still
   queued.
3. Confirm which of the three wiring options above you'd prefer (or a
   different one) -- once you say go-ahead, this ships with its own new
   tests (confirming `enforce_retention()` actually gets called at the
   right moments) and its own test steps, same as every other change in
   this project.
