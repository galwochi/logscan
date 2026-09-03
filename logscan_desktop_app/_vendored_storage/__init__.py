"""Vendored, mostly byte-for-byte copy of US-07's Storage & Index package
(`logscan_storage`), as read from its own project package on 2026-08-12 --
same reason `_vendored_ingestion/` exists (see that package's __init__.py).

One deliberate, disclosed deviation (added 2026-08-12, after Gal reported
the UI going "Not Responding" again while adding a 51MB file):
`store.py`'s `LogStore.insert_many()` no longer calls `insert()` once per
record. `insert()` itself is untouched and still commits after every row
(fine for a one-off insert) -- but `insert_many()` is what the app
actually calls for a whole ingested file's worth of records at once
(`search_service.SearchService.add_records()`), and one commit per row
there meant ~150,000 synchronous disk flushes for a real 51MB file,
called from the UI thread, which is what re-froze the app. `insert_many()`
now shares a new `_insert_row()` helper with `insert()` (same INSERT OR
IGNORE statement, no per-row commit) and commits exactly once for the
whole batch. Return value and dedup semantics are unchanged -- this is a
performance-only change to commit granularity, not a behavior change.

A second deliberate, disclosed deviation (added 2026-08-12, after Gal hit
an `OverflowError: Python int too large to convert to SQLite INTEGER`
traceback that crashed a whole file's ingest partway through): `store.py`'s
`_insert_row()` now catches `OverflowError`/`sqlite3.Error` around the
single INSERT statement, logs a warning naming the offending record, and
returns False (treated the same as a duplicate -- skipped, not stored)
instead of letting the exception propagate. Previously, one row with a
`file_offset`/`line_number` outside SQLite's signed-64-bit INTEGER range
took the entire batch down with it -- `insert_many()` -> `add_records()`
-> `_on_worker_finished()` -- which left the Add Logs progress bar stuck
mid-"Saving..." and never advanced to the next queued file: from the
user's side, indistinguishable from a real freeze. See that method's own
comment for the full writeup, and note this fix is layered on TOP of the
insert_many() batching fix above, not a replacement for it.

A third deliberate, disclosed deviation (added 2026-08-12, same day, after
Gal sent a real `logscan.log` proving the FIRST deviation above wasn't
actually enough on his machine): `insert_many()` now takes optional
`on_progress`/`progress_every` parameters. The real log showed
add_logs_view.py's old chunking approach (calling `add_records()` -- and
so `insert_many()`, and so a commit -- once per 5,000-record chunk) meant
each chunk's own commit alone took 1.6 to 6.5 SECONDS on Gal's real
machine, ~30 times back to back for one ~150,000-record file. The commit-
batching fix above was real and correct (ONE commit instead of 150,000),
just not granular enough once "one commit per whole file" got re-split
into "one commit per 5,000-record piece" one layer up, in the UI code.
`on_progress` lets a caller pump the Qt event loop every `progress_every`
records DURING a single still-one-commit `insert_many()` call, so
add_logs_view.py can now call `add_records()` exactly ONCE per file
(exactly one fsync, matching the original fix's intent) while still
updating the progress label and staying responsive throughout. Default
`on_progress=None` preserves the exact prior behavior/commit count when
not used. See that parameter's own docstring, and add_logs_view.py's
`_STORE_PROGRESS_EVERY` comment, for the full writeup with real numbers
from Gal's log.

A fourth deliberate, disclosed deviation (added 2026-08-12, same day):
`insert_many()` now also takes an optional `should_cancel` parameter,
checked at the same checkpoints as `on_progress`. Real numbers from
Gal's machine showed WHY this matters: a 208MB/~1,000,000-record file
took 4.5 MINUTES to store (his per-record throughput is roughly 100x
slower than this project's own dev sandbox -- see "Found it for real
this time" in the README for the full numbers), and Cancel was
completely disabled for the whole store phase, meaning that 4.5 minutes
was uninterruptible. If `should_cancel()` returns True, the loop stops
and commits whatever was already inserted -- KEPT, not rolled back (see
that parameter's own docstring for why: throwing away minutes of real
work would be worse than a partially-stored file, and the existing
id-based dedup means re-adding the same file later only picks up the
records that didn't make it in yet).

A fifth deliberate, disclosed deviation (added 2026-08-13, v4.9.4): after
v4.9.3 shipped (checkpointing the WAL after any single insert of 50,000+
records, INSIDE a running session -- see search_service.py), Gal reported
the app going completely silent on launch: no error, no crash, just no
window ever appearing, four separate attempts. His `~/.logscan/` folder
showed why: `logscan.db` had grown to 3.57GB and `logscan.db-wal` (the WAL
file) had grown to 1.6GB, left over from BEFORE v4.9.3 existed --
`MainWindow.__init__()` synchronously queries this database while building
its views, and with a 1.6GB WAL still sitting there un-checkpointed, that
first query alone was taking so long the window never got a chance to
show at all. v4.9.3's fix only runs mid-session, after a large insert
completes; it does nothing for WAL bloat that already existed when the app
starts up, and does nothing if the app never gets far enough to run an
insert. Fixed: `schema.connect()` now checks the WAL file's size
immediately after opening the connection (before the schema/DDL or
anything else runs) and, if it's 10MB or larger, runs the same
`PRAGMA wal_checkpoint(TRUNCATE)` right there -- so ANY connection opened
against a bloated database (app startup, not just a large in-session
insert) gets the WAL cleaned up before the app does its first real read.
Wrapped in `try/except` exactly like v4.9.3's version: a checkpoint that
fails (e.g. another process still has the file open) is logged as a
warning, not fatal -- `connect()` still returns a working connection
either way, just possibly still slow until whatever's holding the lock
lets go.

A sixth deliberate, disclosed deviation (added 2026-08-16, v4.9.11): after
v4.9.10 moved Log Explorer's search() onto its own background thread
(search_worker.py), Gal reported "there is delay in log explorer while
waiting for search results" -- and his real logscan.log showed something
worse than a delay: repeated
`SearchWorker: background search failed -- sqlite3.OperationalError:
database is locked`, right on `connect()`'s very first PRAGMA statement,
every time a search's brand-new connection happened to open while a
StoreWorker was mid-commit on a large file (confirmed: each failure
logged taking ~5.5-5.7s, and landed inside an 11-17s `add_records()`
storing window in the same log). Root cause: Python's sqlite3 module
defaults to only a 5.0-second wait for a contended lock before raising --
fine when only one write-ish connection existed at a time (before
v4.9.10, search was synchronous and never overlapped a store), a real
liability now that a fresh SearchWorker connection can open at any moment
while a store is still running. Fixed: `connect()` now passes a much
longer `timeout` (120s, chosen against the largest real single-file store
duration on record so far, 83.0s) to `sqlite3.connect()`, so a new
connection WAITS for the lock to clear and retries automatically instead
of failing almost immediately. Safe specifically because search now runs
off the UI thread (v4.9.10) -- the window stays fully responsive for
however long this wait takes, so a longer wait costs a bit more delay
before that one result arrives, in exchange for it being CORRECT instead
of silently wrong (an empty "0 matches" result that looked like a real
answer). Applies uniformly to every caller of connect() (SearchWorker,
StoreWorker, StartupDetectionWorker, the main-thread SearchService), not
just the one that surfaced this.

A seventh deliberate, disclosed deviation (added 2026-08-19, US-40, the
large-file/conn.log streaming-ingestion fix): `store.py`'s `LogStore`
gained one brand-new method, `retag_source_as_reference_file()`. This is
purely ADDITIVE -- every existing method (`insert()`, `insert_many()`,
`search()`, etc.) is completely unchanged. It exists because the new
streaming ingest path (see `ingest_pipeline.py`'s own US-40 update)
processes a file in bounded chunks rather than holding the whole file's
records in memory, which means it can no longer do the existing
all-or-nothing "was every record in this file unrecognized" check inline
before returning (that check needs every record from the file available
at once, which streaming mode deliberately never has). This new method
lets the caller (IngestWorker) apply the exact same "reference_file" tag
after the fact instead, via one scoped, idempotent SQL UPDATE using
SQLite's built-in JSON1 functions -- see that method's own docstring for
the full reasoning.

Everything else in this package (store.py, and the rest of schema.py) is
untouched.

An eighth deliberate, disclosed deviation (added 2026-08-24, v4.9.72 --
missed here at the time, backfilled into this list now): `schema.py`'s
`connect()` gained the FTS5 `automerge` tuning fix (a persistent,
whole-database-file config write, same read-first-write-once idiom as
the auto_vacuum/schema_version checks already in this function) -- see
that fix's own extensive comment right above `_FTS_AUTOMERGE_TARGET` in
schema.py for the full root cause (periodic multi-second CPU-bound FTS5
segment-merge spikes during Gal's real ~2.7GB Zeek conn.log import) and
benchmark evidence.

A ninth deliberate, disclosed deviation (added 2026-08-24, same day):
`connect()` also gained a new `check_wal_bloat: bool = True` parameter --
purely additive, default preserves the exact prior (always-checkpoint)
behavior. Lets the four PURE-READ, opened-and-closed-every-UI-action
workers (search_worker.py, context_lines_worker.py,
distinct_sources_worker.py, ranked_issues_worker.py) pass `False`,
avoiding a real, evidenced WAL-checkpoint collision against
`add_records()`'s own concurrent post-insert checkpoint during a live
import -- see `connect()`'s own docstring for the full writeup.

A tenth deliberate, disclosed deviation (added 2026-08-24, v4.9.73, AC
per Gal, "please proceed with the fixes" -- one of four deferred items
from a live-monitored session of his real ~2.7GB Zeek conn.log import):
fixes the `severity:N/A or severity:unknown` search slowdown (his own
default Log Explorer view; real logscan.log showed this growing from
4.1s to 174s+ as his live import grew the table past ~5.8M rows).
`store.py`'s `LogStore` gained a new, real, indexed `is_reference_file`
column on `log_records` -- purely additive, every existing column/method
unchanged. `connect()` now unconditionally (but cheaply -- an O(1)
metadata-only `ALTER TABLE ... ADD COLUMN`, safe on the startup path)
ensures the column exists; the expensive one-time backfill (existing
rows) and index build stay lazy, in schema.py's new
`ensure_reference_file_index()`, called only from background-thread
workers -- same "never run an O(n) operation synchronously on the
startup path" precedent v4.9.14/v4.9.17 already established for
`idx_log_records_source_line`/`idx_log_records_timestamp`.
`store.py`'s `_insert_row()` and `retag_source_as_reference_file()` both
keep the new column in sync at write time. See `ensure_reference_file_
index()`'s own docstring (schema.py) and `_vendored_query/compiler.py`'s
`_REFERENCE_FILE_TAG_SQL` comment for the full root cause (an
`EXISTS(json_each(tags))` predicate can never be indexed, which poisoned
an otherwise-indexed OR into a full table scan) and the one disclosed,
self-correcting gap this fix carries (a brief post-upgrade window before
the one-time backfill completes).

Everything else in this package (store.py, and the rest of schema.py) is
untouched.

Do not hand-edit these files further without disclosing it here the same
way. Re-vendor from `logscan_storage` rather than patching these copies
independently if the schema/store API changes upstream -- if you do,
carry all ten fixes above forward, since upstream US-07 does not have
any of them yet. See `search_service.py` for the thin app-level wrapper
that actually uses this (same pattern as `ingest_pipeline.py` wrapping
`_vendored_ingestion/`).
"""

from .schema import connect, SCHEMA_VERSION
from .store import LogStore, RetentionResult

__all__ = ["connect", "SCHEMA_VERSION", "LogStore", "RetentionResult"]
