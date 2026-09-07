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
import threading
import time
from typing import Dict

__all__ = [
    "connect",
    "ensure_context_lines_index",
    "ensure_timestamp_index",
    "ensure_reference_file_index",
    "ensure_source_counts_backfilled",
    "ensure_severity_counts_backfilled",
    "ensure_timestamp_fallback_index",
    "ensure_own_log_index",
    "ensure_source_timestamp_index",
    "ensure_query_planner_stats",
    "ensure_absence_alert_index",
    "checkpoint_wal_truncate_with_retry",
    "SCHEMA_VERSION",
]

SCHEMA_VERSION = 1

logger = logging.getLogger("logscan.logscan_desktop_app._vendored_storage.schema")

# v4.9.72 (2026-08-24, Gal: "still slow storing", reported repeatedly
# against LIVE py-spy dumps showing `insert_many` as (active) -- CPU-bound,
# not (idle)/disk-blocked -- during his real ~2.7GB Zeek conn.log import).
#
# Root cause, isolated via a controlled benchmark (same schema -- same 6
# indexes, same `log_records_fts` FTS5 table + AFTER-INSERT triggers -- and
# the same 20,000-row chunk size as the real ingest path): the periodic
# 13-17s store spikes riding on top of a steadier ~7-11s baseline are FTS5
# "automerge" events. FTS5 writes to append-only internal segments; once 4+
# accumulate (SQLite's own default automerge threshold), it automatically
# merges them -- real, CPU-bound work bunched into whichever single
# `insert_many()` call happens to trigger it. Raising the threshold to 16
# eliminated every >3s spike over a 1,000,000-row benchmark run (vs. one
# clear 4.47s spike at the default of 4), with no measurable change to
# steady-state chunk cost. Also tried: a much bigger `cache_size` + `mmap_size`
# (no meaningful effect -- this cost is CPU-bound tokenization/merge work,
# not disk-cache-bound) and a *lower* automerge (1 -- made things worse,
# merging on almost every commit instead of batching it).
#
# This is safe to change, unlike a fix that touches what's indexed: automerge
# only controls *when* FTS5 tidies up its internal segments, never what's in
# them -- every row stays exactly as searchable as before. It also doesn't
# help the FTS5 tokenization cost itself (real, unavoidable per-insert work
# for full-text indexing at this scale) -- only the periodic merge spikes
# layered on top of it.
_FTS_AUTOMERGE_TARGET = 16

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


def checkpoint_wal_truncate_with_retry(conn: sqlite3.Connection, log_prefix: str, mode: str = "TRUNCATE") -> None:
    """Attempts `PRAGMA wal_checkpoint(<mode>)`, retrying briefly if it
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
    call sites already logged before this was factored out.

    `mode` (2026-09-08, v4.9.152, Gal: "go ahead" after real evidence --
    see `_checkpoint_if_wal_already_bloated()`'s own updated comment for
    the full incident): defaults to "TRUNCATE" (the original, unchanged
    behavior for `search_service.py`'s post-large-insert call site, which
    deliberately wants to reclaim on-disk WAL space after a big write).
    `_checkpoint_if_wal_already_bloated()` now passes "PASSIVE" instead.
    The difference that matters here: TRUNCATE (and RESTART) can BLOCK
    for as long as it takes every other connection to release its WAL
    read snapshot before it's willing to reset the file -- confirmed
    directly in Gal's own logscan.log as a single `PRAGMA
    wal_checkpoint(TRUNCATE)` call sitting for 136.5 real seconds (and,
    in a worse case the same session, contributing to a `sqlite3.
    OperationalError: database is locked` elsewhere once contention got
    severe enough to exceed even this app's generous 300s busy-timeout
    ceiling). PASSIVE never blocks -- it checkpoints whatever frames it
    can right now without forcing any reader out, and returns
    immediately either way (busy=1 just means "not everything was
    checkpointed this attempt", not "still waiting"), so the worst case
    for the startup/new-ingest path is now this function's own existing
    retry budget (10 attempts * 0.5s = 5s) instead of an unbounded
    SQLite-internal wait. The tradeoff: PASSIVE never truncates the
    on-disk `-wal` file size the way TRUNCATE does, so a `-wal` file that
    grew large can stay large on disk via this path alone -- every
    checkpoint actually observed in Gal's logs this whole investigation
    reported 0 real pages to checkpoint anyway (SQLite's own automatic
    checkpointing had already done the real work), so this trades away a
    file-size cosmetic this path was mostly failing to achieve anyway
    (see the same comment above) in exchange for eliminating a real,
    evidenced multi-minute stall. `search_service.py`'s own post-insert
    TRUNCATE checkpoint is unchanged and still attempts to reclaim disk
    space after large inserts."""
    for attempt in range(1, _CHECKPOINT_RETRY_ATTEMPTS + 1):
        try:
            busy, log_pages, checkpointed_pages = conn.execute(f"PRAGMA wal_checkpoint({mode})").fetchone()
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

-- v4.9.73: is_reference_file (and idx_log_records_is_reference_file) are
-- DELIBERATELY NOT added/created here either, for the exact same reason --
-- see ensure_reference_file_index() below. Unlike the two above, this one
-- also needs an ALTER TABLE + one-time backfill UPDATE over Gal's existing
-- rows before the index can even be built, so it's an even worse fit for
-- connect()'s synchronous startup path.

-- US-77 (2026-09-02): is_timestamp_fallback (and its index) is the exact
-- same shape/reason as is_reference_file just above -- see
-- ensure_timestamp_fallback_index() below.

-- US-80 (2026-09-02): idx_log_records_source_timestamp (source,
-- timestamp) is DELIBERATELY NOT created here either, same reason as
-- idx_log_records_timestamp above -- see ensure_source_timestamp_index()
-- below.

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

-- US-84 (2026-09-03): a small, always-in-sync summary table for
-- SearchService.top_sources() -- one row per DISTINCT source, kept
-- current by the two triggers just below rather than recomputed with a
-- GROUP BY/COUNT(*) over the whole of log_records on every Dashboard
-- rebuild. See ensure_source_counts_backfilled() below for the full
-- root-cause/evidence writeup (a live py-spy dump + logscan.log caught
-- top_sources() itself taking 46.888s, then 70.492s, climbing as Gal's
-- database grew -- disproving that method's own prior "scales with
-- distinct sources, not total record count" docstring claim) and for why
-- this CREATE TABLE/CREATE TRIGGER trio is safe to run unconditionally,
-- every connect() call, at any database size -- same reasoning as
-- log_records_fts's own triggers just above and alert_rules/alerts
-- further below: a brand-new/already-existing table or trigger costs
-- nothing regardless of how large log_records already is. The one
-- genuinely expensive part -- backfilling counts for rows that existed
-- before this table did -- is deliberately NOT here; see
-- ensure_source_counts_backfilled()'s own docstring.
CREATE TABLE IF NOT EXISTS source_counts (
    source TEXT PRIMARY KEY,
    cnt    INTEGER NOT NULL DEFAULT 0
);

-- No AFTER UPDATE trigger: nothing in this codebase ever UPDATEs
-- log_records.source once a row is stored (confirmed by inspection --
-- the only writes to existing rows are store.py's
-- retag_source_as_reference_file()/schema.py's three backfill UPDATEs,
-- none of which touch the `source` column), so INSERT/DELETE are the
-- only two events that can ever change a source's count.
CREATE TRIGGER IF NOT EXISTS log_records_source_count_ai AFTER INSERT ON log_records BEGIN
    INSERT INTO source_counts (source, cnt) VALUES (new.source, 1)
        ON CONFLICT(source) DO UPDATE SET cnt = cnt + 1;
END;

CREATE TRIGGER IF NOT EXISTS log_records_source_count_ad AFTER DELETE ON log_records BEGIN
    UPDATE source_counts SET cnt = cnt - 1 WHERE source = old.source;
END;

-- v4.9.139: a small, always-in-sync summary table for
-- SearchService.timestamps_for_volume()/records_for_detection() -- one row
-- per DISTINCT severity value (typically TRACE/DEBUG/INFO/WARN/ERROR/
-- FATAL/UNKNOWN, so at most a handful of rows), kept current by the two
-- triggers just below rather than requiring a `COUNT(*)` over log_records
-- to know how selective a `severities=` filter actually is. See
-- ensure_severity_counts_backfilled() below for the full root-cause/
-- evidence writeup (a real logscan.log from Gal's machine caught
-- timestamps_for_volume(severities=('ERROR','FATAL')) taking 1625.824s --
-- SUM(cnt) FROM severity_counts is what lets those two methods tell,
-- cheaply, whether the requested severities are rare enough that scanning
-- log_records via idx_log_records_severity beats walking
-- idx_log_records_timestamp to the very end looking for matches that
-- barely exist). Same "brand-new table/trigger costs nothing regardless
-- of log_records size" reasoning as source_counts just above -- safe to
-- create unconditionally, every connect() call, at any database size.
CREATE TABLE IF NOT EXISTS severity_counts (
    severity TEXT PRIMARY KEY,
    cnt      INTEGER NOT NULL DEFAULT 0
);

-- No AFTER UPDATE trigger: nothing in this codebase ever UPDATEs
-- log_records.severity once a row is stored (confirmed by inspection,
-- same check as source_counts's own comment above), so INSERT/DELETE are
-- the only two events that can ever change a severity's count.
CREATE TRIGGER IF NOT EXISTS log_records_severity_count_ai AFTER INSERT ON log_records BEGIN
    INSERT INTO severity_counts (severity, cnt) VALUES (new.severity, 1)
        ON CONFLICT(severity) DO UPDATE SET cnt = cnt + 1;
END;

CREATE TRIGGER IF NOT EXISTS log_records_severity_count_ad AFTER DELETE ON log_records BEGIN
    UPDATE severity_counts SET cnt = cnt - 1 WHERE severity = old.severity;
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
    "how bloated was it" number stays visible the way it already was.

    v4.9.152 (2026-09-08): now passes mode="PASSIVE" -- see
    checkpoint_wal_truncate_with_retry()'s own updated comment for the
    full real-evidence writeup (a 136.5s single-call stall, and a
    `sqlite3.OperationalError: database is locked` elsewhere in the same
    session once contention got severe enough). This call site is the
    one that runs on every new connect() with a bloated WAL on disk --
    at app startup, and at the start of every new file's ingest -- so a
    multi-minute block here was landing directly in the middle of normal
    use, not some rare edge case. Gal confirmed via real evidence and
    said to go ahead."""
    wal_path = f"{db_path}-wal"
    try:
        wal_size = os.path.getsize(wal_path)
    except OSError:
        return  # no WAL file yet (fresh database, or a ":memory:" db) -- nothing to do
    if wal_size < _STARTUP_WAL_CHECKPOINT_THRESHOLD_BYTES:
        return
    logger.info("connect: startup WAL checkpoint starting (WAL was %.1fMB)", wal_size / 1_000_000)
    checkpoint_wal_truncate_with_retry(conn, "connect: startup", mode="PASSIVE")


def connect(db_path: str, check_wal_bloat: bool = True) -> sqlite3.Connection:
    """Open (creating if needed) a LogScan storage database with the schema applied.

    `check_wal_bloat` (2026-08-24, Gal: "still looking slow" -- a real,
    live 2.72GB conn.log ingest, with logscan.log showing repeated
    "WAL checkpoint busy on attempt N/10 -- retrying" storms directly
    overlapping search/context_lines calls, plus `search: 603/617 matches
    in 13.914s` and `_run_search: ... took 25.696s`/`28.206s` outliers).
    Defaults to True -- EXACTLY the pre-existing, unconditional behavior
    this function has always had (see `_checkpoint_if_wal_already_bloated`'s
    own v4.9.4/v4.9.35 history above for why it exists and matters).

    The new `False` path is for one specific, narrow case: a short-lived
    connection opened and closed within a single read-only UI operation
    (a search, a context_lines lookup, a distinct-sources/ranked-issues
    fetch) DURING an already-running session. For that case, checkpointing
    a possibly-bloated WAL on connect is doing someone else's job -- it's
    search_service.add_records()'s own post-insert checkpoint (the
    v4.9.67 fix) that is actually responsible for keeping the WAL bounded
    during an active ingest, and it already does so periodically,
    independent of how many read-only connections happen to open in the
    meantime. A read-only connection re-checking "is the WAL already
    bloated?" on every single search, on top of that, buys nothing --
    WAL-mode reads work correctly at any WAL size, bloated or not -- while
    genuinely risking exactly the contention Gal's log shows directly:
    this checkpoint racing against add_records()'s own concurrent
    checkpoint attempt, both landing on `PRAGMA wal_checkpoint(TRUNCATE)`
    at close to the same moment, each making the other retry (see the
    "busy on attempt N/10" sequences in schema.py's own retry helper).
    Confirmed directly against this exact session's own logscan.log:
    every "connect: startup" checkpoint in the calm,
    non-contended windows returned `checkpointed 0/0 pages` (i.e. genuinely
    free -- SQLite's own default auto-checkpoint had already done the
    real work), while the ONLY expensive ones (up to several retries, over
    a second of wall-clock) coincided exactly with add_records()'s own
    concurrent post-insert checkpoint -- i.e. this mechanism was
    contending with itself, at zero benefit to the read-only caller that
    triggered it.

    Deliberately still True (unchanged) for: the app's real startup
    connection (`MainWindow.__init__`'s `self.search_service`) -- the
    ORIGINAL v4.9.4 scenario this exists for, a WAL left bloated from a
    PRIOR session, caught at the next launch, before anything else has a
    chance to keep it in check; and the long-lived ingest connection
    (`ingest_worker.py`'s own `SearchService`, `store_worker.py`'s) -- a
    new file import genuinely is a good moment to proactively check WAL
    health once, at the start of a new unit of real write work, same
    reasoning as the original design. Only the four PURE-READ, opened-
    and-closed-every-single-UI-action workers (search_worker.py,
    context_lines_worker.py, distinct_sources_worker.py,
    ranked_issues_worker.py) pass False -- see each of their own
    `SearchService(...)` call sites for this same comment, cross-referenced.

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
    just the one that surfaced this.

    v4.9.150 (2026-09-07, real evidence -- Gal's own logscan.log, AC "add
    logging first, don't guess"): `SearchWorker: SearchService()
    construction took` (v4.9.148's own diagnostic) has twice now logged a
    genuinely large number -- 12.324s and 28.285s -- each one ending
    almost exactly when a CONCURRENT `add_records()` 20,000-row insert
    (a real, long-held-open write transaction -- insert_many() only
    commits once, at the very end) finished. That's a real, converging
    signal that SOMETHING inside this function blocks behind a
    concurrent writer, on Gal's real machine, even with
    `check_wal_bloat=False` (which already rules out
    `_checkpoint_if_wal_already_bloated()` below as the cause for these
    four pure-read callers).

    Checked, not guessed, against every candidate this function's own
    history already flags as capable of exactly this (`PRAGMA
    auto_vacuum=INCREMENTAL`/v4.9.12, the automerge INSERT/v4.9.72, the
    schema_version INSERT/v4.9.12) -- all three are already read-first
    guarded and, on an established database like Gal's, should be
    skipped entirely. Benchmarked directly against this real function
    (not a guess): a genuine held-open writer transaction (real
    `LogStore.insert_many()`-shape, via `_insert_row()` + a deliberate
    sleep before `commit()`) concurrent with a real `connect(db_path,
    check_wal_bloat=False)` call, on an already-established database --
    returned in 0.001s, no blocking reproduced at all, at this project's
    own (Linux, small-database) sandbox scale. This matches the exact
    same pattern as v4.9.148's own GIL-fairness and DDL-lock benchmarks:
    real, but not reproducible from here.

    Rather than guess which of the several statements below (bare
    `sqlite3.connect()`, the two `auto_vacuum` calls, `journal_mode=WAL`,
    `synchronous=NORMAL`, `foreign_keys=ON`, `executescript(_DDL)`, or
    the automerge/schema_version/column-backfill checks after it) is the
    real culprit on Gal's actual Windows machine -- SQLite's file-locking
    implementation genuinely differs between Windows (mandatory
    LockFileEx-based locking) and Linux (advisory fcntl-based locking),
    so a sandbox benchmark here proving "not reproduced" is real evidence
    of a Linux/Windows difference, not evidence the mechanism itself
    isn't real -- this function now times each segment individually and
    logs ONE consolidated breakdown, but ONLY when the whole call takes
    long enough to matter (matching every other diagnostic log line in
    this project: purely additive, silent in the fast/normal case). The
    NEXT time this happens on Gal's real machine, the breakdown will show
    exactly which segment ate the time, closing this out for real instead
    of guessing at a fix."""
    connect_started = time.perf_counter()
    conn = sqlite3.connect(db_path, timeout=_BUSY_TIMEOUT_SECONDS)
    open_elapsed = time.perf_counter() - connect_started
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
    t0 = time.perf_counter()
    current_auto_vacuum = conn.execute("PRAGMA auto_vacuum").fetchone()[0]
    if current_auto_vacuum != 2:  # 2 == INCREMENTAL; 0 == NONE (the default on a fresh db)
        conn.execute("PRAGMA auto_vacuum=INCREMENTAL")
    auto_vacuum_elapsed = time.perf_counter() - t0
    t0 = time.perf_counter()
    conn.execute("PRAGMA journal_mode=WAL")   # readers (UI) don't block the writer (ingestion)
    journal_mode_elapsed = time.perf_counter() - t0
    # v4.9.67 (2026-08-24, Gal: "we must somehow improve the ingest speed
    # and duration"). SQLite's `synchronous` pragma defaults to FULL
    # regardless of journal_mode -- switching to WAL above does NOT
    # implicitly relax it. Under FULL, every commit fsyncs the WAL file
    # before returning; insert_many() commits once per streamed chunk
    # (20,000 records, ingest_pipeline._CHUNK_SIZE), so a real streaming
    # ingest pays one full fsync per chunk, hundreds of times over for a
    # multi-hour file. `synchronous=NORMAL` is SQLite's own documented,
    # officially-recommended pairing for WAL mode: WAL already guarantees
    # the database can't be corrupted by an application crash (the
    # committed transaction is safely in the WAL either way); NORMAL only
    # gives up an fsync on every individual commit, syncing instead at
    # WAL checkpoints -- the remaining risk is confined to a very narrow
    # window (an OS-level power loss in the instant between a commit and
    # the next checkpoint), not ordinary app crashes/force-quits, which is
    # the failure mode this project's users actually hit (see e.g.
    # add_action_worker.py's/alerts_view.py's own "database is locked"
    # writeups -- never a corruption report). Applies to every connection
    # (search, store, alerts, detection) uniformly, same as journal_mode
    # above.
    t0 = time.perf_counter()
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    sync_and_fk_elapsed = time.perf_counter() - t0
    t0 = time.perf_counter()
    if check_wal_bloat:
        _checkpoint_if_wal_already_bloated(conn, db_path)
    wal_bloat_check_elapsed = time.perf_counter() - t0
    t0 = time.perf_counter()
    conn.executescript(_DDL)
    ddl_elapsed = time.perf_counter() - t0
    # v4.9.72: same avoidable-lock idiom as the auto_vacuum and
    # schema_version checks in this function -- `INSERT INTO
    # log_records_fts(log_records_fts, rank) VALUES('automerge', N)` is a
    # write to the FTS5 config shadow table (`log_records_fts_config`), so
    # setting it unconditionally on every connect() would fight over the
    # writer lock with an in-progress insert/store exactly the way those
    # two fixes' own docstrings describe. It's also a persistent,
    # whole-database-file setting (stored in the shadow table, not
    # per-connection) -- read first, and only pay for the write (and
    # whatever wait it needs) when it's not already at the target value.
    t0 = time.perf_counter()
    current_automerge = conn.execute(
        "SELECT v FROM log_records_fts_config WHERE k = 'automerge'"
    ).fetchone()
    if current_automerge is None or current_automerge[0] != _FTS_AUTOMERGE_TARGET:
        conn.execute(
            "INSERT INTO log_records_fts(log_records_fts, rank) VALUES('automerge', ?)",
            (_FTS_AUTOMERGE_TARGET,),
        )
    automerge_elapsed = time.perf_counter() - t0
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
    t0 = time.perf_counter()
    row = conn.execute("SELECT 1 FROM schema_meta WHERE key = 'schema_version'").fetchone()
    if row is None:
        conn.execute(
            "INSERT OR IGNORE INTO schema_meta (key, value) VALUES ('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
    schema_version_elapsed = time.perf_counter() - t0
    t0 = time.perf_counter()
    # v4.9.73: add the is_reference_file COLUMN here (unconditionally, every
    # connect()) -- but deliberately NOT its backfill or its index, which
    # both stay lazy in ensure_reference_file_index() below. The distinction
    # is cost: `ALTER TABLE ... ADD COLUMN ... DEFAULT 0` is an O(1)
    # metadata-only change even against Gal's multi-million-row table (new
    # columns with a constant default are computed lazily per-row, SQLite
    # never rewrites existing rows for this) -- nothing like the O(n) table
    # scan a new CREATE INDEX or a backfill UPDATE needs, so it doesn't
    # carry the v4.9.14 "never run this synchronously on the startup path"
    # risk those do. It has to run here, unconditionally, rather than only
    # in the lazy path: `store.py`'s `_insert_row()` now always writes to
    # this column, and `insert_many()` runs on StoreWorker's own connection
    # -- a live import must never race ahead of a background dashboard/
    # startup worker that hasn't gotten a turn yet, or its very first
    # INSERT after upgrading would fail with "table log_records has no
    # column named is_reference_file". Guaranteeing the column exists
    # before ANY connect() call returns closes that race outright, for
    # every caller, unconditionally -- see ensure_reference_file_index()'s
    # own docstring for the (still lazy, still background-thread-only)
    # backfill+index steps this does NOT do.
    columns = {col[1] for col in conn.execute("PRAGMA table_info(log_records)")}
    if "is_reference_file" not in columns:
        try:
            conn.execute("ALTER TABLE log_records ADD COLUMN is_reference_file INTEGER NOT NULL DEFAULT 0")
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc):
                raise  # some other, genuinely unexpected failure -- don't swallow it
    # US-77 (2026-09-02): same unconditional-every-connect()-call ALTER TABLE
    # as is_reference_file just above, same reason -- store.py's
    # _insert_row() now always writes to this column too, so it must exist
    # before ANY connect() call returns, not just once ensure_timestamp_
    # fallback_index() (lazy, background-thread-only) gets a turn. See that
    # function's own docstring for the full root-cause/fix writeup.
    if "is_timestamp_fallback" not in columns:
        try:
            conn.execute("ALTER TABLE log_records ADD COLUMN is_timestamp_fallback INTEGER NOT NULL DEFAULT 0")
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc):
                raise  # some other, genuinely unexpected failure -- don't swallow it
    # US-81 (2026-09-02): same unconditional-every-connect()-call ALTER TABLE
    # as is_reference_file/is_timestamp_fallback just above, same reason --
    # store.py's _insert_row() now always writes to this column too. See
    # ensure_own_log_index()'s own docstring for the full root-cause/fix
    # writeup (LogScan's own operational log permanently winning the
    # "latest" ranking while the app is running).
    if "is_own_log" not in columns:
        try:
            conn.execute("ALTER TABLE log_records ADD COLUMN is_own_log INTEGER NOT NULL DEFAULT 0")
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc):
                raise  # some other, genuinely unexpected failure -- don't swallow it
    column_backfills_elapsed = time.perf_counter() - t0
    t0 = time.perf_counter()
    conn.commit()
    commit_elapsed = time.perf_counter() - t0
    # v4.9.150: see this function's own docstring above for the full
    # real-evidence writeup this exists to close out. Deliberately silent
    # in the ordinary (fast) case -- this only fires when the WHOLE call
    # took long enough to actually matter, same threshold/shape as every
    # other purely-additive diagnostic in this project (thread scheduling
    # delay, SearchService() construction time, signal delivery delay).
    total_elapsed = time.perf_counter() - connect_started
    if total_elapsed > 1.0:
        logger.warning(
            "connect: took %.3fs total -- breakdown: open=%.3fs auto_vacuum=%.3fs "
            "journal_mode=%.3fs synchronous+foreign_keys=%.3fs wal_bloat_check=%.3fs "
            "executescript(DDL)=%.3fs automerge=%.3fs schema_version=%.3fs "
            "column_backfills=%.3fs commit=%.3fs (db_path=%r check_wal_bloat=%s)",
            total_elapsed, open_elapsed, auto_vacuum_elapsed, journal_mode_elapsed,
            sync_and_fk_elapsed, wal_bloat_check_elapsed, ddl_elapsed, automerge_elapsed,
            schema_version_elapsed, column_backfills_elapsed, commit_elapsed,
            db_path, check_wal_bloat,
        )
    return conn


# US-62 (2026-08-26, v4.9.85): see ensure_context_lines_index()'s own
# docstring update below for the full writeup. This in-process lock is
# keyed by database file path (via PRAGMA database_list) rather than a
# single global lock, so unrelated databases (e.g. separate :memory:
# connections used in tests) never serialize against each other.
_CONTEXT_LINES_INDEX_LOCKS: Dict[str, threading.Lock] = {}
_CONTEXT_LINES_INDEX_LOCKS_GUARD = threading.Lock()


def _context_lines_index_lock_for(conn: sqlite3.Connection) -> threading.Lock:
    row = conn.execute("PRAGMA database_list").fetchone()
    db_key = (row[2] if row else "") or "<memory>"
    with _CONTEXT_LINES_INDEX_LOCKS_GUARD:
        lock = _CONTEXT_LINES_INDEX_LOCKS.get(db_key)
        if lock is None:
            lock = threading.Lock()
            _CONTEXT_LINES_INDEX_LOCKS[db_key] = lock
        return lock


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
    schema_version fix.

    US-62 (2026-08-26, v4.9.85): the v4.9.15 note below ("this makes the
    race harmless") was only ever true for the CRASH -- two rows clicked
    quickly, before the index exists, no longer raise "index already
    exists". It did NOT make the race harmless for COST: each
    ContextLinesWorker opens its own separate connection, so two clicks
    landing close together can both pass the `sqlite_master` pre-check
    before either has committed, and both then pay the FULL build cost
    rather than the second one reusing the first's finished work.
    Confirmed directly from Gal's own live logscan.log: the same index,
    `idx_log_records_source_line`, logged as freshly BUILT twice back to
    back, 0.2s apart (214.541s, then 214.770s) -- and a `py-spy dump`
    taken at the same moment showed two separate threads both inside this
    function. Net effect: his second row click that day took 217.347s
    end-to-end for what should have been a near-instant lookup once the
    index already existed once.

    Fix: `_context_lines_index_lock_for()` above hands out one
    `threading.Lock` per database file path (not per connection -- each
    worker's connection is different, but they all point at the same
    on-disk file). The SECOND caller now blocks on that Python-level lock
    instead of racing SQLite's own write lock -- once the first caller
    finishes and releases it, the second's `sqlite_master` check (still
    the very first thing that runs after acquiring the lock) sees the
    index already exists and returns immediately, paying zero extra cost.
    The second click still waits the same ~215s a build genuinely in
    progress takes (that part isn't eliminated -- the index isn't built
    yet, there's nothing to hand back early) -- what's eliminated is the
    SECOND full ~215s build stacked on top of it."""
    lock = _context_lines_index_lock_for(conn)
    with lock:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_log_records_source_line'"
        ).fetchone()
        if exists is not None:
            return
        started = time.perf_counter()
        # v4.9.15: "IF NOT EXISTS" here too, not just the pre-check above --
        # two rows clicked quickly, before the index exists, can both pass
        # the pre-check and race on CREATE INDEX; the loser used to raise
        # "index already exists" (caught, but silently empty context for
        # that click). This makes the race harmless from a CRASH
        # standpoint. The redundant-cost half of the same race is now
        # prevented above, by the lock, before either connection ever
        # reaches this line.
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


def ensure_reference_file_index(conn: sqlite3.Connection) -> None:
    """Adds a real, indexed `is_reference_file` column to `log_records` and
    backfills/builds its index if not already done -- the fix for the
    `severity:N/A or severity:unknown` query slowdown flagged repeatedly in
    Gal's real logscan.log (`search: 2000/22650 matches in 4.126s`, growing
    to 7.727s as his live conn.log import grew the table further -- this
    is his own default Log Explorer view).

    Root cause (see `_vendored_query/compiler.py`'s `_REFERENCE_FILE_TAG_SQL`
    for the query-compiler half of this): `severity:N/A` compiles to
    `EXISTS (SELECT 1 FROM json_each(lr.tags) WHERE json_each.value =
    'reference_file')` -- there is no way to index a JSON array column for
    membership tests, so this half of the query has ALWAYS required
    per-row evaluation. OR'd with `severity:unknown` (`lr.severity =
    'UNKNOWN'`, which IS indexed via `idx_log_records_severity`), the
    un-indexable half poisons the whole WHERE clause: SQLite's OR
    optimization only combines two independently-indexed predicates into a
    rowid union -- one un-indexable side forces `SCAN lr`, a full table
    scan, regardless of how selective the indexed half would have been
    alone. This is a real, structural limitation of `EXISTS(json_each(...))`,
    not something the 2026-08-24 "BROAD-FILTER FIX" (COUNT/SELECT split,
    see `search_service.py`'s own comment) could fix -- that fix eliminated
    the double-materialize-and-sort cost of `COUNT(*) OVER()`, but both
    halves of its two-query split still have to run the exact same
    un-indexable WHERE clause underneath.

    Fixed by mirroring `store.py`'s tags JSON array with a real, indexed
    boolean column, kept in sync at write time (`_insert_row()` and
    `retag_source_as_reference_file()` -- see both) instead of computed
    per-query from JSON. `_REFERENCE_FILE_TAG_SQL` becomes a plain `lr.
    is_reference_file = 1` comparison -- indexed, and now both halves of
    the `severity:N/A or severity:unknown` OR are indexed, so SQLite's OR
    optimization applies and the query no longer needs a full table scan.

    Same "new index over an already-large existing table must never run
    synchronously on the startup path" precedent as
    `ensure_context_lines_index()`/`ensure_timestamp_index()` above (see
    the v4.9.14 postmortem in the first of those two) -- this is NOT part
    of `_DDL`, and must only ever be called from a background-thread
    worker, never from `MainWindow.__init__`'s synchronous startup
    connection. The column itself is guaranteed to already exist by the
    time this runs -- `connect()` adds it unconditionally, on every call,
    since (unlike everything this function does) that's a cheap O(1)
    metadata-only change safe for the startup path; see connect()'s own
    v4.9.73 comment. This function only ever needs to do the two
    genuinely expensive, table-size-proportional steps:

    1. `schema_meta` marker (`is_reference_file_backfilled`) -- same
       read-first-write-once idiom as v4.9.12's auto_vacuum/schema_version
       fix and v4.9.72's automerge fix, chosen over re-running the
       backfill `UPDATE` unconditionally every time (which would still be
       CORRECT -- `WHERE is_reference_file = 0 AND EXISTS(...)` is
       idempotent -- but would keep paying a full-table-scan cost on every
       single startup forever, not just the one time it's actually
       needed).
    2. `sqlite_master` -- build the index if it's missing, exact same
       pattern as the two functions above.

    Disclosed, self-correcting gap: for existing databases, there's a
    brief window between an upgraded app's first launch and this
    function's first successful backfill (typically seconds, since it's
    triggered from startup-time background workers -- see
    startup_detection_worker.py/dashboard_rebuild_worker.py) during which
    a pre-existing reference_file-tagged row's `is_reference_file` is
    still 0. A `severity:N/A` query run in that exact window could
    under-match those specific not-yet-backfilled rows. This is narrow
    (reference_file rows are rare -- see `search_service.py`'s own
    `_HIDDEN_BY_DEFAULT_TAGS` comment for the same "rare in practice"
    precedent), self-heals permanently the moment the backfill completes,
    and never affects any row written by this version or later (`store.py`
    keeps the column correct at write time unconditionally -- see
    `_insert_row()`) -- same class of small, honest, disclosed
    approximation as `search_service.py`'s own `true_total`/tag-filtering
    comment, not a new kind of bug."""
    backfilled = conn.execute(
        "SELECT 1 FROM schema_meta WHERE key = 'is_reference_file_backfilled'"
    ).fetchone()
    if backfilled is None:
        started = time.perf_counter()
        cur = conn.execute(
            """
            UPDATE log_records
            SET is_reference_file = 1
            WHERE is_reference_file = 0
              AND EXISTS (SELECT 1 FROM json_each(log_records.tags) WHERE json_each.value = 'reference_file')
            """
        )
        conn.execute(
            "INSERT OR IGNORE INTO schema_meta (key, value) VALUES ('is_reference_file_backfilled', '1')"
        )
        conn.commit()
        elapsed = time.perf_counter() - started
        logger.warning(
            "ensure_reference_file_index: backfilled is_reference_file on %d existing row(s) in %.3fs",
            cur.rowcount, elapsed,
        )

    index_exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_log_records_is_reference_file'"
    ).fetchone()
    if index_exists is None:
        started = time.perf_counter()
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_log_records_is_reference_file ON log_records (is_reference_file)"
        )
        conn.commit()
        elapsed = time.perf_counter() - started
        logger.warning("ensure_reference_file_index: built idx_log_records_is_reference_file in %.3fs", elapsed)


def ensure_source_counts_backfilled(conn: sqlite3.Connection) -> None:
    """One-time backfill for `source_counts` (see `_DDL`'s `CREATE TABLE
    IF NOT EXISTS source_counts` and its two AFTER INSERT/DELETE triggers,
    just above `schema_meta` in `_DDL`) -- populates counts for rows that
    were already stored before this table existed.

    US-84 (2026-09-03, per Gal, real evidence): a py-spy dump he sent
    caught `DashboardRebuildWorker`'s background thread idle inside
    `SearchService.top_sources()`. The accompanying `logscan.log` showed
    that call had actually been running 70.492s at that instant (18:37:59)
    -- and the SAME query, earlier the SAME day at a smaller row count,
    had already taken 46.888s (15:18:36). `top_sources()`'s own docstring
    at the time claimed its plain `GROUP BY source ORDER BY COUNT(*) DESC`
    "scales with the number of DISTINCT sources... not with total record
    count" -- that was never actually true: even fully served by
    `idx_log_records_source`, a `GROUP BY`/`COUNT(*)` still has to walk
    every entry in that index once to produce the counts, so the real cost
    has always scaled with total record count. It only looked cheap on the
    small databases this method was built and tested against -- the same
    "sandbox size hides an at-scale cost" trap this project's history
    (`ensure_context_lines_index()`, `ensure_query_planner_stats()`, and
    search_service.py's own US-83 UNION-count fix) has hit repeatedly.
    The same dump/log pair also caught the DASHBOARD rebuild's OTHER two
    steps -- `ranked_issues()`/`active_alerts()`'s own 200,000-row
    detection fetches -- accounting for most of a 258.045s total worker
    run; that half is a separate, not-yet-addressed cost (see
    claude/us-84-dashboard-rebuild-slowness-notes.md), deliberately not
    conflated with this fix.

    Fix: `source_counts` is now kept current automatically, at write time,
    by `_DDL`'s two triggers -- `top_sources()` reads straight from it
    (`SELECT source, cnt FROM source_counts ...`), genuinely O(distinct
    sources) as the original docstring intended, typically tens to low
    hundreds of rows regardless of how large `log_records` grows. This
    function is only the one-time migration piece for a database that
    already had rows before the table existed: same `schema_meta`-marker-
    guarded, run-once-then-never-again idiom as
    `ensure_reference_file_index()` just above (a `schema_meta` row, not
    `sqlite_master`, is the right guard here -- this backfills DATA, not
    creates an object). Deliberately NOT part of `_DDL` and NEVER called
    from `MainWindow.__init__`'s synchronous startup connection -- same
    "a new table/trigger is free, but a full-table GROUP BY backfill over
    Gal's existing rows is exactly the table-size-proportional cost that
    must never block the window from appearing" precedent as
    `ensure_context_lines_index()`/`ensure_timestamp_index()` above. Called
    from `top_sources()` itself (belt-and-suspenders, same placement style
    as `records_for_detection()`'s own `ensure_timestamp_index()`/
    `ensure_timestamp_fallback_index()`/`ensure_own_log_index()` calls), so
    every real caller (`DashboardRebuildWorker`, `StartupDetectionWorker`,
    `DashboardView`'s own direct call) is covered automatically -- all
    three already call `top_sources()` from a background thread, never the
    main thread, so the one-time backfill cost (the same cost today's ONE
    slow `top_sources()` call already pays) lands somewhere already safe.

    Same disclosed, self-correcting race as `ensure_reference_file_index()`
    just above, deliberately not given its own per-path lock (contrast
    `ensure_context_lines_index()`'s stricter lock, built for a much
    higher-frequency per-click race that doesn't apply to a once-per-
    rebuild call): two callers landing in the tiny window before either's
    backfill commits could each run the backfill once (harmless and
    idempotent -- both compute the same result from the same
    `log_records`, so it just briefly doubles a one-time cost) rather than
    being serialized behind a lock."""
    backfilled = conn.execute(
        "SELECT 1 FROM schema_meta WHERE key = 'source_counts_backfilled'"
    ).fetchone()
    if backfilled is not None:
        return
    started = time.perf_counter()
    # DELETE first so a retry after a partial/aborted prior attempt (e.g.
    # the process died between these statements and before commit()) can
    # never double-count -- this whole block is one transaction, so a
    # crash before commit() leaves source_counts exactly as it was, and
    # this function simply runs again from scratch next launch.
    conn.execute("DELETE FROM source_counts")
    conn.execute(
        "INSERT INTO source_counts (source, cnt) SELECT source, COUNT(*) FROM log_records GROUP BY source"
    )
    conn.execute(
        "INSERT OR IGNORE INTO schema_meta (key, value) VALUES ('source_counts_backfilled', '1')"
    )
    conn.commit()
    elapsed = time.perf_counter() - started
    logger.warning("ensure_source_counts_backfilled: backfilled source_counts in %.3fs", elapsed)


def ensure_severity_counts_backfilled(conn: sqlite3.Connection) -> None:
    """One-time backfill for `severity_counts` (see `_DDL`'s `CREATE TABLE
    IF NOT EXISTS severity_counts` and its two AFTER INSERT/DELETE
    triggers, just above `source_counts`'s block in `_DDL`) -- populates
    counts for rows that were already stored before this table existed.
    Exact same shape/reasoning as `ensure_source_counts_backfilled()`
    just above -- see that function's own docstring for the general
    pattern this mirrors.

    v4.9.139 (2026-09-06, real evidence from Gal's own logscan.log):
    `timestamps_for_volume(severities=('ERROR', 'FATAL'))` -- Dashboard's
    "error rate" widget -- took **1625.824s** (27+ minutes) to return only
    15,666 rows, `truncated=False`. A separate call with no severity
    filter took 1431.920s for 200,000 rows, `truncated=True`, in the same
    session. Root cause, confirmed with a synthetic repro (not guessed):
    both `timestamps_for_volume()` and `records_for_detection()` build
    `... WHERE severity IN (?, ?) AND is_timestamp_fallback = 0 AND
    is_own_log = 0 ORDER BY timestamp DESC LIMIT ?` -- and SQLite's query
    planner, with no statistics telling it how rare ERROR/FATAL rows
    actually are relative to the whole table, chose `idx_log_records_
    timestamp` (satisfies the ORDER BY without a separate sort) over
    `idx_log_records_severity` every time, in both branches. That's the
    right choice when the requested severities are common (a repro at 2M
    rows: filtering for the 90%-common value took 0.687s via the
    timestamp index, vs. 1.574s if forced onto the severity index instead
    -- forcing would have made that case WORSE). It's the wrong choice by
    orders of magnitude when the requested severities are rare, exactly
    Gal's real case (ERROR/FATAL are a small fraction of his mostly-INFO
    HDFS import): the same 2M-row repro, filtering for a 3%-common value,
    took 3.617s via the timestamp index (walking the WHOLE table since
    matches never reach the requested LIMIT) vs. 0.192s forced onto the
    severity index -- a ~19x win, and one that gets proportionally WORSE
    as the table grows, exactly matching Gal's real 1625s figure at his
    real multi-million-row scale. `bench_detection_query_scale.py`
    (US-84, 2026-09-03) already benchmarked this exact query shape and
    found it "plateaus" fine -- but that benchmark's synthetic severity
    mix was 20% ERROR+FATAL, never below `DETECTION_MAX_RECORDS`'s own
    limit as a fraction of the table; it never exercised the low-
    selectivity regime a real, mature, mostly-non-error database
    eventually reaches, so it didn't miss a bug that was already visible,
    it tested a genuinely different regime.

    Fix: `severity_counts` (this table) lets both call sites cheaply
    compare the requested severities' real matching-row count against the
    query's own `limit`/the table's total row count (`SUM(cnt) FROM
    severity_counts` for the total -- every row has exactly one non-NULL
    `severity`, so this is exactly `COUNT(*) FROM log_records` without
    paying for a full-table scan to compute it), and choose whichever
    plan (`INDEXED BY idx_log_records_severity` + an explicit sort over
    the small matching set, vs. the plain timestamp-index walk) is
    predicted cheaper -- see `_should_force_severity_index()` in
    `search_service.py` for the exact formula and reasoning. This function
    is only the one-time migration piece for a database that already had
    rows before this table did -- same `schema_meta`-marker-guarded,
    run-once-then-never-again idiom, called from inside
    `timestamps_for_volume()`/`records_for_detection()` themselves so
    every real caller is covered automatically, same placement style as
    `ensure_source_counts_backfilled()`."""
    backfilled = conn.execute(
        "SELECT 1 FROM schema_meta WHERE key = 'severity_counts_backfilled'"
    ).fetchone()
    if backfilled is not None:
        return
    started = time.perf_counter()
    # DELETE first for the same crash-safety reason as
    # ensure_source_counts_backfilled()'s own DELETE -- see that comment.
    conn.execute("DELETE FROM severity_counts")
    conn.execute(
        "INSERT INTO severity_counts (severity, cnt) SELECT severity, COUNT(*) FROM log_records GROUP BY severity"
    )
    conn.execute(
        "INSERT OR IGNORE INTO schema_meta (key, value) VALUES ('severity_counts_backfilled', '1')"
    )
    conn.commit()
    elapsed = time.perf_counter() - started
    logger.warning("ensure_severity_counts_backfilled: backfilled severity_counts in %.3fs", elapsed)


def ensure_timestamp_fallback_index(conn: sqlite3.Connection) -> None:
    """Adds a real, indexed `is_timestamp_fallback` column to `log_records`
    and backfills/builds its index if not already done -- same exact
    pattern as `ensure_reference_file_index()` just above, one function
    down. The fix for US-77 (2026-09-02), per Gal's real report: "its
    seems that the search in log explorer doesn't work correctly. It not
    return all latest stored loglines when the query line is * or empty."

    Root cause (see `search_service.py`'s `_search()` docstring/comment
    for the full evidence trail -- Gal's real logscan.log showing the
    default view's visible count stuck at ~462-465 records while the true
    total grew by 165,000+ during a live bulk import, and his screenshot
    showing the visible rows were almost entirely "~ Inferred timestamp"
    noise): `normalizer.py` sets `timestamp` to the ingestion wall-clock
    ("now") for any line that fails to parse its own timestamp, tagged
    `timestamp_fallback`. Since US-72 (2026-08-31) made every "latest"
    ranking sort by `timestamp DESC`, a fabricated "now" -- which is by
    construction always the most recent value in the column -- permanently
    outranks every genuinely-parsed real timestamp, so ANY currently-
    unsupported format or malformed/blank line being imported floods the
    top of every "most recent" ranking with noise, crowding out real
    content no matter how much of it is actually being imported at the
    same time. This is not simply US-72 needing to be reverted: sorting by
    the log's own real event time remains correct for genuinely-parsed
    content, per Gal's own explicit US-72 choice -- the bug is narrower,
    a fabricated fallback value was never meant to compete in that ranking
    at all.

    Presented to Gal as a real design/UX tradeoff (same convention as
    US-72 itself) with three options; **Gal chose: "Exclude fallback rows
    from ranking"** -- fallback-tagged rows stay fully visible via the
    existing "Inferred timestamp" tag filter or explicit search, they just
    stop being able to win the default "latest" ranking with a fake value.

    Fixed the same way `is_reference_file` fixed the analogous
    `EXISTS(json_each(tags))` cost/indexability problem: mirror the tags
    JSON array with a real, indexed boolean column, kept in sync at write
    time (`store.py`'s `_insert_row()` -- unlike `is_reference_file`,
    `timestamp_fallback` is always set inline by `normalizer.py` before a
    record ever reaches storage, so there's no equivalent "streaming,
    after-the-fact retag" case to also cover here, unlike
    `retag_source_as_reference_file()`). `search_service.py`'s
    `_search()`/`_union_severity_search()`/`records_for_detection()`/
    `timestamps_for_volume()` add `is_timestamp_fallback = 0` to their
    "exact order, most recent first" queries -- see `_search()`'s own
    `exclude_fallback` comment for exactly which branches, and which are
    deliberately left untouched (`_bounded_rows()`/`_bounded_count()`, the
    broad/approximate-recency path -- same "don't touch what isn't being
    fixed" discipline US-72 itself used for that exact code).

    Same "new index over an already-large existing table must never run
    synchronously on the startup path" precedent as every other
    `ensure_*_index()` function in this file -- NOT part of `_DDL`, only
    ever called from a background-thread worker. The column itself is
    guaranteed to already exist by the time this runs (`connect()` adds it
    unconditionally, same as `is_reference_file` -- see connect()'s own
    US-77 comment). This function only does the two genuinely expensive,
    table-size-proportional steps: the one-time backfill UPDATE (guarded
    by a `schema_meta` marker, same idiom as `is_reference_file`'s own),
    and building the index if missing.

    Same disclosed, self-correcting gap as `is_reference_file`: a brief
    window between an upgraded app's first launch and this function's
    first successful backfill during which a pre-existing fallback-tagged
    row's `is_timestamp_fallback` is still 0 (so it could, briefly, still
    win a ranking it shouldn't) -- narrower in practice than
    `is_reference_file`'s own version of this gap, since
    `ensure_timestamp_fallback_index()` runs from the same startup-time
    background workers that already call `ensure_reference_file_index()`
    (see `startup_detection_worker.py`/`dashboard_rebuild_worker.py`), and
    self-heals permanently the moment the backfill completes."""
    backfilled = conn.execute(
        "SELECT 1 FROM schema_meta WHERE key = 'is_timestamp_fallback_backfilled'"
    ).fetchone()
    if backfilled is None:
        started = time.perf_counter()
        cur = conn.execute(
            """
            UPDATE log_records
            SET is_timestamp_fallback = 1
            WHERE is_timestamp_fallback = 0
              AND EXISTS (SELECT 1 FROM json_each(log_records.tags) WHERE json_each.value = 'timestamp_fallback')
            """
        )
        conn.execute(
            "INSERT OR IGNORE INTO schema_meta (key, value) VALUES ('is_timestamp_fallback_backfilled', '1')"
        )
        conn.commit()
        elapsed = time.perf_counter() - started
        logger.warning(
            "ensure_timestamp_fallback_index: backfilled is_timestamp_fallback on %d existing row(s) in %.3fs",
            cur.rowcount, elapsed,
        )

    index_exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_log_records_is_timestamp_fallback'"
    ).fetchone()
    if index_exists is None:
        started = time.perf_counter()
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_log_records_is_timestamp_fallback ON log_records (is_timestamp_fallback)"
        )
        conn.commit()
        elapsed = time.perf_counter() - started
        logger.warning(
            "ensure_timestamp_fallback_index: built idx_log_records_is_timestamp_fallback in %.3fs", elapsed
        )


def ensure_own_log_index(conn: sqlite3.Connection) -> None:
    """Adds a real, indexed `is_own_log` column to `log_records` and
    backfills/builds its index if not already done -- same exact pattern
    as `ensure_timestamp_fallback_index()` just above. The fix for US-81
    (2026-09-02), real evidence: Gal's own screenshot of Log Explorer's
    default "latest" view showing 18 straight rows all from `logscan.log`
    -- LogScan's own operational log, which Gal separately watches as a
    Source to help debug the app -- crowding out every one of his
    actually-imported files.

    Root cause: `normalizer.py`'s `_is_own_log_source()` tags a row
    "own_log" purely from its source path matching LogScan's own
    documented log location (`app_logging.py`'s `default_log_dir()`).
    Unlike a fallback timestamp (US-77), these rows carry a genuinely-
    parsed, real timestamp -- but since the app is actively writing that
    file live, that timestamp is by construction always the current
    wall-clock second, so it unconditionally outranks any real historical
    content (2017-dated access logs, 2012-dated Snort alerts, etc.) in
    every "most recent" ranking for as long as the app keeps running.

    Presented to Gal as a real design/UX choice (same convention as
    US-72/US-77): show it by default with a way to hide it, hide it by
    default with a way to show it, or leave it unfiltered. **Gal chose
    "add a show/hide toggle."** Implemented matching this project's own
    existing convention for exactly this class of tag -- administrative/
    self-referential noise that would otherwise dominate the default
    view -- already used for "blank_line"/"no_native_severity"
    (`_HIDDEN_BY_DEFAULT_TAGS`): hidden from the default ranking unless
    the new "own_log" Tag-filter checkbox is explicitly checked, so
    logscan.log's content stays fully visible and searchable, it just
    stops being able to win the default "latest" ranking purely by
    virtue of being the freshest thing in the whole database. Unlike
    blank_line/no_native_severity (a client-side, post-fetch filter --
    fine for tags that are rare or don't cluster at the top of a
    timestamp-sorted fetch), own_log needed the SAME real, indexed-
    column, SQL-level exclusion `is_timestamp_fallback` uses: a
    post-fetch filter would have fetched the top `limit` rows BY
    TIMESTAMP first (still ~100% logscan.log while the app is running)
    and only THEN filtered them out, leaving Explorer showing almost
    nothing instead of the real content underneath -- exactly the
    problem this fix exists to solve, so filtering after the fact would
    have silently defeated it.

    Mirrors `ensure_timestamp_fallback_index()` exactly, including this
    function's own scope: same "new index over an already-large existing
    table must never run synchronously on the startup path" precedent
    (NOT part of `_DDL`, only ever called from a background-thread
    worker or `_search()` itself), same one-time-backfill-via-schema_meta-
    marker idiom, same disclosed self-correcting gap (a brief window
    between an upgraded app's first launch and this function's first
    successful backfill during which a pre-existing own_log-tagged row's
    `is_own_log` is still 0)."""
    backfilled = conn.execute(
        "SELECT 1 FROM schema_meta WHERE key = 'is_own_log_backfilled'"
    ).fetchone()
    if backfilled is None:
        started = time.perf_counter()
        cur = conn.execute(
            """
            UPDATE log_records
            SET is_own_log = 1
            WHERE is_own_log = 0
              AND EXISTS (SELECT 1 FROM json_each(log_records.tags) WHERE json_each.value = 'own_log')
            """
        )
        conn.execute(
            "INSERT OR IGNORE INTO schema_meta (key, value) VALUES ('is_own_log_backfilled', '1')"
        )
        conn.commit()
        elapsed = time.perf_counter() - started
        logger.warning(
            "ensure_own_log_index: backfilled is_own_log on %d existing row(s) in %.3fs",
            cur.rowcount, elapsed,
        )

    index_exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_log_records_is_own_log'"
    ).fetchone()
    if index_exists is None:
        started = time.perf_counter()
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_log_records_is_own_log ON log_records (is_own_log)"
        )
        conn.commit()
        elapsed = time.perf_counter() - started
        logger.warning(
            "ensure_own_log_index: built idx_log_records_is_own_log in %.3fs", elapsed
        )


def ensure_source_timestamp_index(conn: sqlite3.Connection) -> None:
    """Builds a compound `idx_log_records_source_timestamp (source,
    timestamp)` index if it's not already there -- US-80 (2026-09-02),
    root-caused against Gal's own real `logscan.log` (3 separate uploads,
    all showing the same exact shape) plus a live screenshot: filtering
    Log Explorer's Source checkboxes down to a handful of specific,
    already-imported files (`openstack_abnormal.log`/`openstack_normal1
    .log`/`openstack_normal2.log`/`network_log_samples.txt`) during an
    active, ongoing bulk import of OTHER files returned **"Showing 0 of
    at least 50,000 matching records"** -- confirmed directly from the
    log line itself: `search: 0/50000 matches ... sources=[...4 real
    openstack/network_log_samples paths...]`, even though those same 4
    files hold well over 200,000 real records between them (per Gal's own
    Add Logs screenshot: `openstack_normal2.log -- 137074 records`,
    `openstack_normal1.log -- 52312 records`, `openstack_abnormal.log --
    18434 records`).

    **Root cause:** `_search()`'s broad-query branch (true match count
    >= `_TOTAL_MATCHES_SCAN_CAP`) was unconditionally routing every broad
    query -- Source-filtered ones included -- through `_bounded_rows()`,
    which approximates "most recent" by grabbing only the most recently
    INSERTED `_ROW_FETCH_SCAN_CAP` (100,000) rows **database-wide** (by
    rowid, an insertion-order proxy) and filtering/sorting only that
    bounded window -- an approximation `_bounded_rows()`'s own docstring
    already honestly discloses can under-return when "a broad query's
    matches are concentrated in OLDER data outside this window." Gal's
    real workflow (this session's live example: a whole folder of
    dissimilar files bulk-imported one after another) hits that exact
    extreme every time: the openstack files were imported EARLIER in the
    session, and by the time he filtered to them, several hundred
    thousand OTHER rows (`Zookeeper.log`, `debug.log`, `Mac.log`, the
    `kavremvr*` files, and a live `anomaly_label.csv` import still running
    at the moment of the report) had been inserted afterward -- pushing
    every openstack row completely outside the most-recent-100,000-by-
    rowid window, so the WHERE filter had nothing left to match against,
    even though `_bounded_count()` (a separate, correct, unbounded-scan
    count) honestly reported "at least 50,000" real matches exist.

    **Fix, once Gal confirmed via his own follow-up ("please fix it to be
    latest 2000 when query line is empty") that 0 rows was wrong, not
    intended:** when the Explorer Source filter is active, `_search()` no
    longer uses `_bounded_rows()`'s single global-rowid-window
    approximation at all -- see `SearchService._per_source_bounded_search
    ()`'s own docstring for the replacement (one small, genuinely-indexed
    query per selected source, each capped at `limit` rows, merged and
    re-sorted by timestamp in Python). This compound index is what makes
    each of those per-source queries cheap regardless of total table
    size: `WHERE source = ? ORDER BY timestamp DESC LIMIT ?` can walk
    `(source, timestamp)` directly in the exact order the query needs,
    for exactly one source value, stopping after `limit` rows -- no
    table-wide sort, no `MULTI-INDEX OR` merge risk (the reason
    `_bounded_rows()`'s own `NOT INDEXED` trick exists in the first
    place: a per-source query is a single-value equality on ONE index,
    never a multi-branch OR that needs merging). Verified directly
    against a synthetic ~1M-row benchmark shaped like Gal's real database
    (one source holding ~140,000 rows, several hundred thousand OTHER
    rows inserted afterward across other sources): `EXPLAIN QUERY PLAN`
    for this exact query shape shows a single `SEARCH log_records USING
    INDEX idx_log_records_source_timestamp (source=?)` -- no `USE TEMP
    B-TREE FOR ORDER BY`, no full scan -- and returns the real, correct
    top-`limit` rows for that source regardless of how much unrelated
    data was inserted afterward, in a few milliseconds.

    Same lazy-build precedent as `ensure_timestamp_index()`/
    `ensure_reference_file_index()`/`ensure_timestamp_fallback_index()`
    above, for the identical reason: a brand-new `CREATE INDEX` running
    unconditionally and synchronously on `connect()`'s very first call,
    before the window can even appear, already broke Gal's launch once
    (the v4.9.13 postmortem `ensure_context_lines_index()`'s own comment
    describes) -- so this index, too, is never part of `_DDL`, only built
    lazily here, self-healing from the same background-thread call sites
    (`StartupDetectionWorker`, `DashboardRebuildWorker`) plus `_search()`
    itself, so a search that runs before the proactive background build
    finishes still gets a real index-driven fetch instead of silently
    reintroducing the exact bug this index exists to fix."""
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_log_records_source_timestamp'"
    ).fetchone()
    if exists is not None:
        return
    started = time.perf_counter()
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_log_records_source_timestamp ON log_records (source, timestamp)"
    )
    conn.commit()
    elapsed = time.perf_counter() - started
    logger.warning(
        "ensure_source_timestamp_index: built idx_log_records_source_timestamp in %.3fs", elapsed
    )


def ensure_query_planner_stats(conn: sqlite3.Connection) -> None:
    """Runs a one-time `ANALYZE log_records` if this database has never
    had one -- root-caused 2026-08-25 against Gal's own real logscan.log
    at ~11 million records: `search: 2000/10406254 matches in 631.615s`
    for his own default problem view (`severity:error or severity:warn or
    severity:unknown or severity:n/a`), immediately followed by
    `add_records: WAL checkpoint after large insert finished in 608.872s`
    -- the post-insert checkpoint (see `add_records()`'s own comment,
    search_service.py) had to wait almost that entire time for the
    search's own read snapshot to clear before it could truncate the WAL,
    which is exactly why a single slow search was also dragging down
    ingest speed at the same time, not just Log Explorer.

    Root cause, confirmed directly (not guessed): every field in that
    query IS already index-eligible on its own -- `severity:error/warn/
    unknown` via `idx_log_records_severity`, `severity:n/a` via the
    indexed `is_reference_file` column (`ensure_reference_file_index()`,
    v4.9.73). The problem is what SQLite's query planner does once a
    filter like this matches the overwhelming majority of the table
    (10,406,254 of 11,140,880 rows here, ~93%): with no real statistics
    to go on, it chose to use the severity/is_reference_file indexes,
    union the matches, and sort ~10.4 million rows in a temp B-tree
    before `LIMIT` could trim it down -- instead of the much cheaper plan
    of walking `idx_log_records_timestamp`'s sibling, `idx_log_records_
    ingested_at` (already in the exact DESC order `_search()` wants),
    checking each row against the filter, and stopping the moment it has
    `limit` matches, which at 93% selectivity would return almost
    instantly. This codebase had NEVER once called `ANALYZE` anywhere --
    confirmed by grepping the whole tree -- so the planner has always
    been guessing at selectivity with zero real data to work from.

    Verified directly, not assumed: `PRAGMA optimize` (SQLite's own
    "call this periodically and it figures out what needs analyzing"
    pragma) does NOT reliably create these statistics on a connection
    that's mostly doing inserts -- its own internal heuristic is driven
    by accumulated query-planner activity on THIS connection, and a
    quick empirical check (a fresh connection, no prior SELECT activity)
    showed it left `sqlite_stat1` empty. An explicit, targeted
    `ANALYZE log_records` does not have that gap -- it unconditionally
    builds real statistics right away. This is a read-only statistics
    refresh, not a schema change: it changes nothing about what's stored
    or what a query can find, only how efficiently SQLite chooses to
    find it.

    UPDATE 2026-08-26 (v4.9.82) -- real regression found and fixed, from
    Gal's own live logscan.log: an UNBOUNDED `ANALYZE log_records` (what
    this function ran through v4.9.81) does a real full scan per index --
    with this table's 7 B-tree indexes plus FTS5, that's several real
    full-table passes. This sandbox's own synthetic 11-million-row
    benchmark measured that at 29.671s (worse than the 3.856s originally
    reported for the same fix, and a good reminder that even that
    original number undersold the real cost) -- but on Gal's actual
    machine, at the SAME real ~11-million-record scale, it took **1068.7
    seconds (nearly 18 minutes)**, then **337.8 seconds** the next time
    it fired, both logged directly from his own `logscan.log`. This
    confirms, with real evidence, the disk-I/O gap this fix's own original
    write-up flagged as an unconfirmed risk ("a real disk-I/O component
    ... that this sandbox doesn't reproduce") -- it wasn't hypothetical,
    it's real, and roughly 30-300x worse than anything measured here.
    Since this runs synchronously, holding `_ADD_RECORDS_WRITE_LOCK` for
    its entire duration (see `_add_records_locked()`, search_service.py),
    an 18-minute ANALYZE is itself a new multi-minute ingest stall --
    exactly the class of problem this whole investigation started out
    trying to fix.

    Fixed by setting `PRAGMA analysis_limit=1000` immediately before
    calling `ANALYZE` -- SQLite's own documented mechanism for bounding
    ANALYZE's cost to a fixed sample size per index rather than a full
    scan (available since SQLite 3.32.0; this is also the pragma SQLite's
    own docs recommend pairing with `PRAGMA optimize` for exactly this
    "periodically refresh stats on a large, growing table" use case).
    Verified directly against the same real 11-million-row synthetic
    database used above: with `analysis_limit=1000`, ANALYZE dropped from
    29.671s to **0.002s** -- a ~15,000x reduction in THIS sandbox alone --
    while still producing real, usable statistics (confirmed:
    `sqlite_stat1` still gets populated). 1,000 sampled rows per index is
    SQLite's own commonly-recommended default and is plenty to tell the
    planner "this column is highly selective" vs. "this column matches
    almost everything," which is the only distinction that mattered for
    the original bug this fix targets -- it was never about knowing exact
    row counts, just avoiding a catastrophically wrong query plan.

    Same "must never run synchronously on the startup path" precedent as
    `ensure_context_lines_index()`/`ensure_timestamp_index()`/
    `ensure_reference_file_index()` above (see the v4.9.14 postmortem) --
    this is called ONLY from background-thread workers
    (`startup_detection_worker.py`, `dashboard_rebuild_worker.py`), never
    from `MainWindow.__init__`'s synchronous startup connection. This is
    the one-time BOOTSTRAP for a database that predates this fix (or one
    that's simply never had a search/dashboard-triggering worker run
    yet); see `search_service.py`'s `_add_records_locked()` for the
    complementary PERIODIC refresh that keeps stats from going stale as
    a long streaming ingest keeps growing the table well past whatever
    row count this bootstrap first ran at."""
    has_stats = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sqlite_stat1'"
    ).fetchone()
    if has_stats is not None:
        has_stats = conn.execute("SELECT 1 FROM sqlite_stat1 WHERE tbl = 'log_records'").fetchone()
    if has_stats is not None:
        return
    started = time.perf_counter()
    # v4.9.82: bound ANALYZE's cost regardless of table size -- see this
    # function's own 2026-08-26 update above for the real-evidence
    # writeup (an unbounded ANALYZE measured at 1068.7s on Gal's real
    # machine at ~11M records). Set once per connection; SQLite scopes
    # `analysis_limit` to the connection it's set on, so this has no
    # effect on any other connection.
    #
    # 2026-09-03: split lock-wait from actual ANALYZE compute time, same
    # instrumentation and same reasoning as the periodic refresh in
    # search_service.py's `_add_records_locked()` -- see that call site's
    # comment for the full writeup. This bootstrap call is far less likely
    # to land on a busy connection (it only runs once, before a database
    # has ever had stats at all), but the split costs nothing and keeps
    # both ANALYZE call sites' logging consistent if this one is ever the
    # one that needs to be diagnosed instead.
    conn.execute("BEGIN IMMEDIATE")
    lock_acquired = time.perf_counter()
    conn.execute("PRAGMA analysis_limit=1000")
    conn.execute("ANALYZE log_records")
    analyze_done = time.perf_counter()
    conn.commit()
    finished = time.perf_counter()
    logger.warning(
        "ensure_query_planner_stats: ran initial ANALYZE log_records in %.3fs "
        "(lock-wait %.3fs, ANALYZE compute %.3fs, commit %.3fs)",
        finished - started,
        lock_acquired - started,
        analyze_done - lock_acquired,
        finished - analyze_done,
    )


def ensure_absence_alert_index(conn: sqlite3.Connection) -> None:
    """Builds `idx_log_records_source_ingested` (source, ingested_at) if
    it's not already there -- this is the direct follow-up to the
    `latest_ingested_at_by_source()` N+1 fix (see that function's own
    docstring, search_service.py) once Gal's own updated evidence showed
    the N+1 fix alone wasn't enough.

    Real evidence, from a SECOND real logscan.log Gal sent 2026-08-31,
    AFTER the batched `GROUP BY source` query (the N+1 fix) was already
    on his machine: `latest_ingested_at_by_source: 35 sources in
    149.839s`, immediately followed by `AlertsEvaluateWorker: computed
    evaluate() in 186.283s`. This happened with NO concurrent ingest
    running at the time (confirmed: no `add_records` activity logged in
    the surrounding several minutes) -- so this was not lock contention,
    it was the single batched query itself being genuinely slow, on its
    own, against his real ~6.8 million row table.

    Root cause, confirmed via `EXPLAIN QUERY PLAN` against a synthetic
    3-million-row/35-source table built to the same shape: without this
    index, `SELECT source, MAX(ingested_at) FROM log_records GROUP BY
    source` plans as `SCAN log_records USING INDEX
    idx_log_records_source` -- the existing plain `source` index lets
    SQLite walk the table already grouped by source (no separate sort
    step), but `ingested_at` is NOT in that index, so computing MAX(...)
    per group still requires a full table-row lookup for every single
    row, in `source` order rather than physical/rowid order -- exactly
    the kind of scattered-not-sequential disk access that a real spinning
    or network-synced (OneDrive) disk pays a much steeper price for than
    this sandbox's SSD does, matching this whole project's own repeated
    "sandbox is faster than Gal's real disk" pattern (see
    ensure_query_planner_stats()'s own docstring for the same lesson
    learned before). With `(source, ingested_at)` as a genuine COVERING
    index, the same query instead plans as `SCAN log_records USING
    COVERING INDEX idx_log_records_source_ingested` -- SQLite computes
    every group's MAX(ingested_at) directly from the index's own sorted
    order, never touching the `log_records` table at all. Measured
    directly against the synthetic table: 3.151s before this index vs.
    0.275s after (an 11.4x speedup, in this sandbox alone -- Gal's real
    machine, where the "before" cost was already 149.839s against a
    smaller table than his current one, stands to gain considerably
    more, matching this project's recurring pattern of underselling real
    disk-I/O savings from sandbox-only benchmarks).

    Same "must never run synchronously on the startup path" precedent as
    `ensure_context_lines_index()`/`ensure_timestamp_index()`/
    `ensure_reference_file_index()` above -- building a brand-new index
    over an already-multi-million-row table is real, proportional-to-
    table-size work. Called from `StartupDetectionWorker.run()` (so
    every install pays this once, off the main thread, before Alerts'
    first live evaluation cycle ever needs it) AND directly from
    `latest_ingested_at_by_source()` itself (self-healing, in case that
    ever runs before `StartupDetectionWorker` has had a turn -- the
    `sqlite_master` pre-check below is a cheap, near-instant read, so
    paying it on every call is not a real cost once the index exists)."""
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_log_records_source_ingested'"
    ).fetchone()
    if exists is not None:
        return
    started = time.perf_counter()
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_log_records_source_ingested ON log_records (source, ingested_at)"
    )
    conn.commit()
    elapsed = time.perf_counter() - started
    logger.warning("ensure_absence_alert_index: built idx_log_records_source_ingested in %.3fs", elapsed)


def ensure_new_error_type_alert_index(conn: sqlite3.Connection) -> None:
    """Builds `idx_alerts_group_key_lookup` (`group_key` alone, not the
    existing composite `idx_alerts_group_key (rule_id, group_key)`) if
    it's not already there.

    Real evidence, from a fresh logscan.log Gal sent 2026-09-07 (no
    accompanying message -- a long, sustained batch-import session, ~57
    minutes, 163 files imported back to back from a Hadoop/YARN container-
    log dataset): `AlertsEvaluateWorker: computed evaluate()` climbed
    steadily from 2.680s at the start of the session to 90.716s by the
    end -- not a one-off spike, a real, roughly monotonic degradation
    tracking the length of the session.

    Root cause, confirmed via `EXPLAIN QUERY PLAN` against a synthetic
    table built to the same shape: `AlertService._group_key_ever_alerted()`
    runs `SELECT 1 FROM alerts WHERE group_key = ? LIMIT 1` once PER
    CLUSTERED ISSUE inside `_evaluate_new_error_type()` (the New Error
    Type rule's own per-cycle loop, see that method above) -- and the only
    existing index on this table, `idx_alerts_group_key (rule_id,
    group_key)`, does NOT help a query that constrains `group_key` alone
    without `rule_id`: `EXPLAIN QUERY PLAN` shows `SCAN alerts USING
    COVERING INDEX idx_alerts_group_key` (a full index-order scan, `SEARCH`
    is only available when the composite index's LEADING column --
    `rule_id` here -- is also constrained), not a seek. A synthetic
    benchmark (50,000-row `alerts` table, 2,000 lookups) measured 1.688s
    against the existing index alone vs. 0.005s once this dedicated
    `group_key`-only index exists -- a ~370x speedup for exactly this
    query shape. Both the NUMBER of clustered issues found (one query
    each) and the SIZE of the `alerts` table itself (what each query scans
    through) grow together over a long ingest session like Gal's, which is
    exactly why this degrades roughly monotonically rather than staying
    flat -- matching his real 2.680s -> 90.716s curve.

    This index alone would already help every remaining per-issue query;
    `_evaluate_new_error_type()` was ALSO changed to batch all of a
    cycle's lookups into one `WHERE group_key IN (...)` query (same
    "N-queries-per-item -> 1 batched query" precedent as the
    `latest_ingested_at_by_source()` N+1 fix, `ensure_absence_alert_index()`
    above) -- the two fixes are complementary, not redundant: the batch
    turns N round trips into 1, and this index makes that 1 query (and any
    remaining single-`group_key` lookup) an efficient seek instead of a
    full scan.

    Same "must never run synchronously on the startup path" precedent as
    every other `ensure_*_index()` in this module -- called from
    `StartupDetectionWorker.run()` (every install pays this once, off the
    main thread, before Alerts' first live evaluation cycle ever needs it)
    AND self-healing from `AlertService._evaluate_new_error_type()` itself,
    same as `ensure_absence_alert_index()`'s own self-healing call site.
    The `alerts` table is typically far smaller than `log_records`, so
    even a cold build here is expected to be fast -- but the same
    `sqlite_master` pre-check/off-main-thread discipline costs nothing to
    keep, and keeps this function consistent with its siblings."""
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_alerts_group_key_lookup'"
    ).fetchone()
    if exists is not None:
        return
    started = time.perf_counter()
    conn.execute("CREATE INDEX IF NOT EXISTS idx_alerts_group_key_lookup ON alerts (group_key)")
    conn.commit()
    elapsed = time.perf_counter() - started
    logger.warning("ensure_new_error_type_alert_index: built idx_alerts_group_key_lookup in %.3fs", elapsed)
