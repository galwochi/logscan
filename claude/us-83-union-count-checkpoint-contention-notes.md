# US-83 -- unbounded UNION-count fix for the two severity UNION rewrites (v4.9.128, 2026-09-03)

## Report

After v4.9.127 (honeypot support) was deployed, Gal asked to "update my env with latest build" and, right after, uploaded three py-spy dumps of his live process plus the text "The search query response is very slow". When asked directly whether an import was running concurrently with the slow search, Gal confirmed: "yes import is running all the time".

Per this project's evidence-based discipline, I asked for a fresh `logscan.log` with a real `search: N/M matches in Xs` line rather than guessing at a fix. Gal supplied one from his v4.9.127 run, plus a fresh py-spy dump.

## Evidence

The py-spy dump caught two threads active simultaneously:
- `Thread 10164 (active)`: `_insert_row` -> `insert_many` -> `_add_records_locked` -> `add_records` (an import actively writing)
- `Thread 21020 (active)`: `_union_severity_text_search` -> `_search` -> `search` (a search actively running Gal's usual query)

The uploaded `logscan.log` (421 lines, 15:14:06-15:26:20) showed his standard query (`severity:unknown or severity:n/a or severity:error or severity:fatal or "critical" or severity:warn`) running dozens of times while ~15 files imported back-to-back with essentially no gap between them. Durations ranged 2.972s-55.628s for search, with no correlation to `total_matches` (which barely moved, 337K->355K, across the whole 12-minute window).

**The single cleanest data point:** at 15:18:42, the query matched 344,125 records and took 55.628s. Three seconds later, at 15:18:46, the SAME query against the SAME match count (344,125 -- no new records landed in between) took 2.972s. Same query, same data, same code path -- an 18x difference purely from timing. The 55.628s search overlapped exactly with a `connect: startup: WAL checkpoint busy on attempt 1/10 ... 2/10` retry sequence and a separate `add_records: WAL checkpoint after large insert finished in 54.942s` line landing at the same second. The fast run happened right after that contention cleared.

This matches the already-documented WAL-checkpoint-contention mechanism in this codebase's history (the `_ADD_RECORDS_WRITE_LOCK` 2026-08-25 writeup, the broad-query row-fetch fix's own 2026-08-26 writeup) -- not a new, distinct bug. It's surfacing now because Gal's real workflow keeps an import running near-continuously, so a search is essentially never able to run without a writer also active on the database file.

## Investigation

Gal asked me to investigate a real mitigation rather than accept this as a pure trade-off. Reading `_union_severity_search()`/`_union_severity_text_search()`'s own code turned up a real, previously-disclosed-but-unaddressed gap: both methods compute `true_total` via an **unbounded** `SELECT COUNT(*) FROM (UNION ...)`. That method's own 2026-08-29 docstring explicitly claimed this COUNT was "already-fast, already-indexed... no change needed there" -- true for the small benchmark it was verified against at the time, but never re-verified at Gal's real scale (hundreds of thousands of matching rows) under real concurrent-write disk contention.

`UNION` (not `UNION ALL`) requires SQLite to build a full duplicate-removal structure over the ENTIRE matched set before it can return a count -- unlike `_bounded_count()`'s plain, unordered `LIMIT`-based count (used elsewhere in this file), a `UNION` count cannot early-exit once it has found "enough" rows, because correctness of the dedup requires seeing every candidate row first. That cost scales with `true_total` (hundreds of thousands to millions of rows for Gal's real broad queries), and every second spent evaluating it is a second the search connection's read transaction stays open -- directly widening the exact WAL-checkpoint-contention window this file's own history already documents.

**Benchmark** (`bench_union_count_cap_fix.py`, 600,000 synthetic rows shaped like Gal's real mix, ~417K broad match for his query shape):
- OLD (unbounded UNION dedup COUNT): 0.327s
- NEW (`_bounded_count()` against a plain OR'd WHERE): 0.027s
- **11.5x speedup on the COUNT step alone**, in this fast sandbox -- this project's own history (the ANALYZE fix, the BROAD-FILTER fix) repeatedly found this same "small ratio in dev sandbox, large real-world win on Gal's real disk under real concurrent-write load" gap, so the real-world win is expected to be considerably larger.

## Fix

Both `_union_severity_search()` and `_union_severity_text_search()` now compute `true_total` via `_bounded_count()` (this file's own already-proven-fast, already-capped COUNT helper) against a plain OR'd WHERE clause, **before** the UNION is ever built:

- **Correctness:** a plain SQL `OR` evaluates per-row (true/false) -- a row satisfying more than one OR'd branch (e.g. a `severity:error` row whose message also contains "critical") is still only ever counted once, with no `UNION`-style dedup step needed to get that right. Verified with a new dedicated test (`test_mixed_union_rewrite_does_not_double_count_a_row_matching_both_a_severity_and_a_text_branch`).
- **Broad case** (`true_total >= _TOTAL_MATCHES_SCAN_CAP`): the UNION is now never built or run at all -- both the COUNT and the FETCH go through the same capped/bounded WHERE clause (`_bounded_count()` + `_bounded_rows()`, the latter already fixed in a prior investigation). Verified end-to-end: a full `search()` call for Gal's exact broad query shape executes zero UNION statements.
- **Narrow case** (`true_total < _TOTAL_MATCHES_SCAN_CAP`): `_bounded_count()`'s `LIMIT` never triggers, so it returns the exact same true count the old UNION-based COUNT would have -- and the UNION is still built exactly as before for the exact, index-forcing JOIN fetch (this half was never the bottleneck; left unchanged).

**Real, disclosed trade-off:** once broad, `true_total` is now the honest "at least N" capped floor (e.g. "at least 50,000") that every other broad-query branch in this file already returns, not an exact deduplicated count (previously an exact 344,125-style number). This is not a new kind of imprecision -- it's the identical, already-accepted convention this file has used for the general branch and the source-filtered branch since 2026-08-26, now extended to these two UNION rewrites for the first time.

## Tests

- `test_mixed_union_rewrite_does_not_double_count_a_row_matching_both_a_severity_and_a_text_branch` (new): a row matching both an OR'd severity term and an OR'd text term is counted exactly once.
- `test_union_rewrite_uses_bounded_row_fetch_when_total_matches_is_capped` and `test_mixed_union_rewrite_uses_bounded_row_fetch_when_total_matches_is_capped` (updated): now assert the UNION never runs once broad, and `total_matches` is the capped floor, not the exact over-cap count -- both previously asserted the OLD (now-superseded) behavior.
- All other existing UNION-rewrite tests (narrow-case exact counts, ordering, own_log exclusion in both narrow and broad cases, multi-severity/multi-text handling, source-filter interaction) pass unchanged -- confirming the narrow path and every other UNION-adjacent behavior is untouched by this fix.
- `bench_union_count_cap_fix.py` (new, committed): isolates the COUNT step specifically, old vs. new, plus an end-to-end assertion that a broad `search()` call never executes a UNION statement.

**Full suite: 1264 passed, 0 regressions** (1263 baseline + 1 new test).

## Deliberately not done

- The narrow-case JOIN fetch (still UNION-based) was not touched -- no evidence it's ever been the bottleneck; this project only changes code backed by real evidence.
- No change to the WAL checkpoint retry logic, `_ADD_RECORDS_WRITE_LOCK`, or checkpoint frequency itself -- this fix reduces how long a broad search's read transaction stays open (shrinking the contention window), it does not eliminate the underlying single-writer WAL architecture. Continuous, back-to-back imports (as Gal's own workflow runs) will still see occasional contention; this fix should make it markedly shorter and rarer, not impossible.
- No attempt to give search its own separate read-only connection pool or to change SQLite's `wal_autocheckpoint` tuning -- flagged as a possible follow-up if this fix doesn't fully resolve Gal's experience, but not attempted without real evidence it's needed.

## Watch item, not yet confirmed (2026-09-03, post-deployment)

A fresh `logscan.log` from Gal's live v4.9.128 run confirmed the fix is working (searches consistently 0.3s-9s even with an 824MB `HDFS_v2.zip` importing concurrently, vs. the old 2.972s-55.628s spread). One different-shaped anomaly turned up in the same log: at 18:26:58, `_run_search: full filter->search->render cycle took 23.212s`, but the underlying `search: 2000/50000 matches` line it wraps had already completed in 0.380s, 23 seconds earlier -- lining up exactly with a concurrent `add_records: stored 20000/20000 records in 40.170s` finishing at that same instant. This is the OPPOSITE shape from US-83 (there the query itself was slow; here the query was fast but the wrapping UI cycle was not), so it is NOT the same bug recurring. Working hypothesis, NOT confirmed: Python's GIL -- a tight 20,000-row insert loop could plausibly delay the main/UI thread from picking up an already-finished search result and rendering it. Asked Gal directly whether he noticed an actual freeze at that moment; he said no, this was routine monitoring, not an active complaint. Logged here as a low-priority watch item for next time -- do not investigate further without either (a) Gal reporting a real, noticed freeze, or (b) this same fast-query/slow-render-cycle shape recurring in a future log.
