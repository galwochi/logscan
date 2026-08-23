"""Wires US-07's Storage & Index (`_vendored_storage/`) and US-08's Query
Language (`_vendored_query/`) into a single app-level object the UI talks
to: `SearchService`. This is US-14's persistence/search layer -- the piece
flagged as "not yet in scope" in US-13's notes ("no persistence between
launches ... also wires Explorer search to US-08's query language").

Before this module, ingested records lived only in the in-memory
`IngestedStore` (this session's Add Logs list) -- gone on app restart, and
with no real search beyond "everything currently loaded, in one big
table". `SearchService` instead writes every ingested record into a real
SQLite database (via `LogStore`), so:

  1. Records persist across app restarts (US-07's job, now actually wired
     into the app for the first time).
  2. Log Explorer can run real filtered/full-text search over ALL ingested
     records, not just render whatever's in memory this session.

## How filters compose (severity/source/tag/query/time range, per US-14's AC)

`search()` takes the Explorer's filter-panel state directly (lists of
checked severities/sources, checked tags, since/until, and the free-text
query box) and builds ONE composite query:

    (severity:A OR severity:B ...) AND (source:X OR source:Y ...)
    AND since:... AND until:... AND <user's free-text query, parsed as-is>

built as an AST (`_vendored_query.ast_nodes`) directly from the UI's
checkbox/field state -- not as a hand-formatted query string re-parsed
through `tokenize()`/`parse()` -- so there's no risk of a source path or
severity value accidentally containing characters the query language's
lexer would misread (e.g. a colon in a Windows path). Only the user's own
free-text query box goes through `parse()`, since that's the one part
that's actually hand-typed query syntax.

`tags` is filtered client-side in Python after the SQL query returns,
because tags are stored as a JSON array column, not an indexed/queryable
field in US-08's language yet (explicitly flagged as future work in that
project's own README) -- fine here since results are already capped (see
MAX_RESULTS below). Matching is OR across `tags` (any checked tag makes a
row match), same as severities/sources -- but unlike those two fields,
"every tag box checked" deliberately does NOT collapse to "no filter".
Every record has exactly one severity and one source, so checking every
box there really does mean "match everything" -- there is no record a
severity/source filter could ever exclude by being exhaustive. Tags are
different: a record can carry zero tags, so "match any of these N tags"
is a real, narrower filter than "no filter at all" even when N is every
tag that exists -- it still excludes untagged records, which "no filter"
would not. See US-55 (2026-08-23) for the real bug this fixed: checking
multiple Tag boxes at once used to silently fall back to "no filter".
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from logscan_desktop_app._vendored_query.ast_nodes import And, Field, Or
from logscan_desktop_app._vendored_query.compiler import compile_ast
from logscan_desktop_app._vendored_query.errors import QueryError
from logscan_desktop_app._vendored_query.parser import parse as parse_query
from logscan_desktop_app._vendored_storage.schema import checkpoint_wal_truncate_with_retry
from logscan_desktop_app._vendored_storage.store import LogStore, row_to_dict
from logscan_desktop_app.app_logging import get_logger

logger = get_logger(__name__)

__all__ = [
    "SearchService",
    "SearchResult",
    "QueryError",
    "default_db_path",
    "KNOWN_TAGS",
    "DETECTION_MAX_RECORDS",
]

# Every tag normalizer.py (US-06) can attach to a record, per its own
# source (see _vendored_ingestion/normalizer.py) -- offered as the Tag
# filter's dropdown options in Explorer, since there's no dynamic
# "distinct tags actually in the store" query (tags aren't an indexed
# column -- see module docstring).
#
# "reference_file" added 2026-08-18, AC per Gal: files like
# abnormal_label.txt/anomaly_labels.txt aren't logs at all (no
# timestamp/severity on any line) -- ingest_pipeline.py tags every record
# from such a file "reference_file" so Explorer can filter/label them
# distinctly instead of showing a wall of misleading UNKNOWN severities.
#
# "blank_line" added 2026-08-21, per Gal, following the "blank message
# line" investigation (US-45): a genuinely empty source line still becomes
# its own real record (normalizer.py) -- never silently dropped, per this
# project's established "every line is accounted for" principle -- but is
# hidden from Explorer's DEFAULT view by _search() below, since it's pure
# visual noise (real example: anomaly_labels.txt's blank line 2). Still
# fully visible by explicitly checking the "Blank source line" tag filter.
KNOWN_TAGS = ["unrecognized", "multiline", "timestamp_fallback", "reference_file", "timestamp_from_filename", "blank_line", "no_native_severity"]

# Tag(s) hidden from Explorer's default (no-tag-selected) view -- see
# "blank_line"'s own comment above. Checking that tag explicitly (whether
# it's the only tag checked or one of several -- see US-55) still shows
# it, via the `if tags:` branch in _search() below, which takes priority
# over this default-hide list. "no_native_severity" added 2026-08-21
# (US-48, per Gal, re: Mac.log's 342,000+ UNKNOWN-severity rows) -- same
# rationale as blank_line: real, accounted-for records that are pure
# visual noise in the default view, never silently dropped, still fully
# visible via the tag filter.
_HIDDEN_BY_DEFAULT_TAGS = frozenset({"blank_line", "no_native_severity"})

# Total rows one search() call will fetch/render, across ALL matching
# ingested files -- not per-file like v3.1's MAX_TABLE_ROWS_PER_FILE (that
# cap's own notice promised "full search across every record arrives with
# US-14's storage/query indexing" -- this is that arriving). Still capped
# because rendering an unbounded QTableWidget is the same freeze risk
# fixed in v3.1; a search this wide should be narrowed with filters
# instead of rendered in full.
MAX_RESULTS = 2000

# Total rows one records_for_detection() call will fetch, for Issues/Alert
# Center's clustering/ranking/spike-detection (v4.8, wiring US-09/US-10/
# US-11's already-built packages to real data for the first time -- see
# detection_service.py). Deliberately a MUCH higher cap than MAX_RESULTS
# above: unlike Explorer's search() (a user-narrowed page of results meant
# to be read row by row), clustering/ranking/spike-detection need to see
# as much of the real dataset as possible to produce an honest picture --
# capping this the same as MAX_RESULTS would silently under-count
# occurrences and under-detect spikes for any file bigger than 2,000
# records, which every real file in this project's own testing has been.
# 200,000 was chosen by timing cluster_records()+rank_issues()+
# detect_spikes() together against 200,000 synthetic ERROR records (see
# tests/test_detection_service.py's own perf test): well under a second
# locally, with real per-record throughput on Gal's machine historically
# running slower than this project's dev sandbox (see
# _vendored_storage/__init__.py's fourth disclosed deviation) -- so this
# is a deliberately conservative starting point, not a hard ceiling this
# story claims is definitely fast enough on every real machine. A
# truncated result is never silent: records_for_detection() reports
# whether it hit the cap, and both Issues and Alert Center surface that
# in their subtitle so "have we seen everything?" always has an honest
# answer on screen.
DETECTION_MAX_RECORDS = 200_000

# Minimum newly-inserted records in one add_records() call before it's
# worth spending a WAL checkpoint on (v4.9.3, 2026-08-13 -- see
# add_records()'s own comment for the full story). Chosen well below the
# ~1,000,000-record files that actually triggered this in Gal's own logs,
# but well above ordinary small file adds (most real files in this
# project's own testing are a few thousand records at most) so routine
# single-file adds never pay for a checkpoint that wouldn't meaningfully
# shrink an already-small WAL.
_WAL_CHECKPOINT_THRESHOLD = 50_000


def default_db_path() -> str:
    """Where the real, persistent database lives when the caller doesn't
    override it -- a dotfile under the user's home directory, created on
    first use. Not OS-specific (e.g. via QStandardPaths) on purpose: this
    module intentionally has zero Qt/PySide6 imports so it can be
    unit-tested with plain pytest, no QApplication/qtbot required."""
    directory = Path.home() / ".logscan"
    directory.mkdir(parents=True, exist_ok=True)
    return str(directory / "logscan.db")


@dataclass
class SearchResult:
    """One page of search results plus the bookkeeping the UI needs to
    show an honest "N of M" / cap notice, exactly like v3.1's
    per-file cap notice did for the old unindexed table."""

    records: List[Dict[str, Any]]
    total_matches: int  # true count of everything matching (before MAX_RESULTS truncation)
    # How many rows in the just-fetched page (before this row count) were
    # stripped out by the _HIDDEN_BY_DEFAULT_TAGS filter below -- 0 unless
    # `tags` was None/empty (that filter only ever runs in that branch of
    # _search()). See that branch's own comment (2026-08-23, real bug per
    # Gal: searching `severity:N/A OR severity:unknown` against a database
    # containing Mac.log-shaped records showed "Showing 0 of at least
    # 191,862 matching records" with an empty table -- every one of the
    # fetched page's rows carried "no_native_severity", the exact tag this
    # query was implicitly asking for, so the default-hide filter silently
    # stripped the entire page while total_matches stayed at the real,
    # unadjusted 191,862. This field lets the view tell THAT apart from an
    # honest zero, instead of showing an unexplained, misleading "0 of N".
    hidden_by_default_count: int = 0

    @property
    def truncated(self) -> bool:
        return self.total_matches > len(self.records)


class SearchService:
    """Owns the persistent LogStore and composes Explorer's filter-panel
    state into real, indexed queries against it. One instance lives on
    MainWindow (same lifetime pattern as the old IngestedStore) and is
    shared between AddLogsView (writes, via add_records) and ExplorerView
    (reads, via search)."""

    def __init__(self, db_path: Optional[str] = None) -> None:
        self.db_path = db_path or default_db_path()
        self.store = LogStore(self.db_path)
        self._ensure_ingested_files_table()

    def close(self) -> None:
        self.store.close()

    # ---- "already imported" file fingerprints (2026-08-16, AC per Gal:
    # "we need to add check for already imported logs that won't enter
    # duplications to the db") ----
    #
    # IMPORTANT: this is NOT what prevents duplicate rows -- that's already
    # guaranteed, unconditionally, by normalizer.py's deterministic
    # per-record id (source path + byte offset + line number, see that
    # module's v4.2 fix) plus LogStore.insert_many()'s `INSERT OR IGNORE`.
    # Re-adding the exact same file has NEVER been able to create a
    # duplicate row since that fix, with or without this table.
    #
    # What THIS adds is skipping the WORK of re-discovering that: without
    # it, AddLogsView re-reads a file from disk, re-parses every line, and
    # attempts (and silently discards) an insert for every single record
    # every time a file is dropped again -- even if nothing about it has
    # changed since the last time it was fully imported. Confirmed real and
    # wasteful in Gal's own logscan.log: `add_records: stored 0/N records`
    # lines taking 7-31 seconds each for files that hadn't changed at all
    # (flagged, not yet fixed, in the "Not yet in scope" section of the
    # project notes before this). AddLogsView.ingest_paths() now calls
    # file_fingerprint() before queuing a path at all, and skips straight
    # to a "skipped, already imported" recent-list entry when the file's
    # CURRENT (size, mtime) exactly matches what was recorded the last time
    # it was successfully (not cancelled, not errored) fully stored -- one
    # os.stat() call instead of a full re-read/re-parse/re-hash.
    #
    # A file that's been appended to or otherwise modified always has a
    # different size and/or mtime, so it's never skipped -- it gets fully
    # re-ingested (old lines safely no-op via the id-based dedup above; new
    # lines get stored for real), and its fingerprint is updated to match
    # the new file once that finishes.
    #
    # Deliberately its own small table here, not touched in
    # `_vendored_storage/schema.py`: that file is US-07's vendored schema
    # and stays byte-for-byte unmodified per this project's own convention
    # (see that file's own header) -- this table is purely an
    # AddLogsView-facing optimization, owned by this (non-vendored) module,
    # created lazily on the same connection/database file everything else
    # already uses.

    def _ensure_ingested_files_table(self) -> None:
        self.store.connection.execute(
            """
            CREATE TABLE IF NOT EXISTS ingested_files (
                source           TEXT PRIMARY KEY,
                size             INTEGER NOT NULL,
                mtime            REAL NOT NULL,
                last_ingested_at REAL NOT NULL
            )
            """
        )
        self.store.connection.commit()

    def file_fingerprint(self, source: str) -> Optional[Tuple[int, float]]:
        """(size, mtime) recorded the last time `source` was fully,
        successfully imported -- or None if it's never been imported (or
        the last attempt was cancelled/errored, which never records one).
        AddLogsView compares this against the file's CURRENT os.stat()
        result to decide whether it's safe to skip re-ingesting it."""
        row = self.store.connection.execute(
            "SELECT size, mtime FROM ingested_files WHERE source = ?", (source,)
        ).fetchone()
        if row is None:
            return None
        return (row["size"], row["mtime"])

    def record_file_fingerprint(self, source: str, size: int, mtime: float) -> None:
        """Called by AddLogsView once a file has been fully stored (never
        for a cancelled or errored import -- see its own docstring)."""
        self.store.connection.execute(
            """
            INSERT INTO ingested_files (source, size, mtime, last_ingested_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(source) DO UPDATE SET
                size = excluded.size,
                mtime = excluded.mtime,
                last_ingested_at = excluded.last_ingested_at
            """,
            (source, size, mtime, time.time()),
        )
        self.store.connection.commit()

    # ---- writes ----

    def add_records(
        self,
        records: Sequence[Any],
        on_progress: Optional[Callable[[int], None]] = None,
        progress_every: int = 500,
        should_cancel: Optional[Callable[[], bool]] = None,
    ) -> int:
        """Persists newly-ingested NormalizedLogRecords. Returns how many
        were actually new (LogStore.insert_many dedupes by id already --
        re-adding the same file twice, e.g. after a restart, is a safe
        no-op, not duplicate rows).

        Logs how long this took (2026-08-12): this call is the one that
        re-froze the UI on a 51MB file -- one commit per record, called
        synchronously from the UI thread. insert_many() itself is fixed
        (see _vendored_storage/__init__.py), but this log line stays so
        the next time something's slow, it shows up as a number in
        logscan.log instead of needing to be re-diagnosed from scratch.

        `on_progress`/`progress_every`/`should_cancel` (added 2026-08-12):
        thin passthrough to LogStore.insert_many()'s new parameters of the
        same names -- see that method's docstring for the full story
        (real logscan.log from Gal showed each old 5,000-record chunk's
        own commit taking 1.6-6.5s on his machine, and separately that a
        ~1,000,000-record file took 4.5 minutes to store with no way to
        cancel; this is what replaced chunking-by-repeated-calls with one
        real commit, many cheap progress checkpoints, and a real way to
        stop partway through)."""
        if not records:
            return 0
        started = time.perf_counter()
        inserted = self.store.insert_many(
            records, on_progress=on_progress, progress_every=progress_every, should_cancel=should_cancel
        )
        elapsed = time.perf_counter() - started
        level = logger.warning if elapsed > 1.0 else logger.info
        level("add_records: stored %d/%d records in %.3fs", inserted, len(records), elapsed)

        # WAL checkpoint after a large insert (2026-08-13, AC per Gal:
        # "not responding again" -- the SAME logscan.log that showed the
        # slow single-search case above also showed something the
        # COUNT(*) OVER() fix (see _search()'s own comment) can't explain:
        # a search matching only 84 rows -- nowhere near MAX_RESULTS, never
        # truncated, so even the OLD double-query code would only have run
        # ONE query for it -- still took 21.033s, logged right after a
        # single file finished storing 1,033,150 records in 396.6s (6.6
        # minutes). journal_mode=WAL (schema.py) means every write appends
        # to a separate .wal file rather than the main database file, and
        # SQLite's own automatic checkpointing is "passive" (best-effort,
        # skipped outright if it can't get the lock it needs) -- a single
        # transaction this large, on a real disk this slow, can leave a
        # multi-hundred-MB .wal file sitting there uncheckpointed, and
        # EVERY subsequent read (a search that only touches 84 final rows
        # included) has to reconcile against that whole file rather than a
        # clean, compact main database. A `TRUNCATE` checkpoint forces the
        # WAL back into the main file and truncates it to empty, which is
        # exactly what restores normal read speed -- run here, once, right
        # after a large insert actually finishes (not after every small
        # file, which would just add needless overhead for no benefit).
        # Wrapped defensively: a checkpoint that can't complete (e.g. a
        # concurrent reader briefly holding a lock) must never turn a
        # successful store into a failure -- it'll simply catch up on a
        # later checkpoint instead.
        #
        # v4.9.35: this used to try the checkpoint exactly ONCE and give up
        # silently on busy=1 -- real evidence from Gal's own logscan.log
        # (AC: "UI hang for several seconds while searching/moving from tab
        # to tab") showed that's exactly what was happening, every time a
        # search or UI rebuild happened to hold an active read snapshot at
        # the moment a large insert finished: the checkpoint bailed out in
        # 0.000s, left the WAL bloated (seen up to 188MB/3699.7MB in his
        # real logs), and every subsequent read paid the cost of
        # reconciling against that whole bloated file until some LATER,
        # unrelated opportunity finally got a clean shot at checkpointing.
        # Now retries briefly instead of giving up on the first try -- see
        # checkpoint_wal_truncate_with_retry()'s own comment (schema.py)
        # for the full real-evidence writeup and why the retry budget is
        # sized the way it is. Safe to add the extra wait here for the same
        # reason `_BUSY_TIMEOUT_SECONDS` is safe: add_records() always runs
        # on StoreWorker's background thread, never the UI thread.
        if inserted >= _WAL_CHECKPOINT_THRESHOLD:
            checkpoint_started = time.perf_counter()
            checkpoint_wal_truncate_with_retry(self.store.connection, "add_records: post-insert")
            logger.info(
                "add_records: WAL checkpoint after large insert finished in %.3fs (see line above for outcome)",
                time.perf_counter() - checkpoint_started,
            )

        return inserted

    def retag_source_as_reference_file(self, source: str) -> int:
        """US-40 (2026-08-19): thin passthrough to LogStore's own new
        method of the same name (see that method's docstring for the full
        story) -- called by IngestWorker once a STREAMING ingest finishes
        and reports `IngestResult.reference_file_sources` non-empty, since
        that check can no longer happen inline for a chunked/streamed
        ingest the way it still does for the non-streaming path."""
        updated = self.store.retag_source_as_reference_file(source)
        logger.info("retag_source_as_reference_file: tagged %d row(s) for source=%r", updated, source)
        return updated

    # ---- reads ----

    def count(self) -> int:
        return self.store.count()

    def has_any_records(self) -> bool:
        return self.count() > 0

    def distinct_sources(self) -> List[str]:
        # Timing added 2026-08-15 (v4.9.8, AC per Gal: "again UI freezing
        # for long seconds", with a screenshot showing Log Explorer
        # "(Not Responding)" mid-search). His own logscan.log proved the
        # query itself ("search: 97/97 matches in 0.119s") was NOT the
        # cause this time -- v4.9.7's fix is confirmed working (that same
        # log also shows the exact 507.604s regression it targets, still
        # present from BEFORE the v4.9.7 relaunch, never recurring after
        # it). Something else in the same click-to-freeze window is the
        # real culprit, but every other read on Explorer's critical path
        # (this one, called from `_rebuild_sources()` on every rebuild --
        # see explorer_view.py -- and `context_lines()` below, called on
        # every row click) had NO timing at all, unlike `search()` and
        # `add_records()`. Logged the same way those already are (INFO by
        # default, WARNING if it takes over 1s) so the NEXT freeze report
        # actually points at whichever of these is slow, instead of
        # guessing again.
        started = time.perf_counter()
        rows = self.store.connection.execute(
            "SELECT DISTINCT source FROM log_records ORDER BY source"
        ).fetchall()
        sources = [row["source"] for row in rows]
        elapsed = time.perf_counter() - started
        level = logger.warning if elapsed > 1.0 else logger.info
        level("distinct_sources: %d sources in %.3fs", len(sources), elapsed)
        return sources

    def time_bounds(self) -> Optional[tuple]:
        """(earliest, latest) ISO timestamp across every stored record, or
        None if the store is empty -- the default full window the
        histogram/time-range presets are computed relative to. Uses
        `timestamp`, not `ingested_at`: the histogram is about when things
        happened in the logs, not when LogScan happened to read them."""
        row = self.store.connection.execute(
            "SELECT MIN(timestamp) AS earliest, MAX(timestamp) AS latest "
            "FROM log_records WHERE timestamp IS NOT NULL"
        ).fetchone()
        if row is None or row["earliest"] is None:
            return None
        return (row["earliest"], row["latest"])

    def context_lines(
        self,
        source: str,
        target_line_number: int,
        before: int = 150,
        after: int = 150,
    ) -> List[Dict[str, Any]]:
        """The real records surrounding `target_line_number` within the
        same `source` file (AC per Gal 2026-08-11/2026-08-12: 150 lines
        before/after an error). Filters by a `line_number` range rather
        than "the 150 records immediately before/after in file order" --
        the difference only shows up for a file with multi-line entries
        (e.g. a stack trace spanning 6 physical lines still only "costs"
        1 record either way, but does cost 6 units of line-number range
        here): this is a deliberate trade-off so the lookup stays a
        single indexed-ish range query (no need to load and sort every
        record in a potentially huge file just to find one record's
        neighbors), and it's arguably the more literal reading of Gal's
        original wording -- "150 lines of the trace before and after" --
        than a strict record count ever was.

        Timing added 2026-08-15 (v4.9.8) -- same reasoning as
        `distinct_sources()` immediately above: this runs synchronously on
        the UI thread every time a row is clicked (`explorer_view.py`'s
        `_on_row_clicked()` -> `_render_detail()` -> `_context_lines_for()`
        -> here), and previously had no timing at all, unlike `search()`."""
        started = time.perf_counter()
        rows = self.store.connection.execute(
            "SELECT * FROM log_records WHERE source = ? AND line_number BETWEEN ? AND ? "
            "ORDER BY line_number, rowid",
            (source, max(0, target_line_number - before), target_line_number + after),
        ).fetchall()
        records = [row_to_dict(r) for r in rows]
        elapsed = time.perf_counter() - started
        level = logger.warning if elapsed > 1.0 else logger.info
        level("context_lines: %d records in %.3fs (source=%r target_line=%d)", len(records), elapsed, source, target_line_number)
        return records

    def records_for_detection(
        self,
        severities: Optional[Sequence[str]] = None,
        limit: int = DETECTION_MAX_RECORDS,
    ) -> tuple:
        """All stored records matching `severities` (or every record, if
        None), for Issues/Alert Center's clustering/ranking/spike-
        detection (see detection_service.py) -- NOT paged/filtered by the
        user the way search() is, so this has its own, much larger cap
        (DETECTION_MAX_RECORDS, see that constant's own comment for why).

        Most-recent-first (same ordering as search()'s no-filter case),
        so a truncated result keeps the freshest records -- the ones most
        relevant to "what's happening right now" -- rather than an
        arbitrary/oldest slice.

        Returns (records, truncated): `records` is a list of plain dicts
        (row_to_dict shape, same as search()); `truncated` is True if
        there were more matching records than `limit` -- callers should
        surface that honestly (e.g. "based on the N most recent records")
        rather than silently ranking/detecting over a partial dataset as
        if it were the whole story.
        """
        if severities:
            placeholders = ",".join("?" for _ in severities)
            sql = (
                f"SELECT * FROM log_records WHERE severity IN ({placeholders}) "
                "ORDER BY ingested_at DESC LIMIT ?"
            )
            params: List[Any] = list(severities) + [limit + 1]
        else:
            sql = "SELECT * FROM log_records ORDER BY ingested_at DESC LIMIT ?"
            params = [limit + 1]

        rows = self.store.connection.execute(sql, params).fetchall()
        records = [row_to_dict(r) for r in rows]
        truncated = len(records) > limit
        return records[:limit], truncated

    def top_sources(self, limit: int = 5) -> List[Tuple[str, int]]:
        """US-15 AC1's "top sources" Dashboard widget: the `limit` sources
        with the most stored records, most-first, as (source, count) pairs.

        A single `GROUP BY`/`ORDER BY COUNT(*)` query, not a Python-side
        count over records_for_detection()'s already-capped/converted rows
        -- this scales with the number of DISTINCT sources (typically tens
        to low hundreds), not with total record count, so it stays cheap
        even well past DETECTION_MAX_RECORDS records and needs no
        truncation flag of its own."""
        started = time.perf_counter()
        rows = self.store.connection.execute(
            "SELECT source, COUNT(*) AS cnt FROM log_records "
            "GROUP BY source ORDER BY cnt DESC, source LIMIT ?",
            (limit,),
        ).fetchall()
        result = [(row["source"], row["cnt"]) for row in rows]
        elapsed = time.perf_counter() - started
        level = logger.warning if elapsed > 1.0 else logger.info
        level("top_sources: %d source(s) in %.3fs (limit=%d)", len(result), elapsed, limit)
        return result

    def timestamps_for_volume(
        self,
        severities: Optional[Sequence[str]] = None,
        limit: int = DETECTION_MAX_RECORDS,
    ) -> Tuple[List[str], bool]:
        """US-15's "volume over time"/"error rate trend" Dashboard widgets
        only ever bucket by timestamp (via compute_histogram(), same as
        Explorer's own histogram) -- unlike records_for_detection(), which
        clustering/ranking genuinely need every field for, there's no
        reason to pay for row_to_dict()'s full 13-column conversion (or
        DetectionService's further DetectionRecord conversion on top of
        that) just to read one column back out. Same most-recent-first
        ordering and (records, truncated) cap contract as
        records_for_detection() -- see that method's docstring -- just for
        a single column, and returned as plain ISO strings rather than
        dicts (compute_histogram() only reads a `timestamp` key, so callers
        wrap each string as {"timestamp": ts} before passing it in)."""
        started = time.perf_counter()
        if severities:
            placeholders = ",".join("?" for _ in severities)
            sql = (
                f"SELECT timestamp FROM log_records WHERE severity IN ({placeholders}) "
                "ORDER BY ingested_at DESC LIMIT ?"
            )
            params: List[Any] = list(severities) + [limit + 1]
        else:
            sql = "SELECT timestamp FROM log_records ORDER BY ingested_at DESC LIMIT ?"
            params = [limit + 1]
        rows = self.store.connection.execute(sql, params).fetchall()
        timestamps = [row["timestamp"] for row in rows]
        truncated = len(timestamps) > limit
        elapsed = time.perf_counter() - started
        level = logger.warning if elapsed > 1.0 else logger.info
        level(
            "timestamps_for_volume: %d timestamp(s) in %.3fs (severities=%r truncated=%s)",
            len(timestamps[:limit]),
            elapsed,
            severities,
            truncated,
        )
        return timestamps[:limit], truncated

    def count_in_range(
        self,
        since: Optional[str] = None,
        until: Optional[str] = None,
        severities: Optional[Sequence[str]] = None,
    ) -> int:
        """US-16's Threshold alert rule ("N ERROR/FATAL records in the
        last M minutes") needs exactly this and nothing more -- how many,
        not the actual rows. A plain `COUNT(*)`, optionally bounded by
        `timestamp` and/or filtered by `severities`. Benefits from
        `idx_log_records_timestamp` (v4.9.17) the same way `time_bounds()`
        and any other timestamp-range query does."""
        clauses: List[str] = []
        params: List[Any] = []
        if since is not None:
            clauses.append("timestamp >= ?")
            params.append(since)
        if until is not None:
            clauses.append("timestamp <= ?")
            params.append(until)
        if severities:
            placeholders = ",".join("?" for _ in severities)
            clauses.append(f"severity IN ({placeholders})")
            params.extend(severities)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        row = self.store.connection.execute(
            f"SELECT COUNT(*) AS cnt FROM log_records {where}", params
        ).fetchone()
        return row["cnt"] if row else 0

    def latest_ingested_at(self, source: Optional[str] = None) -> Optional[float]:
        """Most recent `ingested_at` (the real, watcher-observed wall-clock
        unix timestamp -- see this module's own `_DDL` column comment),
        across every record or just those from one `source`. US-16's
        Absence/silence alert rule needs to know "how long ago, in REAL
        time, did we last actually see a new line from this source" --
        a fundamentally different question from `time_bounds()`'s
        `timestamp` (the log's own claimed event time, which can be from
        anywhere -- a bulk-imported historical file included). Keeping
        these two deliberately separate is exactly the lesson v4.9.17's
        `ensure_timestamp_index()` incident was about: conflating "what a
        log line claims happened" with "when we actually saw it" is what
        made the time-range presets confusing in the first place.
        Benefits from the existing `idx_log_records_ingested_at` index
        (present since US-07/schema v1 -- not new here)."""
        if source is not None:
            row = self.store.connection.execute(
                "SELECT MAX(ingested_at) AS latest FROM log_records WHERE source = ?", (source,)
            ).fetchone()
        else:
            row = self.store.connection.execute(
                "SELECT MAX(ingested_at) AS latest FROM log_records"
            ).fetchone()
        return row["latest"] if row and row["latest"] is not None else None

    def search(
        self,
        query_text: str = "",
        severities: Optional[Sequence[str]] = None,
        sources: Optional[Sequence[str]] = None,
        tags: Optional[Sequence[str]] = None,
        since: Optional[str] = None,
        until: Optional[str] = None,
        limit: int = MAX_RESULTS,
    ) -> SearchResult:
        """Runs the composite filter described in the module docstring.
        Raises QueryError (never silently empty results, per US-08 AC3)
        if the free-text query box contains invalid query syntax.

        `severities`/`sources` empty or None means "no filter on that
        field" (matches everything), same as leaving every checkbox
        unchecked/all checked in the Explorer UI -- an empty OR-group
        would otherwise match nothing, which isn't the intended meaning
        of "no filter selected".

        `tags` empty or None means "no tag filter" (the default view --
        see _HIDDEN_BY_DEFAULT_TAGS above); one or more tags means "match
        a record carrying ANY of these tags" (true OR, same as
        severities/sources). Deliberately does NOT follow severities/
        sources' "every box checked == no filter" convention -- see this
        module's docstring and US-55 (2026-08-23, real bug: checking
        every Tag checkbox used to silently collapse to "no filter"
        instead of "show tagged records only").

        `tags` used to be a single `tag: Optional[str]` (pre-US-55) --
        renamed and pluralized when multi-tag OR support was added, since
        "one tag or none" was never a real design intent, just what the
        first version happened to support.

        Logs its own duration (2026-08-12, same reasoning as
        add_records()): Gal reported the UI going "Not Responding" again
        while viewing Log Explorer over a 155,017-record file, right
        after add_records() itself was already confirmed fixed. Measured
        locally this is fast even at that scale (tens of milliseconds),
        so the leading theory is Explorer's render pipeline
        (_populate_table(), see explorer_view.py's v4 fix) rather than
        this query -- but this line means the next occurrence has real
        numbers from Gal's own machine to confirm or rule that out,
        instead of another round of guessing."""
        started = time.perf_counter()
        result = self._search(query_text, severities, sources, tags, since, until, limit)
        elapsed = time.perf_counter() - started
        level = logger.warning if elapsed > 1.0 else logger.info
        level(
            "search: %d/%s matches in %.3fs (severities=%s sources=%s tags=%s since=%s until=%s query=%r)",
            len(result.records),
            result.total_matches,
            elapsed,
            severities,
            sources,
            tags,
            since,
            until,
            query_text,
        )
        return result

    def _search(
        self,
        query_text: str,
        severities: Optional[Sequence[str]],
        sources: Optional[Sequence[str]],
        tags: Optional[Sequence[str]],
        since: Optional[str],
        until: Optional[str],
        limit: int,
    ) -> SearchResult:
        clauses = []

        if severities:
            clauses.append(_or_field("severity", severities))
        if sources:
            clauses.append(_or_field("source", sources))
        if since:
            clauses.append(Field("since", since))
        if until:
            clauses.append(Field("until", until))

        if query_text and query_text.strip():
            clauses.append(parse_query(query_text))

        # COUNT(*) OVER() (2026-08-13, AC per Gal: "not responding again" --
        # a real logscan.log this time pointed at Log Explorer itself, not
        # a batch import: a single free-text search of "error" against a
        # database that had just grown to ~1.8 million records (after a
        # 1,033,152-record file) logged "search: 2000/6143 matches in
        # 16.696s" -- 16.7s for the SQL alone, 29.4s for the full render
        # cycle. The previous approach fetched `limit + 1` rows (to detect
        # truncation) and then, whenever that was truncated, ran the ENTIRE
        # WHERE clause a SECOND time as a separate `SELECT COUNT(*) ...`
        # query just to learn the true total -- meaning every FTS5 MATCH
        # (the expensive part, since it has to walk the term's full posting
        # list across however many million rows are now indexed) was
        # evaluated TWICE for any search whose true result set was bigger
        # than the page size, which is the common case for a broad query
        # like a single bare word. `COUNT(*) OVER()` computes the total
        # matching row count in the SAME query as the LIMIT'd SELECT --
        # window functions are evaluated over the complete WHERE-matched
        # set before LIMIT is applied, per standard SQL evaluation order --
        # so this is one full match evaluation instead of two, and the
        # total it returns is now always exact (never the previous
        # lower-bound "at least" estimate) since it no longer depends on
        # the +1-row overfetch trick to detect truncation.
        #
        # This does NOT claim to fully explain Gal's 16.7s on its own --
        # like every other "fast in this project's own dev sandbox, slow on
        # Gal's real Windows machine" case before it (v4, v4.4, v4.6, v4.7
        # in this file's own history), the real fix can only be confirmed
        # against his actual numbers. Cutting the FTS evaluation from two
        # passes to one is a real, unconditional improvement regardless of
        # what the remaining bottleneck turns out to be.
        if not clauses:
            # NO-FILTER FIX (2026-08-15, v4.9.7, AC per Gal: "several
            # stalls in log explorer when searching while logs where
            # imported and stored" -- confirmed against his own real
            # logscan.log: `search: 2000/4996986 matches in 507.604s`
            # (severities=None sources=None tag=None since=None until=None
            # query=''), 507 SECONDS fully blocking the UI thread, on a
            # database that had grown to ~5 million records.
            #
            # `COUNT(*) OVER()` (see the big comment above, v4.9.3) is
            # fast once a WHERE clause narrows the row set down first --
            # the window function only has to enumerate the narrowed
            # subset. With NO clauses at all, every row in the table
            # matches (this is Log Explorer's default "show everything"
            # view, or every filter cleared), so the window function had
            # to materialize and count the ENTIRE table before `LIMIT`
            # could be applied at all -- window functions are evaluated
            # BEFORE `LIMIT` in SQL's execution order, same rule v4.9.3's
            # own comment relies on, just working against us instead of
            # for us once there's no WHERE clause left to narrow anything.
            #
            # Fixed by using two CHEAP queries instead of one query that
            # degrades to an expensive full-table scan: the true total for
            # "no filter at all" is simply the table's total row count,
            # already available via a plain `SELECT COUNT(*)`
            # (`self.store.count()`) -- counting rowids only, nowhere near
            # the cost of fetching and sorting every column of every row
            # the way the window-function query did. The actual page of
            # results comes from a plain `ORDER BY ingested_at DESC
            # LIMIT ?` with NO window function at all, which SQLite CAN
            # satisfy by walking `idx_log_records_ingested_at` (see
            # `_vendored_storage/schema.py`) in index order and stopping
            # after `limit` rows -- fast regardless of table size, the
            # exact same reason every FILTERED search was already fast
            # even before this fix. Two cheap, size-independent queries
            # beat one query whose cost scales with total table size.
            true_total = self.store.count()
            sql = "SELECT * FROM log_records ORDER BY ingested_at DESC LIMIT ?"
            rows = self.store.connection.execute(sql, (limit,)).fetchall()
            records = [row_to_dict(r) for r in rows]
        else:
            ast = clauses[0]
            for clause in clauses[1:]:
                ast = And(ast, clause)
            where_sql, params = compile_ast(ast)
            sql = (
                f"SELECT *, COUNT(*) OVER() AS _total_matches FROM log_records lr WHERE {where_sql} "
                "ORDER BY lr.ingested_at DESC LIMIT ?"
            )
            rows = self.store.connection.execute(sql, params + [limit]).fetchall()
            records = [row_to_dict(r) for r in rows]
            # _total_matches is the same value on every row (a window aggregate,
            # not a per-row column) -- pop it off each record so it never leaks
            # into what the UI/detection code treats as a real log record field,
            # and read it once from the first row (0 matching rows -> 0, no rows
            # to read it from at all).
            true_total = records[0].pop("_total_matches") if records else 0
            for r in records[1:]:
                r.pop("_total_matches", None)

        if tags:
            tag_set = set(tags)
            records = [r for r in records if tag_set.intersection(r.get("tags") or [])]
            # tag filtering happens client-side, only against the already
            # page-limited `records` -- true_total (from SQL, pre-tag) would
            # overstate how many of THOSE actually carry a matching tag, so
            # this keeps the pre-existing (not new) tag-search behavior:
            # the reported total is exact for what was fetched, not a
            # claim about how many tagged rows exist beyond this page.
            # Matching is OR across `tags` (US-55): a row survives if it
            # carries ANY of the checked tags, not all of them -- same
            # semantics as severities/sources' OR-groups.
            total_matches = len(records)
            hidden_by_default_count = 0
        else:
            # 2026-08-21 (per Gal): hide _HIDDEN_BY_DEFAULT_TAGS-tagged rows
            # (currently just "blank_line") from the default, no-tag-
            # selected view -- client-side, same page-limited approach as
            # the `if tags:` branch above, and for the same reason: `tags`
            # has no SQL index (see module docstring), so filtering it at
            # the SQL/WHERE level on EVERY default search would reintroduce
            # exactly the full-table-scan freeze class the "NO-FILTER FIX"
            # comment above (v4.9.7) went to real lengths to eliminate.
            # true_total is left exactly as SQL/store.count() reported it
            # (not adjusted down) -- same accepted imprecision as the
            # `if tags:` branch: "at least N" may very slightly overstate
            # how many of those N would actually render once hidden rows
            # are excluded, but is never an undercount, and blank lines
            # are rare in real files (evidenced: 1 in Gal's real
            # anomaly_labels.txt) so this is a small, honest approximation,
            # not a new class of bug.
            #
            # 2026-08-23 addendum (real bug, per Gal): that "rare" premise
            # breaks down completely for a query that explicitly targets
            # the hidden category itself -- e.g. `severity:N/A OR
            # severity:unknown` against a database containing Mac.log-
            # shaped rows, where essentially every matching row IS tagged
            # "no_native_severity" (that tag means exactly "this record's
            # severity is UNKNOWN because the source never had a severity
            # field"). The fetched page came back with every single row
            # stripped, `records` went to 0, and `total_matches` stayed at
            # true_total (191,862 in Gal's real report) -- Explorer showed
            # "Showing 0 of at least 191,862 matching records", which reads
            # exactly like "no matches" even though 191,862 real ones
            # exist. Rather than trying to detect "does this query target
            # a hidden tag" generically (fragile, and the tags-have-no-
            # index constraint above still applies), this now just counts
            # how many of THIS page's rows got stripped and hands that
            # number back, so the view can tell a real zero apart from a
            # fully-hidden page and say so honestly instead of leaving the
            # user staring at what looks like a dead end.
            pre_hide_count = len(records)
            records = [r for r in records if not _HIDDEN_BY_DEFAULT_TAGS.intersection(r.get("tags") or [])]
            hidden_by_default_count = pre_hide_count - len(records)
            total_matches = true_total

        return SearchResult(
            records=records,
            total_matches=total_matches,
            hidden_by_default_count=hidden_by_default_count,
        )

    def _count(self, clauses: list) -> int:
        """No longer called from _search() as of v4.9.3 -- COUNT(*) OVER()
        gets the exact total in the same query now (see _search()'s own
        comment). Kept as a standalone helper (still correct) rather than
        deleted outright, in case a future caller wants a plain count
        without also paying for a page of rows."""
        if not clauses:
            return self.count()
        ast = clauses[0]
        for clause in clauses[1:]:
            ast = And(ast, clause)
        where_sql, params = compile_ast(ast)
        sql = f"SELECT COUNT(*) FROM log_records lr WHERE {where_sql}"
        return self.store.connection.execute(sql, params).fetchone()[0]


def _or_field(name: str, values: Sequence[str]):
    node = Field(name, values[0])
    for value in values[1:]:
        node = Or(node, Field(name, value))
    return node


# ---- Time histogram (US-14 AC1: "Time histogram + matching log list
# render together and stay in sync") ----
#
# Pure functions, no Qt -- HistogramWidget (in widgets.py) only draws
# whatever HistogramBucket list it's handed and reports back a
# (since, until) pair on drag-select; ExplorerView is what re-runs
# search() with that pair and recomputes new buckets from the *results*
# of that search, which is what keeps the chart and the table showing
# the exact same window/filters rather than two independently-fetched
# views that could drift out of sync with each other.


@dataclass(frozen=True)
class HistogramBucket:
    start: str  # ISO 8601
    end: str  # ISO 8601
    count: int


def _parse_iso(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def compute_histogram(
    records: Sequence[Dict[str, Any]],
    since: Optional[str] = None,
    until: Optional[str] = None,
    bucket_count: int = 40,
) -> List[HistogramBucket]:
    """Buckets `records` (dicts with a `timestamp` key, e.g. from
    SearchService.search()'s result) into `bucket_count` equal-width time
    buckets spanning [since, until] -- or, when since/until aren't given,
    the actual min/max timestamp found in `records`. Records with no
    parseable timestamp are simply not counted (normalizer.py guarantees a
    best-effort timestamp always exists, so this is a defensive fallback,
    not an expected case). Returns [] if there's no records and no
    explicit since/until to build an empty window from."""
    timestamps: List[datetime] = []
    for record in records:
        raw = record.get("timestamp")
        if not raw:
            continue
        try:
            timestamps.append(_parse_iso(raw))
        except ValueError:
            continue

    if since:
        window_start = _parse_iso(since)
    elif timestamps:
        window_start = min(timestamps)
    else:
        return []

    if until:
        window_end = _parse_iso(until)
    elif timestamps:
        window_end = max(timestamps)
    else:
        return []

    if window_end < window_start:
        window_start, window_end = window_end, window_start

    span = window_end - window_start
    if span <= timedelta(0):
        # A single instant (or since==until): still show one non-empty
        # bucket rather than dividing by zero -- widen it by a token
        # amount so the bucket has a real, if tiny, width.
        window_end = window_start + timedelta(seconds=1)
        span = window_end - window_start

    bucket_width = span / bucket_count
    buckets = [
        HistogramBucket(
            start=(window_start + bucket_width * i).isoformat(),
            end=(window_start + bucket_width * (i + 1)).isoformat(),
            count=0,
        )
        for i in range(bucket_count)
    ]

    for ts in timestamps:
        if ts < window_start or ts > window_end:
            continue
        index = int((ts - window_start) / bucket_width)
        index = min(index, bucket_count - 1)  # ts == window_end lands in the last bucket, not a phantom N+1th
        buckets[index] = HistogramBucket(buckets[index].start, buckets[index].end, buckets[index].count + 1)

    return buckets
