"""
LogScan Storage & Index — LogStore (US-07)

The application-facing half of the Storage & Index component; schema.py
defines the tables, this module is the API everything else (ingestion
pipeline, UI, Detection Engine) actually calls.

Takes no hard dependency on logscan_parsing's NormalizedLogRecord class --
insert()/insert_many() accept anything exposing the same 14 attributes
(id, timestamp, severity, source, logger, message, stack_trace, tags,
raw_line, format, redacted_fields, file_offset, line_number, ingested_at),
duck-typed, matching the pattern already used between US-05 and US-06.
`severity` may be a plain string or an Enum with a `.value` (e.g. US-06's
`Severity`) -- both are normalized to their string form before storage.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, List, Optional

from logscan_desktop_app.app_logging import get_logger

from .schema import connect

__all__ = ["LogStore", "RetentionResult", "row_to_dict", "DiskFullError"]

logger = get_logger(__name__)


class DiskFullError(Exception):
    """Raised by _insert_row()/insert_many() when SQLite reports the disk
    (or the database's configured size quota) is full -- 2026-09-05, AC
    per Gal: a real logscan.log showed the disk running out mid-import,
    which used to be treated identically to a single malformed row
    (_insert_row()'s broad `except (OverflowError, sqlite3.Error)` below
    logs "skipping one unstorable record" and keeps looping). That's the
    right behavior for a row-specific problem, but disk-full is a
    SYSTEMIC, non-recoverable-without-user-action condition: it will not
    resolve itself on the next row, or the next file. Confirmed directly
    against that real logscan.log: 1,983 individual records across 8
    different source files were silently skipped this way over roughly
    23 minutes, with the app never telling Gal anything was wrong until
    he happened to notice Explorer looked incomplete much later.

    Distinguished from every other sqlite3.Error by matching SQLite's own
    literal message text ("disk is full" -- confirmed verbatim in the
    real log, SQLite's standard wording for SQLITE_FULL) rather than an
    errno/exception subtype, since sqlite3 wraps this condition in a
    plain OperationalError indistinguishable by type from any other
    constraint/type error _insert_row() is deliberately lenient about.

    See insert_many()'s own docstring for what happens once this is
    raised (partial progress is committed, not lost, before re-raising),
    and ingest_worker.py's run()/add_logs_view.py's
    _on_worker_disk_full() for how this propagates all the way out to a
    clear, one-time message that pauses the whole import queue instead of
    hammering every subsequent file with the identical, unwinnable
    retry (Gal's own explicit choice when asked, over keeping US-57's
    per-file-independent behavior for this specific failure mode)."""


def _is_disk_full_error(exc: sqlite3.Error) -> bool:
    return "disk is full" in str(exc).lower()


def _severity_str(value: Any) -> str:
    return value.value if hasattr(value, "value") else str(value)


def row_to_dict(row) -> dict:
    """Turns a sqlite3.Row from the log_records table into a plain dict, JSON-decoding
    the tags/redacted_fields columns. Public (not prefixed) because US-08's query engine
    -- and anything else that runs its own SQL against LogStore.connection -- needs the
    exact same row shape `search()`/`get_by_id()` return, not a second, drifting copy."""
    d = dict(row)
    d["tags"] = json.loads(d["tags"]) if d.get("tags") else []
    d["redacted_fields"] = json.loads(d["redacted_fields"]) if d.get("redacted_fields") else []
    return d


_row_to_dict = row_to_dict  # internal alias kept so existing call sites below read unchanged


@dataclass
class RetentionResult:
    deleted_by_age: int
    deleted_by_disk_pressure: int
    remaining: int
    free_bytes_after: Optional[int]

    @property
    def total_deleted(self) -> int:
        return self.deleted_by_age + self.deleted_by_disk_pressure


class LogStore:
    # US-01 confirmed retention decision: hard, non-configurable.
    MAX_AGE_DAYS = 30
    MIN_FREE_DISK_BYTES = 5 * 1024 ** 3  # 5GB

    def __init__(
        self,
        db_path: str,
        disk_free_bytes_fn: Optional[Callable[[], int]] = None,
        check_wal_bloat: bool = True,
    ):
        self.db_path = db_path
        # check_wal_bloat: 2026-08-24 -- just threads schema.connect()'s own
        # new parameter through; see that function's docstring for the full
        # writeup. Defaults to True, i.e. unchanged pre-existing behavior.
        self._conn = connect(db_path, check_wal_bloat=check_wal_bloat)
        # Injectable so tests (and any future "which volume?" config) don't depend on the
        # real filesystem's free space -- defaults to the actual disk holding the DB file.
        self._disk_free_bytes_fn = disk_free_bytes_fn or self._real_disk_free_bytes

    def _real_disk_free_bytes(self) -> int:
        directory = Path(self.db_path).resolve().parent
        if self.db_path == ":memory:":
            directory = Path(".").resolve()
        return shutil.disk_usage(directory).free

    @property
    def connection(self):
        """The underlying sqlite3.Connection, exposed deliberately (not just via the
        private `_conn`) as the escape hatch for read-only, ad-hoc SQL that `search()`'s
        fixed filter set can't express -- e.g. US-08's query-language engine compiles a
        boolean AND/OR/NOT tree straight to SQL against `log_records`/`log_records_fts`
        rather than this class trying to anticipate every possible query shape. Callers
        should treat this as read-mostly: writes should still go through insert()/
        enforce_retention() so the FTS triggers and idempotency guarantees stay intact."""
        return self._conn

    def close(self) -> None:
        self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ---- writes ----

    def insert(self, record: Any, stored_at: Optional[float] = None) -> bool:
        """Inserts one NormalizedLogRecord-like object. Returns False (no-op, not an
        error) if a record with this id is already stored -- makes re-ingestion after
        a restart/crash safe to just replay rather than needing its own dedup logic.

        2026-09-07: commit routed through `_commit_or_raise_disk_full()`
        -- see that method's own docstring for why a bare `self._conn.
        commit()` here has the same disk-full gap `insert_many()`'s final
        commit had, even though this single-row path is used far less
        often in practice."""
        inserted = self._insert_row(record, stored_at)
        self._commit_or_raise_disk_full()
        return inserted

    def _insert_row(self, record: Any, stored_at: Optional[float] = None) -> bool:
        """Executes the INSERT for one record but does NOT commit -- shared by
        insert() (commits immediately, one row at a time) and insert_many()
        (batches every row into a single commit; see that method's docstring
        for why the two need different commit granularity).

        Disclosed deviation (added 2026-08-12, after Gal hit
        `OverflowError: Python int too large to convert to SQLite INTEGER`
        mid-ingest, which crashed out of `_on_worker_finished` entirely --
        no record got stored, the progress bar stayed stuck on "Saving...",
        and the Add Logs queue never advanced to the next file, which is
        indistinguishable from a real freeze from where Gal was sitting):
        one pathological record (a `file_offset`/`line_number` outside
        SQLite's 64-bit INTEGER range -- see the second bug fixed
        alongside this one, ingest_pipeline.py's real_context_lines/
        watcher.py notes) used to take the ENTIRE batch down with it,
        since sqlite3 raises OverflowError before the statement even
        executes. A single bad row out of tens of thousands should be
        skipped and logged, not lose the whole file's worth of otherwise-
        good records. Also broadened to sqlite3.Error for the same reason
        -- any other single-row constraint/type problem should be
        isolated the same way, not propagate up through insert_many() ->
        add_records() -> _on_worker_finished() and abort mid-file.

        Second disclosed deviation on this method (added 2026-08-25, US-40
        part 6): `import time` used to sit HERE, inside the function body,
        instead of at module level -- meaning it ran on every single call,
        i.e. once per record. insert_many()'s loop (below) calls this once
        per row with no batching, so a 20,000-record chunk paid for
        20,000 real passes through Python's import machinery, not one.
        A live py-spy dump Gal captured on his machine (2026-08-25, while
        running 3-4 concurrent imports) caught a worker thread
        `active+gil` stuck inside CPython's own import loader, called
        directly from this line, while other ingest worker threads sat
        `idle` inside their own concurrent `_insert_row` calls -- i.e.
        genuine cross-thread contention on the import system's per-module
        lock, repeated thousands of times per chunk, which is exactly the
        kind of thing that can make the GIL bounce around and the UI feel
        intermittently unresponsive under concurrent-import load. `time`
        is now imported once at module level like every other import in
        this file -- zero behavior change, just removes a redundant,
        contended import-machinery call from the hottest loop in the
        whole ingestion path."""
        record_tags = list(record.tags)
        params = (
            record.id,
            record.timestamp.isoformat() if getattr(record, "timestamp", None) else None,
            _severity_str(record.severity),
            record.source,
            record.logger,
            record.message,
            record.stack_trace,
            json.dumps(record_tags),
            record.raw_line,
            record.format,
            json.dumps(list(record.redacted_fields)),
            record.file_offset,
            record.line_number,
            record.ingested_at,
            stored_at if stored_at is not None else time.time(),
            # is_reference_file (v4.9.73): kept in sync with the tags JSON
            # array at write time -- see schema.py's
            # ensure_reference_file_index() for the full root-cause/fix
            # writeup (the query-speed problem this solves). A record can
            # only ever arrive here already carrying the "reference_file"
            # tag via ingest_pipeline.py's own non-streaming all-or-nothing
            # check (the streaming path tags AFTER the fact instead --
            # see retag_source_as_reference_file() below, which keeps this
            # column in sync for that path too).
            1 if "reference_file" in record_tags else 0,
            # is_timestamp_fallback (US-77, 2026-09-02): same
            # kept-in-sync-at-write-time pattern as is_reference_file just
            # above -- see schema.py's ensure_timestamp_fallback_index()
            # for the full root-cause/fix writeup (fallback-timestamped
            # rows flooding Log Explorer's "latest" ranking). Unlike
            # is_reference_file, a record can only ever arrive here with
            # (or without) the "timestamp_fallback" tag already decided --
            # normalizer.py always sets it inline, before the record ever
            # reaches storage, so there's no equivalent streaming
            # after-the-fact retag path to also keep in sync (contrast
            # retag_source_as_reference_file() below).
            1 if "timestamp_fallback" in record_tags else 0,
            # is_own_log (US-81, 2026-09-02): same kept-in-sync-at-write-time
            # pattern as is_timestamp_fallback just above -- see schema.py's
            # ensure_own_log_index() for the full root-cause/fix writeup
            # (LogScan's own operational log permanently winning the
            # "latest" ranking while the app is running). Same as
            # timestamp_fallback, normalizer.py always decides "own_log"
            # inline, before a record ever reaches storage -- no equivalent
            # streaming after-the-fact retag path needed here either.
            1 if "own_log" in record_tags else 0,
        )
        try:
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO log_records
                    (id, timestamp, severity, source, logger, message, stack_trace, tags,
                     raw_line, format, redacted_fields, file_offset, line_number, ingested_at, stored_at,
                     is_reference_file, is_timestamp_fallback, is_own_log)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                params,
            )
        except sqlite3.Error as exc:
            # 2026-09-05: disk-full is deliberately NOT treated like every
            # other sqlite3.Error below -- see DiskFullError's own
            # docstring (top of this module) for why silently skipping and
            # continuing is actively harmful for this specific condition,
            # unlike a single malformed/out-of-range row.
            if _is_disk_full_error(exc):
                raise DiskFullError(str(exc)) from exc
            logger.warning(
                "skipping one unstorable record (id=%r, source=%r, line=%r): %s",
                getattr(record, "id", "?"),
                getattr(record, "source", "?"),
                getattr(record, "line_number", "?"),
                exc,
            )
            return False
        except OverflowError as exc:
            logger.warning(
                "skipping one unstorable record (id=%r, source=%r, line=%r): %s",
                getattr(record, "id", "?"),
                getattr(record, "source", "?"),
                getattr(record, "line_number", "?"),
                exc,
            )
            return False
        return cur.rowcount > 0

    def insert_many(
        self,
        records: Iterable[Any],
        on_progress: Optional[Callable[[int], None]] = None,
        progress_every: int = 500,
        should_cancel: Optional[Callable[[], bool]] = None,
    ) -> int:
        """Returns the number of records actually inserted (excludes duplicates).

        Batches every record into ONE transaction/commit instead of calling
        insert() per record (disclosed deviation -- see
        _vendored_storage/__init__.py). insert()'s one-commit-per-row
        behavior is fine for the odd standalone insert, but committing is a
        real disk flush: for a real ingested file (Gal, 2026-08-12: a
        51MB/~150,000-record file), that's ~150,000 synchronous flushes
        called from the UI thread -- minutes of a frozen, "Not Responding"
        window, not because parsing was slow (that part already runs on a
        background thread, see ingest_worker.py) but because storing the
        parsed result afterward was. One commit for the whole batch turns
        that into a fraction of a second.

        `on_progress`/`progress_every` (added 2026-08-12, third disclosed
        deviation in this file -- see _vendored_storage/__init__.py):
        purely additive and optional, default None preserves the exact
        prior behavior. This decouples two things that used to be
        conflated: how often the WHOLE batch commits to disk (still
        exactly once, at the end -- unchanged) from how often a caller
        gets a chance to do something else (e.g. pump the Qt event loop)
        partway through a big batch. The caller used to get this by
        calling insert_many() repeatedly in small pieces from the outside
        (add_logs_view.py's old chunking), one commit per piece -- which
        seemed harmless until logscan.log showed each 5,000-record piece's
        commit alone taking 1.6-6.5 SECONDS on Gal's real machine (~30
        such stalls back to back per ~150,000-record file is exactly what
        Windows was flagging "Not Responding" for). Calling on_progress
        from inside a single still-one-commit batch gets the same "stay
        responsive" benefit without paying an extra fsync at every
        checkpoint -- only the one at the very end, same as before.

        `should_cancel` (added 2026-08-12, same day, fourth disclosed
        deviation -- after Gal's logscan.log showed a 208MB/~1,000,000-
        record file taking 4.5 MINUTES to store, with the Cancel button
        disabled for that entire phase -- an uninterruptible multi-minute
        wait with no way out): checked at the same progress_every
        checkpoints as on_progress. If it returns True, the loop stops
        inserting further records immediately, commits whatever WAS
        already inserted, and returns early. That partial progress is
        KEPT, not rolled back -- throwing away several minutes of real
        disk work on cancel would be worse than a partially-stored file,
        and `INSERT OR IGNORE`'s existing id-based dedup means re-adding
        the same file later safely picks up only the records that didn't
        make it in yet, not a fresh duplicate copy of everything.

        v4.9.155 (2026-09-08, real evidence -- Gal's own logscan.log, AC
        "yes there was a short freeze"): `search_service.add_records()`'s
        own timing line has, on Gal's real machine, shown numbers this
        function's simple row-insert-loop-plus-one-commit shape can't
        explain on its own -- most strikingly `stored 259/259 records in
        131.820s` (real evidence, same session that also produced a
        130.404s `connect()` `open=` stall -- see schema.py's own
        v4.9.150 comment -- at the exact same second, while a large
        concurrent `a.zip` import was mid-flight and had just been
        cancelled). 259 rows cannot plausibly take 131.8s in either the
        pure-Python insert loop or the SQLite commit alone under normal
        conditions -- but which of the two it actually is changes what
        the next fix would even target (per-row overhead vs. a
        commit-time OS/lock-level stall, the same class of Windows
        mandatory-file-locking contention already confirmed at the
        connect()/open() call site). Rather than guess, this adds the
        same "stay silent below 1.0s, log a segment breakdown above it"
        diagnostic already proven out by schema.connect()'s own v4.9.150
        instrumentation: the row-insert loop and the final commit are
        now timed separately, so the *next* time this happens, the log
        line itself says which one was slow instead of needing a fresh
        multi-log investigation to guess. Purely additive -- no behavior
        change, only a new log line that stays silent in the overwhelming
        majority of calls (anything under 1.0s total, i.e. virtually
        every real call in this project's own evidence so far)."""
        count = 0
        total = 0
        _insert_many_started = time.perf_counter()
        try:
            for total, r in enumerate(records, start=1):
                if self._insert_row(r):
                    count += 1
                if total % progress_every == 0:
                    if on_progress is not None:
                        on_progress(total)
                    if should_cancel is not None and should_cancel():
                        self._commit_or_raise_disk_full()
                        return count
        except DiskFullError:
            # 2026-09-05: same "partial progress is kept, not rolled back"
            # principle should_cancel()'s own early return above already
            # follows -- whatever records DID fit before the disk filled
            # up are real, valid, already-parsed records; throwing them
            # away on top of the disk-full condition itself would make a
            # bad situation worse for no reason. Re-raised (not swallowed)
            # so the caller -- all the way up through add_records() to
            # ingest_worker.py's run() -- can react to this SPECIFIC,
            # systemic condition distinctly from an ordinary per-file
            # error (see DiskFullError's own docstring for why that
            # distinction matters here).
            #
            # 2026-09-07: this "save partial progress" commit is
            # deliberately best-effort now, not the bare `self._conn.
            # commit()` this used to be -- if the disk is GENUINELY,
            # completely full (not just full enough to fail the row that
            # already triggered DiskFullError above), this commit can
            # itself raise the exact same disk-full OperationalError,
            # which would otherwise replace the DiskFullError already in
            # flight with a second, raw, unhandled one -- silently
            # defeating the whole point of this except clause. Any
            # failure here is logged and swallowed; the original
            # DiskFullError below always still propagates either way.
            try:
                self._conn.commit()
            except sqlite3.Error as commit_exc:
                logger.warning(
                    "insert_many: could not commit partial progress before disk-full "
                    "propagates (disk may be completely full): %s",
                    commit_exc,
                )
            raise
        _row_insert_loop_elapsed = time.perf_counter() - _insert_many_started
        _commit_started = time.perf_counter()
        self._commit_or_raise_disk_full()
        _commit_elapsed = time.perf_counter() - _commit_started
        _total_elapsed = time.perf_counter() - _insert_many_started
        if _total_elapsed > 1.0:
            logger.warning(
                "insert_many: took %.3fs total -- breakdown: row_inserts=%.3fs commit=%.3fs (rows=%d)",
                _total_elapsed, _row_insert_loop_elapsed, _commit_elapsed, total,
            )
        if on_progress is not None and total and total % progress_every != 0:
            on_progress(total)  # final call always reflects the true total, not just the last checkpoint
        return count

    def _commit_or_raise_disk_full(self) -> None:
        """Commits the current transaction, converting a disk-full
        `sqlite3.OperationalError` into `DiskFullError` the same way
        `_insert_row()` already does for the INSERT statements themselves.

        2026-09-07 (real bug per Gal's own logscan.log): `insert_many()`'s
        own final commit -- the ordinary, no-error-during-the-loop
        completion path -- used to be a bare `self._conn.commit()` with no
        error handling at all, entirely OUTSIDE the `try`/`except
        DiskFullError` block that only ever wrapped the per-row insert
        loop. SQLite can succeed at every individual `INSERT` (staged in
        the rollback journal / page cache) and only fail once it actually
        has to flush those pages to disk at COMMIT time -- exactly the gap
        this let through. Confirmed directly from Gal's log: his real
        `HDFS_v1.zip` disk-full surfaced as `Ingest failed with an
        unexpected error ... OperationalError: database or disk is full`
        (the GENERIC, unhandled-exception path) instead of the dedicated
        disk_full handling -- which let the import queue advance straight
        to the NEXT file, `HDFS_v2.zip`, wasting another ~49 minutes
        retrying against an already-full disk before ITS disk-full
        happened to be caught by `_insert_row()`'s own check instead and
        finally paused the queue like it was supposed to the first time.

        Shared by every commit site in `insert_many()` (the `should_cancel`
        early return, and the normal end-of-loop completion) so this gap
        can't reopen at a second call site the same way it did here."""
        try:
            self._conn.commit()
        except sqlite3.OperationalError as exc:
            if _is_disk_full_error(exc):
                raise DiskFullError(str(exc)) from exc
            raise

    def retag_source_as_reference_file(self, source: str) -> int:
        """US-40 (2026-08-19, seventh disclosed deviation -- see this
        package's own __init__.py). Appends the "reference_file" tag to
        every already-stored row for `source` that doesn't already have
        it. Added specifically because a STREAMING ingest (see
        ingest_pipeline.py's US-40 update) can no longer do the
        all-or-nothing "every record in this file was unrecognized"
        reference-file check inline before returning, the way the
        original, non-streaming ingest_file() still does -- by the time a
        streamed file reaches end-of-file, every record has already been
        committed. This is the same tag, applied after the fact instead
        of before, via a single scoped UPDATE rather than needing the
        whole file's records in memory again.

        Uses SQLite's built-in JSON1 functions (confirmed available in
        this environment) rather than reading every row back into Python
        and re-writing it one at a time -- one statement, one commit,
        regardless of how many rows `source` has. Idempotent: a row that
        already carries the tag (e.g. a re-ingest of the same file) is
        left untouched, matched via a correlated json_each() rather than
        a raw substring check, so a tag name that happened to be a
        substring of another tag could never cause a false skip.

        Returns the number of rows actually updated (0 is a normal,
        harmless outcome -- e.g. every row already had the tag, or
        `source` matched no rows at all)."""
        # is_reference_file (v4.9.73) set alongside the tags JSON update in
        # the SAME statement -- see schema.py's ensure_reference_file_index()
        # for the full root-cause/fix writeup this keeps in sync with. Must
        # stay in this one UPDATE, not a second follow-up statement: a
        # second statement would be a second, separately-committable write
        # that could observably diverge from the first under a crash
        # between them, reintroducing exactly the "row-store and index
        # silently drift apart" failure mode this package's own module
        # docstring says triggers are used to avoid elsewhere.
        cur = self._conn.execute(
            """
            UPDATE log_records
            SET tags = json_insert(tags, '$[#]', 'reference_file'),
                is_reference_file = 1
            WHERE source = ?
              AND NOT EXISTS (
                  SELECT 1 FROM json_each(log_records.tags) WHERE json_each.value = 'reference_file'
              )
            """,
            (source,),
        )
        self._conn.commit()
        return cur.rowcount

    # ---- reads ----

    def count(self) -> int:
        return self._conn.execute("SELECT COUNT(*) FROM log_records").fetchone()[0]

    def get_by_id(self, record_id: str) -> Optional[dict]:
        row = self._conn.execute("SELECT * FROM log_records WHERE id = ?", (record_id,)).fetchone()
        return _row_to_dict(row) if row else None

    def search(
        self,
        query: Optional[str] = None,
        severity: Optional[str] = None,
        source: Optional[str] = None,
        format: Optional[str] = None,
        since: Optional[str] = None,
        until: Optional[str] = None,
        limit: int = 50,
    ) -> List[dict]:
        """Full-text search over message/stack_trace/raw_line (FTS5, bm25-ranked) when
        `query` is given; otherwise returns the most recent records first. All filter
        args are optional and combine with AND. `since`/`until` are ISO 8601 timestamp
        strings (inclusive) filtering on the record's `timestamp` column -- safe to rely
        on for range queries because US-06's Normalizer always populates `timestamp` with
        at least a best-effort value, never leaves it blank."""
        where = []
        params: List[Any] = []

        if query:
            base = (
                "SELECT lr.*, bm25(log_records_fts) AS rank FROM log_records lr "
                "JOIN log_records_fts ON log_records_fts.rowid = lr.rowid "
                "WHERE log_records_fts MATCH ?"
            )
            params.append(query)
            order = "ORDER BY rank"
        else:
            base = "SELECT lr.* FROM log_records lr WHERE 1=1"
            order = "ORDER BY lr.ingested_at DESC"

        if severity:
            where.append("lr.severity = ?")
            params.append(_severity_str(severity))
        if source:
            where.append("lr.source = ?")
            params.append(source)
        if format:
            where.append("lr.format = ?")
            params.append(format)
        if since:
            where.append("lr.timestamp >= ?")
            params.append(since)
        if until:
            where.append("lr.timestamp <= ?")
            params.append(until)

        sql = base + ("".join(f" AND {c}" for c in where)) + f" {order} LIMIT ?"
        params.append(limit)
        rows = self._conn.execute(sql, params).fetchall()
        return [_row_to_dict(r) for r in rows]

    # ---- retention (US-01 confirmed: 30-day window OR 5GB-free-disk hard trigger,
    #      whichever fires, oldest-first deletion, not configurable) ----

    def enforce_retention(self, now: float) -> RetentionResult:
        cutoff = now - self.MAX_AGE_DAYS * 86400
        deleted_by_age = self._delete_where("ingested_at < ?", (cutoff,))
        if deleted_by_age:
            self._conn.execute("PRAGMA incremental_vacuum")
            self._conn.commit()

        deleted_by_disk_pressure = 0
        free_bytes = self._disk_free_bytes_fn()
        # Delete oldest-first in small batches, rechecking free space after each batch,
        # until either we clear the threshold or run out of rows -- avoids deleting more
        # than necessary, and avoids re-statting the disk on every single row.
        BATCH = 100
        while free_bytes < self.MIN_FREE_DISK_BYTES:
            n = self._delete_oldest(BATCH)
            if n == 0:
                break
            deleted_by_disk_pressure += n
            self._conn.execute("PRAGMA incremental_vacuum")  # actually return freed pages to the OS
            self._conn.commit()
            free_bytes = self._disk_free_bytes_fn()

        return RetentionResult(
            deleted_by_age=deleted_by_age,
            deleted_by_disk_pressure=deleted_by_disk_pressure,
            remaining=self.count(),
            free_bytes_after=free_bytes,
        )

    def _delete_where(self, clause: str, params: tuple) -> int:
        cur = self._conn.execute(f"DELETE FROM log_records WHERE {clause}", params)
        self._conn.commit()
        return cur.rowcount

    def _delete_oldest(self, n: int) -> int:
        cur = self._conn.execute(
            "DELETE FROM log_records WHERE rowid IN "
            "(SELECT rowid FROM log_records ORDER BY ingested_at ASC LIMIT ?)",
            (n,),
        )
        self._conn.commit()
        return cur.rowcount
