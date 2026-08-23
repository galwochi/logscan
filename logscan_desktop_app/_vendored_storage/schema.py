"""
LogScan Storage & Index — SQLite schema (US-07)

Implements the "Storage & Index" component from the approved US-04
architecture doc (LogScan_US04_Architecture.docx, Section 2), confirmed to
use SQLite + FTS5 in US-03:

    Input:  Normalized Log Records from the Parser Layer / Normalizer (US-06)
    Output: persisted, queryable records -- full-text search over message/
            stack_trace/raw_line, plus filter by severity/source/format/time
    Responsibilities: persistence, full-text indexing, retention enforcement

Two tables:

  log_records      -- the row-store: every NormalizedLogRecord field,
                       one row per record, indexed on the columns the UI/
                       Detection Engine will filter on most (timestamp,
                       severity, source, format).

  log_records_fts   -- an FTS5 *external-content* virtual table over
                       (message, stack_trace, raw_line), backed by
                       log_records via content=/content_rowid= so the text
                       is stored once, not duplicated. Kept in sync with
                       triggers (AFTER INSERT / AFTER DELETE) rather than
                       application code remembering to update both tables --
                       that's the standard way to avoid the row-store and
                       the search index silently drifting apart.

Why FTS5 rather than LIKE '%...%' queries: US-01 confirmed a 30-second
search-latency budget, and this project's log volumes (up to 3GB single
files, up to 10 tailed sources) make substring LIKE scans too slow to rely
on at that scale. FTS5 is Python stdlib since 3.10 (no extra dependency,
matching the US-03 stack decision) and gives indexed full-text search with
ranking (bm25) essentially for free.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import time

__all__ = [
    "connect",
    "ensure_context_lines_index",
    "ensure_timestamp_index",
    "checkpoint_wal_truncate_with_retry",
    "SCHEMA_VERSION",
]

SCHEMA_VERSION = 1

logger = logging.getLogger("logscan.logscan_desktop_app._vendored_storage.schema")

# v4.9.4: if a database's WAL file is already at least this big by the time
# something OPENS a connection to it (as opposed to the size it grows DURING
# a single big insert, which search_service.py's own checkpoint already
# handles), checkpoint it immediately -- before the caller runs its first
# real query -- rather than leaving a slow-to-read database that way for an
# entire session. See _vendored_storage/__init__.py's fifth disclosed
# deviation for the real-world numbers (3.57GB db / 1.6GB WAL) that made
# this necessary: MainWindow's own startup queries were silently hanging
# behind that WAL, with no error and no window ever appearing.
_STARTUP_WAL_CHECKPOINT_THRESHOLD_BYTES = 10_000_000

# v4.9.35: real evidence of a race between this project's own two existing
# WAL-checkpoint mechanisms (the one right above, and search_service.py's
# post-large-insert one) and a concurrently ACTIVE reader. Gal reported
# (2026-08-19): "the app performance is much better with time to time
# glitches", then, asked to narrow it down: "UI hang for several seconds
# while searching/moving from tab to tab". His own logscan.log (pulled
# directly, read-only, via the connected device folder) showed the exact
# mechanism, not a guess:
#   2026-08-19 14:01:59 add_records: WAL checkpoint after large insert (busy=1, checkpointed -1/-1 pages) in 0.000s
#   2026-08-19 14:01:59 connect: startup WAL checkpoint (WAL was 188.1MB, busy=1, checkpointed -1/-1 pages)
#   2026-08-19 14:01:59 connect: startup WAL checkpoint (WAL was 188.1MB, busy=1, checkpointed -1/-1 pages)
#   2026-08-19 14:02:19 _run_search: full filter->search->render cycle took 52.176s   <-- WARNING
# -- and again a few minutes later:
#   2026-08-19 14:05:50 add_records: WAL checkpoint after large insert (busy=1, checkpointed -1/-1 pages) in 0.000s
#   2026-08-19 14:06:10 _run_search: full filter->search->render cycle took 28.088s   <-- WARNING
# -- and, from the prior day's session, a checkpoint that never got a
# chance to run at all until the WAL had grown to 3699.7MB, producing a
# whole session of 19-64s search/click delays.
#
# Root cause: `PRAGMA wal_checkpoint(TRUNCATE)` (used both here and in
# search_service.py's own post-large-insert checkpoint) returns a
# `busy=1` result -- WITHOUT raising an exception, and WITHOUT waiting on
# `_BUSY_TIMEOUT_SECONDS` the way an ordinary blocked read/write does --
# whenever another connection still holds an active read snapshot
# pointing at older WAL frames (e.g. a search that started moments
# earlier, or a UI rebuild read). Both existing checkpoint call sites
# tried exactly ONCE and gave up silently on busy=1, no matter how close
# the blocking reader was to finishing. The evidence above shows that gap
# directly: the very next opportunistic checkpoint attempt, seconds
# later, DID succeed (WAL back down to 17.7MB/118.3MB) -- the checkpoint
# was never actually stuck, it just never got a second chance while it
# still mattered, leaving the WAL bloated for however long the next big
# insert or app relaunch happened to be, and every read against a
# bloated WAL pays for reconciling the whole thing (the same mechanism
# already root-caused and partly fixed in v4.9.3/v4.9.4 -- this is that
# same class of bug, in the retry logic those fixes never added).
#
# Fix: a short, bounded retry loop, run from a background thread only
# (StoreWorker's own thread for the post-insert case; whichever thread
# calls connect() for the startup case -- never the UI thread, so an
# extra few seconds here costs nothing but a slightly longer background
# wait, same safety reasoning already established for
# `_BUSY_TIMEOUT_SECONDS`). Attempt count/delay chosen directly from the
# real evidence above, not an arbitrary guess: both real busy=1 cases in
# Gal's log resolved on their own within 2-3 real seconds (14:01:59 ->
# 14:02:02; 14:05:50 -> 14:05:52) -- 10 attempts * 0.5s = 5s of budget
# comfortably covers both observed cases with margin, without making a
# permanently-stuck case (e.g. a reader that never finishes) retry
# forever.
_CHECKPOINT_RETRY_ATTEMPTS = 10
_CHECKPOINT_RETRY_DELAY_SECONDS = 0.5


def checkpoint_wal_truncate_with_retry(conn: sqlite3.Connection, log_prefix: str) -> None:
    """Attempts `PRAGMA wal_checkpoint(TRUNCATE)`, retrying briefly if it
    comes back busy=1 (see the v4.9.35 comment above this module's retry
    constants for the real evidence that motivated this). Always
    non-fatal: an exception or a checkpoint that's still busy after every
    retry is logged and swallowed, exactly like both call sites already
    did before this existed -- a checkpoint that can't complete right now
    just means the WAL stays as it is until the next opportunity, never a
    failed store or a failed connect().

    `log_prefix` is folded into the log line so it's still obvious from
    logscan.log alone which caller triggered this (e.g. "connect: startup"
    vs. "add_records: post-insert"), matching the message shape both
    call sites already logged before this was factored out."""
    for attempt in range(1, _CHECKPOINT_RETRY_ATTEMPTS + 1):
        try:
            busy, log_pages, checkpointed_pages = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        except Exception:
            logger.warning("%s: WAL checkpoint failed (non-fatal)", log_prefix, exc_info=True)
            return
        if busy == 0:
            logger.info(
                "%s: WAL checkpoint succeeded on attempt %d/%d (checkpointed %d/%d pages)",
                log_prefix, attempt, _CHECKPOINT_RETRY_ATTEMPTS, checkpointed_pages, log_pages,
            )
            return
        logger.info(
            "%s: WAL checkpoint busy on attempt %d/%d (checkpointed %d/%d pages)%s",
            log_prefix, attempt, _CHECKPOINT_RETRY_ATTEMPTS, checkpointed_pages, log_pages,
            "" if attempt == _CHECKPOINT_RETRY_ATTEMPTS else " -- retrying",
        )
        if attempt < _CHECKPOINT_RETRY_ATTEMPTS:
            time.sleep(_CHECKPOINT_RETRY_DELAY_SECONDS)
    logger.warning(
        "%s: WAL checkpoint still busy after %d attempts (%.1fs total) -- leaving it for the next opportunity",
        log_prefix, _CHECKPOINT_RETRY_ATTEMPTS, _CHECKPOINT_RETRY_ATTEMPTS * _CHECKPOINT_RETRY_DELAY_SECONDS,
    )

# v4.9.11 (bumped again in v4.9.12): how long a NEW connection will wait for
# a lock held by another connection (e.g. a StoreWorker mid-commit) before
# giving up and raising `sqlite3.OperationalError: database is locked`,
# instead of Python's sqlite3 module default of only 5.0 seconds. See
# connect()'s own comment and _vendored_storage/__init__.py's sixth/seventh
# disclosed deviations for the real-world numbers that made this necessary.
#
# v4.9.12 update: after v4.9.11 shipped, Gal's very next real-world logscan.log
# showed this STILL wasn't always enough -- `add_records: stored 0/232707
# records in 121.159s` and `_run_search: full filter->search->render cycle
# took 134.324s` (which then genuinely failed with "database is locked" --
# 134s > the 120s this was set to). That session had Gal importing several
# 50MB+ files AND one 208MB file all at once, with the on-disk WAL growing to
# 373.4MB -- real contention, not just the redundant-PRAGMA cause fixed
# below. 300s is a large enough margin over the worst real number seen so
# far (121s) to stay ahead of realistic multi-file-at-once ingestion without
# being effectively unbounded. Still safe for the same reason 120s was: the
# UI thread never blocks on this wait (search runs on SearchWorker's
# background thread; stores run on StoreWorker's) -- a longer wait just
# means a longer "Searching..."/import-queue delay, never a frozen window.
_BUSY_TIMEOUT_SECONDS = 300.0

_DDL = """
CREATE TABLE IF NOT EXISTS log_records (
    rowid           INTEGER PRIMARY KEY,
    id              TEXT NOT NULL UNIQUE,
    timestamp       TEXT,              -- ISO 8601 or NULL (see US-06: never fabricated)
    severity        TEXT NOT NULL,     -- TRACE/DEBUG/INFO/WARN/ERROR/FATAL/UNKNOWN
    source          TEXT NOT NULL,     -- file_path of the originating source
    logger          TEXT,
    message         TEXT NOT NULL,
    stack_trace     TEXT,
    tags            TEXT NOT NULL,     -- JSON array
    raw_line        TEXT NOT NULL,
    format          TEXT NOT NULL,
    redacted_fields TEXT NOT NULL,     -- JSON array
    file_offset     INTEGER NOT NULL,
    line_number     INTEGER NOT NULL,
    ingested_at     REAL NOT NULL,     -- unix timestamp -- retention's age check uses this,
                                       -- not `timestamp`, since timestamp can be NULL/unparsed
                                       -- and ingested_at is always watcher-observed wall-clock time
    stored_at       REAL NOT NULL      -- unix timestamp this row was written -- audit/debug aid
);

CREATE INDEX IF NOT EXISTS idx_log_records_ingested_at ON log_records (ingested_at);
CREATE INDEX IF NOT EXISTS idx_log_records_severity     ON log_records (severity);
CREATE INDEX IF NOT EXISTS idx_log_records_source       ON log_records (source);
CREATE INDEX IF NOT EXISTS idx_log_records_format       ON log_records (format);

-- v4.9.14: idx_log_records_source_line (source, line_number) is
-- DELIBERATELY NOT created here -- see ensure_context_lines_index() below
-- for why (v4.9.13 put it here and it broke Gal's launch entirely).

-- v4.9.17: idx_log_records_timestamp (timestamp) is DELIBERATELY NOT
-- created here either, for the exact same reason -- see
-- ensure_timestamp_index() below.

CREATE VIRTUAL TABLE IF NOT EXISTS log_records_fts USING fts5(
    message, stack_trace, raw_line,
    content='log_records', content_rowid='rowid'
);

CREATE TRIGGER IF NOT EXISTS log_records_ai AFTER INSERT ON log_records BEGIN
    INSERT INTO log_records_fts(rowid, message, stack_trace, raw_line)
    VALUES (new.rowid, new.message, new.stack_trace, new.raw_line);
END;

CREATE TRIGGER IF NOT EXISTS log_records_ad AFTER DELETE ON log_records BEGIN
    INSERT INTO log_records_fts(log_records_fts, rowid, message, stack_trace, raw_line)
    VALUES ('delete', old.rowid, old.message, old.stack_trace, old.raw_line);
END;

CREATE TRIGGER IF NOT EXISTS log_records_au AFTER UPDATE ON log_records BEGIN
    INSERT INTO log_records_fts(log_records_fts, rowid, message, stack_trace, raw_line)
    VALUES ('delete', old.rowid, old.message, old.stack_trace, old.raw_line);
    INSERT INTO log_records_fts(rowid, message, stack_trace, raw_line)
    VALUES (new.rowid, new.message, new.stack_trace, new.raw_line);
END;

CREATE TABLE IF NOT EXISTS schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- US-16 (2026-08-16): alert rules (persisted config) + alerts (persisted
-- Triggered -> Acknowledged -> Resolved instances). Unlike
-- idx_log_records_source_line / idx_log_records_timestamp above, these
-- ARE safe to create unconditionally here, every connect() call, at any
-- database size: they are brand new, always-empty-until-used tables, not
-- an index being built over `log_records`' own potentially millions of
-- existing rows -- CREATE TABLE/INDEX IF NOT EXISTS on an empty table
-- costs nothing regardless of how large the REST of the database is
-- (same reasoning `schema_meta` above has always relied on).
CREATE TABLE IF NOT EXISTS alert_rules (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    rule_type        TEXT NOT NULL,   -- THRESHOLD / NEW_ERROR_TYPE / SPIKE / ABSENCE
    name             TEXT NOT NULL,
    enabled          INTEGER NOT NULL DEFAULT 1,
    params           TEXT NOT NULL,   -- JSON, shape depends on rule_type -- see alert_rules.py
    cooldown_minutes INTEGER NOT NULL DEFAULT 15
);

CREATE TABLE IF NOT EXISTS alerts (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    rule_id             INTEGER,      -- may outlive a deleted rule; not a FK on purpose (history stays readable)
    rule_type           TEXT NOT NULL,
    group_key           TEXT NOT NULL,   -- identifies "the same underlying condition" for cooldown grouping (AC3)
    title               TEXT NOT NULL,
    description         TEXT NOT NULL,
    meta                TEXT NOT NULL,   -- JSON, rule-type-specific details
    status              TEXT NOT NULL,   -- Triggered / Acknowledged / Resolved
    occurrence_count    INTEGER NOT NULL DEFAULT 1,
    first_triggered_at  REAL NOT NULL,   -- unix timestamp
    last_triggered_at   REAL NOT NULL,   -- unix timestamp -- bumped, not replaced, on a grouped re-trigger
    acknowledged_at     REAL,
    resolved_at         REAL
);

CREATE INDEX IF NOT EXISTS idx_alerts_group_key ON alerts (rule_id, group_key);
CREATE INDEX IF NOT EXISTS idx_alerts_status    ON alerts (status);
"""


def _checkpoint_if_wal_already_bloated(conn: sqlite3.Connection, db_path: str) -> None:
    """v4.9.4: run once, right after WAL mode is enabled, BEFORE the caller's
    first real query -- see this module's threshold constant and
    _vendored_storage/__init__.py's fifth disclosed deviation for why. Only
    looks at the WAL file that's already on disk from a PRIOR session/
    connection; a fresh/small WAL is left alone (this is not a substitute
    for search_service.py's own post-large-insert checkpoint, which handles
    WAL growth from the CURRENT session instead).

    v4.9.35: now retries on busy=1 via checkpoint_wal_truncate_with_retry()
    instead of trying exactly once -- see that function's own comment and
    this module's _CHECKPOINT_RETRY_ATTEMPTS comment for the real evidence
    (Gal's logscan.log) that motivated it. `wal_size` is still logged here
    (in the log line the retry helper doesn't have access to) so the real
    "how bloated was it" number stays visible the way it already was."""
    wal_path = f"{db_path}-wal"
    try:
        wal_size = os.path.getsize(wal_path)
    except OSError:
        return  # no WAL file yet (fresh database, or a ":memory:" db) -- nothing to do
    if wal_size < _STARTUP_WAL_CHECKPOINT_THRESHOLD_BYTES:
        return
    logger.info("connect: startup WAL checkpoint starting (WAL was %.1fMB)", wal_size / 1_000_000)
    checkpoint_wal_truncate_with_retry(conn, "connect: startup")


def connect(db_path: str) -> sqlite3.Connection:
    """Open (creating if needed) a LogScan storage database with the schema applied.

    `timeout=_BUSY_TIMEOUT_SECONDS` (v4.9.11, AC per Gal: "there is delay
    in log explorer while waiting for search results", investigated
    against a real logscan.log showing something worse than a delay --
    `SearchWorker: background search failed` /
    `sqlite3.OperationalError: database is locked`, right on the very
    first PRAGMA this function runs, every time a search's brand-new
    connection (see search_worker.py, v4.9.10) happened to open while a
    StoreWorker was mid-commit on a large file. Python's sqlite3 module
    defaults to only a 5.0s wait for a contended lock before raising --
    Gal's log showed exactly that: repeated `_run_search` failures each
    taking ~5.5-5.7s (5s default wait + overhead) and silently rendering
    as "0 matches" instead of a real result, every time a search landed
    inside a ~11-17s store window. Passing a much longer `timeout` here
    makes a new connection WAIT for the lock to clear and retry
    automatically instead of giving up almost immediately -- this is safe
    specifically because search now runs on its own background thread
    (v4.9.10): the UI stays fully responsive for however long this wait
    takes, so a longer wait costs nothing but a bit more delay before that
    one result arrives, in exchange for it arriving correct instead of
    wrong. Applies to every caller of connect() (SearchWorker, StoreWorker,
    StartupDetectionWorker, the main-thread SearchService) uniformly, not
    just the one that surfaced this."""
    conn = sqlite3.connect(db_path, timeout=_BUSY_TIMEOUT_SECONDS)
    conn.row_factory = sqlite3.Row
    # auto_vacuum=INCREMENTAL only takes effect on a database with no tables yet (or after a
    # full VACUUM) -- setting it here means retention deletions can later reclaim real disk
    # space via `PRAGMA incremental_vacuum` instead of just shrinking free space *inside* the
    # file (DELETE alone never returns pages to the OS on a rollback-journal/default db).
    #
    # v4.9.12 disclosed deviation (root cause of "database is locked", AC per
    # Gal: "we need more resilient solution for the db locks", confirmed via
    # his own PyCharm debugger screenshot showing a StoreWorker's brand-new
    # connection stuck AT THIS EXACT LINE): `PRAGMA auto_vacuum=INCREMENTAL`
    # is a SET, and SQLite treats setting the mode -- even to the value it's
    # ALREADY at -- as something that needs to wait for any concurrent
    # writer's lock, exactly like a real write would. Since connect() used to
    # run this unconditionally on every single call, EVERY search and EVERY
    # store was fighting over this same avoidable lock on every new
    # connection, even though auto_vacuum is a persistent, whole-database-
    # file setting that (after the very first connection ever made to a
    # given .db file) never actually needs changing again. Verified directly
    # (two real sqlite3 connections, one holding a BEGIN IMMEDIATE write
    # lock): re-running the SET while that lock is held blocks/times out
    # exactly like Gal's screenshot; reading the CURRENT value first (a
    # plain `PRAGMA auto_vacuum` query, no `=value`) returns instantly even
    # while the same lock is held, with zero wait. So: read first, and only
    # pay for the SET (and whatever brief wait it needs) on a genuinely
    # fresh/empty database -- i.e. at most once per .db file, ever, not once
    # per connection. This is the real fix for lock contention; the
    # generous `timeout=` above is now a safety net for genuine remaining
    # contention (actual concurrent writes), not a band-aid over this
    # entirely avoidable one.
    current_auto_vacuum = conn.execute("PRAGMA auto_vacuum").fetchone()[0]
    if current_auto_vacuum != 2:  # 2 == INCREMENTAL; 0 == NONE (the default on a fresh db)
        conn.execute("PRAGMA auto_vacuum=INCREMENTAL")
    conn.execute("PRAGMA journal_mode=WAL")   # readers (UI) don't block the writer (ingestion)
    conn.execute("PRAGMA foreign_keys=ON")
    _checkpoint_if_wal_already_bloated(conn, db_path)
    conn.executescript(_DDL)
    # v4.9.12: same avoidable-lock pattern as the auto_vacuum fix above, on
    # the very next line down from it -- `INSERT OR IGNORE` still has to
    # acquire the writer lock to even ATTEMPT the write, even though the
    # IGNORE means it will turn out to be a no-op on every connect() after
    # the very first one ever made against a given .db file (the
    # schema_version row, once written, never changes). Verified the same
    # way: with a concurrent writer holding the lock, this exact statement
    # blocked/timed out, while a plain SELECT to check first did not. Same
    # fix, same reasoning: check first (non-blocking), only pay for the
    # write (and whatever wait it needs) when the row is genuinely missing.
    row = conn.execute("SELECT 1 FROM schema_meta WHERE key = 'schema_version'").fetchone()
    if row is None:
        conn.execute(
            "INSERT OR IGNORE INTO schema_meta (key, value) VALUES ('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
    conn.commit()
    return conn


def ensure_context_lines_index(conn: sqlite3.Connection) -> None:
    """Builds `idx_log_records_source_line` (source, line_number) if it's
    not already there -- see explorer_view.py's `_context_lines_records()`
    and context_lines_worker.py for why this index exists (it's what makes
    a row click's "surrounding context" lookup fast against a huge
    database instead of a slow per-source scan+sort).

    v4.9.14 emergency fix: v4.9.13 originally created this index as a
    plain `CREATE INDEX IF NOT EXISTS` inside `_DDL`, run unconditionally
    from EVERY `connect()` call -- including the very first one, made
    synchronously on the main thread, before `MainWindow`'s window is even
    shown (`MainWindow.__init__` constructs `self.search_service =
    SearchService(db_path=db_path)` directly, not behind the `lazy=`
    deferral -- that flag only defers building Explorer/Issues/Alerts'
    VIEWS, not the SearchService/LogStore/connect() call itself). Building
    a brand-new index over an already-large table is real, unavoidable
    work -- proportional to table size -- and this ran BEFORE the window
    could appear, with no way to show progress or stay responsive while it
    happened. Confirmed as the exact cause of "the UI fails to open" via
    Gal's own traceback: a `KeyboardInterrupt` he sent while force-quitting
    a hung launch landed exactly on `conn.executescript(_DDL)` -- the
    statement that built this index. His WAL file alone had grown to
    1400.1MB by this point (a ~3x jump from the 500-600MB seen when this
    index was designed), so the standalone Linux benchmark used to justify
    "a one-time few-second pause" badly underestimated the real cost
    against his actual database, on his actual disk -- the exact same
    "sandbox is much faster than Gal's real Windows machine" trap this
    project has hit before (see v4.4's commit-timing writeup, among
    others).

    Fix: this function is now called ONLY from `ContextLinesWorker.run()`
    (context_lines_worker.py), which already runs on its own background
    QThread, consumed via a nested QEventLoop that keeps the window
    responsive for however long it takes -- the exact mechanism v4.9.13
    already built to keep a slow `context_lines()` query from freezing the
    window. Building the index there means: (1) it NEVER runs on the
    startup path, so it can never again block the window from appearing,
    at any database size; (2) the very first context_lines() lookup after
    upgrading still pays the one-time index-build cost, but off the main
    thread, the same way any other slow one-time operation in this app
    does. The existence check itself (`sqlite_master` lookup) is a cheap,
    near-instant read -- safe to run on every context_lines() call, same
    "read before you pay for a write" pattern as v4.9.12's auto_vacuum/
    schema_version fix."""
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_log_records_source_line'"
    ).fetchone()
    if exists is not None:
        return
    started = time.perf_counter()
    # v4.9.15: "IF NOT EXISTS" here too, not just the pre-check above --
    # two rows clicked quickly, before the index exists, can both pass the
    # pre-check and race on CREATE INDEX; the loser used to raise
    # "index already exists" (caught, but silently empty context for that
    # click). This makes the race harmless.
    conn.execute("CREATE INDEX IF NOT EXISTS idx_log_records_source_line ON log_records (source, line_number)")
    conn.commit()
    elapsed = time.perf_counter() - started
    logger.warning("ensure_context_lines_index: built idx_log_records_source_line in %.3fs", elapsed)


def ensure_timestamp_index(conn: sqlite3.Connection) -> None:
    """Builds `idx_log_records_timestamp` (timestamp) if it's not already
    there -- root-caused 2026-08-16 (v4.9.17) against Gal's report "Can't
    choose last hour logs or last 24 hours logs" (2026-08-16).

    Root cause: `log_records` has never had an index on `timestamp` --
    only `ingested_at`/`severity`/`source`/`format` (see `_DDL` above).
    `SearchService.time_bounds()` (`SELECT MIN(timestamp), MAX(timestamp)
    FROM log_records WHERE timestamp IS NOT NULL`) is called SYNCHRONOUSLY
    on the main/GUI thread every single time the time-range preset combo
    changes (`ExplorerView._preset_bounds()`, the ONLY caller of
    `time_bounds()` in this codebase) -- it is not one of the reads this
    project has already moved to a background thread. Without an index,
    that's a full table scan on every "Last 1 hour"/"Last 24 hours"/
    "Last 7 days" click. On the small databases used to build and test
    this feature that's instant; on Gal's real ~2.8 million record
    database it's real, proportional-to-table-size work run right on the
    thread that draws the window -- long enough to make the app appear to
    not respond to the click at all, exactly matching his report. (The
    time-filtered `search()` that follows a preset choice already runs on
    SearchWorker's own background thread -- v4.9.10 -- so it was never at
    risk of freezing the window; only the `time_bounds()` step was.)

    Fix follows the EXACT precedent set by `ensure_context_lines_index()`
    above, for the exact same reason (see
    test_context_lines_index_lazy_build.py's own history: putting a new
    `CREATE INDEX` directly in `_DDL` ran it unconditionally, synchronously,
    on `connect()`'s very first call -- before the window can even appear
    -- and that ONCE broke Gal's launch outright on a large database). So
    this index is, likewise, never part of `_DDL`: it's built lazily here,
    called from `StartupDetectionWorker.run()` (already a background
    QThread, already opens its own connection, already runs on every
    startup where `has_any_records()` is true) so the one-time cost of
    building it over Gal's existing data happens off the main thread,
    without ever blocking the window from appearing or responding. Once
    built, the index is a normal, permanent part of the on-disk database
    file -- every launch AFTER the first one post-upgrade starts with it
    already in place, so `time_bounds()` (and any future query that
    filters or sorts by `timestamp`) is fast from then on, every time."""
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_log_records_timestamp'"
    ).fetchone()
    if exists is not None:
        return
    started = time.perf_counter()
    # "IF NOT EXISTS" here too (not just the pre-check above) for the same
    # race-safety reason as ensure_context_lines_index()'s v4.9.15 fix --
    # two callers reaching this before either's CREATE INDEX commits
    # should both succeed harmlessly rather than one of them raising.
    conn.execute("CREATE INDEX IF NOT EXISTS idx_log_records_timestamp ON log_records (timestamp)")
    conn.commit()
    elapsed = time.perf_counter() - started
    logger.warning("ensure_timestamp_index: built idx_log_records_timestamp in %.3fs", elapsed)
