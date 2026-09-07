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
row match) when SOME but not all known tags are checked, same as a
partial severities/sources selection. Checking EVERY known tag means "no
tag filter at all" -- the exact same "every box checked == no filter"
convention severities/sources already use -- including showing rows
that are normally hidden by default (_HIDDEN_BY_DEFAULT_TAGS below).

US-55 (2026-08-23) fixed the original bug here: checking multiple Tag
boxes at once used to silently fall back to "no filter" no matter which
or how many were checked. The FIRST fix instead made "every tag box
checked" mean "show only tagged rows" -- reasoned that unlike
severity/source (every record always has exactly one value), a record
can carry zero tags, so exhausting every tag option isn't logically the
same as "no filter." That reasoning held up in isolation but broke in
practice: Gal checked every Severity, Source, AND Tag box at once (a
natural "clear all my filters" action) and got a real "0 matching
records" against his own database, because none of what he'd ingested
at that point happened to carry any of the 7 known tags. Reverted
(v4.9.61) to match severities/sources' convention exactly, because
"check every box" reads to a user as "select all / stop filtering," and
matching that expectation matters more than the tags-can-be-empty
distinction.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from logscan_desktop_app._vendored_query.ast_nodes import And, Field, FieldIn, Not, Or, Text
from logscan_desktop_app._vendored_query.compiler import _compile_field, compile_ast
from logscan_desktop_app._vendored_query.errors import QueryError
from logscan_desktop_app._vendored_query.parser import parse as parse_query
from logscan_desktop_app._vendored_storage.schema import (
    checkpoint_wal_truncate_with_retry,
    ensure_absence_alert_index,
    ensure_query_planner_stats,
    ensure_own_log_index,
    ensure_reference_file_index,
    ensure_severity_counts_backfilled,
    ensure_source_counts_backfilled,
    ensure_source_timestamp_index,
    ensure_timestamp_fallback_index,
    ensure_timestamp_index,
)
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


# 2026-08-27 (US-64 -- Gal, Add Logs screenshot: debug.log and
# complex_network_logs.txt/.json/.csv each showed up TWICE in one
# session, once as "already imported -- unchanged, skipped" and once
# freshly re-parsed with real error counts). Root cause: `ingested_files`
# below is looked up and written with a byte-exact string match on
# whatever path string AddLogsView happened to pass in
# (`ingest_paths()`'s drag-and-drop / Browse-dialog path, or
# `IngestWorker`'s own `result.file_path`) -- nothing anywhere normalized
# it first. Windows treats paths case-insensitively and tolerates mixed
# `/`/`\` separators, but this table's `source = ?` lookup never did, so
# the exact same physical file reached via two differently-spelled paths
# (a case difference, a separator difference, a redundant `.`/`..`
# segment) was silently recorded as two unrelated sources -- one
# recognized as already-imported, the other treated as brand new.
#
# Fix: normalize every path before it's used as this table's key, in
# exactly one place (this function), called from all three methods
# below (file_fingerprint, file_content_hash, record_file_fingerprint)
# so no caller can forget to do it. os.path.normcase() lowercases on
# Windows (where the filesystem is case-insensitive) and is a no-op on
# POSIX (where it isn't -- two files differing only in case are genuinely
# different files there); os.path.normpath() collapses `/` vs `\`
# separator differences and redundant `.`/`..`/duplicate-separator
# segments on both. This only changes what KEY this table uses --
# nothing about the actual displayed `source` value on a parsed record
# (log_records.source, set independently in normalizer.py) changes, so
# existing search/filter/resync_source.py behavior is unaffected.
#
# Deliberately does NOT resolve symlinks or junctions (no os.path.realpath()
# call) -- two genuinely different paths that happen to point at the same
# inode via a symlink are a much rarer, different scenario than the
# case/separator mismatches this fix targets, and realpath() requires a
# real filesystem to consult (would break the pure-string unit tests this
# fix's own test file relies on, and behaves unpredictably for a file
# that doesn't exist yet in tests).
def _fingerprint_key(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


# US-70 (2026-08-31, per Gal: "Please open a bug for fixing duplications
# files parsing when the same file import from different path logscan
# reimport and reparse it" -- two real pairs in his own logscan.log,
# `network_log_samples.txt`/`network_log_samples (1).txt` and
# `abnormal_label.txt`/`abnormal_label(1).txt`, each pair identical size
# and record count, each imported independently). Distinct from US-64
# above: US-64 is the SAME physical file reached via two differently-
# SPELLED paths to the identical location; this is two genuinely
# different filenames -- Windows'/browsers' own "keep both" duplicate-
# download naming convention -- that happen to hold identical content.
#
# Gal's own scope decision (asked directly, three questions): (1) "same
# file" = an exact whole-file content hash match -- approved; (2) once
# found, ASK the user each time, never silently skip or silently import;
# (3) the match must ALSO require the same (size, name) -- but his own
# two reported examples don't share an exact filename, only the same
# base name plus Windows' auto-appended " (1)"/"(1)"-style suffix, so a
# literal exact-filename requirement would fail to catch the very bug
# report that motivated this -- confirmed directly with Gal via a
# follow-up question: "name" match is intentionally loose enough to
# strip that suffix before comparing, not a literal exact match.
#
# This regex captures the two REAL shapes seen in Gal's own examples:
# "name (1).ext" (network_log_samples) and "name(1).ext" (abnormal_label,
# no space before the parenthesis) -- `\s?` makes that space optional
# rather than assuming either convention. A filename with no such suffix
# at all matches nothing and passes through unchanged.
_DUPLICATE_SUFFIX_RE = re.compile(r"^(?P<base>.*?)\s?\(\d+\)(?P<ext>\.[^.]*)?$")


def _normalized_basename(path: str) -> str:
    """`os.path.basename(path)` with a trailing Windows/browser
    duplicate-download marker -- " (1)", "(2)", etc. -- stripped, so
    `network_log_samples.txt` and `network_log_samples (1).txt` (or
    `abnormal_label.txt`/`abnormal_label(1).txt`) compare equal. See
    `_DUPLICATE_SUFFIX_RE`'s own comment above for why this needs to be
    loose, per Gal's own explicit confirmation, rather than an exact
    filename match."""
    name = os.path.basename(path)
    match = _DUPLICATE_SUFFIX_RE.match(name)
    if match is None:
        return name
    return match.group("base") + (match.group("ext") or "")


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
#
# "line_truncated" added 2026-09-04 (watcher.py's MAX_RAW_LINE_CHARS --
# real live incident: a 44.5MB single "line" froze the UI). Deliberately
# NOT added to _HIDDEN_BY_DEFAULT_TAGS below -- unlike blank_line/
# no_native_severity, this marks a genuine anomaly in the source file that
# Gal would want to notice, not routine noise to hide by default.
KNOWN_TAGS = ["unrecognized", "multiline", "timestamp_fallback", "reference_file", "timestamp_from_filename", "blank_line", "no_native_severity", "own_log", "line_truncated"]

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


def _should_force_severity_index(
    conn: sqlite3.Connection, severities: Sequence[str], limit: int
) -> bool:
    """Decides, for `records_for_detection()`/`timestamps_for_volume()`'s
    `severity IN (...)` branch, whether to force SQLite onto
    `idx_log_records_severity` (via an `INDEXED BY` hint) instead of
    letting the planner default to `idx_log_records_timestamp`.

    v4.9.139 (2026-09-06, real evidence): Gal's real logscan.log caught
    `timestamps_for_volume(severities=('ERROR', 'FATAL'))` taking
    1625.824s to return 15,666 rows (truncated=False -- it walked the
    ENTIRE table). With no supporting statistics, SQLite's planner always
    picked `idx_log_records_timestamp` for this query shape (it already
    satisfies `ORDER BY timestamp DESC`, avoiding a separate sort) --
    the right choice when the requested severities are common, but
    catastrophic when they're rare: the scan has to keep walking, in
    timestamp order, past every non-matching row, until it either
    gathers `limit` matches or exhausts the table. See
    `ensure_severity_counts_backfilled()` in schema.py for the full
    derivation and the synthetic repro numbers this formula is based on.

    Cost model (both estimates are in "rows touched", the dominant cost
    for either plan): walking `idx_log_records_timestamp` costs roughly
    `total * (limit / matching)`, capped at `total`, since matches are
    assumed roughly uniformly distributed across timestamp order; forcing
    `idx_log_records_severity` costs roughly `matching` (every matching
    row has to be fetched and sorted, since that index doesn't provide
    `ORDER BY timestamp` for free). Forcing wins whenever `matching <
    sqrt(total * limit)` -- the crossover point where those two estimates
    are equal. `matching`/`total` come from `severity_counts`, itself
    O(distinct severities) to read (typically fewer than 10 rows)
    regardless of how large `log_records` is, the same trick
    `top_sources()` already relies on for `source_counts`.

    Deliberately conservative at the edges: if either count comes back 0
    (no matching rows at all, or an empty/not-yet-backfilled table),
    forcing is always at least as cheap as not forcing, so this returns
    True rather than dividing by zero."""
    ensure_severity_counts_backfilled(conn)
    placeholders = ",".join("?" for _ in severities)
    row = conn.execute(
        "SELECT "
        f"(SELECT COALESCE(SUM(cnt), 0) FROM severity_counts WHERE severity IN ({placeholders})) AS matching, "
        "(SELECT COALESCE(SUM(cnt), 0) FROM severity_counts) AS total",
        list(severities),
    ).fetchone()
    matching = row["matching"]
    total = row["total"]
    if matching <= 0 or total <= 0:
        return True
    return matching < math.sqrt(total * max(limit, 1))


# Minimum newly-inserted records in one add_records() call before it's
# worth spending a WAL checkpoint on (v4.9.3, 2026-08-13 -- see
# add_records()'s own comment for the full story). Chosen well below the
# ~1,000,000-record files that actually triggered this in Gal's own logs,
# but well above ordinary small file adds (most real files in this
# project's own testing are a few thousand records at most) so routine
# single-file adds never pay for a checkpoint that wouldn't meaningfully
# shrink an already-small WAL.
_WAL_CHECKPOINT_THRESHOLD = 50_000

# 2026-08-25 (Gal's own real logscan.log at ~11M records): how many
# records add_records() stores, cumulatively, between re-running
# `ANALYZE log_records` during one long streaming ingest -- see
# `ensure_query_planner_stats()` (schema.py) for the one-time startup
# bootstrap this complements, and this constant's own use below for why a
# long-running ingest needs periodic refreshes too, not just a bootstrap.
# 1,000,000 chosen the same way `_WAL_CHECKPOINT_THRESHOLD` was: coarse
# enough that ANALYZE's own (small, but non-zero) cost is negligible
# amortized per chunk, frequent enough that a single-session ingest that
# roughly doubles or triples the table's size (exactly what turned a
# healthy query into a 631.615s one) gets fresh statistics well before it
# gets that far off from what the last ANALYZE saw.
#
# UPDATE 2026-08-26 (v4.9.82): "ANALYZE's own cost is negligible" above
# was WRONG at Gal's real scale -- his own logscan.log showed this
# periodic refresh taking 1068.7s, then 337.8s, each one a real
# multi-minute ingest stall (it runs synchronously, holding
# `_ADD_RECORDS_WRITE_LOCK` for its whole duration -- see
# `_add_records_locked()` below). Root cause and fix (bounding ANALYZE's
# cost via `PRAGMA analysis_limit`, verified to cut an 11M-row ANALYZE
# from 29.671s to 0.002s in this sandbox) are in `ensure_query_planner_
# stats()`'s own updated docstring, schema.py -- this constant itself is
# unchanged; only the ANALYZE call below now bounds its cost first.
#
# UPDATE 2026-09-04 (v4.9.133): `analysis_limit=1000` did NOT actually fix
# this at Gal's real scale, contrary to what the sandbox benchmark above
# showed -- his own logscan.log, WITH the new lock-wait/ANALYZE-compute/
# commit split added this same day (see `_add_records_locked()` below),
# caught this periodic ANALYZE taking 922.448s and 1114.814s, TWICE in
# one session, with `lock-wait 0.000s` BOTH times -- i.e. definitively
# NOT another connection blocking it (that hypothesis is now ruled out),
# genuinely 922s/1114s of ANALYZE's own compute, on his real disk, with
# `analysis_limit=1000` already in effect. Exactly the same class of gap
# already disclosed as an unconfirmed risk back in the original v4.9.80/
# v4.9.82 writeup (this sandbox's disk is not representative of Gal's
# real machine) -- now directly confirmed as the live mechanism, for the
# first time, instead of just a disclosed risk.
#
# We don't yet know WHY analysis_limit isn't bounding real-world cost the
# way the sandbox benchmark predicted (possibly Gal's real table being
# far larger than the 1.5M-row synthetic benchmark, possibly real disk
# seek cost even for a "bounded" row sample scattered across a much
# bigger B-tree, possibly something else) -- that's still open. What we
# CAN do without understanding the exact mechanism: fire this periodic
# refresh less often, so a long streaming ingest pays this cost fewer
# times. Raised from 1,000,000 to 3,000,000 -- a straight 3x reduction in
# how often a long import hits this stall. Honest tradeoff: query planner
# statistics can now go up to 3x further out of date between refreshes
# before this fires again (still far better than the zero-stats-ever
# state that motivated ensure_query_planner_stats() in the first place --
# see its own docstring, schema.py). This does NOT reduce the cost of any
# individual firing, which real evidence shows can still be 15+ minutes
# -- only how many times a given import has to pay it.
_ANALYZE_REFRESH_THRESHOLD = 3_000_000

# 2026-08-26 -- Gal confirmed a long Log Explorer search ("only search was
# running, and imports") was the concurrent activity during two more
# multi-hour add_records() stalls (3633.820s, 14448.558s), on top of the
# original 10933.410s (3.03-hour) one this whole investigation started
# from. Same mechanism every time, confirmed back in
# ensure_query_planner_stats()'s own v4.9.80 writeup (schema.py): a
# long-running search holds a WAL read snapshot open for its entire
# duration, so the concurrent import's own periodic checkpoint can't
# truncate the WAL until the search finishes -- the WAL keeps growing,
# and every subsequent insert keeps getting slower, for as long as that
# takes.
#
# New evidence this time, straight from Gal's own logscan.log: `search:
# 1996/78067 matches in 1483.086s`, then `1996/78118 matches in
# 1567.318s` -- a query matching only ~78,000 of ~11 million rows (a
# highly selective ~0.7%) still took OVER 24 MINUTES, even with every fix
# through v4.9.82 already in place (ANALYZE stats present,
# `is_reference_file` correctly indexed). Confirmed directly against a
# real 11M-row benchmark database, with that exact index/stats setup:
# `EXPLAIN QUERY PLAN` on this query's shape (severity/is_reference_file
# OR'd together, `ORDER BY ingested_at DESC LIMIT`) shows `MULTI-INDEX OR`
# followed by `USE TEMP B-TREE FOR ORDER BY` -- SQLite uses the
# severity/is_reference_file indexes to find every matching row, but
# since neither index returns rows in `ingested_at` order, it MUST fully
# materialize and sort every single matching row in a temp B-tree before
# ORDER BY/LIMIT can trim the result down to a page. That sort is a
# blocking operator (no output until ALL input is consumed) whose cost
# scales with the TOTAL MATCH COUNT, not with how few rows are ever
# actually shown -- a different mechanism from every earlier
# search-slowness fix in this file's history (v4.9.3's COUNT(*) OVER()
# double-eval, v4.9.7's no-filter full-table count, v4.9.68's
# broad-filter COUNT/SELECT split): those were all about avoiding
# redundant work, this one is about a fundamentally blocking SQL operator
# that no amount of avoiding redundant work routes around.
#
# This constant bounds the COUNT half of that cost -- see
# `SearchService._bounded_count()` below -- capping how many matching
# rows SQLite will ever count before giving up and reporting "at least
# N", the same honest approximation this file's `_search()` already uses
# elsewhere (the no-filter and tag-hiding cases; see explorer_view.py's
# existing "Showing N of at least M matching records" wording, unchanged
# by this fix). Verified directly against the same real 11M-row
# benchmark database: an unbounded exact count of a ~2.8M-row match
# (severity + is_reference_file OR'd) took 1.38s in this sandbox; the
# SAME query capped at this threshold took 0.007s -- roughly 200x
# faster, and the cap is cheap enough on its own (scales linearly, ~0.03s
# at this cap in that same benchmark) to stay fast even accounting for
# this project's own repeatedly-confirmed real-disk-is-much-slower-than-
# this-sandbox gap (30-300x, per v4.9.82's ANALYZE investigation).
#
# Honest limitation, NOT fixed here: this only bounds the COUNT. The
# actual page of ROWS returned to Explorer pays the identical "sort
# everything before LIMIT" cost (confirmed in the same benchmark), and
# is likely the larger share of the real 1483s/1567s Gal saw. Bounding
# that side safely requires deciding what "a page of results" means once
# the exact most-recent matches can no longer be guaranteed without the
# full sort -- a real trade-off, not yet approved, flagged to Gal
# directly rather than silently changed.
_TOTAL_MATCHES_SCAN_CAP = 50_000

# 2026-08-26 (same day, later) -- direct, LIVE confirmation of the
# "honest limitation, NOT fixed here" this file's own
# _TOTAL_MATCHES_SCAN_CAP comment flagged above: Gal sent a real
# `py-spy dump` of his own running app, caught in the act --
#
#   Thread 1400 (active)
#       _search (logscan_desktop_app\search_service.py:1147)
#       search (logscan_desktop_app\search_service.py:981)
#       run (logscan_desktop_app\search_worker.py:57)
#   Thread 40944 (idle)
#       checkpoint_wal_truncate_with_retry (...\schema.py:165)
#       _add_records_locked (...\search_service.py:630)
#       add_records (...\search_service.py:532)
#       ... (streaming ingest call chain) ...
#
# Line 1147 at the time was the exact broad-filter ROW-FETCH query --
# `SELECT * FROM log_records lr WHERE {where_sql} ORDER BY
# lr.ingested_at DESC LIMIT ?` -- caught actively running, at the SAME
# moment his concurrent import thread was stuck retrying its post-insert
# WAL checkpoint. Two threads, one dump, the entire mechanism visible at
# once: the search holding the WAL snapshot open while it sorts every
# matching row, and the import unable to checkpoint until that finishes.
# Live logs from the same window show this getting steadily worse as
# the match count grew: `search: ... 1996/78067 matches in 1483.086s`
# (~25 min) earlier, then `2000/3422491 matches in 50.515s`, `.../
# 3562491 matches in 170.706s` -- and one `add_records: WAL checkpoint
# after large insert finished in 206.471s` directly alongside it.
#
# Root cause confirmed directly against the same real 11M-row benchmark
# database used for `_TOTAL_MATCHES_SCAN_CAP`: NEITHER `ORDER BY
# ingested_at DESC` NOR `ORDER BY rowid DESC` avoids the blocking sort
# once the planner has already committed to `MULTI-INDEX OR` for the
# WHERE clause -- the union of the two index scans doesn't come out in
# rowid order either, so a plain `LIMIT` (even with no ORDER BY change)
# still can't stop early; it was measured SLOWER than the original
# query (101s at a 50,000-row LIMIT, vs. 1.38s for an unbounded plain
# COUNT of the same match) because the sort has to finish before ANY
# row can be returned, and only THEN does LIMIT trim the output.
#
# Fixed by forcing SQLite away from the OR-indexed plan entirely for
# this specific bounded fetch: `NOT INDEXED` on `log_records`, combined
# with capping the INPUT (not the output) via an inner
# `ORDER BY rowid DESC LIMIT` subquery, confirmed via `EXPLAIN QUERY
# PLAN` to produce a plain `SCAN log_records` (no sort at all -- a
# rowid-keyed B-tree can be walked backward directly) -- capping the
# number of rows ever read to a fixed, bounded amount regardless of
# total table size or how rare/common the match is. Verified directly:
# 0.03s/0.09s/0.21s in this sandbox for scan caps of 50,000/200,000/
# 500,000 rows respectively -- a real, predictable, linear cost ceiling,
# not something that can degrade into minutes.
#
# This is deliberately ONLY used once `_bounded_count()` above has
# already confirmed the query is broad (true_total capped at
# `_TOTAL_MATCHES_SCAN_CAP`) -- seeh `_search()`'s own branch. A narrow
# query's true match count is small enough that the plain sorted fetch
# is already cheap (the v4.9.68 "BROAD-FILTER FIX" benchmark above
# measured 0.553s for a narrow single-severity match at 1.5M rows), so
# it keeps its EXACT, guaranteed-most-recent-first ordering unchanged --
# this bounded/approximate path never touches an ordinary search.
#
# Honestly disclosed trade-off for the broad case: this scans the most
# RECENT `_ROW_FETCH_SCAN_CAP` rows (by rowid, which for this
# append-only table tracks insertion order) and only THEN applies the
# filter and sorts by ingested_at -- so the shown page is the most
# recent matches found within that recent window, not a
# mathematically-guaranteed-exact "the true N most recent matches
# across the entire table." In the extreme case where a broad query's
# matches are concentrated in OLDER data outside this window, the page
# could show fewer than `limit` rows even though `total_matches` (from
# `_bounded_count()`) reports many more exist -- the same "shown count
# can honestly be less than the reported floor" precedent this file's
# tag-hiding branch already uses (see its own comment), not a new kind
# of imprecision. For Gal's own real problem-view queries (which match a
# large, dense, and growing fraction of the table) this is expected to
# almost never under-return.
#
# 2026-09-07 -- lowered 100,000 -> 30,000 (real bug per Gal: "UI getting
# stuck while import running"). This constant's own benchmark note above
# (0.03s/0.09s/0.21s for 50K/200K/500K rows) was measured against an
# IDLE, already-checkpointed database -- not Gal's real condition. His
# own logscan.log showed this exact bounded path (reached via his usual
# broad severity+text query, no Source filter in that specific case)
# taking 60-97s while a large streamed import (log20250624.zip, 644MB)
# was actively inserting 20,000-record chunks at the same time. The
# MOST RECENT `_ROW_FETCH_SCAN_CAP` rows by rowid are, by construction,
# exactly the rows an active concurrent import just wrote or is about to
# write -- i.e. the pages most likely to still be sitting in the WAL
# rather than the checkpointed main database file, each one costing an
# extra WAL-index lookup instead of a plain page read. That WAL-lookup
# overhead, not the raw row count, is almost certainly why the real cost
# was 100-1000x the idle benchmark above -- and it scales with how many
# of the scanned rows are WAL-resident, which scales with the scan cap
# itself. 30,000 (1.5x a single ingest chunk's own 20,000-record size,
# ingest_pipeline.py's `_CHUNK_SIZE`) keeps the "almost never
# under-return" property for Gal's own dense problem-view queries
# (unchanged from the reasoning above -- his matches are a large, dense
# fraction of the table, so 30,000 recent rows still comfortably covers
# them) while cutting the WAL-resident-row exposure, and therefore the
# contention window, by well over 3x from the previous 100,000.
_ROW_FETCH_SCAN_CAP = 30_000


def default_db_path() -> str:
    """Where the real, persistent database lives when the caller doesn't
    override it -- a dotfile under the user's home directory, created on
    first use. Not OS-specific (e.g. via QStandardPaths) on purpose: this
    module intentionally has zero Qt/PySide6 imports so it can be
    unit-tested with plain pytest, no QApplication/qtbot required."""
    directory = Path.home() / ".logscan"
    directory.mkdir(parents=True, exist_ok=True)
    return str(directory / "logscan.db")


# How much to read at once while hashing a file for hash_file_contents()
# below -- large enough to get full sequential-read throughput on any real
# disk, small enough to never spike memory even on a multi-GB file (this is
# a fixed, constant-memory streaming read, never the whole file at once).
_HASH_CHUNK_BYTES = 4 * 1024 * 1024


def hash_file_contents(path: str) -> Optional[str]:
    """A cheap, whole-file content fingerprint -- used ONLY to tell "this
    file's bytes are identical to what was stored last time" apart from
    "something actually changed", never for anything security-sensitive, so
    a fast, non-cryptographic-strength stdlib hash (blake2b -- no extra
    dependency) is enough. Returns None if the file can't be read
    (permissions, deleted mid-check, etc.) -- every caller treats that the
    same as "can't verify, don't skip", never as a false "unchanged".

    2026-08-23 (AC per Gal: "IS THIS NOEMAL?" against a real logscan.log
    showing a 220MB, OneDrive-synced access.log being fully re-parsed for
    ~7 minutes straight, storing 0/20000 new records in every single
    20,000-record chunk). Root cause, confirmed directly from the code:
    AddLogsView._should_skip_unchanged() only ever compared a file's exact
    (size, mtime) against what was recorded the last time it was fully
    imported -- and OneDrive (like other cloud-sync clients) is well known
    to touch a file's mtime during its own sync/hydration cycles without
    changing a single byte of its actual content, which silently defeats
    that exact-match check every time it happens, even though every record
    inside genuinely still deduplicates correctly (by id) once the
    unnecessary full re-parse runs -- real evidence this is safe, not a
    data-loss bug, just wasted work (confirmed with Gal: he'd re-added
    files he'd already imported before, not new data).

    This hash is the fallback AddLogsView._should_skip_unchanged() reaches
    for specifically when a file's SIZE still matches exactly but its
    mtime doesn't -- comparing real content instead of just metadata,
    at the cost of one real sequential read of the whole file (a few
    seconds even for a very large file on any real disk -- dramatically
    cheaper than the multi-minute full parse+chunked-store cycle it
    replaces, though not free, unlike the size/mtime check it backs up)."""
    try:
        hasher = hashlib.blake2b()
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(_HASH_CHUNK_BYTES)
                if not chunk:
                    break
                hasher.update(chunk)
        return hasher.hexdigest()
    except OSError:
        return None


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


# US-40 part 7 (2026-08-25, AC per Gal, real evidence: repeated logscan.log
# excerpts across an extended live-testing session showed `add_records:
# stored N/N records` durations climbing as high as 239.381s for a single
# 20,000-record chunk, PLUS multiple full `WAL checkpoint busy on attempt
# 10/10 ... still busy after 10 attempts (5.0s total) -- leaving it for the
# next opportunity` sequences, on both the `connect: startup` and
# `add_records: post-insert` checkpoint sites -- and a live py-spy dump
# Gal captured caught MULTIPLE ingest worker threads simultaneously inside
# `_insert_row` (store.py), one genuinely executing, the others idle,
# waiting their turn -- confirming genuine concurrent SQLite writers, not
# a single slow one).
#
# Root cause: this app's own architecture allows more than one background
# thread to hold its own SearchService/LogStore connection open and call
# add_records() at the same time (each streaming IngestWorker opens its
# own connection -- see ingest_worker.py's _run_streaming()). SQLite's WAL
# mode allows exactly ONE writer at a time, ALWAYS, no matter how many
# threads want to write -- every additional concurrent writer doesn't get
# to write faster or in parallel, it just burns real wall-clock time
# retrying against SQLITE_BUSY (via connect()'s own busy_timeout) and,
# worse, colliding with each other's WAL checkpoints (the
# `checkpoint busy ... still busy after 10 attempts` lines above are
# literally two writers' checkpoints fighting over the same lock).
#
# Fix: a single process-wide lock, held for the full duration of the
# actual write (insert_many()'s commit + the post-insert checkpoint,
# below) -- so at most one thread is EVER inside SQLite's write path at
# once, decided cleanly in Python before any of them touch the database,
# rather than N threads all reaching the same SQLite-level lock
# simultaneously and each independently retrying/backing off against it.
# This does not make concurrent imports store any FASTER in aggregate --
# SQLite's own single-writer limit means the real, total amount of write
# work was never parallelizable to begin with -- but it eliminates the
# wasted time spent on failed-and-retried attempts and dueling checkpoints,
# and it removes the collision entirely rather than just retrying through
# it. Deliberately a plain `threading.Lock()`, not per-db-path or
# per-instance: this app only ever has one real on-disk database open at a
# time in production (confirmed via default_db_path()), so there is
# nothing to gain and real risk to add (a wrong per-path key silently
# failing to serialize two connections to the SAME file) from making this
# any more elaborate than it needs to be.
_ADD_RECORDS_WRITE_LOCK = threading.Lock()

# 2026-08-29 -- systemic safety net for the whole class of "a search's own
# WHERE clause turns out slower than expected, for whatever reason" freeze
# (full research writeup: claude/us58-search-freeze-root-cause-research.md
# in the project docs). This directly followed a live, evidenced incident:
# Gal's own real logscan.log showed `severity:unknown or severity:n/a or
# severity:warn or severity:error`, combined with a ~35-second explicit
# time range, taking 995.461s and then 680.719s -- full app freezes (see
# main_window.py's title-bar "(Not Responding)" state Gal screenshotted),
# root-caused via a real 5,000,000-row benchmark database (built with this
# app's OWN schema/indexes) to `EXPLAIN QUERY PLAN` sometimes choosing a
# full `SCAN lr` for that query shape (an OR across two different columns
# -- severity:n/a compiles to `is_reference_file = 1`, see compiler.py's
# own v4.9.73 comment -- ANDed with a timestamp range) instead of the
# `MULTI-INDEX OR` plan the same query gets on a smaller/differently-
# shaped table. WHICH plan SQLite picks for that shape is a cost estimate
# the query planner makes from real table statistics, not a fixed
# guarantee -- meaning no purely structural rewrite of one specific query
# shape can promise this never happens again for some OTHER shape not yet
# seen (the free-text/FTS5 search path, in particular, has no cap or bound
# of any kind today and was not fully covered by that research pass
# either). This is the general backstop underneath whatever
# shape-specific fix exists or gets added later (see `_search()`'s own
# UNION-based rewrite for the specific severity/is_reference_file case
# this was first caught on).
#
# Mechanism: `sqlite3.Connection.set_progress_handler()` invokes a Python
# callback every `_SEARCH_PROGRESS_STEPS` SQLite virtual-machine
# instructions, for as long as it's installed on that connection --
# returning non-zero from it aborts whatever statement is currently
# executing, raising `sqlite3.OperationalError`, which `_search()`'s own
# wrapper (see `_with_search_time_limit` below) turns into a `QueryError`
# instead of letting a generic `OperationalError` escape. `QueryError` is
# already the exact, already-wired mechanism this file uses for "invalid
# query syntax" (see `search()`'s own docstring) -- SearchWorker already
# catches it and routes it to `query_error.emit()`, and explorer_view.py
# already displays it via `query_error_label` -- so this reuses existing,
# already-tested UI plumbing rather than adding new UI surface area.
#
# _SEARCH_TIME_LIMIT_SECONDS chosen directly from real evidence, not a
# round-number guess: the SAME research pass's own live numbers show a
# search that's slow but legitimately working (the already-fixed >=50,000-
# match bounded path, cold real-disk cache) took 46.759s on Gal's actual
# machine -- so the limit must clear that with real margin, or this
# safety net would itself turn a slow-but-successful search into a hard
# failure. 90s clears that (~2x margin) while still bounding ANY runaway
# search to under a minute and a half, instead of the 680-995s (11-17
# MINUTES) actually observed -- a >7x worst-case improvement even in the
# case this doesn't fully explain, and it protects every future query
# shape this file doesn't already know to special-case.
_SEARCH_TIME_LIMIT_SECONDS = 90.0

# SQLite's own docs recommend a few thousand VM instructions between
# progress-handler checks as a reasonable balance -- frequent enough that
# an abort actually lands close to the real time limit above (not several
# more seconds late), cheap enough (a single Python callback invocation)
# that it costs nothing measurable against every ordinary, fast search
# this file runs.
_SEARCH_PROGRESS_STEPS = 1000


def _with_search_time_limit(method):
    """Decorator for `SearchService._search()`: installs a bounded sqlite3
    progress handler for the duration of the call, so no single search --
    regardless of which of this method's branches it takes, or why it
    turns out slow -- can block for longer than `_SEARCH_TIME_LIMIT_SECONDS`
    before failing loudly (a `QueryError`, shown to the user) instead of
    freezing the whole window. See `_SEARCH_TIME_LIMIT_SECONDS`'s own
    comment for the full incident and reasoning this responds to.

    Applied to the whole method rather than each individual query inside
    it deliberately: `_search()` has several query-executing branches (the
    no-filter branch, `_bounded_count()`, `_bounded_rows()`, the plain
    sorted fetch, the free-text `COUNT(*) OVER()` branch) and a search that
    runs two of them back to back, each individually under the limit but
    together over it, is exactly the kind of creeping cost this is meant
    to catch too -- one shared time budget for the whole search, not a
    fresh one per sub-query.

    Distinguishes OUR deliberate abort from any other genuine
    `sqlite3.OperationalError` (a real lock conflict, a corrupt database,
    etc.) via the `aborted` flag -- only an error that happened after the
    time limit actually tripped is turned into the friendly `QueryError`;
    anything else still propagates unchanged, exactly as it did before
    this existed.

    v4.9.151 (2026-09-07, real evidence -- Gal's own logscan.log): this
    abort path used to raise `QueryError` with NO log line of its own at
    all. `search()`'s own timing line (just above) only fires on a
    SUCCESSFUL return, so an abort here left NOTHING in logscan.log to
    explain it -- and explorer_view.py's `_on_query_error()` handler (the
    only other place this could have been logged) never logged either,
    unlike its sibling `_on_error()` just below it, which does. The
    result: four real searches in Gal's own log hit this exact 90-second
    limit and got silently converted to the friendly on-screen message,
    while logscan.log showed only `_run_search: full filter->search->
    render cycle took 90.011s` (and 90.008s/92.366s/90.129s) with nothing
    to explain WHY -- indistinguishable, by log alone, from an unexplained
    freeze, which is exactly what it looked like investigating this
    cycle's log before finding this decorator. This was never a new
    freeze: the window stays responsive throughout (search always runs on
    SearchWorker's own background thread) -- but a log-only investigation
    had no way to tell that apart from a genuine stall without reading
    this source file. Logging it here, at the exact moment it's known
    for certain this is OUR deliberate abort (not a real lock conflict or
    corruption), closes that gap for every future occurrence."""

    def wrapper(self, *args, **kwargs):
        conn = self.store.connection
        started = time.perf_counter()
        aborted = False

        def _progress() -> int:
            nonlocal aborted
            if time.perf_counter() - started > _SEARCH_TIME_LIMIT_SECONDS:
                aborted = True
                return 1  # non-zero: abort the currently-executing statement
            return 0

        conn.set_progress_handler(_progress, _SEARCH_PROGRESS_STEPS)
        try:
            return method(self, *args, **kwargs)
        except sqlite3.OperationalError as exc:
            if aborted:
                elapsed = time.perf_counter() - started
                # Positional call shape matches search()'s own call to
                # _search() exactly (query_text, severities, sources, tags,
                # since, until, limit) -- defensive .get()/indexing so a
                # future signature change can't turn this diagnostic line
                # itself into a crash.
                query_text = args[0] if len(args) > 0 else kwargs.get("query_text")
                severities = args[1] if len(args) > 1 else kwargs.get("severities")
                sources = args[2] if len(args) > 2 else kwargs.get("sources")
                tags = args[3] if len(args) > 3 else kwargs.get("tags")
                since = args[4] if len(args) > 4 else kwargs.get("since")
                until = args[5] if len(args) > 5 else kwargs.get("until")
                logger.warning(
                    "search: ABORTED after %.3fs -- matched too much data within the "
                    "%.0fs time limit (severities=%s sources=%s tags=%s since=%s until=%s "
                    "query=%r); shown to the user as a friendly error, not a freeze -- "
                    "see _SEARCH_TIME_LIMIT_SECONDS's own comment",
                    elapsed, _SEARCH_TIME_LIMIT_SECONDS, severities, sources, tags, since, until, query_text,
                )
                raise QueryError(
                    "This search matched too much data to complete quickly -- "
                    "try narrowing the time range or filters, then search again."
                ) from exc
            raise
        finally:
            conn.set_progress_handler(None, 0)

    return wrapper


class SearchService:
    """Owns the persistent LogStore and composes Explorer's filter-panel
    state into real, indexed queries against it. One instance lives on
    MainWindow (same lifetime pattern as the old IngestedStore) and is
    shared between AddLogsView (writes, via add_records) and ExplorerView
    (reads, via search)."""

    def __init__(self, db_path: Optional[str] = None, check_wal_bloat: bool = True) -> None:
        self.db_path = db_path or default_db_path()
        # check_wal_bloat: 2026-08-24 -- threads schema.connect()'s own new
        # parameter all the way through (SearchService -> LogStore ->
        # connect()). Defaults to True, i.e. unchanged pre-existing
        # behavior for every EXISTING caller of SearchService(...). Only
        # the four pure-read, per-UI-action worker call sites
        # (search_worker.py, context_lines_worker.py,
        # distinct_sources_worker.py, ranked_issues_worker.py) pass False
        # -- see schema.connect()'s own docstring for the full root-cause
        # writeup (real contention evidence from Gal's own logscan.log).
        self.store = LogStore(self.db_path, check_wal_bloat=check_wal_bloat)
        self._ensure_ingested_files_table()
        self._ensure_resume_checkpoints_table()
        # 2026-08-24 (Gal: "we must somehow improve the ingest speed and
        # duration" -- a real logscan.log covering a single ~3-hour
        # streaming ingest, with `add_records: stored 20000/20000` chunks
        # every ~15-20s at first, escalating to repeated 30-50s spikes and
        # one 162.180s outlier as the session went on, and the WAL file
        # having grown to 1432.8MB by the time a checkpoint finally ran).
        # See `add_records()`'s own comment below for the root cause this
        # tracks.
        self._records_since_checkpoint = 0
        # 2026-08-25 (Gal's own real logscan.log at ~11M records -- see
        # `_ANALYZE_REFRESH_THRESHOLD`'s own comment and
        # `ensure_query_planner_stats()`, schema.py, for the full root
        # cause/fix): mirrors `_records_since_checkpoint` above, tracking
        # cumulative inserts since the last `ANALYZE log_records` instead
        # of since the last WAL checkpoint.
        self._records_since_analyze = 0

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
        # content_hash -- 2026-08-23, added alongside hash_file_contents()
        # above (see its own docstring for the full root-cause writeup: an
        # exact (size, mtime) match was never enough to safely skip
        # re-parsing a cloud-synced file, since OneDrive/etc. can touch
        # mtime without changing content). `ALTER TABLE ... ADD COLUMN`,
        # guarded by checking PRAGMA table_info first, rather than adding
        # it to the CREATE TABLE column list above -- Gal's real database
        # already has real rows in this table from before this fix, and a
        # plain `CREATE TABLE IF NOT EXISTS` with a new column in its
        # definition silently does nothing on a table that already exists
        # (SQLite doesn't retroactively add columns that way), which would
        # leave every already-recorded fingerprint without one, forever.
        columns = {row["name"] for row in self.store.connection.execute("PRAGMA table_info(ingested_files)")}
        if "content_hash" not in columns:
            self.store.connection.execute("ALTER TABLE ingested_files ADD COLUMN content_hash TEXT")
        self.store.connection.commit()

    def file_fingerprint(self, source: str) -> Optional[Tuple[int, float]]:
        """(size, mtime) recorded the last time `source` was fully,
        successfully imported -- or None if it's never been imported (or
        the last attempt was cancelled/errored, which never records one).
        AddLogsView compares this against the file's CURRENT os.stat()
        result to decide whether it's safe to skip re-ingesting it."""
        row = self.store.connection.execute(
            "SELECT size, mtime FROM ingested_files WHERE source = ?", (_fingerprint_key(source),)
        ).fetchone()
        if row is None:
            return None
        return (row["size"], row["mtime"])

    def file_content_hash(self, source: str) -> Optional[str]:
        """The content hash (see hash_file_contents()) recorded the last
        time `source` was fully, successfully imported -- or None if it's
        never been imported, or was imported before this 2026-08-23 fix
        existed (an old row with no hash recorded yet). AddLogsView falls
        back to this ONLY when a file's size still matches its recorded
        fingerprint but its mtime doesn't -- see
        AddLogsView._should_skip_unchanged()."""
        row = self.store.connection.execute(
            "SELECT content_hash FROM ingested_files WHERE source = ?", (_fingerprint_key(source),)
        ).fetchone()
        if row is None:
            return None
        return row["content_hash"]

    def record_file_fingerprint(
        self, source: str, size: int, mtime: float, content_hash: Optional[str] = None
    ) -> None:
        """Called by AddLogsView once a file has been fully stored (never
        for a cancelled or errored import -- see its own docstring), and
        also called on its own (2026-08-23) when a size-matched-but-
        mtime-differed file is confirmed unchanged via content hash, to
        refresh just the recorded mtime so the next check hits the cheap
        size/mtime path directly instead of hashing again.

        `content_hash=None` (the default) deliberately does NOT clear a
        previously-recorded hash -- see the `COALESCE` below -- so a
        caller that only has (size, mtime) to report (or where hashing
        failed) never wipes out a good hash recorded earlier.

        Guarded (2026-08-27, US-59) against `sqlite3.ProgrammingError:
        Cannot operate on a closed database` -- root-caused from Gal's
        own pytest teardown crash: `IngestWorker`/`StoreWorker` finish on
        a background QThread and emit their `finished_ok` signal via a
        queued cross-thread connection, but `QThread.isRunning()`
        returning False only means the thread FUNCTION has returned --
        it says nothing about whether that queued signal has actually
        been delivered to and processed by the main thread yet (Qt's
        queued connections are inherently decoupled from thread
        lifetime). `MainWindow.closeEvent()` waits for
        `worker.isRunning()`/`store_worker.isRunning()` to go False, then
        immediately closes this module's SQLite connection -- so a
        worker that finishes in the narrow window between that wait
        returning and the window actually closing can have its
        `finished_ok` signal delivered (running `_finish_file()` ->
        this method) AFTER the connection is already closed. Rather than
        restructure `closeEvent()` to drain Qt's event queue (itself a
        new risk: pumping events there could let `_finish_file()`'s own
        `_start_next()` spawn ANOTHER background worker while the app is
        mid-teardown), this follows the same narrow, catch-at-the-point-
        of-risk pattern already used elsewhere in this codebase (see
        `watcher.py`'s OSError handling, `add_logs_view.py`'s
        `_on_store_error`/`_on_worker_error`): a file that finishes
        importing in the last instant before the app closes safely loses
        just its "skip re-import next time" fingerprint (a pure
        optimization -- see this method's own module-level docstring
        section above), never a crash. The file's actual records were
        already committed by `add_records()` before this is ever
        called, so no real data is at risk either way."""
        try:
            self.store.connection.execute(
                """
                INSERT INTO ingested_files (source, size, mtime, last_ingested_at, content_hash)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(source) DO UPDATE SET
                    size = excluded.size,
                    mtime = excluded.mtime,
                    last_ingested_at = excluded.last_ingested_at,
                    content_hash = COALESCE(excluded.content_hash, ingested_files.content_hash)
                """,
                (_fingerprint_key(source), size, mtime, time.time(), content_hash),
            )
            # 2026-09-07: same _commit_or_raise_disk_full() routing as
            # record_resume_checkpoint()/clear_resume_checkpoint() -- see
            # that method's own comment for the full writeup. Lowest-risk
            # of the sites fixed this day (this method's own docstring
            # notes the file's real records are already committed by the
            # time this ever runs), fixed anyway for consistency: disk
            # space can still be exhausted by something else on the same
            # machine between that commit and this one.
            self.store._commit_or_raise_disk_full()
        except sqlite3.ProgrammingError:
            logger.warning(
                "record_file_fingerprint: database already closed (window closed mid-import) -- "
                "skipping fingerprint for %s; the file's records were already saved",
                os.path.basename(source) or source,
            )

    # ---- US-70 (2026-08-31): cross-path duplicate CONTENT detection --
    # see _DUPLICATE_SUFFIX_RE/_normalized_basename() above for the full
    # origin story and Gal's own confirmed scope. Deliberately two
    # separate methods, cheap-first: find_cross_path_duplicate_candidates()
    # never touches the new file's own bytes (pure SQL against
    # `ingested_files`, the same table file_fingerprint()/file_content_
    # hash() already use), so calling it for every file dropped into Add
    # Logs costs nothing beyond one indexed-by-nothing-but-cheap SELECT.
    # find_cross_path_duplicate() -- the one AddLogsView actually calls --
    # only pays the real cost of hashing the NEW file's bytes (via the
    # existing hash_file_contents()) when a same-size, same-base-name
    # candidate already exists, exactly the "don't hash every file for
    # nothing" design confirmed while scoping this with Gal.

    def find_cross_path_duplicate_candidates(self, source: str, size: int) -> List[str]:
        """Cheap first pass, no file I/O on `source` itself: every OTHER
        previously-fully-imported path recorded in `ingested_files` that
        shares `source`'s exact byte size AND its normalized base name
        (Gal's confirmed "same size same name" criterion, with "name"
        loosened to ignore a Windows/browser " (1)"-style duplicate-
        download suffix -- see _normalized_basename()'s own docstring).
        `content_hash IS NOT NULL` excludes rows recorded before the
        2026-08-23 hashing fix existed, or where hashing failed at the
        time -- nothing to safely compare against, so those never appear
        as a candidate rather than risking a false "duplicate" prompt.
        Returns fingerprint-key-normalized paths (see _fingerprint_key()),
        since that's what's actually stored as `ingested_files.source`."""
        target_key = _fingerprint_key(source)
        target_basename = _normalized_basename(source)
        rows = self.store.connection.execute(
            "SELECT source FROM ingested_files WHERE size = ? AND source != ? AND content_hash IS NOT NULL",
            (size, target_key),
        ).fetchall()
        return [row["source"] for row in rows if _normalized_basename(row["source"]) == target_basename]

    def find_cross_path_duplicate(self, source: str, size: int) -> Optional[str]:
        """Full check AddLogsView calls before queuing a new file: if
        `source`'s content exactly matches a DIFFERENT, already-imported
        path (same size, same normalized base name, AND -- confirmed here,
        not assumed from size/name alone -- an exact whole-file content
        hash match), returns that other path so the caller can ask Gal
        whether to import it anyway. Returns None if there's no same-
        size/same-name candidate at all (the common case -- costs one
        cheap SELECT and nothing else), or if `source` itself can't be
        hashed (unreadable/deleted mid-check -- treated as "can't verify,
        don't flag" everywhere else content hashing is used in this
        module, same principle here)."""
        candidates = self.find_cross_path_duplicate_candidates(source, size)
        if not candidates:
            return None
        new_hash = hash_file_contents(source)
        if new_hash is None:
            return None
        placeholders = ",".join("?" for _ in candidates)
        rows = self.store.connection.execute(
            f"SELECT source, content_hash FROM ingested_files WHERE source IN ({placeholders})",
            candidates,
        ).fetchall()
        for row in rows:
            if row["content_hash"] == new_hash:
                return row["source"]
        return None

    # ---- resume checkpoints for an interrupted large import (2026-08-29,
    # AC per Gal: "I think import storage part is not working" -- a real,
    # live incident where his logscan.log showed HDFS.log, an already-
    # mostly-imported ~1.58GB file whose PREVIOUS import had been cancelled
    # partway through, re-added via a folder "recollection" and showing
    # "add_records: stored 0/20000 records" chunk after chunk for over 20
    # minutes straight. Root cause, confirmed by reading the code: nothing
    # was actually broken -- normalizer.py's deterministic per-record id
    # (source path + byte offset + line number) plus LogStore.insert_many()'s
    # `INSERT OR IGNORE` correctly recognized every record as already
    # stored and correctly declined to duplicate it. The real problem is
    # that a CANCELLED (or errored, or app-closed-mid-import) file's import
    # never gets the "already imported, skip entirely" fingerprint above
    # (record_file_fingerprint() is only ever called on a full, clean
    # finish -- see that method's own docstring) -- so re-adding it forces
    # a full re-read of the WHOLE file from byte 0, correctly but
    # expensively rediscovering almost everything as an already-stored
    # duplicate, for as long as the file takes to fully re-scan (which,
    # for a multi-GB file on a real disk, is easily tens of minutes to
    # multiple hours -- exactly what Gal's own conn.log did just before
    # this, needing to be cancelled again after 166912.58s / 46+ hours).
    #
    # The fix: remember a RESUME POINT (byte_offset, line_number), updated
    # after every successfully-stored chunk of ANY streaming ingest (not
    # just at final completion), so a future add of the SAME unchanged
    # file can pick up reading exactly where the previous attempt left
    # off, instead of starting over from byte 0. This is always a safe
    # place to resume from regardless of whether the log format groups
    # multiple physical lines into one record (e.g. a Java stack trace):
    # the checkpoint is recorded as the position right after the LAST
    # fully-closed logical record in a chunk (see
    # ingest_pipeline._ingest_file_streaming()'s own comment) -- i.e.
    # exactly where the SAME continuous read would already be, with no
    # logical record left half-open. A brand new parser, fed starting
    # from exactly that byte, behaves identically to the original
    # uninterrupted read continuing from there.
    #
    # Deliberately its own table, NOT new columns on ingested_files above:
    # that table's own (size, mtime) columns specifically mean "this file
    # was FULLY, successfully imported at this exact size/mtime" --
    # file_fingerprint()'s callers rely on that precise meaning to decide
    # whether it's safe to skip a file ENTIRELY. Storing an in-progress,
    # possibly-still-cancelled run's (size, mtime) in those same columns
    # would corrupt that meaning: a file cancelled after reading only 10%
    # of it would then look, to file_fingerprint(), exactly like one that
    # was fully imported -- silently skipping the other 90% forever the
    # next time it's added. A dedicated table keeps "fully done, skip
    # entirely" and "partly done, resume from here" from ever being
    # confused with each other.
    #
    # Scope: only ever populated by the plain-file streaming ingest path
    # (ingest_worker.py's _run_streaming()) -- archives, JSON bundles, and
    # CSV bundles never pass a resume checkpoint through (see
    # ingest_pipeline.ingest_file()'s own docstring), so this never
    # applies to them; they keep today's existing "unchanged -> skip
    # entirely, anything else -> full reparse" behavior, unaffected.

    def _ensure_resume_checkpoints_table(self) -> None:
        self.store.connection.execute(
            """
            CREATE TABLE IF NOT EXISTS resume_checkpoints (
                source        TEXT PRIMARY KEY,
                size          INTEGER NOT NULL,
                mtime         REAL NOT NULL,
                byte_offset   INTEGER NOT NULL,
                line_number   INTEGER NOT NULL,
                stored_count  INTEGER NOT NULL,
                updated_at    REAL NOT NULL
            )
            """
        )
        self.store.connection.commit()

    def resume_checkpoint(self, source: str) -> Optional[Tuple[int, float, int, int, int]]:
        """(size, mtime, byte_offset, line_number, stored_count) recorded
        after the last successfully-stored chunk of an ingest of `source`
        that did NOT reach a full, clean completion -- or None if there's
        no such checkpoint (never interrupted, or already superseded by a
        full completion -- see clear_resume_checkpoint()). The caller
        (IngestWorker) must compare (size, mtime) here against the file's
        CURRENT os.stat() result before trusting (byte_offset,
        line_number) as a safe place to resume from -- ANY difference at
        all (even just mtime) means the file changed since this
        checkpoint was recorded, so it must be discarded rather than
        trusted, exactly matching file_fingerprint()'s own "any change at
        all means don't skip" safety rule."""
        row = self.store.connection.execute(
            "SELECT size, mtime, byte_offset, line_number, stored_count FROM resume_checkpoints WHERE source = ?",
            (_fingerprint_key(source),),
        ).fetchone()
        if row is None:
            return None
        return (row["size"], row["mtime"], row["byte_offset"], row["line_number"], row["stored_count"])

    def record_resume_checkpoint(
        self, source: str, size: int, mtime: float, byte_offset: int, line_number: int, stored_count: int
    ) -> None:
        """Upsert, called after each successfully-stored streaming chunk
        of a plain-file ingest -- so an interrupted import always has a
        recent, safe resume point on file even if the app is closed or
        crashes before the file finishes, not just on a clean cancel.
        Guarded against a closed database the same way
        record_file_fingerprint() is (see that method's own docstring) --
        a checkpoint is a pure optimization; losing the very last one to
        a mid-teardown race costs nothing but one extra (already cheap,
        already-correct) full re-scan next time this file is re-added.

        US-89 (2026-09-04, AC per Gal -- real traceback: "Ingest failed
        unexpectedly for Throughput.csv -- skipping this file (OverflowError:
        Python int too large to convert to SQLite INTEGER)"). Root cause
        was watcher.py handing this method a `byte_offset` that came from
        `TextIOWrapper.tell()`'s mid-stream "opaque cookie" value, which is
        NOT a real byte count and can be arbitrarily larger than SQLite's
        64-bit INTEGER range (see watcher.py's _drain()/_check_and_read()
        comments for the full writeup) -- fixed at the source there, so
        `byte_offset` should always be a genuine, small file position by
        the time it reaches here now. Also broadened this method's own
        guard from just sqlite3.ProgrammingError to also catch
        OverflowError directly, as defense in depth -- store.py's
        _insert_row() already guards its own INSERT the same way (added
        2026-08-12, for this exact exception type), and this method was
        the one write path in the resume-checkpoint feature that didn't
        match that precedent. A checkpoint write failing this way is
        exactly as safe to skip as a closed-database race: it costs one
        extra full re-scan next time this file is re-added, never data
        loss (the records themselves were already durably stored via
        on_chunk() before this checkpoint call ever runs -- see
        ingest_worker.py's _run_streaming())."""
        try:
            self.store.connection.execute(
                """
                INSERT INTO resume_checkpoints (source, size, mtime, byte_offset, line_number, stored_count, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source) DO UPDATE SET
                    size = excluded.size,
                    mtime = excluded.mtime,
                    byte_offset = excluded.byte_offset,
                    line_number = excluded.line_number,
                    stored_count = excluded.stored_count,
                    updated_at = excluded.updated_at
                """,
                (_fingerprint_key(source), size, mtime, byte_offset, line_number, stored_count, time.time()),
            )
            # 2026-09-07: routed through LogStore's own
            # _commit_or_raise_disk_full() instead of a bare
            # `self.store.connection.commit()` -- a FOURTH site sharing
            # the same 2026-09-07 disk-full-at-commit-time gap (see
            # store.py's insert_many() docstring for the full HDFS_v1.zip/
            # HDFS_v2.zip writeup). This checkpoint commit runs after
            # EVERY chunk of a streaming ingest (ingest_worker.py's
            # _run_streaming()/_on_checkpoint()), the same hot loop
            # add_records() runs in -- so it is just as able to be the
            # commit that first discovers the disk is full. Unlike the
            # ProgrammingError/OverflowError cases below (deliberately
            # swallowed -- a checkpoint write failing that way is a pure,
            # safe-to-skip optimization loss per this method's own
            # docstring), a disk-full condition here is NOT safe to treat
            # as "skip this one checkpoint and carry on": the very same
            # disk is about to fail this file's actual data commits too,
            # so this must surface as DiskFullError and propagate (NOT be
            # caught by either except clause below, since DiskFullError is
            # neither of those types) so ingest_worker.py's dedicated
            # disk_full handling -- not the generic error path -- is what
            # runs.
            self.store._commit_or_raise_disk_full()
        except sqlite3.ProgrammingError:
            logger.warning(
                "record_resume_checkpoint: database already closed (window closed mid-import) -- "
                "skipping checkpoint for %s; records already stored so far are unaffected",
                os.path.basename(source) or source,
            )
        except OverflowError as exc:
            logger.warning(
                "record_resume_checkpoint: skipping an unstorable checkpoint for %s (%s) -- "
                "records already stored so far are unaffected; this file will do one extra "
                "full re-scan instead of resuming, next time it's re-added",
                os.path.basename(source) or source,
                exc,
            )

    def clear_resume_checkpoint(self, source: str) -> None:
        """Called once a file finishes importing fully and cleanly (same
        condition record_file_fingerprint() itself uses -- at that point
        the ordinary "already imported, skip entirely" fingerprint takes
        over and a resume checkpoint is no longer needed), and also
        whenever a stored checkpoint is found to no longer match the
        file's current (size, mtime) -- either way, a stale/superseded
        checkpoint must never be offered for resume again."""
        try:
            self.store.connection.execute("DELETE FROM resume_checkpoints WHERE source = ?", (_fingerprint_key(source),))
            # 2026-09-07: same _commit_or_raise_disk_full() routing as
            # record_resume_checkpoint() just above, for consistency --
            # see that method's own new comment for the full writeup.
            self.store._commit_or_raise_disk_full()
        except sqlite3.ProgrammingError:
            logger.warning(
                "clear_resume_checkpoint: database already closed (window closed mid-import) -- "
                "leaving a possibly-stale checkpoint for %s in place; a mismatched checkpoint "
                "always falls back safely to a full reparse next time, never a wrong result",
                os.path.basename(source) or source,
            )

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
        stop partway through).

        US-40 part 7 (2026-08-25): the real write work below now runs
        under `_ADD_RECORDS_WRITE_LOCK` -- see that module-level lock's
        own comment (just above the class) for the full real-evidence
        writeup on why (concurrent ingest worker threads genuinely
        colliding at the SQLite level, not just a single slow writer).
        Split into this thin public method (handles the empty-records
        short-circuit, which never needs the lock) plus a private
        `_add_records_locked()` carrying the actual body, unchanged."""
        if not records:
            return 0
        with _ADD_RECORDS_WRITE_LOCK:
            return self._add_records_locked(records, on_progress, progress_every, should_cancel)

    def _add_records_locked(
        self,
        records: Sequence[Any],
        on_progress: Optional[Callable[[int], None]] = None,
        progress_every: int = 500,
        should_cancel: Optional[Callable[[], bool]] = None,
    ) -> int:
        """The real add_records() body -- always called with
        `_ADD_RECORDS_WRITE_LOCK` already held by the caller (add_records()
        above). Not meant to be called directly from outside this class."""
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
        #
        # UPDATE 2026-08-24 (Gal: "we must somehow improve the ingest speed
        # and duration"). This threshold check used to compare `inserted`
        # -- the count from THIS ONE add_records() call -- against
        # _WAL_CHECKPOINT_THRESHOLD (50,000). That's correct for the
        # non-streaming path (one call, the whole file). But
        # ingest_worker.py's streaming path (US-40, for any file large
        # enough to matter) calls add_records() once per 20,000-record
        # chunk (_CHUNK_SIZE, ingest_pipeline.py), reusing the SAME
        # SearchService/connection for the entire file -- and 20,000 is
        # ALWAYS below 50,000, no matter how many chunks the file takes.
        # Confirmed directly from Gal's logscan.log: a single streamed
        # ingest ran for ~3 hours, storing 20,000-record chunks the whole
        # time, and NOT ONE of those chunks ever triggered this checkpoint
        # -- the WAL simply grew, unchecked, to 1432.8MB by the time
        # anything finally checkpointed it (an unrelated, short-lived
        # connection's own opportunistic startup checkpoint -- see
        # schema.py's `_checkpoint_if_wal_already_bloated()` -- racing
        # against this still-active writer instead of this method ever
        # trying itself). Every read AND every subsequent write pays the
        # cost of reconciling against that ever-growing WAL, which is
        # exactly the "escalating stalls over a long ingest" pattern in his
        # log (mostly 14-17s per chunk early on, climbing to repeated
        # 30-50s spikes and one 162.180s outlier later in the same
        # session). Fix: track CUMULATIVE inserted records across every
        # add_records() call made on this SearchService instance (reset to
        # 0 after each checkpoint attempt), so a long streaming ingest
        # checkpoints periodically -- roughly every 3rd chunk at the
        # existing 50,000 threshold -- keeping the WAL bounded instead of
        # growing for the entire multi-hour ingest. Non-streaming callers
        # (one call, already 50,000+) are unaffected: `_records_since_checkpoint`
        # starts at 0 and this still fires on the very first call, exactly
        # as before.
        self._records_since_checkpoint += inserted
        if self._records_since_checkpoint >= _WAL_CHECKPOINT_THRESHOLD:
            checkpoint_started = time.perf_counter()
            checkpoint_wal_truncate_with_retry(self.store.connection, "add_records: post-insert")
            self._records_since_checkpoint = 0
            logger.info(
                "add_records: WAL checkpoint after large insert finished in %.3fs (see line above for outcome)",
                time.perf_counter() - checkpoint_started,
            )

        # 2026-08-25: periodic ANALYZE refresh -- see
        # `_ANALYZE_REFRESH_THRESHOLD`'s own comment and
        # `ensure_query_planner_stats()` (schema.py) for the full root
        # cause/fix. `ensure_query_planner_stats()` itself only bootstraps
        # a database that has never had stats at all -- deliberately not
        # reused here, since this call must re-run periodically as the
        # table keeps growing during one long streaming ingest, not just
        # once.
        #
        # UPDATE 2026-08-26 (v4.9.82): `PRAGMA analysis_limit=1000` set
        # immediately before `ANALYZE` -- real evidence from Gal's own
        # logscan.log showed this call taking 1068.7s, then 337.8s,
        # unbounded, each one a genuine multi-minute ingest stall (see
        # `_ANALYZE_REFRESH_THRESHOLD`'s own updated comment above and
        # `ensure_query_planner_stats()`'s docstring, schema.py, for the
        # full writeup and the verified ~15,000x reduction this bound
        # achieves at the same real ~11M-record scale in this sandbox).
        self._records_since_analyze += inserted
        if self._records_since_analyze >= _ANALYZE_REFRESH_THRESHOLD:
            analyze_started = time.perf_counter()
            # 2026-09-03: split lock-wait from actual ANALYZE compute time --
            # added during the investigation into escalating periodic-ANALYZE
            # durations in Gal's real logscan.log (55.6s -> 86.9s -> 220.8s,
            # despite `analysis_limit=1000` already being in place since
            # v4.9.82 -- confirmed by benchmark to keep raw ANALYZE compute
            # at ~0.003s even at 1.5M rows/10 indexes, so escalating
            # multi-minute numbers here can't be genuine ANALYZE compute
            # cost). `ANALYZE log_records` writes to `sqlite_stat1`, which
            # needs THIS connection's own write transaction -- if another
            # connection (e.g. AlertsEvaluateWorker's own connection, see
            # alerts_evaluate_worker.py, which opens a fresh connection to
            # this same db_path on every evaluate() cycle and does its own
            # real INSERT/UPDATE+commit into `alerts`) is mid-write at that
            # moment, SQLite silently blocks INSIDE a single execute() call
            # for up to `_BUSY_TIMEOUT_SECONDS` (300s, schema.py) before
            # raising "database is locked" -- a pure lock-wait would look
            # IDENTICAL to slow ANALYZE compute in the old single-number log
            # line. `BEGIN IMMEDIATE` acquires that same write lock up
            # front, so timing it separately isolates the wait; SQLite would
            # have done this same acquisition anyway inside the bare
            # `ANALYZE` call -- this makes an existing wait visible, it does
            # not add a new one or change what gets committed.
            self.store.connection.execute("BEGIN IMMEDIATE")
            lock_acquired = time.perf_counter()
            self.store.connection.execute("PRAGMA analysis_limit=1000")
            self.store.connection.execute("ANALYZE log_records")
            analyze_done = time.perf_counter()
            # 2026-09-07: routed through LogStore's own
            # _commit_or_raise_disk_full() instead of a bare
            # `self.store.connection.commit()` -- this was a THIRD,
            # separate site with the exact same gap fixed in store.py's
            # insert_many()/insert() this same day (see that method's
            # docstring for the full real-evidence writeup, HDFS_v1.zip/
            # HDFS_v2.zip). This ANALYZE commit runs on the same
            # long-lived connection, mid-streaming-ingest, so it is just
            # as capable of being the commit that first discovers the
            # disk is full -- and a bare commit() here would have raised
            # a raw, un-converted sqlite3.OperationalError straight past
            # ingest_worker.py's dedicated `except DiskFullError:` clause,
            # into its generic `except Exception:` instead (the exact
            # class of bug this whole fix closes). Reuses LogStore's own
            # helper rather than duplicating its _is_disk_full_error()
            # check here.
            self.store._commit_or_raise_disk_full()
            finished = time.perf_counter()
            self._records_since_analyze = 0
            logger.info(
                "add_records: periodic ANALYZE log_records finished in %.3fs "
                "(lock-wait %.3fs, ANALYZE compute %.3fs, commit %.3fs)",
                finished - analyze_started,
                lock_acquired - analyze_started,
                analyze_done - lock_acquired,
                finished - analyze_done,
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
        # 2026-08-30 (per Gal: a real teardown crash caught running the
        # full suite on his own machine, `tests/test_live_rebuild_
        # workers.py::test_alerts_list_updates_via_background_worker_on_
        # real_db`, 947 passed / 1 error): the exact same "queued Qt
        # signal fires after the DB connection is already closed" class
        # of race US-59 already fixed for `record_file_fingerprint()` --
        # just a different, previously-unguarded call site. His own
        # captured log shows the mechanism directly: a second file's
        # `add_records` completes and fires `resultsChanged` right as the
        # test window is closing; by the time Qt actually delivers that
        # queued signal, `_rebuild()` on all four of Dashboard/Explorer/
        # Issues/Alerts (every one of them calls `has_any_records()` ->
        # `count()` as its first real-data check) runs against an
        # already-closed `sqlite3.Connection`. Guarded here, at the one
        # shared choke point all four views' crashes actually went
        # through, rather than in each of the four call sites
        # separately -- same "the file's records were already saved, no
        # real data is at risk" reasoning as `record_file_fingerprint`'s
        # own fix: if the connection is already closed, the app (or, in
        # a test, the widget asking) is already being torn down, so
        # answering "0 records" here is harmless, not a wrong answer to
        # anything that still matters.
        try:
            return self.store.count()
        except sqlite3.ProgrammingError:
            logger.warning(
                "count: database already closed (window closed mid-rebuild) -- "
                "reporting 0 records rather than crashing"
            )
            return 0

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

        Most-recent-first by the log's own `timestamp` (event time), same
        ordering as search()'s no-filter case after the US-72 (2026-08-31)
        fix -- see _search()'s own comment for the full evidence trail
        (Gal's two "latest 2000" screenshots landing in different eras,
        the real logscan.log correlation, and the 2M-row benchmark). Used
        to be `ingested_at` (import time); changed so a truncated result
        keeps the records that are actually most recent IN THE LOGS, not
        just the ones LogScan happened to import most recently -- during a
        bulk historical-import workflow those are very different things,
        and Issues/Alert Center clustering should reflect "what's happening
        right now" in the log content, matching what Log Explorer shows.

        Returns (records, truncated): `records` is a list of plain dicts
        (row_to_dict shape, same as search()); `truncated` is True if
        there were more matching records than `limit` -- callers should
        surface that honestly (e.g. "based on the N most recent records")
        rather than silently ranking/detecting over a partial dataset as
        if it were the whole story.
        """
        # US-72 (2026-08-31): self-heal, same as _search()'s own call --
        # this method doesn't route through _search(), so it needs its own.
        ensure_timestamp_index(self.store.connection)
        # US-77 (2026-09-02): unconditionally exclude fallback-timestamped
        # rows -- unlike Explorer's search(), this method takes no `tags`
        # a caller could use to ask for them back, and Issues/Alert Center
        # clustering should never rank a fabricated "now" value as if it
        # were real recent activity. See _search()'s own exclude_fallback
        # comment for the full root cause/evidence.
        ensure_timestamp_fallback_index(self.store.connection)
        # US-81 (2026-09-02): same unconditional exclusion as
        # is_timestamp_fallback just above, same reason -- Issues/Alert
        # Center clustering should never rank LogScan's own operational
        # log as if it were real recent log activity either. See
        # ensure_own_log_index()'s own docstring for the full root
        # cause/evidence.
        ensure_own_log_index(self.store.connection)
        if severities:
            placeholders = ",".join("?" for _ in severities)
            # v4.9.139: force idx_log_records_severity when the requested
            # severities are rare enough that walking idx_log_records_
            # timestamp to the end looking for them would be far more
            # expensive -- see _should_force_severity_index()'s own
            # docstring for the real-world evidence/cost model.
            indexed_by = (
                "INDEXED BY idx_log_records_severity "
                if _should_force_severity_index(self.store.connection, severities, limit)
                else ""
            )
            sql = (
                f"SELECT * FROM log_records {indexed_by}WHERE severity IN ({placeholders}) "
                "AND is_timestamp_fallback = 0 AND is_own_log = 0 ORDER BY timestamp DESC LIMIT ?"
            )
            params: List[Any] = list(severities) + [limit + 1]
        else:
            sql = (
                "SELECT * FROM log_records WHERE is_timestamp_fallback = 0 "
                "AND is_own_log = 0 ORDER BY timestamp DESC LIMIT ?"
            )
            params = [limit + 1]

        rows = self.store.connection.execute(sql, params).fetchall()
        records = [row_to_dict(r) for r in rows]
        truncated = len(records) > limit
        return records[:limit], truncated

    def top_sources(self, limit: int = 5) -> List[Tuple[str, int]]:
        """US-15 AC1's "top sources" Dashboard widget: the `limit` sources
        with the most stored records, most-first, as (source, count) pairs.

        US-84 (2026-09-03, real evidence, see
        ensure_source_counts_backfilled()'s own docstring for the full
        root-cause writeup): this USED to run a plain `GROUP BY`/
        `ORDER BY COUNT(*)` query directly over `log_records` -- the
        docstring claimed that "scales with the number of DISTINCT
        sources... not with total record count", which turned out to be
        false at Gal's real scale: a live py-spy dump plus logscan.log
        caught this exact call taking 46.888s, then 70.492s and still
        climbing, growing in lockstep with his continuously-imported
        database, not with how many distinct sources he actually has.
        Reads from `source_counts` now instead -- a small summary table
        `_DDL`'s two triggers keep current at write time (one row per
        DISTINCT source), so this is genuinely O(distinct sources) as
        originally intended, typically tens to low hundreds of rows
        regardless of how large `log_records` grows. `cnt > 0` filters out
        a source whose every record has since aged out via retention
        (the AFTER DELETE trigger decrements rather than removing the
        row, so a fully-retired source's row can linger at cnt=0)."""
        ensure_source_counts_backfilled(self.store.connection)
        started = time.perf_counter()
        rows = self.store.connection.execute(
            "SELECT source, cnt FROM source_counts WHERE cnt > 0 "
            "ORDER BY cnt DESC, source LIMIT ?",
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
        wrap each string as {"timestamp": ts} before passing it in).

        US-72 (2026-08-31): ordering changed from `ingested_at` to
        `timestamp` for the same reason as records_for_detection() -- see
        that method's docstring and _search()'s comment for the evidence."""
        started = time.perf_counter()
        # Self-heal, same as records_for_detection()/_search().
        ensure_timestamp_index(self.store.connection)
        # US-77 (2026-09-02): same unconditional fallback-row exclusion as
        # records_for_detection() just above -- see that method's own
        # comment and _search()'s exclude_fallback comment for the full
        # root cause/evidence (Dashboard's volume/error-rate widgets
        # should reflect real log activity, not a fallback-noise spike).
        ensure_timestamp_fallback_index(self.store.connection)
        # US-81 (2026-09-02): same unconditional exclusion as
        # records_for_detection() just above -- Dashboard's volume/error-
        # rate widgets should reflect real log activity, not a spike of
        # LogScan's own operational log while it happens to be running.
        ensure_own_log_index(self.store.connection)
        if severities:
            placeholders = ",".join("?" for _ in severities)
            # v4.9.139: same forced-index decision as
            # records_for_detection()'s identical severity branch -- see
            # _should_force_severity_index()'s docstring for the real
            # 1625.824s incident this fixes and the cost model behind it.
            indexed_by = (
                "INDEXED BY idx_log_records_severity "
                if _should_force_severity_index(self.store.connection, severities, limit)
                else ""
            )
            sql = (
                f"SELECT timestamp FROM log_records {indexed_by}WHERE severity IN ({placeholders}) "
                "AND is_timestamp_fallback = 0 AND is_own_log = 0 ORDER BY timestamp DESC LIMIT ?"
            )
            params: List[Any] = list(severities) + [limit + 1]
        else:
            sql = (
                "SELECT timestamp FROM log_records WHERE is_timestamp_fallback = 0 "
                "AND is_own_log = 0 ORDER BY timestamp DESC LIMIT ?"
            )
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

    def latest_ingested_at_by_source(self) -> Dict[str, float]:
        """US-16 Absence/silence alert rule, batched version of
        `latest_ingested_at()` above -- one query for EVERY distinct
        source's latest `ingested_at`, instead of one query per source.

        Real py-spy evidence from Gal's own machine, 2026-08-31 (a live
        thread dump captured with a frozen UI, `py-spy dump --pid`):
        the main/UI thread was blocked inside AlertsView.
        _fetch_live_evaluation() -> (its own background AlertsEvaluateWorker,
        waited on via a nested QEventLoop) -> AlertService._evaluate_rule()
        -> _evaluate_absence() -> a plain Python `for source in
        self._search_service.distinct_sources(): ... latest_ingested_at
        (source=source)` loop -- one `SELECT MAX(ingested_at) ... WHERE
        source = ?` PER distinct source. Gal's own Explorer screenshot
        from the same session shows "All 998 sources" -- so an
        unconfigured (no `source` param) Absence rule was issuing
        roughly a THOUSAND sequential queries every single evaluation
        cycle, and _on_worker_finished() (add_logs_view.py) re-triggers
        one such evaluation cycle after EVERY file (or, inside an
        archive, every MEMBER) finishes importing -- so during a large
        archive import with many members, this could fire dozens of
        times in a row. Each of those ~1000 queries also has to contend
        with whatever large streaming import is simultaneously writing
        to the same database (real evidence, same py-spy dump: a
        concurrent thread was mid-`insert_many()`/`_insert_row()` at
        that exact moment) -- individually cheap, collectively very
        slow exactly when the database is busiest.

        This replaces the whole "enumerate distinct sources, then query
        each one separately" two-query-types-times-998 pattern with a
        single `GROUP BY source` query -- semantically identical (same
        `log_records` table, same MAX(ingested_at), and a source with
        zero records simply never appears in either form, matching
        distinct_sources()'s own "only sources that have had at least
        one record" contract) but issued exactly once regardless of how
        many distinct sources exist. `_evaluate_absence()` below is the
        only caller -- see its own updated comment.

        UPDATE 2026-08-31: the batched query above still wasn't enough on
        its own -- a SECOND real logscan.log from Gal, captured AFTER this
        fix was already on his machine, showed `latest_ingested_at_by_
        source: 35 sources in 149.839s` with no concurrent ingest running.
        Root cause and fix: see `ensure_absence_alert_index()`'s own
        docstring (`_vendored_storage/schema.py`) for the
        `idx_log_records_source_ingested` covering index this now relies
        on. The `ensure_absence_alert_index()` call below is
        self-healing/defensive (`StartupDetectionWorker` already builds
        this index proactively at startup -- see its own docstring) --
        its `sqlite_master` pre-check is a cheap, near-instant read once
        the index exists, so this costs nothing on the common path."""
        ensure_absence_alert_index(self.store.connection)
        started = time.perf_counter()
        rows = self.store.connection.execute(
            "SELECT source, MAX(ingested_at) AS latest FROM log_records GROUP BY source"
        ).fetchall()
        result = {row["source"]: row["latest"] for row in rows if row["latest"] is not None}
        elapsed = time.perf_counter() - started
        level = logger.warning if elapsed > 1.0 else logger.info
        level("latest_ingested_at_by_source: %d sources in %.3fs", len(result), elapsed)
        return result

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
        see _HIDDEN_BY_DEFAULT_TAGS above); some (but not all) known tags
        means "match a record carrying ANY of these tags" (true OR,
        narrowing down, same as a partial severities/sources selection);
        EVERY known tag checked means "no tag filter at all" -- same
        "every box checked == no filter" convention severities/sources
        already use, including showing rows normally hidden by default.
        See US-55 (2026-08-23) and its v4.9.61 correction for the full
        history: checking multiple tags used to silently collapse to "no
        filter" (the original bug); the first fix instead made "every tag
        checked" mean "show ONLY tagged rows" (deliberately, reasoning
        that a record can carry zero tags unlike severity/source) -- but
        that surprised Gal in practice: checking every box in every
        filter group (a natural "clear all filters" gesture) produced a
        genuine "0 matching records" against his real database, because
        none of the records ingested at that point happened to carry any
        of the 7 known tags. Reverted to match severities/sources exactly
        -- "check every box" reads as "select all / stop filtering," not
        "narrow to a special category," and matching that expectation
        matters more here than the tags-can-be-empty distinction did.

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

    @_with_search_time_limit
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
        # US-72 (2026-08-31): every "exact order" query path below (the
        # no-filter default view, and the below-cap filtered/union-severity
        # paths -- see each one's own comment) now sorts by `timestamp`
        # instead of `ingested_at`. Self-healing, same pattern as
        # `ensure_absence_alert_index()`'s own call site
        # (`latest_ingested_at_by_source()` above): `StartupDetectionWorker`
        # already builds `idx_log_records_timestamp` proactively at
        # startup, so this is a cheap, near-instant `sqlite_master`
        # pre-check on the common path -- but calling it here too means a
        # search run before that background build finishes (or against an
        # older database file) still gets a real index-driven sort instead
        # of silently falling back to a full-table scan + blocking sort,
        # which is exactly the freeze-bug class this whole session has
        # been fixing elsewhere.
        ensure_timestamp_index(self.store.connection)
        # US-77 (2026-09-02, AC per Gal: "its seems that the search in log
        # explorer doesn't work correctly. It not return all latest stored
        # loglines when the query line is * or empty"). Root cause,
        # confirmed against Gal's own real logscan.log (the no-filter
        # view's visible count stuck at ~462-465 while the true total grew
        # by 165,000+ during a live bulk import) and his own screenshot
        # (the visible rows were almost entirely "~ Inferred timestamp"
        # noise): normalizer.py's timestamp_fallback mechanism sets
        # `timestamp` to ingestion wall-clock ("now") for any line that
        # fails to parse its own timestamp -- a blank line, a reference
        # file, or ANY currently-unsupported format (this session's live
        # example: Snort's alert.full, see US-76). Since a fabricated
        # "now" is by construction always the most recent value in the
        # column, these rows permanently win every ORDER BY timestamp DESC
        # ranking below, crowding out real content no matter how much of
        # it is actually being imported at the same time.
        #
        # This is NOT simply US-72 needing to be reverted -- sorting by
        # the log's own real event time remains correct for genuinely-
        # parsed content, per Gal's own explicit US-72 choice. The bug is
        # narrower: a fabricated fallback value was never meant to compete
        # in that ranking at all, just an unexamined side effect of
        # combining two independently-reasonable pieces of pre-existing
        # code. Presented to Gal as a real design/UX tradeoff (same
        # convention as US-72 itself) with three options; **Gal chose:
        # "Exclude fallback rows from ranking."**
        #
        # `exclude_fallback` gates ONLY the true no-filter branch just
        # below (query_text/severities/sources/since/until ALL empty --
        # exactly "the default 'latest' view" Gal's report and my own
        # recommended option both described), and is False whenever
        # `tags` is set to ANYTHING at all -- not just specifically
        # "timestamp_fallback". This was deliberately narrowed down from
        # an earlier, broader attempt (gating every "exact order" branch
        # US-72 touched, and treating only an explicit "timestamp_fallback"
        # tag selection as opting back in) after that broader version
        # broke real, already-shipped, already-tested behavior: `tags`
        # like "no_native_severity"/"blank_line" almost always co-occur
        # with "timestamp_fallback" on the same rows (a Mac.log-shaped
        # year-less-timestamp line, or a genuinely blank line, fails BOTH
        # a native-severity check AND a native-timestamp parse) -- so
        # excluding fallback rows from the SQL fetch whenever the caller
        # hadn't asked for "timestamp_fallback" BY NAME also silently
        # excluded rows the caller WAS asking for by a different tag name,
        # and separately broke `hidden_by_default_count`'s own real fix
        # (2026-08-23, per Gal: distinguishing "a real 0 results" from "a
        # fully-hidden page") for `severity:N/A OR severity:unknown`-style
        # queries, since those rows never reached that counting logic at
        # all once excluded upstream. The below-cap filtered branch, the
        # free-text/window-function branch, and `_union_severity_search()`
        # are therefore deliberately left untouched by this fix -- same
        # "don't touch what isn't being fixed" discipline US-72 itself
        # used for `_bounded_count()`/`_bounded_rows()`. `records_for_
        # detection()`/`timestamps_for_volume()` (below, in this same
        # file) are a different, simpler case -- no `tags` parameter
        # exists there for a caller to conflict with, so those stay
        # unconditional. Full writeup: claude/us-77-explorer-latest-view-
        # timestamp-fallback-flooding-notes.md.
        ensure_timestamp_fallback_index(self.store.connection)
        # US-81 (2026-09-02): see exclude_own_log's own comment just below,
        # and ensure_own_log_index()'s own docstring for the full root-
        # cause/fix writeup (LogScan's own operational log permanently
        # winning the "latest" ranking while the app is running).
        ensure_own_log_index(self.store.connection)
        # 2026-09-02 -- new self-heal call, added alongside the two above
        # after a fresh live incident: Gal's own logscan.log + a live
        # py-spy dump (both sent together, right after v4.9.124 shipped)
        # showed `search: 5/2157570 matches in 4.488s` -- 4-5 SECONDS for
        # a query matching only 5-21 real rows (`severity:unknown or
        # severity:n/a or severity:trace or severity:error or
        # severity:debug`), which should be near-instant. Root cause:
        # `ensure_reference_file_index()` (the 2026-08-24 fix that makes
        # `severity:n/a` an indexed `lr.is_reference_file = 1` comparison
        # instead of an un-indexable `EXISTS(json_each(tags)...)` scan) was
        # -- deliberately, per its own docstring -- only ever called from
        # two BACKGROUND workers (`startup_detection_worker.py`,
        # `dashboard_rebuild_worker.py`), never from `_search()` itself,
        # unlike `ensure_timestamp_fallback_index()`/`ensure_own_log_
        # index()` just above, which both self-heal right here. That's a
        # real gap: any UNION-rewrite query touching `severity:n/a` --
        # `_union_severity_search()` (2026-08-29) AND this file's own new
        # `_union_severity_text_search()` (2026-09-02) alike, since both
        # compile N/A the same way -- silently falls back to a full `SCAN
        # lr` over the WHOLE table for that one branch whenever a search
        # runs before either background worker has gotten around to
        # building the index. Confirmed directly: the exact same UNION
        # COUNT query against the exact same database took ~1.02s with no
        # index vs. ~0.47s once `ensure_reference_file_index()` had run --
        # and at Gal's real, much larger, continuously-growing table size,
        # under his real heavy-import load (where those background workers
        # can easily be busy/queued behind the import itself), this gap is
        # very likely the dominant cost behind the 4-11s spikes still
        # showing up even after v4.9.124's own fix.
        #
        # Fixed the same way the other two are already fixed here: call
        # the exact same lazy, self-healing function `_search()` already
        # trusts for `is_timestamp_fallback`/`is_own_log` -- cheap (a
        # single `sqlite_master` metadata check) on every call after the
        # first real build, and safe to call from here specifically
        # because `_search()` always runs on a background search-worker
        # thread (see `search_worker.py`), never `MainWindow.__init__`'s
        # synchronous startup connection -- the ONE context `ensure_
        # reference_file_index()`'s own docstring actually warns against.
        ensure_reference_file_index(self.store.connection)
        exclude_fallback = not tags
        # US-81: unlike exclude_fallback (disabled by ANY tag being
        # checked, deliberately -- see that variable's own comment above
        # for the real co-occurrence bug that caused), own_log has no
        # equivalent risk: it's independently detected purely from a
        # row's source path (see normalizer.py's _is_own_log_source()),
        # never co-occurs with an unrelated tag selection the way
        # timestamp_fallback almost always does with blank_line/
        # no_native_severity. So this checks precisely for "own_log"
        # rather than "any tag at all" -- checking, say, "Multi-line
        # entry" to look at multiline records shouldn't also silently
        # un-hide logscan.log's own noise.
        #
        # Also disabled outright whenever `sources` is set at all --
        # same reasoning `_per_source_bounded_search()`'s own docstring
        # gives for never applying this exclusion itself: a Source
        # filter is an explicit ask for exactly those sources (including
        # logscan.log, if Gal deliberately checked it), and own_log
        # flooding is only a "ranked across every source at once"
        # problem in the first place -- once Explorer is scoped to a
        # specific closed set of sources, there's no ambiguity left for
        # this exclusion to resolve.
        exclude_own_log = not (tags and "own_log" in tags) and not sources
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

        # 2026-08-29 -- see this method's own comment further down, right
        # before `needs_union_rewrite` is used, for the full incident this
        # detects. Computed here (right after `clauses` is finished) since
        # it needs to inspect the LAST clause (the parsed query_text AST,
        # if any) before it gets folded into the rest.
        query_ast = clauses[-1] if (query_text and query_text.strip()) else None
        severity_or_values = _severity_or_chain_values(query_ast) if query_ast is not None else None
        needs_union_rewrite = (
            severity_or_values is not None
            and any(v.strip().upper() == "N/A" for v in severity_or_values)
            and not severities
            and not sources
        )

        # 2026-09-02 -- NEW slow-search incident, AC per Gal (fix confirmed
        # "Yes, fix it now (Recommended)"): a query mixing severity
        # checkboxes' OR-chain shape with a free-text OR term, e.g.
        # `severity:unknown or severity:n/a or severity:error or
        # severity:fatal or "critical"`, confirmed via a real logscan.log
        # (`search: 2000/N matches in Xs` at 24.464s/17.963s/30.639s/
        # 56.672s, as the table's true_total grew from ~1.06M to ~1.49M
        # real rows) AND a live py-spy dump catching `Thread 23632 (active)`
        # sitting exactly inside `_search` at the free-text/window-function
        # branch further down (`COUNT(*) OVER()` combining a non-index-
        # eligible severity OR with an FTS5 MATCH in one query).
        #
        # `_severity_or_chain_values()` returns None the instant its walk
        # hits a `Text` leaf (by its own documented design), so this shape
        # never qualified for `needs_union_rewrite` just above -- and it
        # also fails `_ast_contains_text(ast) == False`, the gate for the
        # cheap two-query "BROAD-FILTER FIX" further down, since it DOES
        # contain a Text leaf. So it fell all the way through to the single
        # most expensive path available: the free-text/window-function
        # branch -- the exact `SCAN lr`-class cost `needs_union_rewrite`'s
        # own 2026-08-29 comment already root-caused, just reached via a
        # query shape that fix didn't cover.
        #
        # `_severity_or_text_chain()` recognizes this broader shape
        # (severity leaves AND text leaves, any mix, still exclusively
        # OR'd together) and `_union_severity_text_search()` generalizes
        # `_union_severity_search()`'s own UNION-per-branch rewrite to add
        # one UNION branch per free-text term too, alongside one per
        # severity value -- forcing an index-driven (severity B-tree) or
        # FTS5-index-driven (text) plan for every branch instead of
        # leaving SQLite's planner to weigh a combined OR spanning three
        # different indexing mechanisms (severity, is_reference_file,
        # FTS5) in one WHERE clause.
        #
        # Requires AT LEAST ONE of each (severity AND text) -- a pure
        # severity-only chain keeps using the existing, already-verified
        # `needs_union_rewrite` path above (checked first, so this can
        # never intercept it), and a pure multi-text OR-chain (no severity
        # at all) is left completely untouched: it isn't the evidenced
        # shape here, and `_ast_contains_text`'s existing narrow-match
        # handling was never shown to be slow for that case. Same "don't
        # touch what isn't being fixed" discipline every other narrow fix
        # in this file follows.
        severity_or_text = _severity_or_text_chain(query_ast) if query_ast is not None else None
        needs_mixed_union_rewrite = (
            not needs_union_rewrite
            and severity_or_text is not None
            and len(severity_or_text[0]) >= 1
            and len(severity_or_text[1]) >= 1
            and not severities
            # 2026-09-07 -- `and not sources` REMOVED (real bug per Gal's
            # own logscan.log: "UI getting stuck while import running").
            # Gal's real Explorer state had 17 sources checked in the
            # Source picker PLUS his usual mixed severity+text query
            # (`severity:unknown or severity:n/a or ... or "critical" or
            # ...`) -- confirmed via the log's own `search: 2000/591805
            # matches in 44.183s`/`43.789s` lines (sources=[...17 values])
            # taking 44-88s each, right as `Dashboard: rebuilt in 22.179s`
            # and heavy concurrent `add_records` chunks were also running.
            # Traced directly in this file: `clauses` already puts the
            # Source-picker filter in its OWN clause, compiled via
            # `_or_field("source", sources)` (a single flat `source IN
            # (...)`, indexed, since the v4.9.142 `FieldIn` fix) --
            # `query_ast` (used just above to compute `severity_or_text`)
            # is only ever `clauses[-1]`, so the source clause was NEVER
            # part of what `_severity_or_text_chain()` inspects either way.
            # With `sources` blocking this rewrite, that combination fell
            # all the way through to the `else` branch's free-text
            # `COUNT(*) OVER()` window-function query (see that branch's
            # own comment) -- the single most expensive path in this file,
            # forcing SQLite to materialize and sort the ENTIRE matched set
            # (591,805 rows here) before `LIMIT` could trim it, exactly the
            # `SCAN`-class cost this file's other rewrites already exist to
            # avoid, just reached via a shape neither one was guarding yet.
            #
            # Safe to remove: `_union_severity_text_search()` (below) was
            # already built to AND an arbitrary `rest_clauses` list into
            # every UNION branch (that's exactly how since/until reach it
            # today) -- `rest_clauses = clauses[:-1]` already contains the
            # Source clause whenever `sources` is set (it's appended to
            # `clauses` BEFORE the query_text clause, see the top of this
            # method), so no new plumbing is needed: every severity branch
            # and every free-text branch simply gets `AND source IN (...)`
            # added on top, same as it already gets `AND` with since/until.
            # `exclude_own_log` (passed through unchanged) is also already
            # correct here -- `_search()`'s own `exclude_own_log` variable
            # is already computed as `... and not sources`, i.e. it's
            # already False whenever `sources` is set, before this rewrite
            # even runs, matching this method's own documented reasoning
            # for why a Source-filtered query should never get the
            # own_log exclusion.
            #
            # Deliberately NOT also removing `and not severities` here:
            # that's a different, unevidenced combination (a checked
            # Severity checkbox AND a typed severity+text query at the
            # same time) -- same "only fix the evidenced shape" discipline
            # every other narrow rewrite in this file follows.
        )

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
            # results comes from a plain `ORDER BY ... LIMIT ?` with NO
            # window function at all, which SQLite CAN satisfy by walking
            # a plain index in index order and stopping after `limit`
            # rows -- fast regardless of table size, the exact same reason
            # every FILTERED search was already fast even before this fix.
            # Two cheap, size-independent queries beat one query whose
            # cost scales with total table size.
            #
            # US-72 (2026-08-31, AC per Gal): this used to sort by
            # `ingested_at` (when LogScan imported the row) rather than
            # `timestamp` (the log's own event time). For a live,
            # single-system tail those two track each other closely, but
            # confirmed against Gal's own real logscan.log + two real
            # screenshots taken minutes apart: while bulk-importing dozens
            # of old historical HDFS sample files at once, "latest 2000"
            # kept jumping between whichever file happened to be
            # mid-import at that instant (Dec 2015 content in one
            # screenshot, Oct 2016 in the next), regardless of the actual
            # event time shown in the UI's own "Timestamp" column --
            # confusing and, per Gal, not what "latest" should mean. Now
            # sorts by `timestamp` instead, walking `idx_log_records_
            # timestamp` (lazily built -- see `ensure_timestamp_index()`
            # call at the top of this method) the same way this branch
            # already walked `idx_log_records_ingested_at` -- confirmed via
            # a 2M-row synthetic benchmark that this is exactly as fast
            # (~11ms either way, both a plain reverse index scan). Matches
            # `time_bounds()`'s own already-established principle just
            # above in this file: "the histogram is about when things
            # happened in the logs, not when LogScan happened to read
            # them" -- this makes Log Explorer's actual result ordering
            # consistent with that, not just the histogram bucketing.
            # US-81 (2026-09-02): exclude_own_log is combined with
            # exclude_fallback here the same way US-77 added is_timestamp_
            # fallback -- both are real, indexed boolean columns, so ANDing
            # them costs nothing extra (still a plain reverse index-order
            # scan, just skipping rows where either flag is set) and both
            # need the SAME "exclude at the SQL level, not after fetching
            # the page" treatment: a post-fetch filter would still fetch
            # the top `limit` rows by timestamp first, which is exactly
            # the already-flooded page this fix exists to avoid.
            exclusions = []
            if exclude_fallback:
                exclusions.append("is_timestamp_fallback = 0")
            if exclude_own_log:
                exclusions.append("is_own_log = 0")
            if exclusions:
                # US-77 (2026-09-02): see exclude_fallback's own comment
                # above. true_total is recomputed via a real, cheap,
                # indexed COUNT (idx_log_records_is_timestamp_fallback /
                # idx_log_records_is_own_log) rather than left as
                # store.count()'s unfiltered total -- unlike the
                # tags-filter "at least N" approximation used elsewhere in
                # this file, neither fallback rows nor own_log rows are
                # rare (an entire unsupported-format import can be 100%
                # fallback-tagged, exactly Gal's real US-77 report; and
                # own_log rows dominate the timestamp column by
                # construction for as long as the app keeps running), so
                # leaving true_total unfiltered here would overstate by
                # exactly the amount this fix is meant to stop hiding --
                # not the small, honest rounding that precedent tolerates.
                where_clause = " AND ".join(exclusions)
                true_total = self.store.connection.execute(
                    f"SELECT COUNT(*) FROM log_records WHERE {where_clause}"
                ).fetchone()[0]
                sql = f"SELECT * FROM log_records WHERE {where_clause} ORDER BY timestamp DESC LIMIT ?"
            else:
                true_total = self.store.count()
                sql = "SELECT * FROM log_records ORDER BY timestamp DESC LIMIT ?"
            rows = self.store.connection.execute(sql, (limit,)).fetchall()
            records = [row_to_dict(r) for r in rows]
        elif needs_union_rewrite:
            # UNION REWRITE (2026-08-29, real live incident: Gal's own
            # logscan.log showed `severity:unknown or severity:n/a or
            # severity:warn or severity:error`, combined with a ~35-second
            # explicit time range, taking 995.461s and then 680.719s --
            # full app freezes, screenshotted as `LogScan v4.9.93 (Not
            # Responding)`. Root-caused against a real 5,000,000-row
            # benchmark built with this app's own schema/indexes:
            # `severity:n/a` compiles to `lr.is_reference_file = 1` (a
            # DIFFERENT column -- see `_vendored_query/compiler.py`'s own
            # v4.9.73 comment), so this OR-chain spans two different
            # columns; ANDed with a since/until range, `EXPLAIN QUERY
            # PLAN` showed SQLite's query planner sometimes choosing a
            # full `SCAN lr` for that shape instead of the efficient
            # `MULTI-INDEX OR` plan the same query gets on a smaller/
            # differently-shaped table -- a cost-based judgment call, not
            # a guarantee, so lowering `_TOTAL_MATCHES_SCAN_CAP` (the
            # first idea considered) would NOT have fixed this: the cost
            # was in the WHERE clause's own plan, not in any cap. Full
            # writeup: claude/us58-search-freeze-root-cause-research.md.
            #
            # `_union_severity_search()` rewrites the OR-chain as one
            # independently-indexed UNION branch per severity value,
            # FORCING an index-driven plan every time instead of hoping
            # the optimizer picks it -- verified directly (same ~0.2s as
            # the best case, correctness-checked against a known true
            # count). Deliberately narrow (see `_severity_or_chain_values()`
            # and `needs_union_rewrite` above): only takes over for
            # EXACTLY this shape -- a query_text-typed severity-only
            # OR-chain that mixes N/A with a real value, with no severity/
            # source checkboxes also applied. Everything else (a single
            # severity, a chain without N/A, free text, checkbox
            # filtering) falls through to the unchanged code below.
            #
            # Backstopped by `_with_search_time_limit` (this method's own
            # decorator) either way: even if some OTHER query shape this
            # doesn't recognize turns out to have the same risk, it now
            # fails loudly within a bounded time instead of freezing.
            rest_clauses = clauses[:-1]  # only since/until can precede the query_text clause here (severities/sources both falsy)
            # US-77 (2026-09-02): deliberately NOT passing exclude_fallback
            # here -- see that variable's own comment (top of this method)
            # for why _union_severity_search() is left untouched by this
            # fix (its severity:N/A path directly interacts with
            # hidden_by_default_count's own 2026-08-23 fix).
            # 2026-09-02 (own_log fix, real bug per Gal's own screenshot):
            # exclude_own_log IS passed here -- unlike is_timestamp_
            # fallback, own_log has no hidden_by_default_count interaction
            # (see exclude_own_log's own comment above), so this UNION
            # rewrite must not have been left out of it. See _union_
            # severity_search()'s own docstring for the full incident.
            true_total, records = self._union_severity_search(
                severity_or_values, rest_clauses, limit, exclude_own_log=exclude_own_log
            )
        elif needs_mixed_union_rewrite:
            # MIXED UNION REWRITE (2026-09-02) -- see `needs_mixed_union_
            # rewrite`'s own comment above (right after `needs_union_
            # rewrite`) for the full incident and evidence. Generalizes the
            # UNION REWRITE immediately above (severity-only) to also cover
            # free-text OR terms mixed in with the severity values -- the
            # shape that rewrite's own `_severity_or_chain_values()` guard
            # deliberately does not recognize.
            rest_clauses = clauses[:-1]  # only since/until can precede the query_text clause here (severities/sources both falsy)
            # 2026-09-02 (own_log fix): same as the UNION REWRITE branch
            # just above -- exclude_own_log must reach this method too.
            true_total, records = self._union_severity_text_search(
                severity_or_text[0], severity_or_text[1], rest_clauses, limit, exclude_own_log=exclude_own_log
            )
        else:
            ast = clauses[0]
            for clause in clauses[1:]:
                ast = And(ast, clause)
            where_sql, params = compile_ast(ast)
            # US-77 (2026-09-02): deliberately NOT applying the
            # is_timestamp_fallback exclusion to either exact-order branch
            # below (below-cap field-only, and free-text/window-function)
            # -- see exclude_fallback's own comment above (top of this
            # method) for why: these branches interact with `tags`'
            # hidden_by_default_count honesty mechanism and severity:N/A
            # in ways a narrower, no-filter-only fix avoids breaking.
            #
            # US-81 (2026-09-02): is_own_log's exclusion does NOT share
            # that risk, so unlike is_timestamp_fallback it IS applied
            # here, covering every sub-branch below that reuses this same
            # `where_sql` (`_bounded_count()`/`_bounded_rows()`, the
            # below-cap branch, and the free-text/window-function branch)
            # -- own_log is excluded via this dedicated indexed column,
            # never through the `tags` client-side post-fetch mechanism
            # is_timestamp_fallback's comment above is warning about, so
            # there's no hidden_by_default_count/severity:N/A interaction
            # to break. Real evidence this matters here specifically, not
            # just in the true no-filter branch above: Gal's own real
            # `logscan.log` showed a "Last 1 hour"/"Last 24 hours" time-
            # range preset (since/until set, no severities/sources) is
            # exactly the shape that reaches THIS branch, not the
            # no-filter one -- and while the app is actively running,
            # logscan.log's own rows are always within any recent time
            # window by construction, so without this exclusion a time-
            # range preset would show mostly/only its own diagnostic
            # noise instead of real content, same flooding shape as the
            # no-filter view had before this fix. Confirmed the Source-
            # filtered path (`_per_source_bounded_search()`, which builds
            # its own separate WHERE clause rather than reusing this one)
            # gets the identical exclusion below, at its own call site.
            if exclude_own_log:
                where_sql = f"({where_sql}) AND is_own_log = 0"

            # BROAD-FILTER FIX (2026-08-24, Gal: "still looking slow" -- his
            # real logscan.log showed `search: 603/617 matches in 13.914s`
            # and `_run_search: ... took 25.696s`/`28.206s`, all for his own
            # default-view query, `severity:n/a or severity:unknown`).
            # Investigated directly against a synthetic 1.5M-row database
            # shaped like his real one (conn.log rows dominating, correctly
            # recognized as format=zeek_conn_data_row, severity=UNKNOWN --
            # i.e. exactly what this query matches): `EXPLAIN QUERY PLAN`
            # on the COUNT(*) OVER() query below showed `SCAN lr` (a full
            # table scan -- severity:N/A's `EXISTS(...json_each(tags)...)`
            # half of the OR isn't index-eligible, so SQLite can't use
            # idx_log_records_severity for the OR at all) PLUS
            # `USE TEMP B-TREE FOR ORDER BY` -- and timed at 7.1s against
            # 1.5M rows (1.35M of them matching), growing worse as the real
            # table keeps growing during Gal's live multi-hour ingest.
            #
            # Root cause, more precisely: COUNT(*) OVER() (v4.9.3's own
            # fix, chosen specifically to avoid evaluating an expensive
            # FTS5 MATCH clause twice) forces SQLite to fully materialize
            # and sort the ENTIRE matched set before ORDER BY/LIMIT can
            # trim it down to `limit` rows -- fine for a NARROW match (the
            # scenario v4.9.3 was built and measured against), pathological
            # for a BROAD one. Confirmed directly: splitting the exact same
            # query back into two independent queries -- a cheap
            # `SELECT COUNT(*) ...` (0.085s, satisfied entirely by
            # `idx_log_records_severity` as a covering index, no table scan
            # needed) plus a plain `SELECT * ... ORDER BY ... LIMIT` with NO
            # window function (0.553s) -- totalled 0.638s against the exact
            # same 1.5M-row/1.35M-match database: roughly 9x faster than the
            # single COUNT(*) OVER() query's 5.811s for that same broad
            # match (severity:unknown alone; the full N/A-OR'd query was
            # 7.141s), with an IDENTICAL true_total in every case tested.
            #
            # This can't safely apply to every query, though -- reverting
            # to two independent queries for a FREE-TEXT query would
            # reintroduce the exact double-FTS5-MATCH-evaluation cost
            # v4.9.3 was written to eliminate (see that fix's own comment
            # above). So: only take the cheap two-query path when the AST
            # contains no Text (free-text) node anywhere -- i.e. every
            # clause is a plain Field/FieldIn column comparison, which is
            # exactly the shape (severity/source/format/logger/since/until,
            # ANDed/ORed/NOTed together, no free text) that both this bug
            # report and the "NO-FILTER FIX" precedent above share, and the
            # exact case a WHERE clause's evaluation cost is cheap enough
            # that running it independently for COUNT and for the LIMIT'd
            # SELECT is a clear win rather than a doubled cost.
            if not _ast_contains_text(ast):
                true_total = self._bounded_count(where_sql, params)
                if true_total >= _TOTAL_MATCHES_SCAN_CAP:
                    # US-80 (2026-09-02): when a Source filter is active,
                    # do NOT fall through to `_bounded_rows()`'s global-
                    # rowid-window approximation below -- confirmed
                    # directly against Gal's own real logscan.log that it
                    # silently returns 0 rows for a real, matching,
                    # already-imported source once enough OTHER rows have
                    # been inserted afterward to push that source's own
                    # rows entirely outside the recent-rowid window (see
                    # `_per_source_bounded_search()`'s own docstring for
                    # the full root-cause writeup and the synthetic-
                    # benchmark verification). A Source filter is always a
                    # small, closed set of exact values (Explorer's Source
                    # picker is checkboxes, never free text), so a cheap,
                    # genuinely-indexed per-source fetch is both correct
                    # and fast -- unlike the general case just below,
                    # which can be an arbitrary severity/since/until
                    # combination `_bounded_rows()`'s `NOT INDEXED` trick
                    # still needs to protect.
                    if sources:
                        ensure_source_timestamp_index(self.store.connection)
                        rest_clauses: List[Any] = []
                        if severities:
                            rest_clauses.append(_or_field("severity", severities))
                        if since:
                            rest_clauses.append(Field("since", since))
                        if until:
                            rest_clauses.append(Field("until", until))
                        records = self._per_source_bounded_search(sources, rest_clauses, limit)
                    else:
                        # 2026-08-26 -- true_total is CAPPED, i.e. this is
                        # exactly the broad-query shape _ROW_FETCH_SCAN_CAP's
                        # own comment documents: the plain sorted fetch below
                        # would pay the same blocking-sort cost the COUNT
                        # fix above was built to route around. Use the
                        # bounded, approximate-recency fetch instead -- see
                        # _bounded_rows()'s own comment for the full
                        # writeup, including the live py-spy evidence.
                        records = self._bounded_rows(where_sql, params, limit)
                else:
                    # Below the cap: the true match count is small enough
                    # that the sort this same query would pay for is
                    # already cheap (see the v4.9.68 "BROAD-FILTER FIX"
                    # benchmark above) -- keep the exact, guaranteed
                    # most-recent-first ordering. US-72 (2026-08-31): now
                    # sorts by `timestamp` (event time), not `ingested_at`
                    # (import time) -- see the no-filter branch's own
                    # US-72 comment above for the full evidence/reasoning;
                    # this is the same fix applied to the filtered case.
                    sql = f"SELECT * FROM log_records lr WHERE {where_sql} ORDER BY lr.timestamp DESC LIMIT ?"
                    rows = self.store.connection.execute(sql, params + [limit]).fetchall()
                    records = [row_to_dict(r) for r in rows]
            else:
                # US-72 (2026-08-31): free-text (FTS5) queries get the same
                # `timestamp`-based ordering fix -- see the no-filter
                # branch's own comment above for the full evidence. This
                # path's own pre-existing cost profile (a window function
                # over the WHERE-matched set, unrelated to which indexed
                # column it sorts by) is unchanged either way.
                sql = (
                    f"SELECT *, COUNT(*) OVER() AS _total_matches FROM log_records lr WHERE {where_sql} "
                    "ORDER BY lr.timestamp DESC LIMIT ?"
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

        if tags and set(tags) >= set(KNOWN_TAGS):
            # v4.9.61 (real bug per Gal, correcting US-55's first fix):
            # every known tag checked at once means "no tag filter at
            # all" -- records pass through completely untouched, exactly
            # like severities/sources' own "every box checked == no
            # filter" convention, INCLUDING rows normally hidden by
            # default (_HIDDEN_BY_DEFAULT_TAGS, the `else` branch below).
            # US-55's first pass instead made this mean "show only tagged
            # rows" -- logically defensible (a record can carry zero
            # tags, unlike severity/source) but wrong in practice: Gal
            # checked every Severity/Source/Tag box at once (reads as
            # "clear all my filters") and got a real "0 matching
            # records," because nothing in his database at that point
            # happened to carry any of the 7 known tags. `records` is
            # left exactly as the SQL step above produced it -- no
            # tag-based filtering of any kind runs in this branch.
            total_matches = true_total
            hidden_by_default_count = 0
        elif tags:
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
            # semantics as severities/sources' OR-groups. Only reached
            # when SOME but not every known tag is checked -- see the
            # branch above for "every tag checked".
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

    def _union_severity_search(
        self, severity_values: List[str], rest_clauses: List[Any], limit: int, exclude_own_log: bool = False
    ) -> Tuple[int, List[Dict[str, Any]]]:
        """UNION-of-branches rewrite for a severity-OR-chain that mixes
        "N/A" with real severity values (typed as query_text, e.g.
        `severity:unknown or severity:n/a or severity:warn or
        severity:error`) -- see `_search()`'s own 2026-08-29 comment, and
        `claude/us58-search-freeze-root-cause-research.md` in the project
        docs, for the full incident and verification this responds to.

        Root problem this avoids: that OR-chain spans TWO different
        columns once N/A is involved (`severity:n/a` compiles to
        `lr.is_reference_file = 1`, a different column -- see
        `_vendored_query/compiler.py`'s own v4.9.73 comment), and ANDing
        it with a since/until range gave SQLite's query planner a REAL
        CHOICE between an efficient `MULTI-INDEX OR` plan and a full
        `SCAN lr` -- confirmed directly, against a real 5,000,000-row
        benchmark built with this app's own schema/indexes, to sometimes
        pick the slow one depending on the table's real size/statistics
        (not reproducible as a fixed rule). One UNION branch per severity
        value, each independently filtered by `rest_clauses` (the
        since/until `Field` nodes, if any -- `severities`/`sources`
        checkbox filters are deliberately excluded from ever reaching
        this method, see `_search()`'s own `needs_union_rewrite` guard),
        FORCES an index-driven plan for every branch instead of leaving
        it to the optimizer's judgment call -- verified directly against
        the same benchmark: `EXPLAIN QUERY PLAN` shows one index search
        per branch, always, and the result matches a known true count
        exactly (160,095 == 160,095 in that verification run).

        Plain `UNION` (not `UNION ALL`) is deliberate: a row could in
        principle satisfy more than one branch (e.g. a reference_file row
        whose severity also happens to be one of the other listed
        values), and `UNION` de-duplicates by rowid automatically -- no
        extra code needed here to avoid double-counting or double-
        returning such a row.

        Returns `(true_total, records)` in the exact same shape
        `_search()`'s other branches produce, so every branch beyond this
        one (tag filtering, hidden-by-default filtering) keeps working
        completely unchanged regardless of which branch actually ran.

        2026-08-29 (same day, later -- AC per Gal, live: three fresh
        `logscan.log` uploads all showing `_run_search: full filter->
        search->render cycle took` ~90s, repeatedly, each one paired with
        an `add_records: WAL checkpoint after large insert finished in`
        70-90s right alongside it -- plus a live `py-spy dump` catching
        `Thread 20988 (active)` sitting inside `_union_severity_search`
        itself, at `search_service.py:1863`, the exact line this comment
        used to sit above). This method's own ROW-FETCH step (below,
        `fetch_sql`) never got the same `_ROW_FETCH_SCAN_CAP`/
        `_bounded_rows()` treatment `_search()`'s OTHER broad-query branch
        already has (`_TOTAL_MATCHES_SCAN_CAP`'s own 2026-08-26 comment
        above) -- this method didn't exist yet when that fix was built,
        so nothing wired it up here. `NOT INDEXED` was chosen for that
        fix specifically because it bypasses SQLite's query-PLANNER
        entirely (no index is used at all, so there's no plan for the
        planner to choose badly) -- which means it works here too,
        despite this method's own severity/is_reference_file column-
        spanning shape: the whole reason this UNION rewrite exists (a
        planner CHOICE between an efficient plan and a bad one) simply
        doesn't apply once indexes are off the table altogether for the
        bounded fetch. So: once `true_total` (from the UNION's own
        already-fast, already-indexed COUNT below -- untouched, still
        exact, no change needed there) meets or exceeds
        `_TOTAL_MATCHES_SCAN_CAP`, route the FETCH through the exact same
        `_bounded_rows()` this file's other broad branch already uses,
        against a plain OR'd `where_sql` rebuilt from `severity_values`/
        `rest_clauses` (only ever compiled in this one, now-broad case --
        the common, narrow case below is completely unaffected). Same
        honestly-disclosed "most recent among the most recent
        `_ROW_FETCH_SCAN_CAP` rows scanned, not a mathematically-
        guaranteed true most-recent N" trade-off as `_bounded_rows()`'s
        own docstring already describes -- not a new kind of imprecision,
        the identical one already accepted and shipped for the general
        case.

        2026-09-02 (`exclude_own_log` parameter, real bug fix): this
        method used to unconditionally skip `is_own_log` exclusion
        entirely, lumped together with `is_timestamp_fallback` in an
        earlier version of this docstring under the same "left untouched"
        reasoning -- but that reasoning (the `hidden_by_default_count`/
        severity:N/A interaction, see `_search()`'s own `exclude_fallback`
        comment) only ever applied to `is_timestamp_fallback`, never to
        `is_own_log` -- US-81's own `exclude_own_log` was deliberately
        built WITHOUT that co-occurrence risk (own_log is detected purely
        from a row's source path, never from a content-shape tag that
        might co-occur with an unrelated selection). The result: ANY
        query reaching this method (a severity-OR-chain typed as
        query_text, mixing N/A with real values) NEVER excluded LogScan's
        own operational log rows, even with the "LogScan's own log"
        Tag checkbox left unchecked -- confirmed directly against Gal's
        own real screenshot (his exact query, `severity:unknown or
        severity:n/a or severity:error or severity:fatal or "critical" or
        severity:warn`, showing 18 straight `logscan.log` rows at the top
        of the results with that checkbox unchecked) and reproduced with a
        minimal test. Fixed by ANDing `is_own_log = 0` into every UNION
        branch (and into the broad-case rebuilt AST's WHERE clause) when
        the caller passes `exclude_own_log=True` -- `is_timestamp_
        fallback` is deliberately left exactly as it was, since ITS
        omission here was correct all along.

        2026-09-03 (US-83, correction to the 2026-08-29 paragraph above):
        that paragraph's claim that this method's own UNION-based COUNT
        was "already-fast, already-indexed... no change needed there" is
        NO LONGER TRUE and has been fixed -- see the code's own 2026-09-03
        comment below for the full root-cause writeup and real evidence
        (a real logscan.log showing the identical query/match-count taking
        55.628s vs. 2.972s three seconds apart, purely from concurrent
        WAL-checkpoint contention widened by how long this COUNT kept the
        read transaction open). The COUNT is now computed via
        `_bounded_count()` against a plain OR'd WHERE clause, BEFORE the
        UNION is ever built -- the UNION itself is now only constructed in
        the narrow (below-cap) case. One real, disclosed side effect: once
        broad, `true_total` is now the same honest "at least N" capped
        floor every other broad-query branch in this file already returns,
        not an exact deduplicated count -- see that comment for why this
        is safe (a plain OR clause never double-counts a row matching more
        than one branch, so nothing about the cap's correctness depends on
        `UNION`'s own dedup)."""
        if rest_clauses:
            rest_ast = rest_clauses[0]
            for clause in rest_clauses[1:]:
                rest_ast = And(rest_ast, clause)
            rest_where_sql, rest_params = compile_ast(rest_ast)
        else:
            rest_ast = None
            rest_where_sql, rest_params = None, []
        own_log_sql = " AND is_own_log = 0" if exclude_own_log else ""

        # 2026-09-03 (US-83, AC per Gal, real evidence): the COUNT below
        # used to run an unbounded `SELECT COUNT(*) FROM (union_sql)` --
        # this method's own 2026-08-29 comment above claimed that COUNT was
        # "already-fast, already-indexed... no change needed there", but
        # that claim was only ever verified against a small benchmark
        # where the whole match set was tiny. A real logscan.log from
        # Gal's v4.9.127 run showed the SAME query, matching the SAME
        # 344,125 rows, taking 55.628s at one moment and 2.972s three
        # seconds later -- the only difference being a concurrent import's
        # WAL checkpoint contention at that instant. Root cause: `UNION`
        # (not `UNION ALL`) requires SQLite to materialize a full
        # duplicate-removal structure over the ENTIRE matched set before
        # it can return a count -- a `LIMIT` after the fact (as
        # `_bounded_count()` uses elsewhere) can't make that early-exit,
        # since correctness of the dedup requires seeing every candidate
        # row first. That cost scales with true_total (hundreds of
        # thousands to millions of rows for Gal's real broad queries), and
        # every second spent evaluating it is a second this connection's
        # read transaction stays open, directly widening the exact
        # checkpoint-contention window this file's own `_ADD_RECORDS_
        # WRITE_LOCK` comment (2026-08-25) already documents. Verified
        # directly (bench_union_count_cap.py-style benchmark, 600K
        # synthetic rows, ~417K broad match): the unbounded UNION count
        # took 0.327s in this fast sandbox vs. 0.027s for the fix below --
        # a 12x difference even here, and the gap only widens on Gal's
        # real, slower disk under real concurrent-write contention.
        #
        # Fix: build the same plain OR'd (not UNION'd) WHERE clause the
        # broad branch below already needs, and run it through
        # `_bounded_count()` (this file's own already-proven-fast, already
        # -capped COUNT helper -- see that method's own docstring) FIRST,
        # before ever touching the UNION at all. A plain OR'd WHERE with
        # no ORDER BY lets SQLite stop the instant it finds
        # `_TOTAL_MATCHES_SCAN_CAP` matching rows, regardless of which
        # index/OR plan it picks -- exactly `_bounded_count()`'s own
        # established precedent, just applied here for the first time.
        # Correctness: a plain OR clause evaluates per-row, so a row that
        # happens to satisfy more than one severity branch is still only
        # counted once -- no dedup step is needed the way `UNION` needed
        # one, so nothing about `_bounded_count()`'s cap-early-exit
        # semantics is lost by skipping the UNION here.
        #
        # When the true count is at or above the cap (the broad case),
        # `_bounded_count()`'s return value IS the honest "at least N"
        # floor already used everywhere else a broad query is capped in
        # this file (see `_TOTAL_MATCHES_SCAN_CAP`'s own docstring) --
        # this is a real, disclosed change from this method's PRIOR
        # behavior of returning an exact deduplicated count even once
        # broad (see this method's superseded 2026-08-29 comment above);
        # it trades a small amount of display precision (an exact
        # 344,125 becomes "at least 50,000") for consistency with every
        # other broad-query branch in this file, and for no longer paying
        # an avoidable, uncapped cost on every single broad search. When
        # the true count is below the cap, `_bounded_count()`'s LIMIT
        # never triggers, so its return value is the exact true count --
        # identical to what the old UNION-based COUNT would have returned,
        # just without ever building or running the UNION to get there.
        severity_ast = Field("severity", severity_values[0])
        for value in severity_values[1:]:
            severity_ast = Or(severity_ast, Field("severity", value))
        combined_ast = And(severity_ast, rest_ast) if rest_ast is not None else severity_ast
        combined_where_sql, combined_params = compile_ast(combined_ast)
        if exclude_own_log:
            combined_where_sql = f"({combined_where_sql}) AND is_own_log = 0"

        true_total = self._bounded_count(combined_where_sql, combined_params)

        if true_total >= _TOTAL_MATCHES_SCAN_CAP:
            # Broad case -- hand the SAME combined_where_sql/combined_params
            # just used for the count straight to `_bounded_rows()` (the
            # general broad-query branch's own bounded fetch) -- `NOT
            # INDEXED` there makes this UNION rewrite's own reason for
            # existing (a planner index-choice risk) moot for this bounded
            # path, exactly as it already was before this fix, just without
            # ever building `union_sql` at all in this branch now.
            records = self._bounded_rows(combined_where_sql, combined_params, limit)
        else:
            # Narrow case: build the per-branch UNION (index-forcing, one
            # real B-tree index search per severity value) ONLY now that
            # it's known to be worth it -- true_total is already the exact
            # count from the cheap check above, so it is reused as-is
            # rather than computed a second time here.
            #
            # US-72 (2026-08-31): same `timestamp`-based ordering fix as
            # _search()'s other exact-order paths -- see the no-filter
            # branch's own comment there for the full evidence.
            # US-77 (2026-09-02): deliberately NOT excluding
            # is_timestamp_fallback rows here -- see _search()'s
            # exclude_fallback comment for why this method is left
            # untouched by that fix (severity:N/A rows and
            # hidden_by_default_count). is_own_log IS now excluded here
            # (2026-09-02 fix, see this method's own docstring) -- baked
            # into each UNION branch below, so the JOIN needs no further
            # change.
            branch_sqls = []
            branch_params: List[Any] = []
            for value in severity_values:
                leaf_sql, leaf_params = _compile_field(Field("severity", value))
                if rest_where_sql:
                    branch_sqls.append(
                        f"SELECT rowid FROM log_records lr WHERE {leaf_sql} AND {rest_where_sql}{own_log_sql}"
                    )
                    branch_params.extend(leaf_params + rest_params)
                else:
                    branch_sqls.append(f"SELECT rowid FROM log_records lr WHERE {leaf_sql}{own_log_sql}")
                    branch_params.extend(leaf_params)
            union_sql = " UNION ".join(branch_sqls)
            fetch_sql = (
                f"SELECT lr.* FROM log_records lr JOIN ({union_sql}) u ON lr.rowid = u.rowid "
                "ORDER BY lr.timestamp DESC LIMIT ?"
            )
            rows = self.store.connection.execute(fetch_sql, branch_params + [limit]).fetchall()
            records = [row_to_dict(r) for r in rows]
        return true_total, records

    def _union_severity_text_search(
        self,
        severity_values: List[str],
        text_values: List[str],
        rest_clauses: List[Any],
        limit: int,
        exclude_own_log: bool = False,
    ) -> Tuple[int, List[Dict[str, Any]]]:
        """UNION-of-branches rewrite generalizing `_union_severity_search()`
        above to also cover free-text OR terms mixed in with severity
        values (e.g. `severity:unknown or severity:n/a or severity:error
        or severity:fatal or "critical"`) -- see `_search()`'s own
        `needs_mixed_union_rewrite` comment for the full incident and
        evidence this responds to (a real logscan.log showing 24-57s
        searches for exactly this shape, plus a live py-spy dump pinpointing
        the old free-text/window-function branch as the exact stuck frame).

        One UNION branch per severity value (via `_compile_field`, exactly
        as `_union_severity_search()` already does) PLUS one UNION branch
        per free-text value (via `compile_ast(Text(value))`, which compiles
        to an FTS5 `MATCH` against `log_records_fts` -- see `_vendored_
        query/compiler.py`'s `_compile_text()`), each ANDed with
        `rest_clauses` (since/until only -- severities/sources checkboxes
        are excluded from ever reaching this method by `_search()`'s own
        `needs_mixed_union_rewrite` guard, same as `_union_severity_
        search()`'s own guard for its severity-only case). Forces an
        index-driven plan (a real B-tree index for each severity branch,
        the FTS5 index itself for each text branch) for every branch,
        instead of leaving SQLite's planner to weigh one combined OR that
        spans three different indexing mechanisms (severity,
        is_reference_file, FTS5) in a single WHERE clause -- the exact
        class of cost this file's other UNION rewrite already root-caused
        (see that method's own 2026-08-29 comment above).

        `UNION` (not `UNION ALL`) for the same reason `_union_severity_
        search()` uses it: a row could in principle satisfy more than one
        branch (e.g. a row whose severity matches one listed value AND
        whose message text matches a listed free-text term), and `UNION`
        de-duplicates by rowid automatically -- no extra code needed here
        to avoid double-counting or double-returning such a row.

        Deliberately NOT excluding `is_timestamp_fallback` rows here, same
        as `_union_severity_search()` itself -- see `_search()`'s
        `exclude_fallback` comment for why: this method's severity:N/A
        path directly interacts with `hidden_by_default_count`'s own
        established honesty mechanism.

        `is_own_log` IS excluded here (when the caller passes
        `exclude_own_log=True`) -- unlike `is_timestamp_fallback`, this
        has no such interaction (see `_union_severity_search()`'s own
        2026-09-02 docstring addendum for the full incident this fixes:
        Gal's real screenshot, right after this method itself shipped,
        showing his exact mixed severity+text query returning 18 straight
        `logscan.log` rows at the top with the "LogScan's own log" Tag
        checkbox left unchecked -- this method inherited the exact same
        gap `_union_severity_search()` had, by copying its docstring's
        "deliberately not excluding" language without re-verifying it
        applied to `is_own_log` too).

        Returns `(true_total, records)` in the exact same shape every
        other `_search()` branch produces, so tag filtering/hidden-by-
        default filtering below keep working unchanged regardless of
        which branch actually ran.

        2026-09-03 (US-83, same fix as `_union_severity_search()`'s own
        2026-09-03 addendum, applied here too): this method's COUNT used
        to run an unbounded `SELECT COUNT(*) FROM (union_sql)` -- real
        evidence from Gal's own logscan.log (v4.9.127 run) showed this
        EXACT method's query, matching the SAME 344,125 rows, take
        55.628s at one moment and 2.972s three seconds later, purely from
        concurrent WAL-checkpoint contention widened by how long this
        COUNT kept the read transaction open -- so the COUNT is now
        `_bounded_count()` against a plain OR'd WHERE clause (severity
        values and text values all ORed together), computed BEFORE the
        UNION is built; the UNION itself is now only constructed in the
        narrow (below-cap) case. Same real, disclosed side effect as that
        method: once broad, `true_total` is now the honest "at least N"
        capped floor, not an exact deduplicated count -- see that
        method's own 2026-09-03 comment for the full correctness
        argument."""
        if rest_clauses:
            rest_ast = rest_clauses[0]
            for clause in rest_clauses[1:]:
                rest_ast = And(rest_ast, clause)
            rest_where_sql, rest_params = compile_ast(rest_ast)
        else:
            rest_ast = None
            rest_where_sql, rest_params = None, []
        own_log_sql = " AND is_own_log = 0" if exclude_own_log else ""

        # 2026-09-03 (US-83) -- same fix as `_union_severity_search()`'s
        # own 2026-09-03 comment above, applied here too: this method's
        # COUNT used to run an unbounded `SELECT COUNT(*) FROM (union_sql)`
        # (a real, uncapped cost that scales with true_total -- proven, not
        # assumed, by a real logscan.log from Gal's v4.9.127 run showing
        # this EXACT method's query, matching the SAME 344,125 rows, take
        # 55.628s at one moment and 2.972s three seconds later, purely
        # because of a concurrent import's WAL checkpoint contention
        # competing for the same disk -- and a direct benchmark of the
        # count step in isolation confirming it, 12x, independent of that
        # contention). See that method's own comment for the full
        # root-cause writeup and correctness argument (a plain OR clause
        # evaluates per-row, so no dedup is lost by skipping the UNION for
        # this cheap yes/no "is this broad" check) -- identical reasoning
        # applies here, just extended to also OR in the free-text leaves.
        leaves = [Field("severity", v) for v in severity_values] + [Text(v) for v in text_values]
        combined_leaf_ast = leaves[0]
        for leaf in leaves[1:]:
            combined_leaf_ast = Or(combined_leaf_ast, leaf)
        combined_ast = And(combined_leaf_ast, rest_ast) if rest_ast is not None else combined_leaf_ast
        combined_where_sql, combined_params = compile_ast(combined_ast)
        if exclude_own_log:
            combined_where_sql = f"({combined_where_sql}) AND is_own_log = 0"

        true_total = self._bounded_count(combined_where_sql, combined_params)

        if true_total >= _TOTAL_MATCHES_SCAN_CAP:
            # Broad case -- hand the SAME combined_where_sql/combined_params
            # just used for the count straight to `_bounded_rows()` -- `NOT
            # INDEXED` there makes this UNION rewrite's own reason for
            # existing (a planner index-choice risk) moot for this bounded
            # path, exactly as it already was before this fix, just without
            # ever building `union_sql` at all in this branch now.
            records = self._bounded_rows(combined_where_sql, combined_params, limit)
        else:
            # Narrow case: build the per-branch UNION (index-forcing, one
            # real B-tree/FTS5 index search per branch) ONLY now that it's
            # known to be worth it -- true_total is already the exact count
            # from the cheap check above, so it is reused as-is rather than
            # computed a second time here.
            #
            # Below the cap: exact, guaranteed most-recent-first ordering,
            # same `timestamp`-based ordering as every other exact-order
            # path in this file (US-72).
            branch_sqls = []
            branch_params: List[Any] = []
            for value in severity_values:
                leaf_sql, leaf_params = _compile_field(Field("severity", value))
                if rest_where_sql:
                    branch_sqls.append(
                        f"SELECT rowid FROM log_records lr WHERE {leaf_sql} AND {rest_where_sql}{own_log_sql}"
                    )
                    branch_params.extend(leaf_params + rest_params)
                else:
                    branch_sqls.append(f"SELECT rowid FROM log_records lr WHERE {leaf_sql}{own_log_sql}")
                    branch_params.extend(leaf_params)
            for value in text_values:
                leaf_sql, leaf_params = compile_ast(Text(value))
                if rest_where_sql:
                    branch_sqls.append(
                        f"SELECT rowid FROM log_records lr WHERE {leaf_sql} AND {rest_where_sql}{own_log_sql}"
                    )
                    branch_params.extend(leaf_params + rest_params)
                else:
                    branch_sqls.append(f"SELECT rowid FROM log_records lr WHERE {leaf_sql}{own_log_sql}")
                    branch_params.extend(leaf_params)
            union_sql = " UNION ".join(branch_sqls)
            fetch_sql = (
                f"SELECT lr.* FROM log_records lr JOIN ({union_sql}) u ON lr.rowid = u.rowid "
                "ORDER BY lr.timestamp DESC LIMIT ?"
            )
            rows = self.store.connection.execute(fetch_sql, branch_params + [limit]).fetchall()
            records = [row_to_dict(r) for r in rows]
        return true_total, records

    def _bounded_count(self, where_sql: str, params: list) -> int:
        """Returns the count of rows matching `where_sql`, bounded to
        `_TOTAL_MATCHES_SCAN_CAP` -- see that constant's own 2026-08-26
        comment above for the full investigation this responds to.

        Deliberately NO `ORDER BY` here: `EXPLAIN QUERY PLAN` against a
        real 11M-row benchmark database confirmed that a plain
        (unordered) `LIMIT` on a `SELECT 1 FROM ... WHERE ...` lets
        SQLite stop the instant it finds that many matching rows,
        regardless of which index/OR strategy the planner picks for the
        WHERE clause -- unlike the actual page-fetch query (which needs
        `ORDER BY ingested_at DESC` and pays a blocking, un-capped sort
        as a result; see this function's own constant for that separate,
        not-yet-fixed half).

        If the true match count is below the cap, this returns the exact
        number -- SQLite simply runs out of matching rows before hitting
        the LIMIT, so ordinary/narrow searches are completely unaffected.
        Only a query whose true match count meets or exceeds the cap gets
        an approximate, floored-at-the-cap result -- indistinguishable
        from "exactly the cap" in the rare case the true total lands on
        it exactly, the same small, honest imprecision already accepted
        elsewhere in this function (see the tag-hiding branch's own
        comment). `_search()`'s existing "at least N" display convention
        (explorer_view.py) already renders that honestly with no further
        change needed, since it already treats any total_matches greater
        than the shown page as a floor, not an exact count."""
        sql = f"SELECT COUNT(*) FROM (SELECT 1 FROM log_records lr WHERE {where_sql} LIMIT ?)"
        return self.store.connection.execute(sql, params + [_TOTAL_MATCHES_SCAN_CAP]).fetchone()[0]

    def _bounded_rows(self, where_sql: str, params: list, limit: int) -> list:
        """Returns up to `limit` rows matching `where_sql`, approximately
        ordered by recency, at a bounded cost -- see `_ROW_FETCH_SCAN_CAP`'s
        own 2026-08-26 comment above for the full investigation (a live
        py-spy dump of Gal's real app caught this exact code path stuck
        for minutes at a time).

        `NOT INDEXED` forces SQLite away from the severity/is_reference_file
        indexes it would otherwise pick for the WHERE clause -- indexed
        access here is what forces a blocking sort (`EXPLAIN QUERY PLAN`
        confirmed `USE TEMP B-TREE FOR ORDER BY` persists even for `ORDER
        BY rowid DESC`, since the OR-index union doesn't come out in rowid
        order either). Without an index, `ORDER BY rowid DESC LIMIT ?` on
        the inner subquery is satisfied by walking the table's own
        rowid-keyed B-tree backward -- no separate sort needed, and the
        `LIMIT` there genuinely bounds how many rows are ever read, not
        just how many are returned. The outer query then applies the real
        filter and the real `ORDER BY ingested_at DESC` / `LIMIT limit`
        against only that bounded subset -- cheap, since it's capped at
        `_ROW_FETCH_SCAN_CAP` rows before the filter even runs.

        Only ever called once `_bounded_count()` has already confirmed the
        query is broad (see `_search()`'s own branch) -- an ordinary,
        narrow search never reaches this method."""
        sql = (
            "SELECT * FROM ("
            "SELECT * FROM log_records NOT INDEXED ORDER BY rowid DESC LIMIT ?"
            f") lr WHERE {where_sql} ORDER BY lr.ingested_at DESC LIMIT ?"
        )
        all_params = [_ROW_FETCH_SCAN_CAP] + list(params) + [limit]
        rows = self.store.connection.execute(sql, all_params).fetchall()
        return [row_to_dict(r) for r in rows]

    def _per_source_bounded_search(
        self, sources: Sequence[str], rest_clauses: List[Any], limit: int
    ) -> List[Dict[str, Any]]:
        """US-80 (2026-09-02). Returns up to `limit` rows matching a
        broad (>= `_TOTAL_MATCHES_SCAN_CAP`) Source-filtered query, each
        genuinely the real most-recent-by-timestamp rows for that
        selection -- NOT the approximate/can-silently-return-0
        `_bounded_rows()` shortcut `_search()`'s own broad-query branch
        uses for every OTHER shape.

        Root cause this fixes, confirmed against Gal's own real
        `logscan.log` (3 separate uploads, same exact shape) plus a real
        Log Explorer screenshot ("Showing 0 of at least 50,000 matching
        records"), then his own explicit follow-up once I'd traced it
        ("please fix it to be latest 2000 when query line is empty"):
        `_bounded_rows()` approximates "most recent" by grabbing only the
        most recently INSERTED `_ROW_FETCH_SCAN_CAP` rows database-WIDE
        (by rowid) before applying any filter at all. During Gal's real
        workflow -- bulk-importing a whole folder of unrelated files one
        after another -- a source filtered to specific, already-imported
        files (`openstack_abnormal.log`/`openstack_normal1.log`/
        `openstack_normal2.log`/`network_log_samples.txt`, in his real
        report) can end up with EVERY one of its own rows outside that
        recent-rowid window once enough OTHER files get imported
        afterward, even though those rows are still very much real and
        present -- `_bounded_count()` correctly reported "at least
        50,000" matches while the fetch above silently returned 0.

        Fix: a Source filter is always a small, CLOSED set of exact
        values (Explorer's Source picker is checkboxes, never free text),
        so -- unlike the arbitrary severity/since/until shapes
        `_bounded_rows()`'s `NOT INDEXED` trick still has to protect --
        each individual source can be queried with a single, genuinely
        cheap, genuinely CORRECT indexed lookup: `WHERE source = ? ORDER
        BY timestamp DESC LIMIT ?` walks the new `(source, timestamp)`
        compound index (see `ensure_source_timestamp_index()`) directly
        in the exact order needed, for exactly one value, stopping after
        `limit` rows -- no database-wide window to fall outside of, no
        `MULTI-INDEX OR` merge-sort risk (that risk is specifically about
        an OR spanning MULTIPLE index ranges that need merging into one
        order; a single `source = ?` equality is one index range, always
        already in the right order). Verified directly against a
        synthetic ~1M-row benchmark shaped like Gal's real database (one
        source holding ~140,000 rows, ~800,000 rows from other sources
        inserted afterward): the old `_bounded_rows()`-shaped query
        returned 0 rows for that source (reproducing the exact bug);
        this method's query returned the correct 2,000 rows in ~5ms with
        an index-only `EXPLAIN QUERY PLAN` (no scan, no sort).

        Each per-source query is independently capped at `limit`, so
        picking N sources costs N small indexed queries, never a cost
        that scales with total table size -- the results are then merged
        and re-sorted by `timestamp` (already-fetched Python objects,
        never more than `len(sources) * limit` of them) and truncated
        back down to `limit`, giving the exact same "true most-recent
        `limit` rows across the whole filtered selection" guarantee the
        below-cap exact-order branch already provides, just reached via
        N cheap indexed queries instead of one query that would need to
        scan/sort the entire matching set up front.

        US-81 (2026-09-02): deliberately does NOT apply the is_own_log
        exclusion `_search()`'s own general branch applies to `where_sql`.
        Unlike that branch (which considers every source at once, so
        logscan.log's own rows can flood a shared "most recent" ranking
        drawn from ALL sources), this method queries each SELECTED
        source independently via an exact `source = ?` equality --
        own_log=1 rows only ever exist under logscan.log's own source
        value in the first place, so a query for any OTHER source could
        never return one regardless, and a query that explicitly
        includes logscan.log itself (the user deliberately checking it
        in the Source picker) is exactly the "still fully visible by
        explicitly selecting it in the Source filter" escape hatch this
        whole feature is supposed to preserve -- excluding it here would
        make that checkbox never show anything, which is the opposite of
        what a Source filter means."""
        if rest_clauses:
            rest_ast = rest_clauses[0]
            for clause in rest_clauses[1:]:
                rest_ast = And(rest_ast, clause)
            rest_where_sql, rest_params = compile_ast(rest_ast)
            suffix = f" AND {rest_where_sql}"
        else:
            rest_params = []
            suffix = ""

        merged: List[Dict[str, Any]] = []
        for source_value in sources:
            sql = f"SELECT * FROM log_records WHERE source = ?{suffix} ORDER BY timestamp DESC LIMIT ?"
            rows = self.store.connection.execute(
                sql, [source_value] + list(rest_params) + [limit]
            ).fetchall()
            merged.extend(row_to_dict(r) for r in rows)
        merged.sort(key=lambda r: r.get("timestamp") or "", reverse=True)
        return merged[:limit]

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
    # v4.9.142 (real bug: "parser stack overflow", per Gal's own logscan.log
    # -- Explorer's Source picker had 106 of 115 sources checked). This used
    # to build a manually left-nested `Or(Or(Or(Field, Field), Field), ...)`
    # chain -- one nested `Or` per EXTRA value beyond the first -- which
    # compiler.py's `compile_ast()` renders as `((...(source = ? OR
    # source = ?)...) OR source = ?)`: N-1 levels of nested parens for N
    # values. Confirmed directly (a standalone sqlite3 repro against an
    # in-memory db, no app code involved) that this exact shape hits
    # SQLite's own parser stack overflow somewhere between 80 and 90
    # chained/nested OR terms -- comfortably below the 106 sources Gal's
    # real database already had, and only getting worse as more sources
    # get imported over time (this filter only ever grows, never shrinks,
    # unless Gal manually unchecks sources). `_bounded_count()` always
    # compiles and runs the FULL where_sql (including this clause) even
    # when the row-fetch half takes the smarter `_per_source_bounded_
    # search()` path (see that call site's own comment) -- so every single
    # search failed identically the instant enough sources were selected,
    # exactly matching Gal's log showing this error on every subsequent
    # search after that filter state was reached, not just once.
    #
    # Fix: build a single `FieldIn(name, values)` node instead -- this
    # already exists (US-23, `severity:(A,B,C)` free-text syntax) and
    # compiles to one flat `lr.<name> IN (?, ?, ..., ?)` clause via
    # compiler.py's `_compile_field_in()`, with no nesting at all
    # regardless of how many values -- confirmed via the same standalone
    # repro that this handles thousands of values with no error. Logically
    # identical to the old Or-chain (an exact-match column against a list
    # of allowed values), just compiled as a list instead of a binary tree.
    # Safe with respect to the existing `_severity_or_chain_values()`/
    # `_severity_or_text_chain()` UNION-rewrite detection (search_service.py,
    # further up): both are explicitly gated `and not severities and not
    # sources`, i.e. they already never look at this function's output --
    # only at the free-text `query_text` AST built by `parse_query()`,
    # which is untouched by this change.
    return FieldIn(name, tuple(values))


def _severity_or_chain_values(node) -> Optional[List[str]]:
    """If `node` is EXCLUSIVELY an OR-chain of `Field("severity", v)`
    leaves (any nesting -- `Or(Or(Field,Field),Field)` etc.), returns the
    flattened list of raw values in left-to-right order (e.g.
    `["unknown", "n/a", "warn", "error"]`). Returns None for anything else
    -- a `FieldIn` leaf, a `Text` leaf anywhere, a different field name, an
    `And`/`Not` anywhere in the tree.

    Used by `_search()`'s UNION rewrite (see that method's own 2026-08-29
    comment) to recognize ONE specific, narrow, evidenced-risky shape --
    deliberately not generalized to `severity:(A,B,C)` (`FieldIn`) or
    anything mixed with free text/other fields, both of which just fall
    through to the existing, unchanged code path instead. Keeping this
    narrow means a query this function doesn't recognize can never be
    mishandled by it -- it simply isn't taken over, same behavior as
    before this existed."""
    if isinstance(node, Field) and node.name == "severity":
        return [node.value]
    if isinstance(node, Or):
        left = _severity_or_chain_values(node.left)
        right = _severity_or_chain_values(node.right)
        if left is not None and right is not None:
            return left + right
        return None
    return None


def _severity_or_text_chain(node) -> Optional[Tuple[List[str], List[str]]]:
    """Like `_severity_or_chain_values()` just above, but permissive of
    `Text` (free-text) leaves as well as `Field("severity", v)` leaves --
    if `node` is EXCLUSIVELY an OR-chain (any nesting) of those two leaf
    kinds, returns `(severity_values, text_values)`, each the flattened
    list of raw values in left-to-right order. Returns None for anything
    else -- a `FieldIn` leaf, a different field name, an `And`/`Not`
    anywhere in the tree -- same "unrecognized shapes fall through
    unchanged, never mishandled" discipline as `_severity_or_chain_
    values()` itself.

    Used by `_search()`'s mixed-union rewrite (see `needs_mixed_union_
    rewrite`'s own comment, right after `needs_union_rewrite` above) to
    recognize the query shape `_severity_or_chain_values()` deliberately
    does NOT cover: a severity-OR-chain that also ORs in one or more
    free-text terms, e.g. `severity:unknown or severity:n/a or
    severity:error or severity:fatal or "critical"` -- real evidence:
    Gal's own logscan.log showed `search: 2000/N matches in Xs` at
    24-57 seconds for exactly this shape (see `needs_mixed_union_
    rewrite`'s own comment for the full incident)."""
    if isinstance(node, Field) and node.name == "severity":
        return [node.value], []
    if isinstance(node, Text):
        return [], [node.value]
    if isinstance(node, Or):
        left = _severity_or_text_chain(node.left)
        right = _severity_or_text_chain(node.right)
        if left is not None and right is not None:
            return left[0] + right[0], left[1] + right[1]
        return None
    return None


def _ast_contains_text(node) -> bool:
    """True if this query-language AST (_vendored_query.ast_nodes) contains
    a free-text Text node anywhere in the tree, at any nesting depth --
    used by _search()'s 2026-08-24 "BROAD-FILTER FIX" (see that comment for
    the full writeup) to decide whether a query is safe to split into two
    independent queries (cheap COUNT(*) + a plain LIMIT'd SELECT) instead
    of one COUNT(*) OVER() query. Only Field/FieldIn leaves (plain column
    comparisons) are safe to split this way; a Text leaf anywhere compiles
    to an FTS5 MATCH clause, which is exactly the case v4.9.3's COUNT(*)
    OVER() fix exists to avoid evaluating twice -- so any AST containing
    one, at any depth or combined with anything else via AND/OR/NOT, keeps
    the existing single-query COUNT(*) OVER() path unchanged."""
    if isinstance(node, Text):
        return True
    if isinstance(node, (And, Or)):
        return _ast_contains_text(node.left) or _ast_contains_text(node.right)
    if isinstance(node, Not):
        return _ast_contains_text(node.expr)
    return False  # Field, FieldIn -- neither can ever contain a Text node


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
    # 2026-08-25 (US-40 part 7, found while chasing an unrelated fix --
    # real pre-existing bug, confirmed via a direct repro, not a guess):
    # the guard above only catches a span that's EXACTLY zero (or
    # negative) -- it does NOT catch a span that's small but genuinely
    # positive, like the microseconds-apart timestamps three records can
    # get when they all fall back to ingestion time (timestamp_fallback,
    # e.g. a year-less BSD-syslog source -- see US-25) during a fast
    # synthetic ingest. `timedelta.__truediv__` rounds to the nearest
    # whole microsecond, so a real span as small as ~18 microseconds
    # divided across the default 40 buckets rounds DOWN to exactly
    # `timedelta(0)` -- and the loop below then divides by that,
    # `ZeroDivisionError`. Confirmed directly: ingesting the 3 real lines
    # test_match_count_explains_a_fully_hidden_page_instead_of_looking_
    # like_zero_matches uses (Mac.log-shaped, no in-line year) produces
    # exactly this shape (three timestamps 6-12 microseconds apart).
    # Same fix pattern as the span<=0 case just above: widen until the
    # PER-BUCKET width is a real, nonzero duration, not just the total
    # span.
    if bucket_width <= timedelta(0):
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
