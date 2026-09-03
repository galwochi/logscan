# LogScan Desktop App Shell — US-13 (+ US-14: Log Explorer search/filter/timeline)

Implements Phase 4's first desktop story: a real, launchable PySide6
(Qt for Python) desktop application with the four-view navigation shell
approved in US-12's wireframes — Overview Dashboard, Log Explorer,
Issues, Alert Center — each showing placeholder data. This is the
**shell**: wiring each view to real ingested/scored/ranked data from
`logscan_storage`/`logscan_query`/`logscan_detection`/`logscan_ranking`
is later work (US-14, US-15, US-16 respectively — each view's file
already has a comment noting exactly which future story fills it in).

**US-14 (2026-08-12) is now done for Log Explorer** — see "Real search,
filters & time histogram" below. Dashboard/Issues/Alert Center are still
US-15/US-16's job.

**v2 (2026-08-11):** carries Gal's US-12 design requirements into the
real app (approved "Great you can proceed" in the same conversation as
the wireframe update): a colorful IObit-Advanced-SystemCare-referenced
theme, red/yellow/green severity color coding, a 12pt-minimum
user-adjustable font (A−/A+ in the topbar), and expandable exception
stack traces in the Explorer/Issues detail panels. See `theme.py` and
`widgets.py` for the shared implementation, and
`claude/us-12-ux-design-notes.md` for the full requirements list.

**v2.1 (2026-08-11):** adds a follow-up requirement -- each row's detail
panel now also shows a "Surrounding log context" block: the 25 log
lines immediately before and 25 immediately after the error/exception,
collapsed by default with the same show/hide toggle as the stack trace,
so someone debugging can see what else was happening right before and
right after it. See `ContextLinesPanel` in `widgets.py` and
`sample_context_lines()` in `sample_data.py`.

**v3 (2026-08-11):** adds a new **Add Logs** screen (5th nav item) with
real drag-and-drop and Browse file upload. Unlike the rest of this
shell, files added here are NOT placeholder data -- they run through
the real US-05 File Watcher + US-06 Parser Layer/Normalizer (vendored
into `_vendored_ingestion/` so this zip is self-contained), and the
resulting records appear at the top of Log Explorer. Also adds a full
file path + "📂 Open file" / "📋 Copy path" quick-link row to every
Explorer/Issues detail panel -- for real ingested rows this is the
actual path on disk; for placeholder rows it's a representative sample
path. See `ingest_pipeline.py`, `ingested_store.py`, and
`views/add_logs_view.py`.

**v3.1 (2026-08-12):** fixes a real bug Gal found by testing with an
actual 50MB (~480,000-line) log file: the whole app went **"Not
Responding"** for minutes, with no way to stop it. Root cause and fix:

- Ingestion used to run directly on the UI thread inside
  `ingest_paths()` -- while a file was being read/parsed, the event loop
  that keeps the window responsive wasn't running either, so the app
  froze for as long as ingestion took (measured: ~20-25s just to
  parse/normalize a 50MB file). Fixed by moving `ingest_file()` onto a
  background `QThread` (`ingest_worker.py`) -- the UI thread is now free
  the entire time, proven by a soak test that pumped 636,892 event-loop
  iterations while a 50MB file ingested in the background without a
  single stall.
- The bigger cost turned out to be **rendering** the result, not parsing
  it: Log Explorer used to give every row's severity cell its own real
  Qt widget (`setCellWidget`) -- fine for a handful of rows, but never
  finished (100s+, headlessly) for ~480,000 rows. Fixed two ways: (1)
  severity cells are now plain colored `QTableWidgetItem`s with no
  per-row widget (`widgets.severity_table_item()`) -- ~20x cheaper to
  create; (2) the table also caps what it renders per file at 5,000 rows
  (`explorer_view.MAX_TABLE_ROWS_PER_FILE`), with a visible notice
  showing how many more records exist -- nobody scrolls a 480,000-row
  table by hand anyway, and full search across every record is
  US-08/US-14's job, not this shell's. Every record is still counted
  correctly (severity counts, "N records" in Add Logs) even when the
  table itself is capped.
- New **Cancel button** on the Add Logs screen (shown next to a live
  "Reading… / Parsing… N of file" progress label while a file is being
  ingested) lets Gal stop an in-flight ingest and immediately go back to
  using the app, per his explicit ask. Cancelling also clears anything
  still queued behind it, and nothing partial is ever added to Log
  Explorer -- a cancelled file simply isn't added. See
  `ingest_worker.py`, and the "Performance & Cancel" section below for
  full before/after numbers and test steps.

**v3.2 (2026-08-12):** exact timestamps + an "inferred" flag (AC per
Gal: "add for each exception or error the exact timestamp," raised right
after he saw a placeholder-data screen showing 2026 dates for what he
expected to be much older logs). Two changes:

- Every real row's timestamp is now shown down to the **millisecond**
  (e.g. `2026-08-11 09:14:02.884`) instead of being truncated to whole
  seconds -- most of this project's real log formats carry that
  precision, and truncating it away is exactly the kind of thing that
  makes it hard to line up a tight sequence of events.
- Separately: when a log line's own timestamp doesn't match any format
  the parser recognizes, US-06's normalizer has always fallen back to
  "the moment the file was ingested" rather than leaving it blank (a
  deliberate, correct design decision -- every record needs *some*
  timestamp). The problem is that an inferred timestamp used to look
  identical to a real, parsed one. Now it's visibly different: `~
  2026-08-12 10:29:47.453` in amber italics in the table, with a tooltip,
  plus a distinct explanatory line in the detail panel. This is almost
  certainly what Gal actually saw when he reported "logs from 4 years
  ago" showing 2026 -- see `explorer_view.py`'s `_timestamp_table_item()`
  and module docstring.

- **Stack:** Python + PySide6, per US-03/US-04's approved tech stack
  decision (`claude/us-03-tech-stack-notes.md`).
- **Owner (per backlog):** Gal builds/runs/verifies locally; Claude
  scaffolds the code. That split is exactly why this story stays
  "In Progress" on the board until Gal completes test step 1 on his own
  machine (see "Test results" below).

## Files

```
logscan_desktop_app/           <- outer folder: mark as Sources Root in PyCharm
  requirements.txt             <- PySide6, pytest-qt, pyyaml
  run_app.py                   <- simplest way to launch: right-click -> Run
  logscan_desktop_app/         <- inner importable package
    __init__.py                <- v4.4: __version__/__build_date__, shown in title bar + status bar + logscan.log;
                                   v4.8: bumped to 4.8.0
    main.py                    <- QApplication + MainWindow + event loop; v4.4: logs __version__ first
    main_window.py             <- the shell itself: topbar + sidebar nav + QStackedWidget;
                                   v4.4: window title includes __version__;
                                   v4.7: closeEvent() also cancels-and-waits an in-flight StoreWorker;
                                   v4.8: constructs DetectionService and passes it (+ search_service +
                                   ingested_store) into IssuesView/AlertsView;
                                   v4.9.16: DashboardView now gets the same real-services wiring
                                   (search_service/detection_service/ingested_store), the same lazy/
                                   background-worker-gated construction as Issues/Alerts, and a new
                                   _dashboard_navigate() that lets Dashboard deep-link into a filtered
                                   Explorer via apply_external_filter() -- see "v4.9.16" below
    theme.py                   <- v2: colors, severity palette, adjustable-font stylesheet builder;
                                   v4.5: added QLineEdit + QScrollArea rules (were unstyled -> rendered
                                   black on Gal's machine -- see "Black rendering bug" below)
    widgets.py                 <- v2/v2.1/v3: badges + StackTracePanel + ContextLinesPanel + source-path row;
                                   v4.4: ContextLinesPanel widened + collapsed height doubled (90 -> 180px)
    sample_data.py             <- placeholder data shared by all views
    ingest_pipeline.py         <- v3: real ingest_file() + real_context_lines(); v3.1: progress/cancel support
    ingest_worker.py           <- v3.1: runs ingest_file() on a background QThread, with Cancel;
                                   v4: logs ingest start/finish/cancel with duration + record count
    store_worker.py            <- v4.7, NEW: StoreWorker -- runs SearchService.add_records() on its
                                   OWN background QThread with its own SQLite connection, mirroring
                                   ingest_worker.py -- see "The store step moves to a background
                                   thread" below for the full root cause and fix
    search_worker.py           <- v4.9.10, NEW: SearchWorker -- runs SearchService.search() on its OWN
                                   background QThread/connection, consumed via a nested QEventLoop so
                                   ExplorerView stays responsive without changing its synchronous
                                   contract -- see "Moved Log Explorer's search() to a background
                                   thread" below
    context_lines_worker.py    <- v4.9.13, NEW: ContextLinesWorker -- same pattern as search_worker.py,
                                   for SearchService.context_lines() (row-click detail lookups), which
                                   had been running fully synchronously on the UI thread until now --
                                   see "Fixed the newest 'UI not responding' report" below;
                                   v4.9.14: also calls schema.py's new ensure_context_lines_index() here,
                                   on this same background thread, right before the first lookup --
                                   see "EMERGENCY FIX" below for why this moved off connect() entirely
    ingested_store.py          <- v3: shared store of real ingested files this SESSION (Qt Signal-based)
    search_service.py          <- US-14: SearchService (persistent search/filter/histogram-bucketing);
                                   v4: logs add_records() duration (WARNING if over 1s);
                                   v4.4: add_records() takes on_progress/progress_every, passed through
                                   to LogStore.insert_many() -- see "Found it for real this time" below;
                                   v4.6: add_records() also takes should_cancel;
                                   v4.8, NEW: records_for_detection() + DETECTION_MAX_RECORDS -- the
                                   read side Issues/Alert Center's real data now uses (see
                                   detection_service.py below);
                                   v4.9.16, NEW: top_sources() (GROUP BY/COUNT(*)) and
                                   timestamps_for_volume() (lightweight single-column read) -- US-15
                                   Dashboard's "top sources"/"volume over time"/"error rate trend"
                                   widgets, both cheap independent of total record count
    detection_service.py       <- v4.8, NEW: DetectionService -- wires US-09 clustering + US-11 ranking
                                   + US-10 spike detection to real records read back out of
                                   SearchService, for Issues/Alert Center (see "Real Issues + Alert
                                   Center data" below)
    histogram_widget.py        <- US-14: HistogramWidget (custom-painted, click-drag-to-zoom)
    app_logging.py             <- v4: rotating diagnostic log file (~/.logscan/logs/logscan.log) +
                                   uncaught-exception hook -- see "Fixing the freeze again" below
    _vendored_ingestion/       <- v3: vendored US-05 watcher + US-06 parser/normalizer (untouched by v3.1);
                                   v4.2: one disclosed deviation -- normalizer.py's record id is now
                                   deterministic (was a random uuid4, which silently broke dedup)
    _vendored_storage/         <- US-14: vendored US-07 Storage & Index (LogStore, SQLite/FTS5 schema);
                                   v4: 1st disclosed deviation -- insert_many() batches its commit;
                                   v4.4: 2nd -- _insert_row() catches OverflowError/sqlite3.Error per
                                   record instead of crashing the whole batch; 3rd -- insert_many() takes
                                   on_progress/progress_every so ONE commit can still report progress
                                   mid-batch; v4.6: 4th -- insert_many() takes should_cancel, stops and
                                   commits partial progress early (see this package's __init__.py for
                                   all four); v4.9.12: connect() reads auto_vacuum/schema_version before
                                   writing them, avoiding two entirely avoidable lock contentions (see
                                   "Fixed two real bugs" below); v4.9.13: new composite index
                                   idx_log_records_source_line on (source, line_number) -- see "Fixed
                                   the newest 'UI not responding' report" below; v4.9.14: that index's
                                   CREATE statement moved OUT of connect()'s _DDL entirely, into a new
                                   lazily-called ensure_context_lines_index() -- see "EMERGENCY FIX" below
    _vendored_query/           <- US-14: vendored US-08 Query Language (lexer/parser/compiler/QueryEngine);
                                   US-23 (v4.9.14): FieldIn AST node + IN-list shorthand
                                   (field:(A,B,C)) for severity/source/format/logger; clear QueryError
                                   for pure-operator-like-symbol tokens (+, &&, || etc.) instead of a
                                   silent zero-match -- re-vendored from the standalone logscan_query
                                   source package, 38/38 tests passing there
    _vendored_detection/       <- v4.8, NEW: vendored US-09 Error Pattern Matching & Clustering
                                   (ClusterEngine/Issue/cluster_records) -- no disclosed deviations
    _vendored_anomaly/         <- v4.8, NEW: vendored US-10 Frequency Anomaly / Spike Detection
                                   (SpikeEvent/detect_spikes) -- no disclosed deviations
    _vendored_ranking/         <- v4.8, NEW: vendored US-11 Severity Scoring & Ranking
                                   (IssueScore/rank_issues/DEFAULT_WEIGHTS) -- no disclosed deviations
    views/
      dashboard_view.py        <- Overview Dashboard (nav-dashboard); US-15 (v4.9.16): real widgets --
                                   two HistogramWidget-backed charts (volume over time, error rate
                                   trend), Top Issues/Active Alerts (reusing DetectionService, same as
                                   Issues/Alert Center), NEW Top Sources list -- once any real record
                                   exists, placeholder sample data before that; every widget deep-links
                                   into a filtered Explorer/Issues/Alert Center via a new on_navigate
                                   callback wired up by MainWindow -- see "v4.9.16" below
      explorer_view.py         <- Log Explorer (nav-explorer) -- US-14: real filter panel + histogram +
                                   detail panel, backed by SearchService (placeholder rows only pre-data);
                                   v4.5: Source filter's QScrollArea no longer wraps the QGroupBox's own
                                   title (was causing a black block over the "Source" label);
                                   v4.9.13: row clicks run context_lines() via ContextLinesWorker instead
                                   of synchronously; US-23 AC3 (v4.9.14): search box + a new "?" label
                                   both carry a query-syntax-hint tooltip (_QUERY_SYNTAX_HINT);
                                   v4.9.16, NEW: apply_external_filter() -- a public method any other
                                   view can call to land on Explorer pre-filtered by severities/sources/
                                   since/until/query, runs exactly one search however many are set at
                                   once (see "v4.9.16" below)
      issues_view.py           <- Issues (nav-issues) -- detail panel; v4.8: real ranked issues
                                   (US-09 + US-11) via DetectionService once any real record exists,
                                   with a real representative occurrence's stack trace/context lines;
                                   falls back to the US-13 placeholder sample otherwise; auto-refreshes
                                   on IngestedStore.resultsChanged
      alerts_view.py           <- Alert Center (nav-alerts) -- v4.8: real detected volume spikes
                                   (US-10) via DetectionService once any real record exists; falls back
                                   to the US-13 placeholder sample otherwise; auto-refreshes on
                                   IngestedStore.resultsChanged
      add_logs_view.py         <- v3: Add Logs (nav-add-logs) -- drag-and-drop + browse;
                                   v3.1: background ingestion + progress row + Cancel button;
                                   US-14: also persists records into SearchService;
                                   v4: (SUPERSEDED by v4.4) stored records in separate chunked
                                   add_records() calls, one commit per chunk -- real logscan.log from
                                   Gal showed each chunk's commit taking 1.6-6.5s on his machine;
                                   v4.4: ONE add_records() call per file (one real commit) with an
                                   on_progress callback for responsiveness instead;
                                   v4.6: Cancel enabled during storing too (should_cancel plumbed through);
                                   v4.7: the store step itself now runs on a background StoreWorker
                                   thread (store_worker.py) instead of the UI thread whenever a real
                                   database file is in use -- see "The store step moves to a background
                                   thread" below for the full story. _store_records_sync() is what's
                                   left of the old synchronous approach, now used only as a ":memory:"
                                   test-only fallback; _on_worker_finished() still ensures one bad file
                                   can't stall the queue for every file after it
  tests/
    test_shell_navigation.py   <- 7 tests (shell/navigation, v1; v4.4: title assertion updated for __version__)
    test_design_v2.py          <- 11 tests (colors, adjustable font, expandable traces, v2)
    test_context_lines.py      <- 9 tests (surrounding log context, v2.1/v3.3; v4.4: still pass unchanged,
                                   reference ContextLinesPanel.COLLAPSED_HEIGHT rather than a hardcoded number)
    test_ingest_pipeline.py    <- 16 tests (real ingestion pipeline, v3; progress/cancel, v3.1;
                                   v4.2: 3 for record.id determinism across repeat ingests;
                                   v4.9: 1 for ingest_file() surviving a transient readline() OSError)
    test_add_logs.py           <- 25 tests (Add Logs screen + Explorer wiring + source-path row, v3;
                                   background ingestion, Cancel button, row cap, v3.1;
                                   millisecond timestamps + inferred-timestamp flag, v3.2;
                                   updated for US-14's persistent-store-backed ordering/cap;
                                   v4: chunked storing, _storing reentrancy guard, Logs button;
                                   v4.4: 1 new -- a storage failure (real OverflowError reproduced via
                                   monkeypatch) doesn't stall the queue for the next file;
                                   v4.6: 1 new -- clicking Cancel mid-store stops early, keeps partial
                                   records, shows a distinct "cancelled" message;
                                   v4.7: 2 new -- a REAL file-backed db actually dispatches through
                                   StoreWorker (not the ":memory:" fallback), and closeEvent() cancels-
                                   and-waits an in-flight StoreWorker instead of refusing to close;
                                   v4.8: 1 new -- a real ingested file, dropped through the actual
                                   production seam (ingest_paths() -> StoreWorker ->
                                   IngestedStore.resultsChanged), shows up as a real ranked issue in
                                   Issues and is reflected in Alert Center, not just in Explorer)
    test_store_worker.py       <- 4 tests, NEW for v4.7: StoreWorker in isolation, real on-disk DB --
                                   records persist and are visible from a SEPARATE connection afterward
                                   (the actual point of this fix), progress reporting, cancel-keeps-
                                   partial-progress, and error signal instead of a thread crash
    test_search_service.py     <- 26 tests (US-14: SearchService persistence/filters/histogram, no Qt;
                                   v4.1: 2 for search()'s timing/logging instrumentation)
    test_histogram_widget.py   <- 7 tests (US-14: HistogramWidget drag-to-zoom/reset, isolated)
    test_explorer_filters.py   <- 19 tests (US-14: filter panel + histogram, end-to-end via MainWindow;
                                   v4.1: 1 for _run_search()'s timing/logging instrumentation;
                                   v4.9: 4 for the source picker dialog + collapsible detail panel;
                                   v4.9.2: 2 for since/until display + the resizable results/detail splitter)
    test_ingested_store.py     <- 4 tests, NEW for v4.9.2: IngestedStore's throttled
                                   resultsChanged -- first-add-always-emits, a burst collapses
                                   into fewer emits, force_notify always emits, ordering intact
    test_store_batched_insert.py <- 8 tests (v4: 4, insert_many() single-commit regression, real on-disk DB;
                                   v4.4: 4 new -- on_progress/progress_every still commits exactly once)
    test_store_overflow_handling.py <- 5 tests (v4.4, new file: OverflowError/sqlite3.Error per-record
                                   skip-not-fatal fix, real on-disk DB)
    test_app_logging.py        <- 6 tests (v4: rotating log file, excepthook, idempotent setup)
    test_detection_service.py  <- 10 tests (8 NEW for v4.8; 2 new for v4.9.1's
                                   records_for_detection() caching): DetectionService in isolation, no Qt -- real
                                   clustering+ranking against real ingested records (repeated errors
                                   collapse into one issue, non-ERROR/FATAL records are ignored), a
                                   real detected volume spike against real ingested records,
                                   records_for_detection()'s truncation/severity-filter contract, and a
                                   perf sanity check (200,000 synthetic records) justifying
                                   DETECTION_MAX_RECORDS
    test_issues_view.py        <- 5 tests, NEW for v4.8: IssuesView's real-data mode -- falls back to
                                   placeholder with no detection_service AND with one but no records
                                   yet, shows a real ranked issue once data exists, the detail panel
                                   shows a real source path + real stack trace for a real occurrence,
                                   and auto-refreshes on IngestedStore.resultsChanged
    test_alerts_view.py        <- 4 tests, NEW for v4.8: AlertsView's real-data mode -- placeholder
                                   fallback, a real detected spike renders a row, real mode with zero
                                   current spikes still shows "0" (not placeholder), auto-refresh
    test_search_worker.py      <- 4 tests, NEW for v4.9.10: SearchWorker in isolation, real on-disk
                                   DB -- same result as a direct call, genuinely runs off the main
                                   thread, query errors and bad-db-path errors surface as signals
    test_busy_timeout.py       <- 3 tests, NEW for v4.9.11 (rewritten for v4.9.12 to exercise the
                                   timeout= mechanism via a real INSERT rather than connect()'s own
                                   now-mostly-eliminated internal statements): connect()'s long
                                   busy_timeout is genuinely passed through and honored
    test_connect_lock_avoidance.py <- 5 tests, NEW for v4.9.12: the read-before-write lock-avoidance
                                   fix in connect() -- see "Test results" below for the full writeup
    test_context_lines_worker.py <- 3 tests, NEW for v4.9.13: ContextLinesWorker in isolation, real
                                   on-disk DB -- same pattern as test_search_worker.py, see "Fixed the
                                   newest 'UI not responding' report" below
    conftest.py                <- US-14: autouse fixture -- every test gets an isolated in-memory DB
                                   (note: this is exactly why the real-file-backed tests above exist
                                   separately -- ":memory:" can't exercise StoreWorker's own connection)
```

(This tree covers every file, but per-version test-count annotations above
drifted out of date around v4.9.9 as the number of small releases grew --
the "Test results" section below and each version's own "### Test steps"
section are the authoritative, kept-current source for exact counts.)

## Running it

1. `pip install -r requirements.txt` (in your project's `.venv`, same as
   every other `logscan_*` package — see `claude/dev-environment-notes.md`
   for this project's environment setup).
2. Mark the outer `logscan_desktop_app` folder as a **Sources Root** in
   PyCharm (Right-click folder → Mark Directory as → Sources Root) —
   same requirement as every other package in this project, needed for
   `from logscan_desktop_app.main_window import MainWindow` to resolve.
3. Right-click `run_app.py` → **Run 'run_app'**. A window titled
   "LogScan" should open showing the Overview Dashboard, with a sidebar
   to switch between the 4 views.

If step 3 fails to open a window, that most likely means Qt can't find
a display — this only happens in headless/remote environments, not on a
normal Windows 11 desktop session, so on your machine it should just
work.

## Matching the approved UX (AC2)

The sidebar's first 4 buttons — icon, label, and badge count — are taken
directly from the US-12 wireframe's nav bar
(`nav-dashboard` / `nav-explorer` / `nav-issues` / `nav-issues` badge
"107" / `nav-alerts` badge "2"), in the same order. Add Logs (v3) is a
5th item appended after them, also present in the wireframe:

| Wireframe (`nav-testid`) | Shell (Qt `objectName`) |
|---|---|
| `nav-dashboard` — "📊 Overview Dashboard" | `nav-dashboard` |
| `nav-explorer` — "🔍 Log Explorer" | `nav-explorer` |
| `nav-issues` — "🐞 Issues (107)" | `nav-issues` |
| `nav-alerts` — "🔔 Alert Center (2)" | `nav-alerts` |
| `nav-add-logs` — "📁 Add Logs" | `nav-add-logs` |

`main_window.py`'s `NAV_ITEMS` table is the single source of truth for
this mapping — the sidebar button order and the `QStackedWidget` page
order are both built from the same iteration over it, so the two can't
silently drift out of sync the way they could with four hand-wired
buttons.

## Offline verification (AC3)

Every source file in this package is statically scanned (AST-based, not
just a text grep — see `test_no_networking_imports_anywhere`) for any
import of a networking-capable module: `requests`, `urllib`, `http`
(covers `http.client`), `socket`, `aiohttp`, `httpx`, `ftplib`,
`smtplib`, or Qt's own `QtNetwork`. None exist anywhere in the shell.
That means there is no code path that *could* make a network call —
disconnecting the network has nothing to break, which is what test
step 3 asks to confirm. The status bar also displays "Running fully
offline — no network connection required." as a visible reminder for
anyone using the app.

## Performance & Cancel (v3.1, AC per Gal 2026-08-12)

Gal tested Add Logs with a real 50MB (~480,000-line) log file and the
app went **"Not Responding"** for several minutes. Reproduced here with
a synthetic 50MB/486,082-line file and measured precisely before fixing
anything:

| Step | Before (v3) | After (v3.1) |
|---|---|---|
| Reading + parsing the 50MB file | ~23s, **on the UI thread** -- the whole app is frozen for all of it | ~20-25s, on a **background thread** -- UI stays fully responsive the entire time (soak-tested: 636,892 event-loop iterations processed while a 50MB file ingested, zero stalls) |
| Rendering the result into Log Explorer's table | Never finished (100+ seconds, headlessly) -- each row built a real Qt widget for its severity badge | A small fraction of a second -- plain colored table-cell items, capped at 5,000 rows per file with a visible "N more records not shown" notice |
| Stopping a slow/wrong file | Not possible -- had to kill the app | **Cancel** button stops it in well under a second and the app is immediately usable again |
| Total, this 50MB file, wall clock | 6 minutes (Gal's real machine), frozen throughout | ~25-40s, never frozen, cancellable at any point |

None of this changed how a file is *parsed* -- `_vendored_ingestion/` is
untouched, byte-for-byte identical to US-05/US-06's tested code, so
parsing results (severities, stack-trace grouping, timestamps) are
exactly the same as before. What changed is *where* that parsing runs
(background thread, not the UI thread) and how the result gets drawn
(fast colored items instead of one widget per row, and capped instead
of unbounded).

**Test steps to verify this yourself:**

1. Re-extract the redelivered zip and launch `run_app.py` as usual.
2. Go to **Add Logs** and drop (or Browse to) a large file -- 20MB+ is a
   good test; use your original 50MB file if you still have it.
3. Confirm the window **never** shows "Not Responding" in its title bar
   -- you should be able to drag/resize the window, switch to another
   nav tab and back, and click A+/A- for font size, all while the
   progress label under the drop zone says "Reading… N lines" and then
   "Parsing… N records".
4. While it's still in progress, click **Cancel**. Confirm: the
   progress row disappears within about a second, a status message says
   "Cancelled ingesting `<file>` -- no records were added", and Log
   Explorer/Add Logs show nothing new for that file.
5. Drop the same large file again and this time let it finish. Confirm
   it completes (no more "stuck" behavior) and Log Explorer shows its
   records at the top, with a notice if the file has more than 5,000
   records ("Showing the first 5,000 records per file…").
6. Click one of the rows and confirm the detail panel (source path,
   stack trace, surrounding context) still works exactly as before --
   the row cap only affects how many rows are *listed*, not the detail
   behind any row that IS shown.

## Exact timestamps + inferred-timestamp flag (v3.2, AC per Gal 2026-08-12)

Gal asked to "add for each exception or error the exact timestamp" right
after seeing a screen with 2026 dates for what he expected to be much
older log entries. That specific screenshot turned out to be the
**Issues** screen, which is still 100% placeholder/demo data (unrelated
to any real file) -- but it surfaced a real, separate issue worth fixing
in Log Explorer (the view that DOES show real data): timestamps were
truncated to whole seconds, and a timestamp the parser couldn't actually
find in the log line (which falls back to "when the file was ingested,"
by design) looked identical to a real one. Both are fixed now:

- Every real row's timestamp shows full millisecond precision, e.g.
  `2026-08-11 09:14:02.884` instead of `2026-08-11 09:14:02`.
- A row whose timestamp had to be inferred (no recognizable format in
  the line itself) is now visibly marked: `~ 2026-08-12 10:29:47.453` in
  amber italics in the table (with a tooltip explaining why), plus a
  distinct explanatory line in the detail panel. A normally-parsed row
  shows neither.

**Test steps:**

1. Add a real log file via Add Logs, then open **Log Explorer** (not
   Issues -- Issues is still placeholder data, see above).
2. Click a row with a real, successfully-parsed timestamp. Confirm the
   table's Timestamp column and the detail panel both show it down to
   the millisecond, and there's no amber "inferred" marker anywhere on
   that row.
3. If your file has any line the parser can't match to a known format
   (or you want to force one, add a line with no timestamp/log
   structure at all to a test file and ingest it), confirm that row's
   timestamp shows the `~` prefix in amber in the table, with a tooltip
   on hover, and the detail panel shows a distinct amber explanation
   line right under the main timestamp/severity/source line.
4. Confirm an inferred timestamp's amber row still behaves normally
   otherwise -- clickable, shows its message/stack trace/context like
   any other row -- the marker is purely informational.

## Real search, filters & time histogram (US-14, 2026-08-12)

Implements the actual backlog story "Implement log search / filter /
timeline view" for Log Explorer, replacing the search box that was a
US-13 placeholder ("US-08 query syntax coming in US-14"). Three things
changed together:

**1. Records now persist across app restarts.** Every file added via Add
Logs is written into a real SQLite database (`~/.logscan/logscan.db` by
default) via `SearchService` (`search_service.py`), which wires together
two already-built, previously-unused-by-this-app projects: US-07's
Storage & Index (`_vendored_storage/`) and US-08's Query Language
(`_vendored_query/`), vendored into this zip the same way US-05/US-06
already were. Before this, ingested records only ever lived in memory for
the current session (`IngestedStore`) — closing the app lost everything.
`IngestedStore` still exists and still drives the Add Logs screen's own
"Recently Added" list, but Log Explorer now reads from `SearchService`.

**2. Log Explorer's filter panel is real**, matching the approved US-12
wireframe's layout (severity/source checkboxes + since/until fields in a
left sidebar) plus the backlog's own AC ("filters: severity, source, tag,
query, time range presets"):

- **Severity** — ERROR/FATAL/WARN/INFO checkboxes, OR'd together.
- **Source** — one checkbox per ingested file, built dynamically as files
  are added.
- **Tags** — the 3 tags US-06's normalizer actually produces (unrecognized
  format / multi-line entry / inferred timestamp) — a small addition
  beyond the wireframe, added for symmetry with the AC's own "tag" filter.
- **Time range** — a presets dropdown (All time / Last 1 hour / Last 24
  hours / Last 7 days / Custom), plus editable since/until fields, matching
  the wireframe directly. "Last N" is relative to the **latest timestamp
  actually in your logs**, not real wall-clock time — this project's own
  sample logs are old test data, and "last 24 hours" measured against
  today would show nothing for them, which is not what the preset means.
- **Query box** — free text or full US-08 query syntax
  (`severity:ERROR AND source:payment-service`), combined with the
  checkbox/time filters via AND. An invalid query shows a clear red error
  message under the box instead of silently returning nothing (US-08 AC3).

All filters compose into one real, indexed SQL query — nothing is
filtered by scanning in memory — capped at `search_service.MAX_RESULTS`
(2,000) total matches with an honest "Showing N of at least M matching
records" notice when there's more (this replaces v3.1's per-file 5,000-row
table cap with a global, filter-aware one — the "full search across every
record arrives with US-14" promise that cap's own notice made).

**3. A time histogram sits above the results table**, not part of the
wireframe but required by the backlog AC ("Time histogram + matching log
list render together and stay in sync"). Custom-painted (`QPainter`, no
new dependency — `histogram_widget.py`), it always charts the exact same
filtered result set the table below it shows, so the two can never
silently disagree. **Click-and-drag** across it selects a time range,
narrows both the table and the chart to that window, and switches the
preset dropdown to "Custom"; **double-click** resets back to the active
preset (usually "All time"). Hovering a bar shows its record count and
time range as a tooltip.

Clicking a row's detail panel still works exactly as before (stack trace,
full file path, surrounding log context) — the one internal change is
that "surrounding context" now comes from a real, indexed database lookup
(`SearchService.context_lines()`, by source file + line-number range)
instead of needing that file's full record list held in memory, which
also makes it correctly respect the same 150-before/150-after window from
v2.1/v3.3 regardless of which filters are currently narrowing the table.

**Test steps:**

1. Launch the app, go to **Log Explorer** with nothing ingested yet —
   confirm it shows the 3 placeholder rows and no filter panel/histogram
   (nothing real to filter yet), exactly like before US-14.
2. Add a real log file via **Add Logs**. Go back to Log Explorer and
   confirm: the placeholder rows are gone, replaced by your file's real
   records (newest-ingested first); a filter panel appears on the left;
   a bar chart appears above the table.
3. Uncheck a severity (e.g. INFO) and confirm both the table AND the
   chart immediately show fewer records, in sync with each other.
4. Add a second file, then uncheck its Source checkbox — confirm only
   the first file's records remain in the table.
5. Type a plain word into the Query box and press Enter — confirm the
   table narrows to matching records. Then type something invalid like
   `severity:ERROR AND` and press Enter — confirm a clear red error
   message appears under the box instead of an empty/silent result.
6. Click-and-drag across part of the histogram — confirm the table
   narrows to that time window and the preset dropdown switches to
   "Custom". Double-click the histogram — confirm it resets back to "All
   time" and the full table returns.
7. Click a row and confirm the detail panel (source path, stack trace,
   surrounding log context) still works exactly as before.
8. Close the app completely and relaunch it (`python run_app.py` again,
   no re-ingesting). Go to Log Explorer — confirm your previously-added
   records are STILL there. This is the actual "persists across
   restarts" behavior that didn't exist before US-14.

## Fixing the freeze again, plus diagnostic logs (v4, 2026-08-12)

Right after US-14 shipped, Gal reported the exact same symptom v3.1 was
supposed to have already fixed: **"UI got stuck again when adding log of
51Mb please check it and fix"**, with a screenshot showing "LogScan (Not
Responding)" while the progress label read "Parsing debug.log… 154,000
parsing".

**Root cause: a new bottleneck, not the old one.** v3.1 correctly moved
*parsing* off the UI thread (`ingest_worker.py`) — that part was never
the problem this time. US-14 added a new step right after parsing
finishes: writing every record into the persistent SQLite database
(`SearchService.add_records()` → `LogStore.insert_many()`), which runs on
the UI thread (SQLite connections are tied to the thread that created
them, so handing this off to the background worker's thread isn't safely
possible without giving it a second connection). `insert_many()` itself
was calling `insert()` once per record — and `insert()` commits after
every single row. For a real 51MB/~150,000-record file, that's roughly
150,000 individual disk-flushing commits, run synchronously on the UI
thread: minutes of a frozen window, same symptom as v3.1, different code
path.

**Two independent fixes, applied together:**

1. **`LogStore.insert_many()` now commits once per batch, not once per
   row** (`_vendored_storage/store.py` — a disclosed, minimal deviation
   from the byte-for-byte vendoring rule; see that package's
   `__init__.py` for the full writeup). Same INSERT statement, same
   dedup/return-value behavior, just one transaction for the whole batch
   instead of N. Measured: inserting 150,000 records went from several
   minutes (one commit per row) to ~5-6 seconds (one commit total).
2. **`AddLogsView._store_records_with_progress()`** (`add_logs_view.py`)
   now writes those records in chunks of 5,000, calling
   `QApplication.processEvents()` between chunks so the window keeps
   repainting and responding to input throughout — belt-and-suspenders on
   top of fix #1, since even a few seconds of unbroken main-thread work
   can still make Qt/Windows mark a window "Not Responding". The progress
   label now shows a third stage, "Saving `<file>`… N of M stored", the
   same way "Reading"/"Parsing" already did during the background parse
   stage.

Measured end-to-end with a synthetic 62.6MB/480,000-line file (bigger
than Gal's actual file): **total time ~62s** (parsing + storing
combined), with the UI event loop never going more than **~0.7 seconds**
without processing an event — down from a total freeze for the entire
store phase before this fix. `test_store_batched_insert.py` pins the
commit-count fix with a deterministic assertion (`insert_many()` must
call `COMMIT` exactly once, regardless of record count) rather than a
timing budget, so this can't regress silently even on a slow CI machine.

**Diagnostic logs (separate request, same conversation): "can you add ui
logs folder in order to debug such issues in UI?"** LogScan now writes
its own log file to `~/.logscan/logs/logscan.log` (rotating, 2MB × 5
backups — see `app_logging.py`), covering: app start/exit, every file's
ingest start (path + size) and finish (record count, duration,
warnings), cancellations, the store step's record count + duration (with
a WARNING-level line if it takes over a second — this exact bug would
have shown up there immediately), and the full traceback of any uncaught
exception. A **"📂 Logs" button** in the topbar (next to the A−/A+ font
controls) opens that folder directly. Next time something looks stuck,
the fix is "open the Logs folder, attach `logscan.log`" instead of a
screenshot and a few rounds of guessing.

**Test steps to verify this yourself:**

1. Re-extract the redelivered zip and launch `run_app.py` as usual.
2. Go to **Add Logs** and drop (or Browse to) your original 51MB file
   (or any large file, 20MB+). Watch the progress label: it should move
   through "Reading… N lines" → "Parsing… N records" → **"Saving… N of M
   stored"** — that third stage is new.
3. Confirm the window's title bar **never** shows "Not Responding" at any
   point, including during the new "Saving…" stage — you should still be
   able to drag/resize the window and switch nav tabs while it says
   "Saving".
4. Once it finishes, click **Log Explorer** and confirm every record from
   the file is there (check the total count, or search for something
   near the end of the file specifically — the old bug could leave a
   partially-stored file if it happened to error out or if you'd force-
   closed the "frozen" window).
5. Click the **"📂 Logs"** button in the topbar. Confirm a folder opens
   containing `logscan.log`, and that the file contains lines for the
   file you just ingested — an "Ingest starting" / "Ingest finished"
   pair with a record count and duration, and an "add_records: stored…"
   line for the store step.
6. Close and reopen LogScan. Confirm `logscan.log` has a new "LogScan
   starting" line appended (not overwritten) — history from previous
   runs stays there until the 2MB rotation limit kicks in.

## Log Explorer freeze report (v4.1, 2026-08-12) — investigated, not yet confirmed-fixed

Right after v4 shipped, Gal reported "still not responding" with a
screenshot of **Log Explorer** frozen over a 155,017-record `debug.log`
(all severities checked, source checkbox checked, "Showing 2,000 of at
least 155,017 matching records"). Being straightforward about where this
one stands: **I could not reproduce this freeze.** I rebuilt the same
scenario — a real, file-backed (not `:memory:`) database with 155,017
records — and measured every step of Log Explorer's pipeline directly:

| Operation | Measured locally (155,017-record on-disk DB) |
|---|---|
| `search()` with no filters | 33ms |
| `search()` filtered to one source | 237ms |
| `distinct_sources()` | 6ms |
| `time_bounds()` | 21ms |
| Populating the 2,000-row results table | 18ms |

None of that is anywhere close to what would freeze a window. This is a
genuinely different situation than the two bugs fixed above (v3.1's
freeze and v4's re-freeze), where I had a specific, reproducible,
code-level cause before touching anything — here I don't, which is why
this section is titled "investigated, not yet confirmed-fixed" rather
than claiming another fix.

**What I did anyway, since I couldn't pin the cause down for certain:**

1. **`SearchService.search()` now logs its own duration** (`search_service.py`)
   — record/match counts, every filter argument, and how long the SQL
   actually took, WARNING-level if over 1 second. Same pattern as
   `add_records()`'s logging from the v4 fix above.
2. **`ExplorerView._run_search()` now logs the FULL filter → search →
   table → histogram cycle**, not just the SQL portion — so if the real
   bottleneck turns out to be on the rendering side rather than the
   database side, this will show it too.
3. Deliberately did **not** add speculative `processEvents()` chunking to
   the results table (unlike the store step in v4) — measured at 18ms for
   2,000 rows, chunking it would add a real reentrancy risk (a checkbox
   click processed mid-rebuild re-entering `_run_search()` while the old
   table rebuild is still in flight, interleaving two partial renders)
   for no measured benefit. See `_populate_table()`'s own comment for the
   full reasoning.

**If this happens again: please open the "📂 Logs" button and send
`logscan.log` (or just the last 30-40 lines of it) rather than another
screenshot.** With the logging added in points 1-2 above, that file will
now show the exact millisecond breakdown of what Log Explorer was doing
at the moment it froze — which SQL query, how long it took, and how long
rendering took — on your actual machine, with your actual data, instead
of me guessing from a scenario I can only approximate here. A few things
worth checking/mentioning too, in case they're relevant: is this a single
~50MB file or does `~/.logscan/logscan.db` have records accumulated from
several files/sessions (it persists across restarts by design, so it only
grows unless something is done to prune it)? And separately, unrelated to
the freeze but visible in the screenshot: the table's showing rows with
severity **DEBUG** even though the only severity checkboxes are
ERROR/FATAL/WARN/INFO — that's intentional today (all 4 checked = "no
severity filter", so anything, including severities with no checkbox at
all, shows through) rather than a bug, but flagging it in case it's not
the behavior you want; happy to add a DEBUG/TRACE checkbox or change that
"all checked" semantics if so.

## Found it: duplicate-record bug behind the growing freeze (v4.2, 2026-08-12)

Gal's follow-up screenshot showed the SAME `debug.log` file, but the
"matching records" count had climbed from 155,017 to **390,172** —
between v4.1's screenshot and this one, the total went up by roughly
2.5x for a file that should only ever contribute one fixed number of
records. That growth pattern was the real clue v4.1 was missing.

**Root cause, found in `_vendored_ingestion/normalizer.py`:** every
normalized record was getting `id=str(uuid.uuid4())` — a fresh random id
on every single call, with no relationship to the record's file, line,
or content. `LogStore.insert()`'s `INSERT OR IGNORE ... WHERE id = ?`
(and `SearchService.add_records()`'s own docstring, which explicitly
promises "re-adding the same file twice ... is a safe no-op") both
depend on `id` being *stable* across repeat ingests of the same file —
random ids defeated that silently, every time. So when Gal saw "Not
Responding" and reasonably tried adding the file again, that retry
didn't get deduped at all: it added a full second copy of every record.
A third attempt would add a third copy. This is very likely why v4.1's
report said "still reproducing" — not because the earlier fixes didn't
work, but because the dataset kept roughly doubling with every retry,
each one a genuinely larger and larger amount of real work, on top of a
database that already had duplicate copies of the same 150,000+ records
sitting in it.

**Existing test coverage had a blind spot that let this ship**: there
was already a test named `test_add_records_is_a_dedup_safe_noop_on_replay`
that passed — but it called `ingest_file()` once and passed the *same*
Python object list into `add_records()` twice, which trivially "dedupes"
regardless of whether id generation is random, since it's literally the
same objects both times. It never actually called `ingest_file()` a
*second, independent* time — the one thing a real "drop the same file in
twice" does. That gap is now closed (see below).

**Fix:** `id` is now `hashlib.sha256(f"{source}:{byte_offset}:{line_number}")`
instead of a random uuid4 — deterministic, so the exact same file
produces the exact same ids no matter how many times it's ingested,
which is what makes `INSERT OR IGNORE` actually dedupe as both downstream
docstrings already claimed it did. This is a disclosed deviation from
`_vendored_ingestion/`'s byte-for-byte vendoring rule — full writeup in
that package's `__init__.py`. Verified directly:

```
First ingest:  parsed 50,000 records, 50,000 newly stored, total in db: 50,000
Second ingest (same file again): parsed 50,000 records, 0 newly stored, total in db: 50,000
Third ingest (same file again):  parsed 50,000 records, 0 newly stored, total in db: 50,000
```

Also re-benchmarked to rule out a separate scale-dependent slowdown now
that the real numbers involved are bigger than first assumed: inserting
150,000 new records into an already-large table stayed flat at ~6-6.5s
per batch whether the table already had 0, 300,000, or 750,000 rows in
it (tested up to 900,000 total) — no hidden cliff as the database grows,
confirming this really was a duplication problem, not (also) a
performance one.

**This does NOT retroactively clean up Gal's existing database** —
`~/.logscan/logscan.db` on his machine already has however many
duplicate copies accumulated from the retries so far, and this fix only
prevents *new* duplicates going forward (there's no reliable way to tell
apart "two real, coincidentally-similar records" from "one record
inserted twice" after the fact, since the old random ids gave every
duplicate its own permanent identity). Recommended: close the app,
delete `~/.logscan/logscan.db` (and `logscan.db-wal` / `logscan.db-shm`
if present), then re-add the file once with this fixed build.

**New tests (5):** `test_ingesting_the_same_file_twice_produces_identical_record_ids`,
`test_different_lines_in_the_same_file_get_different_ids`,
`test_same_line_number_in_a_different_file_gets_a_different_id` (all in
`test_ingest_pipeline.py`), plus
`test_add_records_dedupes_across_two_independent_ingest_file_calls` and
an updated docstring on the old, blind-spot-having test (in
`test_search_service.py`). Confirmed these actually catch the bug by
temporarily reverting the fix locally and watching the two dedup tests
fail exactly as expected, then re-applying it.

**Test steps:**

1. Close LogScan if it's running. Delete `~/.logscan/logscan.db` (and any
   `-wal`/`-shm` sidecar files next to it) to clear out whatever
   duplicate data accumulated from earlier retries.
2. Re-extract the redelivered zip and launch `run_app.py`.
3. Add your real file via Add Logs once. Note the exact record count Log
   Explorer reports ("Showing 2,000 of at least N matching records").
4. Add the SAME file again (deliberately re-drop or re-Browse to it).
   Confirm the count does **not** grow — N should be identical to step
   3, not roughly double.
5. Do it a third time for good measure. Confirm N still hasn't moved.
6. If the "Not Responding" freeze itself still shows up even with a
   freshly-cleared database and no duplicate retries in play, please
   send `logscan.log` from the "📂 Logs" button (see v4.1 above) — that
   would mean there's still something else going on worth digging into
   with real numbers from your machine.

## Found it for real this time: the actual freeze, with real numbers (v4.4, 2026-08-12)

Gal reported "still reproducing" again after v4.2/v4.3, then sent two real
`logscan.log` files — and this time the log had exactly what was needed to
settle it, no more guessing. Also folded into this same delivery: a real
`OverflowError` traceback Gal hit mid-ingest, a version marker so "is this
actually the build you sent me" never has to be re-diagnosed from a stale
traceback again, and a widened "Surrounding log context" panel.

### The real freeze: one commit per chunk, and each commit cost 1.6–6.5 seconds on Gal's machine

Gal's `logscan.log` showed every single `add_records` call, for every file
he ingested, taking multiple seconds:

```
add_records: stored 5000/5000 records in 2.853s
add_records: stored 5000/5000 records in 2.303s
add_records: stored 5000/5000 records in 2.113s
...  (roughly 30 more lines just like this, per ~150,000-record file)
add_records: stored 5000/5000 records in 3.403s
```

`add_logs_view.py` was calling `SearchService.add_records()` once per
5,000-record chunk (the v4/v3.1 "chunk + `processEvents()`" fix), and each
of those calls is a separate `LogStore.insert_many()` call, and
`insert_many()` commits — a real disk flush — exactly once per call. So on
this project's own dev machine (fast local disk, no antivirus), 5,000
records commit in well under a second and the chunking looks harmless. On
Gal's real Windows machine, that same single commit took 1.6 to 6.5
**seconds**, roughly 30 times in a row for one ~150,000-record file — 30
multi-second stalls back to back is exactly what Windows was flagging
"Not Responding" for, and exactly what "UI is stuck several seconds" was
describing. This is almost certainly the true explanation for every
"still reproducing" report since v4: the growing-duplicate-count bug
(v4.2) was real and worth fixing, but this chunk-commit cost was
independently freezing the app on every single ingest, duplicates or not.

The good news buried in that same log: the v4.2 dedup fix is confirmed
working correctly on Gal's real machine, with real numbers. Before
ingesting `debug_CM.log`, the database already had 623,065 records (left
over from earlier testing, from before the fix — this fix doesn't clean
up old duplicates, see v4.2 above); after ingesting a 155,017-record file,
the total was exactly 778,082 — `623,065 + 155,017`, precisely one clean
copy added, no duplication. So growth-across-retries is resolved; this
chunk-commit stall is a separate, second bug that was masked by the first
one dominating attention.

**Fix:** `LogStore.insert_many()` now takes optional `on_progress`/
`progress_every` parameters. `add_logs_view.py` now calls
`SearchService.add_records()` **exactly once** for the whole file (one
real commit, matching what the original v4 "batch the commit" fix always
intended), and gets responsiveness from `on_progress` firing every
`_STORE_PROGRESS_EVERY` (250) records *during* that single call —
updating the "N of M stored" label and pumping the Qt event loop, with no
extra disk flush at each checkpoint, only the one at the very end. See
`_vendored_storage/__init__.py`'s third disclosed deviation and
`add_logs_view.py`'s `_STORE_PROGRESS_EVERY` comment for the full
writeup.

**New tests (7):** `test_on_progress_fires_at_every_checkpoint_and_a_final_call_with_the_true_total`,
`test_on_progress_final_call_is_not_duplicated_when_total_lands_on_a_checkpoint`,
`test_insert_many_with_on_progress_still_commits_exactly_once` (the single
most important one — proves progress reporting can never bring back
one-commit-per-chunk), `test_on_progress_defaulting_to_none_is_unaffected`
(all in `test_store_batched_insert.py`), plus
`test_a_file_bigger_than_one_progress_checkpoint_lands_every_record_in_search_service`
(renamed/updated in `test_add_logs.py`) and two more covering the
`_on_worker_finished` defensive fix below.

### A real crash: `OverflowError` mid-ingest

Gal also hit this traceback while adding a file:

```
OverflowError: Python int too large to convert to SQLite INTEGER
```

from `LogStore.insert()`, storing one record whose `file_offset`/
`line_number` fell outside SQLite's signed-64-bit `INTEGER` range. That
exception used to propagate all the way up through `insert_many()` →
`add_records()` → `_on_worker_finished()` — crashing out of that Qt slot
entirely, which meant: **none** of that file's records got stored (not
just the one bad one), the progress bar stayed stuck on "Saving..."
forever since `_start_next()` was never reached, and every other file
already queued behind it never got processed either. From Gal's side that
is indistinguishable from a real freeze — it only surfaced as a traceback
because it happened to print somewhere visible.

**Fix, two layers:**

1. `LogStore._insert_row()` now catches `OverflowError`/`sqlite3.Error`
   around the single INSERT, logs a warning naming the offending record
   (id/source/line), and returns `False` — treated exactly like a
   duplicate: skipped, not stored, but not fatal to the rest of the
   batch. One bad row out of tens of thousands no longer loses the whole
   file.
2. `AddLogsView._on_worker_finished()` now wraps the whole store step in
   try/except as a second, outer safety net — if *anything* still goes
   wrong storing one file, a visible red error message appears (`status_label`,
   the same mechanism already used for "file has no records"), the file
   is skipped, and — critically — `_start_next()` still runs in a
   `finally:`, so the queue keeps moving instead of getting stuck.

**New tests (6):** `test_a_record_with_an_out_of_range_file_offset_is_skipped_not_fatal`,
`test_a_record_with_an_out_of_range_line_number_is_skipped_not_fatal`,
`test_one_bad_record_in_a_batch_does_not_lose_the_good_records_around_it`,
`test_insert_many_does_not_raise_when_every_record_is_bad`,
`test_a_skipped_bad_record_logs_a_warning_identifying_it` (all new file,
`test_store_overflow_handling.py`), plus
`test_a_storage_failure_on_one_file_still_lets_the_next_queued_file_process`
(`test_add_logs.py`) — deliberately reproduces the exact traceback via a
monkeypatched `add_records()` that raises `OverflowError` on the first
call, then confirms a second, good file dropped afterward still gets
processed (proving the queue doesn't get permanently stuck) and the
failure surfaces as a visible error rather than a silent freeze.

### Version marker, so "which build is this" never needs re-diagnosing

Both bugs above were found partly *because* Gal's traceback showed code
(`insert_many`'s old one-commit-per-row loop; `_on_worker_finished`'s old
unchunked `add_records` call) that no longer existed in the fixes already
sent to him — strong evidence he was, at some point in this thread,
running a stale copy, with no way for either of us to tell just from a
screenshot. The window title now reads **"LogScan v{version}"** (e.g.
"LogScan v4.4.0"), the status bar shows the version + build date, and
`logscan.log`'s very first line now logs it too. Bump `__version__` in
`logscan_desktop_app/__init__.py` on every future delivered zip.

### Context panel widened (AC per Gal: "fix the surrounding lines context
window and make more wider")

`ContextLinesPanel` (the "Surrounding log context" box under a record's
detail — shared by Log Explorer and Issues, hence "showing in every tab")
now: explicitly requests a horizontal Expanding size policy on both
itself and its inner `QTextEdit` (belt-and-suspenders — measured the
underlying layout as already computing full width correctly in this
project's own headless testing, but this removes any dependency on
Qt/theme defaults behaving the same way on Gal's Windows machine), and
its collapsed height roughly doubled (90px → 180px, ~3-4 visible lines →
~7-8) so meaningfully more context is visible before needing "Show more".
Existing `test_context_lines.py` tests reference `ContextLinesPanel.
COLLAPSED_HEIGHT` rather than a hardcoded number, so they cover the new
value automatically.

**Test steps (all four fixes above):**

1. Close LogScan if it's running. Re-extract this zip fresh — **into a
   new/empty folder, not merged on top of the old one** — and launch
   `run_app.py`.
2. Confirm the window title bar reads "LogScan v4.4.0" (or whatever
   `__version__` is by the time you read this) — if it still just says
   "LogScan" with no version, you're running an old build; delete it and
   re-extract.
3. Add a large real log file via Add Logs (ideally the same
   50MB-ish file from before). Watch the "Saving... N of M stored"
   label — it should update smoothly and frequently rather than jumping
   in big chunks with multi-second gaps, and the window should not show
   "(Not Responding)" at any point.
4. Click a row with a stack trace, expand "Surrounding log context" —
   confirm the box now shows noticeably more lines before needing "Show
   more", and spans the full width of the detail panel.
5. When it's done, send `logscan.log` (via the "📂 Logs" button) again if
   you have a moment — every `add_records:` line should now be well
   under a second (there's exactly one, for the whole file, instead of
   ~30), which is the number that will directly confirm this fix landed
   on your machine.
6. If you still have leftover duplicate data from earlier testing (the
   v4.2 section above explains why this fix can't clean that up
   automatically), consider closing the app and deleting
   `~/.logscan/logscan.db` (+ `-wal`/`-shm`) once, then re-adding your
   files fresh, for a clean baseline going forward.

## Black rendering bug: search box + Source filter label (v4.5, 2026-08-12)

Gal sent a screenshot showing two visual bugs in Log Explorer: the
"Query:" search box rendering with a black background instead of white,
and a black block partially covering the "Source" filter section's
label.

**Root cause, both bugs, same underlying gap:** `theme.py` builds this
app's entire QSS stylesheet, and every widget type the app uses gets an
explicit rule — except `QLineEdit` and `QScrollArea`, which had never
been styled at all (confirmed with a full read of the file plus a
case-insensitive search for every widget type and every dark color).
Every OTHER unstyled-widget type happens not to be used directly on
screen (or is covered indirectly), so this had never surfaced before.
Any widget theme.py doesn't style falls back to the OS/Qt default
palette instead of this app's light theme — which was rendering as
black on Gal's machine.

- **Search box:** it's a plain `QLineEdit` (objectName `explorer-search`)
  with no styling of its own, so it fell back to that default (black)
  palette instead of matching every other input-like widget in the app.
- **"Source" black block:** the Source filter's checkbox list lives in a
  `QScrollArea` (also never styled) — but the deeper issue was structural:
  the ENTIRE `QGroupBox("Source")`, including its own title text, was
  being used as the scroll area's content widget (`explorer_view.py`'s
  `_build_filter_panel()`), so the group box's title was painted *inside*
  the (wrongly dark) scroll viewport instead of on the group box's own
  always-visible frame — the dark viewport background visually swallowed
  part of the "Source" text right at that boundary.

**Fix, two layers:**

1. `theme.py` now has explicit `QLineEdit` (+ `:focus` + `:disabled`)
   and `QScrollArea` rules — white background, matching border/radius,
   proper text-selection color — so this can't recur for any current or
   future text field or scroll area in the app, not just these two.
2. `explorer_view.py`'s `_build_filter_panel()` was also restructured so
   the "Source" `QGroupBox` (title included) is no longer inside the
   scroll area at all — only a plain content widget holding the checkbox
   list is. The title is now always painted by the group box's own
   frame, exactly like "Severity" and "Tags" above/below it, regardless
   of the scroll area's styling.

Verified by actually rendering the widgets headlessly and sampling real
pixel colors (not just reading the stylesheet source) — the search box's
background sampled as a light color, and a grid scan of the whole filter
panel found zero near-black pixels, both before vs. after confirmed by
rebuilding the same check against the old code.

I also want to flag directly: I could not find any code path where the
query box was non-editable or where typing a new query would fail to
re-run the search — `search_box.returnPressed` is wired to `_run_search()`
exactly as it always has been, and this is already covered by existing
passing tests (`test_explorer_search_...` in `test_add_logs.py`, and the
filter tests in `test_explorer_filters.py`). My read is that the black
background made the box look broken/uneditable, and fixing the color
should resolve that. If you still can't type a new query into it after
this update, please let me know exactly what happens (nothing appears as
you type? the search doesn't re-run on Enter? something else?) so I can
dig into that specifically rather than guessing further.

**Test steps:**

1. Re-extract this zip fresh and launch `run_app.py`. Confirm the title
   bar reads "LogScan v4.5.0".
2. Add a real log file via Add Logs, then go to Log Explorer.
3. Look at the "Query:" box — it should have a plain white background
   with dark, readable text, matching the "since"/"until" fields below
   it in the filter panel.
4. Look at the "Source" section in the left filter panel — the "Source"
   label and the checkbox list beneath it should both be clearly
   readable on a white background, with no dark/black block anywhere.
5. Click into the Query box, select all the text (Ctrl+A) and type a
   new query, e.g. `severity:ERROR` — confirm the text is fully visible
   as you type (readable dark text on white, not white-on-black or
   invisible), and press Enter to confirm the results actually re-filter.
6. If anything still looks off, a fresh screenshot would help — please
   include a small close-up crop of just the affected area if possible.

## Cancel during storing, then moving storing off the UI thread entirely (v4.6/v4.7, 2026-08-12)

Two more rounds the same day, both from real `logscan.log` files Gal sent,
both about the STORE step specifically (writing already-parsed records
into `SearchService`) — v4.4 above had already fixed the *number* of
commits (down from ~30 per file to exactly 1), but that one commit was
still happening synchronously, on the UI thread, in both of these rounds.

### v4.6: a 4.5-minute store with no way to cancel it

Gal's next `logscan.log` showed a single very large file — 208MB,
1,033,152 records — taking **4.5 minutes** (270.281s) just for the store
step, after parsing had already finished. Cancel was completely disabled
during that phase — a deliberate decision from earlier in the project
("there's no in-flight IngestWorker to cancel any more, only the fast
store step remains"), which stopped being true the moment "the fast store
step" turned out to sometimes take 4.5 minutes. The same log also
confirmed the OverflowError fix from v4.4 working correctly in production
(2 bad records skipped, the other 1,033,150 stored fine).

**Fix:** `LogStore.insert_many()` gained a `should_cancel` parameter
(fourth disclosed deviation in `_vendored_storage/__init__.py`), checked
at the same checkpoints as `on_progress`. Clicking Cancel during storing
now stops the loop and commits whatever was already inserted — **kept,
not rolled back** (throwing away minutes of real work would be worse than
a partially-stored file, and the existing id-based dedup means re-adding
the same file later only picks up what didn't make it in yet).

### v4.7: "UI still laggy while importing several logs files"

Before v4.6 could even be delivered, Gal sent a third `logscan.log`
(reporting continued lag while importing a whole folder of files at
once) that made clear a cancel button, on its own, wasn't going to be
enough. Most of that log was actually from a build *before* v4.4 (no
version marker, the old 30-commits-per-file pattern) — but after Gal
restarted into a confirmed v4.4.0 build partway through the same log
file, a batch of about 30 mixed files (small Office/Excel diagnostic
logs up to a 20MB WINWORD log) showed the real, remaining problem:

```
19:27:53  Ingest finished: ...Primary...907153000....log -- 21830 records
19:28:02  Stored 21830 records for Primary...907153000....log      <- 9s store
19:28:08  Ingest finished: ...Primary...437314200....log -- 21704 records
19:28:15  Stored 21704 records for Primary...437314200....log      <- 7s store
19:28:41  Ingest finished: ...Primary...407044900....log -- 53097 records
19:29:08  Stored 53097 records for Primary...407044900....log      <- 27s store
```

Every one of these already reflects v4.4's fix — exactly ONE commit per
file, not 30 — and yet each file's own single commit still took anywhere
from a few seconds up to ~27 seconds on Gal's machine (his disk is
roughly an order of magnitude slower than this project's own dev
sandbox). With roughly a dozen files like this in one batch, that's
close to two minutes of real, individually-explicable-but-cumulatively-
"still laggy" stalling, even though no single file looked catastrophic.

**Root cause:** `on_progress` (v4.4) pumps `QApplication.processEvents()`
*during* the insert loop, which is exactly why typing/clicking still
worked throughout — but the actual disk flush (`commit()`, called once
after the loop) is a single atomic syscall with no checkpoint inside it
to pump from. However fast or slow the checkpoints are, that one commit
always blocks the UI thread for its own full duration, with nothing able
to run alongside it.

**Fix:** the store step now runs on its own background thread
(`StoreWorker`, new file `store_worker.py`), mirroring `IngestWorker`
exactly the same way parsing already did in v3.1. Its `commit()` blocking
that thread no longer blocks the UI thread at all — this is the first fix
in this whole chain that actually *removes* the stall instead of shrinking
or explaining it. The one real wrinkle: SQLite connections are
thread-affine, so `StoreWorker` can't reuse `AddLogsView`'s existing
`search_service` connection — it opens its own connection to the same
on-disk file instead (safe because of WAL mode plus the queue only ever
running one file's store at a time; see `store_worker.py`'s own module
docstring for the full reasoning). `search_service.db_path == ":memory:"`
(this project's own test suite only — never production) still falls back
to the old synchronous-on-the-UI-thread approach, since a worker thread's
own `":memory:"` connection would be a totally separate, empty database
no other connection could ever see.

**New tests (7, `test_add_logs.py` + new `test_store_worker.py`):**
`test_clicking_cancel_mid_store_stops_early_keeps_partial_records_and_shows_a_cancelled_message`
(v4.6's cancel fix, `test_add_logs.py`);
`test_ingest_paths_with_a_real_file_backed_db_actually_uses_a_background_store_worker`
(proves the real production path — not the `":memory:"` fallback — is
what actually runs, via a spy subclass rather than a timing-dependent
poll);
`test_main_window_closes_by_cancelling_and_waiting_for_an_in_flight_store_worker`
(closeEvent()'s new branch, distinct from the existing ":memory:"-only
"refuse to close" test right above it); and in the new
`test_store_worker.py`, run against a REAL on-disk database (not
`:memory:`, deliberately — the whole point of these tests):
`test_store_worker_persists_records_visible_from_a_separate_connection`
(the single most important one — proves a totally separate `SearchService`
reading the same file afterward sees every committed record, which is
the actual point of moving to a background thread with its own
connection), `test_store_worker_reports_progress_with_increasing_counts_and_a_final_total`,
`test_store_worker_can_be_cancelled_and_keeps_partial_progress_committed`,
`test_store_worker_emits_error_signal_instead_of_crashing_when_storing_fails`.

**Test steps:**

1. Close LogScan if it's running. Re-extract this zip fresh — into a
   new/empty folder — and launch `run_app.py`. Confirm the title bar
   reads "LogScan v4.7.0". You do **not** need to delete any existing
   `.db` files for this update — the schema hasn't changed, only where
   the storing work happens.
2. Add a large real log file via Add Logs (ideally the same one that took
   4.5 minutes before). Watch the "Saving… N of M stored" label — it
   should update smoothly throughout, and you should be able to switch to
   Log Explorer, type in the query box, resize the window, etc. *while
   storing is still in progress* (this is the part that wasn't possible
   before v4.7 even with v4.6's cancel button).
3. While that large file is still saving, click **Cancel**. Confirm the
   progress row disappears within a second or two, and a status message
   (amber-colored) says the file was cancelled partway through with
   records already stored kept, not rolled back.
4. Drop a whole folder's worth of files at once (the more the better —
   this is exactly the "several logs files" scenario that prompted this
   fix). Confirm the app stays smoothly responsive the entire time each
   file is being saved, not just between files.
5. When it's done, send `logscan.log` again — look for lines like
   `Stored N records for <file> in X.XXs (background thread)`. The
   `(background thread)` suffix is new in v4.7 and confirms this fix is
   actually active; its absence would mean the ":memory:" fallback ran
   instead, which should never happen outside this project's own tests.
6. Close the app while a file is still mid-save (or mid-parse) and
   confirm it closes cleanly within a few seconds rather than hanging or
   crashing with a "QThread: Destroyed while thread is still running"
   error.

## Real Issues + Alert Center data (v4.8, 2026-08-12)

**Why:** After v4.7 shipped (the store-worker/UI-responsiveness fix),
Gal asked "any other tasks can be finished today?" and chose "Both Issues
+ Alert Center" from the remaining backlog gaps. US-09 (error
clustering), US-10 (frequency/spike detection), and US-11 (severity
scoring & ranking) were each already built and independently tested as
their own standalone packages (`logscan_detection`, `logscan_anomaly`,
`logscan_ranking`) — but nothing in the desktop app had ever actually
called any of them. `main_window.py` constructed `IssuesView()` and
`AlertsView()` with no arguments at all; both views showed nothing but
`sample_data.py`'s fixed placeholder numbers, regardless of what had
actually been ingested. This was the last "still placeholder" gap left
over from US-13's original shell (Log Explorer closed the same gap for
itself back in US-14).

**What changed:**

1. **Vendored the three detection packages** the same way
   `_vendored_ingestion`/`_vendored_storage`/`_vendored_query` already
   are — `_vendored_detection/` (US-09), `_vendored_anomaly/` (US-10),
   `_vendored_ranking/` (US-11) — so this app stays one self-contained
   zip. All three are byte-for-byte copies of their source packages; no
   disclosed deviations were needed (see each package's own
   `__init__.py`).
2. **`search_service.py`: new `records_for_detection()`.** Unlike
   `search()` (a user-narrowed page of results, capped at
   `MAX_RESULTS`=2,000), clustering/ranking/spike-detection need to see
   as much of the real dataset as possible — under-sampling would
   silently under-count occurrences and under-detect spikes. This has
   its own, much larger cap, `DETECTION_MAX_RECORDS` (200,000), timed
   and justified against the three real detection packages directly
   (see `test_detection_service.py`'s perf test). A truncated result is
   never silent — `records_for_detection()` reports whether it hit the
   cap, and both views surface that in their subtitle.
3. **New `detection_service.py`: `DetectionService`.** The Issues/Alert
   Center analogue of `SearchService` — reads real records back out of
   the exact same database `AddLogsView` already writes to, adapts them
   into the plain objects the three vendored packages duck-type against
   (`DetectionRecord` — same adapter pattern as `explorer_view.py`'s own
   `_DisplayRow`), and exposes `ranked_issues()` (US-09 clustering → US-11
   ranking) and `active_alerts()` (US-10 spike detection). Only
   ERROR/FATAL records feed either pipeline — matches US-09 AC1's own
   "errors/exceptions" wording and keeps "error volume spike" about
   actual errors, not WARN/INFO noise.
4. **`issues_view.py` rewritten.** Once the shared `SearchService` has at
   least one real record, shows the real ranked issue list (worst/
   most-important first): severity badge, error type (or the raw message
   when no exception type could be extracted), occurrence count, and
   US-11's score. Clicking a row opens the same detail panel as before,
   now populated from one real representative occurrence (a real source
   path with working Open-file/Copy-path buttons, a real stack trace when
   one exists, and real surrounding context lines via
   `SearchService.context_lines()`) instead of synthetic sample text.
   Before any real data exists, it still shows the exact same US-13
   placeholder sample as before — nothing regressed for a fresh install.
5. **`alerts_view.py` rewritten.** Same real/placeholder split, showing
   one row per currently-detected volume-spike burst (source, ratio vs.
   baseline, error count, and the burst's time window). Every real alert
   shown here is "Triggered" — there is no persisted
   Triggered → Acknowledged → Resolved lifecycle yet (that, plus the
   Threshold / New error type / Absence rule types, is US-16's own
   rule-engine work, still not built; this story closes the gap for
   volume-spike detection specifically).
6. **Both views auto-refresh** via `IngestedStore.resultsChanged` — the
   same signal `ExplorerView` already used for its own real-data
   refresh — so finishing a new file in Add Logs updates Issues and
   Alert Center immediately, with no manual refresh action needed.
7. **`main_window.py`** now constructs one `DetectionService` (wrapping
   the same `search_service`) and passes it, plus `search_service` and
   `ingested_store`, into both `IssuesView` and `AlertsView`.

**Known limitation, disclosed rather than silently shipped:** the
sidebar's own nav badges (`Issues (107)`, `Alert Center (2)`) still show
US-13's static placeholder numbers — only the views' own titles/lists
show real, live counts once data exists. Making the sidebar badges
dynamic too is straightforward follow-up work, just not done in this
pass; flagged again under "Not yet in scope" below so it isn't lost.

**New/changed tests:** 8 new in `test_detection_service.py` (clustering
groups repeated real errors into one issue and ranks a 5-occurrence
cluster above a 1-occurrence one; non-ERROR/FATAL records are correctly
excluded; a real detected volume spike against real ingested records,
and the no-spike case; `records_for_detection()`'s truncation and
severity-filter behavior; a 200,000-record perf sanity check justifying
`DETECTION_MAX_RECORDS`), 5 new in `test_issues_view.py`, 4 new in
`test_alerts_view.py`, and 1 new end-to-end test in `test_add_logs.py`
(a real file dropped through the actual production seam —
`ingest_paths()` → `StoreWorker` → `IngestedStore.resultsChanged` —
shows up as a real ranked issue in Issues and is reflected in Alert
Center, not just in Explorer). 154 tests total, all passing.

### Test steps (Gal)

1. Launch the app fresh (a new/empty `~/.logscan/logscan.db`, or delete
   that file first). Click **Issues** and **Alert Center** in the
   sidebar — both should look exactly as they did before (the same
   placeholder sample list and subtitle text), confirming nothing
   regressed for a fresh install.
2. Go to **Add Logs** and add a real log file that has at least a
   handful of repeated ERROR/exception lines (any real error.log from
   this project's own samples works well for this).
3. Once the file finishes ("Saving..." disappears from the progress
   row), click **Issues** again *without* clicking anything else first.
   The title should now read a real count (not 107), the list should
   show real error types/messages from your file with real occurrence
   counts and a numeric score, and the placeholder subtitle text should
   be gone. Click any row — the detail panel should show a real full
   file path (with working "Open file"/"Copy path" buttons), a real
   stack trace if that error had one, and real surrounding log lines
   from your actual file, not the same fixed sample text as before.
4. Click **Alert Center**. If your file has a burst of many ERROR lines
   close together in time (well above the file's own normal rate), a
   real "Error volume spike" row should appear naming the actual source
   file and a real error count/ratio. If your file's errors are spread
   out evenly, it's normal and correct to see **Alert Center (0)** with
   no rows — that's a real "no spike detected" result, not a bug (the
   subtitle will still say "Real detected volume spikes", confirming
   it's live, just with nothing currently triggering).
5. Add a second file. Both Issues and Alert Center should update
   automatically (no button to click) to reflect the combined data from
   both files.
6. (Optional, confirms the "very large file" cap is honest, not silent)
   If you have a very large file — enough real ERROR/FATAL records to
   exceed roughly 200,000 — the Issues/Alert Center subtitle should grow
   an extra sentence noting the list is "based on the most recent
   records" rather than silently showing a partial picture as if it were
   everything.

## Log Explorer UI polish + tailer crash fix (v4.9, 2026-08-13)

**Why:** Two screenshots of Log Explorer from Gal plus a follow-up
message: "need to fix the bottom windows in log explorer to be
expandable and collapsible in addition need to add option in log
explorer to chose the source logs in more convenient window in this
page", then "and need to remove thr black spot" (a black square where
the results table's row-number gutter meets the "Timestamp" column
header). Separately, Gal caught a real crash live in PyCharm's debugger
while ingesting his own real log files and shared the screenshot; that
turned out to be an unrelated but real bug in the file tailer, fixed in
the same pass since it was found mid-session.

**What changed:**

1. **Black corner-button fix (`theme.py`).** Same root cause as v4.5's
   black QLineEdit/QScrollArea bug: `QTableWidget`'s built-in "select
   all" corner button is its own separate widget type
   (`QTableCornerButton`) that `QHeaderView::section`'s styling never
   reached, so it fell back to the OS/Qt default (dark) palette instead
   of matching the header row next to it. Added a
   `QTableCornerButton::section` rule. Also added a proactive `QDialog`
   background rule alongside the new picker dialog below — a top-level
   `QDialog` isn't a child of `QMainWindow`/`#central-widget`, so it
   wouldn't have inherited that rule's background either, and would have
   been exposed to the exact same bug class the first time it was shown.
2. **Collapsible Record Detail panel (`explorer_view.py`).** Previously
   `_render_detail()` rebuilt the ENTIRE panel — including its "Record
   detail" heading — from scratch on every row click, so there was
   nothing persistent to attach a collapse toggle to. The panel is now
   split into a fixed header (heading + a "▲ Collapse"/"▼ Expand" button)
   and a separate `detail_content` widget that gets cleared/rebuilt per
   row click; collapsing only ever hides `detail_content`, never the
   header, so the header (and the way back to expanding it) is always
   visible. Clicking a new row always reopens expanded, even if the
   previous row's detail had been left collapsed — collapsing is a
   per-viewing convenience, not a setting that should silently hide the
   next record you click. The stack trace/context-lines panels' own
   individual collapse toggles are untouched — Gal specifically confirmed
   "the individual toggles work fine", this only adds a way to collapse
   the whole panel at once.
3. **"Choose sources..." popup dialog (`explorer_view.py`).** The old
   inline Source filter was a `QScrollArea` capped at 140px tall, with
   every checkbox label truncated to just the file's basename (the real
   pain point in Gal's screenshot — dozens of `Primary...log` diagnostic
   files with no way to tell them apart without hovering each one). It's
   replaced with a one-line summary label ("All 12 sources" / "3 of 12
   selected") plus a "Choose sources..." button that opens a new
   `SourcePickerDialog`: a full-size window listing every source's full
   path (as a tooltip) with its basename as the label, a search box that
   live-filters the list, and Select all/Clear buttons that only affect
   the currently-filtered (visible) checkboxes. Selection state moved
   from a `Dict[str, QCheckBox]` (`_source_checks`) to a plain
   `_selected_sources: set` that survives across search reruns
   independently of any checkbox widget, since the dialog's own
   checkboxes are thrown away when it closes.
4. **Real crash fix, unrelated to the UI work above: `_vendored_ingestion/watcher.py`.**
   Gal's debugger screenshot showed `f.readline()` raising
   `OSError: [Errno 22] Invalid argument` reading a file under a
   OneDrive-synced folder — almost certainly a Windows/OneDrive "Files
   On-Demand" quirk where a cloud-placeholder file that isn't fully
   hydrated locally yet can briefly fail a read with EINVAL, even though
   `open()`/`stat()` on it succeed fine. Nothing in `_drain()` caught
   `OSError` at all (every OTHER failure mode here — missing file,
   permission denied, rotation — already warns instead of crashing), so
   this broke `ingest_file()`'s own documented "never raises" promise.
   Fixed by catching `OSError` around the read loop, reporting it via the
   existing `on_warning()` mechanism, and discarding the stale handle so
   the next poll/reopen starts fresh. Applied to the canonical source
   (`logscan_ingestion/logscan_ingestion/watcher.py`, this app's separate
   standalone US-05 delivery) and re-vendored byte-for-byte into this
   app, per this module's existing "stay identical" convention — see
   `claude/us-05-ingestion-module-notes.md` in the project for the full
   writeup.

**New/changed tests:** 4 new in `test_explorer_filters.py` (source picker
dialog search/select-all/clear behavior, choosing sources via the dialog
updates the summary label and narrows results, detail panel collapse
button hides content but keeps the header visible, selecting a new row
always reopens a collapsed panel) plus the existing source-checkbox test
rewritten against the new `_selected_sources` API; 1 new in
`test_ingest_pipeline.py` confirming `ingest_file()` itself survives a
transient `readline()` `OSError` without crashing or losing data on
retry; 1 new in `logscan_ingestion/tests/test_watcher.py` (separate
standalone US-05 package) covering the same fix at its source. 159 tests
total in this app's own suite, all passing (plus 7/7 in the standalone
`logscan_ingestion` package).

### Test steps (Gal)

1. **Black corner spot:** Launch the app, go to Log Explorer with some
   real data ingested. Look at the top-left corner of the results table,
   where the row numbers would meet the "Timestamp" column header —
   confirm it's now a light gray matching the rest of the header row, not
   a black square.
2. **Collapsible detail panel:** Click any row in the results table so
   the Record detail panel opens at the bottom. Confirm you see a
   "▲ Collapse" button next to the "Record detail" heading. Click it —
   confirm the fields/source path/stack trace/context lines all hide, but
   the "Record detail" heading and now-"▼ Expand" button stay visible.
   Click "▼ Expand" — confirm everything reappears. With the panel
   collapsed, click a *different* row — confirm the panel automatically
   reopens expanded for the new row (it should never stay collapsed and
   hide a row you just clicked).
3. **Choose sources dialog:** In the Source filter section of the left
   sidebar, confirm you now see a one-line summary ("All N sources") and
   a "Choose sources..." button instead of a checkbox list. Click the
   button — a dialog should open showing every ingested source's full
   file name (hover one to confirm the tooltip shows the full path). Type
   part of a filename into the search box at the top — confirm the list
   filters live. Click "Clear" — confirm only the currently-filtered
   (visible) checkboxes get unchecked, not ones hidden by your search
   term. Clear the search box, click "Select all", then click "OK" —
   confirm the summary label updates and the results table reflects your
   selection. Reopen the dialog — confirm it remembers your last
   selection.
4. **Tailer crash fix (harder to trigger manually):** this fix guards
   against a transient OS-level read error that's hard to force on
   purpose outside of a real OneDrive sync race — the practical
   confirmation is that this class of file (large files under your
   `OneDrive\Desktop\Scan_logs\...` folder) can now be added via Add Logs
   without the app becoming unresponsive or PyCharm's debugger stopping
   on an unhandled exception the way it did before. If you do hit it
   again, the Add Logs screen should show a clear "error reading from
   source file" message for that specific file rather than the app
   hanging — re-adding the same file afterward should work normally once
   Windows/OneDrive has finished syncing it locally.

## Issues/Alert Center rebuild cost cut in half (v4.9.1, 2026-08-13)

**Why:** Right after v4.9.0 shipped, Gal reported "again UI stall" with a
screenshot showing "LogScan v4.8.0 (Not Responding)" in the Windows title
bar and a real `logscan.log` from that same session. That log showed a
big batch import (~30 OneDrive diagnostic files, several finishing within
the same second) followed by a single 208MB/1,033,152-record file.

**Root cause found:** `ExplorerView`, `IssuesView`, and `AlertsView` are
all wired to the same `IngestedStore.resultsChanged` signal, and each
does a full synchronous rebuild on every single emission -- one emission
per file finishing storing. Worse, `IssuesView`'s `ranked_issues()` and
`AlertsView`'s `active_alerts()` each independently call
`DetectionService._detection_records()`, which was re-fetching up to
`DETECTION_MAX_RECORDS` (200,000) full rows from SQLite and converting
each to a `DetectionRecord` -- twice, for the exact same underlying data,
every time. A big batch import means many back-to-back bursts of that,
each burst touching up to 400,000+ rows across the two detection calls
plus Explorer's own rebuild, with no gap wide enough for a repaint --
exactly what "Not Responding" means.

**What changed:** `DetectionService` now caches its `_detection_records()`
result, keyed by a cheap `SearchService.count()` check (a single
`SELECT COUNT(*)`, far cheaper than re-fetching and re-converting 200,000
full rows). Since `ranked_issues()` and `active_alerts()` are both called
from the same rebuild cycle with no new data in between, this collapses
their combined cost from two full 200K-row fetches down to one. The
cache is never stale: `count()` changes the instant any new record is
stored, which forces an immediate refetch on the next call.

**What did NOT change, and why:** the deeper issue -- a large batch
import firing `resultsChanged` once per file, triggering that many
separate full rebuilds in the first place, rather than coalescing into
one rebuild after a burst of files -- is still there; this fix only cuts
the cost of EACH rebuild roughly in half, it doesn't reduce how many of
them happen during a big batch. A first attempt at fixing that layer too
(debouncing `IngestedStore.resultsChanged` behind a short `QTimer` so a
burst of files collapses into one emission) was tried in this same
session and reverted before shipping: it broke the assumption several
existing tests (and, on reflection, the real UI) depend on --
`IngestedStore.has_any_records()` being true immediately implies the
views have already rebuilt to reflect it -- causing `ExplorerView` to
briefly show stale/placeholder data right after a file finished, and
also produced a hard segfault in the test suite (most likely a `QTimer`
outliving the widget it was meant to update during test teardown). Rather
than rush a partially-verified fix with a real crash risk into a shipped
build, it was reverted and this smaller, fully-safe fix shipped instead.
Coalescing rebuilds during a batch import is flagged as real follow-up
work -- see `claude/us-05-ingestion-module-notes.md` in the project for
the full writeup of what was tried and why, so a future session doesn't
have to rediscover the same dead end.

**New/changed tests:** 2 new in `test_detection_service.py` --
`ranked_issues()` immediately followed by `active_alerts()` makes exactly
one `records_for_detection()` call, not two; the cache correctly
refreshes (doesn't serve stale data) once new records are stored in
between two `ranked_issues()` calls. 161 tests total, all passing.

### Test steps (Gal)

This fix reduces HOW MUCH work each rebuild does, not how often rebuilds
happen -- so it won't fully eliminate slowness during a very large batch
import on its own, but Issues/Alert Center should feel noticeably lighter
during and after one:

1. Ingest a batch of several real log files one after another (Add Logs,
   select multiple files at once, or drag several in). Watch the Issues
   and Alert Center views (switch to one of them partway through if you
   like) -- they should still update as files finish, without a
   significantly longer stall than Log Explorer itself experiences at the
   same time.
2. If you still see "(Not Responding)" during a genuinely huge batch (the
   kind of 30+-file, 600,000+-total-record session from this report), that's
   the known, not-yet-fixed "rebuild frequency" issue described above --
   please let me know if it's still bad enough to be disruptive, since
   that would help prioritize the coalescing follow-up.

## Root-caused the actual freeze, resizable detail panel, more black-widget fixes (v4.9.2, 2026-08-13)

**Why:** Right after v4.9.1 shipped, Gal reported "not responding again"
with a real `logscan.log`. That log traced to a single session watching
`C:/Users/galwo/AppData/Local` -- 245 files ingested, mostly small/unrelated
OS and app diagnostic logs (Excel/Word/OneNote crash logs, browser
installer logs, Python installer logs, etc). Two more real, independent
issues turned up in the same investigation: the since/until time-range
fields showing a garbled `17.209182+00:00` in two follow-up screenshots,
and (separately) a request that the Record detail panel be resizable, not
just collapsible, after a third screenshot showed its "Surrounding log
context" section running off the bottom of the window with no way to
reach the rest of it.

**Root cause #1 -- the actual freeze:** v4.9.1 only cut the COST of each
Issues/Alert Center rebuild; it explicitly left the deeper issue -- every
single file finishing ingestion firing its own full, synchronous
`ExplorerView`/`IssuesView`/`AlertsView` rebuild -- as known follow-up
work. Gal's log confirmed this is what actually matters: individual
Explorer re-render cycles were logged taking over 2 seconds once enough
records had accumulated, because `_run_search()` re-fetches and re-renders
the ENTIRE current result set every time, not just the newly-finished
file's rows. 245 files, each triggering that full rebuild before the next
queued file even starts, is easily minutes of blocked main thread.

**What changed:** `IngestedStore.add_result()` now throttles its own
`resultsChanged` emission to at most once per 0.3s of wall-clock time,
using a plain `time.monotonic()` check made synchronously at call time --
deliberately NOT a `QTimer`, after v4.9.1's QTimer-based debounce attempt
broke a production assumption and caused a real segfault in test teardown
(see that section above). The very first-ever emission always fires
immediately (so a single dropped file still feels instant), and
`AddLogsView._finish_file()` now passes `force_notify=True` whenever its
own queue is empty at that point -- so a batch import's last file always
forces a real rebuild, and Explorer/Issues/Alert Center never end up
showing a throttled-away, stale mid-batch state once everything has
actually finished.

**Root cause #2 -- the garbled since/until fields:** `_preset_bounds()`
(the "Last 1 hour"/"Last 24 hours"/"Last 7 days" combo) anchors on the
latest stored record's own timestamp, which can carry real sub-second
precision. Plain `.isoformat()` on that renders e.g.
`"2026-08-12T14:52:17.209182+00:00"` -- 32 characters, far wider than the
since/until boxes. `QLineEdit.setText()` always leaves the cursor at the
END of the new text, and Qt scrolls a line edit to keep the cursor
visible, so Gal was seeing only the tail -- `"17.209182+00:00"` -- with
nothing indicating it was cut off. Fixed two ways: `_preset_bounds()` now
rounds to the minute at the source (since floors, until ceils -- ceiling
matters, flooring the upper bound would silently exclude real records,
which is exactly what caught this in testing), and `_set_time_range()`
now formats through a new `_format_time_for_field()` helper for display
regardless of which caller set the range -- this also covers
`histogram_widget.py`'s drag-to-zoom, which builds since/until from real
bucket-boundary arithmetic and is just as capable of landing on a
fractional second.

**Root cause #3 -- resizable detail panel:** the Record detail panel
(v4.9's collapse toggle) previously took exactly its natural content
height with no user control -- a long "Surrounding log context" had
nowhere to go but off the bottom of the window. The results table and
detail panel now live in a real `QSplitter` (vertical, not collapsible to
zero by dragging) so Gal can resize how much room each gets, and
`detail_content` now lives inside a `QScrollArea` so content taller than
whatever space it's given scrolls internally instead of being clipped by
the window edge, regardless of how the splitter is set. The collapse
toggle is unchanged in behavior, just re-targeted at the new scroll area.

**Also fixed proactively (same "unstyled widget renders in the OS's dark
palette" bug class as the corner-button/QLineEdit/QScrollArea/QDialog
fixes in v4.5 and v4.9):** `QScrollBar` (Log Explorer's results table
grows a real vertical scrollbar once there are enough rows -- Gal's two
screenshots this round showed a new black bar below the last visible row,
distinct from the already-fixed corner button) and `QSplitter::handle`
(new in this release, styled before it could ever ship unstyled).

**Not a new bug -- confirms an earlier fix is working:** a fourth
screenshot showed `Couldn't add debug.log: error reading from source file
([Errno 22] Invalid argument) -- will retry`. This is v4.9's own tailer
crash fix operating exactly as designed: OneDrive was almost certainly
mid-sync on that file when LogScan's watcher polled it, hit a transient
read error, and -- instead of crashing the whole app like it would have
before that fix -- showed this warning and will pick it back up on its
next poll. No code change needed here; flagging it so it's not mistaken
for a new problem next time it shows up.

**Also worth noting -- not a bug:** the same screenshots showed a query of
`error + warn` returning 0/0 matches. `+` isn't a supported query operator
yet (that's US-23, still backlog, added this session) -- typed literally,
it searches for the literal text `"error + warn"`, which understandably
matches nothing. Until US-23 ships, combine severities via the Severity
checkboxes (already OR'd together) rather than typing `+`, or use
`severity:ERROR OR severity:WARN` in the query box, which the current
query language already supports.

**New/changed tests:** 4 new in `test_ingested_store.py` (new file) --
first-ever `add_result()` always emits immediately; a rapid burst of 20
calls collapses into far fewer than 20 emissions while still storing all
20 results in order; `force_notify=True` always emits even mid-throttle;
results stay correctly ordered regardless of throttling. 1 new in
`test_explorer_filters.py` -- since/until fields never show a `.` (sub-
second precision) or an over-long value after a preset is applied. 1 new
in `test_explorer_filters.py` -- the results/detail panel splitter exists,
is vertical, isn't collapsible-to-zero, and the detail panel's content
lives in a resizable `QScrollArea`. 2 existing collapse-toggle tests
updated to check the new `detail_scroll` (not `detail_content`) visibility
target, matching the refactor. 167 tests total, all passing.

### Test steps (Gal)

1. **The freeze fix:** point Add Logs at a large, messy folder again (the
   kind of 200+-file `AppData\Local`-style batch from this report) and
   watch the title bar. It should no longer read "(Not Responding)" for
   any sustained stretch -- some slowness during a very large batch is
   still expected (that's real work happening), but the UI should stay
   responsive to clicks/typing throughout, and the final state (once the
   batch finishes) should always show everything that was ingested, not a
   stale mid-batch snapshot.
2. **Since/until display:** in Log Explorer, pick "Last 1 hour" (or 24
   hours/7 days) from the Time range dropdown. The since/until boxes
   should show a short, readable value like `2026-08-12T14:52+00:00` --
   never a truncated-looking fragment like `17.209182+00:00`.
3. **Resizable detail panel:** click any row to open Record detail, then
   look for a thin draggable handle between the results table and the
   detail panel -- drag it up to give the detail panel more room. With a
   record that has a long "Surrounding log context", confirm the content
   now scrolls within the panel (a scrollbar appears) instead of running
   off the bottom of the window. Confirm Collapse/Expand still works as
   before.
4. **Scrollbar/splitter styling:** with the detail panel resized larger
   and/or a table with enough rows to need a scrollbar, confirm both the
   results table's scrollbar and the new drag handle between the table and
   detail panel render in light theme colors, never solid black.
5. Re-run the full suite: `python -m pytest tests/ -v` -- 167 tests should
   pass (up from 161 in v4.9.1).

## Search still slow at multi-million-row scale: two real fixes, one honest limitation (v4.9.3, 2026-08-13)

**Why:** Right after v4.9.2 shipped, Gal reported "not responding again" a
third time, with four more real `logscan.log` files spanning one long
session. That session grew the database to roughly 2.8 million total
records (adding a second 1,033,152-record `setupactUpgrade.log`, on top of
everything already stored). Two distinct, real slow-search cases showed up
in the same logs -- neither one is the batch-import-rebuild-storm pattern
v4.9.2 fixed; both are about a SINGLE search itself being slow once the
database is this large:

1. `search: 2000/6143 matches in 16.696s` for a bare `error` query --
   truncated (6143 total matches, only 2000 fit the page), full render
   cycle 29.379s.
2. `search: 84/84 matches in 21.033s` for a compound `skybox and JAVA`
   query with 3 sources selected -- NOT truncated (84 is nowhere near the
   2,000-row cap), logged right after a single file finished storing
   1,033,150 records in 396.6s (6.6 minutes).

**Fix #1, for case 1:** `_search()` previously fetched `limit + 1` rows to
detect truncation, then -- whenever that WAS truncated -- ran the entire
`WHERE` clause a SECOND time as a separate `SELECT COUNT(*)` just to learn
the true total. For a free-text query, that clause includes an FTS5
`MATCH`, the expensive part at real scale, evaluated twice for the price
of once. Fixed with `COUNT(*) OVER()`: the total matching row count is now
computed in the SAME query as the `LIMIT`'d `SELECT` (window functions
evaluate over the full matched set before `LIMIT` applies), so this is one
full match evaluation instead of two -- and the total is now always exact,
not the previous "at least" lower bound.

**Fix #2, for case 2:** case 2 wasn't truncated, so fix #1 alone can't
explain it -- even the OLD code only ran one query for an 84-row result.
The real culprit: `journal_mode=WAL` means every write goes to a separate
`.wal` file rather than the main database file, and SQLite's own automatic
checkpointing is "passive" (best-effort, skipped if it can't get the lock
it needs). A single ~1,000,000-record insert, on a disk this slow, can
leave a `.wal` file hundreds of MB uncheckpointed -- and every subsequent
read, no matter how few rows it ultimately returns, has to reconcile
against that whole file rather than a clean, compact database.
`add_records()` now runs `PRAGMA wal_checkpoint(TRUNCATE)` after any
insert of 50,000+ records, folding the WAL back into the main file. Small,
routine file adds are unaffected -- the threshold is well above ordinary
file sizes seen in this project's own testing, so this only spends the
extra time exactly when it's likely to matter.

**What did NOT get fixed, disclosed rather than overclaimed:** both fixes
above are real, unconditional improvements, but neither is a *guarantee*
that every search will now feel instant on Gal's machine once his database
reaches millions of rows -- like every "fast in this project's own dev
sandbox, slow on Gal's real disk" case before it (v4, v4.4, v4.6, v4.7),
this can only be truly confirmed against his own numbers on the next
round of testing. A further, larger architectural fix -- running
`search()` on a background thread the way storing already was moved in
v4.7 (`store_worker.py`), so a genuinely slow query degrades gracefully
into "still loading" instead of ever reading as "(Not Responding)" even
in the worst case -- is a real, well-scoped follow-up, not done in this
pass. `search()` still runs synchronously on the UI thread.

**New/changed tests:** 3 new in `test_search_service.py` (a truncated
search issues exactly one top-level SQL query, verified via SQLite's own
`set_trace_callback` rather than trusting the SQL source; a 60,000-record
insert triggers a WAL checkpoint, a 100-record insert does not; a
checkpoint failure never fails `add_records()` itself). 171 tests total,
all passing.

### Test steps (Gal)

1. Re-run the same kind of session that produced this report: ingest a
   very large file (500K+ records), then run a broad free-text search
   (a single common word, no filters) once storing finishes. It should
   still take real time on a database this size, but should no longer be
   roughly double what a single search alone would cost.
2. After a very large single-file import finishes, try a few different
   searches (including ones with source filters, like the `skybox and
   JAVA` case above) -- if `logscan.log` still shows multi-second
   `_run_search` warnings afterward, that's the known, not-fully-solved
   limitation described above (search itself still runs on the UI thread)
   -- worth reporting back with the real numbers either way, since that's
   exactly what will tell us whether these two fixes were enough or
   whether backgrounding search is the next real step.
3. Re-run the full suite: `python -m pytest tests/ -v` -- 171 tests should
   pass (up from 167 in v4.9.2).

## Nothing happens on launch: WAL bloat from before v4.9.3 existed (v4.9.4, 2026-08-13)

**Why:** Right after v4.9.3 shipped, Gal reported the app going
completely silent on launch -- not a crash, not an error, just no window
ever appearing. Four separate attempts, roughly 2-3 minutes apart
(19:26, 19:28, 19:29, 19:31), each producing exactly two `logscan.log`
lines ("LogScan logging started" / "LogScan v4.9.3 ... starting") and
then nothing else at all -- not even the log line a search or a detection
read would normally produce once it finishes.

Reading `~/.logscan/` directly explained why: `logscan.db` had grown to
**3.57GB** and `logscan.db-wal` (the WAL journal file) had grown to
**1.6GB** -- accumulated across the whole multi-session investigation that
led to v4.9.3, before that version's fix existed. `MainWindow.__init__()`
builds its views by reading real data back out of the database
synchronously (Explorer/Issues/Alert Center all query on startup) -- with
a WAL that large still sitting there un-checkpointed, that very first read
was taking long enough that the window never got a chance to show at all.
Not a freeze in the "responds, but slowly" sense -- an outright silence,
because nothing had rendered yet for there to be a frozen window of.

**Root cause, precisely:** v4.9.3's own WAL checkpoint
(`search_service.add_records()`, `PRAGMA wal_checkpoint(TRUNCATE)`) only
runs AFTER a single insert of 50,000+ records finishes, inside a session
that's already running. It does nothing for WAL bloat that already
existed BEFORE that session's app instance even started, and it can't run
at all if the app never gets far enough to perform an insert -- exactly
Gal's situation on each of the four attempts.

**Fix:** `_vendored_storage/schema.py`'s `connect()` -- the function every
new connection to the database goes through, called by both
`SearchService` and `StoreWorker` -- now checks the on-disk WAL file's
size immediately after opening (right after `PRAGMA journal_mode=WAL`,
before the caller ever runs a real query) and checkpoints it right there
if it's already 10MB or larger. This is the actual code path
`MainWindow`'s startup hits, so a bloated WAL now gets folded back into
the main database file BEFORE the first startup read runs, not after. As
with every other checkpoint in this project, it's wrapped in try/except:
a checkpoint that can't complete (e.g. a lock briefly held by another
connection) is logged as a warning, never allowed to turn a successful
`connect()` into a crash -- the caller still gets a working connection
back either way, just possibly still slow until whatever's holding the
lock lets go. This is a disclosed deviation from upstream US-07 --
see `_vendored_storage/__init__.py`'s fifth entry for the full writeup.

**Immediate unblock for Gal's already-bloated database:** since this fix
only prevents FUTURE bloat from silently stalling a launch, it doesn't by
itself shrink the 1.6GB WAL already sitting on Gal's machine fast enough
to matter for his very next launch attempt (the fix's own checkpoint
would still have to run once, synchronously, before that first launch
succeeds -- which should still be far faster than the old, unbounded wait,
but isn't instant for a WAL this size). A separate one-off script,
`checkpoint_now.py` (not part of the app itself), was sent directly for
Gal to run by hand first: it checkpoints the existing WAL immediately,
prints the before/after sizes, and confirms when it's safe to relaunch.
Delivered alongside this version, not part of the zip.

**New/changed tests:** 4 new in the new `test_startup_wal_checkpoint.py`
(a real, already-bloated WAL shrinks once the startup checkpoint runs
against it; a small WAL, well under the threshold, is left alone with no
checkpoint statement issued at all; `connect()` itself -- not just the
private helper in isolation -- triggers the checkpoint on a fresh
connection to an already-bloated database; a checkpoint failure never
raises out of `connect()`). All use real, file-backed on-disk databases
(WAL mode has no meaning for `:memory:`, same reasoning as every other
storage test in this suite). 175 tests total, all passing.

### Test steps (Gal)

1. **The immediate unblock:** run `checkpoint_now.py` (see above) once,
   before relaunching -- it should report the WAL file's size shrinking to
   0 bytes, or explain why it couldn't (e.g. another `python.exe` process
   still holding the file open -- check Task Manager and end any hung
   LogScan processes first).
2. **Confirm launch is fast again:** with the WAL now checkpointed,
   launch LogScan (v4.9.4) normally -- the window should appear within a
   few seconds, not silently hang. Confirm the title bar reads
   "LogScan v4.9.4".
3. **Confirm the fix prevents a repeat:** this can't be fully re-proven
   without another multi-million-record session building up WAL again
   naturally, but as a smoke test: after a large import (500K+ records),
   close the app WITHOUT waiting for it to idle, then relaunch
   immediately -- it should still open promptly, not silently hang the
   way it did before this fix.
4. Re-run the full suite: `python -m pytest tests/ -v` -- 175 tests should
   pass (up from 171 in v4.9.3).

## Still silent even after the WAL fix: three eager startup reads were the rest of it (v4.9.5, 2026-08-14)

**Why:** Even after v4.9.4's WAL-bloat fix landed and was confirmed
working on Gal's real database (WAL shrank from 1.6GB to 8,272 bytes),
the app still went silent on launch a second time. The WAL fix addressed
one real cause but not the only one.

**Root cause:** `MainWindow.__init__()` builds `ExplorerView`,
`IssuesView`, and `AlertsView` eagerly, and each of those three
constructors runs its own real, synchronous database read as part of
building itself (Explorer's default unfiltered search, Issues'
`ranked_issues()`, Alerts' `active_alerts()` -- the latter two each
capable of reading up to `DETECTION_MAX_RECORDS` records and running
clustering/ranking/spike-detection over them). All three ran back to
back, still inside `MainWindow()`'s constructor, before `main.py`'s
`run()` could even call `window.show()` -- so at Gal's real scale
(~2.8 million records by this point), the window had no chance to
appear at all, regardless of how clean the WAL was.

**Fix:** a new `lazy=True` constructor parameter on `MainWindow` (only
`main.py`'s real entry point opts in -- every test keeps using the
default `lazy=False`, fully synchronous, completely unaffected).
Explorer/Issues/Alerts are built as lightweight empty placeholder
`QWidget`s first, the window is shown immediately with Dashboard
visible (Dashboard needs none of this data), and the REAL views --
still doing their own real, unchanged synchronous reads internally --
are constructed and swapped in a moment later via
`_finish_lazy_construction()`, scheduled with `QTimer.singleShot(0, ...)`.
This is a one-shot, main-thread-only timer (run this on the very next
event-loop iteration), a fundamentally different and safe pattern from
the recurring, cross-thread `QTimer` debounce that caused v4.9.1's
segfault -- see that version's own writeup for why that one was
reverted; this one isn't the same risk.

**New/changed tests:** 6 new in the new
`test_lazy_main_window_construction.py` (default/non-lazy construction
is completely unaffected; lazy construction shows placeholders
immediately, before the event loop runs; the real views -- and real
ingested data -- appear once the event loop pumps the scheduled timer;
Dashboard stays visible and responsive throughout; navigating to a
still-placeholder view before the swap doesn't crash; the extra timer
callback is never scheduled for a non-lazy window). 181 tests total,
all passing.

### Test steps (Gal)

1. Launch LogScan (v4.9.5) normally -- the window should appear within a
   few seconds with the Dashboard visible, confirming the title bar reads
   "LogScan v4.9.5".
2. Click through Log Explorer / Issues / Alert Center -- each should show
   real data (not placeholders) once you land on it.
3. Re-run the full suite: `python -m pytest tests/ -v` -- 181 tests should
   pass (up from 175 in v4.9.4).

**Known gap carried forward:** this version only changes WHEN the three
expensive reads happen (before the window shows vs. right after) -- not
whether they still block the UI thread. See v4.9.6 immediately below for
why the app could still show "(Not Responding)" briefly right after the
window appears.

## Issues/Alert Center still froze the UI right after the window appeared (v4.9.6, 2026-08-14)

**Why:** Gal's own screenshots of v4.9.5 showed real progress -- the
window now appeared, Dashboard visible -- but then the title bar showed
"(Not Responding)" a moment later, with the Dashboard's placeholder data
visible underneath a frozen overlay.

**Root cause:** v4.9.5 only changed WHEN Issues'/Alerts' expensive reads
ran (from before the window shows to right after), not whether they
still ran synchronously on the UI thread. `_finish_lazy_construction()`
still built the real `IssuesView`/`AlertsView` directly, each still
calling `ranked_issues()`/`active_alerts()` (each capable of reading up
to `DETECTION_MAX_RECORDS` records and clustering/ranking/spike-detecting
over them) on the UI thread, now just AFTER the window was already
visible instead of before -- freezing the already-shown window instead
of delaying its appearance.

**Fix:** a new background `QThread`, `StartupDetectionWorker` (mirroring
`StoreWorker`'s already-proven "own SQLite connection, safe under WAL
mode" pattern), computes `ranked_issues()` and `active_alerts()` off the
UI thread using its own fresh `SearchService`/`DetectionService` pair.
`IssuesView`/`AlertsView` gained an `initial_ranked`/`initial_alerts`
seed parameter so their real, UI-thread constructor can use an
already-computed result for its very first render instead of calling the
service itself -- every later rebuild (`resultsChanged`, e.g. after the
next file is ingested) calls the service normally, unaffected. With
nothing ingested yet, both methods return instantly, so no worker is
spun up at all in that case -- only when there's real data to compute
over. If the worker fails outright (not just slow), `MainWindow` falls
back to building the views the normal synchronous way rather than
leaving them stuck on placeholders forever.

**Deliberately NOT covered by this fix:** Log Explorer's own initial
search still runs synchronously when its real view is swapped in (still
in `_finish_lazy_construction()`, unchanged from v4.9.5) -- seeding
Explorer's first render would also need every filter control's widget
state to already exist before a background computation could know what
to search for, a meaningfully bigger and riskier change than Issues'/
Alerts' "call one service method, get one static result" shape. This is
a disclosed, deliberate scope decision, not an oversight -- see
"Search still slow at multi-million-row scale" and the note below.

**New/changed tests:** 9 new in the new `test_startup_detection_worker.py`
(the worker computes the identical result a direct call would; it
genuinely runs off the main thread, confirmed via the finishing thread's
id; a worker failure emits `error` instead of raising unhandled;
`IssuesView`/`AlertsView` use a seeded result without ever calling a
detection service that's rigged to raise if called; the seed is consumed
exactly once -- a later rebuild goes back to calling the real service;
`MainWindow(lazy=True)` with real data leaves Issues/Alerts as
placeholders until the worker reports back, then shows the seeded real
data; with an empty database, Issues/Alerts build directly with no
worker at all; a worker error falls back to synchronous construction
instead of leaving placeholders stuck). 190 tests total, all passing.

### Test steps (Gal)

1. Launch LogScan (v4.9.6) normally against your real database -- the
   window should appear quickly with Dashboard visible, and Issues/Alert
   Center should fill in with real data shortly after, without the title
   bar ever showing "(Not Responding)". Confirm the title bar reads
   "LogScan v4.9.6".
2. Click through Log Explorer -- this one can still take a while to
   render its own first search on a very large database (see "Deliberately
   NOT covered by this fix" above) -- if it stalls, that's the known,
   already-disclosed remaining gap, not a new bug.
3. Ingest another file after the app is fully up -- Issues/Alert Center
   should update to reflect it (proving rebuilds still call the real
   service, not stale seeded data).
4. Re-run the full suite: `python -m pytest tests/ -v` -- 190 tests should
   pass (up from 181 in v4.9.5).

## Log Explorer's unfiltered search stalled at multi-million-row scale: the COUNT(*) OVER() fix hit its own worst case (v4.9.7, 2026-08-15)

**Why:** Gal reported "several stalls in log explorer when searching
while logs where imported and stored" on v4.9.5, and separately asked
whether the project should move to Elasticsearch. He uploaded six
rotated `logscan.log` files from his real machine to investigate.

**Root cause:** one exact line in the uploaded logs pinned it down:
`search: 2000/4996986 matches in 507.604s` for a search run with
`severities=None sources=None tag=None since=None until=None query=''`
-- i.e. Log Explorer's default "show everything" view (no filters
applied at all), against a database that had grown to just under 5
million records. 507 seconds fully blocking the UI thread on a single
search. v4.9.3's `COUNT(*) OVER()` fix (see "Search still slow at
multi-million-row scale" above) is fast specifically BECAUSE a `WHERE`
clause narrows the row set before the window function has to enumerate
it -- with NO clauses at all, every row in the table matches, so the
window function had to materialize and count the ENTIRE table before
`LIMIT` could even apply. Window functions evaluate before `LIMIT` in
SQL's standard execution order -- the same rule that made v4.9.3's fix
correct for filtered searches makes it catastrophic for the unfiltered
case, since there's no `WHERE` left to narrow anything down first. This
is a genuine worst case of the v4.9.3 approach, not a new, unrelated
bug -- it just didn't show up until Gal's database grew large enough
and he ran an unfiltered search against it.

**On the Elasticsearch question:** answered separately in this
conversation (also summarized in `claude/us-13-desktop-app-shell-notes.md`
for the project record) -- recommended fixing this specific, now
root-caused SQLite regression first rather than adopting a heavier
Elasticsearch deployment, since US-13's own acceptance criteria call for
LogScan to run fully offline with a lightweight install, and this fix
closes the actual gap Gal hit without giving that up. ES remains a
future option if SQLite genuinely can't keep up after this fix.

**Fix:** the no-filter branch of `SearchService._search()` no longer
uses `COUNT(*) OVER()` at all. It now runs two cheap, size-independent
queries instead of one query whose cost scales with total table size:
a plain `SELECT COUNT(*) FROM log_records` (`LogStore.count()`, already
existed) for the true total -- counting rowids only, nowhere near the
cost of fetching and sorting every column of every row -- plus a plain
`SELECT * FROM log_records ORDER BY ingested_at DESC LIMIT ?` for the
actual page of results, with no window function at all. SQLite can
satisfy that second query by walking the pre-existing
`idx_log_records_ingested_at` index (`_vendored_storage/schema.py`) in
index order and stopping after `limit` rows -- fast regardless of table
size, the exact same reason every FILTERED search was already fast even
before this fix. Every FILTERED search (any severity/source/tag/time
range/free-text query selected) is completely unaffected -- that branch
still uses `COUNT(*) OVER()` exactly as v4.9.3 left it, since it was
never the slow case.

**New/changed tests:** 4 new in `test_search_service.py` --
`test_unfiltered_search_does_not_use_a_window_aggregate_query` (uses
SQLite's own trace callback, same technique as v4.9.3's own
"runs only one query" test, to prove the no-filter branch issues exactly
2 top-level queries and neither one contains `OVER(`),
`test_unfiltered_search_still_reports_correct_true_total_and_truncation`
(500 records, `limit=25` -> 25 returned, `truncated=True`,
`total_matches=500`), `test_unfiltered_search_orders_most_recent_first_at_scale`
(200 records with strictly increasing `ingested_at`, confirms the plain
`ORDER BY` still returns them newest-first), and
`test_unfiltered_search_with_no_records_returns_empty_not_an_error` (an
empty database's unfiltered search returns `[]`/`0`/not truncated rather
than raising). 194 tests total, all passing.

### Test steps (Gal)

1. Launch LogScan (v4.9.7) against your real, large database and open
   Log Explorer with every filter cleared (the default "show everything"
   view that was taking 507+ seconds before). It should now return
   results quickly, regardless of how many records are in the database --
   confirm the title bar reads "LogScan v4.9.7".
2. Try a few filtered searches too (a severity checkbox, a free-text
   word, a time range) -- these should behave exactly as before, since
   this fix only changed the no-filter case.
3. Check `logscan.log` after running an unfiltered search -- the
   `search: N/M matches in X.XXXs (...)` line for a search with
   `severities=None sources=None tag=None since=None until=None
   query=''` should now show a small X.XXX, not hundreds of seconds.
4. Re-run the full suite: `python -m pytest tests/ -v` -- 194 tests
   should pass (up from 190 in v4.9.6).

## Log Explorer froze again after v4.9.7: a NEW, still-unpinpointed stall -- diagnostic logging added (v4.9.8, 2026-08-15)

**Why:** right after v4.9.7 shipped, Gal reported "again UI freezing for
long seconds" with two screenshots -- both showing the same moment: Log
Explorer's title bar reading "LogScan v4.9.7 (Not Responding)", a
free-text query of `ERROR` typed in, severity checkboxes ERROR/FATAL/WARN
checked, "All 741 sources" selected, and a results table already showing
real rows (80 through 97) rendered on screen. He also uploaded his current
`logscan.log`.

**What that log actually shows -- important, so read carefully:** this is
GOOD news mixed with a genuinely new problem, not a sign v4.9.7 didn't
work.

- The 507.604s entry from before (`search: 2000/4996986 matches in
  507.604s`, `_run_search: ... took 508.315s`) IS still physically present
  in the log file -- but its own timestamp (`2026-08-15 22:57:10`) is from
  BEFORE Gal relaunched on v4.9.7 (`2026-08-16 01:54:25 ... LogScan v4.9.7
  ... starting`). `logscan.log` is a rotating, cumulative file -- old
  entries don't disappear on their own. This is the SAME entry v4.9.7's
  own delivery already quoted as the thing being fixed, not a new
  recurrence.
- Every search logged AFTER the v4.9.7 relaunch is fast, including an
  unfiltered one at that same ~5-million-record scale:
  `search: 2000/4996986 matches in 0.958s` (was 507.604s before the fix)
  -- and, more importantly, the EXACT search from Gal's own screenshot:
  `search: 97/97 matches in 0.119s (severities=['ERROR', 'FATAL', 'WARN']
  ... query='ERROR')`, with `_run_search: full filter->search->render
  cycle took 0.127s` immediately after it. **v4.9.7's fix is confirmed
  working, on Gal's own real machine, against his own real data --
  including the exact search shown frozen in his new screenshot.**

**So what froze?** Given the search itself is proven fast (127ms,
including render), the freeze in Gal's screenshot happened somewhere
AFTER that log line -- and `logscan.log` simply has no further entries
after it, meaning whatever happened next wasn't logged at all. The most
likely next action for someone looking at 97 real error rows is clicking
one to see its detail (stack trace, surrounding context) -- and unlike
`search()` (timed since v4.9.1) and `add_records()` (timed since v4),
**neither `SearchService.context_lines()` (called on every row click) nor
`SearchService.distinct_sources()` (called on every Explorer rebuild, to
populate the "Choose sources..." list -- 741 entries in Gal's case) nor
the view-layer click-to-detail cycle around them had ANY timing
instrumentation at all.** This is a real, disclosed gap, not a guess
dressed up as a fix -- the honest answer right now is "we don't yet know
which of these is slow, if any," not "here's the root cause."

**What changed:** three new timing logs, all following the exact same
convention already established by `search()` and `_run_search()` (INFO by
default, WARNING if the call takes over 1 second, so a slow one is easy
to `grep WARNING` for):

- `SearchService.distinct_sources()` now logs `distinct_sources: N sources
  in X.XXXs`.
- `SearchService.context_lines()` now logs `context_lines: N records in
  X.XXXs (source=... target_line=...)`.
- `ExplorerView._on_row_clicked()` now logs `_on_row_clicked: full
  click->detail cycle took X.XXXs`, wrapping the whole click-to-rendered-
  detail-panel cycle (not just the SQL query) -- the same "wrap the whole
  method, not just one query inside it" approach `_run_search()` already
  uses, in case the slow part turns out to be widget construction
  (`StackTracePanel`/`ContextLinesPanel`) rather than the database read.

**Not yet a fix -- by design.** Every prior real freeze in this project
(v4 through v4.9.7) was root-caused using exact numbers from Gal's own
machine, never guessed from this project's own (much faster) dev sandbox
-- v4/v4.1 added logging FIRST, then used the next real log to find and
fix the actual cause. This version follows that same proven pattern:
nothing here is expected to make anything faster on its own. The ask for
Gal is simple -- relaunch on v4.9.8, reproduce the freeze (click into a
row after a search, especially one of the ERROR/FATAL rows he was just
looking at), and send the resulting `logscan.log` -- whichever of these
three new lines shows a large number (or is warned about) tells us
exactly where to look next, the same way the original 507.604s number did
for v4.9.7.

**New/changed tests:** 3 new -- `test_distinct_sources_logs_its_own_duration`
and `test_context_lines_logs_its_own_duration` in `test_search_service.py`
(each confirms the new log line fires and reports a correct count, same
pattern as `test_search_logs_its_own_duration_and_match_counts`), and
`test_on_row_clicked_logs_its_own_full_cycle_duration` in
`test_explorer_filters.py` (confirms `_on_row_clicked()` logs its own
duration, same pattern as `test_run_search_logs_its_own_full_cycle_duration`).
197 tests total, all passing.

### Test steps (Gal)

1. Launch LogScan (v4.9.8) against your real database -- confirm the
   title bar reads "LogScan v4.9.8". This version behaves identically to
   v4.9.7 in every way except for the new logging -- nothing should look
   or feel different.
2. Reproduce the freeze as closely as you can: run a search (an
   unfiltered one, or one like your `ERROR` query with severities
   checked), then click into a few of the resulting rows to view their
   detail. If the freeze happens again, note roughly which click/search it
   followed.
3. Send the resulting `logscan.log` (or just the tail from around when
   the freeze happened) -- look for `distinct_sources:`, `context_lines:`,
   or `_on_row_clicked:` lines; if the freeze coincided with one of them,
   its logged duration will show it directly, in WARNING if it was over a
   second.
4. Re-run the full suite: `python -m pytest tests/ -v` -- 197 tests
   should pass (up from 194 in v4.9.7).

## Fixed a real crash: clicking a placeholder Issues row after real data arrives (v4.9.9, 2026-08-15)

v4.9.8's own diagnostic logging paid off twice: it also caught this crash
directly in `logscan.log`'s uncaught-exception hook (Gal was live in
PyCharm's debugger at the time): `AttributeError: 'PlaceholderIssue'
object has no attribute 'issue'`.

**Root cause:** `IssuesView._on_row_clicked()` decided which detail
renderer to use (`_render_real_detail` vs `_render_placeholder_detail`)
based on `self._has_real_data()` -- the database's CURRENT state -- not
the type of data the clicked row actually holds. A row's stashed data
reflects whichever mode was active when THAT row was built. Gal hit the
real gap: he'd just wiped `logscan.db`, so Issues opened in placeholder
mode; he then re-ingested a file, which finished on the background thread
right as he clicked a row. By the time the click handler ran,
`has_any_records()` had already flipped to True, so it treated a
`PlaceholderIssue` as an `IssueScore` and crashed reaching for `.issue`.

**Fix:** dispatch on `isinstance(data, IssueScore)` instead -- always
correct regardless of what's changed in the database since the row was
rendered. Checked Alert Center for the same pattern; it has no row-click
detail handler, so this was isolated to Issues.

**Severity:** not critical -- no data loss, and the app's own
uncaught-exception hook caught it and kept running rather than crashing
outright -- but a real, reproducible bug.

**New test:** `test_clicking_a_placeholder_row_after_real_data_has_since_arrived_does_not_crash`
in `test_issues_view.py`, reproducing the exact race (placeholder row
built, real data added without rebuilding the list, then the placeholder
row clicked). 198 tests total.

### Test steps (Gal)

1. Launch LogScan (v4.9.9) -- title bar should read "LogScan v4.9.9".
2. Reproduce the original trigger if you want to confirm directly: with an
   empty database, open Issues (placeholder mode), then ingest a file and
   click an Issues row right as the ingest finishes -- should show the
   placeholder detail panel without crashing (may briefly show slightly
   stale placeholder content rather than the brand-new real data, which is
   expected -- the row itself hasn't been rebuilt yet).
3. Re-run the full suite: `python -m pytest tests/ -v` -- 198 tests should
   pass (up from 197 in v4.9.8).

**Not included in this version:** the search-backgrounding fix for the
`error or skybox`-style slow filtered-search freeze (see "Log Explorer
froze again after v4.9.7" above) is still pending -- see v4.9.10
immediately below, which delivers it.

## Moved Log Explorer's search() to a background thread (v4.9.10, 2026-08-15)

The actual fix for the `error or skybox`-style stalls (5.6-12+ seconds,
confirmed via v4.9.8's own diagnostic logging -- see "Log Explorer froze
again after v4.9.7" above).

**Design:** a new `SearchWorker` (`search_worker.py`) runs the real SQL
query on a background `QThread`, its own SQLite connection to the same
on-disk file -- same proven pattern as `StoreWorker`/
`StartupDetectionWorker`. The interesting part is how `ExplorerView` uses
it: instead of an async callback (which would mean rewriting how every
existing filter test waits for a result -- a large, risky blast radius
across ~6 test files), `_run_search_uninstrumented()` blocks on the
worker via a nested `QEventLoop` (`loop.exec()`) rather than returning
immediately. This keeps `_run_search()`'s existing "doesn't return until
results are ready" contract fully intact -- every pre-existing test kept
working completely unchanged -- while Qt still processes paint/input
events during that wait, so the window stays responsive (no more
"(Not Responding)") for the search's whole duration instead of freezing.
A `_search_in_flight`/`_search_pending_rerun` guard prevents two
overlapping searches (now genuinely possible, since the window stays
responsive enough for a user to trigger a second filter change mid-search)
from racing -- a late trigger just re-runs once with the latest state
after the current one finishes.

**A real constraint found along the way:** `:memory:` SQLite databases are
private to the connection that created them -- a worker thread's own
connection to `":memory:"` would see a completely separate, empty
database, not the view's actual data. Since production always uses a real
file (`default_db_path()`) and only tests use `:memory:` (for speed via
the autouse conftest fixture), `_run_search_uninstrumented()` detects that
case and runs synchronously exactly as before -- there's no real freeze to
fix for an in-memory test database anyway, and it's what keeps every
pre-existing test passing with zero changes.

**Known, disclosed limitation:** if the app is closed while a real search
is still in flight, the close proceeds through a nested event loop rather
than a flat one (same class of edge case already accepted for other
background workers) -- not expected to cause problems in practice, but
not exhaustively stress-tested tonight.

**New tests:** `test_search_worker.py` (4 tests, mirroring
`test_startup_detection_worker.py`'s own pattern: matches a direct call;
runs off the main thread; a bad query surfaces `query_error`; a bad
db_path surfaces `error` instead of raising) plus 3 new in
`test_explorer_filters.py` using a REAL on-disk database (the only path
that exercises `SearchWorker` -- every other test uses `:memory:` and
stays synchronous by design): results come back correct through the
worker; an invalid query still surfaces the error label; a second trigger
while one's in flight defers instead of starting a second worker. 205
tests total, all passing -- including every pre-existing test, unchanged.

### Test steps (Gal)

1. Launch LogScan (v4.9.10) against your real database -- confirm the
   title bar reads "LogScan v4.9.10".
2. Run a broad filtered search like your `error or skybox` query again.
   The window should stay responsive (no "(Not Responding)", you should
   be able to move/resize it) even while the search itself still takes a
   few seconds against a multi-million-record database -- the query isn't
   instant, but the UI no longer freezes while it runs.
3. Try rapidly changing filters (checking/unchecking severities, editing
   the query) while a broad search is still running -- it should settle
   on the latest state without erroring.
4. Re-run the full suite: `python -m pytest tests/ -v` -- 205 tests should
   pass (up from 198 in v4.9.9).

## Skip already-imported files, and fix a real "database is locked" search bug (v4.9.11, 2026-08-16)

Two separate, real fixes from the same round of live testing right after
v4.9.10 shipped, plus one report still waiting on a repro from Gal (see
"Not yet in scope" below).

### 1. Skip already-imported, unchanged files

Gal: "we need to add check for already imported logs that won't enter
duplications to the db."

**Important distinction, checked first:** duplicate ROWS were already
impossible before this -- `normalizer.py`'s deterministic per-record id
(source path + byte offset + line number, fixed back in v4.2) plus
`LogStore.insert_many()`'s `INSERT OR IGNORE` already guarantee that
re-adding the same file NEVER creates a duplicate row, unconditionally,
regardless of this change.

What this adds is skipping the WORK of re-discovering that every time.
Without it, re-dropping an already-fully-imported file still fully
re-read it from disk, re-parsed every line, hashed every record, and
attempted (and silently discarded) an insert for each one -- just to end
up back at 0 new rows. Confirmed wasteful in Gal's own `logscan.log`:
`add_records: stored 0/N records` lines taking 7-31 seconds each for
files that hadn't changed at all.

**Fix:** a new small table, `ingested_files` (owned by `search_service.py`,
NOT the vendored US-07 schema -- see that file's own comment), records
each file's (size, mtime) the moment it finishes a full, clean import.
`AddLogsView.ingest_paths()` now checks each dropped/browsed path's
CURRENT `os.stat()` against that table before queuing it for parsing at
all -- an exact match (nothing about the file has changed) is skipped
straight to a visible "already imported -- unchanged since last import,
skipped" entry in the Recently Added list, never queued, never parsed. A
file that's been appended to or otherwise modified always has a
different size and/or mtime, so it's never skipped -- it's fully
re-ingested as before (old lines still safely no-op via the existing
id-based dedup; new lines get stored for real).

A fingerprint is only ever recorded for a file that finished CLEANLY --
never for a cancelled import (only partial work was done) and never for
one that hit a fatal error (e.g. a permissions problem that might get
fixed before the next try). Recording one in either of those cases would
silently prevent ever retrying the file later.

New tests: `test_search_service.py` gained 5 tests covering
`file_fingerprint()`/`record_file_fingerprint()` in isolation (round-trip,
overwrite-in-place for a re-imported file, isolation between different
source paths, and persistence across a real on-disk reopen). `test_add_logs.py`
gained 5 tests covering the real `AddLogsView` wiring: an unchanged
re-import never calls `ingest_file()` a second time; the skip shows a
real, visible recent-list entry; a genuinely modified file (different
size/mtime) is NOT skipped; a fatal ingest error never records a
fingerprint; a cancelled ingest never records one either.

### 2. Fixed a real bug: search results silently wrong/empty during a concurrent import ("database is locked")

Gal: "there is delay in log explorer while waiting for search results,"
alongside two screenshots of a search returning zero results. His real
`logscan.log` showed this was NOT just a delay -- it was `SearchWorker`
(the background thread v4.9.10 introduced for every search) failing
outright:

```
SearchWorker: background search failed
...
sqlite3.OperationalError: database is locked
_run_search: background search failed unexpectedly (database is locked) -- showing no results
_run_search: full filter->search->render cycle took 5.605s
```

**Root cause:** v4.9.10 made every single search open a brand-new SQLite
connection (`SearchWorker` constructs its own fresh `SearchService`).
Before that, search ran synchronously and could never overlap a
`StoreWorker`'s write; after it, a search can start at literally any
moment, including while a big file is still mid-`add_records()`. Python's
`sqlite3` module defaults to waiting only **5.0 seconds** for a contended
lock before raising `OperationalError: database is locked` -- and Gal's
log showed exactly that: repeated search failures each taking ~5.5-5.7s
(5s default wait + overhead), landing squarely inside an 11-17s
`add_records()` storing window logged moments earlier in the same file.
Log Explorer then rendered an honest-looking but WRONG "0 matches" --
indistinguishable on screen from a real empty result.

**Fix:** `_vendored_storage/schema.py`'s `connect()` now passes a much
longer `timeout` (120 seconds, chosen against the largest real
single-file store duration on record in this project's own history, 83.0
seconds -- comfortable margin) to `sqlite3.connect()`. A new connection
now WAITS for a contended lock to clear and retries automatically,
instead of giving up almost immediately. This is safe specifically
because search runs off the UI thread as of v4.9.10 -- the window stays
fully responsive for however long the wait takes; a longer wait costs a
bit more delay before that one result arrives, in exchange for it being
correct instead of silently wrong. Applies to every caller of `connect()`
uniformly (`SearchWorker`, `StoreWorker`, `StartupDetectionWorker`, the
main-thread `SearchService`), not just the one that surfaced this. Sixth
disclosed deviation in `_vendored_storage/__init__.py`.

**Two smaller, related UX fixes bundled into the same round:**

- A **"Searching…" indicator** now shows in the match-count area the
  moment a real search starts, replacing whatever was there before (a
  stale previous result, or nothing on the very first search). Before
  this, a search that took any real, visible time gave zero feedback that
  anything was happening at all -- exactly the "delay" Gal reported,
  independent of the locking bug above. It's always overwritten by the
  real final state (`_show_results()` runs immediately after every search
  completes, success or failure) -- never left stuck reading "Searching…".
- A genuine remaining background failure (the busy-timeout fix above
  should make this rare, but not impossible) now shows a real, visible
  message in the query-error area -- "Search couldn't complete and was
  not able to show results -- try again" -- instead of silently rendering
  as an empty table with only a warning buried in `logscan.log`. Before
  this fix, there was no way to tell "genuinely 0 matches" apart from
  "the search itself broke" just by looking at the screen.

New tests: a new `test_busy_timeout.py` (3 tests) proves the `connect()`
timeout fix directly -- the parameter is genuinely passed through to
`sqlite3.connect()` (not just declared and unused); a real lock held on
another connection, released partway through the configured window, is
waited out rather than causing a failure; a lock that outlasts the
configured timeout still correctly raises (the fix doesn't turn this into
an infinite wait). `test_explorer_filters.py` gained 4 more tests: the
"Searching…" indicator is genuinely visible the instant a real
background search starts; it's replaced once real results land, both
when the label ends up hidden (no truncation) and when it ends up visible
with real text (a truncated result); and a simulated genuine `SearchWorker`
failure shows the new visible error message. 222 tests total.

### Test steps (Gal)

1. Launch LogScan (v4.9.11) -- confirm the title bar reads "LogScan
   v4.9.11".
2. **Already-imported skip:** add a file, wait for it to finish, then
   drag/browse the SAME file in again without changing it -- it should
   show up in Recently Added immediately as "already imported --
   unchanged since last import, skipped" rather than re-parsing. Then
   append a line to that file (or re-save it with new content) and add it
   again -- this time it should fully re-ingest as normal.
3. **Search during import:** start importing a large file, and WHILE it's
   still storing, run a search in Log Explorer (the exact scenario from
   your screenshots). You should see a brief "Searching…" message, then
   real, correct results -- not an empty table. Check `logscan.log`
   afterward for any remaining `database is locked` lines (there
   shouldn't be any).
4. **Searching indicator generally:** any search that takes a moment
   should briefly show "Searching…" in place of the previous results
   count, rather than the screen just sitting there unchanged.
5. Re-run the full suite: `python -m pytest tests/ -v` -- 222 tests should
   pass (up from 205 in v4.9.10).

## Fixed two real bugs: "search stall" crash + a much more resilient fix for database locks (v4.9.12, 2026-08-16)

Gal sent four pieces of real evidence within one session, all from v4.9.11
running on his own machine: two screenshots of Log Explorer stuck reading
"Searching…" forever (query `192.168.`, "log explorer search is stall in
searching long time"), a fresh `logscan.log`, and a PyCharm debugger
screenshot showing a live "database is locked" exception with a full call
stack. Together they pinpointed two separate, real bugs -- not the same
one from two angles.

### 1. The "search stall": a real crash, not just slowness

His `logscan.log` contained this traceback, twice, in two different
sessions:

```
File "...\views\explorer_view.py", line 823, in _run_search_uninstrumented
    worker.wait()
RuntimeError: libshiboken: Internal C++ object (SearchWorker) already deleted.
```

**Root cause:** `_run_search_uninstrumented()` (added in v4.9.10, when
search moved to a background thread) used to connect
`worker.finished.connect(worker.deleteLater)` *before* calling
`worker.wait()` a few lines later. `deleteLater()` schedules a *deferred*
delete -- Qt is free to actually run it during any event-loop processing
that happens afterward, including the nested `QEventLoop.exec()` call this
method already uses to stay responsive while the search runs. When other
threads (IngestWorker/StoreWorker, both routinely busy during a real
session) kept that loop spinning a little longer, the deferred delete
sometimes landed *before* `worker.wait()` ran -- at which point the C++
object was already gone, and PySide raised exactly the RuntimeError above.
That's an **uncaught exception**, so it aborted the method before it ever
reached `_show_results()` -- the ONLY place that replaces the "Searching…"
label with a real result. That's exactly why it looked permanently stuck:
the label's last write really was "Searching…", forever, because the code
that would have overwritten it crashed first.

Confirmed directly with a minimal standalone reproduction (not just
theorized): building the exact same `finished -> deleteLater`, then
`loop.exec()`, then `.wait()` shape and forcing an event-loop pump in
between reproduces this exact RuntimeError on demand; removing the
`finished -> deleteLater` connection and calling `deleteLater()` explicitly
*after* `.wait()` instead makes it disappear under the identical pump.

**Fix:** `explorer_view.py`'s `_run_search_uninstrumented()` no longer
connects `worker.finished` to `deleteLater()`. `worker.deleteLater()` is
now called explicitly, only after `worker.wait()` has already returned and
nothing later in the method touches `worker` again -- so there's no longer
any window where the object can vanish out from under code still using it.

### 2. "We need a more resilient solution for the db locks"

Even with v4.9.11's 120-second `timeout=` already in place, Gal's very
next real session still hit `database is locked` -- both in his
`logscan.log` (`_run_search: full filter->search->render cycle took
134.324s` before genuinely failing -- 134s is *longer* than the 120s
timeout) and live, in his PyCharm debugger, stopped at
`connect, schema.py:185`.

That debugger screenshot was the key clue: line 185 (pre-fix) was
`conn.execute("PRAGMA auto_vacuum=INCREMENTAL")` -- the very first
statement `connect()` runs, on a **StoreWorker's** brand-new connection,
not a search. Investigated directly: `PRAGMA auto_vacuum=INCREMENTAL` is a
*SET*, and SQLite treats setting the mode -- even to the value it's
*already* at -- as something that has to wait for any concurrent writer's
lock, exactly like a real write would. `connect()` was running this
**unconditionally on every single call** -- every search, every store,
every startup check -- even though auto_vacuum is a persistent,
whole-database-file setting that, after the very first connection ever
made to a given `.db` file, never actually needs changing again. Every one
of Gal's searches and stores was fighting over this same entirely
avoidable lock, on top of whatever real contention a concurrent write
genuinely needed.

The very next line had the identical problem:
`INSERT OR IGNORE INTO schema_meta (...)` (recording the schema version)
also has to acquire the write lock just to *attempt* the write, even
though after the first-ever connection it's *always* a no-op (that row,
once written, never changes).

Verified both empirically, the same way the v4.9.11 busy_timeout fix was
verified: with a second real connection holding a write lock, re-running
either of these SET/INSERT statements blocks/times out exactly like Gal's
screenshot; reading the *current* value first (a plain `PRAGMA
auto_vacuum` query, or a plain `SELECT` against `schema_meta`) returns
**instantly**, with zero wait, even while the same lock is held.

**Fix:** `connect()` now reads first, and only pays for the write when
it's genuinely still needed:

- `PRAGMA auto_vacuum` is read before ever issuing the `=INCREMENTAL` SET;
  the SET only runs when the current value isn't already `INCREMENTAL`
  (i.e. a genuinely fresh database).
- `schema_meta` is checked with a plain `SELECT` before the
  `INSERT OR IGNORE`; the INSERT only runs when the `schema_version` row
  is genuinely missing.

Verified end-to-end: a second `connect()` call against an already-
initialized database, made while another connection holds a real write
lock, now returns in **0.000s** -- instead of waiting for (or failing on)
a lock it never actually needed. This removes the single highest-
frequency, entirely avoidable source of "database is locked" for every
search and every store, going forward, for the lifetime of Gal's existing
database (its auto_vacuum/schema_version are already correct, so this
kicks in immediately, no migration needed).

The `timeout=` safety net from v4.9.11 stays in place for the contention
that's actually unavoidable (two real concurrent writes racing for
SQLite's single-writer lock) -- bumped from 120s to **300s**, since Gal's
own log showed a real 134s wait-then-fail under heavy concurrent load
(several large files importing at once). It's now a true safety net for
genuine remaining contention, not the primary defense against an
avoidable one.

### Test steps (Gal)

1. Launch LogScan (v4.9.12) -- confirm the title bar reads "LogScan
   v4.9.12".
2. **Search stall:** repeat what you were doing when you hit the stuck
   "Searching…" screen -- ideally the same `192.168.` query, or typing a
   query while several large files are still importing in the background.
   The search should always finish and show either real results or a
   real error message -- never stay on "Searching…" indefinitely. Check
   `logscan.log` afterward for `already deleted` -- there shouldn't be any.
3. **DB locks under heavy concurrent import:** import several large files
   at once (the scenario from your last session -- multiple 50MB+ files
   plus one very large one), and search/click around in Log Explorer
   while they're still storing. You should no longer see `database is
   locked` in `logscan.log` for ordinary concurrent activity; if you ever
   still do under extreme load, it should be rare and the search should
   still recover with a visible error message rather than hanging.
4. Re-run the full suite: `python -m pytest tests/ -v` -- 230 tests should
   pass (up from 222 in v4.9.11).

## Fixed the newest "UI not responding" report, plus logging for every step in the app flow (v4.9.13, 2026-08-16)

Two pieces of work, delivered together rather than as two back-to-back
releases: (1) a fresh "same UI not responding issue" report Gal sent
right after v4.9.12 shipped, with a real `logscan.log` and two
screenshots, root-caused to a DIFFERENT freeze than the two v4.9.12 just
fixed; and (2) the broader "add more logs for every step in the app flow
... easy to understand and troubleshoot" request Gal asked for, scoped
(per Gal's own choice, when asked) to a specific list of gaps: UI
navigation, filter-panel interactions, Issues/Alert Center row clicks,
and Add Logs queue lifecycle events.

### 1. The newest freeze: `context_lines()` was STILL running on the UI thread

Gal's new `logscan.log` confirmed he was running v4.9.12 (title bar and
log both read "LogScan v4.9.12"), and confirmed BOTH of v4.9.12's fixes
are holding -- **zero** `already deleted` lines and **zero** `database is
locked` lines anywhere after v4.9.12 started up in this log (every
`database is locked` line in the file is timestamped *before* that
startup, left over from the earlier v4.9.10/v4.9.11 sessions the same log
file also contains). So this is a genuinely new, third freeze, not a
recurrence.

The log's own numbers pointed straight at the cause. Right before the
freeze, Gal had just finished importing a 1,929,517-record file
(`setupact.log`, 216.92s), growing his database to roughly 3.5 million
records. The very last two lines in the entire log file:

```
context_lines: 301 records in 47.175s (source='.../setupactUpgrade.log' target_line=472216)
_on_row_clicked: full click->detail cycle took 47.496s
```

**Root cause:** `SearchService.context_lines()` -- called every time a
result row is clicked, to look up the 150 records before/after it in the
same source file for the "Surrounding log context" panel -- has been
running **fully synchronously on the UI thread** since it was first
written (a previously-disclosed, deliberately scoped-out gap: v4.9.6's
background-threading pass covered Issues/Alert Center's startup reads,
and v4.9.10's covered `search()` itself, but neither touched this one).
That gap was invisible while Gal's database was small; once it grew past
~3.5M records, a single click could block the Qt event loop for up to
47.5 seconds -- more than long enough for Windows to mark the window
"(Not Responding)", exactly what both screenshots show. The stale,
mismatched rows visible in those screenshots (from `setupactUpgrade.log`,
not matching the `ERROR or warn or gal` query typed into the search box)
are consistent with this too: they're simply whatever was on screen
*before* the freezing click, still there because the freeze meant nothing
new had a chance to render yet.

Separately, the same log also showed `search()` itself (already
backgrounded since v4.9.10) taking an unusually long 37.794s for one
query, while the 1.9M-record `setupact.log` import was still actively
running concurrently in a second Python thread. This is expected, not a
new bug: Python's GIL means one thread doing sustained heavy CPU work
(parsing/hashing/inserting ~9,000 records/second) genuinely slows down
however long *any* other thread's own work takes, background or not --
backgrounding a slow operation keeps the window's message loop able to
*run*, but doesn't make the operation itself free. `context_lines()`'s
worst (47.175s) measurement happened a full 5 minutes *after* that import
had already finished, so it can't be explained by import contention --
that one is squarely the synchronous-query freeze described above.

**Fix -- two complementary changes, addressing both the symptom and the
underlying slowness:**

1. **A new background worker**, `context_lines_worker.py`'s
   `ContextLinesWorker`, mirrors `search_worker.py`'s `SearchWorker`
   exactly: its own `QThread`, its own SQLite connection (opened fresh
   inside `run()`, same reasoning as `SearchWorker`), consumed via the
   same nested-`QEventLoop` pattern in `explorer_view.py`'s new
   `_context_lines_records()` (keeps `_on_row_clicked()`'s existing
   "doesn't return until the detail panel is ready" contract every
   existing test already depends on, while keeping Qt's own event loop
   pumping throughout) -- including the same explicit
   `deleteLater()`-strictly-after-`wait()` ordering that fixed v4.9.12's
   "SearchWorker already deleted" crash, so that exact race can't recur
   here either. This alone guarantees a click can never freeze the
   window again, however long the underlying query ends up taking.
2. **The actual query got faster, not just backgrounded.** `context_lines()`'s
   SQL is `WHERE source = ? AND line_number BETWEEN ? AND ? ORDER BY
   line_number, rowid`. The existing schema only had a single-column
   index on `source` -- enough to narrow to one file's rows, but SQLite
   still had to scan **every** row for that source to test the
   `line_number` range, then separately sort the matches (the index
   doesn't provide `line_number` order for free). Added a new composite
   index, `idx_log_records_source_line` on `(source, line_number)`, to
   `_vendored_storage/schema.py`'s DDL -- this turns the lookup into a
   single ordered range scan that touches roughly just the ~300 rows
   actually returned, with no separate sort step. Verified directly with
   a standalone reproduction (800,000 synthetic rows, one large source
   file, same query shape): **121ms without the new index, 1.2ms with
   it** -- roughly a 100x improvement, and the gap only widens as a
   source file grows larger, which is exactly Gal's situation.

**One-time cost, disclosed up front:** `CREATE INDEX IF NOT EXISTS` is
idempotent and runs from `connect()` on every startup (same as the other
three existing indexes), so the new index self-heals into Gal's existing
on-disk database automatically the next time LogScan opens it -- no
separate migration step needed. Building a brand-new index over an
already-large table does take a little real time the FIRST time it runs
(measured: ~2.5s for 2,000,000 existing rows in a standalone benchmark,
so likely ~4-5s for Gal's ~3.5M-record database) -- a one-time pause on
the very next launch after upgrading to v4.9.13, never again after that
for the same database file.

> **This estimate was wrong, and the mistake broke Gal's launch entirely
> -- see "The fix above hung the app on its own first real launch
> (v4.9.14)" further down this file.** Putting the `CREATE INDEX`
> inside `_DDL` meant it ran synchronously on the main thread, before the
> window could ever appear, with no way to show progress or stay
> responsive -- and the real cost on Gal's actual database was nowhere
> close to the ~4-5s estimated here.

### 2. Logging for every step in the app flow

Scoped per Gal's own choice (asked directly: "just the gaps above" vs. a
fully exhaustive sweep of every interaction in the app) to the specific
list of gaps identified: shell navigation, Log Explorer's filter-panel
interactions, Issues row clicks, and Add Logs' queue lifecycle. All new
lines use the same `logscan` logger and the existing INFO-by-default
convention already established for every other diagnostic log line in
this app.

- **`main_window.py`'s `go_to()`** now logs
  `Navigated: <previous> -> <new>` every real view switch (re-clicking
  the already-active nav button does NOT log a spurious switch).
- **`explorer_view.py`**:
  - Every severity/tag checkbox now logs
    `Filter changed: <kind> '<key>' -> checked/unchecked`.
  - The Source picker dialog logs when it's opened and whether its
    selection actually changed or was left as-is.
  - `_set_time_range()` (the single funnel for the time-preset combo,
    typing directly into the since/until fields, and histogram
    drag-zoom/reset) now logs `Time range changed: <preset> (since=...
    until=...)` covering all three real entry points from one place.
  - `_toggle_detail_collapsed()` now logs
    `Detail panel toggled: now collapsed/expanded` -- directly useful for
    the still-open "expand button doesn't do nothing" report below: a
    missing log line after a real click now proves the click isn't
    reaching the handler at all, a different bug than reaching it and
    doing nothing visible.
- **`add_logs_view.py`**:
  - `ingest_paths()` now logs how many paths were submitted and the
    queue depth beforehand, plus a summary of how many were skipped as
    already-imported/unchanged.
  - Each individual skipped file logs
    `Skipping already-imported, unchanged file: <path>`.
  - Clicking Cancel now logs which phase it interrupted (storing /
    parsing / idle) and the queue depth at that moment.
  - A cancellation that lands mid-parse now logs
    `Ingest cancelled during parsing: <path> -- no records added`.
- **`issues_view.py`**: clicking an Issues row now logs which issue was
  clicked (its error type/message and occurrence count) for a real row,
  or that a placeholder row was clicked before any real data exists.

### Test steps (Gal)

1. Launch LogScan (v4.9.13) -- confirm the title bar reads "LogScan
   v4.9.13". The very first launch after upgrading may take a few extra
   seconds longer than usual (building the new database index, one time
   only -- see above); every launch after that should feel exactly as
   fast as before.
2. **Freeze fix:** click through result rows in Log Explorer against
   your real, large database (the same kind of session that produced the
   47-second freeze -- clicking rows from `setupactUpgrade.log` or
   similarly large files after a big import). The window should never
   show "(Not Responding)" no matter how slow any individual lookup
   turns out to be, and `logscan.log` should show `context_lines:` times
   dropping dramatically compared to your last session (expect
   milliseconds to low tens of milliseconds for most rows, not seconds).
3. **App-flow logging:** click through the app for a few minutes as you
   normally would -- switch views, toggle filters, expand/collapse the
   detail panel, add and cancel some log imports, click a few Issues
   rows. Afterward, `logscan.log` should read as a clear, readable
   narrative of everything you did, in order (`Navigated:`,
   `Filter changed:`, `Time range changed:`, `Detail panel toggled:`,
   `ingest_paths:`, `Skipping already-imported...`, `Cancel clicked...`,
   `Issues: row clicked...`), not just the search/store/ingest lines
   that already existed before this version.
4. **"Expand button doesn't do nothing" report:** if this happens again,
   check `logscan.log` for `Detail panel toggled:` right after the
   click -- present means the click reached the handler (something else
   is wrong, most likely a rendering-only issue); absent means the click
   itself isn't registering (a different bug to chase). Either way,
   please send the log alongside a screenshot next time this happens.
5. Re-run the full suite: `python -m pytest tests/ -v` -- 248 tests
   should pass (up from 230 in v4.9.12).

## EMERGENCY FIX: the fix above hung the app on its own first real launch (v4.9.14, 2026-08-16)

**This is Claude's own regression, in code shipped the same day, and it
blocked Gal from opening LogScan at all.** Documented in full, candidly,
because that's this project's standing norm for every bug -- this one
is no exception just because it's mine.

### What happened, in Gal's own words and logs

Within minutes of v4.9.13 going out, Gal reported: "from some reason the
UI fails to open." His `logscan.log` showed **three launch attempts in a
row** (17:04:03, 17:05:02, 17:07:17) each producing zero further output
after the startup WAL-checkpoint line -- and his own `KeyboardInterrupt`
traceback (from force-quitting the frozen window) landed exactly on:

```
File "...\logscan_desktop_app\_vendored_storage\schema.py", line 246, in connect
    conn.executescript(_DDL)
KeyboardInterrupt
```

By his log, the WAL file had grown to **1400.1MB** by this point --
roughly 3x larger than the size used to produce v4.9.13's "~4-5s, one
time" estimate (see the correction note earlier in this file, right
after that estimate). Building a brand-new index over a table that size,
on his actual machine, took long enough to look and feel completely
frozen -- not the few seconds predicted from a synthetic Linux
benchmark.

**Good news, for the record:** Gal's next message showed his third
attempt (17:07:17) actually completed a little while later -- `logscan.log`
shows `distinct_sources: 36 sources in 10.782s`, a working search, a
dashboard-to-add-logs navigation, and a clean exit. So the app was never
*permanently* broken, and the index that took so long to build the first
time is now already built on his machine, sitting there ready to use.
But it should never have taken that long to even get a window on screen
in the first place, and the exact same failure could recur -- for Gal
again (a fresh database, a much bigger future import) or for anyone else
who installs this app against a database that already has meaningful
data in it.

### Root cause: the index build ran on the main thread, before the window could ever appear

v4.9.13 added the new `idx_log_records_source_line` index as a
`CREATE INDEX IF NOT EXISTS` statement directly inside `schema.py`'s
`_DDL` block. That block runs **unconditionally, synchronously, on
every single `connect()` call** -- including the very first one, made
from `MainWindow.__init__`'s `self.search_service = SearchService(db_path=db_path)`
line, which happens **before `window.show()`** regardless of the
`lazy=True` startup flag. `lazy=True` (added in v4.9.5, see "Still
silent even after the WAL fix" above) only defers building the
Explorer/Issues/Alerts *views* -- it was never able to defer this
call, because `SearchService` itself is needed immediately, for the
window's own construction.

In short: building a brand-new index over an already-large table is
real, proportional-to-table-size, unavoidable one-time work with no way
to show progress or stay responsive while it runs -- and v4.9.13 put
that work directly in the one place in this entire codebase guaranteed
to run before the window can appear, on any database size, on any
machine. This is the same failure *class* as v4.9.4 (WAL bloat blocking
launch) and v4.9.5 (eager reads blocking launch) -- a recurring trap in
this codebase that this fix closes off structurally, not just for this
one index.

### The fix: build the index lazily, off the main thread, only when it's actually needed

- **`schema.py`**: the `CREATE INDEX` statement is now REMOVED from
  `_DDL` entirely (replaced with a comment explaining why, pointing
  here). A new function, `ensure_context_lines_index(conn)`, does the
  same job but only when explicitly called: it checks cheaply first
  (a single `sqlite_master` read, not a `CREATE INDEX IF NOT EXISTS`
  re-attempt) and only builds the index when it's genuinely missing.
  `connect()` itself never touches this index again, at all, ever --
  proven directly by a new regression test (see below).
- **`context_lines_worker.py`**: `ContextLinesWorker.run()` -- which
  already runs on its own background `QThread`, consumed through a
  nested `QEventLoop` that keeps the window responsive no matter how
  long the work takes (the exact mechanism v4.9.13 built for
  `context_lines()` itself) -- now calls `ensure_context_lines_index()`
  right before its first real lookup. This is the ONLY place in the
  entire app that ever builds this index. The very first context-lines
  click after upgrading may take a little longer than usual (the
  one-time build, same real cost as before) -- but it happens in the
  background, with the window fully responsive throughout, never again
  during launch.

This means: whatever this index (or any future one) costs to build the
first time, on whatever machine, against whatever database size, it can
never again block the window from appearing.

### New tests: `test_context_lines_index_lazy_build.py` (4 tests, NEW)

Written specifically to prove this exact regression can't recur:

1. `test_connect_never_builds_the_context_lines_index` -- the core
   regression test: a plain `connect()` (the exact call that hung Gal's
   launch), called twice in a row, must never create this index, no
   matter how many times it runs.
2. `test_ensure_context_lines_index_builds_it_when_missing` -- confirms
   the lazy path still actually works.
3. `test_ensure_context_lines_index_is_idempotent_and_does_not_rebuild`
   -- a second call, once the index exists, must be a cheap
   `sqlite_master` read, not a second `CREATE INDEX` attempt (verified
   via SQLite's own `set_trace_callback`, spying on the exact SQL
   executed -- not just timing).
4. `test_ensure_context_lines_index_actually_makes_the_index_usable` --
   not just "a row exists in `sqlite_master`" -- confirms via
   `EXPLAIN QUERY PLAN` that SQLite's own query planner actually uses
   the new index for the exact query shape `context_lines()` runs.

### Also included in this build: US-23's query-language improvements

Already implemented, tested (38/38 passing in the standalone
`logscan_query` source package), and integration-tested in this app (3
new tests in `test_search_service.py`) before this incident happened --
bundled into this same release rather than held back separately, since
none of it touches the code involved in the incident above:

- **IN-list shorthand**: `severity:(ERROR,FATAL)` now works as shorthand
  for `severity:ERROR OR severity:FATAL` -- for `severity`, `source`,
  `format`, and `logger` fields. (Not offered for time-range fields
  `since`/`after`/`until`/`before` -- "one of several times" isn't a
  meaningful range comparison, so that raises a clear `QueryError`
  instead of silently doing something confusing.)
- **Clear errors for unsupported operator-like symbols**: typing
  `error + warn` expecting an OR (a real report from earlier in this
  project) used to silently match 0 records twice in a row, with no
  indication why. A bare token made up entirely of `+ | & ! ~ ^`
  characters now raises a clear `QueryError` explaining that `AND` /
  `OR` / `NOT` are the supported operators, instead of being
  interpreted as free text that happens to match nothing. (A token that
  *mixes* letters with these characters, like `C++`, is left alone as
  valid free text -- only pure-punctuation tokens are rejected.)
- **Discoverable syntax hint (AC3)**: the search box and a new small
  "?" label next to it now both carry a tooltip listing the full
  supported query syntax, including the two things above -- field
  filters, the new IN-list shorthand, time ranges, free text, exact
  phrases, and `AND`/`OR`/`NOT` with an example. New test:
  `test_search_box_and_help_label_show_the_query_syntax_hint_tooltip`
  in `test_explorer_filters.py`, confirming both widgets carry the
  tooltip and that the hint text itself actually documents the IN-list
  shorthand and the boolean operators, not just exists as an empty
  gesture.

### A known, pre-existing, unrelated test flake (disclosed, not fixed here)

`test_deleteLater_connected_to_finished_can_delete_the_worker_before_wait_is_called`
(in `test_explorer_filters.py`, from v4.9.12) deliberately reproduces a
Qt `deleteLater`/garbage-collection timing race to prove the OLD, buggy
worker-cleanup pattern really does crash -- by its nature, whether
Python's/Qt's deferred deletion actually lands within one
`processEvents()` call is timing-dependent, and it was observed to pass
inconsistently across repeated full-suite runs while preparing this
release (unaffected by any change in this version -- it exercises a
tiny, self-contained `TinyWorker` fixture, not any of this app's real
code paths). Flagged here for transparency rather than silently
ignored; not fixed in this release, since touching a GC-timing test is
its own risk and this is meant to be a narrowly-scoped emergency fix.
If it fails for you locally, re-running the suite should show it pass.

### Test steps (Gal)

1. Launch LogScan (v4.9.14) -- confirm the title bar reads "LogScan
   v4.9.14". Since the index already finished building on your machine
   during your third launch attempt of v4.9.13, this launch should be
   back to its normal, fast speed -- no long pause.
2. **The real regression-proof test** (harder to verify directly on
   your machine, since the index is already built there): if you ever
   need to test against a **fresh, empty database** (e.g. via a new
   `--db` path, or ask me and I'll walk you through it), the window
   should appear immediately, every time, even before any data has been
   ingested -- confirming the launch path itself no longer does any
   index-building work.
3. **Query language, AC1 (IN-list shorthand):** in Log Explorer's search
   box, try `severity:(ERROR,FATAL)` -- should return the same rows as
   `severity:ERROR OR severity:FATAL`.
4. **Query language, AC2 (clear operator errors):** try `error + warn`
   -- should show a clear error message explaining `+` isn't a
   supported operator (use `AND`/`OR`/`NOT` instead), not silently
   return zero results.
5. **Query language, AC3 (syntax hint):** hover over the search box, or
   the small "?" label just to its right -- both should show a tooltip
   listing the full supported query syntax with an example.
6. Re-run the full suite: `python -m pytest tests/ -v` -- 256 tests
   should pass (up from 248 in v4.9.13; +4 for this version's own
   regression tests, +3 for US-23's `search_service.py` integration
   tests, +1 for the new syntax-hint tooltip test). If exactly one test
   fails --
   `test_deleteLater_connected_to_finished_can_delete_the_worker_before_wait_is_called`
   -- see "A known, pre-existing, unrelated test flake" just above;
   re-run and it should pass.

## v4.9.15 — reentrant row-click detail-panel corruption fix + index-race fix (2026-08-16)

AC per Gal: "UI stall again" (logscan.log showing 7 overlapping
`context_lines()` calls piling up in one second under heavy concurrent
load: a giant multi-file folder import + a 1M-row file storing at the
same time) plus "the expand action ... not working can't enlarge record
detail."

**Root cause:** `_render_detail()` blocks on `context_lines()` via a
nested `QEventLoop`, which pumps events -- so clicking a SECOND row while
the first is still loading genuinely re-enters `_render_detail()`. Qt's
nested loops unwind innermost-first, so the second click always finishes
rendering completely before the first, stale call resumes -- which used
to go ahead and append its own outdated context panel onto the second
row's already-finished panel, corrupting it. This is very likely also the
real explanation for the long-unreproduced "expand doesn't work" reports.

**Fix:** a generation counter (`_detail_render_generation`) lets a stale
render recognize it's been superseded and abandon itself instead of
touching the layout. New regression test
(`test_clicking_a_second_row_while_the_first_is_still_loading_never_corrupts_the_panel`)
reproduces the real reentrancy deterministically (no sleeps) and confirmed
the bug before the fix (2 context panels instead of 1) and its absence
after.

**Also fixed, found via the same test:** two rows clicked before the new
`idx_log_records_source_line` index exists could race on `CREATE INDEX`,
one raising "already exists" (caught, but that click's context silently
came back empty). `schema.py`'s `CREATE INDEX` now also says
`IF NOT EXISTS`, making the race harmless.

**Not fixed, disclosed:** under this much concurrent background thread
activity (multiple simultaneous imports + a huge single-file store),
Python's GIL means some slowdown is real and expected, not a bug on its
own -- backgrounding keeps the window's message loop *able* to run, it
doesn't make the competing work free. If stalls persist without the
reentrant-click pattern, that's the next thing to look at.

1 new test in `test_explorer_filters.py`. 257 tests total (up from 256).

### Test steps (Gal)
1. Launch v4.9.15 -- title bar reads "LogScan v4.9.15".
2. Click through rows quickly, including while a big import is still
   running -- the detail panel should always show the LAST row you
   clicked, cleanly, never a mix of two rows' content.
3. Try Collapse/Expand again after rapid clicking -- should reliably do
   what it says.
4. `python -m pytest tests/ -v` -- 257 should pass.

## v4.9.16 — US-15: Overview Dashboard, real widgets (2026-08-16)

Picked up the next open user story after Gal confirmed v4.9.15's search
bar/import fixes tested well and asked to "proceed with USs." Through
v4.9.15, Overview Dashboard (the very first screen the app opens to) had
never been more than the original US-13 shell: fixed sample numbers, no
matter what was actually ingested -- the same gap US-09/US-10/US-11
closed for Issues/Alert Center back in v4.8, just never closed here.

**What's new -- all five widgets named in the backlog (US-15 AC1), real
once any data exists, same placeholder-until-then behavior as every other
view:**
1. **Volume over time** -- a time histogram (reusing Explorer's own
   `HistogramWidget`) of every ingested record.
2. **Error rate trend** -- the same kind of histogram, ERROR+FATAL records
   only. **Interpretation call, flagged for Gal:** charted as error
   *volume* over time, not a percentage of total volume -- a ratio can
   read as "100% error rate" during a quiet stretch with only a couple of
   records, which is misleading; a volume trend matches how Alert
   Center's own spike detection already thinks about "unusual ERROR/FATAL
   activity." Say the word if you actually want a true ratio.
3. **Top issues** -- the same real US-09/US-11 ranked list Issues already
   shows, top 5 here.
4. **Top sources** -- new: the 5 sources with the most records, most
   first.
5. **Active alerts** -- the same real US-10 spike detections Alert Center
   already shows, top 5 here.

**Deep links (US-15 AC3, "click a spike → land on filtered Log
Explorer" from the original UX story):** click-and-drag on either
histogram jumps to Log Explorer filtered to exactly that time window (the
error histogram also pre-selects ERROR/FATAL); a "View in Log Explorer →"
button under each chart does the same without needing a drag; clicking a
Top Sources row jumps to Explorer filtered to just that one source;
clicking a Top Issues or Active Alerts row jumps to Issues / Alert
Center. New `ExplorerView.apply_external_filter()` is the general
mechanism this runs on -- a public method any other view can use to land
on Explorer pre-filtered, not a Dashboard-only hack.

**Startup-freeze safety (why this took real care, not just new widgets):**
this app has a hard history here -- v4.9.4 through v4.9.6 were three
separate rounds fixing the window freezing on Gal's real ~2.8M-record
database because expensive reads ran synchronously during startup.
Dashboard's five widgets need real database reads too, so `Startup
DetectionWorker` (the background thread already computing Issues'/
Alerts' own startup data) was extended to also compute Dashboard's four
extra reads on the SAME background thread, bundled as one
`DashboardStartupResult` -- Dashboard is never built with real data
directly on the UI thread during startup, same guarantee Issues/Alerts
already had.

New `SearchService.top_sources()` (one `GROUP BY`/`COUNT(*)` query) and
`SearchService.timestamps_for_volume()` (a lightweight single-column read,
not a full row fetch) back the new widgets -- both cheap independent of
total record count/table size.

23 new tests (7 in `test_search_service.py` for the two new SearchService
methods, 4 in `test_explorer_filters.py` for `apply_external_filter()`,
12 in the new `test_dashboard.py`), plus `test_startup_detection_worker.py`
updated for the extended worker signal. 280 tests total (up from 257).

### Test steps (Gal)
1. Launch v4.9.16 -- title bar reads "LogScan v4.9.16". Dashboard should
   open instantly, same as always, even against your real database.
2. With no data ingested (fresh install): Dashboard should still show the
   old placeholder sample numbers, not a blank/broken screen.
3. Add a few log files (Add Logs). Dashboard should update automatically
   the moment each finishes -- Volume Over Time and Error Rate Trend
   charts filling in, Top Sources listing your files with real counts,
   Top Issues/Active Alerts matching what Issues/Alert Center show.
4. Drag a selection across the Volume Over Time chart -- confirm you land
   on Log Explorer with that exact time window applied.
5. Click a row in Top Sources -- confirm you land on Log Explorer with
   ONLY that one source selected.
6. Click a row in Top Issues, then a row in Active Alerts -- confirm each
   lands on Issues / Alert Center respectively.
7. `python -m pytest tests/ -v` -- 280 should pass.

## v4.9.17 — time-range preset freeze fix: missing `timestamp` index (2026-08-16)

Picked back up after US-15/v4.9.16 shipped, per Gal's own instruction
("please check it after US 15 finished") on his report: **"it seems not
working well. Can't choose last hour logs or last 24 hours logs."**

**Root cause, from code inspection (not yet confirmed against Gal's real
database -- see "What this fix does NOT confirm" below):** `log_records`
has an index on `ingested_at`/`severity`/`source`/`format`, but never on
`timestamp`. `ExplorerView._preset_bounds()` -- the code behind "Last 1
hour"/"Last 24 hours"/"Last 7 days" -- is the ONLY caller of
`SearchService.time_bounds()` anywhere in this codebase, and it calls it
SYNCHRONOUSLY on the main/GUI thread every single time the preset combo
changes. Without an index, that's a full unindexed table scan
(`SELECT MIN(timestamp), MAX(timestamp) FROM log_records ...`) -- instant
on the small databases this app is built and tested against, but real,
proportional-to-table-size work on Gal's actual ~2.8 million record
database, run right on the thread that draws the window. That would make
the app appear to simply not respond to the click -- which matches his
report exactly. (The search that follows a preset choice already runs on
`SearchWorker`'s own background thread, since v4.9.10, so it was never
part of this risk -- only the `time_bounds()` step feeding it was.)

This is the same failure shape, and gets the same fix, as v4.9.13/
v4.9.14's `idx_log_records_source_line` incident: a new
`ensure_timestamp_index()` builds `idx_log_records_timestamp` lazily --
deliberately NEVER added to the schema's unconditional startup DDL (doing
that once already broke Gal's launch outright, see v4.9.14 below). It's
called from `StartupDetectionWorker.run()`, the background thread US-15
already extended for Dashboard's own reads, so the one-time cost of
building this index over Gal's *existing* data happens off the main
thread. Every app launch after the first one post-upgrade starts with the
index already in place -- `time_bounds()` (and any future timestamp
filter/sort) stays fast from then on.

**What this fix does NOT confirm:** I don't have Gal's real database in
this environment, so I couldn't reproduce the freeze directly -- this is
the most concrete, evidence-backed cause I could find by inspection (a
genuinely missing index on a column now hit on every preset click, on a
2.8M-row table), not a confirmed-by-reproduction fix. Test step 7 below
is how to confirm it's actually resolved.

**One-time, self-resolving caveat, disclosed rather than hidden:** on the
very first launch after upgrading, there's a narrow window between the
window appearing (Explorer becomes real/interactive almost immediately)
and the background worker finishing the index build. A preset click
inside that specific window could still hit the old slow path once. This
cannot repeat after that first build completes -- and it's the same
accepted trade-off already shipped for `idx_log_records_source_line` in
v4.9.14. Separately, because the index build is now bundled into the same
worker run as Issues'/Alerts'/Dashboard's own startup reads, that very
first post-upgrade launch will take a little longer to swap those three
views from placeholder to real -- still entirely off the main thread, so
the window itself stays responsive throughout.

5 new tests: `test_timestamp_index_lazy_build.py` (4, mirroring
`test_context_lines_index_lazy_build.py`'s own proven pattern exactly --
`connect()` never builds it, `ensure_timestamp_index()` does, lazily,
idempotently, and the query planner actually uses it), plus 1 new in
`test_startup_detection_worker.py` confirming the worker's `run()`
actually builds it. 285 tests total (up from 280).

### Test steps (Gal)
1. Launch v4.9.17 -- title bar reads "LogScan v4.9.17".
2. On your real database, go to Log Explorer and pick "Last 1 hour" or
   "Last 24 hours" from the time preset dropdown. **This first click may
   still take a few seconds** (the one-time index build happening in the
   background) -- but the window itself should stay responsive/movable,
   not show "(Not Responding)".
3. Pick a different preset a second time (or restart the app and try
   again). This time it should be immediate.
4. Confirm the results table and histogram actually narrow to the
   expected window each time.
5. If you have your old `logscan.log` handy: look for a line starting
   `ensure_timestamp_index: built idx_log_records_timestamp in` --
   that's the one-time build completing, and it'll tell me exactly how
   long it took on your real data.
6. `python -m pytest tests/ -v` -- 285 should pass.
7. Most important step: let me know whether the presets actually respond
   now. If they still don't, that tells me my root-cause guess above was
   wrong (or incomplete), and I'll need a fresh `logscan.log` from right
   after you click one to keep digging.

## v4.9.18 — US-16: local alerting (threshold-based notifications) (2026-08-16)

Picked up the next open, Claude-owned user story after Gal's "please
proceed with the USs" instruction. Through v4.9.17, Alert Center
(`alerts_view.py`) was still exactly what US-10 shipped back in v4.8: a
live view of `DetectionService.active_alerts()` (spike detection only),
recomputed fresh on every rebuild, with no persisted state at all -- an
alert that had been showing for days and one that had just appeared
looked identical, there was no way to acknowledge or dismiss anything,
and nothing beyond spikes could ever appear there. `alerts_view.py`'s own
docstring had said as much explicitly: "Real alert rules (Threshold / New
error type / Anomaly / Absence) and the Triggered -> Acknowledged ->
Resolved lifecycle are US-16 ... still not built."

**Note on scope:** this project's stored requirements don't carry
Section 5.5's exact original wording verbatim (same situation already
disclosed for US-15's dashboard widgets) -- the four rule types and the
lifecycle below are a documented, defensible reading of the backlog
entry, not a verbatim spec. Flagging this so you can correct anything
that doesn't match what you actually had in mind.

**What's new -- a real, persisted alert-rule engine (`alert_service.py`,
`alert_rules.py`), four rule types, seeded with one enabled default rule
of each on first launch:**
1. **Threshold** -- fires when N records of given severities occur within
   an M-minute window (default: 10+ ERROR/FATAL in 5 minutes).
2. **New error type** -- fires the first time a US-09 error-clustering
   signature is ever seen (at most once per signature, ever -- no
   repeat-firing to manage).
3. **Anomaly (spike)** -- the same US-10 `detect_spikes()` this view
   already used, now wrapped with a real persisted lifecycle instead of
   recomputing "is it currently spiking" from scratch every rebuild.
4. **Absence (silence)** -- fires when a source has sent nothing for M
   minutes (default: 60), for any source that has sent at least one
   record before (a source that's never sent anything isn't "silent").

**Design decision worth calling out -- two rule types intentionally
anchor on different clocks:** Threshold anchors on the *data's own* most
recent timestamp, not real wall-clock time -- otherwise bulk-importing an
old historical log file could never trigger it (none of its records
would ever be "within 5 minutes of right now"). Absence is the opposite
on purpose: it anchors on real wall-clock time (specifically, when a
record was last *ingested*, not the timestamp inside it) -- "has this
live source gone quiet" is inherently a real-time question, and anchoring
it on data time would make it fire for every source the instant you
import an old file. Each rule type's docstring in `alert_service.py`
explains its own choice.

**Real Triggered -> Acknowledged -> Resolved lifecycle:** the Active tab
shows Triggered/Acknowledged alerts with Acknowledge/Resolve buttons; the
new History tab shows Resolved ones. Resolving is reachable directly from
Triggered too (you don't have to Acknowledge first).

**Repeated triggers are grouped, not spammed (AC3):** if the same
condition is already open (Triggered/Acknowledged), a repeat trigger just
bumps an occurrence counter and timestamp on the existing alert -- no new
row, no new notification. If it had already been Resolved, a repeat
within that rule's cooldown window (15-60 min depending on rule, all
configurable) silently reopens that same alert rather than creating a
duplicate; after the cooldown passes, a genuinely fresh alert is created.

**OS notifications, deliberately limited to things that just happened:**
a real desktop notification (via `QSystemTrayIcon`, no network involved,
stays inside the app's offline requirement) fires only when a LIVE
rebuild (after new data comes in) creates a genuinely new alert -- never
for a bumped/re-opened repeat, and never for the very first startup
computation (see below), since conditions that were already true before
you opened the app aren't something that "just happened."

**Manage Rules dialog:** a new "Manage Rules…" button on Alert Center
opens a dialog to add/edit/delete/enable/disable rules and their
parameters (severities, count, window, cooldown, source, silence
minutes) -- no code changes needed to tune or add rules going forward.

**Startup-freeze safety (same discipline as every view before it):**
the first-ever rule evaluation after upgrading has the most catching-up
to do, and `evaluate()` does real, size-proportional work (re-reading and
re-clustering records, same as `ranked_issues()`/`active_alerts()`
already did). So it runs on `StartupDetectionWorker`'s existing
background thread (already computing Issues'/Alerts'/Dashboard's own
startup reads, and v4.9.17's timestamp-index build) -- never synchronously
on the UI thread, same guarantee every other view already has. Two new,
always-empty-until-used tables (`alert_rules`, `alerts`) were added
directly to the schema's normal startup DDL rather than built lazily off
the background thread the way v4.9.17's `idx_log_records_timestamp` was --
`CREATE TABLE/INDEX IF NOT EXISTS` on a brand-new empty table costs
nothing regardless of how large `log_records` itself is, which is a
meaningfully different case from adding an index over an existing
multi-million-row table (the exact thing that caused the v4.9.13/14
incident). This distinction is called out directly in `schema.py`.

**Left unchanged, on purpose:** Overview Dashboard's own "Active Alerts"
widget (US-15) still reads straight from `DetectionService.active_alerts()`
-- it's a top-5 read-only preview, not the full Alert Center, so it
doesn't need the new rule engine wired in; clicking it still deep-links
to the real Alert Center where the full engine lives.

43 new tests: `test_alert_service.py` (18, new -- rule CRUD, all four
rule types firing/not-firing including the two time-anchoring choices
above, cooldown/grouping, full lifecycle, persistence across restart),
`test_notifications.py` (3, new), `test_alert_rules_dialog.py` (11,
new), `test_alerts_view.py` (rewritten, 8 total -- 4 carried over from
the old spike-only view plus 4 new: acknowledge/resolve through the real
view, the Manage Rules button, and the two notification-gating tests),
`test_search_service.py` (+7, for the two new `count_in_range()`/
`latest_ingested_at()` methods the rule engine reads through), plus
`test_startup_detection_worker.py` and `test_add_logs.py` updated for
the extended 4-argument `finished_ok` signal and the new default
New-error-type alert a single ingested record now legitimately produces.
328 tests total (up from 285).

### Test steps (Gal)
1. Launch v4.9.18 -- title bar reads "LogScan v4.9.18".
2. Open Alert Center. With data already ingested, you should see it open
   in "Active" mode (not the old placeholder sample list) -- possibly
   with a "New error type seen" alert already there, since that rule
   fires the first time each error signature is seen and your database
   already has plenty of history.
3. Click "Manage Rules…" -- confirm you can see all four default rules,
   edit one's parameters, and add a new rule (try a low-threshold test
   rule, e.g. "2+ WARN in 5 minutes", to make it easy to trigger).
4. Add a log file that would trip your test rule. Confirm a new alert
   appears in the Active tab, AND a desktop notification pops up (if your
   system tray supports it).
5. Click Acknowledge on that alert -- confirm its status changes and the
   Resolve button is still available.
6. Click Resolve -- confirm it disappears from Active and appears in the
   History tab instead.
7. Ingest the exact same kind of triggering data again within a few
   minutes -- confirm it does NOT create a second separate alert or fire
   a second notification (it should either bump the still-open one, if
   you didn't resolve it, or silently reopen the resolved one if you're
   within its cooldown window).
8. Restart the app -- confirm your rule changes and any Acknowledged/
   Resolved alerts are still there (persisted, not recomputed from
   scratch).
9. `python -m pytest tests/ -v` -- 328 should pass.

## v4.9.19 — real bug fix: OS notification crash on real Windows machines (2026-08-16)

Gal reported "there's a lot of tests failing (45)" immediately after retesting
v4.9.18 on his own machine, with a pasted failure list. This is a genuine bug
in US-16's OS notification code (`notifications.py`) that my own sandbox
structurally could not have caught, not an environment problem on Gal's
side.

**Root cause:** `notify_alert()`'s module-level singleton tray icon was
parented to whichever widget happened to be passed as `parent` on its
first call (`alerts_view.py` passes its own `AlertsView` instance) instead
of to the `QApplication` -- a straightforward operand-order bug (`parent
or QApplication.instance()` instead of `QApplication.instance() or
parent`) that directly contradicted the module's own docstring, which
already claimed the app-lifetime behavior. In production this bites the
instant any `AlertsView` is ever replaced/recreated; in the test suite it
bit on **every single test run**, because pytest-qt tears widgets down
between tests -- Qt's parent-child ownership deletes a QObject's children
along with it, so the tray icon's underlying C++ object got deleted the
moment the first test's `AlertsView` was torn down, but the Python-side
module reference was never cleared. Every later test that triggered a
live alert (any test ingesting a fresh ERROR record through a real
`MainWindow`, which is most of `test_dashboard.py`/`test_explorer_
filters.py`/`test_add_logs.py`, not just the alert-specific tests) then
called `.showMessage()` on a dangling reference and crashed with
`RuntimeError: libshiboken: Internal C++ object (PySide6.QtWidgets.
QSystemTrayIcon) already deleted`, which pytest-qt surfaces as "Exceptions
caught in Qt event loop" for whatever test happened to trigger it --
explaining the wide, seemingly-unrelated blast radius across 45 failures
from one root cause.

**Why my own test run never caught this:** two independent reasons, both
now closed. (1) This sandbox always runs with `QT_QPA_PLATFORM=offscreen`,
which reports no system tray at all -- `_get_tray_icon()` returned `None`
before ever reaching the buggy parenting line, so the buggy code path
never even executed here. (2) Every existing test that DOES force
`isSystemTrayAvailable()` to `True` also monkeypatches `showMessage()`
itself (required to test headlessly without a real tray), which happens
to bypass the exact native call that's what actually raises -- so even
forcing the tray "available" in a test wasn't enough on its own to
reproduce the crash.

**Fix, two layers:** (1) the operand order is corrected -- the singleton
is now unconditionally parented to `QApplication.instance()`, matching
what the docstring always claimed; `parent` is only ever a fallback for
the practically-impossible case that no `QApplication` exists yet. (2)
Belt and suspenders: every reuse of the singleton is now checked with
`shiboken6.isValid()` first and silently rebuilt if it's gone stale, so
even a future regression of (1) degrades to "sends a fresh notification"
instead of crashing the event loop.

**New regression test that actually reproduces the real crash:**
`test_notify_alert_survives_its_original_parent_widget_being_destroyed`
deliberately does NOT monkeypatch `showMessage()` away -- it uses
`shiboken6.delete()` to simulate a parent widget being torn down (exactly
what happens between two pytest-qt tests, and what would happen in
production if a view were ever recreated), which is what makes it able to
catch this class of bug at all going forward. A second new test,
`test_notify_alert_is_parented_to_the_app_not_the_caller_supplied_widget`,
asserts the parenting directly. 330 tests total (up from 328).

**Delivery-pipeline mistake found and fixed in the same pass:** separately
from the code bug above, Gal also caught that v4.9.18's files had been
pushed to his machine one directory level too deep
(`...\logscan_desktop_app\logscan_desktop_app\...` instead of
`...\logscan_desktop_app\...`), so his `run_app.py` was still running
v4.9.17 with none of US-16's code at all when he first retested. That was
corrected before this bug investigation even started; this version's
files are being pushed to the verified-correct path.

### Test steps (Gal)
1. Launch v4.9.19 -- title bar reads "LogScan v4.9.19".
2. Trigger a real alert (e.g. ingest a file with a new error signature, or
   trip a threshold/spike rule) and confirm a real desktop notification
   pops up from your system tray, same as before.
3. Trigger a second, different alert shortly after -- confirm that one
   notifies too (this is the exact scenario that used to crash: a second
   real notification after the first one's context had changed).
4. `python -m pytest tests/ -v` -- 330 should pass, including the two new
   ones in `test_notifications.py`.
5. Most important: let me know if you still see ANY test failures, and if
   so please paste the full failure list again the way you did this time
   -- that's what let me pin this down to one exact root cause instead of
   guessing.

## v4.9.20 — sidebar nav badge counters (Issues, Alert Center) now real (2026-08-17)

Gal: "need to fix the counters of issues and alert center" -- pointing at
a screenshot circling the sidebar's `Issues (107)` and `Alert Center (2)`
badges, unchanged no matter what was actually ingested.

**Root cause:** this was a known, disclosed gap, not a new regression --
`claude/us-15-dashboard-notes.md`'s "Not yet in scope" section already
named it back in v4.9.16: "The sidebar's own nav badges (`Issues (107)`,
`Alert Center (2)`) still show the static US-13 placeholder numbers."
`main_window.py`'s `NAV_ITEMS` table built each button's full label text
-- including the "(N)" count -- exactly ONCE, at module import time, from
`sample_data.py`'s fixed placeholder constants. Nothing ever called
`.setText()` on those buttons again afterward. Meanwhile, Issues' and
Alert Center's own titles (right above their real lists) already tracked
the real count correctly on every rebuild -- the sidebar just never
followed them.

**Fix:** `IssuesView`/`AlertsView` each gained a `countChanged` Qt signal,
emitted every time their own title's count changes (both the real-data
branch and the placeholder branch of `_rebuild()`), plus a
`current_count` attribute holding that same value. `MainWindow` connects
to both signals and keeps `self.nav_buttons["issues"|"alerts"]`'s label
in sync automatically -- covering every path that can create or replace
those views: the normal synchronous path, the lazy-startup path
(`main.py`'s real entry point), the background-worker-ready path, and
the background-worker-error fallback path all route through one shared
`_wire_nav_badge()` helper, so there's exactly one place this logic lives
rather than four copies that could drift.

**Alert Center's badge counts ACTIVE alerts only** (Triggered +
Acknowledged), matching that view's own title exactly -- Resolved/History
alerts are deliberately excluded, same convention the view already had
before this fix, just now also reflected in the sidebar. Acknowledging or
Resolving an alert updates the badge immediately, not just on the next
ingest.

3 new/extended tests prove this: `test_add_logs.py`'s existing end-to-end
ingestion test now also asserts the sidebar badge before and after real
data arrives, AND after resolving an alert;
`test_lazy_main_window_construction.py`'s existing lazy-swap test asserts
the badge on the actual production startup path (`lazy=True`), not just
the synchronous path every other test uses. 330 tests total (same count
as v4.9.19 -- these extend existing tests rather than add new ones, since
the existing end-to-end tests were already the right place to assert
this).

### Test steps (Gal)
1. Launch v4.9.20 -- title bar reads "LogScan v4.9.20".
2. Before ingesting anything (fresh install, or before Add Logs has run):
   confirm the sidebar still shows the placeholder numbers ("Issues (107)",
   "Alert Center (2)") -- unchanged from before, this is expected.
3. Add a log file. Confirm the sidebar's "Issues (N)" and
   "Alert Center (N)" badges update to real numbers, matching what each
   view's own title shows once you click into it.
4. Acknowledge, then Resolve, an alert in Alert Center. Confirm the
   sidebar's "Alert Center (N)" count drops immediately (Resolved alerts
   don't count).
5. `python -m pytest tests/ -v` -- 330 should pass.

## v4.9.21 — live-rebuild freezes fixed (Dashboard/Explorer/Issues/Alert Center), plus collapsible sidebar/panels (2026-08-17)

Gal, after uploading a fresh real logscan.log: "we need to find a
solution for the long time waiting for db savings to finish till the UI
return to be responsive. Its really makes the work harder with the app"
-- then, mid-investigation, pointed directly at the worst offender: "the
rebuiled of the dsshboard_view takes a lot of time". Separately, in the
same round: "please also make all the bars and side bars expandable and
collapsible".

### Part 1: the freeze fix

**Root cause:** Gal's own log proved it beyond doubt --
`distinct_sources: 43 sources in 20.283s`, `_run_search: full
filter->search->render cycle took` up to 24.096s, `Dashboard: rebuilt in`
up to 21.509s, all logged on `[MainThread]`, repeating once EVERY time a
file finished being ingested (his log showed a 21-file batch import, with
individual freeze rounds spanning roughly 9-52 seconds each -- several
minutes of "(Not Responding)" across the whole batch). Log Explorer's own
`search()` call had already been backgrounded (v4.9.10), and
`context_lines()` too (v4.9.13) -- but four other reads, each triggered
by `IngestedStore.resultsChanged` (i.e. every time Add Logs finishes
storing a file), were still running synchronously, direct on the UI
thread, every single time:

- `ExplorerView._rebuild_sources()` → `SearchService.distinct_sources()`
- `DashboardView._rebuild()` → `DetectionService.ranked_issues()` +
  `.active_alerts()` + `SearchService.top_sources()` +
  `.timestamps_for_volume()` (×2) -- five reads, back to back
- `IssuesView._rebuild()` → `DetectionService.ranked_issues()` (again,
  redundantly with Dashboard's own call -- a pre-existing inefficiency,
  not something this fix introduces or removes)
- `AlertsView._rebuild()` → `AlertService.evaluate()`

This exact combination -- expensive DB reads that were fine on a small
database but scale with real data size, all still on the UI thread on
every live rebuild -- was a previously-disclosed, deliberately-deferred
gap (see `claude/backlog-user-stories-v1.md`'s 2026-08-16 "main-thread
performance fix deliberately deferred" entry, and `alerts_view.py`'s own
docstring, which called this out explicitly at the time). This is that
fix.

**Fix:** four new small background-thread workers --
`distinct_sources_worker.py`, `dashboard_rebuild_worker.py`,
`ranked_issues_worker.py`, `alerts_evaluate_worker.py` -- each mirroring
`search_worker.py`'s already-proven pattern exactly: its own SQLite
connection (safe under WAL mode, same as every other worker in this
project), started from the view's `_rebuild()`, consumed via a nested
`QEventLoop` so Qt keeps processing paint/input events (and the window
stays responsive) for however long the real query takes, with the same
`worker.wait()`-before-`deleteLater()` teardown ordering that fixed
v4.9.12's "SearchWorker already deleted" crash, and the same `":memory:"`
synchronous bypass every other worker already uses (so the ~330-test
suite's in-memory test databases are completely unaffected). Dashboard's
worker bundles all five of its reads into one background-thread pass
(mirroring `StartupDetectionWorker`'s already-proven "one thread, one
connection, several reads" bundling for the one-time startup read) rather
than four separate round-trips. `AlertsEvaluateWorker` persists (commits)
its `evaluate()` pass the same way the old synchronous call did, and
hands back which alerts were newly created so `AlertsView` can still fire
OS notifications for them -- that stays on the main/GUI thread, never
inside the worker, since it's a system-tray call.

Each of Explorer's/Dashboard's/Issues'/Alerts' `_rebuild()` methods now
blocks (via the nested event loop) rather than freezes -- the window
keeps painting and accepting input throughout, the same fix already
proven for Explorer's own search.

16 new tests (4 workers × correctness/off-main-thread/error-handling, in
`test_distinct_sources_worker.py`/`test_dashboard_rebuild_worker.py`/
`test_ranked_issues_worker.py`/`test_alerts_evaluate_worker.py`, plus
`test_live_rebuild_workers.py`'s 4 end-to-end tests against a REAL
on-disk database -- deliberately not `":memory:"`, so these genuinely
exercise the new background path rather than the synchronous bypass every
other test in this suite takes).

### Part 2: collapsible sidebar and filter panel

Log Explorer's "Record detail" panel already had a collapse/expand
toggle (v4.9.13). Extended the same header-stays/content-toggles pattern
to two more places:

- **Main left navigation sidebar:** a new ◀/▶ button next to the
  "LogScan" label collapses the sidebar down to a narrow, icon-only strip
  (each nav button keeps just its emoji, e.g. 🔍) or expands it back to
  full width with labels and live badge counts. Fully clickable/
  navigable either way -- collapsing only changes what's drawn, not what
  works -- and hovering an icon-only button still shows its full label
  via a tooltip. The Issues/Alert Center badge counts (v4.9.20) keep
  updating in the background even while collapsed; they're just not
  drawn until you expand again.
- **Log Explorer's filter panel** (Severity/Source/Tags/Time range): a
  new "▲ Collapse"/"▼ Expand" button in its own header hides/shows just
  the controls underneath, same as the detail panel already does. Your
  checked filters are completely unaffected by collapsing -- it's purely
  visual, search still runs on whatever's actually checked.

8 new tests in `test_collapsible_panels.py` cover both.

354 tests total, up from 330 in v4.9.20 (16 new for the freeze fix, 8 new
for the collapsible panels).

### Test steps (Gal)
1. Launch v4.9.21 -- title bar reads "LogScan v4.9.21".
2. Add a batch of several log files at once (the more records already in
   your database, the more this matters). Confirm the window stays
   responsive throughout -- no more "(Not Responding)" while Dashboard/
   Explorer/Issues/Alert Center refresh after each file finishes.
3. Click the ◀ button next to "LogScan" in the top-left. Confirm the
   sidebar shrinks to icons only, and clicking a nav icon still switches
   views correctly. Click ▶ to expand it back.
4. In Log Explorer, click "▲ Collapse" above the filter controls
   (Severity/Source/Tags/Time range). Confirm the controls hide but the
   header (with a "▼ Expand" button) stays visible; click it to bring the
   controls back, and confirm your filter selections weren't reset.
5. `python -m pytest tests/ -v` -- 354 should pass.

## v4.9.22 — Zookeeper logs now correctly detect WARN/ERROR severity (2026-08-17)

Gal, after uploading a real Zookeeper.log (74,380 lines): "hi the
zookeeper logs aren't parsed correctly. Need to find a way to catch the
warning and errors lines in their logs."

**Root cause:** Zookeeper's server log format is:

```
TIMESTAMP - LEVEL  [context] - message
```

for example:

```
2015-07-29 17:41:41,536 - INFO  [main:QuorumPeerConfig@101] - Reading configuration from: /etc/zookeeper/conf/zoo.cfg
2015-07-29 17:41:41,733 - WARN  [WorkerSender[myid=1]:QuorumCnxManager@368] - Cannot open channel to 2 at election address /10.10.34.12:3888
2015-07-29 19:54:21,146 - ERROR [CommitProcessor:1:NIOServerCnxn@180] - Unexpected Exception:
```

None of the existing patterns in `LOG_FORMATS` (in `parsers.py`, vendored
byte-for-byte into `_vendored_ingestion/_vendored_parsers.py`) matched
this shape. The closest, `skybox_level_dash`, requires the severity level
immediately after the timestamp with no `- ` in between, and has no
bracket-context group at all -- so it doesn't match Zookeeper's `TIMESTAMP
- LEVEL [context] - message` layout. Because nothing matched, every
single Zookeeper line fell through to `format="unrecognized"` with
`header_fields={}` in the Parser Layer (`parser_layer.py`). That, in
turn, meant `normalizer.py`'s `severity=_normalize_severity(header.get
("level"))` always evaluated to `Severity.UNKNOWN` for every Zookeeper
line -- regardless of whether the raw text actually said `WARN` or
`ERROR` -- which is exactly why they weren't showing up correctly in Log
Explorer's severity filter, the Dashboard, Issues clustering, or Alert
Center.

**Fix:** added a new `zookeeper_dash_level_bracket_context` pattern to
`LOG_FORMATS_ROUND3` in both `parsers.py` and its vendored copy, inserted
before the generic `skybox_level_dash`/`skybox_timestamp_context`/
`skybox_timestamp_msg` patterns so this more specific shape gets first
crack at matching (otherwise `skybox_timestamp_msg`, being the most
generic timestamp-only pattern, would have swallowed every Zookeeper line
whole as one big unstructured message before this new pattern ever got a
chance).

The one real wrinkle: Zookeeper's own `[context]` field is frequently
*itself* nested-bracketed, e.g. `WorkerSender[myid=1]:QuorumCnxManager@368`
(the thread name embeds its own `[myid=1]`) or
`QuorumPeer[myid=1]/0:0:0:0:0:0:0:0:2181:QuorumCnxManager@368`. A naive
`\[(?P<context>[^\]]*)\]` (matching up to the *first* `]`, the same style
already used by several of the other bracket-based patterns in this file)
would have truncated at `[myid=1]` and left the rest of the line
dangling, unmatched. The fix uses a greedy `\[(?P<context>.+)\]` instead
-- since regex backtracking naturally walks back from the end of the
line, this correctly lands on the *last* `]` on the line (i.e. the one
immediately before ` - message`), capturing the full nested context
intact.

Verified against all 74,380 real lines in Gal's uploaded Zookeeper.log:
100% matched (0 unrecognized), with extracted level counts -- INFO
25,256 / WARN 48,507 / ERROR 617 -- exactly matching a raw `grep -c`
count of the same file. No context group ever "ran away" into the
message across the whole file (max captured context length: 78
characters).

7 new tests in `tests/test_zookeeper_log_format.py`, using real excerpted
lines from Gal's uploaded file (not hand-built objects, per this
project's usual "real bug caught via real data" convention): severity
extraction for INFO/WARN/ERROR, the nested-bracket-context case
specifically, timestamp parsing, message extraction (including a real
trailing-space edge case straight from the file), severity-count
tallying, and one true end-to-end test confirming WARN/ERROR Zookeeper
records are actually findable through Log Explorer's real severity
filter checkboxes -- not just correctly parsed in isolation.

361 tests total, up from 354 in v4.9.21 (7 new for the Zookeeper format
fix).

### Test steps (Gal)
1. Launch v4.9.22 -- title bar reads "LogScan v4.9.22".
2. Add your Zookeeper.log file via Add Logs (drag-and-drop or browse).
3. Go to Log Explorer. Confirm rows show real severities (INFO/WARN/
   ERROR), not blank/Unknown, for lines that actually said WARN or ERROR
   in the raw file.
4. In the Severity filter panel, check only "ERROR". Confirm the results
   table narrows down to just the real ERROR lines (a large Zookeeper.log
   like this one typically has several hundred). Do the same for "WARN"
   only, and confirm that narrows to the (much larger) set of real WARN
   lines.
5. Open a couple of matching rows' record detail panel and confirm the
   Context/Logger info shown (e.g. something like
   `WorkerSender[myid=1]:QuorumCnxManager@368`) looks intact and correct
   -- not cut off partway through.
6. Check the Dashboard and Alert Center -- Zookeeper's WARN/ERROR volume
   should now be reflected in the top issues/alerts the same as any other
   correctly-parsed log format.
7. `python -m pytest tests/ -v` -- 361 should pass.

## v4.9.23 — three more real-world log-line shapes now get real severities, not UNKNOWN (2026-08-17)

While investigating the v4.9.22 Zookeeper fix, Gal ingested LogScan's own
diagnostic log (`logscan.log`) as a data source and spotted its own
`WARNING` lines showing `severity=UNKNOWN` too. He then uploaded two real
Hadoop/Spark YARN container logs from two different applications, which
turned out to cover two more distinct real-world shapes. This release
fixes all three with two new `LOG_FORMATS` patterns.

**Fix 1 — `log4j_style_level_bracket_thread`** (covers both LogScan's own
log and the first Hadoop container log)

Python's standard `logging` module's own default output format and the
classic log4j `PatternLayout` (`%d %p [%t] %c: %m%n`) are structurally the
same shape -- `TIMESTAMP[,fraction] LEVEL [thread] logger: message` --
differing only in whether the timestamp has a millisecond fraction and
the exact level spelling (`WARNING`/`CRITICAL` vs. `WARN`/`FATAL`). Two
real examples:

```
2026-08-17 20:32:46 WARNING [MainThread] logscan.logscan_desktop_app.views.dashboard_view: Dashboard: rebuilt in 1.193s (9 issues, 5 sources, 1 alerts, truncated=True)
2015-10-17 15:40:45,929 WARN [ResponseProcessor for block BP-1347369012-10.190.173.170-1444972147527:blk_1073742514_1708] org.apache.hadoop.hdfs.DFSClient: DFSOutputStream ResponseProcessor exception  for block BP-1347369012-10.190.173.170-1444972147527:blk_1073742514_1708
```

**Root cause:** no existing `LOG_FORMATS` pattern matched this shape --
the comma-fraction-requiring `skybox_*`/`zookeeper_*` patterns don't match
the no-fraction Python case, and none of them tolerate `[thread] logger:`
appearing directly after `LEVEL` either way. Every line fell straight
through to `format="unrecognized"`, which (same root-cause class as the
v4.9.22 Zookeeper fix) makes `normalizer.py`'s severity always
`Severity.UNKNOWN`.

**Fix:** one new `log4j_style_level_bracket_thread` pattern, whose
timestamp's `,fraction` is optional so it matches both real-world
variants, and whose `level` alternation includes both Python's own names
and the more common log4j spellings. `logger` is `\S+` (not `.+`) so it
can't accidentally swallow a message that itself contains a colon.
`normalizer.py`'s `_TIMESTAMP_FORMATS` already had entries for both
timestamp shapes, so no normalizer change was needed for this one.

Verified against all 1,559 real lines in `logscan.log` (100% matched,
level counts INFO 1,400 / WARNING 159, exactly matching the file's real
content) and 1,210 of 1,270 real lines in the Hadoop container log (100%
of actual header lines -- level counts INFO 1,206 / WARN 4 / ERROR 0,
exactly matching a raw grep count; the remaining 60 lines are unprefixed
multi-line continuation text like `Container killed on request. Exit
code is 137`, correctly left for `parser_layer.py`'s existing
continuation-line heuristic to fold into the preceding record's stack
trace, not something a header regex should match standalone).

**Fix 2 — `spark_log4j_slash_timestamp`** (covers the second Hadoop
container log, from a different application)

Right after the fix above, Gal uploaded a second real Hadoop/YARN
container log (`container_1440487435730_0039_01_0000151.log`, a Spark
executor's stdout/stderr). It turned out to be Spark's own default
`log4j.properties` layout -- a close cousin of fix 1, but with a
2-digit-year, slash-separated timestamp and no `[thread]` bracket at all:

```
15/09/01 18:14:40 INFO executor.CoarseGrainedExecutorBackend: Registered signal handlers for [TERM, HUP, INT]
15/09/01 18:19:50 ERROR executor.CoarseGrainedExecutorBackend: Driver 10.10.18.32:65488 disassociated! Shutting down.
```

**Root cause:** same class of bug -- no existing pattern matched this
shape at all. Ingesting the real file before this fix: all 488/488 lines
came back `format="unrecognized"`, `severity=UNKNOWN`.

**Fix:** one new `spark_log4j_slash_timestamp` pattern, added as its own
pattern (rather than folded into `log4j_style_level_bracket_thread`,
which would have meant making `[thread]` optional there and risking that
pattern over-matching lines it shouldn't). `logger` again uses `\S+` so a
message containing its own colon later on (e.g. `Driver
10.10.18.32:65488 disassociated!`) can never get misread as part of the
logger name. This one *did* need a `normalizer.py` change: a new
`_TIMESTAMP_FORMATS` entry, `"%y/%m/%d %H:%M:%S"`, since no existing
format covered a 2-digit slash-separated date.

Verified against all 488 real lines in the file: 483/488 matched (INFO
482 / ERROR 1, exactly matching a raw grep count). The other 5 are
legitimate non-log SLF4J banner lines at the very top of the file with no
timestamp of their own (e.g. `SLF4J: Class path contains multiple SLF4J
bindings.`) -- correctly left as standalone `unrecognized` records rather
than forced into a match.

**Test coverage:** 18 new tests total -- 11 in `tests/test_log4j_style_format.py`
(fix 1, covering both real files) and 7 in
`tests/test_spark_log4j_slash_timestamp_format.py` (fix 2), all using real
excerpted lines from Gal's own uploaded files (not hand-built objects, per
this project's usual "real bug caught via real data" convention):
severity extraction, format-tag verification, timestamp parsing
(including the 2-digit-year case), message extraction (including the
embedded-colon edge cases in both fixes), severity-count tallying, the
"legitimate non-matching preamble lines stay unrecognized" case, and one
true end-to-end test per fix confirming the newly-recognized records are
actually findable through Log Explorer's real severity filter checkboxes
-- not just correctly parsed in isolation.

379 tests total, up from 361 in v4.9.22 (18 new: 11 for fix 1, 7 for fix 2).

### Test steps (Gal)
1. Launch v4.9.23 -- title bar reads "LogScan v4.9.23".
2. Add your `logscan.log` (LogScan's own diagnostic log, if you still have
   the one you uploaded) via Add Logs. In Log Explorer, confirm its
   `INFO`/`WARNING` rows now show real severities, not blank/Unknown.
3. Add either (or both) of the two Hadoop/Spark container logs you
   uploaded via Add Logs. In Log Explorer, confirm their `INFO`/`WARN`/
   `ERROR` rows now show real severities too.
4. In the Severity filter panel, check only "ERROR". Confirm the results
   table narrows down to just the real ERROR lines across all three
   sources combined. Do the same for "WARN" only.
5. Open a couple of matching rows' record detail panel and confirm the
   message text looks intact -- in particular, check any row whose
   message contains its own colon or IP:port (e.g. the
   `10.10.18.32:65488 disassociated!` line) to confirm it wasn't
   accidentally cut off at that colon.
6. Check the Dashboard and Alert Center -- these sources' WARN/ERROR
   volume should now be reflected in the top issues/alerts the same as
   any other correctly-parsed log format.
7. `python -m pytest tests/ -v` -- 379 should pass.

**Important, still open:** the original Zookeeper.log severity report is
**not yet confirmed fixed on your machine**. My own testing shows the
v4.9.22 fix parsing your exact file content 100% correctly, and your own
`logscan.log` proves a genuine first-time-ever ingest of all 74,380
Zookeeper records happened while v4.9.22 was confirmed running -- yet you
still saw UNKNOWN severities. That's a real, unresolved discrepancy
between my testing and your environment. Please run
`diagnose_zookeeper_parsing.py` (already on your machine, in this
project's folder) and send me its output -- that's the next step to
figuring out what's different about your setup.

**RESOLVED 2026-08-18 -- see v4.9.24 below.** The mystery above turned
out to be a real, separate bug, unrelated to the regex fixes themselves:
`resync_source.py` (already delivered above) fixed it, confirming the
root cause was a dedup-on-reingest gap in the storage layer, not
anything wrong with the v4.9.22/v4.9.23 parser fixes.

## v4.9.24 — the real cause of "still UNKNOWN after the fix" found and fixed, plus a new HPC.log format

**Part 1: the Zookeeper/logscan.log mystery, solved.** After v4.9.23
shipped, Gal reported (with screenshots) that BOTH Zookeeper.log and the
newly-fixed `logscan.log` STILL showed `severity=UNKNOWN` in his actual
running app -- even though re-ingesting the exact same file content here
produced 100% correct results every single time. That contradiction,
happening identically for two unrelated parser fixes in a row, was the
real signal: the bug was never in the regexes.

**Root cause:** `LogStore.insert_many()` gives every record a
*deterministic* id (a hash of `file_path:byte_offset:line_number`) and
inserts with `INSERT OR IGNORE`, so re-scanning a file never creates
duplicate rows. That's correct and intentional -- but it has a side
effect nobody had designed for: once a given line has been ingested once,
re-adding that file later, even after a real parser fix ships, never
overwrites its already-stored severity, because `INSERT OR IGNORE` sees
"this id already exists" and silently skips it. Only brand-new appended
lines (byte offsets never seen before) get the benefit of a fixed parser.
Every line ingested before a fix keeps whatever severity it got the very
first time it was ever seen -- forever -- no matter how many times the
file is "re-added" through Add Logs or how many parser fixes ship
afterward.

**Fix (workaround, already delivered, now confirmed):** `resync_source.py`
(delivered alongside the v4.9.22 Zookeeper fix) deletes a source's
existing `log_records`/`ingested_files` rows so the next Add Logs pass is
a genuine from-scratch re-ingest. Gal ran it against both `logscan.log`
and `Zookeeper.log`, re-added both files, and confirmed: "great zookeeper
and hadop parsed correctly now." Both the v4.9.22 and v4.9.23 parser
fixes were correct all along.

**Not yet fixed as a real product feature:** right now, any future
`LOG_FORMATS` fix requires affected sources to be manually
`resync_source.py`'d and re-added, or old records keep their stale
severity forever. A proper "re-normalize existing records without
re-reading the file from disk" maintenance action would close this gap
permanently; tracked as an open backlog item, not built yet.

**Part 2: a new format gap -- HPC.log.** Right after confirming the fix
above, Gal reported a new source, `HPC.log`, also showing
`severity=UNKNOWN` across the board -- and his upload of the actual file
failed, so (per this project's "real bug caught via real data"
convention) he pasted real raw lines directly instead, across two
messages. Real examples:

```
372285 Interconnect-1T01 switch_module control 1141674579 1 no recent update
2567232 Interconnect-1T00 switch_module bcast-error 1074098602 1 Link error
2582655 Interconnect-1T00 switch_module bcast-error 1074220138 1 Link ok
443680 Interconnect-1N00 switch_module error 1144162586 1 link errors remain up: 4 down: 0
555 node-228 node status 1145894330 1 not responding
372552 gige2 gige fan.failed 1085962184 1 fan2 has failed
2560339 gige4 gige temperature 1073219346 1 warning
2560336 gige4 gige temperature 1073217844 1 critical
2560330 gige7 gige temperature 1073217400 1 normal
```

Shape: `<record_id> <node> <component> <state> <unix_epoch> <flag> <message>`
-- a public-dataset-style event record with no human-readable date or
severity keyword at all. Every line fell through to `format="unrecognized"`
(same root-cause class as every prior fix), which was doubly bad here:
not only was severity always UNKNOWN, the Timestamp column had nothing
real to show either, since `<unix_epoch>` (e.g. `"1141674579"`) isn't a
date string any existing pattern -- or `normalizer.py`'s strptime-based
`_TIMESTAMP_FORMATS` list -- could parse at all.

**Fix:** one new `hpc_cluster_numbered_event` pattern, plus three small,
deliberately narrow `normalizer.py` additions:
- A bare-Unix-epoch fallback in `_parse_timestamp()`, so `<unix_epoch>`
  now converts to a real timestamp (e.g. `1141674579` -> `2006-03-06
  19:49:39 UTC`) instead of falling back to ingestion time.
- One new `_SEVERITY_ALIASES` entry, `"NORMAL": Severity.INFO`, for the
  literal `"normal"` value seen in Gal's real data.
- A format-scoped severity fallback in `Normalizer.normalize()`, because
  severity in this dataset is genuinely split across two different
  positions depending on which `<component>` a line belongs to (confirmed
  from Gal's real pasted data, not a guess): for `switch_module`/`node`
  lines, `<state>` is sometimes a real severity word (`"error"`) but far
  more often just a category name (`"control"`, `"bcast-error"`,
  `"status"`, `"fan.failed"`) that ISN'T a severity -- e.g. `state=
  "bcast-error"` covers both `"Link error"` (bad) and `"Link ok"` (a
  recovery message, not an error!), so state alone can't safely be
  trusted there. For `gige`/`temperature` lines, `<state>` is just
  `"temperature"`, but the bare single-word `message` itself IS the
  severity (`"warning"` / `"critical"` / `"normal"`). The fallback only
  fires when `<state>` didn't already resolve to something real AND the
  message is a single whitespace-free token -- ordinary multi-word
  messages (`"Link error"`, `"not responding"`, `"fan2 has failed"`) are
  deliberately left honestly UNKNOWN rather than guessed at, since
  inferring their real severity from free-text content would be a
  judgment call, not a fact extractable from the data itself.

**Important caveat, unlike every other fix in this project:** this one is
built and verified from representative real sample lines Gal pasted (96
lines total across two messages, plus the one line visible in his first
screenshot), not the complete `HPC.log` file -- his upload attempt
failed. All 96 lines matched correctly, but if the real file turns out to
contain a `<component>`/`<state>` combination not seen in these samples
(e.g. a state value that's itself a severity word other than `"error"`,
or bare single-word messages using vocabulary beyond
warning/critical/normal), those cases won't be classified any
differently than they already safely are (UNKNOWN, never wrong) -- but
please re-test against the real file once you're able to upload it, or
paste more sample lines covering other `<component>`/`<state>`
combinations if the file itself still won't upload.

8 new tests in `tests/test_hpc_cluster_event_format.py`, using Gal's real
pasted lines verbatim: format-tag verification, epoch timestamp
conversion, the literal-`"error"`-state case, the bare-word-message
fallback case (all three of warning/critical/normal), an explicit test
that ambiguous multi-word messages stay UNKNOWN rather than getting
guessed at, the `module` field populating the Logger column, severity-
count tallying, and one true end-to-end test through Log Explorer's real
severity filter.

387 tests total, up from 379 in v4.9.23 (8 new for the HPC.log format
fix; no new tests needed for Part 1, since that was a real-data-confirmed
storage-layer bug already covered by `resync_source.py`'s existing
end-to-end verification, not a new code path).

### Test steps (Gal)
1. Launch v4.9.24 -- title bar reads "LogScan v4.9.24".
2. If you haven't already: re-run `resync_source.py --match "<source>"
   --yes` for any source whose data predates a parser fix, then re-add it
   via Add Logs. (You've already confirmed this works for `logscan.log`
   and `Zookeeper.log`.)
3. Add your `HPC.log` file via Add Logs (or, if the upload still fails on
   your end here, just confirm this against your real file directly in
   the app). In Log Explorer, confirm: `error`-state rows show ERROR;
   `temperature`-state rows with a bare "warning"/"critical"/"normal"
   message show WARN/FATAL/INFO respectively; `bcast-error`/`status`/
   `fan.failed`/`control` rows with ordinary sentence messages
   (`"Link error"`, `"not responding"`, etc.) still show UNKNOWN -- that's
   expected, not a bug, per the caveat above.
4. Open a few HPC.log rows' record detail panel and confirm the Timestamp
   column shows a real converted date (e.g. `1141674579` -> around
   2006-03-06), not a `~`-prefixed ingestion-time fallback.
5. In the Severity filter panel, check only "ERROR", then "WARN", then
   "FATAL" -- confirm each narrows to the right HPC.log rows.
6. `python -m pytest tests/ -v` -- 387 should pass.
7. If the real HPC.log file contains lines that still show UNKNOWN and
   you believe they shouldn't, paste a few examples (with their
   `<component>`/`<state>` values) so the pattern can be extended
   properly, the same way this fix itself was built.

## v4.9.25 — non-log "reference files" now flagged instead of shown as UNKNOWN, plus a new OpenStack Nova log format (2026-08-18)

**Part 1: reference files, flagged instead of misleading.** Gal uploaded
two more real files, `abnormal_label.txt` and `anomaly_labels.txt`, that
shipped alongside a Hadoop/OpenStack log dataset -- but they aren't logs
at all: `abnormal_label.txt` is a plain-text legend for which
WordCount/PageRank test-application runs were normal vs. had an injected
failure (`"Machine down: + application_1445087491445_0001"`), and
`anomaly_labels.txt` is a bare list of VM instance UUIDs with injected
anomalies. Neither has a timestamp or severity anywhere in it. LogScan
ingested both without crashing (every non-blank line just became its own
standalone `"unrecognized"` record, per `parser_layer.py`'s existing
design), but every resulting row then showed a misleading
`severity=UNKNOWN` in Log Explorer -- indistinguishable from a real log
LogScan simply failed to parse.

Asked directly "leave them out of Log Explorer entirely" vs. "flag them
distinctly in the UI," Gal's answer was to flag them: "Detect files where
no line has a recognizable timestamp, and tag them distinctly (e.g.
'reference file') instead of showing a wall of misleading UNKNOWN-severity
rows."

**Fix:** `ingest_pipeline.py` (the real, non-vendored bridge module --
`parser_layer.py`/`normalizer.py` stay untouched) now tags every record
from a file `"reference_file"` when **100% of that file's records** came
back `format="unrecognized"` -- deliberately the strongest possible
signal, not a heuristic score, so a real log that's mostly parsed
correctly but happens to have a few stray unrecognized lines (a normal,
expected thing -- see every format fix's own "N of M lines matched"
writeup above) never gets mistakenly flagged. Reuses the exact same
tag/filter machinery `"unrecognized"`/`"multiline"`/`"timestamp_fallback"`
already have:
- `search_service.py`'s `KNOWN_TAGS` gained `"reference_file"`, so it's
  now a checkbox in Explorer's Tag filter panel, same as the other three.
- `explorer_view.py`'s `tag_labels` gained a matching display label,
  `"Reference file (no log data found)"`.
- A tagged record's Severity column now shows `"N/A"` instead of
  `"UNKNOWN"` -- the underlying stored severity value is unchanged (still
  legitimately `UNKNOWN`), only the display text differs, so this reads as
  "this isn't a severity we could find" rather than "this is a real log
  line we failed to parse."

9 new tests in `tests/test_reference_file_tagging.py`, using the real
content shape from both of Gal's uploaded files: every record in a
reference-style file gets tagged, a real log file never gets tagged, a
real log with a few stray unrecognized lines mixed in never gets tagged
(the critical false-positive guard), an empty file doesn't trip the
`all()`-on-empty-list edge case, the tag is wired into `KNOWN_TAGS`, and
the Severity column shows `"N/A"` for a tagged record but still
`"UNKNOWN"` for an ordinary unrecognized one.

**Part 2: a new format gap -- OpenStack Nova service logs.** Right after
the reference-file question, Gal uploaded two more real files,
`openstack_abnormal.log` (18,434 lines) and `openstack_normal1.log`
(52,312 lines) -- real OpenStack Nova service logs (the standard LogHub
Nova dataset shape) -- with the message "same," pointing at the same
wall-of-UNKNOWN symptom already fixed once for HPC.log in v4.9.24. A
screenshot showed lines like:

```
nova-compute.log.2017-05-14_21:56:26 2017-05-14 21:56:25.531 2931 INFO ...
```

Verified from the two actual uploaded files this time, not the
screenshot alone -- every one of the real ~70,000 lines across both files
was checked before the pattern was written.

Shape: `<source_file> <timestamp> <pid> <level> <logger> [<request_context>] <message>`,
e.g.:
```
nova-api.log.2017-05-14_21:27:04 2017-05-14 19:39:01.445 25746 INFO nova.osapi_compute.wsgi.server [req-5a2050e7-... - - -] 10.11.10.1 "GET /v2/.../servers/detail HTTP/1.1" status: 200 len: 1583 time: 0.1919448
nova-compute.log.1.2017-05-16_13:55:31 2017-05-16 03:19:45.356 2931 ERROR oslo_service.periodic_task Traceback (most recent call last):
```

`<source_file>` is a synthetic per-line prefix the public LogHub dataset
prepends when it concatenates a cluster's separate log files together
(the original filename plus the timestamp that file was rotated/closed
at) -- captured but not wired to a display field, since `source` is
already the real path of the file Gal uploaded. Unlike log4j-style stack
traces, every single line in this format -- including every Python
traceback continuation line -- repeats its own full header, so no
multi-line grouping was needed the way it is for log4j; each traceback
frame simply becomes its own standalone record.

**Fix:** one new `openstack_nova_service_log` pattern in
`_vendored_parsers.py`, plus one small `normalizer.py` addition: a new
`"%Y-%m-%d %H:%M:%S.%f"` entry in `_TIMESTAMP_FORMATS` (this format's
timestamp, e.g. `"2017-05-14 19:39:01.445"`, is close to the existing
skybox-style `"2020-06-09 08:53:41,884"` format but uses a period instead
of a comma before the milliseconds, so it wasn't matched by anything
existing). No severity aliasing changes were needed -- `INFO`, `WARNING`,
`ERROR`, and `CRITICAL` (all four seen in the real files) were already
correctly mapped by `_SEVERITY_ALIASES`. One real edge case shaped the
regex itself: a traceback continuation line in `openstack_normal1.log`
ends immediately after the logger token with no message and not even a
trailing space (`"... 2931 ERROR oslo_service.periodic_task"`, then a
newline) -- the pattern uses `\s*` rather than `\s+` before the message
group specifically so that line still matches, with an empty message,
instead of falling through to `"unrecognized"`.

Verified against the complete real files, not just samples: ingesting
both uploaded files end to end through the real pipeline came back 0
unrecognized records and 0 UNKNOWN severities out of all 70,746 real
lines combined.

9 new tests in `tests/test_openstack_nova_service_log_format.py`, using
real lines from both uploaded files: format recognition, correct
severities (including the CRITICAL line), no record left UNKNOWN, the
period-millisecond timestamp parsing correctly, the logger field
populating, the bracketed request-context message coming through intact,
the empty-message traceback-header edge case, confirming a traceback
continuation line is its own record rather than grouped, and severity
count tallying.

405 tests total, up from 387 in v4.9.24 (9 new for the reference-file
tagging feature, 9 new for the OpenStack Nova log format fix).

### Test steps (Gal)
1. Launch v4.9.25 -- title bar reads "LogScan v4.9.25".
2. Re-add `abnormal_label.txt` and/or `anomaly_labels.txt` via Add Logs
   (if they're already in your store from before, run
   `resync_source.py --match "abnormal_label.txt" --yes` -- and the same
   for `anomaly_labels.txt` -- then re-add, same dedup gotcha as every
   other fix in this project). In Log Explorer, confirm their rows now
   show Severity `"N/A"` instead of `"UNKNOWN"`.
3. Open the Tag filter panel (left side, under Sources) and confirm a new
   "Reference file (no log data found)" checkbox appears; check it and
   confirm only the reference-file rows show.
4. Add your real `HPC.log`, `Zookeeper.log`, or any other real log source
   and confirm none of ITS rows ever show the "Reference file" tag or
   `"N/A"` severity -- that flag is exclusively for files where literally
   every line failed to parse.
5. Add `openstack_abnormal.log` and `openstack_normal1.log` via Add Logs.
   In Log Explorer, confirm rows show real severities (INFO/WARN/ERROR/
   FATAL) instead of UNKNOWN, and real timestamps (e.g. around
   2017-05-14/2017-05-16) instead of a `~`-prefixed ingestion-time
   fallback.
6. Open a few OpenStack rows' detail panel and confirm the Logger column
   shows values like `nova.osapi_compute.wsgi.server` or
   `oslo_service.periodic_task`.
7. In the Severity filter panel, check "ERROR" and "FATAL" together and
   confirm they narrow to the real ERROR/CRITICAL rows (e.g. the
   `keystonemiddleware.auth_token` "Unable to validate token" line and the
   `oslo_service.periodic_task` traceback lines).
8. `python -m pytest tests/ -v` -- 405 should pass.
9. If either uploaded OpenStack file still shows any UNKNOWN-severity or
   unrecognized rows once you test with your real files, paste a few
   example lines so the pattern can be extended, the same way this fix
   itself was built and verified against your real uploads.

## v4.9.26 — US-24: raw Java uncaught-exception dumps in Hadoop/Spark container logs now get real severity (2026-08-18)

**Policy change first:** starting today, per Gal's instruction ("we need
to open USs for all log formats we aren't support yet, please create USs
from now on for every log files format we fail to parse correctly"),
every real-world format gap now gets its own numbered User Story in the
`logscan-backlog` Jira-style artifact (a new "Format Support Backlog
(ongoing)" epic) AND a matching entry in the project's backlog doc,
opened as soon as the gap is found -- not just written up in this
changelog after the fact once it's fixed. This delivery closes out the
first story opened under that policy.

**US-24.** Right after v4.9.25 shipped, Gal reported (via a Log Explorer
screenshot, query `unknown or error or hpc`) a source,
`container_1485248649253_0187_02_000001.log`, showing UNKNOWN severity
across the board, with message text including `Exception in thread
"ContainerLauncher-7" java.lang.Error: ...` and `log4j:ERROR Either File
or DatePattern options are not set for appender [FILE].` -- but the
screenshot text was truncated, and the file itself hadn't been uploaded
(only LogScan's own diagnostic `logscan.log` had, confirming the path and
record count but not the raw content).

Per this project's "real data, verified against the complete file, never
a guess from a screenshot" convention, a US-24 story was opened as
Blocked and Gal was asked for either the real file or full untruncated
sample lines. He then uploaded six real files: three from
`application_1485248649253_0180` (`container_..._0000012.log` -- the
ApplicationMaster's own log; `container_..._000001.log` -- a
byte-identical duplicate upload; `container_..._0000021.log` -- a Spark
executor log) and three from `application_1440487435730_0039` (the same
application v4.9.23's `spark_log4j_slash_timestamp` fix was already
built and verified against -- re-running these confirmed that fix still
holds 100%, with the same 5 legitimate, already-disclosed SLF4J banner
lines as the only unmatched lines, exactly as documented in v4.9.23).

Note: none of these six real files contained the exact
`container_1485248649253_0187_02_000001.log` file or its literal
`log4j:ERROR ...` lines from the original screenshot (different
application -- `0187` vs. the uploaded `0180`/`0039`) -- but they're the
same general class of file and turned up a real, verified, distinct
format gap of their own, so that's what this delivery fixes. The
specific `log4j:ERROR Either File or DatePattern options are not set for
appender [FILE].` line from the original screenshot is still open --
flagged to Gal below.

**Root cause:** the two `container_1485248649253_0180_01_0000012.log`
lines starting with `Exception in thread "ContainerLauncher-15" ...` are
raw output from Java's default `Thread.UncaughtExceptionHandler` --
printed directly to stderr with NO log4j `PatternLayout` formatting at
all, unlike every other Hadoop/Spark fix in this project
(`log4j_style_level_bracket_thread`, `spark_log4j_slash_timestamp`), so
there's no leveled-log timestamp prefix whatsoever on the line. Every
`LOG_FORMATS` pattern requires some kind of recognizable prefix, so these
fell straight through to `format="unrecognized"` / `severity=UNKNOWN`,
same root-cause class as every prior fix.

A real edge case in the data itself, not a regex quirk: YARN interleaves
stderr from multiple `ContainerLauncher` threads without per-thread line
buffering, so two threads' dumps sometimes land on ONE physical line:
```
Exception in thread "ContainerLauncher-2" Exception in thread "ContainerLauncher-1" java.lang.Error: org.apache.spark.SparkException: Exception while starting container container_1485248649253_0180_01_000004 on host mesos-slave-09
```

**Fix:** one new `java_uncaught_exception` pattern,
`^Exception in thread "(?P<thread>[^"]+)" (?P<message>.*)$`, anchored on
only the FIRST quoted thread name -- everything after it, including a
second embedded "Exception in thread ..." from an interleaved thread, is
captured intact in `message` rather than lost or mis-split. Severity:
there's no `level` token on the line itself, but unlike
`hpc_cluster_numbered_event`'s genuinely ambiguous free-text messages,
"an uncaught exception crashed a thread" is unconditionally an error
condition every time -- a new format-scoped fallback in
`Normalizer.normalize()` sets `severity=ERROR` whenever this format
matched. Verified against the real
`container_1485248649253_0180_01_0000012.log` file: both real
`Exception in thread` lines (grep-confirmed at raw lines 239 and 528) now
correctly show ERROR, with their `\tat ...`/`Caused by: ...` continuation
lines still correctly grouped into `stack_trace` exactly as before (this
fix doesn't touch `parser_layer.py`'s vendored continuation heuristic at
all).

**Known remaining gap in the same file, NOT fixed here -- disclosed, not
swept under the rug:** some of these exceptions' own detail messages
contain embedded raw newlines with no leading whitespace (e.g. a
`YarnException`'s multi-line "Unauthorized request... \nThis token is
expired...\nNote: System times..." text). `parser_layer.py`'s
continuation heuristic (vendored byte-for-byte from US-05/US-06, stays
untouched per this project's established convention) only treats
indented/`Caused by:`/`... N more`-shaped lines as continuations, so
those specific unindented follow-on lines still surface as their own
separate UNKNOWN-severity records near the real Exception record, rather
than being merged into its stack trace. Nothing is lost or silently
wrong -- the text is still fully visible, just fragmented across a few
extra rows -- but fixing this properly means changing US-05/US-06's core
multi-line grouping heuristic, out of scope for this fix. Also
unchanged and left honestly UNKNOWN, same "a few stray unrecognized
lines in an otherwise-mostly-parsed file is normal" philosophy as every
prior fix: the `===...===`/"YARN executor launch context:" banner
sections (pure diagnostic dump text, no real severity signal in them at
all) and the 5 already-disclosed SLF4J banner lines in the `0039`
application's files.

7 new tests in `tests/test_java_uncaught_exception_format.py`, using
Gal's real uploaded file content verbatim, including the real
interleaved-double-exception-line edge case. 412 tests total, up from
405 in v4.9.25.

### Test steps (Gal)
1. Launch v4.9.26 -- title bar reads "LogScan v4.9.26".
2. Re-add `container_1485248649253_0180_01_0000012.log` (and its sibling
   container files) via Add Logs (or `resync_source.py --match
   "container_1485248649253_0180" --yes` first if it's already in your
   store from before this fix, same dedup gotcha as every prior fix). In
   Log Explorer, confirm the `Exception in thread "ContainerLauncher-..."`
   rows now show severity ERROR, not UNKNOWN.
3. Open one of those rows' detail panel and confirm the stack trace
   (`at java.util.concurrent.ThreadPoolExecutor...`, `Caused by:
   org.apache.spark.SparkException...`) is still attached underneath it,
   same as before this fix.
4. Confirm the `===...===` banner lines and `This token is expired...`/
   `Note: System times...` lines nearby still show UNKNOWN -- that's
   expected, not a bug, per the caveat above.
5. If you still have `container_1485248649253_0187_02_000001.log` (the
   ORIGINAL file from your first screenshot, application `0187`, not the
   `0180`/`0039` ones just fixed) available, please upload it or paste its
   `log4j:ERROR Either File or DatePattern options are not set for
   appender [FILE].`-style lines directly -- those specific lines weren't
   in any of the six files you sent, so they're still open.
6. Check the `logscan-backlog` artifact -- US-24 should now show status
   Done.
7. `python -m pytest tests/ -v` -- 412 should pass.

## v4.9.27 — US-24 closed: log4j's own self-diagnostic error lines now get real severity (2026-08-18)

Gal tracked down and uploaded the EXACT file from his original bug-report
screenshot, `container_1485248649253_0187_02_000001.log`, closing the
part of US-24 that v4.9.26 had explicitly left open. Verified against the
real, complete 580-line file: before this fix, exactly 2 lines were
UNKNOWN (raw lines 1 and 26) -- both are the literal `log4j:ERROR ...`
text from Gal's screenshot -- and both now correctly show severity ERROR.
0 lines dropped either before or after.

**Root cause:** `log4j:ERROR setFile(null,true) call failed.` and
`log4j:ERROR Either File or DatePattern options are not set for appender
[FILE].` are not ordinary application log lines at all -- they're log4j's
own internal self-diagnostic output (emitted by
`org.apache.log4j.helpers.LogLog`), printed straight to stderr with no
`PatternLayout` formatting, for the specific case where log4j fails to
initialize itself (here: it couldn't open `/opt/hdfs/spark.log` --
`Permission denied`). Because logging hasn't started yet when this fires,
there's no timestamp on the line, same situation `java_uncaught_exception`
(v4.9.26) already handles. Every `LOG_FORMATS` pattern expected some kind
of recognizable prefix, so these fell straight through to
`format="unrecognized"` / `severity=UNKNOWN`, same root-cause class as
every prior fix in this project.

**Fix:** one new `log4j_internal_diagnostic` pattern,
`^log4j:(?P<level>ERROR|WARN|FATAL|INFO|DEBUG)\s+(?P<message>.*)$`.
Unlike `java_uncaught_exception`, this format DOES carry a real severity
token right on the line (the word after `log4j:`), and every one of
ERROR/WARN/FATAL/INFO/DEBUG was already in `normalizer.py`'s
`_SEVERITY_ALIASES` -- no `normalizer.py` changes needed at all for this
fix, just the one new pattern in `_vendored_parsers.py`.

The first `log4j:ERROR` line is immediately followed by a full Java stack
trace (`java.io.FileNotFoundException: /opt/hdfs/spark.log (Permission
denied)` then 24 tab-indented `at ...` lines) -- this folds into the
record's `stack_trace` automatically, for free, via `parser_layer.py`'s
existing (untouched, vendored) continuation heuristic: the bare
`java.io.FileNotFoundException: ...` line matches the
bare-exception-classname continuation pattern, and the tab-indented
`at ...` lines match the indented-line continuation pattern. No changes
needed there. The second `log4j:ERROR` line (raw line 26) has no stack
trace after it and correctly stands alone as its own record -- confirmed
by test.

Also re-confirmed while verifying this fix: the same file contains 2 real
`Exception in thread "ContainerLauncher-..."` lines (raw lines 168 and
547), and v4.9.26's `java_uncaught_exception` fix correctly catches both
of those too -- this exact file exercises both halves of US-24 at once.

**Known remaining gap in the same file, NOT fixed here, same
already-disclosed class as v4.9.26:** 54 lines in this file are still
`unrecognized`/UNKNOWN -- all of them are the `===...===` /
"YARN executor launch context:" diagnostic banner sections (pure
env-dump text with no real severity signal in it at all), the same
already-documented, deliberately out-of-scope category as v4.9.26's
banner-line caveat. Nothing new here, and nothing lost -- just flagging
it stays consistent rather than silently going quiet about it now that
the headline UNKNOWN rows are fixed.

**US-24 is now Done.** Both halves of the original screenshot --
`Exception in thread "ContainerLauncher-7" java.lang.Error: ...` (v4.9.26)
and `log4j:ERROR Either File or DatePattern options are not set for
appender [FILE].` (this fix) -- are verified fixed against real,
complete files.

6 new tests in `tests/test_log4j_internal_diagnostic_format.py`, using
the real uploaded file's content verbatim (raw lines 1-30). 418 tests
total, up from 412 in v4.9.26.

### Test steps (Gal)
1. Launch v4.9.27 -- title bar reads "LogScan v4.9.27".
2. Re-add `container_1485248649253_0187_02_000001.log` via Add Logs (or
   run `resync_source.py --match "container_1485248649253_0187" --yes`
   first if it's already in your store from before this fix, same dedup
   gotcha as every prior fix).
3. In Log Explorer, search `unknown or error or hpc` (the same query from
   your original screenshot) and confirm the two `log4j:ERROR ...` rows
   now show severity ERROR, not UNKNOWN.
4. Open the `log4j:ERROR setFile(null,true) call failed.` row's detail
   panel and confirm the Java stack trace (`java.io.FileNotFoundException:
   /opt/hdfs/spark.log (Permission denied)`, `at java.io.FileOutputStream...`,
   etc.) is attached underneath it.
5. Confirm the `Exception in thread "ContainerLauncher-..."` rows in this
   same file also show ERROR (v4.9.26's fix, now double-confirmed against
   the exact original file).
6. Confirm the `===...===`/"YARN executor launch context:" banner lines
   nearby still show UNKNOWN -- that's expected, not a bug, per the
   caveat above.
7. Check the `logscan-backlog` artifact -- US-24 should now show status
   **Done**.
8. `python -m pytest tests/ -v` -- 418 should pass.

## v4.9.28 — real bug fix: redaction was mangling ordinary message text, not a parsing bug (2026-08-18)

Gal, testing `openstack_normal1.log` (fixed for severity in v4.9.25),
spotted a garbled message in Issues and asked: **"Are you sure the
parsing is correct? this files should include only normal open stack
logs. Please recheck the parsing of this logs."** The row in question
showed `severity=FATAL` and a message reading "Unable to validate
token=***REDACTED*** to fetch token data from identity server" -- and a
related ERROR row read "...validating token=***REDACTED***" with the
rest of the sentence simply gone. He also asked directly, mid-investigation:
**"it can be that the parser work correctly but I want to be sure its
real FATAL."**

**Severity parsing was verified correct -- not the bug.** Grep-confirmed
against the real uploaded file: raw line 52309 literally reads `... 25746
ERROR keystonemiddleware.auth_token [...] Bad response code while
validating token: 503`, and raw line 52311 literally reads `... 25746
CRITICAL keystonemiddleware.auth_token [...] Unable to validate token:
Failed to fetch token data from identity server`. The words `ERROR` and
`CRITICAL` are really, literally in the file -- LogScan is faithfully
extracting exactly what's there, `CRITICAL` correctly maps to
`Severity.FATAL` via the same `_SEVERITY_ALIASES` entry every other
format in this project already relies on, and this Nova/Keystone service
genuinely logged those levels itself. **"normal1.log" (from the public
LogHub OpenStack dataset) means "no synthetic anomaly injected for this
test run," not "zero real errors ever occur"** -- a real system, even
during ordinary operation, can and does emit occasional genuine
ERROR/CRITICAL events (here: a transient identity-server token-validation
failure, and separately, a `qemu-img` disk-cache-check failure with a
full real stack trace at raw lines 27179-27202). That's realistic
production noise, not a LogScan bug, and this severity/FATAL determination
is real, not a parsing artifact.

**The actual bug, found while re-verifying: the redaction step (US-01)
was corrupting message text with a false positive.** `normalizer.py`'s
`_redact()` "token" rule matched `\btoken\b\s*[:=]\s*(\S+)` unconditionally
-- intended to catch real secrets like `token=eyJhbGc...` or
`api_key: sk_live_xxxx`, but it can't tell a real key=value secret apart
from the word "token" simply appearing mid-sentence followed by ordinary
punctuation. Both real lines above hit this: `token: Failed` (the very
next word of the sentence) got redacted as if `Failed` were a secret
value, and `token: 503` (a real HTTP status code) got redacted the same
way -- silently replacing real, meaningful message content with
`***REDACTED***`, making the message *harder* to understand, the exact
opposite of what this feature exists for.

**Fix, deliberately scoped to only the demonstrated problem:** the
"token" category's pattern now captures its separator (`:` vs `=`)
separately, and a new plausibility guard applies ONLY to the colon form --
a `token: value` match is only treated as a real secret if `value` is at
least 8 characters. Real tokens/API keys/JWTs/hashes are essentially
always well past this length in practice; ordinary sentence words
("Failed") and short numbers ("503") fall under it and are now left
untouched. The `=` form (`token=value`) is untouched by this guard at
all -- an equals sign is essentially never natural sentence punctuation,
so it keeps redacting unconditionally exactly as before, with no risk of
under-redacting a short real secret written that way. `password`/
`passkey` are also left completely unchanged -- this fix only touches the
one category with a real, demonstrated false positive, per this
project's convention of fixing the evidenced bug rather than
speculatively rewriting adjacent, unverified-working code.

7 new tests in `tests/test_redaction.py` (the project's first dedicated
redaction test file), using both real lines from Gal's uploaded file
verbatim, plus true-positive checks confirming real secrets (both `=`
and long `:` forms) and password/passkey/email redaction all still work
exactly as before. Re-verified against the complete real 52,312-line
`openstack_normal1.log` file: severities unchanged (still ERROR/FATAL,
exactly as before -- confirming this was never a severity bug), messages
now intact. 425 tests total, up from 418 in v4.9.27.

### Test steps (Gal)
1. Launch v4.9.28 -- title bar reads "LogScan v4.9.28".
2. Re-add `openstack_normal1.log` via Add Logs (or run
   `resync_source.py --match "openstack_normal1" --yes` first if it's
   already in your store from before this fix, same dedup gotcha as every
   prior fix).
3. In Issues, find the FATAL "Unable to validate token..." issue --
   confirm the message now reads in full: "Unable to validate token:
   Failed to fetch token data from identity server" (no `***REDACTED***`
   in it).
4. Find the nearby ERROR "Bad response code while validating token: 503"
   issue -- confirm it also shows the full "503" instead of
   `***REDACTED***`.
5. Confirm both still show their real severities (FATAL and ERROR
   respectively) -- unchanged from before, since severity was never the
   bug.
6. If you have any real log lines with genuine secrets in them (a real
   API key, bearer token, or password), confirm those still show
   `***REDACTED***` as expected -- this fix should only stop false
   positives, never weaken real redaction.
7. `python -m pytest tests/ -v` -- 425 should pass.

## v4.9.29 — two more real "This token is expired.../Note: System times..." lines now get real severity, plus the Record Detail panel no longer forcibly re-expands on every row click (2026-08-18)

Two independent fixes, both from real reports the same day, delivered
together.

**Fix 1 — `yarn_expired_token_detail` / `yarn_system_time_sync_note`
formats.** Gal uploaded two more real files
(`container_1485248649253_0187_02_0000011.log` and `logscan.log`) with
**"another instance of messages with unknown severity."** This turned
out to be the exact gap v4.9.26's own writeup already disclosed but
deliberately did not fix at the time: two lines that sit inside a
`YarnException`'s `Caused by:` block --

```
This token is expired. current time is <ts> found <ts>
Note: System times on machines may be out of sync. Check system time and time zones.
```

-- have no leading whitespace and don't match any of `parser_layer.py`'s
vendored continuation patterns (`^\s+`, `^\s*at\s+`, `^\s*Caused by:`,
etc.), so they break out of the preceding YarnException record as their
own standalone `"unrecognized"`/UNKNOWN records instead of folding into
its `stack_trace`. Grep-confirmed against the real, complete 580-line
`container_1485248649253_0187_02_0000011.log`: exactly 3 occurrences of
each line (raw lines 178/199/557 for "This token is expired...",
179/200/558 for "Note: System times..."), the same file US-24's
`java_uncaught_exception`/`log4j_internal_diagnostic` fixes were already
verified against.

**Fix, same class as `java_uncaught_exception` (US-24):** two new
narrow `LOG_FORMATS_ROUND3` patterns, `yarn_expired_token_detail` and
`yarn_system_time_sync_note`, plus matching format-scoped severity
fallbacks in `normalizer.py`. Severities differ deliberately: the
token-expiry line unconditionally describes the cause of a real failure
(severity=ERROR, same reasoning as `java_uncaught_exception`); the
system-time note is Hadoop/YARN's own generic, always-identical
troubleshooting hint text printed as a courtesy alongside the real error
-- not itself an error condition (severity=INFO). **Disclosed honestly,
same as US-24's own writeup:** this does NOT re-attach these lines to
the YarnException record they're really part of -- doing that would
require changing `parser_layer.py`'s vendored continuation heuristic,
which stays out of scope per this project's established convention. What
it fixes is the actual visible symptom Gal reported: these lines no
longer show a misleading `severity=UNKNOWN`.

Verified against the real, complete file: before this fix, 54
unrecognized/UNKNOWN records (per v4.9.27's own writeup); after, 48 --
exactly the 6 lines above are now correctly classified, leaving only the
already-disclosed `===...===`/"YARN executor launch context:" banner
lines (pure env-dump text, no real severity signal, still out of scope).
0 records dropped either before or after. 10 new tests in
`tests/test_yarn_expired_token_and_system_time_note_format.py`, using
real excerpted lines from the uploaded file verbatim, including
regression checks that the surrounding `java_uncaught_exception` and
`spark_log4j_slash_timestamp` records are unaffected.

**Fix 2 — Record Detail panel no longer forces itself back open on
every row click.** Gal, mid-investigation of the fix above, reported a
separate, unrelated UX issue with two screenshots: **"please fix the
expand window for record detail, its interfere to my work."** The
screenshots showed Log Explorer's "Record detail" panel (at the bottom
of the results table) eating a large share of vertical space right after
being triggered, squeezing the visible results table down to about 14
rows while Gal was actively scanning a broad `unknown or failure or n/a`
query.

**Root cause:** `explorer_view.py`'s `_render_detail()` (called by every
row click) unconditionally set `self._detail_collapsed = False` and
re-showed the panel on every new row selection -- a deliberate
2026-08-13 design choice (AC at the time: "collapsing is a per-viewing
convenience, not a setting that should hide the NEXT record's detail
without the user noticing"). That reasoning doesn't hold for Gal's real
workflow of rapidly clicking through many rows of a broad severity/
UNKNOWN query: the panel forcibly re-expanding on every single click is
exactly the "interference" he reported.

**Fix:** `_render_detail()` no longer resets `self._detail_collapsed`.
Instead, it now applies the SAME visibility logic
`_toggle_detail_collapsed()` already uses --
`self.detail_scroll.setVisible(not self._detail_collapsed)` -- so a new
row respects whatever collapse/expand state the user last explicitly
chose via the "▲ Collapse"/"▼ Expand" button, exactly the same
persistence every other collapse/expand control in the app already has
(sidebar, filter panel). The detail content itself (fields, stack trace,
context lines) is still fully rebuilt on every row click regardless of
collapsed state -- nothing about which record is selected is lost, only
the panel's visibility now follows the user's own last choice instead of
being forced open every time.

One existing test,
`test_selecting_a_new_row_always_reopens_a_collapsed_detail_panel`,
directly asserted the OLD (now-reversed) behavior -- updated in place
(renamed
`test_selecting_a_new_row_keeps_the_detail_panel_collapsed_if_it_was_collapsed`)
to assert the new, intended behavior instead. One new companion test,
`test_selecting_a_new_row_keeps_the_detail_panel_expanded_if_it_was_expanded`,
confirms the common unchanged case (a row click while already expanded
stays expanded) still works exactly as before.

436 tests total, up from 425 in v4.9.28 (10 new for the YARN format fix,
1 new for the Record Detail panel fix, 1 existing test updated in place
to match the reversed behavior).

### Test steps (Gal)
1. Launch v4.9.29 -- title bar reads "LogScan v4.9.29".
2. Re-add `container_1485248649253_0187_02_0000011.log` via Add Logs (or
   run `resync_source.py --match "0000011" --yes` first if it's already
   in your store from before this fix, same dedup gotcha as every prior
   fix).
3. In Log Explorer, search for `"This token is expired"` -- confirm the
   3 matching rows now show severity ERROR, not UNKNOWN.
4. Search for `"System times on machines"` -- confirm the 3 matching
   rows now show severity INFO, not UNKNOWN.
5. Confirm the nearby `Exception in thread "ContainerLauncher-..."` rows
   still show ERROR (unaffected by this fix, from v4.9.26).
6. In Log Explorer, click any row so the Record Detail panel opens, then
   click "▲ Collapse" to collapse it.
7. Click several other rows in a row -- confirm the panel STAYS
   collapsed across every click (this is the fix -- before v4.9.29 it
   would forcibly re-expand on every single row click).
8. Click "▼ Expand" -- confirm the panel opens and shows the currently
   selected row's detail correctly.
9. Click a few more rows with the panel expanded -- confirm it stays
   expanded and updates to show each row's detail, exactly as before.
10. `python -m pytest tests/ -v` -- 436 should pass.

## v4.9.30 — US-25: pfSense syslog logs (filterlog/openvpn/dhcpd) now get real formats and severities (2026-08-18)

Picked up per Gal's "please proceed with your tasks by priority" --
US-25 was already opened (2026-08-18, To Do) with real sample data
already in hand, so it was the clearest next Format Support Backlog item
to implement without needing further input.

**Real evidence:** `complex_network_logs.txt` (Gal's earlier upload)
contains 3 real pfSense lines, one of each sub-shape, sharing one
BSD-syslog (RFC 3164) envelope with no year/timezone -- not matched by
any existing `LOG_FORMATS` pattern (`unix_date_message` requires a
day-of-week + timezone + year pfSense's syslog output doesn't carry):

```
Jun  8 14:45:00 127.0.0.1 filterlog: 5,,0,pfsense,wan,match,block,in,4,0x0,,64,12345,0,DF,6,tcp,40,192.0.2.50,198.51.100.10,45124,22,0,S
Jun  8 14:46:10 127.0.0.1 openvpn[1234]: user 'vpnuser' authentication failed from IP 203.0.113.88:41122
Jun  8 14:47:05 127.0.0.1 dhcpd: DHCPREQUEST for 192.168.1.105 from 00:11:22:33:44:55 via lan
```

**Fix:** three new patterns -- `pfsense_filterlog`, `pfsense_openvpn`,
`pfsense_dhcpd` -- plus one new format-scoped severity fallback in
`normalizer.py` for `pfsense_filterlog` only. `filterlog`'s message is
itself pfSense's own well-known CSV firewall-log encoding; its `action`
field (comma-separated field index 6, 0-based -- the 7th field, hand-
verified against the real sample line above, correcting the "5th field"
rough estimate in US-25's original story description before this real
sample was indexed precisely) is a real, mechanically-extractable enum
regardless of protocol, not free text -- `block`/`reject` -> WARN
(the firewall actively stopped real traffic), `pass` -> INFO. `openvpn`
and `dhcpd` messages are genuinely free text with no enum signal in the
one real sample line each carries, so both are deliberately left
UNKNOWN -- an honest outcome, not a silent guess, per this project's
established "don't guess severity from free-text content" convention.

**Timestamp, a deliberate design decision:** BSD syslog (RFC 3164) never
carries a year. Rather than fabricate one (which would silently
misrepresent the record's real date), these three new formats
intentionally do NOT add a year-less entry to `normalizer.py`'s
`_TIMESTAMP_FORMATS` -- they fall through to the existing, already-proven
"timestamp didn't parse -> use ingestion time, tag `timestamp_fallback`"
path instead. Format and severity are still correctly extracted either
way; only the exact calendar date is honestly left unresolved, same
treatment other already-shipped formats get when their timestamp can't
be trusted.

**Side effect also verified:** `complex_network_logs.txt` no longer
mis-tags as `reference_file` (v4.9.25's "100% unrecognized" heuristic no
longer fires now that 3 of its records are recognized) -- confirmed via
a real ingest of the complete file.

**Caveat, same class as HPC.log's original fix, disclosed in the story
itself:** built from only these 3 real sample lines inside a file that
reads as curated multi-vendor test/demo data, not a raw production
pfSense syslog capture. Flagged to re-verify against a real, complete
pfSense log file once available -- especially other `filterlog` action
values and less-common `openvpn`/`dhcpd` message shapes.

**Explicitly out of scope, unchanged:** the other 4 vendor sections in
the same file (Fortinet, Palo Alto, Cisco ASA, Cisco IOS) remain
`format="unrecognized"` -- this fix is scoped to pfSense only, per Gal's
original request. Real candidates for their own future numbered stories
if/when Gal wants them tackled.

13 new tests in `tests/test_pfsense_log_format.py`: 9 using the real
uploaded content verbatim (all 3 formats recognized, filterlog's real
`block` action -> WARN, openvpn/dhcpd correctly left UNKNOWN, no record
dropped, the untouched Cisco IOS line confirmed still unrecognized), plus
4 defensive completeness checks for the `pass`/`reject`/unexpected-value/
malformed-CSV branches of the action->severity mapping that aren't yet
evidenced in Gal's real data (clearly labeled as such in the test file,
not claimed as real-world evidence).

**US-25 is now Done.** 449 tests total, up from 436 in v4.9.29.

### Test steps (Gal)
1. Launch v4.9.30 -- title bar reads "LogScan v4.9.30".
2. Re-add `complex_network_logs.txt` via Add Logs (or run
   `resync_source.py --match "complex_network" --yes` first if it's
   already in your store from before this fix, same dedup gotcha as
   every prior fix).
3. In Log Explorer, confirm the 3 pfSense lines show real formats (not
   UNKNOWN) and real severities: the `filterlog` line shows WARN, the
   `openvpn` and `dhcpd` lines show UNKNOWN (honestly, since their
   messages are free text with no real severity signal in this sample).
4. Confirm the file's Tag column no longer shows "Reference file (no
   log data found)" for this source.
5. Confirm the other 4 vendor sections in the file (Fortinet, Palo Alto,
   Cisco ASA, Cisco IOS) are unchanged -- still UNKNOWN/unrecognized,
   since this fix is scoped to pfSense only.
6. If you have a real, complete pfSense syslog capture (not just this
   curated sample), upload it so this fix can be re-verified against
   production data, especially other `filterlog` action values.
7. `python -m pytest tests/ -v` -- 449 should pass.

## v4.9.31 — US-27: Zeek/Bro Modbus (ICS/SCADA) log support (2026-08-19)

**What changed:** Gal uploaded a real, complete Zeek `modbus.log` capture
(`modbus.1.log`, 75,427 lines) with "please add US to handle support for
the attached modibus logs" -- then confirmed the scope: "scada logs are
the modibus". A screenshot showed every row from this file with Severity
`N/A`, a real ingestion-time timestamp instead of any real event time,
and visibly jumbled Message/Source columns (a uid+IP address crammed into
one cell, a bare port number spilling into the next).

**Root cause:** this is Zeek/Bro's own self-describing tab-separated log
format -- a `#separator`/`#fields`/`#types` header block, one real
Modbus request/response observation per data row, and a matching
`#close` footer -- a completely different shape from any app/service log
LogScan previously supported. No `LOG_FORMATS` pattern recognized either
the header framing or the data-row shape, so every single line (header,
data, and footer alike) fell through to `format="unrecognized"`.

**Scope decision (Gal's, 2026-08-18):** narrow -- exactly this
`modbus.log` shape, not a generic Zeek `#fields`/`#types` TSV parser.
Zeek emits many other self-describing log types (`conn.log`, `dns.log`,
`http.log`, etc.) using the same header framework with different
columns; those remain unsupported and would need their own future story
if/when real samples of them turn up.

**Fix, two new patterns:**
- `zeek_modbus_meta_line` recognizes the 9 real `#`-prefixed structural
  lines (`#separator`, `#set_separator`, `#empty_field`, `#unset_field`,
  `#path`, `#open`, `#fields`, `#types`, `#close`) -- deliberately scoped
  to exactly these 9 known Zeek directive keywords, not any bare `#`
  line, so it can't accidentally swallow an unrelated comment line in
  some other `.log` file. These are structural metadata, not log
  events, so severity is honestly left UNKNOWN rather than guessed.
- `zeek_modbus_data_row` recognizes each real tab-separated observation
  row (`ts`, `uid`, `id.orig_h`, `id.orig_p`, `id.resp_h`, `id.resp_p`,
  `func`, `exception`). Two things needed for this beyond a normal new
  pattern:
  - **Timestamp:** Zeek's `ts` field is a Unix epoch *with fractional
    seconds* (e.g. `1445499126.906705`), which none of the existing
    `_TIMESTAMP_FORMATS` strptime patterns cover (they all need a
    human-readable date) and which the existing bare-integer-epoch
    fallback also rejects (it only accepts a pure digit string, no
    decimal point). Added a new float-epoch fallback in
    `normalizer.py`.
  - **Message:** unlike every other format in this project, a Modbus
    data row has no free-text message field at all -- just structured
    columns -- so falling back to the raw tab-separated line (the
    default behavior for formats with no `message` group) would have
    kept showing the exact same literal-tab jumbling from Gal's
    screenshot. Instead, `normalizer.py` now builds one clean, readable
    message directly from the already-captured fields for this format
    specifically (e.g. `"READ_COILS_EXCEPTION (uid=CSRpKp3j1eo85TFtcc,
    192.168.2.44:58606 -> 192.168.88.61:502,
    exception=GATEWAY_PATH_UNAVAILABLE)"`) -- a lossless recombination
    of real captured data, not a guess or fabrication.
  - **Severity:** `exception` is a real, mechanically-extractable enum
    (confirmed values across the complete real file: `-`,
    `ILLEGAL_FUNCTION`, `ILLEGAL_DATA_VALUE`, `ILLEGAL_DATA_ADDRESS`,
    `GATEWAY_PATH_UNAVAILABLE`), same "safely inferable from the format
    alone" reasoning as `pfsense_filterlog`'s `action` field (US-25).
    `-` (no exception returned) -> INFO. `ILLEGAL_FUNCTION` /
    `ILLEGAL_DATA_VALUE` / `ILLEGAL_DATA_ADDRESS` (the device rejected
    one specific request) -> WARN. `GATEWAY_PATH_UNAVAILABLE` (the
    target device/gateway was entirely unreachable -- a broader
    connectivity failure) -> ERROR.

**Verified against the complete real 75,427-line file:** 75,418 data
rows + 9 meta lines = 75,427 records, matching the file's own real line
count exactly, 0 dropped. Severity distribution across all real data
rows: INFO 26,233 / WARN 32,696 / ERROR 16,489 -- exactly matching a raw
`awk`/grep count of the file's own `exception` field values (`-`:
26,233; `ILLEGAL_FUNCTION`+`ILLEGAL_DATA_VALUE`+`ILLEGAL_DATA_ADDRESS`:
32,696 combined; `GATEWAY_PATH_UNAVAILABLE`: 16,489). 12 new tests in
`tests/test_zeek_modbus_log_format.py`, using real excerpted lines
(with their real raw line numbers cited) covering the header/footer
recognition, every real `exception` value's severity mapping, a
non-`_EXCEPTION`-suffixed `func` value, the readable-message rebuild,
and a defensive malformed-row completeness check.

**Test steps:**
1. Re-ingest `modbus.1.log` (after a `resync_source.py` pass, per this
   project's dedup-on-reingest gotcha, since this source was already
   ingested before this fix existed) and confirm rows show real
   `zeek_modbus_data_row`/`zeek_modbus_meta_line` formats instead of
   `N/A`/reference-file.
2. Confirm data-row timestamps show real 2015-era dates (from the
   file's own real `ts` field) instead of today's ingestion time.
3. Confirm the Message column now shows a clean, readable string (e.g.
   `"READ_COILS_EXCEPTION (uid=..., 192.168.x.x:port -> ...,
   exception=...)"`) instead of jumbled/run-together text.
4. Spot-check severities: rows with `exception=-` show INFO, rows with
   `ILLEGAL_FUNCTION`/`ILLEGAL_DATA_VALUE`/`ILLEGAL_DATA_ADDRESS` show
   WARN, rows with `GATEWAY_PATH_UNAVAILABLE` show ERROR.
5. Confirm the 9 header/footer meta lines (the `#separator`/`#fields`/
   etc. framing) are visible as their own recognized records, with an
   honest UNKNOWN severity (not guessed).
6. `python -m pytest tests/ -v` -- 461 should pass.

## v4.9.32 — US-26: archived/compressed log files (.gz/.zip/.tar(.gz)/.tgz/.rar) (2026-08-19)

**What changed:** Gal reported the real gap directly: "please add USs
with priority medium to add support in import and parsing archived files
such as: gz, rar, tgz etc." Before this fix, dropping a real .gz file on
Add Logs did NOT error -- it silently "succeeded" with exactly 1 record,
format="unrecognized", severity=UNKNOWN, whose message was the raw
gzip-compressed binary decoded as UTF-8 with `errors="replace"` (the
File Watcher opens every source as text, never designed for binary
input) -- the gzip magic bytes literally showed up as garbled text.
Worse than a clean failure: it looked like it worked.

**Two real scope decisions, both Gal's (asked directly, 2026-08-19):**
1. Full `.rar` support, not just `.gz`/`.zip`/`.tar(.gz)` -- a real,
   disclosed external dependency: no pure-Python RAR decompressor
   exists at all (the format is proprietary), so this needs the
   third-party `rarfile` package PLUS a real `unrar`/`unar`/`bsdtar`
   tool installed and on PATH on whatever machine runs LogScan.
2. One Source per file inside a multi-file archive -- dropping
   `logs.zip` containing `app.log` and `error.log` produces two
   distinct Sources in Log Explorer (`logs.zip/app.log`,
   `logs.zip/error.log`), not one merged blob.

**Fix:** a new module, `archive_ingest.py`, extracts every real file
inside a `.gz`/`.zip`/`.tar`/`.tar.gz`/`.tgz`/`.tar.bz2`/`.rar` archive to
a real temporary file, then runs each one through the exact same real
`ingest_file()` pipeline as a normal drop/browse -- zero changes to any
vendored module (`watcher.py`/`parser_layer.py`/`normalizer.py` all stay
byte-for-byte untouched). `ingest_file()` itself now checks the path's
extension first and dispatches archive paths internally, so
`IngestWorker`/`AddLogsView` (and every other existing caller) needed
zero changes -- they keep calling `ingest_file(path)` exactly as before.

**A real correctness detail, not just plumbing:** the vendored
Normalizer stamps every record's deterministic dedup id AND its
`source` field from the real file path it read
(`id=sha256(f"{file_path}:{byte_offset}:{line_number}")`, added
2026-08-12 for exactly this "re-adding the same file twice must never
double every record" reason). A temp extraction path is a brand-new
random path every single time the same archive is re-ingested -- left
uncorrected, that would have silently defeated dedup entirely for every
archive, worse than the already-disclosed dedup-on-reingest gotcha for
ordinary files (which at least dedups correctly on repeat imports).
`archive_ingest.py` rewrites every archived record's `id` and `source`
after normalization to a stable identity derived from the archive's own
real path plus the member's real internal name (e.g.
`C:\Users\gal\logs.zip/app.log`) instead of the ephemeral temp path --
confirmed via a real test: re-ingesting the same synthetic archive twice
produces the exact same ids both times.

**Verified against real content:** every `.gz`/`.zip`/`.tar`/`.tar.gz`/
`.tgz` test uses the real pfSense sample lines already verified in US-25
(`complex_network_logs.txt`), freshly packaged into synthetic archives
for this test (there being no pre-existing real archive of Gal's own
logs yet). Confirmed correct format/severity/message extraction through
every compression layer, correct per-member Source naming (including
nested subdirectories inside zip/tar), directory entries correctly
skipped (not ingested as empty files), and clear disclosed errors (never
crashes) for corrupt/empty archives.

**`.rar`, honestly disclosed limitation:** this development sandbox only
has `unrar-free` available (a limited, non-official reimplementation)
which can only extract RAR entries stored with NO compression -- real
compressed RAR data fails here with `rarfile`'s own `RarCannotExec`
("Cannot find working tool"), even with the tool present on PATH. Full
happy-path `.rar` decompression could NOT be end-to-end verified in this
environment the way `.gz`/`.zip`/`.tar.gz` were -- flagged honestly, not
swept under the rug. What IS verified, using a real third-party `.rar`
file (`tests/fixtures/third_party_rarfile_test_fixture.rar`, sourced
from the `rarfile` PyPI package's own public test suite): the graceful-
error path when the tool can't actually decompress -- a real,
reproducible scenario in this exact sandbox today, and plausibly the
first thing Gal hits on his own machine before installing a working
unrar/unar/bsdtar tool. Also verified: a clear, disclosed error (not a
crash) when the `rarfile` Python package itself isn't installed at all.
**Gal: once you have a real `.rar` file with real log content and a
working unrar/unar/bsdtar tool installed, upload it so this can be
re-verified end-to-end against production data.**

17 new tests in `tests/test_archive_ingest.py`. `requirements.txt`
gained one new dependency, `rarfile` (pure-Python wrapper; still needs
the external tool for `.rar` specifically).

**Test steps:**
1. Take any real .log file and compress it with gzip (e.g. `gzip -k
   yourfile.log`), then drop the resulting `.gz` on Add Logs. Confirm
   it's recognized with the real format/severity/timestamp your log
   would normally get -- not 1 garbled UNKNOWN record.
2. Zip two or more real log files together and drop the `.zip`. Confirm
   Log Explorer's Source filter shows one distinct Source per file
   inside the archive (e.g. `logs.zip/app.log`, `logs.zip/error.log`),
   not one merged Source for the whole archive.
3. Repeat with a `.tar.gz`/`.tgz` containing files in a subdirectory --
   confirm the subdirectory path shows up in the Source name and every
   file is still recognized correctly.
4. Re-add the exact same archive a second time (after a
   `resync_source.py` pass, same dedup-on-reingest convention as every
   other real file) and confirm records aren't duplicated.
5. Drop a `.rar` file. If you don't have a working unrar/unar/bsdtar
   tool installed yet, confirm you get one clear, readable error message
   (not a crash, not a frozen app) explaining what to install. Once you
   do have one installed, confirm real `.rar` content is recognized
   correctly -- this specific path could only be partially verified
   here, so your own test is the real confirmation.
6. Try dropping a corrupted/renamed-but-not-really archive file (e.g.
   rename a random file to `.zip`). Confirm a clear error, not a crash.
7. `python -m pytest tests/ -v` -- 478 should pass.

## v4.9.33 — US-20: real Windows .exe + installer, via GitHub Actions CI (2026-08-19)

**What changed:** Gal asked directly, back during US-13: "When you can
start to work on an exe and upgade installer?" — confirmed he wants a
full Inno Setup-based installer with in-place upgrade support
(preserving `~/.logscan` data across upgrades), and reassigned build
ownership to Claude end-to-end via a CI/CD pipeline (US-03's own notes:
"You will need to create the installers; I don't have enough experience
to do so.").

**Packaging-only change — no app code touched.** This version bump is
purely so a delivered zip that now also contains the packaging/CI setup
has its own unambiguous build stamp (same "bump on every delivered zip"
discipline as every other version). All 478 tests are unchanged from
v4.9.32, none re-run differently.

**Why this had to be a CI pipeline, not something built directly in this
project's own working environment:** PyInstaller builds for whatever OS
it runs ON — there's no cross-compiling a Windows `.exe` from Linux or
macOS — and Inno Setup's compiler (`ISCC.exe`) is itself a Windows-only
tool. Real production-grade GitHub Actions runners are the practical way
to get a real, genuine Windows build on every change without Gal needing
his own Windows dev machine set up for it.

**What was built:**
- `packaging/logscan.spec` — the PyInstaller build spec. `--onedir`
  mode, not `--onefile` — this was already decided back in US-03: a
  `--onefile` build has to unpack itself into a temp folder on every
  single launch (measured at roughly 50s cold-start vs. roughly 8s for
  `--onedir` in that story's own research), and this app has an
  explicit 30s cold-start NFR.
- `packaging/installer.iss` — the Inno Setup script that turns that
  `--onedir` folder into one real `LogScan-Setup-x.y.z.exe` installer.
  Uses a fixed `AppId` GUID (never to be regenerated) so Windows/Inno
  Setup recognize every future version as an upgrade of the same app,
  not a confusing second parallel install. Ships unsigned for v1
  (confirmed with Gal during US-03 — Windows SmartScreen will show an
  "unrecognized publisher" warning on first run until this is signed;
  expected, not a bug).
- `.github/workflows/build-windows-installer.yml` — the actual CI
  pipeline: runs on `windows-latest`, installs dependencies, runs
  PyInstaller, installs Inno Setup via Chocolatey (deliberately NOT
  relying on it being preinstalled on the runner image — there are open,
  unresolved upstream issues about Inno Setup's availability on the
  newer Windows Server 2025 runner image GitHub is migrating
  `windows-latest` to during 2026, so this pins the dependency
  explicitly instead of hoping), reads LogScan's own real `__version__`
  as the single source of truth for the installer's version number, then
  compiles the installer and uploads it as a downloadable build artifact
  on every push to `main` — and additionally publishes a real GitHub
  Release with the installer attached whenever a version tag (`v4.9.33`,
  etc.) is pushed.
- A real git repository, initialized for the first time this story (none
  existed before — flagged as a known gap back in US-03's own notes).

**Why in-place upgrade needs no special data-migration logic at all:**
LogScan's real database and log files already live at
`Path.home() / ".logscan"` (`search_service.py`'s `default_db_path()` /
`app_logging.py`) — i.e. `C:\Users\<you>\.logscan\` on Windows — which
is completely outside the installer's own `Program Files\LogScan`
install directory. The installer only ever creates, overwrites, or
removes files under its own install directory; it never touches the
user's home folder. So a same-`AppId`, same-install-path upgrade (which
is exactly what re-running a newer installer produces) can never delete
or corrupt `~/.logscan` — that's a property of where the app already
stores its data, not something the installer script had to be taught.

**Honestly not yet done, flagged for Gal, not silently skipped:**
- **Code signing** — deliberately deferred per US-03's own confirmed
  decision ("ship unsigned for v1... revisit before any wider/public
  release"). Not forgotten, a real prior decision.
- **App icon** — no `.ico` asset exists yet (US-12's approved wireframes
  didn't include one), so the build currently falls back to
  PyInstaller's own default icon. `logscan.spec` has the icon line
  ready, just commented out — trivial to turn on once a real icon
  exists.
- **The actual first CI run is unverified** — this environment can
  validate the workflow YAML's syntax and the PyInstaller spec's Python
  syntax, but genuinely running PyInstaller + Inno Setup on a live
  `windows-latest` runner can only happen once this repo is pushed to a
  real GitHub repository Gal controls. That first real run is the actual
  confirmation this pipeline produces a working installer — see the
  setup walkthrough sent alongside this delivery for exactly how to
  trigger it.

**Test steps:**
1. Create a new GitHub repository (private is fine) and push this code
   to it — see the separate step-by-step walkthrough sent alongside this
   delivery for the exact commands.
2. In the repo's Actions tab, confirm a "Build Windows installer"
   workflow run starts automatically (triggered by that first push) and
   watch it go green. If it fails, the failing step's log is the
   diagnostic — send it over and it can be fixed the same way any other
   real bug in this project gets fixed.
3. Once green, open that run, download the `LogScan-Setup-...` artifact,
   extract it, and run the installer .exe on a real Windows machine.
   Confirm it installs, creates Start Menu (and optionally desktop)
   shortcuts, and LogScan launches and works exactly like the version
   you've already been testing.
4. Confirm your existing `~/.logscan` data (all your already-ingested
   sources) is still there and untouched after the install.
5. Push a small, harmless change (or just re-run the workflow manually
   via the "Run workflow" button) and confirm re-running the resulting
   installer on top of the existing install upgrades in place — no
   second copy of LogScan, no data loss, no need to uninstall first.
6. Tag a real release (e.g. `git tag v4.9.33 && git push --tags`) and
   confirm a GitHub Release is created automatically with the installer
   attached — this is the intended way to hand out a specific version
   going forward.
7. `python -m pytest tests/ -v` -- 478 should still pass (unchanged from
   v4.9.32 — this version touched no app code).

## v4.9.34 — US-28: Fortinet FortiGate syslog support (2026-08-19)

**What changed:** Gal uploaded `complex_network_logs.json` -- the same
multi-vendor sample content as US-25's `complex_network_logs.txt`,
repackaged as a JSON bundle -- with "I think its of fortinet but not
fully sure". Confirmed real evidence: the first section's
`devname="FG100F"` field is a real FortiGate device identifier. A
screenshot separately showed 3 rows from this content with Severity
`N/A`, tagged as reference-file/unrecognized.

**Root cause:** FortiGate's own key=value syslog format (`date=...
time=... devname="..." ... level="..." ...`) had no matching
`LOG_FORMATS` pattern, so every line fell through to
`format="unrecognized"`, same root-cause class as every other format gap
in this project.

**Fix, one new pattern, `fortinet_kv_log`:** FortiOS's own documented log
field order is fixed -- `date`, `time`, `devname`, `devid`, `logid`,
`type`, `subtype`, `level` always come first, in that order, regardless
of log type/subtype -- verified against all 3 real sample lines. The
pattern anchors on that fixed prefix and captures everything after
`level="..."` as the message, verbatim (same "message is the format's
own real structured text, shown as-is" approach as `pfsense_filterlog`'s
CSV message).

- **Severity:** `level` is FortiOS's own documented log-severity field,
  using the standard syslog severity scale (emergency/alert/critical/
  error/warning/notice/information/debug). All 3 real values evidenced
  (`notice`, `alert`, `warning`) already mapped correctly through the
  *existing*, generic severity-alias table -- NOTICE->INFO,
  WARNING->WARN, ALERT->FATAL -- no new format-scoped fallback code
  needed. One small generic gap found and fixed along the way: FortiOS
  spells the most severe level out in full ("emergency"), which wasn't
  previously aliased (only the syslog abbreviation "EMERG" was) --
  added as a new generic alias (not yet evidenced in a real sample line,
  but a real, documented FortiOS value, not a guess).
- **Timestamp:** `date` and `time` are two separate regex groups (the
  literal `" time="` label sits between their real values, so they can't
  share one capture span) -- combined in `normalizer.py` into the exact
  `"YYYY-MM-DD HH:MM:SS"` text the *existing* timestamp format already
  parses. No new `_TIMESTAMP_FORMATS` entry needed.
- **Noted, not acted on (no evidence either way):** the real UTM/IPS
  sample line also carries a separate `severity="critical"` field
  (FortiOS's own attack-severity signal, distinct from `level`). In this
  one real sample the two signals agree (both resolve to FATAL) -- no
  real evidence yet of a case where they'd disagree, so no speculative
  override logic was built for that un-evidenced case.

**Verified against the complete real `complex_network_logs.txt`:** all 3
real Fortinet lines now show `fortinet_kv_log` with real
timestamps/severities/messages; the pfSense section (US-25) and the
still-unsupported Palo Alto/Cisco ASA/Cisco IOS sections (US-29/30/31)
are unaffected. 8 new tests in `tests/test_fortinet_log_format.py`,
using the real uploaded content verbatim, plus one defensive test for
the not-yet-evidenced `EMERGENCY` alias (clearly labeled as such).

**Caveat, same class as every other format opened from this file:** only
3 real sample lines from a file that reads as curated multi-vendor demo
data, not a raw production FortiGate syslog capture -- flagged to
re-verify against a real, complete FortiGate log file once available.

**Test steps:**
1. Re-ingest `complex_network_logs.txt`/`.json` (or add it fresh if not
   already a source) and confirm the 3 Fortinet lines show format
   `fortinet_kv_log` instead of N/A/reference-file.
2. Confirm real 2026-06-08 timestamps appear (not today's ingestion
   time) for all 3 Fortinet rows.
3. Spot-check severities: the `level="notice"` traffic-forward line
   shows INFO, the `level="alert"` UTM/IPS line shows FATAL, the
   `level="warning"` UTM/webfilter line shows WARN.
4. Confirm the Message column shows the real `vd="root" srcip=... ...`
   key=value text, not garbled or truncated.
5. Confirm the pfSense rows in the same file are unaffected (still show
   their existing US-25 formats/severities).
6. `python -m pytest tests/ -v` -- 486 should pass.

**Update, 2026-08-19:** pushed to Gal's machine
(`C:\Dev\Claude_Log_Scan_Project`) after he gave the OK -- no longer zip-
only. (This section previously said "not pushed yet" at the time it was
written; corrected here rather than left stale.)

## v4.9.35 — Fix: WAL-checkpoint retry gap causing UI hangs during search/tab-switching (2026-08-19)

**What changed:** Gal reported "the app performance is much better with
time to time glitches", then clarified on request: "the glitcjes are UI
hang for several seconds while searching/moving from tab to tab etc".
Investigated directly against his real diagnostic log
(`C:\Users\galwo\.logscan\logs\logscan.log`, pulled from his machine via
the device bridge, 4941 lines).

**Root cause, found in the real log:** `PRAGMA wal_checkpoint(TRUNCATE)`
-- used at both existing checkpoint call sites, `search_service.py`'s
post-large-insert checkpoint (v4.9.3) and `schema.py`'s startup-bloat
checkpoint (v4.9.4) -- returns a `busy=1` result row (NOT an exception,
and NOT subject to `_BUSY_TIMEOUT_SECONDS`, which only governs ordinary
blocked reads/writes) whenever another connection still holds an active
read snapshot on older WAL frames, e.g. a search or a UI-rebuild read
that's already in flight. Both call sites tried the checkpoint exactly
ONCE and silently gave up the instant they saw `busy=1`, no matter how
close the blocking reader was to finishing. Real evidence from the log:

- `14:01:59` -- `add_records: WAL checkpoint after large insert (busy=1,
  checkpointed -1/-1 pages)` -- gave up instantly.
- `14:02:02` -- (3 seconds later) a separate, unrelated startup checkpoint
  succeeded on its own with `busy=0` -- proving the WAL was never
  actually stuck, it just never got a second chance while the first
  attempt still mattered.
- The same pattern recurs at `14:05:50` -> `14:05:52`.
- Separately, the WAL was observed as large as **3699.7MB** in Gal's log
  from 2026-08-18 -- every read against a WAL that size has to reconcile
  the whole file before returning results, which is exactly the
  multi-second (up to real observed cases of dozens of seconds) UI hang
  he described during search and tab-switching.

**Fix:** a new shared helper, `checkpoint_wal_truncate_with_retry()` in
`schema.py`, replacing both call sites' old single-attempt inline logic.
It retries the same `PRAGMA wal_checkpoint(TRUNCATE)` up to 10 times,
0.5s apart, as long as it keeps coming back `busy=1` -- 5 seconds of
total budget, sized directly from the real evidence above (both real
busy=1 cases resolved within 2-3 seconds on their own). If it's still
busy after all 10 attempts, or if it raises an exception at any point, it
logs a warning and returns quietly -- exactly as non-fatal as both call
sites already were, just no longer giving up after a single try. This
only ever runs on a background thread (StoreWorker's own thread for the
post-insert case; whichever thread calls `connect()` for the startup
case), never the UI thread -- same safety reasoning already established
for `_BUSY_TIMEOUT_SECONDS` -- so the extra few seconds of retrying costs
nothing but a slightly longer background wait, never a frozen window.

**Caveat:** this closes the specific gap the real log evidence points to
(a checkpoint giving up too early on a transient busy=1). It's possible,
though not evidenced in the log, that some hangs come from a different
cause entirely (e.g. a genuinely long-running query, unrelated to
checkpointing) -- if hangs continue after this fix, the next diagnostic
step is to pull a fresh `logscan.log` covering a hang and check for a
slow query rather than a checkpoint line.

**Test steps:**
1. `python -m pytest tests/test_checkpoint_retry.py -v` -- 4 new tests
   covering: succeeds immediately when not busy; retries past busy
   results then succeeds; gives up quietly after all 10 attempts still
   busy; an exception is swallowed with no retry. All scripted
   deterministically against a fake connection (no real timing
   dependency), so they run in well under a second.
2. `python -m pytest tests/test_startup_wal_checkpoint.py -v` and
   `python -m pytest tests/test_search_service.py -v` -- both existing
   suites (the startup-bloat checkpoint and the post-large-insert
   checkpoint) still pass unchanged, confirming the shared helper didn't
   change either call site's observable behavior for the ordinary
   (non-busy) case.
3. `python -m pytest tests/ -v` -- 490 should pass (486 + 4 new).
4. In the real app: reproduce a search or tab-switch during/just after a
   large ingest, and confirm `logscan.log` now shows retry attempts
   (`WAL checkpoint busy on attempt N/10 ... -- retrying`) instead of a
   single give-up line, and that the WAL file
   (`C:\Users\galwo\.logscan\logscan.db-wal`) stays small across normal
   use rather than growing into the hundreds-of-MB/GB range.

**Not pushed to Gal's machine yet, per the active instruction** ("please
wait for my ok for next device env update" / "just not to touch my
device for now, I'm testing") -- delivered as a zip only.

## v4.9.36 -- US-33: NCSA Common/Combined web access log support (2026-08-19)

**What changed:** Gal uploaded a real file, `access.log.20170101` (815
lines, secrepo.com's public honeypot/demo web server capture), and
asked: "do we have support already in access rules logs?"

**Root cause, confirmed with real evidence, not a guess.** Ran the file
through the real `group_into_records()`/`ingest_file()` pipeline before
touching any code: 0/815 lines matched any existing `LOG_FORMATS`
pattern -- 100% `format="unrecognized"`, 100% `severity=UNKNOWN`, and
the file even mis-tagged as a non-log "reference file" (US-25's
100%-unrecognized heuristic), hiding real web traffic behind a
misleading "not a log" label. This is the industry-standard NCSA
Common/Combined Log Format used by both Apache and Nginx by default --
confirmed a SECOND time against this project's own pre-existing
`access_log` project doc (an older, different real capture from a
TWiki/mailman server, 2004), which turned out to be the exact same
format, minus the trailing quoted referrer/useragent pair (plain Common
Log Format rather than Combined) -- also 0% supported before this fix.

**Fix, one new pattern, `web_access_log_ncsa`:** anchors on the fixed
`host - - [timestamp] "METHOD url protocol" status size` prefix, with
the trailing quoted referrer/useragent pair made optional so one regex
covers both the Common and Combined variants. Verified against all 815
real lines of Gal's file (100% matched) and a spot-check sample of this
project's own `access_log` doc.

- **Severity:** no log-level field exists in this format at all -- the
  real, mechanically-extractable signal is the HTTP `status` code, a
  documented standard enum. 5xx (server-side failure) -> ERROR; 4xx
  (client-side failure -- 401/404/408 all real values seen across both
  real sample files) -> WARN; 2xx/3xx (success/redirect) -> INFO. No
  real 5xx line appears in either sample file, so the ERROR branch is a
  documented HTTP-standard value, not yet evidenced in real LogScan data
  -- same "real, documented, not-yet-evidenced" precedent as
  fortinet_kv_log's EMERGENCY alias (verified via a synthetic 500 line
  in the test suite, clearly labeled as such).
- **Timestamp:** one new `_TIMESTAMP_FORMATS` entry,
  `"%d/%b/%Y:%H:%M:%S %z"` -- nothing existing covered Apache/Nginx's
  own bracketed `01/Jan/2017:02:16:51 -0800` shape (month abbreviation +
  colon-joined time + numeric UTC offset).
- **Message:** this format has no free-text message field, same
  situation as `zeek_modbus_data_row` -- `normalizer.py` rebuilds one
  clean, readable message from the real captured fields (e.g.
  `GET / HTTP/1.1 -> 200 (10267 bytes)`) rather than falling back to the
  raw line.

**Known, disclosed gap -- NOT fixed, one real line:** this project's own
`access_log` doc contains
`h194n2fls308o1033.telia.com - - [09/Mar/2004:13:49:05 -0800] "-" 408 -`
-- Apache's own well-known behavior of logging a literal `"-"` for the
whole request field when a client disconnects before sending a
parseable request line. Left honestly `unrecognized` rather than
force-matched -- 1 line out of roughly 300 real lines in that file, not
zero real-world support, same "don't guess" precedent as pfSense's
malformed-CSV branch. Covered by its own test asserting it stays
unrecognized.

11 new tests in `tests/test_web_access_log_format.py`, using real
excerpted lines from BOTH real files verbatim (Gal's upload and this
project's own pre-existing `access_log` doc), plus one clearly-labeled
synthetic line for the not-yet-evidenced 5xx->ERROR branch. 501 tests
total, up from 490 in v4.9.35.

**Test steps:**
1. `python -m pytest tests/test_web_access_log_format.py -v` -- 11
   tests should pass.
2. `python -m pytest tests/ -v` -- 501 should pass.
3. In the real app: ingest `access.log.20170101` (or any real Apache/
   Nginx access log) and confirm every recognizable line now shows
   format `web_access_log_ncsa` instead of N/A/reference-file.
4. Confirm real 2017-01-01 timestamps appear (not today's ingestion
   time) -- no `timestamp_fallback` tag.
5. Spot-check severities: a 200/304 line shows INFO, a 404/401 line
   shows WARN.
6. Confirm the file no longer shows the "Reference file (no log data
   found)" tag in Log Explorer.
7. Confirm the Message column shows a clean
   `METHOD url protocol -> status (N bytes)` line, not the raw
   `host - - [...] "..." ...` text.

**Not pushed to Gal's machine yet, per the active instruction** ("please
wait for my ok for next device env update" / "just not to touch my
device for now, I'm testing") -- delivered as a zip only.

## v4.9.37 -- Fix: Alert Center reentrancy causing a real "database is locked" crash during a large batch import (2026-08-19)

Gal, mid-testing a 59-file batch import, hit a real crash -- shared
directly via his `logscan.log`:

```
15:14:52  ingest_paths: 20 path(s) submitted (queue depth before: 23)
15:15:35  ingest_paths: 20 path(s) submitted (queue depth before: 42)
15:16:00  ERROR AlertsEvaluateWorker: background evaluate() failed
Traceback (most recent call last):
  File "...\alert_service.py", line 391, in _reconcile
    self._conn.execute("UPDATE alerts SET occurrence_count = ... WHERE id=?", ...)
sqlite3.OperationalError: database is locked
```

**Root cause, found by reading the real code path, not guessed.**
`AlertsView._rebuild()` blocks on a NESTED `QEventLoop`
(`_fetch_live_evaluation()`) while its `AlertsEvaluateWorker` runs -- and
a nested loop still pumps the Qt event queue. `IngestedStore.
resultsChanged` fires once per file as it finishes storing (see
`add_logs_view.py`'s "one commit per file" design), so during a 59-file
batch, the very next queued file completing WHILE the first `evaluate()`
pass was still in flight reentered this same `_rebuild()` call before it
had returned. Unlike Dashboard/Issues/Explorer's own `_rebuild()`s
(read-only reads), Alert Center's both reads AND WRITES --
`AlertService.evaluate()` persists via `_reconcile()`'s
INSERT/UPDATE. Before this fix, that reentrant call started a SECOND
`AlertsEvaluateWorker`, opening its OWN SQLite connection and racing the
first one to write the SAME `alerts` rows -- real, genuine multi-writer
contention, exactly the kind that can surface as "database is locked"
even with the generous 300s busy-timeout `connect()` already sets (see
v4.9.11/v4.9.35's own writeups above).

**Why the fix removes the race instead of widening the timeout further:**
a longer timeout (or v4.9.35's retry-on-busy pattern) helps when a
transient, self-resolving lock is hit once -- it doesn't help when TWO
writers are both actively trying to write to the same rows at the same
time, which can genuinely exceed any fixed timeout under a heavy enough
batch. The real fix is to never let a second evaluate pass start while
one is still in flight.

**Fix:** two new instance fields, `self._evaluating`/
`self._rebuild_pending`, mirroring the same "queue-don't-overlap" guard
`AddLogsView` already uses for its own `_current_worker`/`_storing`
fields. If `_rebuild()`'s live-evaluation branch is reentered while
`self._evaluating` is already `True`, it now just sets
`self._rebuild_pending = True` and returns immediately -- no second
worker, no second SQLite connection. Once the in-flight evaluate pass
finishes, `_rebuild()` checks `_rebuild_pending` and, if set, runs
exactly ONE trailing rebuild -- so the view still ends up fully fresh
once the batch settles, rather than silently missing updates from every
file that arrived mid-evaluate.

**Test evidence, and an honest disclosure about how it was obtained:**
the most direct, fully deterministic proof
(`test_reentrant_rebuild_call_is_queued_not_started_immediately`) calls
`_rebuild()` with `self._evaluating` manually set `True` and confirms no
second evaluate pass starts. A second, integration-level test
(`test_reentrant_resultschanged_during_an_evaluate_pass_does_not_spawn_a_second_worker`)
exercises the real `_rebuild()`/`_fetch_live_evaluation()`/
`AlertsEvaluateWorker` wiring end to end. Genuine cross-thread timing
(a real background `QThread` racing a real `resultsChanged` emission)
was tried first and, once built, turned out NOT to reliably reproduce
the race in this sandbox's PySide6 version -- confirmed empirically: even
the OLD, unguarded code did not reliably show two workers overlapping
when driven by a real background thread's natural timing, the same class
of problem already documented above for v4.9.35's own dropped 5th
checkpoint-retry test (real contention timing isn't reliably forceable
in a deterministic test). The integration test instead makes the
"second `resultsChanged` arrives while the first evaluate pass is still
in flight" condition deterministic by patching `AlertsEvaluateWorker.
start()` to defer its own completion by one event-loop tick (via
`QTimer.singleShot(0, ...)`) rather than relying on real thread
scheduling -- both tests correctly FAIL against the old, unguarded code
and PASS against this fix (verified directly, by temporarily reverting
just this one file and re-running).

Confirmed via `git stash` before/after comparison: both new tests fail
on the pre-fix code (one with a clear assertion failure, one with an
`AttributeError` on the now-missing `_evaluating` field) and pass on the
fixed code. 2 new tests in `tests/test_alerts_view.py`. 503 tests total,
up from 501 in v4.9.36.

**Caveat, disclosed honestly:** this fixes the specific, real mechanism
the code path supports (Alert Center's own reentrancy) -- it's possible,
though not evidenced beyond this one traceback, that other rebuild-
triggering paths could theoretically produce a similar race in the
future if they're ever changed to also write during `_rebuild()`
(Dashboard/Issues/Explorer currently don't). If "database is locked"
recurs from a different call site, the next diagnostic step is the same
one v4.9.35 already established: a fresh `logscan.log` covering the
crash, checked for which two operations were actually contending.

### Test steps
1. Run the full automated test suite (`python -m pytest tests/ -v`) and
   confirm all 503 tests pass, including the 2 new tests in
   `tests/test_alerts_view.py`
   (`test_reentrant_rebuild_call_is_queued_not_started_immediately` and
   `test_reentrant_resultschanged_during_an_evaluate_pass_does_not_spawn_a_second_worker`).
2. In the running app, queue a large batch import (as many files as you
   have handy -- the more files, and the smaller/faster each one parses,
   the more likely `resultsChanged` fires in rapid succession) and
   confirm the import completes with no `AlertsEvaluateWorker` /
   `sqlite3.OperationalError` entries in `logscan.log`.
3. During or right after that same batch import, open Alert Center and
   confirm the Active/History lists and the nav badge count reflect the
   real, final, fully-settled state (not a stale count from partway
   through the batch).
4. Re-run the exact scenario from the original crash if possible (a
   large batch import while Alert Center's default rules are enabled)
   and confirm no crash and no "database is locked" entries appear in
   `logscan.log` for the remainder of the batch.

**Not pushed to Gal's machine yet, per the active instruction** ("please
wait for my ok for next device env update" / "just not to touch my
device for now, I'm testing") -- delivered as a zip only.

## v4.9.38 -- US-29 (Palo Alto), US-30 (Cisco ASA), US-31 (Cisco IOS), and US-32 (.7z archives) delivered (2026-08-19)

Per Gal's "please proceed per priority thanks" -- the next 4 items in the
backlog's own "Immediate next actions" list (item 11: "US-29 (Palo Alto),
US-30 (Cisco ASA), US-31 (Cisco IOS), and US-32 (.7z archives) remain
open, To Do, not yet built -- next in line once picked up"). All 4 were
already opened with real evidence and a scoped design in
`claude/backlog-user-stories-v1.md`'s "US-28 through US-31" and "US-32"
sections -- this delivers the implementation for all 4 in one version.

### US-29 -- Palo Alto Networks (PAN-OS) CSV log

One new pattern, `palo_alto_csv_log`, anchored on PAN-OS's fixed
FUTURE_USE/Receive-Time/Serial/Type/Subtype envelope (verified against
all 3 real sample lines -- one each of TRAFFIC/THREAT/URL), with
everything from field 5 onward captured as one `message` group.

Severity has no single field shared by every Type -- resolved via two
real, hand-verified comma-offsets within `message`: offset 32 is
THREAT's own real `Severity` field (`critical` evidenced -> FATAL; the
documented `high`/`medium`/`low`/`informational` values are not yet
evidenced but defensively tested); offset 24 is TRAFFIC/URL's real
`Action` field (`allow` evidenced -> INFO, `block` evidenced -> WARN;
`deny`/`drop`/`reset-client`/`reset-server`/`reset-both`/`block-url` are
documented PAN-OS values, not yet evidenced, mapped to WARN and
defensively tested). Timestamp is covered by the existing
`"%Y-%m-%dT%H:%M:%S.%fZ"` format already in `_TIMESTAMP_FORMATS` -- no
new entry needed.

**Caveat, disclosed up front:** these exact field offsets (24 and 32) are
verified against only 3 real sample lines using a simplified/shortened
field layout -- real production PAN-OS TRAFFIC/THREAT/URL exports
typically carry many more fields (60-90+, varying by PAN-OS version)
than this demo data does, so the offsets are NOT guaranteed to hold
against a real production PAN-OS export. Flagged to re-verify against a
real, complete PAN-OS log file once available.

### US-30 -- Cisco ASA syslog

One new pattern, `cisco_asa_syslog` (`^%ASA-(?P<severity_digit>[0-7])-
(?P<mnemonic>\d+):\s*(?P<message>.*)$`), verified against all 3 real
sample lines (connection-build/deny/VPN-negotiation-failure). Cisco's own
real severity digit (the standard 0-7 syslog scale) sits right on the
line -- a strong, mechanically-extractable signal, no interpretation
needed, unlike pfSense/Palo Alto's action-field inference. Evidenced: 6
(Informational) -> INFO, 4 (Warning) -> WARN, 3 (Error) -> ERROR; digits
0/1/2 (-> FATAL) and 7 (-> DEBUG) are real, documented, not-yet-evidenced
values, defensively tested. None of the 3 real sample lines carry a
timestamp -- falls back to ingestion time, same as pfSense's BSD-syslog
envelope.

### US-31 -- Cisco IOS syslog

One new pattern, `cisco_ios_syslog` (`^\*(?P<timestamp>...)\s+:\s+
%(?P<facility>...)-(?P<severity_digit>[0-7])-(?P<mnemonic>...):\s*
(?P<message>.*)$`), verified against all 4 real sample lines
(interface/BGP/login events). Same real severity-digit signal as Cisco
ASA (shared normalizer fallback, scoped to both `cisco_asa_syslog` and
`cisco_ios_syslog` format names). Evidenced: 3 (Error) -> ERROR, 5
(Notice) -> INFO (three real lines). IOS's own uptime-style timestamp
(`*Jun  8 14:40:12.450`) carries no year -- fabricating one would
silently misrepresent the record's real date -- so it falls back to
ingestion time, same reasoning already established for pfSense (US-25).

**Existing test updated, not a regression:** `test_pfsense_log_format.py`
had a test from US-25 asserting a Cisco IOS line included in its fixture
"for realism" stayed `unrecognized` (Cisco IOS wasn't supported at the
time). Now that US-31 ships, that line is correctly recognized as
`cisco_ios_syslog` -- the test's assertion was updated to match this
new, correct behavior rather than left asserting a since-fixed gap as
still open.

**Caveat shared by US-30/US-31, same class as US-25/US-28/US-29's:**
built and verified from only 3-4 real sample lines each, from a file
that reads as curated multi-vendor demo data rather than a raw
production Cisco device's real syslog export. Flagged to re-verify
against real, complete Cisco ASA/IOS log files once available.

### US-32 -- 7-Zip (.7z) archive support

`.7z` added to `archive_ingest.py`'s `ARCHIVE_EXTENSIONS`, dispatching to
a new `_iter_7z_members()` using the third-party `py7zr` package (added
to `requirements.txt`) -- confirmed at implementation time (per this
story's own open question) that `py7zr` alone is sufficient, no external
`7z` binary fallback needed, and unlike `.rar` it's pure Python with no
external tool dependency at all.

One real API difference from every other archive format handled here:
`py7zr`'s installed version has no per-member in-memory `read()` --only
`extractall()`/`extract()` to a real directory on disk. `_iter_7z_members()`
extracts the whole archive to its own throwaway staging directory, walks
it, reads each real extracted file's bytes into memory (the same
`(member_name, data)` shape every other `_iter_*_members()` generator
already yields), then discards the staging directory -- functionally
equivalent to the other formats, just with one extra real-disk hop
`py7zr`'s API requires. The same dedup-id-rewrite correctness fix
already proven for US-26's other archive formats (a temp extraction path
is a new random path every re-ingest, which would silently defeat dedup
if left uncorrected) carries over unchanged -- confirmed via a real test:
re-ingesting the same `.7z` twice produces the same ids both times.

Unlike `.rar` (this sandbox's only available `unrar-free` tool can't
decompress real compressed RAR data), `py7zr` is pure Python and fully
functional here -- full end-to-end `.7z` decompression IS verified,
covering a single real log line, a multi-file archive with nested
directories (one Source per file, same US-26 decision), the dedup-id
rewrite, a corrupt/malformed `.7z`, an empty `.7z`, and the
package-not-installed case -- all in `tests/test_archive_ingest.py`'s
new `TestSevenZip` class.

**Honest gap, not fixed here:** Gal's real 25MB `maccdc2012_full_alert.7z`
upload from the original bug report wasn't persisted across sessions, so
every `.7z` test here uses real pfSense sample content (already verified
elsewhere in this project) freshly packaged into synthetic `.7z`
archives, same "real content, synthetically packaged" evidence class
already used for US-26's original `.gz`/`.zip`/`.tar` tests. Flagged to
re-verify against Gal's real `.7z` file once it can be re-uploaded.

6 new tests in `tests/test_archive_ingest.py`'s `TestSevenZip` class.

**29 new tests total this version** across all 4 stories: 8 in
`tests/test_palo_alto_log_format.py` (US-29), 7 in
`tests/test_cisco_asa_log_format.py` (US-30), 8 in
`tests/test_cisco_ios_log_format.py` (US-31), and 6 in the new
`TestSevenZip` class in `tests/test_archive_ingest.py` (US-32) -- plus 1
pre-existing pfSense test updated (not a new test, see US-31's own
section above). 532 tests total, up from 503 in v4.9.37.

### Test steps
1. Run the full automated test suite (`python -m pytest tests/ -v`) and
   confirm all 532 tests pass, including the new files
   `tests/test_palo_alto_log_format.py`, `tests/test_cisco_asa_log_format.py`,
   `tests/test_cisco_ios_log_format.py`, and the new `TestSevenZip` class
   in `tests/test_archive_ingest.py`.
2. In the running app, add a real Palo Alto PAN-OS CSV log, a real Cisco
   ASA syslog export, and a real Cisco IOS syslog export (or the
   `complex_network_logs.txt` file already in this project) and confirm
   Log Explorer shows real severities (not N/A/UNKNOWN) for each vendor's
   lines.
3. Drop a real `.7z` file (ideally the original `maccdc2012_full_alert.7z`
   once it can be re-uploaded) onto Add Logs and confirm it ingests as
   real records (not 1-4 garbled-binary rows in milliseconds) -- check
   `logscan.log` for a record count and duration that make sense for the
   file's real size.
4. Re-run `python -m pytest tests/test_pfsense_log_format.py -v`
   specifically and confirm
   `test_surrounding_cisco_ios_line_is_still_unrecognized_not_touched_by_this_fix`
   passes with its updated assertion (Cisco IOS line now recognized, not
   left unrecognized).

**Delivered via zip only, NOT pushed to Gal's machine** — per his active
instruction ("please wait for my ok for next device env update" / "just
not to touch my device for now, I'm testing"). Awaiting his OK before
writing these files to `C:\Dev\Claude_Log_Scan_Project`.

## v4.9.39 -- US-34 (Squid proxy access log) delivered, plus a Windows-only test-fixture bug fixed (2026-08-19)

### US-34 -- Squid proxy cache native access log

Per Gal's "you can proceed with US 34 but please don't update my env
before my ok" -- opened after a screenshot showed an unsupported format
in `access_rules.log` ("please open a bug to handle the NA in severity").
A single screenshot-derived line was not enough evidence on its own (this
project's standing "real file, verified against the complete content"
bar), so US-34 waited until Gal uploaded a real, complete Squid access
log (`access.log.gz`, 23MB compressed, 1,643,520 real lines
uncompressed) before implementation began.

One new pattern, `squid_native_access_log`, matching Squid's 10-field
native (non-NCSA) access-log layout: `time elapsed client_ip
cache_result/status bytes method url ident hierarchy/peer content_type`.
Verified against the **complete** uploaded file: 1,643,518 of 1,643,520
lines (99.9999%) match. The other 2 are real, disclosed edge cases,
deliberately left unrecognized rather than force-matched: a single blank
line at the very start of the file, and one line -- at the exact
boundary between two different real Squid deployments' captures
concatenated together in the file -- where two real records got merged
onto one physical line with no newline between them (a genuine
multi-process log-writing race in the original capture).

Severity: HTTP status code drives it (>=500 -> ERROR, 400-499 -> WARN,
200-399 -> INFO), with one extra real-evidence rule -- `status="000"`
(always paired with `bytes="0"` in the real file) means no HTTP response
was ever actually received, so it maps to WARN rather than silently
INFO. Timestamp: Squid's native log carries a Unix epoch, either with
fractional seconds (`1157689321.315`, the file's 2006-era segment) or as
a bare integer with no fractional part at all (`1335542309`, its 2012-era
segment) -- both real, both now handled, the second by
`_parse_timestamp()`'s existing generic bare-integer-epoch fallback
(originally added for `hpc_cluster_numbered_event`), needing no new
format-specific code.

A second file Gal uploaded during this same story (`access.log.20170514.gz`)
turned out, on inspection, to be the NCSA/Apache format US-33 already
fixed (2,541/2,541 lines matched `web_access_log_ncsa`), not new Squid
evidence -- noted here so it's clear no Squid-specific work was needed
for it.

### Also fixed: a Windows-only test-fixture bug (not a product bug)

Gal's own `pytest tests/ -v` run on his machine (v4.9.38, before this
Squid work) showed 3 failures in `tests/test_web_access_log_format.py`
that did not reproduce in this project's own Linux test environment:
`test_common_format_lines_without_referrer_useragent_are_recognized`,
`test_401_status_from_project_doc_maps_to_warn`, and
`test_malformed_dash_request_line_stays_honestly_unrecognized`.

Root cause, confirmed: `tests/test_web_access_log_format.py`'s
`project_doc_access_log_file` fixture writes a text constant that already
contains literal `"\r\n"` line endings (mirroring the real `access_log`
project doc's own CRLF format) via `Path.write_text(text, encoding="utf-8")`
-- with no `newline=""` argument. Without that argument, `write_text()`
performs its own universal-newline translation on top, rewriting every
`"\n"` character to `os.linesep`. On Linux, `os.linesep` is `"\n"`, so
this is a no-op and the file is written correctly. On Windows,
`os.linesep` is `"\r\n"` -- so the fixture's already-present `"\r\n"`
became `"\r\r\n"` on disk. Reading that back through any universal-
newlines text reader (which is how both this project's real ingestion
code and Python's own test assertions read files) decodes each doubled
`"\r\r\n"` as **two** line breaks instead of one, silently inserting a
spurious blank line after every real line in the fixture and shifting
every record after it -- exactly matching the observed `0 == 4` and
`StopIteration` failures. Confirmed with a standalone repro (writing/
reading the doubled-CRLF sequence directly) before touching the fixture.

This was a test-fixture bug only, in a file that only ever existed in
this project's own sandbox/repo, never in shipped app code -- the actual
parsing/normalization logic under test was never at fault. Fixed by
adding `newline=""` to that one `write_text()` call, which disables the
extra translation so the file on disk matches the fixture string
byte-for-byte on every OS. All 543 tests, including these 3, now pass
here; this should also resolve them on Gal's machine once he has this
file.

**Not yet delivered to Gal's device** -- per his active "please don't
update my env before my ok" instruction, this build (US-34 + the test
fixture fix) is packaged as a zip only. Awaiting a fresh, separate OK
before writing anything to `C:\Dev\Claude_Log_Scan_Project`.

### Test steps

1. Run `python -m pytest tests/ -v` and confirm 543 tests pass (up from
   532 in v4.9.38), including all 11 in the new
   `tests/test_squid_access_log_format.py` and the 3 previously-failing
   `tests/test_web_access_log_format.py` tests listed above.
2. In the running app, add a real Squid native access log (or the
   `access.log.gz` file already in this project) and confirm Log
   Explorer shows real severities (INFO/WARN/ERROR, not N/A/UNKNOWN) for
   its lines, with real 2006/2012-era timestamps (not today's ingestion
   time / `~ Inferred timestamp`).
3. Confirm `tests/test_squid_access_log_format.py::test_leading_blank_line_stays_unrecognized`
   and `::test_corrupted_boundary_line_stays_honestly_unrecognized_not_force_matched`
   both pass -- these two real edge cases stay honestly unrecognized
   rather than being force-matched.

## v4.9.40 -- US-35 delivered: JSON "log bundle" ingestion (2026-08-19)

Gal uploaded a real file, `complex_network_logs.json`: a single JSON
document whose top-level keys are vendor names (`fortinet`,
`palo_alto`, `cisco_asa`, `cisco_ios`, `pfsense`), each mapping to a
JSON array of raw log-line strings. His Log Explorer screenshot showed
every row from this file as Severity "N/A", Message starting with the
literal `{` -- the whole file was being read as one big unrecognized
text blob. Root cause: every individual line inside it already matches
a format LogScan fully supports (`fortinet_kv_log`, `palo_alto_csv_log`,
`cisco_asa_syslog`, `cisco_ios_syslog`, and pfSense's three
sub-formats), but every existing `LOG_FORMATS` pattern (and the
ingestion pipeline generally) works line-by-line on a file's own raw
text lines -- and this file's actual physical lines are JSON syntax
(`{`, `    "fortinet": [`, a quoted-and-escaped log line, `],`, ...),
not bare log lines, so no pattern could ever match regardless of the
real log content sitting inside the quoted strings. This is a different
kind of gap from every previous Format Support Backlog story: not a
missing regex for a new log format, but a new *container shape* nothing
in the ingestion pipeline knew how to unwrap yet.

Asked directly (build JSON-bundle support as a new capability, vs. just
keep using the already-working flat `.txt` version of the same
content) -- Gal's answer: build it.

**Delivered:** a new `json_bundle_ingest.py` module, mirroring
`archive_ingest.py`'s already-proven shape (US-26/US-32) rather than
inventing a new mechanism. Detection is a real shape check, not just
the `.json` extension: the parsed top-level JSON value must be a
non-empty object whose EVERY value is a non-empty list of strings. Any
other `.json` shape (a single structured record, a flat array, mixed-
type array items, etc.) is deliberately NOT force-matched --
`try_ingest_json_bundle()` returns `None` and `ingest_file()` falls
straight through to its ordinary single-file text path exactly as
before this module existed, so no other `.json` file's behavior
changes. Each top-level key becomes its own Source
(`<file>::<key>`, e.g. `complex_network_logs.json::fortinet`), extending
US-26's "one Source per member" decision to this container shape too.
Each key's array of strings is joined with real newlines into one
synthetic text file, written to a real temp file, and run through the
exact same, untouched `ingest_file()` pipeline every other source
uses -- zero changes needed to FileWatcher/ParserLayer/Normalizer, and
every already-shipped `LOG_FORMATS` pattern applies automatically with
no format-specific code in this new module at all. The same dedup-id/
source rewrite correctness fix `archive_ingest.py` already proved
necessary for its own temp-extraction paths is reused here unchanged
(confirmed via a real re-ingest test: identical dedup ids both times).

Verified against the real, complete uploaded `complex_network_logs.json`:
all 16 real lines across all 5 vendor arrays now parse correctly (0
unrecognized, one clean Source per vendor), with severities matching
each format's own already-verified rules exactly (e.g. fortinet
`severity="critical"` -> FATAL, palo_alto THREAT `Severity=critical` ->
FATAL, cisco_asa severity digit 4 -> WARN, cisco_ios severity digit 3 ->
ERROR, pfsense `action=block` -> WARN) -- confirming the JSON-bundle
wrapper changes nothing about per-line parsing, only how the lines
reach the parser. 13 new tests in `tests/test_json_bundle_ingest.py`,
using the real uploaded JSON content verbatim, including defensive
tests confirming ordinary (non-bundle-shaped) `.json` files are
completely unaffected. 556 tests total, up from 543 in v4.9.39. Full
writeup: `claude/us-34-resolution-and-2026-08-19-followups.md`.

**US-35 is now Done.**

**Delivered via zip only, NOT pushed to Gal's machine** — per his active
instruction ("please don't update my env before my ok"). Awaiting his
OK before writing these files to `C:\Dev\Claude_Log_Scan_Project`.

### Test steps

1. Run `python -m pytest tests/ -v` and confirm 556 tests pass (up from
   543 in v4.9.39), including all 13 in the new
   `tests/test_json_bundle_ingest.py`.
2. In the running app, add `complex_network_logs.json` (or any JSON file
   shaped like `{"vendor_name": ["raw log line", ...], ...}`) and
   confirm Log Explorer shows 5 distinct sources (one per vendor key,
   named `<file>::<vendor>`), each with real severities (not N/A) and
   clean messages (not raw JSON syntax starting with `{`).
3. Add an ordinary `.json` file that is NOT shaped like a bundle (e.g. a
   single JSON object or a flat array) and confirm it behaves exactly
   as it did before this version -- no new/different records, no error.

## v4.9.41 -- real "UI freezing" crash found and fixed: Acknowledge/Resolve now run off the UI thread (2026-08-19)

Gal reported "the ui is freezing while import log save the results from
raw logs" and sent a fresh `logscan.log` excerpt covering the actual
episode. It showed a background connection's WAL-checkpoint retry
logging "busy" at 20:16:23, then -- about 4 minutes later, at 20:20:31 --
an **UNCAUGHT exception on `[MainThread]`**:

```
File "alerts_view.py", line 359, in _on_acknowledge_clicked
    self._alert_service.acknowledge(alert_id)
File "alert_service.py", line 185, in acknowledge
    self._conn.execute("UPDATE alerts SET status=?, ...")
sqlite3.OperationalError: database is locked
```

**Root cause, confirmed by reading the code, not guessed.**
`AlertsView._on_acknowledge_clicked()`/`_on_resolve_clicked()` called
`AlertService.acknowledge()`/`.resolve()` directly, synchronously, on
the UI thread, against the same shared connection every other
main-thread read in this app uses. Every other real DB-touching action
in this app already learned this lesson and runs on its own background
`QThread` (Search, Dashboard/Issues/Alerts rebuild, context lines,
distinct sources, alerts evaluate) -- these two button clicks were the
one remaining spot that still ran a real SQLite WRITE synchronously on
the main thread. `connect()` opens every connection with
`timeout=300.0` seconds (`_BUSY_TIMEOUT_SECONDS`) so a contended write
retries automatically instead of failing fast -- correct and safe for a
background thread, but when the blocked call is running on the MAIN
thread, "the thread waiting on the lock" IS the whole Qt event loop: no
repaint, no other click, nothing, for as long as the wait lasts -- up to
the full 5 minutes, exactly matching the ~4-minute gap in Gal's log
before the uncaught exception finally fired. This is precisely the "UI
freezing" he described, and the eventual crash was just what happens
once that 5-minute wait finally gives up.

Per Gal's direct instruction once this was found -- **"we need to fix
this issue. UI shouldn't freeze in any state"** -- delivered a real fix,
not just a diagnosis:

**Fix:** a new `alert_action_worker.py` module (`AlertActionWorker`),
mirroring `alerts_evaluate_worker.py`'s already-proven pattern exactly:
runs `AlertService.acknowledge()`/`.resolve()` on its own background
`QThread`, against its own fresh SQLite connection (never reusing
AlertsView's UI-thread connection -- connections aren't safe to share
across threads). `AlertsView._on_acknowledge_clicked()`/
`_on_resolve_clicked()` now start this worker and wait via a nested
`QEventLoop` (the same pattern `_fetch_live_evaluation()` already used
for `evaluate()`) instead of blocking directly -- so even a multi-minute
lock wait no longer freezes the window; the UI just stays fully
responsive until the write finishes.

Verified: 7 new tests (5 in `tests/test_alert_action_worker.py` covering
the worker in isolation -- real acknowledge/resolve against a real
on-disk db, confirmed running off the main thread, a clear error instead
of a crash on a bad db path, and a deliberate `ValueError` for an
unknown action rather than a silent no-op via `getattr()`; 2 in
`tests/test_alerts_view.py` covering the real integration -- the
Acknowledge/Resolve lifecycle still works correctly through a real
on-disk database via the new worker path, and a spy confirms
`AlertActionWorker.start()` is what actually runs now, not a direct
synchronous call). 563 tests total, up from 556 in v4.9.40.

**Also checked while investigating, NOT yet fixed -- same class of
risk, disclosed rather than swept under the rug:** `alert_rules_dialog.
py`'s `_on_add()`/`_on_edit()`/`_on_delete()` call
`AlertService.add_rule()`/`.update_rule()`/`.delete_rule()` the same
synchronous, main-thread way `acknowledge()`/`resolve()` used to. These
weren't part of the evidenced crash (rule management is a much rarer
action than acknowledging/resolving alerts), so they're out of scope for
this specific fix, but they carry the identical theoretical freeze risk
if the database happens to be locked by another writer at the moment
Gal adds/edits/deletes a rule. Flagged as the next candidate if Gal
wants a fully exhaustive sweep.

**Delivered via zip only, NOT pushed to Gal's machine** -- per his
active instruction ("please don't update my env before my ok").
Awaiting his OK before writing these files to
`C:\Dev\Claude_Log_Scan_Project`.

**Update, 2026-08-19: pushed to Gal's machine** after he gave the OK
("please update my env with latest version") -- `C:\Dev\Claude_Log_Scan_Project`
now has all v4.9.39-v4.9.41 files (verified content-by-content against
the canonical source, not blindly overwritten -- see v4.9.42's own
writeup below for how the sync was done and its one disclosed finding,
a stale nested duplicate folder left over from an earlier push).

### Test steps

1. Run `python -m pytest tests/ -v` and confirm 563 tests pass (up from
   556 in v4.9.40), including all 5 in the new
   `tests/test_alert_action_worker.py` and the 2 new ones in
   `tests/test_alerts_view.py`.
2. In the running app, with a large batch import actively in progress
   (or right after one, before things settle), go to Alert Center and
   click "Acknowledge" or "Resolve" on any active alert. Confirm the
   window stays fully responsive (no beachball/"Not Responding", no
   frozen click) even if the click takes a moment to actually complete.
3. Confirm the alert still correctly moves to Acknowledged (or to the
   History tab, for Resolve) once the click completes -- this fix
   changes WHERE the write runs, not what it does.

## v4.9.42 -- same freeze-safety fix extended to "Manage Rules": Add/Edit/Delete now run off the UI thread too (2026-08-19)

Per Gal's own instruction from the v4.9.41 investigation -- **"we need to
fix this issue. UI shouldn't freeze in any state"** -- and per his
follow-up "please proceed with your task by priority" once his device
was updated, picked up the one disclosed-but-not-yet-fixed item flagged
in v4.9.41's own writeup: `alert_rules_dialog.py`'s `AlertRulesDialog.
_on_add()`/`_on_edit()`/`_on_delete()` called `AlertService.add_rule()`/
`.update_rule()`/`.delete_rule()` the exact same synchronous, main-thread
way `acknowledge()`/`resolve()` used to -- against the same shared
UI-thread connection, subject to the exact same up-to-5-minute freeze
risk if the database happened to be locked by another writer at the
moment Gal adds/edits/deletes a rule. This wasn't part of the original
evidenced crash (rule management is a much rarer action than
acknowledging/resolving alerts), but it's the identical class of bug,
and Gal's own instruction was general ("in any state"), not scoped to
just the one button that happened to crash.

**Fix:** a new `AlertRuleActionWorker` class, added alongside
`AlertActionWorker` in `alert_action_worker.py` (same file, same
pattern, same allowlist-of-actions safety, same fresh-connection-per-
worker design) -- runs `add_rule(rule)`/`update_rule(rule)`/
`delete_rule(rule_id)` on its own background `QThread` instead of the UI
thread. `AlertRulesDialog._on_add()`/`_on_edit()`/`_on_delete()` now go
through a new `_run_rule_action()` method using the exact same nested-
`QEventLoop`-wait pattern `AlertsView._run_alert_action()` already uses,
including the same `":memory:"` test bypass. One small supporting change:
`AlertService` gained a public `db_path` property (`self._search_service
.db_path`) so the dialog can reach the database path without touching a
"private" `_search_service` attribute directly.

**Verified:** all 11 pre-existing tests in `tests/test_alert_rules_dialog.
py` pass completely unchanged -- since they already use a real on-disk
temp database (not `":memory:"`), they now genuinely exercise the new
background-worker code path rather than the old direct call, with no
test changes needed to keep passing. 6 new tests in the new
`tests/test_alert_rule_action_worker.py` (mirroring
`test_alert_action_worker.py`'s own structure: real add/update/delete
against a real on-disk db, confirmed running off the main thread, a
clear error instead of a crash on a bad db path, and a deliberate
`ValueError` for an unknown action). 1 new integration test in
`tests/test_alert_rules_dialog.py` (a spy confirming
`AlertRuleActionWorker.start()` is what actually runs for all three
actions now, not a direct synchronous call). 570 tests total, up from
563 in v4.9.41. Full writeup, including the exact freeze mechanism this
fix prevents: see v4.9.41's own section above -- the root cause and the
worker/QEventLoop pattern are identical, just applied to a second call
site.

**Pushed to Gal's machine the same day**, once he gave the OK
("please update my env with latest version"): synced the full set of
changed/new files since the last confirmed push (24 candidate files,
compared content-by-content against what was already on his machine --
11 already matched and were left alone, 13 were written/created) to the
correct top-level paths under `C:\Dev\Claude_Log_Scan_Project`. One
pre-existing issue confirmed still present, left untouched (not asked
for): a stale nested duplicate of the whole project sitting inside
`C:\Dev\Claude_Log_Scan_Project\logscan_desktop_app\` (its own extra
copies of `README.md`, `requirements.txt`, `docs/`, `tests/`,
`packaging/`, etc.), left over from an earlier push gone wrong. Doesn't
affect the app (nothing reads from that nested path), but worth a
cleanup pass if Gal wants it gone.

### Test steps

1. Run `python -m pytest tests/ -v` and confirm 570 tests pass (up from
   563 in v4.9.41), including all 6 in the new
   `tests/test_alert_rule_action_worker.py` and the 1 new one in
   `tests/test_alert_rules_dialog.py`.
2. In the running app, with a large batch import actively in progress
   (or right after one, before things settle), open Alert Center ->
   "Manage Rules…" and Add, Edit, or Delete a rule. Confirm the window
   (including the "Manage rules" dialog itself) stays fully responsive
   even if the click takes a moment to actually complete.
3. Confirm the rule change (the new rule, the edited name/params, or the
   removed rule) is correctly reflected in the rules list once the click
   completes, and that it survives closing and reopening the "Manage
   Rules…" dialog -- this fix changes WHERE the write runs, not what it
   does.

## v4.9.43 -- test-only fix: a real, confirmed-intermittent flake in the lazy-construction test suite (2026-08-19)

Gal ran the v4.9.41 build's full test suite on his own machine and hit a
real failure: `test_lazy_construction_swaps_in_real_views_after_event_
loop_runs` (`tests/test_lazy_main_window_construction.py`) -- 562 passed,
1 failed. Asked directly whether this was a blocker; investigated before
answering, per this project's "verify before reassuring" convention. A
second run right after, with no code changes, passed clean -- **an
intermittent failure that clears on retry is itself real evidence**: a
genuine regression fails consistently, a race does not.

**Root cause, confirmed by reading the code, not guessed.** The failing
assertion checks that Issues/Alerts have swapped from lightweight
placeholders to their real, data-backed views after `qtbot.wait(200)` (a
FIXED 200ms wait). Explorer's own swap runs synchronously, immediately,
inside `_finish_lazy_construction()` -- no race there, and indeed
Explorer's own assertion was the one that passed in Gal's failure output.
Issues/Alerts are different: with real data already ingested, building
them here would re-run the same expensive synchronous reads v4.9.5
already showed freezing the UI, so instead a background
`StartupDetectionWorker` thread computes `ranked_issues()`/
`active_alerts()`/four Dashboard aggregate reads/`AlertService.evaluate()`
and only THEN signals `_on_startup_detection_ready()` to swap the real
views in -- a duration that depends on real disk I/O speed, not a fixed
budget. Gal's own captured log from the failing run shows the tell:
`ensure_timestamp_index: built idx_log_records_timestamp in 0.084s` --
building an index over just 5 records taking 84ms is unusually slow (this
sandbox does the same in well under 1ms), the same "your disk/CPU is
genuinely slower than this sandbox's, likely antivirus real-time-scanning
SQLite's files" pattern already documented for the `insert_many`
150k-record perf test (see "US-34 resolution" notes). On a machine where
one tiny index build alone takes 84ms, the full background-worker
sequence can plausibly exceed a 200ms fixed window even though the actual
data volume here is trivial.

**Fix:** replaced the fixed `qtbot.wait(200)` in that one test with a
polling `qtbot.waitUntil(lambda: isinstance(win._views["issues"],
IssuesView), timeout=5000)` -- returns as soon as the real swap
completes, on any machine, instead of racing a clock; a genuine hang/bug
would still correctly fail after the full 5-second ceiling. This is a
test-only change -- zero production code touched, confirmed via `git
diff` scoped to exactly one file. The other three lazy-construction tests
that also use a fixed `qtbot.wait(200)` were deliberately left as-is:
Explorer's own swap (checked by two of them) is synchronous and
non-racy, and Dashboard's "stays visible throughout the swap" assertion
holds regardless of how far the swap has progressed -- no race exists in
either of those.

Re-ran the fixed test 5 times in a row here with zero failures (this
sandbox's own timing was never actually the problem -- the fix is
correctness-neutral here, purely a safety margin for slower hardware
like Gal's). Full suite: 570 tests total, same count as v4.9.42 (a test
was fixed, not added). Full writeup: this section.

**Verdict for Gal: not a blocker, safe to keep testing.** No functional
regression -- the real lazy-construction/background-detection-worker
mechanism this test covers is unchanged and correct; only the test's own
timing assumption was too tight for real hardware.

### Test steps

1. Run `python -m pytest tests/test_lazy_main_window_construction.py -v`
   several times in a row (e.g. `for i in 1 2 3 4 5; do python -m pytest
   tests/test_lazy_main_window_construction.py -q; done` on Linux/macOS,
   or a PowerShell loop on Windows) and confirm all 6 tests pass every
   time, with no intermittent failures.
2. Run `python -m pytest tests/ -v` and confirm 570 tests pass (same
   count as v4.9.42 -- this version fixes an existing test, it doesn't
   add one).
3. Launch the app normally (a fresh install, or an existing `~/.logscan`
   database) and confirm Dashboard/Issues/Alert Center all still show
   correct data on startup, exactly as before -- this fix only changes
   how a TEST waits, not any app behavior.

## v4.9.44 -- US-38 delivered: CSV "log bundle" ingestion, PLUS a real, previously-unknown crash found and fixed: an uncaught OSError could silently kill an import and stall the whole queue behind it (2026-08-19)

Two separate pieces of work, delivered together as one version bump.

### Part 1 -- US-38: CSV "log bundle" ingestion (the Palo Alto parsing report)

Gal uploaded a real file, `complex_network_logs.csv`, and asked "Please
fix the parsing for palo alto" -- a Log Explorer screenshot showed N/A
severity for rows from this file, message text starting with raw CSV
syntax instead of the real log content. Same underlying 5-vendor demo
content already fully supported via the flat `.txt` file
(US-25/US-28 through US-31) and the JSON bundle (US-35,
`complex_network_logs.json`), wrapped in a THIRD container shape nothing
in the ingestion pipeline knew how to unwrap yet: a two-column CSV,
header `Vendor,Log Message`, one data row per raw log line. Same root
cause class as US-35's JSON bundle: every existing `LOG_FORMATS` pattern
works line-by-line on a file's own raw text lines, and this file's
actual physical lines are CSV syntax (a quoted/escaped cell), not bare
log lines -- so no pattern could ever match the real log content sitting
inside each cell, regardless of it already being fully supported once
unwrapped. Confirmed directly: before this fix, `ingest_file()` on this
exact file produced exactly 17 raw-text records (the header row itself
included as its own bogus "record") -- matching the screenshot's
N/A-severity, garbled-message rows exactly.

**Delivered:** a new `csv_bundle_ingest.py` module, mirroring
`json_bundle_ingest.py`'s already-proven shape (itself mirroring
`archive_ingest.py`'s). Detection is a real shape check, not just the
`.csv` extension: the file must parse as valid CSV with a header row of
EXACTLY two columns, the first named "vendor" (case-insensitive) and the
second containing "message"/"log message"/"raw"/"line" (case-insensitive
substring match). Any other `.csv` shape (e.g. a numeric benchmark file
with unrelated columns) is deliberately NOT force-matched --
`try_ingest_csv_bundle()` returns `None` and `ingest_file()` falls
straight through to ordinary single-file text ingestion exactly as
before this module existed, so no other `.csv` file's behavior changes.
Each distinct Vendor value becomes its own Source (`<file>::<slug>`),
each vendor's collected message lines run through the exact same,
untouched `ingest_file()` pipeline every other source uses, and the
same dedup-id/source rewrite correctness fix the other two bundle
modules already needed is reused here unchanged.

**One real, disclosed data-quality edge case handled, not force-matched:**
several Cisco ASA/IOS rows in Gal's own file use a literal backslash-comma
(`\,`) to "escape" a comma -- not valid CSV escaping, so a standard
`csv.reader` splits these rows into extra columns. Rejoining every column
after the first with the same comma separator exactly reconstructs the
original raw text (confirmed byte-for-byte against the real file), so
this is a safe recovery, not a guess.

**Two further real, disclosed edge cases, deliberately left UNMATCHED
rather than force-matched** (same "don't guess" discipline every
`LOG_FORMATS` pattern in this project already follows): one Fortinet row
has a genuinely malformed embedded quote in Gal's own source data
(`level="notice""` instead of the correctly-escaped `level=""notice""`
every other Fortinet row uses), and one Cisco ASA row has a real typo
(`%%ASA-3-713906` -- doubled `%`, not the single `%` `cisco_asa_syslog`
requires). Both are real corruption in Gal's own sample file, not a gap
in this module or the vendor patterns themselves -- verified by hand
against the file's real bytes.

Verified against the real, complete uploaded `complex_network_logs.csv`:
14 of 16 real data rows now parse correctly (0 unrecognized among the
matchable ones), including all 3 Palo Alto rows (the actual bug report --
now `palo_alto_csv_log`, no more N/A severity), with the other 2 rows
staying honestly unrecognized exactly as described above. 16 new tests
in `tests/test_csv_bundle_ingest.py`, built from the real uploaded CSV
content verbatim (line endings normalized to LF for safe embedding in a
Python source file -- see that file's own comment for a real Python
gotcha hit while building it: the source-file tokenizer silently strips
`\r` from string literals, even raw ones, when a `.py` file is imported).

**US-38 is now Done.**

### Part 2 -- a real, previously-unknown crash: an uncaught OSError could silently kill an import and stall the whole queue

While investigating the CSV work above, Gal separately hit a live
`OSError: [Errno 22] Invalid argument`, caught in PyCharm's debugger, and
asked "please let me know if its blocker or not for testing." Then, after
a batch import genuinely appeared stuck, he asked "UI hangs again, want
to check my logs?" and sent a fresh `logscan.log`. Both turned out to be
the same real bug, confirmed two different ways:

**Confirmed by reading the code.** `FileWatcher._open()`
(`_vendored_ingestion/watcher.py`) had no exception handling of its own,
and all three of its call sites (`add_source()`, `_check_and_read()`'s
retry-open, and its rotation reopen) only caught `FileNotFoundError`/
`PermissionError` -- NOT a bare `OSError`. `ingest_pipeline.ingest_file()`
only catches `FileWatcherError` around `watcher.add_source()`. And
`IngestWorker.run()` (`ingest_worker.py`) had ZERO exception handling
around its call to `ingest_file()`. So a bare `OSError` -- like the exact
"Errno 22: Invalid argument" Gal caught live, raised while opening a
freshly-extracted archive-member temp file (`archive_ingest.py`'s own
extraction) -- propagated all the way out of the background `QThread`,
killing it silently: neither `finished_ok` nor `cancelled` was ever
emitted, so the UI just waited forever for a signal that would never
arrive. This is a DIFFERENT code path than the already-fixed 2026-08-13
`_drain()` OneDrive-placeholder fix -- that one covers *reading* an
already-open existing OneDrive file; this one is about *opening* a
brand-new local temp file, with a different (Windows-specific, not yet
fully root-caused -- working hypothesis: antivirus briefly locking a
freshly-written file) trigger.

**Confirmed against Gal's own `logscan.log`.** `a.zip`'s import started
at 22:33:19 ("Ingest starting: .../a.zip (66189053 bytes)") and never
logged a completion -- no "Ingest finished" and no "Ingest cancelled"
anywhere afterward in the whole file -- correlating exactly with Gal
restarting the app about 5 minutes later, at 22:38:20.

**Confirmed the full blast radius by reading `add_logs_view.py`'s queue
logic directly, not assumed.** `self._current_worker` is reset back to
`None` in exactly two places: `_on_worker_finished()` and
`_on_worker_cancelled()` -- both driven by signals that, per the above,
would never fire. `_start_next()` (the only thing that pops the next
file off `self._queue` and starts it) is only reachable when
`self._current_worker is None`. So once a file hit this bug, it wasn't
just that ONE file that silently failed -- **every file queued behind
it would also silently never start**, with no error shown anywhere,
until the app was restarted. This is the real mechanism behind "UI hangs
again."

**Fix, two independent layers -- root cause AND a safety net, not just one or the other:**

1. **Root cause, closed at its actual source.** All three of
   `FileWatcher`'s `_open()` call sites in `watcher.py` now also catch a
   bare `OSError`, treated exactly like `FileNotFoundError`/
   `PermissionError` already were: a real, recoverable "couldn't open it
   (yet)" warning via `on_warning`, never a reason to blow up the whole
   ingest. This means `ingest_file()`'s own documented "never raises"
   promise (see its docstring) is now actually true for this case, not
   just assumed.
2. **Outer safety net, for anything else that might still slip through
   in the future.** `IngestWorker.run()` now wraps its call to
   `ingest_file()` in a broad `try/except Exception`, emitting a new
   `error(path, message)` Signal instead of letting the thread die
   silently. `AddLogsView` connects this to a new `_on_worker_error()`
   handler (mirroring the existing `_on_store_error()`'s "outer safety
   net" pattern one level up, in the STORE phase) that resets
   `self._current_worker` back to `None`, shows a clear, visible error
   message naming the file, and calls `_start_next()` -- guaranteeing the
   import queue survives ANY future uncaught exception here, not just
   this one already-fixed `OSError` case.

**Verified:** 3 new tests in `tests/test_watcher_oserror_handling.py`
(one per `_open()` call site, each monkeypatching `open()` to raise the
exact real `OSError(22, "Invalid argument")` Gal hit, confirming each
site now degrades to a warning instead of an unhandled exception) and 2
new tests in `tests/test_add_logs.py` (an end-to-end test that forces
`ingest_file()` to raise on the first of two queued files and confirms
the failure surfaces as a visible error AND the second file still
processes all the way through to being searchable -- the real regression
this closes; plus a logging test confirming the failure is written to
`logscan.log`, not just swallowed).

**Not yet fully root-caused:** the underlying Windows-specific trigger
for why opening a freshly-written local temp file raises Errno 22 in the
first place (antivirus real-time-scanning briefly locking it is the
working hypothesis, matching the same pattern already documented for
other real-disk-speed-related issues on Gal's machine) is not confirmed.
This fix makes the failure recoverable and visible either way -- the
specific member that hit it is skipped with a warning instead of killing
the whole import -- but if it turns out to happen often in practice on
Gal's machine, the next step would be a short automatic retry (the same
shape as the existing rotation-retry logic) rather than an immediate
warning.

**Full suite:** 591 tests total, up from 570 in v4.9.43 (16 new for
US-38's CSV bundle, 3 new for the watcher-level OSError fix, 2 new for
the end-to-end AddLogsView-level fix). AST scan for new networking
imports: clean, nothing new. Version bumped to 4.9.44 in
`logscan_desktop_app/__init__.py`.

**Delivered via zip only, NOT pushed to Gal's machine** -- per his active
instruction ("please proceed with your task by priority, remember not to
update my env before ok from my side"). Awaiting his OK before writing
these files to `C:\Dev\Claude_Log_Scan_Project`.

### Test steps

1. Run `python -m pytest tests/ -v` and confirm 591 tests pass (up from
   570 in v4.9.43), including all 16 in the new
   `tests/test_csv_bundle_ingest.py`, all 3 in the new
   `tests/test_watcher_oserror_handling.py`, and the 2 new ones in
   `tests/test_add_logs.py`.
2. In the running app, add `complex_network_logs.csv` (or any CSV file
   shaped like a `Vendor,Log Message` header + one data row per line) and
   confirm Log Explorer shows 5 distinct sources (one per vendor, named
   `<file>::<vendor>`), with real severities (not N/A) for every row
   except the 2 genuinely corrupted ones (which should show as
   `unrecognized` -- not a crash, not a hang).
3. Add an ordinary `.csv` file that is NOT shaped like a vendor/message
   bundle (e.g. any spreadsheet-style CSV with unrelated columns) and
   confirm it behaves exactly as it did before this version -- no
   new/different records, no error.
4. Add a large archive (`.zip`/`.tar`/etc.) as before. This fix doesn't
   change normal archive behavior on a healthy machine -- confirm
   ingestion still completes normally and the app never appears stuck.
   (The specific Errno 22 trigger Gal hit is Windows-specific and
   intermittent, so it may not reproduce on demand -- the real value of
   this fix is that IF it (or any other unexpected error) happens again,
   the app now shows a clear error and keeps processing the rest of the
   queue instead of silently hanging until restarted.)

## v4.9.45 -- US-39 delivered: Kryo serialization exceptions in debug.log now show real severity ERROR, not UNKNOWN (2026-08-19)

Gal asked "Please open bug to fix the severity to error due to kryo
exception," first with a Log Explorer screenshot (row 1595: UNKNOWN
severity, no timestamp, message `context
(com.skybox.view.invocation.Invocation)`, with real Tomcat/Catalina
stack frames sitting in the detail panel underneath it), then -- once
asked for it -- pasted the actual raw `debug.log` excerpt containing the
real exception. This was filed as US-39 and root-caused fully from that
real, complete excerpt, not guessed from the screenshot alone. Two
independent bugs were found and fixed.

**Bug 1 -- the continuation-grouping heuristic didn't know Kryo's block
shape (`parser_layer.py`).** A Kryo `KryoException` dump includes a
"Serialization trace:" block listing the object-graph path being
serialized when the failure happened, e.g.:

```
Serialization trace:
fwObjectsGraphString (com.skybox.view.transfer.modelview.HostGroupView)
response (com.skybox.view.invocation.InvocationContext)
context (com.skybox.view.invocation.Invocation)
	at com.esotericsoftware.kryo.io.Output.flush(Output.java:188)
	...
```

None of the first four lines has any leading whitespace, and none
matched any of the 10 existing `_CONTINUATION_PATTERNS` (indented lines,
"at ", "Caused by:", "... N more", bare Exception/Error class names,
etc.), so each was being treated as the START of a brand-new record
instead of a continuation of the real ERROR line above it -- fragmenting
one real log entry into five bogus ones. The LAST fragment
(`context (...)`) then absorbed the entire real Java stack trace that
followed (those lines DO start with a tab, so they correctly continued
-- just onto the wrong, bogus record), which is exactly why Gal's
screenshot showed an UNKNOWN-severity, no-timestamp row whose detail
panel contained real Tomcat/Catalina stack frames.

**Fix:** two new patterns added to `_CONTINUATION_PATTERNS`, anchored
specifically on Kryo's own recognizable block shape (the literal
`Serialization trace:` header, and the `fieldName (fully.Qualified.ClassName)`
trace-line shape) -- not a general "any unindented continuation" rule,
which would risk swallowing unrelated standalone lines.

**Bug 2 -- a second, independent bug: the real ERROR header line itself
didn't match its own pattern (`_vendored_parsers.py`).** Even after Bug 1
was fixed and the Kryo block correctly grouped under the real ERROR
line, the severity still came back UNKNOWN. Root cause: the real ERROR
line's logger name contains NESTED brackets --
`[org.apache.catalina.core.ContainerBase.[jboss.web].[localhost].[/skyboxview/management].[businessserviceinvoker]]`
-- and `LOG_LINE_RE`'s `logger` capture group,
`\[(?P<logger>[^\]]*)\]`, stops at the FIRST `]` it sees, so it never
matched the real line at all. This is the exact same bug class as the
2026-08-17 Zookeeper `context`-group fix (v4.9.22): a non-greedy
"stop at the first closing bracket" group failing on real log lines
whose bracketed field itself contains nested `[...]` pairs.

**Fix:** made the `logger` group greedy (`\[(?P<logger>.+)\]`), the same
fix pattern already proven for Zookeeper. `LOG_LINE_RE` is the most
heavily-used fallback pattern in the whole codebase (many other sample
logs rely on it), so the full test suite was re-run specifically to
confirm this change caused zero regressions elsewhere -- it didn't.

**Verified against Gal's own real, complete pasted `debug.log`
excerpt** -- 5 new tests in
`tests/test_kryo_serialization_trace_grouping.py`, built from that
excerpt verbatim: the real ERROR line and its full Kryo trace now group
into exactly one record (not five bogus ones); no standalone
"unrecognized" records are produced for the four Kryo trace lines; the
real record's severity is confirmed `ERROR` (not `UNKNOWN`) and its
format is confirmed NOT `unrecognized`; an ordinary DEBUG line elsewhere
in the same excerpt that happens to share the word "Serialization" (a
`Gauge.java` "Serialization -- Elapsed time" log line) is confirmed
UNAFFECTED, since the new pattern anchors on the literal
`Serialization trace:` header and nothing looser; and the next real log
line after the exception is confirmed to correctly close the grouped
record rather than being swallowed into it.

**Full suite:** 596 tests total, up from 591 in v4.9.44 (5 new in the
new `tests/test_kryo_serialization_trace_grouping.py`). AST scan for new
networking imports: clean, nothing new. Version bumped to 4.9.45 in
`logscan_desktop_app/__init__.py`. The `parsers.py` reference copy in
the project plan doc was also updated to match, per the existing
"vendored, byte-for-byte copy" convention (`_vendored_parsers.py`'s own
docstring: "Do not hand-edit this file. If parsers.py changes upstream,
re-vendor it here rather than patching the two copies independently").

**US-39 is now Done.**

**Delivered via zip only, NOT pushed to Gal's machine** -- per his
active instruction ("please proceed with your task by priority, remember
not to update my env before ok from my side"). Awaiting his OK before
writing these files to `C:\Dev\Claude_Log_Scan_Project`.

### Test steps

1. Run `python -m pytest tests/ -v` and confirm 596 tests pass (up from
   591 in v4.9.44), including all 5 in the new
   `tests/test_kryo_serialization_trace_grouping.py`.
2. In the running app, import a `debug.log` (or any log source)
   containing a Kryo `KryoException` with a "Serialization trace:" block
   like the one shown above. Confirm in Log Explorer that the ERROR line
   and its full stack trace appear as ONE row (not five separate rows),
   with severity shown as `ERROR` (not `UNKNOWN` / not blank), and that
   the detail panel for that row shows the complete real stack trace
   underneath it.
3. Confirm no unrelated rows changed: any ordinary DEBUG/INFO lines
   elsewhere in the same file -- including ones that happen to mention
   the word "Serialization" in an unrelated context (e.g. a metrics
   "Elapsed time" log line) -- should look exactly as they did before
   this version, still their own separate rows with their original
   severities.
4. Re-import any log file from an earlier delivered version that relies
   on `LOG_LINE_RE`'s general fallback pattern (most `.log` files that
   aren't one of the named vendor formats) and confirm severities and
   groupings are unchanged from before -- this fix widened a
   heavily-shared pattern, so a quick spot check here is worth the extra
   minute.

## v4.9.46 -- US-40 delivered: streaming/chunked ingest architecture, fixing multi-GB-import memory and roughly halving import time (2026-08-19)

Gal sent real evidence from his own machine: importing `conn.log`
(22,694,356 records) took **4144.41 seconds (~69 minutes) just to parse**,
with 0 warnings -- i.e. not a bad/corrupt file, just a very large one --
and instructed: "we must prioritize the architecture change for parsing
and saving in chunks." He then asked for thorough research before any
implementation, so the root cause below was confirmed by directly
reading the code and empirically measuring real object sizes, not
guessed.

**Root cause, fully confirmed.** `ingest_pipeline.ingest_file()` read
the file in a streaming fashion (that part was already fine, via
`watcher.py`'s line-by-line generator) but then accumulated results in
two full-file Python lists held in memory at the same time: every raw
parsed line (`events = []`), and then every normalized record built
from them (`records = []`). Measuring real object sizes with
`tracemalloc` gave ~200 bytes per raw event and ~502 bytes per
normalized record. Extrapolated to conn.log's real 22,694,356 records,
that's roughly **4.54GB + 11.39GB = ~16GB of peak memory**, just to hold
data that was only ever going to be written to the database and
discarded.

The store phase has the same shape of problem, already documented in an
earlier fix's own comments: storing 1,033,150 records in one big
uncommitted transaction took 396.6 seconds (6.6 minutes) previously.
Extrapolated to conn.log's scale, that's roughly another ~145 minutes on
top of the ~69 minutes already spent parsing -- a full end-to-end import
of a file this size plausibly took **3.5+ hours**. The same
whole-file-in-memory pattern also existed one layer up, in every
archive/bundle importer (`archive_ingest.py`, `json_bundle_ingest.py`,
`csv_bundle_ingest.py` each built one combined `all_records` list across
every member file before returning anything) -- which matters because
Gal's actual real-world customer scenario is multi-GB *zipped* log
bundles, up to 5GB, not just plain files.

**Design, confirmed with Gal before writing any code.** Gal's own
phrasing ("parsing AND saving in chunks") pointed at merging the two
phases into one continuous streaming pass, rather than keeping them
separate and just adding a spill-to-disk step in between -- this is both
simpler and roughly halves wall-clock time, since there's no redundant
second full pass over the data. Two concrete choices were confirmed with
Gal directly:

1. **Chunk size: 20,000 records.** Each chunk is parsed, normalized, and
   handed straight to storage, then discarded -- peak memory is bounded
   to roughly one chunk's worth of records (~10MB at this size) no
   matter how large the file is.
2. **Progress UI collapses to one continuous counter.** The old
   three-phase "Reading -> Parsing -> Saving" progress display is
   replaced with a single "Importing X... N processed" counter, since
   there's no longer a separate reading/parsing/saving boundary to show.

**What changed, module by module:**

- **`ingest_pipeline.py`** -- `ingest_file()` gained an `on_chunk`
  callback and a `chunk_size` parameter (default 20,000). When
  `on_chunk` is provided, a new streaming code path uses `ParserLayer`
  directly (its real incremental `feed()`/`flush()` API, not the
  `group_into_records()` batch wrapper) to parse, normalize, and flush
  chunks of up to `chunk_size` records via `on_chunk`, tracking running
  totals (`total_count`, per-severity counts, unrecognized-record count)
  instead of keeping every record in memory. When `on_chunk` is omitted,
  behavior is 100% unchanged from before this version -- every existing
  caller and test that doesn't pass `on_chunk` is unaffected.
- **`archive_ingest.py` / `json_bundle_ingest.py` / `csv_bundle_ingest.py`**
  -- all three gained the same `on_chunk`/`chunk_size` passthrough, so a
  multi-GB zipped bundle streams chunk-by-chunk across every member file
  too, not just for a single plain file.
- **`_vendored_storage/store.py`** -- new `LogStore.retag_source_as_reference_file(source)`
  method (documented as the project's seventh disclosed, deliberate
  vendored-file deviation in `_vendored_storage/__init__.py`). Explained
  below.
- **`search_service.py`** -- thin `retag_source_as_reference_file()`
  passthrough to the store method above.
- **`ingest_worker.py`** -- `IngestWorker` gained a
  `search_service_db_path` parameter. When set, it opens its own
  `SearchService` on its background thread and runs the new merged
  streaming path (`_run_streaming()`), storing each chunk as it arrives
  instead of waiting for a separate store phase.
- **`views/add_logs_view.py`** -- for a real (non-in-memory) database,
  `IngestWorker` is now constructed with `search_service_db_path` set,
  which routes the import through the merged streaming path and skips
  the old separate `StoreWorker` phase entirely. The progress label and
  progress-update handling were updated for the new single-counter UI.
- **`ingested_store.py`** -- a real, if minor, bug found and fixed along
  the way: `has_any_records()` checked `result.records`, which is always
  empty in streaming mode by design (every record already went straight
  to storage instead of being accumulated) -- so it would have always
  wrongly reported "no records" after a successful large streaming
  import. Fixed to check `result.total_count` instead. Confirmed this
  method is test-only; the real production "does data exist" check,
  `SearchService.has_any_records()`, reads from the database directly
  and was never affected.

**The `":memory:"` test-only database path is completely unchanged.** A
background thread can never safely share an in-memory SQLite
connection, so the merged streaming path only activates for a real,
on-disk database. Every existing test using `db_path=":memory:"` runs
exactly as it did before this version.

**`StoreWorker` itself was kept, not deleted** -- it still has its own
dedicated test file and one other test elsewhere that depends on its
interface, and deleting a still-valid, still-tested class purely to
"clean up" would have been unnecessary risk for zero benefit. It's
simply no longer called for real-database imports; the code and its
tests remain in place, correctly unused for that path.

**Reference-file tagging (US-25) needed a genuine design change for
streaming mode.** The existing logic ("if every single record in a file
is unrecognized, tag them all `reference_file`") needs the complete list
of records to check, which streaming mode deliberately never builds. Fix:
streaming mode tracks two running counters (total record count,
unrecognized record count) instead, and if every record turned out
unrecognized by end-of-file, it reports the file's source via a new
`IngestResult.reference_file_sources` list. `IngestWorker` then applies
the tag retroactively with one scoped SQL `UPDATE` (the new
`retag_source_as_reference_file()` method above), using SQLite's JSON1
functions so it's a single query, not a read-modify-write over every
row, and idempotent if it's ever called twice for the same source.

**Cancellation behavior is deliberately, and disclosedly, better than
before.** Under the old two-phase design, cancelling mid-parse lost
everything, because storing hadn't started yet. Under the new merged
streaming design, cancelling now keeps every chunk that was already
handed to storage before the cancel landed (including flushing whatever
partial chunk was in progress at that moment) -- so a large cancelled
import keeps real, usable partial data instead of throwing it all away.
This is a genuine behavior change worth knowing about, not a silent one:
the Cancelled message in Add Logs now says how many records were kept
when the count is greater than zero.

**Full suite:** 613 tests total, up from 596 in v4.9.45 -- 9 new in the
new `tests/test_streaming_chunked_ingest.py` (streaming vs non-streaming
equivalence, chunk-boundary correctness, multi-line record grouping
across a chunk boundary, cancellation-keeps-partial-progress,
reference-file-source reporting, empty-file handling), 6 new in the new
`tests/test_retag_reference_file.py` (the new retagging method, scoping,
idempotency, unknown-source safety, the `SearchService` wrapper), and 2
new in `tests/test_add_logs.py` (end-to-end real-database proof of
reference-file retagging under streaming, and end-to-end real-database
proof that a mid-import cancel keeps already-stored chunks) plus one
existing `test_add_logs.py` test rewritten (inverting its own assertion,
since it specifically proved `StoreWorker` WAS used for real-database
imports -- now it proves the opposite, that `StoreWorker` is never
constructed for that path anymore). AST scan for new networking imports:
clean, nothing new. Version bumped to 4.9.46 in
`logscan_desktop_app/__init__.py`.

**US-40 is now Done.**

**Delivered via zip only, NOT pushed to Gal's machine** -- per his active
instruction ("please proceed with your task by priority, remember not to
update my env before ok from my side"). Awaiting his OK before writing
these files to `C:\Dev\Claude_Log_Scan_Project`.

### Test steps

1. Run `python -m pytest tests/ -v` and confirm 613 tests pass (up from
   596 in v4.9.45), including all 9 in the new
   `tests/test_streaming_chunked_ingest.py`, all 6 in the new
   `tests/test_retag_reference_file.py`, and both new tests in
   `tests/test_add_logs.py`.
2. In the running app, import a large real log file (the bigger the
   better, ideally several hundred thousand lines or more) into a real
   (non-demo/non-in-memory) database. Watch memory usage in your OS's
   task manager while it runs -- it should stay roughly flat and low
   throughout the import, rather than climbing steadily as the file is
   read, the way it did before this version.
3. Confirm the Add Logs progress area now shows one continuous
   "Importing... N processed" counter for the whole import, rather than
   separate Reading/Parsing/Saving phases.
4. Start importing a large file, then click Cancel partway through.
   Confirm the status message reports that some records were already
   kept (a count greater than zero), and confirm in Log Explorer that
   those records really are there and searchable -- this is the
   deliberate behavior improvement described above, not a bug.
5. Import a file where every single line is unrecognized (a plain
   reference/label file with no timestamp or severity anywhere, same
   shape as the US-25 examples). Confirm every resulting record still
   gets tagged `reference_file`, exactly as before this version -- this
   proves the new after-the-fact retagging step for streaming mode
   produces the same end result as the old inline tagging did.
6. Import a multi-file zipped archive/bundle (`.zip`, `.tar.gz`, JSON
   bundle, or CSV bundle) and confirm it still imports correctly end to
   end -- this exercises the same chunked streaming path through the
   archive/bundle layer, not just a single plain file.

## v4.9.47 -- Fix: Acknowledge/Resolve appeared to silently do nothing during a large, still-storing import (2026-08-20)

Gal, testing v4.9.41, reported it directly: "it seems the acknowledge
button doesn't work while logs are saved to db" -- "in alert center
ofcourse." He then shared real evidence from his own `logscan.log`:

```
AlertActionWorker: background acknowledge(21) failed
Traceback (most recent call last):
  ...
sqlite3.OperationalError: database is locked
AlertActionWorker: background acknowledge(22) failed
...
sqlite3.OperationalError: database is locked
AlertActionWorker: background resolve(22) failed
...
sqlite3.OperationalError: database is locked
```

interleaved with several concurrent `Dummy-NN` threads (Dummy-79, 80,
81, 82...) each independently logging `connect: startup WAL checkpoint
starting` around the same few seconds -- and two full `logscan.log`
files (7740 and 7777 lines) uploaded for deeper digging.

**Root cause, confirmed with real evidence, in two parts.**

1. **The already-known driver.** v4.9.41 already moved Acknowledge/
   Resolve off the UI thread onto `AlertActionWorker`'s own background
   `QThread` with its own fresh SQLite connection -- correct, and it
   does stop the whole app from freezing. But it doesn't change the
   fact that the store phase of a large import (still one giant,
   uncommitted transaction on v4.9.41 -- the exact thing US-40/v4.9.46
   fixes with per-chunk commits, not yet deployed to Gal's machine)
   holds the database's write lock open for however long that import
   takes to store. Any other connection trying to write during that
   window has to wait it out.

2. **The part that made this instant and repeated, not just slow.**
   The failures in Gal's log happened within about a second of each
   click, not after any meaningful wait -- so I didn't stop at "it's
   contention, the 300s busy-timeout will sort it out." I wrote two
   standalone `sqlite3` repro scripts to check that assumption directly:
   with `timeout=300.0` set on both connections (exactly what
   `schema.py`'s `connect()` already does), ordinary busy contention DID
   wait and DID succeed once the blocking transaction committed. That
   disproved the simple explanation and pointed at something else. Reading
   `connect()` found it: every single new connection -- including the
   ones `AlertActionWorker` opens on every click, and the ones Alert
   Center's own live-rebuild opens on every tab switch -- unconditionally
   calls `_checkpoint_if_wal_already_bloated()` first. During the active
   import Gal's WAL was growing continuously (179.5MB to 1240.8MB+ within
   about 5 minutes), so it was staying above the 10MB threshold on every
   connection open, and each one independently ran its own
   `checkpoint_wal_truncate_with_retry()` (v4.9.35's own fix, 10 attempts,
   0.5s apart). With several `Dummy-NN` threads doing this at once, real
   contention piled up on top of the store transaction's own lock -- and
   that pile-up, not a single clean wait, is what produced instant,
   repeated failures instead of one patient one.

**Fix, deliberately scoped -- this is a defensive/UX fix, not a second
attempt at the store-transaction root cause (that's US-40/v4.9.46's
job, already built).**

1. **`alert_action_worker.py`** -- both `AlertActionWorker.run()` and
   `AlertRuleActionWorker.run()` (same risk profile, fixed proactively
   for consistency even though it wasn't the reported crash) now route
   their write through a new `_run_with_lock_retry()`: up to 10 attempts,
   0.5s apart (a 5s budget -- the same order of magnitude as the proven
   checkpoint-retry window), retrying ONLY on a `sqlite3.OperationalError`
   whose message contains "locked" or "busy". Any other exception, or a
   lock error on the final attempt, propagates immediately. On final
   exhaustion, the emitted error message contains the literal substring
   `"still locked after"` so the UI can tell "genuinely still contended"
   apart from any other failure.
2. **`views/alerts_view.py`** -- `AlertsView` now gives real, honest
   feedback instead of the old silent nothing. The instant Acknowledge
   or Resolve is clicked, that specific button is disabled and relabeled
   ("Acknowledging…"/"Resolving…") -- both a visible sign the click
   registered, and a way to stop a frustrated repeat click from spawning
   yet another overlapping worker/connection on top of the same
   contention. On failure, the button is re-enabled with its original
   label, and a new status label (`action_status_label`, same amber
   `#b45309` word-wrapped styling `add_logs_view.py` already
   established) shows a clear message: the "still locked after" case
   gets an honest, non-alarming explanation ("most likely a large import
   still writing... should clear on its own... try again in a bit"); any
   other error shows the real error text instead.

**What this fix deliberately does NOT do:** make the retry survive an
hours-long blocking transaction -- 5 seconds of retry budget cannot and
is not meant to outlast a store phase that (per Gal's own `conn.log`
timestamps, see the v4.9.46 writeup above) has taken up to ~6.8 hours on
v4.9.41. This fix's job is narrower and real on its own: ride out brief,
spurious contention (like the concurrent checkpoint storm above)
silently and successfully most of the time, and when it truly can't,
say so clearly instead of doing nothing visible. **Deploying the
already-built v4.9.46 will independently and substantially cut how often
this symptom occurs at all**, since it replaces the giant single-commit
store transaction with per-chunk commits -- the two fixes are
complementary, not redundant.

**Test evidence.** 3 new tests in `tests/test_alert_action_worker.py`
drive the real `AlertActionWorker` through `AlertService.acknowledge`
monkeypatched to fail with `sqlite3.OperationalError("database is
locked")`: `test_worker_retries_on_transient_lock_contention_and_succeeds`
(fails twice, succeeds on the 3rd call, confirms the real on-disk DB
state via a freshly reopened connection), `test_worker_gives_up_after_
exhausting_retries_and_reports_a_clear_message` (always locked, confirms
exactly 10 attempts and an error message containing "still locked
after"), and `test_worker_does_not_retry_a_non_lock_error` (a plain
`ValueError`, confirms exactly ONE call -- no retry for a non-lock
failure). 3 new tests in `tests/test_alerts_view.py` drive a REAL
`qtbot.mouseClick()` on the actual Acknowledge `QPushButton` (not a
direct method call -- this is what makes `self.sender()` real, exercising
the button-disable/relabel/restore path the existing direct-call tests
never touch): a success path confirms the row updates and the status
label stays hidden; a forced always-locked path confirms the button is
re-enabled with its original text and the friendly "still busy" message
shows; a forced non-lock error confirms the generic message shows
instead. All 17 pre-existing tests across both files re-confirmed
passing, unchanged, after the production-code edits.

**Honest disclosure on `AlertRuleActionWorker`'s coverage:** it shares
the exact same `_run_with_lock_retry()`/`_is_lock_contention()` helper
functions as `AlertActionWorker` (same module, same code path, just a
second call site for Add/Edit/Delete Rule), so the 3 new lock-retry
tests above exercise the real, shared retry logic those two classes both
depend on -- but no NEW test was written that specifically drives
`AlertRuleActionWorker` through a simulated lock failure the way
`AlertActionWorker` now is. All 6 pre-existing tests in
`tests/test_alert_rule_action_worker.py` were re-confirmed passing
unchanged. This is a real, if narrow, gap; flagged rather than silently
left unmentioned.

**Full suite:** 619 tests total, up from 613 in v4.9.46. AST scan for
new networking imports: clean, nothing new. Version bumped to 4.9.47 in
`logscan_desktop_app/__init__.py`.

**Delivered via zip only, per the standing instruction not to touch
Gal's machine without a fresh OK.** Gal has since given that OK for this
delivery ("please update my env with latest build after you finish your
current work") -- see the note at the end of this section for how that
was applied.

### Test steps

1. Run `python -m pytest tests/ -v` and confirm 619 tests pass (up from
   613 in v4.9.46), including all 3 new tests in
   `tests/test_alert_action_worker.py`
   (`test_worker_retries_on_transient_lock_contention_and_succeeds`,
   `test_worker_gives_up_after_exhausting_retries_and_reports_a_clear_message`,
   `test_worker_does_not_retry_a_non_lock_error`) and all 3 new tests in
   `tests/test_alerts_view.py`
   (`test_real_acknowledge_click_succeeds_and_removes_the_row`,
   `test_real_acknowledge_click_on_lock_contention_restores_the_button_and_shows_a_friendly_message`,
   `test_real_acknowledge_click_on_a_non_lock_error_shows_the_generic_message`).
2. In the running app, start a large import against a real (non-demo)
   database -- big enough that it's still actively storing for at least
   a minute or two. While it's still running, open Alert Center and
   click Acknowledge (or Resolve) on any active alert.
3. Confirm the clicked button IMMEDIATELY disables and relabels to
   "Acknowledging…" (or "Resolving…") -- this should be visible the
   instant you click, not after a delay.
4. If the click succeeds (the common case -- most clicks should now
   succeed even during an import, thanks to the retry): confirm the
   alert moves to Acknowledged (or to the History tab, for Resolve) as
   normal, with no error message shown.
5. If the click still fails after retrying (more likely on a very large,
   very early-stage import): confirm the button re-enables with its
   original label, and a clear amber status message appears explaining
   it's likely a large import still writing, that this isn't a crash,
   and to try again in a bit. Confirm no traceback or crash appears
   anywhere in the UI.
6. Check `logscan.log` for the same scenario: confirm any lock-related
   retries are now logged as `WARNING`-level "hit lock contention on
   attempt N/10 -- retrying" lines (not silent), and that a final failure
   (if any) logs a `WARNING` containing "still locked after", not a
   raw uncaught traceback.
7. Once import finishes and the write lock is fully released, confirm
   Acknowledge/Resolve now succeed immediately and reliably again for
   any remaining alerts.

## v4.9.48 -- US-36 delivered: total results counter for every Log Explorer search query (2026-08-20)

Gal: "please open USs with priority med to add in log explorer for the
query results - add total counter per every single search query" --
opened and picked up the same session (nothing blocking it, unlike most
of the rest of the open backlog right now).

**Root cause, confirmed by reading the real code.**
`ExplorerView._show_results()` already computed `total_matches` for
every single search, but only ever made `match_count_label` visible when
`total_matches > len(records)` -- i.e. only once a result set was large
enough to get truncated against the display cap (`MAX_RESULTS`). For an
ordinary query that returned everything on screen -- the common case;
Gal's own `logscan.log` shows plenty of these, e.g. "190/190 matches" --
the label stayed hidden, so the total was silently shown only for the
uncommon, truncated case.

**Fix.** `_show_results()` now always shows a real count: the existing
truncated-case wording is unchanged (AC2), a genuine zero shows "0
matching records", and any other count shows "N matching records" (with
correct singular/plural for exactly 1). The label updates on every
completed search, including filter changes, the same real-time way the
rest of Log Explorer already works (AC4) -- no new wiring needed there,
since every filter change already re-runs `_run_search()` end to end.

**One real design detail that needed care, not just flipping a
conditional (AC3).** `_show_results([], 0)` is called from THREE
different places: a genuine "matches nothing" state (e.g. every severity
checkbox unchecked), a genuine zero-match successful search, AND every
error path (`query_error_label`/background search failure), which also
happens to pass `total_matches=0`. Naively always showing "0 matching
records" from inside `_show_results()` would have shown that message
directly underneath a real error message -- actively misleading, exactly
what AC3 explicitly rules out. Fixed by keeping `_show_results()`'s new
default (always show a real count) and adding one explicit
`self.match_count_label.setVisible(False)` right after each of the three
error-path call sites (the `:memory:`-path `QueryError` catch, and both
branches of the background-worker `outcome` handling), so a real error
always shows ALONE, never alongside a conflicting zero-count message.

**Test evidence.** 4 new tests in `tests/test_explorer_filters.py`:
a small (1-record) untruncated result now shows a real count (AC1); a
genuinely empty result shows "0 matching records" with
`query_error_label` confirmed still hidden (AC3, the "real zero" half);
an actual query syntax error shows `query_error_label` alone with
`match_count_label` confirmed hidden (AC3, the "real error" half); and
unchecking a severity filter immediately updates the count from 5 to 4
matching records with no extra click (AC4). One pre-existing test,
`test_the_searching_indicator_is_replaced_once_real_results_land`, is
intentionally rewritten in place: it directly asserted the OLD, buggy
"stays hidden for an untruncated result" behavior this story exists to
fix, so its assertion is inverted to lock in the new, correct behavior
instead -- same precedent as prior stories rewriting a test that had
pinned a since-fixed gap (e.g. v4.9.31's Cisco IOS test, v4.9.40's
`StoreWorker` test). The existing truncated-case test
(`test_the_searching_indicator_text_is_replaced_when_results_are_truncated`)
was left completely unchanged, confirming AC2 holds.

**Full suite:** 623 tests total, up from 619 in v4.9.47. AST scan for
new networking imports: clean, nothing new. Version bumped to 4.9.48 in
`logscan_desktop_app/__init__.py`.

**US-36 is now Done.**

### Test steps

1. Run `python -m pytest tests/ -v` and confirm 623 tests pass (up from
   619 in v4.9.47), including the 4 new tests in
   `tests/test_explorer_filters.py`
   (`test_match_count_shows_for_a_small_untruncated_result_set`,
   `test_match_count_shows_a_real_zero_for_genuinely_no_matches`,
   `test_match_count_stays_hidden_when_a_real_query_error_is_shown`,
   `test_match_count_updates_immediately_when_a_filter_changes`).
2. In the running app, open Log Explorer against a real database and run
   an ordinary query that returns a small number of results (well under
   the display cap). Confirm a visible line appears above the results
   table reading something like "12 matching records" -- not nothing.
3. Run a query you know matches nothing (e.g. a nonsense search term).
   Confirm a visible "0 matching records" message appears -- not a blank
   table with no explanation, and confirm no error message appears
   alongside it.
4. Type a deliberately invalid query (e.g. `severity:ERROR AND` with
   nothing after it) and confirm the existing red query-error message
   appears ALONE -- confirm the new results-count line is NOT also shown
   underneath it.
5. Run a broad query large enough to exceed the display cap and confirm
   the existing "Showing X of at least Y matching records..." truncation
   wording still appears exactly as before -- unaffected by this change.
6. With any real result set showing, toggle a severity checkbox, a
   source, or the time range, and confirm the count updates immediately
   to match the new filtered result -- no extra click, no delay.

## v4.9.49 -- Windows-only test fix + pfsense_dhcpd severity fix (2026-08-20)

Two independent fixes, both from real reports the same day, bundled into
one delivery.

### Part 1 -- Windows-only test bug in `test_rotation_reopen_survives_a_bare_oserror`

Gal ran the full suite on his own Windows machine after v4.9.48 and hit a
real failure:

```
PermissionError: [WinError 32] The process cannot access the file because
it is being used by another process: '...\rotating.log'
```

He asked directly: "Is this failure block testing of 4.9.48?" **Answer:
no.** 622 of his own 623 tests passed, including every test new in
v4.9.48 -- this failure is unrelated to the Log Explorer results-counter
feature and is not a production bug at all. It's a genuine, Windows-only
bug in the TEST ITSELF, never caught before because this suite had only
ever been run on Linux.

**Root cause.** The original test simulated log rotation by calling
`os.remove()` on a file path while `FileWatcher`'s own handle from an
earlier `ingest_once()` call was still open. On Linux (POSIX), unlinking a
file while a handle to it remains open is allowed. On Windows, Python's
plain `open()` does not grant `FILE_SHARE_DELETE` by default, so
`os.remove()` on a path with ANY open handle -- even the same process's
own -- fails with a real sharing violation (`WinError 32`). This is a
genuine platform difference in the TEST's own approach, not in the
production code under test.

**Fix.** Rewrote the test to never touch the real filesystem for the
simulated rotation at all: `os.stat()` is monkeypatched to report a
different inode for the test's one path, which is exactly the signal
`_check_and_read()`'s real rotation-detection logic already looks at
(`_identity(path_st) != state.sig`). This exercises the real
detect-rotation/reopen code path deterministically on any OS, with no
delete/rename for a platform's file-locking rules to get in the way of.

Verified two ways: the full suite still passes (same 623-test count as
before, since this rewrites an existing test rather than adding one), and
a deliberate sanity check -- temporarily disabling the `os.stat`
monkeypatch -- confirmed the test correctly FAILS without the fix,
proving it's load-bearing and not a false-positive pass.

### Part 2 -- pfsense_dhcpd severity fix (real bug report)

Gal uploaded a fresh diagnostic log plus two Log Explorer screenshots
showing UNKNOWN-severity rows from `complex_network_logs.json::pfsense`
(`DHCPREQUEST for 192.168.1.105 ...` and `user 'vpnuser' authentication
failed ...`), asking "Please fix the unknow severity."

**Investigation confirmed this was NOT a new regression** -- both rows
were exactly the intentional, previously-documented behavior from US-25
(2026-08-18): the pfSense parser deliberately leaves both `pfsense_dhcpd`
and `pfsense_openvpn` UNKNOWN, per this project's "don't guess severity
from free-text content" convention.

**Re-examined with fresh eyes, `pfsense_dhcpd` turned out to be safely
fixable.** Its message's first whitespace-delimited token is always the
DHCP message TYPE -- a real RFC 2131 enum (DHCPDISCOVER/OFFER/REQUEST/
ACK/NAK/DECLINE/RELEASE/INFORM), not arbitrary free text, the same class
of mechanically-extractable signal as `pfsense_filterlog`'s own `action`
field fix. Fixed: DHCPNAK/DHCPDECLINE -> WARN (an active refusal, worth
attention), the routine lifecycle messages -> INFO, anything else stays
honestly UNKNOWN. Only DHCPREQUEST is evidenced against Gal's real data;
the rest of the mapping is documented from the RFC, flagged to re-verify
against a real captured NAK/DECLINE line once one turns up.

**`pfsense_openvpn` was deliberately left untouched.** Its message is
genuine free text with no enum signal at all ("user 'vpnuser'
authentication failed from IP ..."). Guessing severity from its keywords
would be a first-ever exception to this codebase's "never guess from free
text" convention -- left UNKNOWN pending Gal's explicit decision on
whether he wants that convention reversed for this one format.

**Test evidence.** `tests/test_pfsense_log_format.py`: 18 tests, up from
13 -- 5 new (`test_dhcpd_nak_message_gets_severity_warn_documented_not_yet_evidenced`,
`test_dhcpd_decline_message_gets_severity_warn_documented_not_yet_evidenced`,
`test_dhcpd_other_lifecycle_message_types_get_severity_info_documented_not_yet_evidenced`,
`test_dhcpd_unrecognized_message_type_stays_honestly_unknown`,
`test_dhcpd_empty_message_does_not_crash`), plus the existing
`test_dhcpd_message_is_free_text_so_severity_stays_unknown` renamed to
`test_dhcpd_request_message_gets_severity_info` and its assertion updated
from UNKNOWN to INFO (the real evidenced DHCPREQUEST case).

**Full suite:** 628 tests total, up from 623 in v4.9.48 (5 new; Part 1
above rewrote an existing test rather than adding one, so it contributes
0 to this delta). AST scan for new networking imports: clean, nothing
new. Version bumped to 4.9.49 in `logscan_desktop_app/__init__.py`.

### Test steps

1. Run `python -m pytest tests/ -v` and confirm 628 tests pass (up from
   623 in v4.9.48).
2. Confirm `test_rotation_reopen_survives_a_bare_oserror`
   (`tests/test_watcher_oserror_handling.py`) passes -- this is the fix
   for the exact failure Gal hit on his own Windows machine; re-running
   the full suite on Windows should now show 0 failures instead of 1.
3. Confirm the 5 new tests in `tests/test_pfsense_log_format.py` pass
   (see the list above).
4. In the running app: re-ingest `complex_network_logs.json` (or any
   pfSense dhcpd log) and confirm the DHCPREQUEST row in Log Explorer now
   shows INFO instead of UNKNOWN.
5. Confirm the openvpn row (`user 'vpnuser' authentication failed ...`)
   still correctly shows UNKNOWN -- this is intentional, unchanged
   pending your answer to the open question below, not an oversight.

**Open question, still needs your answer:** should `pfsense_openvpn`'s
free-text message get a keyword-based severity guess (e.g.
"authentication failed" -> WARN/ERROR) as a one-off exception to this
project's "never guess from free text" rule, or should it stay UNKNOWN by
design, same as it's been since US-25?

## v4.9.50 -- US-41 delivered: Kaspersky KAVRemover trace log support (2026-08-20)

Gal uploaded a real, complete 55-line trace log
(`kavremvr_20260804_020727_pid_12008.log`) from Kaspersky's official
KAVRemover uninstall/cleanup utility and asked "Please open US to support
parsing of this one." Opened as US-41, then two real open design
questions were asked directly rather than guessed at, Gal answered both,
and it was implemented the same session.

**Format.** Line shape: `<pid>:<tid-hex> <HH:MM:SS.mmm> <message>` -- a
decimal process ID, colon, hex thread ID (4e70/2658/5828 all appear in
the one real sample file -- multiple worker threads log to the same
file), a bare time-of-day with millisecond precision, then a free-text
message. New format name: `kavremover_trace`.

**Question 1 -- date.** No date exists anywhere in-line, only
time-of-day. The filename itself carries the full date
(`kavremvr_<YYYYMMDD>_<HHMMSS>_pid_<PID>.log`). Asked Gal directly:
derive the date from the filename, or fall back to ingestion time (the
existing treatment for every other date-less format in this codebase --
pfSense's BSD syslog, `cisco_ios_syslog`'s year-less uptime stamp)? **Gal
chose: derive from the filename.** This is the first format in this
codebase to source a timestamp from the filename rather than line
content or ingestion time -- implemented as a new format-scoped block in
`normalizer.py` (right before the generic `timestamp is None` fallback),
which extracts the `YYYYMMDD` segment via a small new regex, combines it
with the line's own `HH:MM:SS.mmm`, and tags the record
`timestamp_from_filename` (a new tag, wired into `KNOWN_TAGS` and the
Tag filter the same way `timestamp_fallback`/`reference_file` already
are). If the filename doesn't match the expected shape, this falls
through cleanly to the existing generic ingestion-time fallback instead
of guessing or crashing.

**Question 2 -- severity.** Some lines carry a real `error = N`
return-code field, but every line in the one real sample file that isn't
a genuine error still prints `error = 0` as its normal steady-state
value -- not a clean severity marker by itself, and there's no real
nonzero-error sample yet to confirm a safe mapping against. Asked Gal
directly: attempt a mapping now, or leave UNKNOWN until real evidence
turns up? **Gal chose: leave UNKNOWN for now** -- no severity mapping
attempted; this format falls through the same "don't guess" honest-
UNKNOWN path as `pfsense_openvpn`.

**Test evidence.** New `tests/test_kavremover_log_format.py`, 8 tests:
every line recognized, pid/tid/message correctly split out, a
non-primary hex thread ID line also recognized, the date correctly
derived from the filename (`2026-08-04` from
`kavremvr_20260804_020727_pid_12008.log`, combined with each line's own
time), severity honestly UNKNOWN for every line (including the one real
`error 3` line and an `error = 0` success line), no record dropped, and
a defensive check that a filename without a parseable date falls back to
ingestion time instead of guessing or crashing.

**Full suite:** 636 tests total, up from 628 in v4.9.49 (8 new). AST scan
for new networking imports: clean, nothing new. Version bumped to 4.9.50
in `logscan_desktop_app/__init__.py`.

**US-41 is now Done.**

### Test steps

1. Run `python -m pytest tests/ -v` and confirm 636 tests pass (up from
   628 in v4.9.49), including the 8 new tests in
   `tests/test_kavremover_log_format.py`.
2. In the running app, ingest a real `kavremvr_<YYYYMMDD>_<HHMMSS>_pid_
   <PID>.log` file and confirm every line now appears in Log Explorer as
   format `kavremover_trace` instead of unrecognized, with the message
   column showing the clean free-text message (pid/tid/time stripped
   out).
3. Confirm the Timestamp column shows the real date encoded in the
   filename (e.g. 2026-08-04 for `kavremvr_20260804_...`), combined with
   each line's own time-of-day -- not today's ingestion date.
4. In the Tags filter panel, confirm a new "Date derived from filename"
   checkbox appears, and that checking it isolates exactly this format's
   records.
5. Confirm the Severity column shows UNKNOWN for every KAVRemover row --
   this is intentional (per your own answer), not an oversight.

## v4.9.51 -- Fix: Record Detail panel could show a stale, mismatched row after re-filtering Log Explorer while a slow row-click was still loading (2026-08-21)

Gal reported this via a Windows Steps Recorder capture
(`record_details_display_bug.zip`) and asked "let me know if you succeed
to understand what is the bug in this psr." Investigated by extracting
the 18-step recording's own screenshots and per-step click log, then
cross-referencing exact real-world step timestamps against a fresh
`logscan.log` Gal uploaded in parallel -- the same method already
established for the Acknowledge-button investigation below.

**Root cause, confirmed directly from the code, not guessed from the
screenshots alone.** `_render_detail()` (views/explorer_view.py) already
had a staleness guard from v4.9.15, `self._detail_render_generation`, built
to catch a NEWER ROW CLICK superseding an older one while its
`context_lines()` lookup was still in flight on a background thread
(`ContextLinesWorker`, up to 2.4s under concurrent heavy ingest per
Gal's own log). That guard was only ever bumped by a new row click --
`_populate_table()` (called every time a search/filter query re-runs)
never touched it. So when Gal clicked a row in the unfiltered table, then
changed the query to `severity:unknown or severity:n/a` before that
row's slow lookup finished, the guard saw nothing had changed. The old
lookup then finished, sailed past the check, and called
`self.detail_panel.setVisible(True)` with content for a row that was no
longer even part of the newly-filtered 16-row result set -- exactly the
mismatched Cisco ASA content visible in Gal's recording, with no row
highlighted to match it.

**Fix.** `_populate_table()` now bumps the same
`self._detail_render_generation` counter every time results are
re-rendered (right alongside its existing `detail_panel.setVisible
(False)`). Any row-detail render still in flight from before that point
is now correctly recognized as stale by the pre-existing guard and
abandons itself instead of re-showing outdated content -- the panel
simply stays hidden until the user clicks a row in the current results.
The stale-render log message was also updated to name both possible
causes (a newer click, or a re-filter) instead of only the original one.

**Test evidence.** New
`test_row_click_still_in_flight_when_results_are_refiltered_never_shows_stale_detail`
in `tests/test_explorer_filters.py`, using the same deterministic
reentrant-hook technique as the existing v4.9.15 regression test (no
sleeps, no timing luck): the moment the clicked row's `ContextLinesWorker`
actually starts running, it fires a query change that excludes that row
from the results, made possible because the worker's own nested
`QEventLoop` pumps events while it waits. Confirms the stale render never
adds a context panel and the detail panel is never left visible with
orphaned content.

**Full suite:** 637 tests total, up from 636 in v4.9.50 (1 new). AST scan
for new networking imports: clean. Version bumped to 4.9.51 in
`logscan_desktop_app/__init__.py`.

### Acknowledge-button delay -- root cause now CONFIRMED (not yet fixed)

Separately, Gal sent a second, much shorter Steps Recorder capture
(`Acknowledge_button_bug.zip`, 2 steps) with his own typed comment on
step 1: "several secinds delay in acknowaledge button to reponse", plus
a fresh `logscan.log`. This upgrades the working hypothesis from the
2026-08-20 stale-UI investigation (main-thread/DB contention under heavy
concurrent import -- unconfirmed at the time) to a directly evidenced
root cause:

- Step 1 click recorded at 1:54:20 AM. Log shows a WAL checkpoint
  starting at the same second, and `AlertActionWorker: acknowledge(1)
  completed (background thread)` only at 1:54:23 -- a real ~3 second gap,
  matching Gal's own description almost exactly.
- Step 2 click recorded at 1:54:30 AM; `acknowledge(2) completed` at
  1:54:32 -- a real ~2 second gap.
- Both clicks landed while a concurrent background ingest was actively
  storing 20,000-record chunks into the same SQLite database (`stored
  20000/20000 records in 5.660s` / `6.079s` logged either side of these
  clicks), with a WAL checkpoint firing at the exact moment of the first
  click.

`AlertActionWorker` itself is not broken -- both calls did complete
successfully on a background thread, same conclusion as the 2026-08-20
investigation. The multi-second delay the button visibly has is real,
several seconds long as Gal described, and traces directly to lock/WAL
contention with the concurrent heavy-ingest write load on the same
database file -- not a code defect in the Acknowledge action itself.
**Not yet fixed** -- this is a scale/contention problem in the same
class as US-40's streaming-ingest work, not a small one-line bug, so it
needs a scoped design discussion (e.g. a dedicated connection/lock
strategy for interactive actions, or de-prioritizing background-ingest
writes while a user-initiated action is pending) before implementation,
same practice already followed for US-40.

### Test steps

1. Run `python -m pytest tests/ -v` and confirm 637 tests pass (up from
   636 in v4.9.50), including the 1 new test in
   `tests/test_explorer_filters.py`.
2. In the running app, click a row in Log Explorer, then -- before its
   Record Detail panel finishes loading -- change the search query or a
   filter checkbox. Confirm the Record Detail panel either stays hidden
   or shows the newly-clicked row's own content, never a mismatched
   older row's content.
3. Acknowledge-button delay: no code change yet, so this reproduces the
   same as before -- during a large concurrent import, click Acknowledge
   on an alert and confirm it still eventually completes (check
   logscan.log for `AlertActionWorker: acknowledge(N) completed`), but
   expect a real multi-second delay until a scoped fix is designed and
   implemented.

## v4.9.52 -- Fix: a file's LAST line was silently dropped forever if it had no trailing newline (2026-08-21)

Gal reported blank Message cells in Log Explorer for `anomaly_labels.txt`
and `debug.log` and asked "lets fix that blank message line. Can we fill
it with the message in the compatible log?" Rather than guess from a
screenshot, asked Gal for the actual raw source files -- he uploaded the
real `anomaly_labels.txt` (243 bytes, 4 flagged VM instance ids), which
turned out to show two completely different things, only one of which
was a real bug.

**Finding #1 (not a bug, left unchanged).** Line 2 of the real file is a
genuinely, completely empty line, sitting between the header sentence
and the first UUID (confirmed via `cat -A`/`wc -l` on the actual bytes).
A blank Message cell for that one row is correct, honest behavior -- the
source line really has nothing in it -- and this fix deliberately leaves
it exactly as-is.

**Finding #2 (a real, confirmed bug, now fixed).** The file's LAST
line -- `1643649d-2f42-4303-bfcd-7798baec19f9`, one of only four VM
instances the file flags as anomalous -- has no trailing newline
character. `wc -l` on the real file reports 5 lines for what is
actually 6 real lines of content, because the last one isn't
newline-terminated. Cross-checked against `logscan.log`: every one of
Gal's 6 historical "Add Logs" ingestions of this exact file reported
only 5 records, never the correct 6 -- this VM instance id had never
once appeared anywhere in LogScan.

**Root cause, confirmed directly from the code.**
`_vendored_ingestion/watcher.py`'s `_readlines_available()` deliberately
withholds any line that doesn't end in `\n`, on the assumption it might
still be mid-write, and waits for the rest to show up on the next
`poll()` -- correct behavior for live tailing. But `ingest_file()`'s
one-shot static-file path (`ingest_once()`, the exact code path "Add
Logs" uses) reuses this same function, and a one-shot read has no
future `poll()` that will ever come back to pick that withheld line up.
It was being discarded silently and permanently, every single time, for
any file (of any format) that simply doesn't end in a trailing newline
-- a very common, ordinary shape for hand-written or script-generated
text files, not a malformed or unusual file.

**Fix.** `_readlines_available()` gained a `flush_partial_line`
parameter: when `True`, a trailing no-newline line at EOF is yielded
instead of withheld. `ingest_once()` now passes `flush_partial_line=True`
(since a one-shot read genuinely never gets a second chance at that
line); `poll()` (live tailing) is completely unchanged and still
defaults to `False`, so an actively-growing tailed file's still-being-
written last line is correctly left alone until it's complete.

**Test evidence.** Two new tests in `tests/test_ingest_pipeline.py`:
`test_ingest_file_reads_the_last_line_even_with_no_trailing_newline`
reproduces the real `anomaly_labels.txt` shape byte-for-byte (including
the genuinely blank line 2) and confirms all 6 real lines -- including
the previously-dropped last UUID -- are now present.
`test_ingest_file_a_genuinely_blank_source_line_still_shows_a_blank_message`
locks in that Finding #1 above is deliberately left unchanged, so a
future change doesn't "fix" correct behavior.

**`debug.log`'s blank rows are still unconfirmed.** Gal's other report
(blank Message cells for `debug.log`) has not yet been checked against
the real `debug.log` file itself -- only this fix's general mechanism is
confirmed against `anomaly_labels.txt`. Worth checking once Gal shares
the actual `debug.log` (or the specific raw lines around the blank
rows): the same missing-trailing-newline bug is one plausible
explanation, but a separate, already-noted discrepancy (the most recent
`debug.log` ingestion recorded 155013 records vs. 155017 in all four
earlier ingestions of the same file -- a 4-record drop, not the 1-record
drop this specific bug would cause) suggests something else may also be
going on for that file, not yet investigated.

**Full suite:** 639 tests total, up from 637 in v4.9.51 (2 new). AST
scan for new networking imports: clean. Version bumped to 4.9.52 in
`logscan_desktop_app/__init__.py`.

### Test steps

1. Run `python -m pytest tests/ -v` and confirm 639 tests pass (up from
   637 in v4.9.51), including the 2 new tests in
   `tests/test_ingest_pipeline.py`.
2. Create a plain text file whose last line has no trailing newline
   (e.g. in a terminal: `printf 'line one\nline two' > no_trailing_nl.txt`
   -- note no `\n` after `printf`'s final argument). Add it via "Add
   Logs". Confirm BOTH lines appear in Log Explorer, including "line
   two" (previously silently dropped).
3. Re-add Gal's real `anomaly_labels.txt` (or ask him to re-add it from
   the app). Confirm Log Explorer now shows 6 records for that file
   (previously 5), and that `1643649d-2f42-4303-bfcd-7798baec19f9` now
   appears.
4. Confirm a genuinely blank source line still shows a blank Message
   cell (e.g. re-check row 2 of `anomaly_labels.txt`) -- this is
   unchanged, expected behavior, not something this fix alters.

## v4.9.53 -- blank source lines hidden from Explorer's default view (still real records, never dropped) (2026-08-21)

Direct follow-up to v4.9.52, per Gal's question after that fix: "please
consider to remove all parsing of empty message line what do you think?"

Before implementing, checked whether this project had already made a
decision on this. It had: back on 2026-08-18 (see
`tests/test_reference_file_tagging.py`'s own docstring and
`tests/test_squid_access_log_format.py`'s
`test_leading_blank_line_stays_unrecognized`, evidenced against a real
production Squid access log), this project deliberately committed to
"every line of a real file becomes some record -- nothing is ever
silently dropped," specifically so a file can always be audited as fully
and correctly read. Removing blank-line parsing outright would reverse
that principle in the opposite direction -- exactly the kind of silent
data loss v4.9.52 just finished fixing, just for a different reason.

Explained this tradeoff to Gal directly rather than picking one side
unilaterally; recommended a middle ground instead of full removal: keep
every blank line as a real, accounted-for record (so nothing is ever
silently missing), but hide it from Explorer's default view so it stops
being visual noise day to day -- the same pattern this project already
used for `reference_file`-tagged records. Gal agreed: "I agree with you.
Lets leave it as you wrote."

**Implementation.**

- `_vendored_ingestion/normalizer.py`: a record whose raw source line is
  genuinely empty (`not event.raw_text`) is now also tagged `blank_line`,
  alongside its existing `unrecognized` tag. No format's pattern can ever
  match an empty string, so this isn't scoped to any one format -- it's
  simply never true for anything else.
- `search_service.py`: `blank_line` added to `KNOWN_TAGS` (so it's a
  normal Tag-filter checkbox, same machinery as every other tag) plus a
  new `_HIDDEN_BY_DEFAULT_TAGS` set. `_search()`'s existing no-tag-
  selected branch now filters `blank_line`-tagged rows out of the
  returned page, client-side -- deliberately NOT at the SQL/WHERE level,
  since `tags` has no SQL index and adding an unindexed clause to every
  default (no-filter) search would reintroduce exactly the full-table-
  scan freeze class the file's own "NO-FILTER FIX" (v4.9.7) went to real
  lengths to eliminate. Explicitly checking the "Blank source line" tag
  filter still shows them -- that takes the pre-existing `if tag:` branch
  instead, unaffected by this change.
- `views/explorer_view.py`: added the "Blank source line (hidden by
  default)" label for the new tag's checkbox.

**Test evidence.** New test in `tests/test_ingest_pipeline.py` confirms
the blank-line record still carries the new tag at the ingestion layer.
Two new tests in `tests/test_search_service.py`:
`test_search_hides_blank_line_tagged_rows_by_default` (a default,
no-filter search never shows a blank-Message row, but the record still
genuinely exists in the store) and
`test_search_still_shows_blank_line_rows_when_that_tag_is_explicitly_
selected` (checking the tag filter still surfaces it). Full suite: 641
tests total, up from 639 in v4.9.52 (2 new, plus 1 existing test
extended in place). Version bumped to 4.9.53.

### Test steps

1. Run `python -m pytest tests/ -v` and confirm 641 tests pass (up from
   639 in v4.9.52).
2. Re-add `anomaly_labels.txt` via "Add Logs". Confirm Log Explorer's
   default view (no filters) no longer shows a blank-Message row for it
   -- you should see the header sentence and the 4 UUIDs, but not an
   empty row.
3. In the Tags filter panel, check "Blank source line (hidden by
   default)". Confirm the previously-hidden row now appears, with a
   blank Message cell, and uncheck it again to confirm it goes back to
   being hidden.
4. Confirm this file's total record count is unaffected (check via a
   direct query or by re-checking `service.count()` if scripting) --
   the blank line is still a real, stored record, just hidden by
   default, not deleted.

## v4.9.54 -- Skybox debug.log: multi-line DEBUG messages no longer fragment into bogus UNKNOWN records (2026-08-21)

Gal's screenshot showed `debug.log` rows with messages like
`Applications groups:[]`, `Not:false`, `destSendToRanges: 1`, each
showing severity UNKNOWN, and asked: "reg, the debug.log - I think we
should know how to parse correctly the severity of it. It looks simple
IMO." Rather than guess a severity-mapping fix from the screenshot,
asked Gal for real raw excerpts of `debug.log` -- he pasted several,
verbatim, and they showed this ISN'T a severity-mapping problem at all.

**Root cause.** These lines are fragments of a larger real Skybox DEBUG
log entry whose message legitimately spans multiple physical lines --
e.g. a real access-analyzer query dump:

    2020-01-16 14:33:10,911 DEBUG [...] (AccessAnalyzerHelper.java:1081) <...> FCA Query for host: dataplex_dcfw-0. Flags: isCalculateBlocked=true, isExplainViolations=true,
    Source Entities: reth3.889(id:22108),
    Use ranges (src): 172.28.150.72
    Target Entities: reth1.321(id:21787),
    Use ranges (dst): 172.28.131.3
    Arrive at services: ServicesRange[(TCP: 1-65535-->1526)],
    Applications:[]
    Applications groups:[]
    Not:false
    destSendToRanges: 1

The header line (`FCA Query for host: ...`) matches the existing
`skybox_trace` format correctly and already carries a real, correctly-
parsed severity: DEBUG. Every line under it, though, has zero learnable
common shape -- unlike a Java stack trace (always "at ...", "Caused
by:", indentation), these are arbitrary key:value fragments a Skybox
access-rule dump happens to produce. Before this fix, `parser_layer.py`
had no continuation rule that could recognize them, so each one closed
the open record and became its own standalone "unrecognized" entry with
severity UNKNOWN -- the exact rows in Gal's screenshot. Two more real
excerpts Gal provided confirmed the same mechanism in different shapes:
a `Client request: ...` Java object dump whose embedded `userComment`
field contained literal newlines of arbitrary free text (a ticket
comment a human once typed with line breaks), and a repeated bare
`Entity: id=NNNN;` list with no structure beyond that literal prefix.

**Fix.** `parser_layer.py`'s `ParserLayer.feed()`: while a `skybox_trace`
record is open, ANY line that doesn't match a known format is now
treated as a continuation of it, not just lines matching the existing
Java-stack-trace-shaped `_CONTINUATION_PATTERNS`. This is deliberately
scoped to the `skybox_trace` format only (not a global relaxation) --
the justification is "this one real, evidenced tool's log format is
known to embed arbitrary multi-line content in its own messages," the
same per-format reasoning already used throughout this codebase (e.g.
normalizer.py's per-format severity fallbacks), not a loosening of the
general "unrelated garbage lines don't get silently swallowed"
principle for every other format.

Severity needed NO new mapping code at all: once grouping is correct,
the record's severity comes from its real header line's own `DEBUG`
token, exactly the same untouched severity-mapping logic already
correct for every other line in this file.

**Test evidence.** New `tests/test_skybox_multiline_continuation.py`,
using both of Gal's real verbatim excerpts (the FCA Query dump and the
Entity-id list): confirms all continuation lines group into one record,
confirms none of them appear as bogus standalone records any more, and
confirms the grouped record ends up with severity DEBUG (not UNKNOWN)
automatically. Full suite: 645 tests total, up from 641 in v4.9.53 (4
new). Version bumped to 4.9.54.

### Test steps

1. Run `python -m pytest tests/ -v` and confirm 645 tests pass (up from
   641 in v4.9.53), including the 4 new tests in
   `tests/test_skybox_multiline_continuation.py`.
2. Re-add your real `debug.log` via "Add Logs". Confirm the FCA Query
   row (and similar multi-line DEBUG dumps) now show as ONE row with
   severity DEBUG, with the "Source Entities:"/"Target Entities:"/etc.
   fields visible in that row's Record Detail panel rather than as
   separate UNKNOWN rows in the main table.
3. Confirm ordinary single-line DEBUG entries either side of these
   dumps are unaffected -- still their own separate rows, correct
   severity, unchanged.
4. Search `severity:unknown` for `debug.log` and confirm the row count
   has dropped substantially compared to before this fix.

## v4.9.55 -- Mac.log: recognize macOS's severity-less BSD-syslog format, hide it from Log Explorer's default view (2026-08-21)

Gal's screenshots showed a real uploaded `Mac.log` (117,283 lines)
producing 342,000+ rows with severity UNKNOWN/N-A in Log Explorer, and
asked directly: "Its bit bother me. We have too many log lines that we
classifying as unknown. Is there any technical way to solve it?"

**Investigated first, no guessing.** Researched (with citations) whether
tools like Datadog can recover a real severity from this export style:
Apple's own `log(1)` docs confirm the plain-text `syslog` export style is
only defined to be compatible with legacy syslog(1) output and has no
level field at all -- unlike `log show --style json`/`--style ndjson`,
which DO carry a real, structured `messageType` field (Default / Info /
Debug / Error / Fault). Asked Gal whether he still had access to the
source Mac (or a saved `.logarchive`) to re-export in that structured
style, which would make this a normal parsing job instead of a guess --
he confirmed he does not. Given the choice between a labeled best-effort
keyword guess, a pure declutter, or both, Gal chose **declutter only**.

**What "declutter" means here.** Rather than lumping 100% of this file
into the generic `unrecognized` bucket (which would also mask unrelated,
genuinely-broken formats elsewhere) and hiding all of `unrecognized`
indiscriminately, this format gets its own real, named recognition in
`_vendored_parsers.py`, verified against the real uploaded file before any
code was written (a standalone match-rate script, not guessed from the
earlier screenshot, which truncated every message with "..."):

- `macos_syslog_text` -- the ordinary header shape (`"Jul  1 09:00:55 host
  process[pid]: message"`), matched 102,768 of 116,735 non-blank real
  lines (88%). `process` deliberately allows embedded spaces and dots
  (real values: "App Store", "BezelServices 255.10", "QQ jietu plugin",
  "com.apple.WebKit.WebContent") and an optional trailing `(child[pid])`
  parenthetical that `com.apple.xpc.launchd` lines carry (1,074 real
  lines).
- `macos_syslog_repeat_marker` -- syslogd's own de-duplication marker
  (`"Jul  1 09:00:56 --- last message repeated 1 time ---"`, host and
  process both legitimately absent -- standard syslogd behavior, not a
  malformed line), matched 4,377 lines.

The remaining ~9,590 non-blank, non-matching real lines are all
tab-indented multi-line continuation text (e.g. a WeChat Auto Layout
constraint-conflict dump) -- confirmed these needed zero new code:
`parser_layer.py`'s existing, format-agnostic continuation rule (its very
first pattern is bare leading-whitespace) already folds them into
whatever record is open, regardless of format.

`normalizer.py` tags any record of either new format `no_native_severity`
(severity legitimately stays UNKNOWN -- there's no `level` field to read,
so the existing generic severity fallback already does the right thing on
its own, no special-case needed). `search_service.py`'s
`_HIDDEN_BY_DEFAULT_TAGS` set (the same mechanism `blank_line` uses, from
v4.9.53) now also hides `no_native_severity`-tagged rows from Log
Explorer's default view -- still fully visible, unhidden, and correctly
counted by explicitly selecting that tag's checkbox ("No native severity
in source format (hidden by default)" in the Tags filter list). Nothing is
ever silently dropped; this only changes what shows by default.

Deliberately NOT touched: this format's own timestamp has no year ("Jul
1 09:00:55"), so it can't be parsed into a real, non-guessed datetime --
it already falls through to `normalizer.py`'s existing, pre-established
`timestamp_fallback` path (ingestion time + "Inferred timestamp" tag),
same as any other line whose timestamp text doesn't parse. That's a
separate, existing mechanism this fix intentionally left alone -- out of
scope for what Gal asked for here (severity decluttering only).

**Test evidence.** New `tests/test_macos_syslog_format.py` (9 tests),
using real verbatim excerpts from Gal's uploaded Mac.log: plain header
lines get the new format (not `unrecognized`); multi-word process names
are captured whole, not truncated at the first space; the `xpc.launchd`
parenthetical child-process wrinkle still matches; the repeat-marker line
gets recognized as its own format; severity stays UNKNOWN but gets tagged
`no_native_severity`; that tag is confirmed to be in
`_HIDDEN_BY_DEFAULT_TAGS`; and the real WeChat constraint-dump excerpt
folds into one multiline record with no bogus standalone fragments. Two
more tests added to `test_search_service.py` confirm the actual end-to-end
default-hide/explicit-tag-filter behavior. Also re-ran the entire real
117,283-line Mac.log file end-to-end (not just the excerpts) as a manual
sanity check before delivery: 107,145 total records, 100% tagged
`no_native_severity` with severity UNKNOWN, zero crashes, zero None
messages. Full suite: 656 tests total, up from 645 in v4.9.54 (11 new).
Version bumped to 4.9.55.

### Test steps

1. Run `python -m pytest tests/ -v` and confirm 656 tests pass (up from
   645 in v4.9.54), including the 9 new tests in
   `tests/test_macos_syslog_format.py` and 2 new tests in
   `tests/test_search_service.py`.
2. Re-add your real `Mac.log` via "Add Logs". Confirm Log Explorer's
   default view (no tag filter selected) no longer shows the 342,000+
   UNKNOWN-severity Mac.log rows.
3. In the Tags filter panel, check "No native severity in source format
   (hidden by default)". Confirm all of those Mac.log rows reappear,
   still tagged, still showing severity UNKNOWN honestly (never a guessed
   value).
4. Open a WeChat "Unable to simultaneously satisfy constraints" row (or
   similar multi-line dump) in Record Detail and confirm the full
   constraint list appears as ONE record's detail, not as several
   separate UNKNOWN rows.
5. Confirm every other format's rows (Skybox, Squid, pfSense, etc.) are
   completely unaffected -- unchanged counts, unchanged severities.

## v4.9.56 -- HPC.log real severity mapping (US-49), shared detection cache (US-50), Alert Center freeze fix (2026-08-23)

Three separate, independently-evidenced fixes, all from Gal's own real
data this session, bundled into one build.

### US-49: HPC.log severity mapping, now built from the real complete file

v4.9.24's original `hpc_cluster_numbered_event` fix was built from only
~96 lines Gal pasted directly into chat -- his real HPC.log upload had
failed at the time -- and deliberately left every multi-word
`<state>`/message combination (e.g. "Link error", "not responding",
"fan2 has failed") UNKNOWN rather than guess at meaning it hadn't
verified. Gal later uploaded the real, complete file: the public
LANL/loghub HPC dataset, 433,489 lines, 33.5MB. Ingesting it end-to-end
through this app's own pipeline confirmed 433,393 records recognized as
`hpc_cluster_numbered_event` (99.98% match rate -- 97 lines, 0.02%, have
an extra "subsys" token this format doesn't parse; a real, tiny, disclosed
gap, not fixed here given its scale) and 227,636 of those (52.5%)
UNKNOWN. A full frequency breakdown of every `<state>`/message value
behind that UNKNOWN pile found a real, evidenced, small-closed-enum
mapping for most of it -- the same "safely inferable from the format
alone" bar this project has used throughout (e.g. pfSense's CSV action
field, Cisco's digit codes): `state` values like `success`,
`state_change.available/unavailable`, `net.niff.up/down`, `temphigh`,
`psu`, `fdmn.panic`, `fan.failed`, `clusterfilesystem.not_served/
no_server`, `fdmn.full`, `abort`, `start`, `new` each map to one real
severity unconditionally, and three states (`status`, `bcast-error`,
`control`) needed their attached message text too, since the same state
covers multiple distinct outcomes (e.g. `bcast-error` covers "Link ok"
just as often as "Link error").

Two mappings were genuinely ambiguous, high-volume judgment calls, not
inferable from the format alone -- put to Gal directly rather than
guessed:

- `state="status"`, `message="configured out"` (19,839 real records) --
  Gal chose **INFO** (an intentional operator action, not a fault).
- Bare sensor telemetry (`temperature`/`fan` readings with no keyword at
  all, 76,511 real records) -- Gal chose to **leave these UNKNOWN**,
  since there's no reliable way to tell a normal reading from an
  abnormal one without a numeric threshold this format doesn't carry.

Implemented as a new `_HPC_STATE_SEVERITY` table plus per-state
message-prefix logic in `normalizer.py`, scoped strictly to
`hpc_cluster_numbered_event` records that are still UNKNOWN after every
existing rule has run -- nothing about any other format changed.
`tests/test_hpc_cluster_event_format.py`'s existing small-sample tests
were updated to match the new, correct, intentional behavior (e.g.
`by_message["Link error"]` now asserts `"WARN"`, not `"UNKNOWN"`); one
test was split in two so "genuinely still unmappable" (`"no recent
update"` under `state="control"`) stays its own explicit assertion
rather than being lost inside a renamed test.

### US-50: shared detection cache -- fixes the "(Not Responding)" freeze after large imports

Gal reported "LogScan v4.9.55 (Not Responding)" with a screenshot at
Alert Center and his own real `logscan.log` (11,350 lines), saying "3
min UI stale please check and fix." Root cause, read directly from that
log: `DashboardRebuildWorker`, `AlertsEvaluateWorker`, and
`RankedIssuesWorker` each construct their OWN throwaway
`DetectionService` instance per run (see each worker's own `run()`
method) -- so `DetectionService`'s existing per-instance cache (added
v4.8) never actually helps across workers, only within one worker's own
call chain. All three share the exact same expensive underlying step,
`_detection_records()`: a `DETECTION_MAX_RECORDS`=200,000-row SQL fetch
plus per-row conversion. Real timings from Gal's log, each one climbing
as his total record count grew past 700K+ this session (HPC.log 433K,
openstack_normal2.log 137K, openstack_normal1.log 52K,
openstack_abnormal.log 18K, Mac.log 107K, and more): `dashboard_rebuild_
worker` 12-23s, `alerts_evaluate_worker` 16-23s, `ranked_issues_worker`
5-7s, several firing back-to-back around the same ingest/navigation
events.

Fix: a thread-safe, module-level shared cache in `detection_service.py`,
keyed on `(db_path, count)`. If the total record count hasn't changed
since the last computation from ANY `DetectionService` instance on ANY
thread, the cached result is reused instead of paying for a second or
third identical fetch+convert. Deliberately a DIFFERENT class of fix
than an earlier signal-debouncing attempt this file's own `__init__`
comment already discloses as having caused a real stale-data regression
and a crash in testing -- this fix never touches WHEN or how often a
rebuild is triggered, only what happens once one starts. Safe across
threads under the GIL since the cached value is a plain, immutable list
of `DetectionRecord` dataclass instances (no live SQLite handle or Qt
object ever crosses a thread boundary), and the lock is only ever held
during a cheap dict read/write, never during the expensive fetch itself.
Deliberately keyed on `db_path` and skipped entirely for `":memory:"`
(every test in this codebase uses that literal path) -- each `":memory:"`
connection is its own isolated, unrelated database, so caching across
instances by that string alone would silently leak one instance's/test's
records into another. New tests in `tests/test_detection_service.py`
confirm the sharing behavior directly (by spying on
`SearchService.records_for_detection` call counts) rather than relying
on the absence of a regression elsewhere: two `DetectionService`
instances sharing a real file-backed `db_path`/count fetch exactly once,
a real count change correctly triggers a fresh fetch, and two
`":memory:"` instances never share a cache even when their counts happen
to match.

### Alert Center freeze on Acknowledge/Resolve -- a separate, previously-undisclosed bug

While investigating, Gal reported a SECOND, live freeze -- "why
acknowledge action causing to UI to not respond while there is no import
that run in background" -- with a fresh screenshot ("Alert Center
(5973)") and a fresh `logscan.log` whose very last line was
`AlertActionWorker: acknowledge(5926) completed (background thread)`,
then nothing. This is genuinely unrelated to US-50 above: it's pure Qt
widget-construction cost on the UI thread, not a detection recompute, so
it hits even when `evaluate()` itself is instant and nothing is
importing.

Root cause, confirmed by direct benchmark against the real
`AlertsView._render_lists()` code with real `Alert` objects (not a
guess): `AlertService.list_active_alerts()` has no `LIMIT` (unlike
`list_alert_history()`'s existing `limit=200`), and `_render_lists()`
built one real `QWidget` row (`QHBoxLayout` + severity badge + 2
`QLabel`s + 1-2 `QPushButton`s, each with a lambda-bound signal
connection) per ACTIVE alert, unconditionally, on the UI thread, every
single time -- including after every Acknowledge/Resolve click via
`_refresh_lists()`. Measured directly: 100 rows=0.10s, 200=0.21s,
300=0.32s, 500=0.58s, 1000=1.50s, 5973 (Gal's real count that
night)=**11.18s** of the UI thread doing nothing else -- long enough for
Windows to mark the window "(Not Responding)".

A second real `logscan.log` excerpt Gal sent live during this
investigation (two `AlertActionWorker` completions, on two DIFFERENT
alert ids, 5m50s apart) pointed to a compounding second bug: the
Acknowledge/Resolve button only disables *itself* on click -- every
OTHER alert's button in the list stays live. `_run_alert_action()`'s
nested `QEventLoop.exec()` (waiting for the background worker) still
pumps the Qt event queue while it waits, so a click on a DIFFERENT
alert's button reenters `_run_alert_action()` before the first call has
returned -- and each reentrant call pays its own full render cost at the
end. Several clicks stacking up this way (a natural reaction to an
apparently-stuck app) serializes into a multi-minute freeze instead of
one bounded ~11s one.

Two fixes, both in `views/alerts_view.py`:

1. `_render_lists()` now caps the ACTIVE list at 200 rendered rows
   (`_MAX_RENDERED_ACTIVE_ALERTS`, matching `list_alert_history()`'s
   existing default), sliced from the front of the already-`ORDER BY
   last_triggered_at DESC` query -- i.e. the most recently triggered N.
   The header count (`Alert Center (5973)`) and `countChanged` signal
   still report the REAL total; only which rows get drawn is capped.
   When truncated, the subtitle discloses it explicitly ("Showing the
   200 most recently triggered of 5973 active alerts...") -- same "no
   silent caps" convention as `dashboard_view.py`'s `_TRUNCATED_NOTE` and
   `issues_view.py`'s own truncation note.
2. `_run_alert_action()` now disables the WHOLE `alerts_list` (not just
   the clicked button) for the entire duration of any in-flight
   Acknowledge/Resolve action, closing the reentrancy window entirely --
   a second click anywhere in the list is no longer delivered until the
   first action finishes, rather than queuing up another full render
   cycle underneath it.

Four new tests in `tests/test_alerts_view.py` cover both fixes directly:
the render cap keeps the true count while capping rendered rows and
discloses truncation when over the cap (and stays silent under it); the
whole list is confirmed disabled for the full duration of an in-flight
action (via a spied, deferred `AlertActionWorker.start()`) and
re-enabled afterward, including on the error path.

### Test steps

1. Run `python -m pytest tests/ -v` and confirm 663 tests pass, up from
   656 in v4.9.55 (7 net new: 1 in `tests/test_hpc_cluster_event_format.py`
   for US-49's real-file mapping -- one old test was split into two, so
   only +1 net even though the file's assertions changed substantially
   -- 2 in `tests/test_detection_service.py` for US-50's shared cache,
   and 4 in `tests/test_alerts_view.py` for the Alert Center render cap
   + reentrancy guard).
2. Re-add your real HPC.log via "Add Logs". Search `severity:unknown`
   and confirm the row count has dropped substantially versus before
   this fix -- "Link error"/"Link in reset" rows now show WARN, "Link
   ok" shows INFO, "not responding" shows WARN, fan-failure rows show
   ERROR. Sensor-only temperature/fan rows with no keyword still
   honestly show UNKNOWN, per your own choice.
3. With a large multi-file import loaded (or your existing 700K+-record
   database), navigate between Overview Dashboard / Issues / Alert
   Center a few times in a row. Each should now noticeably NOT re-pay
   the full 12-23s detection recompute every single time -- only the
   first rebuild after a real record-count change should be slow.
4. Open Alert Center with a large number of active alerts. Click
   Acknowledge on one. Confirm the window responds within roughly a
   second, not 10+ seconds -- and confirm the header count is still the
   real total while the subtitle discloses if some rows aren't shown.
5. While one Acknowledge/Resolve action is still in flight (click one,
   then immediately try clicking a different alert's button), confirm
   the second click has no effect until the first one finishes -- no
   stacked freeze.

## v4.9.57 -- Log Explorer "0 of at least N matching records" bug fixed (US-52, 2026-08-23)

**Real bug, reported live by Gal** with a real `logscan.log` + screenshot:
searching `severity:N/A OR severity:unknown` in Log Explorer, with no tag
selected, showed "Showing 0 of at least 191,862 matching records --
narrow your filters or query to see more precisely." with an empty
results table and no chart -- looking exactly like a genuine zero-match
search, even though 191,862 real records matched.

**Root cause, confirmed by reading the code and reproducing it directly**
(not guessed): US-48 (2026-08-21) added a client-side filter that hides
rows tagged `no_native_severity` or `blank_line` from Explorer's default
(no-tag-selected) view, since `tags` has no SQL index and filtering it at
the SQL level on every default search would reintroduce the exact
full-table-scan freeze class the v4.9.7 "NO-FILTER FIX" went to real
lengths to eliminate. That filter runs client-side, only against the
already-fetched page of rows, and the code's own comment reasoned the
resulting "at least N may very slightly overstate" imprecision was "a
small, honest approximation" -- true when hidden-tagged rows are rare
noise (blank lines: 1 in a real file). It breaks down completely for a
query that explicitly targets the hidden category itself: `severity:
unknown` matches records whose severity is UNKNOWN specifically *because*
the source had no native severity field -- i.e. almost every real match
for this query IS `no_native_severity`-tagged, so the default-hide filter
stripped the ENTIRE fetched page (2,000 rows) down to zero, while
`total_matches` stayed at the true, unadjusted SQL total (191,862).
"Narrow your filters or query" was actively wrong advice: the records
exist, they were just hidden, and narrowing the query further changes
nothing about that.

Reproduced directly in this sandbox before fixing anything: a small
Mac.log-shaped (BSD-syslog, no severity field) dataset run through the
real `SearchService.search()` reproduced the exact "0 records / real
non-zero total" split from Gal's report.

**Fix:** `SearchResult` (search_service.py) gained a new
`hidden_by_default_count` field -- how many rows of the just-fetched page
got stripped by the `_HIDDEN_BY_DEFAULT_TAGS` filter (0 whenever a tag is
explicitly selected, since that filter only ever runs in the no-tag
branch). This does NOT add any new SQL query or index -- the tags-have-
no-index performance constraint that motivated the original client-side
design is fully preserved; it only reports a number the code was already
computing internally. `explorer_view.py`'s `_show_results()` uses it to
tell a real zero apart from a fully-hidden page: when every fetched row
was hidden, the label now reads "0 shown, but at least N records match --
all N fetched here are hidden by default (tagged "No native severity in
source" and/or "Blank source line"). Check that tag under Filters ->
Tags to see them; narrowing your query further will not help." -- honest
about what happened and what actually fixes it, instead of looking like
a dead end. The ordinary truncation message (page cap reached, nothing
hidden) is unchanged.

**Deliberately not changed:** the underlying US-48/US-45 decision itself
(hide blank-line/no-native-severity rows from the DEFAULT view) --
Gal's own prior choice ("declutter only") stands; this fix is purely
about not silently misleading the user once they go looking for exactly
what's hidden, via an explicit query or otherwise.

**Test steps:**
1. Run `python -m pytest tests/test_search_service.py -k hidden_by_default -v` -- confirms `SearchResult.hidden_by_default_count` is 0 for an ordinary query, 0 when a tag is explicitly selected, and correctly non-zero (and total_matches stays honest) when a query targets the hidden category with no tag selected.
2. Run `python -m pytest tests/test_explorer_filters.py -k fully_hidden -v` -- a real end-to-end reproduction (real ingest of Mac.log-shaped content, real search, real label text) confirming the new message appears, "narrow your filters" does NOT appear in it, and checking the tag reveals the real rows.
3. Manually: ingest a Mac.log-shaped file (or any source with no native severity field), search `severity:unknown` with no tags selected -- confirm the label reads "0 shown, but at least N records match..." rather than looking like a plain zero. Then check "No native severity in source" under Filters -> Tags and confirm the same rows appear.
4. Run the full suite: `python -m pytest tests/ -v` -- confirm no regressions.

## v4.9.58 -- US-19 security & privacy review: card-number redaction added (2026-08-23)

Per US-19's own scoping ("Claude drafts the review checklist and
redaction approach; Gal signs off"), proceeding autonomously per Gal's
"please proceed with your tasks per priority" -- this is the first of
this project's two open High-priority stories tackled today.

**Closed the one concretely disclosed AC1 gap:** card-like-number
redaction. `normalizer.py`'s own docstring had explicitly flagged this as
"an explicit US-01 fast-follow, not implemented here" since the original
redaction feature shipped. Added as a new `"card"` category in
`_REDACTION_RULES`, using a Luhn (mod 10) checksum -- the same real-world
approach PCI-DSS scanning tools use -- to tell a real card number apart
from an ordinary long digit run (order IDs, thread IDs, byte offsets,
timestamps).

**A real false positive was found and fixed while building this**, the
same way the "token" category's own 2026-08-18 false positive was found
and fixed: Luhn alone rejects only about 9 of every 10 random digit
runs, which turned out to not be selective enough -- a real fixture
already covered by `tests/test_yarn_expired_token_and_system_time_note_
format.py` (a genuine YARN log line, "current time is 1501163118927
found 1501162978221") has its second real epoch-millisecond timestamp
coincidentally pass the Luhn check, and the first version of this rule
silently redacted it. Fixed by requiring the same "keyword context, not
value shape alone" guard the token fix already established: a bare,
ungrouped digit run now only redacts when a card-related keyword
(`card`/`cc`/`credit`/`debit`/`visa`/`mastercard`/`amex`/`discover`/`pan`)
appears within 30 characters before it; a digit run written WITH real
card-style grouping separators ("4111 1111 1111 1111" / "4111-1111-1111-
1111") doesn't need the keyword, since ordinary logs essentially never
format a timestamp or ID that way.

**Also produced, as this story's other deliverable:** a full written
security & privacy review checklist (project doc
`claude/us-19-security-privacy-review-notes.md`) covering all three ACs
with real evidence -- the complete current redaction coverage table, an
independent re-verification (not just trusting the existing code
comment) that this app makes zero network calls anywhere in its source,
and a disclosed list of residual risks for Gal's own judgment (most
notably: `raw_line`, the original unmodified source text, is stored
unredacted in the database file -- not reachable through the app's UI
today, confirmed via a full grep of every view, but present at the
file level for anyone with direct database access). Status stays "To
Do" -> "In Progress", not "Done" -- AC3 explicitly requires Gal's own
sign-off, which this document is written to make easy but doesn't
substitute for.

**Test steps:**
1. `python -m pytest tests/test_redaction.py -v` -- confirms all 14
   redaction tests pass, including 2 new regression tests for the real
   false positive found today.
2. `python -m pytest tests/ -v` -- confirms the full suite (674 tests,
   up from 667) passes with no regressions.
3. Manually: ingest a log file containing a fake password, email, API
   token, and the standard Luhn-valid test Visa number
   (`4111111111111111`) in different lines; open each in Log Explorer's
   detail panel and confirm each shows `***REDACTED***` while the rest
   of the message stays readable.
4. Read `claude/us-19-security-privacy-review-notes.md` in full,
   especially the "Known limitations / residual risks" section, and sign
   off (or open follow-up items) per AC3.

## v4.9.59 -- two real fixes: HPC.log "Link ok" mis-scored as ERROR (US-11), and severity:N/A query returning 0 despite matching rows on screen (US-54, new)

Two fixes, both traced to real evidence Gal provided directly today, not
guessed at.

**US-11 fix -- "Link ok" mis-scored as ERROR.** Per Gal's direct review
of the US-11 severity-ranking sample packet: *"not every error is
FATAL. Link OK should be set with severity = INFO."* Real bug, not just
a labeling nitpick -- traced by grepping the actual real HPC.log rather
than assuming: the identical "Link ok" / "Link in reset" / "Link
error"(+broadcast-tree variants) messages appear in the real file under
TWO different `<state>` category tokens, `bcast-error` (105/92/2,354+
lines) and `error` (2,152/2,252/1,648 lines). A prior fix (US-49)
already correctly reclassified these by message content under
`state=="bcast-error"` -- but that logic only ran when the generic,
higher-priority `_normalize_severity(state)` exact-match check came
back UNKNOWN, and `state=="error"` resolves straight to ERROR via that
generic check (an exact dictionary match on the literal word "error")
before the smarter, message-content-aware logic ever got a chance to
run. Net effect: "Link ok" -- a recovery/OK message, not an error --
inherited ERROR severity purely because of which of two interchangeable
category tokens the source system happened to record for that specific
occurrence. Fixed in `_vendored_ingestion/normalizer.py` by running the
same message-content check unconditionally for both state values,
early enough to correct an already-(but-wrongly-)resolved severity
rather than only filling in a blank; the now-redundant duplicate check
that used to live inside the `state=="bcast-error"` branch was removed
rather than left as dead code.

**US-54 (new) -- `severity:N/A` query returns 0 despite matching rows
visibly on screen.** Live bug report, "please open a bug on search
query that returns 0 while there are matching severity in results,"
with a real logscan.log and screenshots attached. Root cause, confirmed
directly from Gal's own evidence log: `explorer_view.py`'s Explorer
table displays the text "N/A" in the Severity column for any record
tagged `reference_file` (a file like `abnormal_label.txt` where no line
matched any log format) -- but that "N/A" is a DISPLAY-only label; the
record's real, underlying stored severity for those rows is UNKNOWN,
same as anything else unclassifiable. A query for `severity:N/A`,
typed by copying exactly what the table shows (a completely reasonable
thing to expect works), compiled to `lr.severity = 'N/A'` in
`_vendored_query/compiler.py` -- a condition no real row could ever
satisfy, since no record's actual severity value is ever the literal
string "N/A". Gal's own logscan.log showed this precisely:
`severity:N/A OR severity:unknown` found real matches (the "OR unknown"
half doing all the work) while bare `severity:N/A` alone always
returned 0 total matches. Fixed by teaching the compiler that "N/A"
isn't a real severity value to look up at all -- it now compiles to a
tag-membership check (`EXISTS (... json_each(lr.tags) ...)`, the same
technique `store.py`'s `retag_source_as_reference_file()` already uses)
for rows tagged `reference_file`, for both the single-value form
(`severity:N/A`) and the list form (`severity:(N/A,ERROR)`).
Deliberately NOT made an alias for `severity:unknown`, which is
broader -- UNKNOWN also covers real, parseable log lines whose severity
just couldn't be classified (e.g. HPC.log's own bare temperature
readings), and reusing it for N/A would over-match every one of those
too, not just the non-log reference-file rows the "N/A" label actually
means.

**Test steps:**
1. `python -m pytest tests/test_hpc_cluster_event_format.py -v` --
   confirms "Link ok"/"Link in reset"/"Link error" now resolve
   identically (INFO/WARN/WARN) under both `state=="error"` and
   `state=="bcast-error"`, and that unrelated real `state=="error"`
   messages ("Linkerror event interval expired", real halt/boot
   failures, etc.) are unaffected.
2. `python -m pytest tests/test_reference_file_tagging.py -v` --
   confirms `severity:N/A` finds the real reference_file rows (matching
   what the Explorer table displays), does NOT over-match an ordinary
   log's own genuinely-unclassifiable line, is case-insensitive, and
   composes correctly with a real severity value via both `OR` and the
   `severity:(A,B)` list form.
3. `python -m pytest tests/ -v` -- confirms the full suite (679 tests,
   up from 674) passes with no regressions.
4. Manually: in Log Explorer, type `severity:N/A` alone (no OR) against
   a database containing an ingested `abnormal_label.txt`-shaped file --
   confirm real rows now appear, matching what the Severity column shows
   for those same rows.
5. Manually, for US-11: re-check the "Link ok" cluster in the Issues
   view against HPC.log -- it should no longer appear scored as an
   ERROR-severity issue.

## v4.9.60 -- US-55 (new): checking multiple Tag filter checkboxes silently fell back to "no filter" instead of a real OR (2026-08-23)

Live bug report from Gal, via two screenshots (all 7 Tag checkboxes
checked, `severity:unknown` query, results table still showing the "0
shown ... hidden by default -- check that tag" message from US-52) and a
follow-up logscan.log. Gal's own question: *"is this bug caused by the
same root cause of my earlier bug?"* -- the answer is no, a different
bug in a related area (the US-54 fix was in the query compiler; this one
is in Explorer's checkbox-to-filter wiring), confirmed by tracing his
new logscan.log directly.

**Root cause.** `explorer_view.py`'s `_run_search_uninstrumented()` had:

    tag = checked_tags[0] if len(checked_tags) == 1 else None

-- a deliberate earlier design choice ("more than one tag checked isn't
a meaningful OR, keep it simple"). In practice this meant checking ANY
number of tag boxes other than exactly one silently applied NO tag
filter at all (`tag=None`), which re-triggers US-52's default-hide-noise
behavior (`_HIDDEN_BY_DEFAULT_TAGS`, currently "No native severity in
source" and "Blank source line"). Gal's own logscan.log confirmed this
precisely: every search line logged after checking multiple tag boxes
showed `tag=None`. Checking every box -- exactly what the US-52 message
itself tells the user to do to reveal hidden rows -- was the one thing
guaranteed to keep them hidden, since "every box checked" is also "more
than one checked".

**Fix.** `SearchService.search()`/`_search()` (`search_service.py`) took
a single `tag: Optional[str]`; renamed and pluralized to
`tags: Optional[Sequence[str]]`, with true OR matching client-side
(`tag_set.intersection(record's tags)`), same semantics as
severities/sources' OR-groups. `explorer_view.py` now passes every
checked tag through (`tags = checked_tags if checked_tags else None`)
instead of collapsing anything beyond exactly one to `None`.

Deliberately does NOT mirror severities/sources' "every box checked ==
no filter" convention, even though it looks like the same shape at
first glance. Severity and source are mandatory, single-valued fields --
every record has exactly one of each, so checking every box really does
mean "match everything", identical to no filter at all. Tags are
optional, multi-valued markers -- a record can carry zero tags -- so
"every tag box checked" means "show records carrying at least one known
tag", which is a real, narrower filter than "no filter" (it still
excludes plain, untagged records that a true no-filter view would
include). Applying severity/source's collapse-to-None convention to
tags here would have "fixed" Gal's exact bug in a way that reintroduced
a smaller version of the same class of bug for anyone who really did
want "only tagged rows, of any kind."

**Test steps:**
1. `python -m pytest tests/test_search_service.py -v` -- confirms
   `search(tags=[...])` matches records carrying ANY of the checked
   tags (OR, not AND), and that passing every known tag still excludes
   a plain untagged record (does not silently become "no filter").
2. `python -m pytest tests/test_explorer_filters.py -v` -- end-to-end
   through the real UI: ingests a no_native_severity-tagged row (hidden
   by default) alongside a plain untagged row, checks every Tag
   checkbox, and confirms the previously-hidden row is now shown while
   the plain untagged row correctly drops out of view; also confirms
   unchecking every box returns to the ordinary default view.
3. `python -m pytest tests/ -v` -- confirms the full suite (682 tests,
   up from 679) passes with no regressions.
4. Manually: in Log Explorer, check 2 or more Tag checkboxes at once
   (including "No native severity in source" and/or "Blank source
   line") against a real database with rows carrying those tags --
   confirm matching rows now appear, instead of the "hidden by default"
   message staying stuck regardless of which boxes are checked.
5. Manually: uncheck all Tag boxes again and confirm the view returns
   to the ordinary default (hidden-by-default rows hidden again, every
   other row visible) -- the fix only changes what "1 or more checked"
   means, not "0 checked".

## v4.9.61 -- US-55 correction: "every Tag box checked" reverted to mean "no filter", not "tagged rows only" (2026-08-23, real bug per Gal, same day as v4.9.60)

v4.9.60's US-55 fix corrected the original bug (checking 2+ Tag boxes
silently applying no filter at all) but introduced a new, more subtle
one in the same area. Gal pushed on the fix immediately with a real
screenshot: Severity all 4 checked, Source all 35, Tags all 7 checked,
query blank -- "0 matching records", despite Issues/Alert Center
badges showing hundreds of real issues/alerts, proving the database
was very much not empty.

**Root cause.** v4.9.60's `_search()` treated `tags` with a true OR
across whatever was checked, and *deliberately* did NOT collapse
"every known tag checked" down to "no filter" -- reasoned (in that
version's own writeup) that unlike severity/source, where every record
always has exactly one value, a record can carry zero tags, so
"match any of these N tags" is a real, narrower filter even when N is
every tag that exists. That reasoning was internally consistent but
wrong about what a user actually expects: checking every box in every
filter group at once is a natural "clear all my filters" gesture, not
a request to narrow down to a special subset. Gal's own
`logscan.log` proved it out directly:
`tags=['unrecognized', 'multiline', 'timestamp_fallback',
'reference_file', 'timestamp_from_filename', 'blank_line',
'no_native_severity'] ... search: 0/0 matches` -- his freshly-ingested
HPC.log + partial Zookeeper.log data genuinely had zero rows carrying
any of those 7 tags at that point, so "match only tagged rows"
matched correctly, but uselessly, nothing. A follow-up screenshot from
Gal (6 of 7 boxes checked, one unchecked) confirmed the OR-narrowing
logic itself was working exactly as intended for a real subset
selection -- "2,000 matching records" for `severity:N/A OR
severity:unknown` -- which pinpointed the bug specifically to the
"every box checked" edge case, not the OR mechanism.

**Fix.** `search_service.py`'s `_search()` now checks whether the
passed `tags` covers every entry in `KNOWN_TAGS`; if so it behaves
exactly like `tags=None` (no tag-based filtering of any kind, and no
default-hide of the two normally-hidden tags either) -- the same
"every box checked == no filter" convention severities/sources already
use. A proper subset (anything short of every known tag) still narrows
to rows carrying any of the checked tags, unchanged from v4.9.60.
`explorer_view.py` needed no logic change -- it already passed every
checked tag straight through; only its explanatory comment needed
correcting.

**Test steps:**
1. `python -m pytest tests/test_search_service.py -v` -- confirms
   checking every known tag returns every record (tagged and
   untagged, including rows normally hidden by default), while
   checking a proper subset still excludes untagged rows (narrowing,
   unchanged).
2. `python -m pytest tests/test_explorer_filters.py -v` -- end-to-end:
   checks every Tag checkbox and confirms BOTH a normally-hidden row
   and a plain untagged row now appear together, then confirms
   unchecking every box returns to the ordinary default view.
3. `python -m pytest tests/ -v` -- confirms the full suite (683 tests,
   up from 682) passes with no regressions.
4. Manually: in Log Explorer, check every Severity, every Source, and
   every Tag box at once against a real database, with an empty query
   box -- confirm this shows the full record count, not "0 matching
   records".
5. Manually: check a proper subset of Tag boxes (not all of them, as
   in Gal's own follow-up screenshot) and confirm it still narrows
   correctly to rows carrying any of the checked tags.

## v4.9.62 -- Fix: dragging the separator between the results table and the Record detail panel did nothing (2026-08-23)

Gal reported "please fix the expand of record details window." Two
follow-up clarifying questions narrowed this down: not the Collapse/
Expand button (that toggle already works fine and is unchanged), not
the whole app window's maximize/resize -- specifically the draggable
splitter handle ("the separator") between the results table and the
Record detail panel, added back in v4.9 ("bottom window get cut need
to enlarge it") so Gal could give either pane more room. His answer:
"the separator" -- dragging it produces no visible effect at all.

**Root cause, confirmed by directly measuring real Qt size hints, not
guessed from the screenshot alone.** The results table and Filters
sidebar sit side by side inside `results_container`, the splitter's
FIRST pane; the Record detail panel is the SECOND pane, and
`_explorer_splitter.setChildrenCollapsible(False)` (deliberate, so
neither pane can be dragged away to nothing). Unlike the Record
detail panel's own content (which was already wrapped in a
`QScrollArea` back in v4.9, `detail_scroll`, specifically so a long
"Surrounding log context" couldn't force everything else off-screen),
the Filters sidebar's content (`filter_panel_content` -- Severity,
Source, all 7 Tag checkboxes, and the Time range block, all expanded,
nothing scrollable) was added directly into the layout with no such
wrapper. As more filters were added over time (Tags in v4.9.21, Time
range, etc.), that content's own real minimum height grew to roughly
700px. Because it lives inside the splitter's first pane, that ~700px
became part of `results_container`'s own reported `minimumSizeHint` --
measured directly at 723px, against a splitter that only had 703px of
real height to work with. With `setChildrenCollapsible(False)`
forbidding either pane from shrinking below its own minimum, once the
first pane's minimum alone met or exceeded the splitter's total
height, there was zero slack of any kind left to redistribute: every
`moveSplitter()` call (the same call a real mouse drag makes,
confirmed by driving it programmatically) produced the exact same
pair of sizes regardless of where the handle was dropped -- both
panes pinned to their bare minimums, which is exactly "I drag it and
nothing happens."

**Fix.** `_build_filter_panel()` (views/explorer_view.py) now wraps
`filter_panel_content` in its own `QScrollArea`
(`self.filter_panel_scroll`, `setWidgetResizable(True)`, no frame) --
the identical technique already used for the Record detail panel's own
content, applied to the one place it was still missing. This lets the
Filters sidebar be given LESS than its full natural height by the
splitter (reachable via internal scrolling if the results/detail split
leaves it little room) instead of demanding a fixed, ever-growing
minimum no matter what. Confirmed directly: after the wrap,
`results_container`'s `minimumSizeHint` dropped from 723px to 220px,
and `moveSplitter()` calls to different target positions produced
correctly different, proportional sizes instead of the same frozen
pair every time. The Collapse/Expand toggle for the Filters panel
(`_toggle_filter_panel_collapsed`) is unchanged -- it still hides/shows
`filter_panel_content` directly, which now simply lives inside the new
scroll area rather than directly in the panel's layout.

**Test evidence.** New
`test_dragging_the_separator_between_results_and_detail_actually_resizes_them`
in `tests/test_explorer_filters.py` drives the splitter the same way a
real drag does (`QSplitter.moveSplitter()`) to two very different
target positions and asserts the resulting pane sizes actually differ
-- confirmed this test fails without the fix (both drags produce an
identical `[723, 126]` pair) and passes with it. It also asserts
`results_container`'s `minimumSizeHint` stays under 300px, as a direct
regression guard: if the Filters sidebar ever grows more controls in
the future and loses its scrollability again, this test will fail
before Gal ever has to notice by hand.

**Full suite:** 684 tests total, up from 683 in v4.9.61 (1 new).
Version bumped to 4.9.62 in `logscan_desktop_app/__init__.py`.

### Test steps

1. Run `python -m pytest tests/test_explorer_filters.py -v` -- confirm
   the new
   `test_dragging_the_separator_between_results_and_detail_actually_resizes_them`
   test passes.
2. Run `python -m pytest tests/ -v` -- confirm all 684 tests pass (up
   from 683 in v4.9.61), no regressions.
3. Manually, in Log Explorer: click any row so the Record detail panel
   is showing. Hover the thin horizontal bar directly between the
   results table and the "Record detail" header until the cursor
   changes to a resize cursor, then drag it up and down. Confirm the
   results table and Record detail panel actually grow and shrink as
   you drag, in both directions.
4. Confirm the Filters sidebar (Severity/Source/Tags/Time range) still
   works exactly as before: all its checkboxes and the Time range
   fields still filter correctly, and its own "▲ Collapse"/"▼ Expand"
   button still hides/shows the whole filter list. If the sidebar ever
   needs more vertical room than the panel currently has, confirm it
   now scrolls internally (a scrollbar appears) instead of pushing
   other content off-screen.
5. Drag the results/detail separator to give the Record detail panel a
   lot more room, then click through a few different rows -- confirm
   your chosen split size is remembered as you click different rows
   (matches the existing behavior from v4.9).

## v4.9.63 -- Fix: re-adding an already-imported, OneDrive-synced file could waste ~7 minutes fully re-parsing it (2026-08-23)

Gal pasted a real logscan.log excerpt and asked "IS THIS NOEMAL?": a
220MB `access.log`, re-added via Add Logs, storing `0/20000` new records
in EVERY single 20,000-record chunk, 13 chunks in a row over roughly 7
minutes -- plus, in the same excerpt, an ordinary search that took 23.7
seconds and a row click that took 9.6 seconds, both while that re-parse
was still running in the background.

**Investigation.** Confirmed with Gal directly first: no new data was
expected -- he'd re-added files already imported earlier. That ruled out
data loss immediately (the per-record id-based dedup this app has always
had is exactly why every record correctly came back as "already
present": 0 new is the *safe* outcome here, never silent loss). What
still needed explaining was why AddLogsView's existing "skip
already-imported, unchanged files" optimization (added 2026-08-16
specifically to avoid this exact wasted-work pattern) didn't fire at
all. A second, fuller logscan.log Gal uploaded on request showed the
answer directly: earlier the same evening, the SAME 9 files were
correctly skipped in well under a second ("9 of 9 path(s) skipped as
already-imported/unchanged") -- proving the skip mechanism itself works.
The one file that DIDN'T skip, `access.log`, lives at
`C:/Users/galwo/OneDrive/Documents/Log_examples/access.log` -- inside a
OneDrive-synced folder.

**Root cause.** `AddLogsView._should_skip_unchanged()` decided "unchanged"
purely by comparing a file's exact `(size, mtime)` against what was
recorded the last time it was fully imported. OneDrive (like other
cloud-sync clients) is well known to touch a file's modified-time during
its own sync/hydration cycle without changing a single byte of its real
content -- and an exact mtime match has zero tolerance for that: any
difference at all, for any reason, forces a full re-parse, no matter how
large the file or how certain the content actually is unchanged. For a
220MB file, that full re-parse (reading, normalizing, and attempting to
store every record, even though every single one turns out to already
exist) took roughly 7 minutes -- and the real, concurrent database writes
that re-parse generated are also why the search and row-click in the
same excerpt were unusually slow: the same lock/WAL-contention pattern
already root-caused elsewhere in this project (the Acknowledge-button
delay investigation), here self-inflicted by needless work.

**Fix.** Added a fallback specifically for "size still matches exactly,
but mtime doesn't": instead of giving up and doing a full re-parse,
compare the file's actual content via a fast whole-file hash
(`search_service.hash_file_contents()`, stdlib `blake2b`, no new
dependency) against a hash recorded the last time this exact file was
fully imported. If they match, the file is genuinely unchanged --
skipped, exactly like the existing fast path, with the recorded mtime
quietly refreshed so the *next* check on this file is instant again (no
re-hashing). If they don't match (or size itself differs, as before),
it's treated as changed and fully re-ingested, same as always. The hash
itself is computed on `IngestWorker`'s own background thread, right
after a file finishes ingesting successfully -- never on the UI thread --
so a brand-new import's cost is unaffected either way; the one place
this fix does add a real, synchronous cost is the fallback check itself
(a full sequential read of the file, on the main thread, only when size
matches but mtime doesn't) -- a few seconds even for a very large file
on any real disk, a small and clearly-scoped trade against the multi-
minute full parse-and-discard cycle it replaces. `ingested_files` (the
small table this lives in) gained a new `content_hash` column via a
guarded `ALTER TABLE`, so Gal's real, already-populated database migrates
in place with no data loss -- existing rows simply have no hash yet
until the next time each file is fully re-imported.

**Test evidence.** 11 new tests: `test_search_service.py` covers
`hash_file_contents()` directly (stable for identical bytes, unaffected
by mtime alone, genuinely different for same-length-but-different
content, `None` for a missing file), the new `file_content_hash()`
accessor, `record_file_fingerprint()`'s hash round-trip -- including the
critical regression guard that omitting `content_hash` on an update
(the mtime-only refresh) never wipes out a previously recorded hash --
and the `ALTER TABLE` migration running correctly against a database
created before this fix existed. `test_add_logs.py` covers the real
end-to-end behavior: a file with its mtime touched but content
unchanged is skipped without a real re-parse (confirmed this test
actually fails without the fix -- reproducing the exact bug), and a
file that's genuinely different content at the exact same byte length
(one digit flipped in place) is correctly NOT skipped, proving the
fallback compares real content, not just size.

**Full suite:** 695 tests total, up from 684 in v4.9.62 (11 new).
Version bumped to 4.9.63 in `logscan_desktop_app/__init__.py`.

### Test steps

1. Run `python -m pytest tests/test_search_service.py -v` -- confirm all
   the new `hash_file_contents`/`file_content_hash`/
   `record_file_fingerprint` tests pass, including the migration test
   against a pre-existing database.
2. Run `python -m pytest tests/test_add_logs.py -v` -- confirm the two
   new tests pass (mtime-touched-but-unchanged is skipped; genuinely
   different same-size content is not skipped).
3. Run `python -m pytest tests/ -v` -- confirm all 695 tests pass (up
   from 684 in v4.9.62), no regressions.
4. Manually: add a real file via Add Logs, let it finish, then touch
   just its modified-time without changing its content (on Windows,
   PowerShell: `(Get-Item path\to\file.log).LastWriteTime = Get-Date`)
   and re-add it. Confirm it's now skipped instantly (a new "already
   imported" recent-list entry, no progress bar, no
   `add_records: stored 0/N` lines in logscan.log for it) instead of a
   full re-parse.
5. Manually: append a new line to a previously-imported file (a real
   content change) and re-add it. Confirm it's still fully re-ingested
   as before -- this fix only changes the mtime-only-drift case, nothing
   about genuinely modified files.

## v4.9.64 -- US-49 (new): Zeek/Bro conn.log support -- every line was falling through as "unrecognized" (2026-08-23)

Gal: "again there is a log format that we parse as unknown to all of its
log lines" -> (asked which file) "the file is huge conn.log" -> (asked
what it looked like) "it seems like access rules logs".

**Investigation.** `conn.log` is Zeek/Bro's connection log -- one line
per observed network connection (source/dest IP, ports, protocol,
duration, bytes, TCP handshake/teardown state). This exact follow-up was
predicted back in US-27's own writeup (the Modbus/SCADA log fix,
2026-08-18), which explicitly scoped itself NARROW to modbus.log only and
flagged conn.log/dns.log/http.log as "out of scope here and would need
their own future US if/when Gal has real samples of them." Gal now had
real samples -- pasted directly in chat (~150 real lines across two
messages, not a file upload, since the real source file is "huge"),
covering 4 distinct real `conn_state` values (SF, S0, REJ, SH).

**Root cause.** The existing `zeek_modbus_data_row` pattern (US-27)
requires EXACTLY 8 tab-separated fields ending the line. Every real
`conn.log` data row has 20 tab-separated fields (a documented, older
Zeek/Bro conn.log schema, consistent with the real epoch timestamps seen
-- March 2012, predating a later schema change that added a separate
`local_resp` column) -- so the pattern's 8th field could never reach
end-of-line, and every real connection row fell straight through to
`format="unrecognized"`/`severity=UNKNOWN`, matching Gal's report
exactly ("unknown to all of its log lines").

**Fix.** Added a new `zeek_conn_data_row` pattern (`_vendored_parsers.py`)
matching conn.log's real 20-field layout: `ts uid id.orig_h id.orig_p
id.resp_h id.resp_p proto service duration orig_bytes resp_bytes
conn_state local_orig missed_bytes history orig_pkts orig_ip_bytes
resp_pkts resp_ip_bytes tunnel_parents`. Any `#`-prefixed Zeek header/
footer lines (if present in Gal's real full file) are already handled --
the existing `zeek_modbus_meta_line` pattern only checks the directive
keyword, not the `#path` value, so it works for conn.log's header exactly
as it already did for modbus.log's.

Like modbus.log's data rows, a conn.log row has no free-text message
field at all -- `normalizer.py` rebuilds one clean, readable message from
the real captured fields instead of showing the raw tab-separated line
(same "jumbled tabs in the Message column" problem the modbus.log fix
disclosed). Severity comes from `conn_state`, Zeek's own documented,
mechanically-extractable enum for how a connection's handshake/teardown
went: `SF` (normal) -> INFO, `REJ`/`S0`/`SH`/`SHR` (rejected / no reply /
incomplete handshake) -> WARN, `RSTO`/`RSTR`/`RSTOS0`/`RSTRH` (TCP reset)
-> WARN. Only SF/REJ/S0/SH are actually evidenced in Gal's real pasted
data; the rest of the mapping is Zeek's own long-documented semantics,
not yet evidenced -- same "real, documented, not-yet-evidenced" caveat
already carried by earlier fixes in this project (fortinet_kv_log's
EMERGENCY alias, web_access_log_ncsa's 5xx branch). `S1`/`S2`/`S3`/`OTH`
are genuinely ambiguous (a connection can be legitimately still-open, not
clearly good or bad) and are deliberately left UNKNOWN rather than
guessed at.

No normalizer.py timestamp changes were needed -- conn.log's `ts` is the
same float-Unix-epoch shape (`1331901000.000000`) the modbus.log fix
already added a fallback for.

**Test evidence.** 12 new tests in `tests/test_zeek_conn_log_format.py`,
built from Gal's real pasted lines verbatim: every row recognized (not
unrecognized), correct timestamps, a readable non-tab message, correct
severity for all 4 real evidenced `conn_state` values (SF/S0/REJ/SH), a
defensive malformed-short-row check, and a collision guard confirming a
real 8-field modbus.log row still correctly matches `zeek_modbus_data_row`
and not this new 20-field pattern. Also spot-checked against all ~150
real lines Gal pasted directly (not just the test fixture subset): 100%
recognized, 0 unrecognized, no crash.

**Full suite:** 707 tests total, up from 695 in v4.9.63 (12 new).
Version bumped to 4.9.64 in `logscan_desktop_app/__init__.py`.

### Test steps

1. Run `python -m pytest tests/test_zeek_conn_log_format.py -v` --
   confirm all 12 new tests pass.
2. Run `python -m pytest tests/test_zeek_modbus_log_format.py -v` --
   confirm all existing Modbus tests still pass unchanged (the new
   pattern must not collide with it).
3. Run `python -m pytest tests/ -v` -- confirm all 707 tests pass (up
   from 695 in v4.9.63), no regressions.
4. Manually: add your real `conn.log` file via Add Logs. Confirm records
   now show a real format (not "unrecognized") and a readable Message
   column (protocol, service, source/dest IP:port, state, duration,
   bytes, packet counts) instead of raw tab-separated text.
5. Manually: filter by Severity in Log Explorer. Confirm rows with
   `state=SF` show INFO, rows with `state=REJ`/`S0`/`SH` show WARN, and
   only genuinely ambiguous states (if any appear in your real file --
   S1/S2/S3/OTH) still show UNKNOWN.

## v4.9.65 -- US-49 follow-up: conn.log's icmp+OTH rows still showing UNKNOWN, plus real RSTO evidence (2026-08-23)

Gal, after testing v4.9.64 against his real, complete `conn.log.zip`
(547MB) and pasting a screenshot: "It seems that the fix is not
complete." His Log Explorer screenshot showed hundreds of rows still at
`severity=UNKNOWN`, every single one visible being `proto=icmp` with
`conn_state=OTH`.

**Investigation.** v4.9.64's severity mapping deliberately left `OTH`
(along with `S1`/`S2`/`S3`) as genuinely ambiguous and UNKNOWN, following
this project's "don't guess from ambiguous data" convention -- correct
for TCP, where `OTH` really does mean Zeek only saw mid-stream traffic
and missed the connection's real start. But ICMP is a different case:
ICMP has no SYN/FIN/RST handshake flags at all, and Zeek's `conn_state`
is fundamentally a description of those flags. That means for
`proto=icmp`, `conn_state` can ONLY ever be `"OTH"` -- it is not a sign
that Zeek missed anything, it is the unconditional, 100%-mechanical
value every real ICMP row gets. This makes icmp+OTH "safely inferable
from the format alone," the same bar this project already applies
elsewhere (e.g. `zeek_modbus_data_row`'s `exception="-"` -> INFO), unlike
TCP's genuinely-ambiguous OTH.

**Fix.** Added a `conn_state=="OTH" and proto=="icmp"` -> INFO branch in
`normalizer.py`, placed before the existing catch-all `S1`/`S2`/`S3`/
`OTH` branch so icmp+OTH is matched first. TCP's `OTH` (and any other
protocol's) is untouched and still stays honestly UNKNOWN.

**Real-data confirmation and new evidence.** Gal then pasted a third
batch of ~100 real raw conn.log rows (no accompanying text). This batch:
- Independently confirmed the icmp+OTH root cause with real raw tab-
  separated rows (not just a rendered screenshot) -- e.g. real rows with
  `proto=icmp`, `conn_state=OTH`, and `orig_p`/`resp_p` of 135/136 (real
  ICMPv6 Neighbor Discovery message types, not arbitrary numbers).
- Provided the first real evidence for `RSTO` (a real TCP reset), e.g.
  `192.168.202.83:33352 -> 192.168.206.44:111 state=RSTO ... history=ShAR`
  -- previously `RSTO`/`RSTR`/`RSTOS0`/`RSTRH` were only "documented, not
  yet evidenced" in Gal's real data.
- Also showed real `S0` on UDP traffic (NTP and NetBIOS) -- already
  correctly handled by the existing proto-agnostic `S0` rule, so no code
  change was needed there, just confirming evidence.

**Test evidence.** `tests/test_zeek_conn_log_format.py` updated: the
previously-reconstructed `_ICMP_OTH_ROW` fixture (built to match a
rendered screenshot, since the raw row wasn't available at the time) was
replaced with a verbatim real row from this third batch. Two new tests
added: `test_icmp_oth_conn_state_gets_severity_info` (now backed by real
data, not a reconstruction) and `test_rsto_conn_state_gets_severity_warn`
(new, using the real RSTO row). `test_tcp_oth_conn_state_stays_unknown`
(synthetic, not from Gal's real data) confirms the icmp-scoped fallback
doesn't leak to TCP's OTH.

**Full suite:** 710 tests total, up from 707 in v4.9.64 (net +3: 2 new
assertions plus the RSTO test; the reconstructed ICMP row was replaced
in place, not added alongside).
Version bumped to 4.9.65 in `logscan_desktop_app/__init__.py`.

### Test steps

1. Run `python -m pytest tests/test_zeek_conn_log_format.py -v` --
   confirm all 15 tests pass, including
   `test_icmp_oth_conn_state_gets_severity_info` and
   `test_rsto_conn_state_gets_severity_warn`.
2. Run `python -m pytest tests/ -q` (with `QT_QPA_PLATFORM=offscreen` set,
   this project's test-sandbox convention for the GUI tests) -- confirm
   all 710 tests pass, no regressions.
3. Manually: re-add your real `conn.log` file via Add Logs. Confirm the
   `icmp` rows that previously showed `severity=UNKNOWN` now show INFO.
4. Manually: filter by Severity = UNKNOWN in Log Explorer. Confirm the
   icmp rows are gone from that filter; only genuinely ambiguous rows (if
   any -- TCP `OTH`, or `S1`/`S2`/`S3`) remain, if your real file has any.
5. Manually: filter by Severity = WARN. Confirm rows with `state=RSTO`
   (TCP reset) now appear correctly classified as WARN.

## v4.9.66 -- Alert Center: Acknowledge/Resolve/Manage Rules buttons missing entirely (2026-08-24)

Gal, from two real screenshots: "missing acknowledge and resolve buttons
and manage rules button." Every active row showed only its red
"TRIGGERED" badge and description text -- no Acknowledge/Resolve
buttons at all -- and the header had no "Manage Rules…" button either,
even though `alerts_view.py` unconditionally creates all three, and
existing tests already confirmed they exist as real objects with the
right text.

**Diagnosis.** Three follow-up answers from Gal pinned this down
precisely: (1) resizing the window made the buttons appear, (2) his
Windows display scaling is a plain 100% (ruling out a DPI-scaling
theory), (3) clicking in the blank space where a button should be did
nothing at all (ruling out "the button is there but just invisibly
styled"). Root cause: `AlertsView` is built standalone -- fully
constructed, including every row for today's active alerts -- and only
afterward inserted into `MainWindow`'s already-visible `QStackedWidget`
(see `main_window.py`'s `_swap_in_real_views()`). Qt only *schedules* a
freshly-built widget's internal layout/geometry pass in that state; it
doesn't run it immediately, and nothing in this view's construction
forced it to run early. The header's `manage_rules_button` was
literally left sitting at Qt's raw top-level-widget default geometry,
`QRect(0, 0, 640, 480)` -- proven directly by a before/after comparison
of this exact scenario -- rather than its real, small button-sized
geometry, which is indistinguishable from "not there" on screen. A
manual window resize forces that same deferred pass to run, which is
exactly why it "fixed" things for Gal.

**Fix.** Two calls added to `alerts_view.py`, both forcing Qt's
deferred layout pass to run synchronously instead of depending on a
later event: `self.layout().activate()` at the end of `__init__` (fixes
the header row, including `manage_rules_button`), and
`self.alerts_list.doItemsLayout()` / `self.history_list.doItemsLayout()`
at the end of `_render_lists()` and `_render_placeholder()` (fixes each
row's Acknowledge/Resolve buttons). Nothing about *when* or *how often*
this view rebuilds changed -- only that its layout is finalized
immediately at each rebuild, rather than left to chance.

**Test evidence.** Verified the exact mechanism directly: constructing
`AlertsView()` with the fix reverted showed `manage_rules_button` at
`QRect(0, 0, 640, 480)`; with the fix applied, it showed a real,
sensible `QRect(506, 56, 110, 22)`. Two new tests added to
`tests/test_alerts_view.py`, both deliberately constructing the view
WITHOUT ever calling `show()`/`resize()` (matching the exact
"constructed but not yet parented/shown" state real `MainWindow`
construction leaves it in): `test_manage_rules_button_is_actually_laid_out_without_ever_being_shown`
(fails without the fix -- confirmed by reverting `alerts_view.py` and
re-running it, which reproduces the `640x480` default) and
`test_active_row_buttons_are_actually_laid_out_without_ever_being_shown`.

**Full suite:** 712 tests total, up from 710 in v4.9.65 (2 new).
Version bumped to 4.9.66 in `logscan_desktop_app/__init__.py`.

### Test steps

1. Run `python -m pytest tests/test_alerts_view.py -v` -- confirm all 23
   tests pass, including the 2 new layout-regression tests.
2. Run `python -m pytest tests/ -q` (with `QT_QPA_PLATFORM=offscreen` set)
   -- confirm all 712 tests pass, no regressions.
3. Manually: launch the app fresh (don't resize the window at all) and
   navigate straight to Alert Center. Confirm every active alert row
   shows both an "Acknowledge" and a "Resolve" button, and the header
   shows a "Manage Rules…" button -- all without needing to resize the
   window first.
4. Manually: click "Manage Rules…" -- confirm the rules dialog opens.
5. Manually: click "Acknowledge" on a Triggered alert -- confirm it
   moves to Acknowledged (its Acknowledge button disappears, Resolve
   stays), then click "Resolve" -- confirm it moves to the History tab.

## v4.9.67 -- Ingest speed: WAL never checkpointed during streaming, so it grew to 1.4GB+ over a multi-hour import (2026-08-24)

Gal, with a real `logscan.log` covering one continuous ~3-hour streamed
ingest: "we must somehow improve the ingest speed and duration." The
pasted log showed `add_records: stored 20000/20000 records` chunks
that started around 15-20s each and got steadily slower as the ingest
went on, eventually hitting repeated 30-50s stalls and one 162.180s
outlier -- and by the time a checkpoint finally ran, the WAL file had
grown to 1432.8MB. A second, more complete `logscan.log` Gal uploaded
mid-report confirmed the same pattern directly: 285 "WAL checkpoint"
log lines but 47 "checkpoint busy" retries and no other errors or
exceptions anywhere in the file -- this was a WAL-growth problem, not
a crash or a parsing problem.

**Diagnosis.** `SearchService.add_records()` only ever triggered a WAL
checkpoint when a single call inserted at least `_WAL_CHECKPOINT_THRESHOLD`
(50,000) records. That threshold made sense for a single large,
one-shot insert -- but US-40's streaming ingest path
(`ingest_pipeline._CHUNK_SIZE = 20_000`) never calls `add_records()`
with more than 20,000 records at once: `IngestWorker._run_streaming()`
opens ONE `SearchService`/connection for a file's entire import and
feeds it fixed 20,000-record chunks, one call per chunk, for as long
as the file takes to stream. Since every single call was always below
the 50,000 threshold, the checkpoint check never fired even once
during a real streamed ingest, no matter how large the file or how
long the import ran -- the WAL simply accumulated every chunk's writes
for the whole session, which is exactly the unbounded 1.4GB+ growth
Gal's log showed, and larger files necessarily take longer to grow
that WAL, which explains why the per-chunk commit times kept getting
worse the longer the ingest ran (SQLite has to search a bigger and
bigger WAL on every write). A second, independent finding while
investigating: `PRAGMA journal_mode=WAL` does NOT change SQLite's
`synchronous` pragma, which defaults to `FULL` -- every one of those
20,000-record chunk commits was also paying a full fsync, on top of
the WAL-growth problem.

**Fix.** Two changes, both in the storage layer, neither touching the
streaming/chunking logic itself:

1. `search_service.py`: `SearchService` now tracks
   `self._records_since_checkpoint`, a running total across every
   `add_records()` call made on that connection (not just the current
   call), initialized to 0 in `__init__`. The checkpoint check now
   compares this running total against `_WAL_CHECKPOINT_THRESHOLD`
   and resets it to 0 whenever a checkpoint runs. For a real streamed
   file this means a checkpoint now runs roughly every 3rd chunk
   (~60,000 records) -- keeping the WAL bounded for the whole import
   instead of only ever checkpointing once, at the very end. A
   single large one-shot `add_records()` call (non-streaming callers)
   is unaffected: the counter starts at 0, so it still checkpoints on
   the very first call exactly as before.
2. `_vendored_storage/schema.py`: added `PRAGMA synchronous=NORMAL`
   immediately after `PRAGMA journal_mode=WAL` in `connect()`, applied
   uniformly to every connection (search, store, alerts, detection).
   This is SQLite's own officially-recommended pairing for WAL mode:
   WAL mode alone already guarantees the database file can't be
   corrupted by an application crash, because a committed transaction
   is safely durable in the WAL either way -- `NORMAL` only gives up
   an fsync on every individual commit (syncing instead at
   checkpoints), narrowing the remaining risk to a true OS-level power
   loss in the instant between a commit and the next checkpoint. That
   is not a failure mode this project's users have ever actually hit
   (every "data at risk" bug report so far has been a "database is
   locked" contention issue, never a corruption report).

**Test evidence.** New test
`test_repeated_small_streaming_chunks_eventually_trigger_a_wal_checkpoint`
added to `tests/test_search_service.py`: feeds three separate
20,000-record chunks into the same `SearchService` (mirroring real
streaming), traces every SQL statement executed, and asserts no
checkpoint runs after chunk 1 or chunk 2 but one does run after chunk
3 (crossing the 60,000-record cumulative total), then confirms the
running total resets afterward (a small follow-up insert triggers no
further checkpoint). Verified this test genuinely catches the old bug:
temporarily reverted just the cumulative-tracking hunk back to the old
per-call-only check (via a scripted, targeted string replace on a
backup copy, not `git stash`, to avoid disturbing anything else) and
confirmed the new test fails against that old logic, then restored the
fix and verified the restore was byte-identical via `diff`. All 3
existing `test_search_service.py` checkpoint tests
(`test_large_insert_triggers_a_wal_checkpoint`,
`test_small_insert_does_not_trigger_a_wal_checkpoint`,
`test_wal_checkpoint_failure_does_not_fail_add_records`) still pass
unchanged, since they all exercise single large one-shot calls.

**Real-scale load test.** Also ran the existing US-18 load-test harness
(`run_load_test.py`, which drives the exact production
`ingest_file(..., on_chunk=..., chunk_size=20_000)` -> `add_records()`
code path, not a synthetic shortcut) against a freshly generated
150MB / 1,366,274-record synthetic log file, sampling the live WAL
file's size every 15-20 seconds throughout the run:

- **Throughput:** 1,366,274 records stored in 280.0s -- 4,880
  records/sec.
- **WAL size over the run:** fluctuated between roughly 2.9MB and
  86MB throughout (sampled: 76.5 -> 70.5 -> 56.0 -> 73.3 -> 80.0 -> 2.9
  -> 86.0 -> 43.4 MB) -- rising and then dropping back down repeatedly,
  which is the checkpoint fix visibly doing its job. In Gal's original,
  unfixed report the WAL grew straight to 1432.8MB with no relief for
  over 3 hours; here it never got past ~86MB at any point across the
  whole 150MB import.
- **Per-chunk commit times:** median 2.861s, slowest 7.376s -- no
  escalating pattern and no outliers anywhere near the 30-162s stalls
  in Gal's original report.
- Search and detection against the resulting 1,366,274-record,
  938.4MB database stayed fast throughout (e.g. an unfiltered Explorer
  search in 0.036s, a severity filter in 1.8s, detection's cached path
  49x faster than its first real fetch) -- confirming the fix doesn't
  trade ingest speed for query speed.

**Honest caveat, as always with this project's load tests:** this
sandbox's disk and CPU are almost certainly faster than Gal's real
Windows machine, so these are directional numbers showing the fix
works as designed (WAL bounded, no escalating stalls), not a promise
of exactly "4,880 records/sec" or "280 seconds" on Gal's own hardware.
The fix should meaningfully help regardless of the exact numbers,
because it addresses the actual mechanism (unbounded WAL growth) that
was causing the escalation Gal saw, not just a constant-factor speedup.

**Full suite:** 713 tests total, up from 712 in v4.9.66 (1 new).
Version bumped to 4.9.67 in `logscan_desktop_app/__init__.py`.

### Test steps

1. Run `python -m pytest tests/test_search_service.py -v` -- confirm
   all tests pass, including the new
   `test_repeated_small_streaming_chunks_eventually_trigger_a_wal_checkpoint`.
2. Run `python -m pytest tests/ -q` (with `QT_QPA_PLATFORM=offscreen`
   set) -- confirm all 713 tests pass, no regressions.
3. Manually: import a large log file (ideally 100MB+, or several
   smaller files back to back) and watch the `.db-wal` file next to
   your database file in a file explorer or with `dir`/`ls` while the
   import runs. Confirm it grows for a while and then visibly shrinks
   back down partway through the import, instead of growing
   continuously for the entire import.
4. Manually: time a large import end-to-end (note the start/finish
   timestamps in the app or in `logscan.log`) and compare against a
   previous import of a similarly-sized file on the same machine, if
   you have one to compare against. Confirm per-chunk log lines
   (`add_records: stored 20000/20000 records in X.XXXs`) stay roughly
   flat/consistent through the whole import rather than climbing.
5. Manually: after the import finishes, confirm the app is still fully
   responsive (Log Explorer, Issues, Alert Center all still open and
   search normally) -- confirming the `synchronous=NORMAL` change
   hasn't introduced any new lag or lock contention.

## v4.9.68 -- Ingest speed part 2: wasted per-line file reads, WAL-checkpoint contention on every search, and a full-table-scan search bug -- all found live against Gal's real 2.72GB conn.log import (2026-08-24)

Gal, after v4.9.67 shipped: "still looking slow", then "you can continue
with your research and fix. Take your time and do thorough work and
research. Challenge your assumptions and recheck your chosen solution." He
kept a real, live ~2.72GB Zeek `conn.log` import running the entire time
and fed me a continuous stream of real `logscan.log` excerpts throughout --
every fix below is root-caused directly against that live evidence, not
guessed, and every one was independently benchmarked before being shipped.

This release fixes three separate, real bottlenecks discovered while
investigating why ingest (and Log Explorer search) was still slow even
after v4.9.67's WAL-checkpoint fix:

**1. Wasted per-line `f.tell()` calls while reading the file.** Gal's log
showed each 20,000-record chunk's `add_records()` DB insert taking only
~15% of the wall-clock gap between consecutive "stored 20000/20000" log
lines -- the other ~85% happens in the reading/parsing stage, before
`add_records()` is ever called. Root cause, in
`watcher.py`'s `_readlines_available()`: `pos = f.tell()` was called before
EVERY single `readline()`, but `pos` is only ever used by the one
`f.seek(pos)` line below it -- which is unreachable whenever
`flush_partial_line=True`. `ingest_once()` (used by every "Add Logs"
import, including US-40's one-shot streaming path) always passes
`flush_partial_line=True`, so for that entire code path every tell() call
was computed and silently discarded, never used. `TextIOWrapper.tell()`
has to reconstruct decoder state rather than return a cached counter -- a
direct benchmark (200,000 plain lines) showed the tell()-every-line
pattern running ~8x slower than a plain readline() loop with no tell() at
all (0.729s vs 0.089s in-sandbox), and `_drain()` calls `state.handle.tell()`
a SECOND time per line on top of this (for byte_offset), so real streamed
ingests were paying this cost twice over. Fixed by skipping the
now-provably-dead call whenever `flush_partial_line=True`; live
tailing/`poll()` (which genuinely needs `pos` for the real seek-back) is
completely unchanged.

**2. WAL-checkpoint contention on every single search/context_lines/etc.
call.** Gal's log showed repeated "WAL checkpoint busy on attempt N/10 --
retrying" storms landing exactly when a search or context_lines lookup ran
concurrently with the ongoing ingest. Root cause: `search_worker.py`,
`context_lines_worker.py`, `distinct_sources_worker.py`, and
`ranked_issues_worker.py` each open a brand-new `SearchService` (hence a
brand-new SQLite connection) for every single UI-triggered read, and
`schema.connect()` has, since v4.9.4, proactively checkpointed the WAL on
every new connection whenever it's already over 10MB on disk --a real,
correct safety net for the ORIGINAL v4.9.4 scenario (a WAL left bloated
from a PRIOR session, caught at the next app launch). During an ACTIVE
ingest, though, the WAL sits in the 20-90MB range essentially continuously
(v4.9.67's own fix keeps it bounded there, not at 0), so nearly every
read-only worker connection was ALSO re-running this checkpoint --
checking something that isn't its job (add_records()'s own post-insert
checkpoint already keeps the WAL bounded during an active ingest) and
occasionally landing at the exact same moment as that checkpoint, forcing
both to retry against each other. Confirmed directly against Gal's own
logscan.log: every "connect: startup" checkpoint in the calm windows
returned `checkpointed 0/0 pages` (free -- SQLite's own default
auto-checkpoint had already done the real work), while the only expensive
ones (several retries, over a second of wall-clock) coincided exactly with
add_records()'s own concurrent checkpoint. Fixed with a new
`check_wal_bloat` parameter threaded through `SearchService` -> `LogStore`
-> `schema.connect()` (default `True`, unchanged everywhere else): the four
pure-read, opened-and-closed-every-UI-action workers above now pass
`check_wal_bloat=False`. The app's real startup connection
(`MainWindow`'s own `SearchService`) and the long-lived ingest connections
(`ingest_worker.py`, `store_worker.py`) are deliberately left unchanged
(`True`) -- those are exactly the cases v4.9.4 was designed for.

**3. Log Explorer's own default search doing a full table scan on every
call.** The biggest single find. Gal's default-view query,
`severity:n/a or severity:unknown`, logged `search: 603/617 matches in
13.914s` and full render cycles of 25.696s/28.206s/30.270s as his real
database grew past a million rows -- and crucially, a LATER search that
matched far fewer rows (`2000/2215 matches`) still took 23.107s, ruling out
"broad match count" as the driver and pointing at total table size
instead. Investigated directly with `EXPLAIN QUERY PLAN` against a
synthetic 1.5M-row database shaped like Gal's real one (conn.log rows
correctly recognized as `zeek_conn_data_row`, all severity=UNKNOWN, same
as his live data): the existing `COUNT(*) OVER()` query (v4.9.3) showed
`SCAN lr` -- a full table scan, because `severity:N/A` compiles to
`EXISTS(SELECT 1 FROM json_each(lr.tags) WHERE ... = 'reference_file')`,
which isn't index-eligible, so ORing it with the indexed `severity =
'UNKNOWN'` check defeats SQLite's ability to use
`idx_log_records_severity` at all -- PLUS `USE TEMP B-TREE FOR ORDER BY`,
since a window function forces SQLite to fully materialize and sort the
ENTIRE matched set before `ORDER BY`/`LIMIT` can trim it down. Measured at
7.141s against the synthetic 1.5M-row table (1.35M matching). Fixed by
splitting any query whose AST contains NO free-text (`Text`) node -- i.e.
every clause is a plain Field/FieldIn column comparison, exactly
`severity`/`source`/`format`/`logger`/`since`/`until` combinations, no FTS
-- into two independent queries: a cheap `SELECT COUNT(*)` plus a plain
`SELECT * ... ORDER BY ... LIMIT` with no window function. Verified this
doesn't just look faster but is *structurally* different even against the
exact real `severity:N/A OR severity:unknown` clause (still `SCAN lr` for
COUNT(*), since the OR still isn't index-eligible -- but COUNT(*) alone,
with no sort/window-function, is cheap even under a full scan: 0.592s) --
and the plain `SELECT...LIMIT` query lets SQLite walk
`idx_log_records_ingested_at` in the required DESC order and stop as soon
as it collects `limit` matching rows, rather than needing to enumerate the
whole matched set first: 0.009s. **Total: 0.601s, vs. 7.141s for the same
exact query -- a ~12x speedup, with an identical `true_total` in every case
tested.** This can't safely apply to every search, though: a query WITH
free text (`Text` node anywhere in the AST) still uses the original
`COUNT(*) OVER()` single-query path, unchanged -- splitting it would
reintroduce the exact double-FTS5-MATCH-evaluation cost v4.9.3 was written
to eliminate.

**Test evidence.** New tests: `tests/test_watcher_tell_perf.py` (3 tests,
confirming zero tell() calls with `flush_partial_line=True` and unchanged
behavior with `False`), `tests/test_check_wal_bloat_threading.py` (4
tests, confirming the new parameter threads correctly end-to-end and that
all four intended worker call sites actually pass `check_wal_bloat=False`),
2 new tests in `tests/test_startup_wal_checkpoint.py` (the
`check_wal_bloat=False`/`True` pair against a real bloated WAL), and 6 new
tests in `tests/test_search_service.py` (confirming the cheap two-query
path is used for Field-only queries and NOT for free-text/mixed queries,
an `_ast_contains_text()` unit test across nesting depths, and an
end-to-end reproduction of Gal's exact `severity:n/a or severity:unknown`
query against a realistic record mix, matching totals exactly).

**Full suite: 727 tests total, up from 713 in v4.9.67 (14 new).** Version
bumped to 4.9.68 in `logscan_desktop_app/__init__.py`.

### Test steps

1. Run `python -m pytest tests/test_watcher_tell_perf.py tests/test_check_wal_bloat_threading.py tests/test_startup_wal_checkpoint.py tests/test_search_service.py -v` -- confirm all pass, including every new test named above.
2. Run `python -m pytest tests/ -q` (with `QT_QPA_PLATFORM=offscreen` set)
   -- confirm all 727 tests pass, no regressions.
3. Manually: import a large log file while actively using the app (search,
   navigate between views, click alerts) the whole time it's importing --
   confirm chunk-to-chunk `add_records: stored 20000/20000` timings stay
   roughly flat rather than climbing, and confirm the `.db-wal` file next
   to your database keeps cycling (grows, then visibly shrinks) rather
   than growing continuously.
4. Manually: with a large database already imported (a million+ rows
   ideally), open Log Explorer with no filters selected (or search
   `severity:n/a or severity:unknown` if that's still relevant to your
   data) -- confirm the search returns in well under a second, not
   10-30+ seconds.
5. Manually: run a free-text search (any plain word, e.g. a word you know
   appears in your logs) against the same large database -- confirm it
   still returns correct, complete results (this path is intentionally
   unchanged from v4.9.3, just re-verified here).

## v4.9.69 -- Ingest speed part 3: Zeek/HPC timestamps paid an 11-strptime-failure tax on every line, proven live via py-spy against Gal's actual running process (2026-08-24)

Gal, after v4.9.68 shipped: confirmed real improvements from his own logs
(search cycle 7.5s -> 0.217s, `context_lines` 8.235s -> 0.005s in direct
comparisons), but then reported the SAME search operation oscillating
between very fast (0.194s-0.276s) and slow (3.9s-4.5s) for identical code
and similar match counts -- ruling out a remaining query-plan problem
(that was already fixed in v4.9.68) and pointing at something deeper. He
then explicitly offered: "you can profile my env. just tell me which tool
you need or take control." Given `py-spy` (a sampling profiler that
attaches to an already-running process, no restart needed), I asked him to
run `py-spy dump --pid <PID>` a few times while using the app and paste
the output back -- he did, three times, and the dumps are the direct
evidence this fix is built on.

**Root cause.** Two of Gal's three `py-spy` dumps, taken minutes apart,
both caught the ingest thread `(active+gil)` -- meaning it was the thread
actually holding Python's Global Interpreter Lock at that exact instant,
which is what blocks every other thread (including the search/UI threads)
from running any Python bytecode of their own -- deep inside the same
call stack both times:
```
_strptime_datetime_datetime (_strptime.py:815)
_parse_timestamp (normalizer.py:136)
normalize (normalizer.py:475)
```
`_parse_timestamp()` (`normalizer.py`) tries 11 named `strptime()` formats
in sequence, each wrapped in its own `try/except ValueError`, before
falling back to two regex-based epoch parsers at the very bottom of the
function for formats with no separator characters at all (a bare Unix
epoch, or an epoch with a fractional-seconds suffix). Zeek's
`zeek_conn_data_row` format -- the format Gal's entire live 2.72GB
`conn.log` import is made of -- uses exactly that epoch-with-fraction
shape (e.g. `"1445499126.906705"`), and `hpc_cluster_numbered_event` uses
the bare-epoch shape. Neither shape could ever match any of the 11 named
formats (every one of them requires at least one `-`, `/`, `:`, `T`,
comma, or space -- see the reasoning documented directly in
`_parse_timestamp()`'s own comment), so for EVERY line of Zeek or HPC
data, all 11 `strptime()` calls were guaranteed to fail, raising and
catching a `ValueError` each time, before the correct epoch fallback path
ever ran.

Benchmarked directly (`/tmp/bench_ts.py`, 200,000 calls on a real
`conn.log` timestamp, `"1445499126.906705"`): the old fail-all-11-first
order took **27.590s**; checking the epoch shapes first took **0.285s** --
**a ~97x reduction in CPU time per timestamp.** That CPU time was spent
holding the GIL doing exception-driven control flow -- exactly the
mechanism that starves the search/UI threads of GIL time during an active
ingest, and a direct, concrete explanation for the "same search, sometimes
0.2s sometimes 4.5s" oscillation Gal reported. It also explains why the
effect looked as bad as it did: Gal's build runs under his IDE's debugger
(`debugpy`, visible in the running process's own command line in his
`py-spy` output), and `debugpy`'s exception-monitoring hooks
(`_pydevd_sys_monitoring.py`, visible in his second dump's stack) add
their own per-raised-exception overhead on top of each of the 11 failed
`strptime()` calls -- a cost that wouldn't exist at all running outside a
debugger, but does exist for every debug run.

**Fix.** Reordered `_parse_timestamp()` (`normalizer.py`) to check the
bare-epoch and epoch-with-fraction shapes FIRST, via cheap `str.isdigit()`
and a single regex match, before the 11-format `strptime()` loop --
instead of checking them last, after already failing all 11 strptime
attempts. This is a pure reordering, not a behavior change: since none of
the 11 named formats can ever match a pure-digit-plus-one-dot string
anyway, checking the epoch shapes first changes nothing about which
format wins for any input, only how fast the common case (Zeek/HPC data)
gets there. Verified with an explicit correctness-parity check across
all 11 named formats, both epoch shapes, and empty/`None`/garbage input:
0 mismatches between the old ordering and the new one.

**Test evidence.** New file `tests/test_parse_timestamp_epoch_fastpath.py`
(21 tests): a parametrized correctness-parity sweep across every
timestamp shape this module has ever supported (11 named formats + bare
epoch + epoch-with-fraction + the NCSA timezone-offset format + empty/
`None`/garbage), plus two tests that monkeypatch `datetime.strptime()` to
raise if called at all and confirm the Zeek and HPC epoch shapes never
reach it, plus one sanity-check test confirming a normal named-format
timestamp still does call `strptime()` as before (proving the "never
calls strptime" tests aren't vacuously passing).

**Full suite: 748 tests total, up from 727 in v4.9.68 (21 new).** Version
bumped to 4.9.69 in `logscan_desktop_app/__init__.py`.

### Test steps

1. Run `python -m pytest tests/test_parse_timestamp_epoch_fastpath.py -v`
   -- confirm all 21 pass, including the two "never calls strptime" tests
   and their sanity-check counterpart.
2. Run `python -m pytest tests/ -q` (with `QT_QPA_PLATFORM=offscreen` set)
   -- confirm all 748 tests pass, no regressions.
3. Manually: import a large Zeek `conn.log` (or any file whose timestamps
   are Unix epoch, with or without a fractional-seconds suffix) while
   actively using the app -- confirm the imported records' timestamps
   still display correctly (this is a reordering, not a new parsing
   rule -- every epoch timestamp should look exactly as it did before).
4. Manually: import a large Zeek `conn.log` while running a search
   repeatedly against the growing database -- confirm the same search no
   longer oscillates between very fast and multi-second results for
   unchanged data; if `py-spy` is available, `py-spy dump --pid <PID>`
   taken mid-import should no longer show the ingest thread
   `(active+gil)` inside `_parse_timestamp`'s `strptime` loop.
5. Manually: import a file using one of the 11 named non-epoch timestamp
   formats (e.g. a plain ISO-style log) -- confirm timestamps still parse
   correctly, unchanged from before this fix.

## v4.9.70 -- Ingest speed part 4: the same WAL-checkpoint contention v4.9.68 fixed for 4 workers was still happening for 4 more, caught live while investigating a fresh py-spy dump (2026-08-24)

While confirming v4.9.69's fix with Gal (who kept sending fresh `py-spy`
dumps and log excerpts as his 2.72GB Zeek `conn.log` import continued), he
reported "still slow storing" alongside a log excerpt with `add_records`
chunk times creeping back up (7-16s) after a clean post-v4.9.69 window
(4-5.5s). Investigating this led to a direct hit in the SAME excerpt:

```
16:25:03  connect: startup WAL checkpoint starting (WAL was 69.2MB)
16:25:06  add_records: post-insert: WAL checkpoint busy on attempt 1/10 -- retrying
16:25:06  add_records: post-insert: WAL checkpoint busy on attempt 2/10 -- retrying
16:25:07  add_records: post-insert: WAL checkpoint busy on attempt 3/10 -- retrying
16:25:07  add_records: post-insert: WAL checkpoint busy on attempt 4/10 -- retrying
16:25:08  add_records: post-insert: WAL checkpoint busy on attempt 5/10 -- retrying
16:25:08  add_records: post-insert: WAL checkpoint busy on attempt 6/10 -- retrying
16:25:09  connect: startup: WAL checkpoint succeeded on attempt 1/10 (checkpointed 0/0 pages)
16:25:09  AlertActionWorker: acknowledge(1) completed (background thread)
16:25:09  add_records: post-insert: WAL checkpoint succeeded on attempt 7/10 (checkpointed 0/0 pages)
16:25:09  add_records: WAL checkpoint after large insert finished in 3.051s
```

The exact same mechanism v4.9.68 already diagnosed and fixed (see that
section above) -- a "connect: startup WAL checkpoint" line from one
connection landing at the same moment as `add_records()`'s own post-insert
checkpoint, forcing both to retry against each other -- but this time from
`AlertActionWorker` (the background thread behind Alert Center's
Acknowledge/Resolve buttons), not one of the four workers v4.9.68 already
covered. That checkpoint normally takes 0.003-0.024s; here it took
**3.051s**, directly caused by this collision.

**Root cause: v4.9.68's sweep of "ephemeral, opened-and-closed-every-UI-
action" `SearchService` callers wasn't complete.** A full audit of every
`SearchService(...)` call site in the codebase found three more with the
identical shape, none touched by v4.9.68:
- `alert_action_worker.py`: `AlertActionWorker.run()` (Acknowledge/Resolve
  clicks) -- the one with direct log evidence above.
- `alert_action_worker.py`: `AlertRuleActionWorker.run()` (add/update/
  delete alert rule) -- same file, same class of action, same shape.
- `dashboard_rebuild_worker.py`: `DashboardRebuildWorker.run()` (opens a
  fresh connection every time Overview Dashboard is shown/refreshed).
- `alerts_evaluate_worker.py`: `AlertsEvaluateWorker.run()` (opens a fresh
  connection every time Alert Center is shown/refreshed).

One additional `SearchService(...)` call site, `startup_detection_worker.py`,
was checked and deliberately left unchanged: `StartupDetectionWorker` runs
exactly ONCE per app launch (`MainWindow._finish_lazy_construction()`), not
repeatedly per UI action -- precisely the "catch a WAL left bloated from a
prior session at the next real startup read" scenario `check_wal_bloat`'s
default (`True`) exists for. A new test
(`test_startup_detection_worker_still_defaults_to_check_wal_bloat_true`)
guards against "fixing" this one by pattern-matching the others without
checking whether it's actually ephemeral-per-action.

**Fix.** Same `check_wal_bloat=False` parameter v4.9.68 introduced, now
also passed at all four newly-found call sites.

**Test evidence.** 5 new tests added to `tests/test_check_wal_bloat_threading.py`:
one source-level guard per newly-fixed call site (4 tests, matching the
existing "the four read-only workers" test's own pattern), plus the
`startup_detection_worker` negative-case guard described above.

**Full suite: 753 tests total, up from 748 in v4.9.69 (5 new).** Version
bumped to 4.9.70 in `logscan_desktop_app/__init__.py`.

A separate observation from this same investigation, NOT a bug: some of
the still-elevated `add_records` chunk times (7-12s) and `search:` times
(2-4s) in Gal's most recent logs are very likely explained by the database
simply having grown much larger since v4.9.68's fix was benchmarked (match
counts in his log grew from ~550 to ~1,680 in this window) -- the
`severity:N/A OR severity:unknown` query's `COUNT(*)` still requires a full
table scan (the non-indexable `json_each(tags)` branch, documented in
v4.9.68 above, is unchanged), so its cost genuinely grows with total table
size even though v4.9.68 made it far cheaper than the old
`COUNT(*) OVER()` approach at any given size. This is a scaling
characteristic to keep watching as the import continues, not something
this release claims to have fixed.

### Test steps

1. Run `python -m pytest tests/test_check_wal_bloat_threading.py -v` --
   confirm all 9 tests pass, including the 5 new ones (4 confirming
   `check_wal_bloat=False` at each newly-fixed call site, 1 confirming
   `startup_detection_worker.py` deliberately still defaults to `True`).
2. Run `python -m pytest tests/ -q` (with `QT_QPA_PLATFORM=offscreen` set)
   -- confirm all 753 tests pass, no regressions.
3. Manually: with a large import actively running, click Acknowledge or
   Resolve on an alert in Alert Center -- confirm it completes quickly and
   `add_records`'s own concurrent WAL checkpoint (visible in the log) does
   NOT show a "busy -- retrying" storm at the same moment.
4. Manually: with a large import actively running, navigate to Overview
   Dashboard and Alert Center a few times in a row -- confirm this doesn't
   produce "connect: startup WAL checkpoint" log lines landing at the same
   moment as an `add_records` post-insert checkpoint.
5. Manually: add/edit/delete an alert rule while a large import is
   running -- confirm no lock-contention error, no UI freeze, no WAL
   checkpoint collision in the log.

## v4.9.131 -- US-84 part 3: bounded-staleness detection cache (2026-09-03)

**Report.** Right after v4.9.130 shipped, Gal ran an unusually heavy stress session: a fresh, empty database, 13 large log files queued back to back, 600K+ records stored in ~10 minutes. He then sent a fresh `logscan.log` plus a real `py-spy dump --pid` and said **"its back..."** alongside a screenshot of Alert Center showing 134 alerts (one triggered 4,312 times) and climbing Issue/Dashboard counts.

**Investigation.** The evidence ruled out a reentrancy regression: his own log showed the app had already restarted and picked up v4.9.130 at 21:26:45, and across the whole 10-minute session only 10 Dashboard rebuilds ever ran for 60 `add_records` chunks and 13 file completions -- always one at a time, never stacked (confirmed further by the py-spy dump showing no nested/stuck frames). What WAS back: Dashboard rebuild times climbing to 14-25s, and -- new information -- `AlertsEvaluateWorker.evaluate()` itself taking up to **52.9s in a single call**, worse than a Dashboard rebuild. Root-caused directly from `detection_service.py`'s own existing code comments plus two synthetic benchmarks (not guessed):

- `bench_detection_query_scale.py` (new): confirms `records_for_detection()`'s own SQL query is NOT the problem -- it plateaus around ~5s once `DETECTION_MAX_RECORDS`=200,000 is hit, regardless of how large the total table grows past that (tested to 1.45M rows). Rules out a hidden index/query-plan scaling bug.
- The real cost is redundant repetition: `DashboardRebuildWorker`/`AlertsEvaluateWorker`/`RankedIssuesWorker` each construct their own throwaway `DetectionService` per run, and the existing cross-thread cache (v4.8/US-50) only reused a result on an EXACT row-count match. During a genuinely continuous, back-to-back import, the row count moves by thousands of rows every few seconds -- by the time one worker's own detection pass finished (5-25s+), the count had already moved on, so the next call (a different worker, or even the SAME `AlertsEvaluateWorker`'s own `clustered_issues()` immediately followed by `active_alerts()`) missed the cache and re-paid the full `records_for_detection()` + `cluster_records()` + `rank_issues()`/`detect_spikes()` cost for what is, in substance, the same underlying data.

**Fix.** The shared cross-thread cache (`detection_service.py`) now tolerates a BOUNDED amount of staleness instead of requiring an exact count match: reuse is allowed when the cached result is within `DETECTION_CACHE_COUNT_TOLERANCE` = 2,000 rows (1% of `DETECTION_MAX_RECORDS`) AND within `DETECTION_CACHE_MAX_AGE_SECONDS` = 3.0s of the live count/time. This is deliberately a bounded-staleness CACHING change, not a change to when or how often a rebuild/evaluate() is triggered -- the same distinction the original v4.8 cache comment already drew, and the reason the EARLIER signal-debouncing attempt's stale-data-and-crash regression doesn't apply here: every real call still runs and still returns a real, recent answer, just possibly a few thousand rows and a couple of seconds behind the absolute latest insert -- already within the noise of `DETECTION_MAX_RECORDS`' own truncation. Each DetectionService instance's own opportunistic short-circuit stays an EXACT match on purpose (every `:memory:` test in this codebase relies on it, and there's no shared-cache path for `:memory:` at all) -- the tolerance lives entirely in the shared cross-thread cache check, which still covers the same-instance-two-calls-with-a-concurrent-insert-in-between case too, since that instance's own first fetch already wrote itself into the shared cache.

**Benchmark.** New `bench_detection_cache_tolerance_fix.py`: three simulated worker threads (Dashboard/Issues/Alerts, each its own `DetectionService`) repeatedly calling `ranked_issues()`+`active_alerts()` against a real db_path while a fourth thread inserts ~2,000 rows/sec for 6 seconds -- **46 real `records_for_detection()` fetches with the old exact-match cache vs. 10 with the new bounded-staleness cache, a 78% reduction** in redundant full detection passes under sustained import pressure.

**Tests.** `tests/test_detection_service.py`: 4 new tests (small drift within tolerance reuses the cache; drift beyond tolerance still forces a refetch; the cache still expires after `DETECTION_CACHE_MAX_AGE_SECONDS` even with zero count drift; the same-instance two-calls-in-one-cycle case reuses the shared cache too). Four pre-existing tests across `test_detection_service.py`, `test_alert_service.py`, `test_live_rebuild_workers.py`, and `test_startup_detection_worker.py` -- each written around a single-record count change against a real db_path -- now explicitly zero out `DETECTION_CACHE_COUNT_TOLERANCE` via monkeypatch so they keep exercising their original, still-real "any genuine change is picked up" guarantee without needing thousands of records to exceed a nonzero tolerance. Full suite: 1289 passed (one pre-existing, already-disclosed GC-timing-race flake in `test_explorer_filters.py`, first documented in v4.9.14, confirmed unrelated -- reran clean).

**Still open, not addressed by this fix either:** `ranked_issues()`/`active_alerts()`'s own per-call clustering/ranking/spike-detection cost over up to 200,000 records is unchanged -- this fix only reduces how OFTEN that cost gets paid during a burst, not its size per call. If Dashboard/Alert rebuilds still feel slow after this under normal (non-stress-test) usage, that per-call cost itself is the next thing to look at.

**Test steps:**
1. `QT_QPA_PLATFORM=offscreen python -m pytest tests/test_detection_service.py -v` -- all 20 tests pass (16 pre-existing + 4 new).
2. `QT_QPA_PLATFORM=offscreen python -m pytest tests/test_alert_service.py tests/test_live_rebuild_workers.py tests/test_startup_detection_worker.py -v` -- all pass, including the four updated tests.
3. `python3 bench_detection_query_scale.py` -- confirms `records_for_detection()` plateaus once `DETECTION_MAX_RECORDS` is hit rather than growing with total table size.
4. `python3 bench_detection_cache_tolerance_fix.py` -- confirms the real, measured reduction in redundant fetches (78% in this run) under simulated sustained-import pressure.
5. `QT_QPA_PLATFORM=offscreen python -m pytest tests/ -q` -- full suite green (1289 passed; the one pre-existing GC-timing flake noted above is a known, timing-dependent, unrelated issue -- confirm by rerunning just that one test file, which is not always reproducible in isolation either).
6. Manually: repeat Gal's own stress scenario (queue several large files back to back) and watch `logscan.log` -- `DashboardRebuildWorker`/`AlertsEvaluateWorker`/`RankedIssuesWorker`'s own "computed ... in %.3fs" lines should show noticeably fewer of them landing back-to-back within a couple of seconds of each other compared to before this fix, and `AlertsEvaluateWorker: computed evaluate()` should no longer regularly hit the 20-50s+ range seen in the report that prompted this fix.

## v4.9.130 -- US-84 part 2: reentrant Dashboard/Issues/Explorer rebuild fix (2026-09-03)

**Report.** v4.9.129 fixed `top_sources()`'s O(N) scaling, but the same evidence trail (see v4.9.129 below) had already turned up a bigger, separate issue: two more py-spy dumps taken right after showed the main thread THREE, then FIVE, `_rebuild`-family stack frames deep -- `DashboardView._rebuild()` calling into `ExplorerView`'s and `IssuesView`'s own `_rebuild()`s, which in the worst dump looped back into a second `DashboardView._rebuild()` again -- plus two independent `DashboardRebuildWorker` background threads running at once. Gal confirmed: "Investigate and design a fix now."

**Root cause.** `DashboardView._rebuild()`, `IssuesView._rebuild()`, and `ExplorerView._rebuild_sources()` each used to block on their background worker (`DashboardRebuildWorker` / `RankedIssuesWorker` / `DistinctSourcesWorker`) via a nested `QEventLoop` (`loop.exec()`). A nested event loop keeps pumping Qt's queued signals while the outer call hasn't returned yet -- so if a second file finished importing (`IngestedStore.resultsChanged`) while the first rebuild's `QEventLoop` was still spinning, that signal got delivered and handled immediately, **reentering `_rebuild()` from inside itself** and starting a second, nested worker instead of waiting behind the first. Under back-to-back imports this stacks without limit -- worse the faster files finish. This is exactly the same class of bug `AlertsView._rebuild()` (v4.9.37/v4.9.116) and `ExplorerView._run_search()` (v4.9.116) were already fixed for; those two conversions were the direct template for this fix. The existing `IngestedStore._THROTTLE_SECONDS = 0.3` throttle does not prevent this -- it only limits how often the signal FIRES in wall-clock time, and a single rebuild can take tens to hundreds of seconds, far longer than the 0.3s window.

**Fix.** Converted all three call sites to the same async, non-blocking, guard-flag pattern already proven in this codebase: `_rebuild()` (or `_rebuild_sources()`) now only decides whether to start a rebuild and returns immediately -- no nested event loop, so there is no stack frame left to reenter. A `self._rebuilding` (or `self._sources_rebuilding`) flag is set while a worker is in flight; a reentrant call while it's set just records `self._rebuild_pending = True` and returns without starting anything. The worker's completion (`_finish_rebuild()`) clears the flag, renders the result, and -- if a rebuild was requested while busy -- immediately starts exactly one fresh rebuild to catch up (never more than one queued, no matter how many `resultsChanged` signals arrived in between). Workers are fire-and-forget (`worker.finished.connect(worker.deleteLater)`); the existing `:memory:` synchronous bypass (used by all tests) is preserved unchanged, so this only changes real-database (production) behavior. `ExplorerView._rebuild_sources()` needed one extra wrinkle: unlike Dashboard/Issues, it must trigger `_run_search()` itself once the fresh source list arrives, since Explorer's search depends on that list -- the old code called `_run_search()` unconditionally right after `_rebuild_sources()` returned, which is no longer correct now that the source fetch is async.

**Tests.** New `tests/test_view_rebuild_reentrancy.py` (12 tests, 4 per view): a reentrant call while a rebuild is in flight is queued, not started immediately; `_finish_rebuild()` starts exactly one fresh rebuild when one was queued; `_finish_rebuild()` does nothing extra when nothing was queued; and one deterministic integration test per view that patches the worker's `.start()` to fire a second `resultsChanged` mid-flight (via `QTimer.singleShot(0, ...)`) and confirms only ONE worker is ever started, not two. Also fixed two existing tests this conversion exposed: `test_explorer_filters.py`'s `_wait_for_search()` helper now waits on the sources-rebuild flags too (previously it could read "not searching yet" as "done"), and `test_startup_detection_worker.py` added a wait for the now-async Issues rebuild before asserting on its results.

**Test steps:**
1. `QT_QPA_PLATFORM=offscreen python -m pytest tests/test_view_rebuild_reentrancy.py -v` -- all 12 new tests pass.
2. `QT_QPA_PLATFORM=offscreen python -m pytest tests/ -k "explorer or issues or dashboard or alerts" -q` -- all affected-view tests pass (176 passed).
3. `QT_QPA_PLATFORM=offscreen python -m pytest tests/ -q` -- full suite green, 0 regressions.
4. Manually: import several log files back-to-back in quick succession (drag-and-drop 3-4 files within a few seconds of each other), then check `logscan.log` for `_rebuild`-family lines while imports are still landing -- confirm at most one Dashboard/Issues/Explorer-sources worker is ever running at a time (no more of the nested 3-deep/5-deep stacks the earlier py-spy dumps caught).
5. Manually: same back-to-back-import scenario, watch the UI -- Dashboard/Issues/Explorer should stay responsive (no "Not Responding") throughout, and each view's final state after all imports finish should reflect ALL the imported data (not just the first or last file) since the fix always runs one more rebuild after a busy period ends.

## v4.9.129 -- US-84: `source_counts` fix for `top_sources()` Dashboard slowness (2026-09-03)

**Report.** After v4.9.128 (US-83) was confirmed working, Gal sent a routine-monitoring py-spy dump (no complaint attached) catching the main thread idle inside `_fetch_live_bundle()` and a background `DashboardRebuildWorker` thread idle inside `top_sources()`. That pattern looked, at first, like the already-correct v4.9.21 nested-`QEventLoop` design working as intended -- but the accompanying `logscan.log` told a different story: `top_sources()` itself had been running 70.492s at that instant, up from 46.888s for the same call earlier the same day; the full Dashboard rebuild that cycle took 258.045s end to end.

**Root cause.** `top_sources()`'s own docstring claimed its `GROUP BY source ORDER BY COUNT(*) DESC` query "scales with the number of DISTINCT sources... not with total record count" -- never actually true: even index-served, a `GROUP BY`/`COUNT(*)` has to walk every row once, so the cost has always scaled with total record count. It only looked cheap on the small databases it was built/tested against.

**Fix.** Added `source_counts` (source, cnt) -- a small summary table kept current automatically by two triggers on `log_records` (`AFTER INSERT`/`AFTER DELETE`; no `AFTER UPDATE` needed -- `source` is never updated in place anywhere in this codebase). `top_sources()` now reads straight from it: genuinely O(distinct sources) regardless of how large `log_records` grows. The table/triggers are unconditional in `_DDL` (free, like `log_records_fts`'s own triggers); the one real cost -- backfilling counts for pre-existing rows -- is a separate, lazy, `schema_meta`-guarded one-time migration (`ensure_source_counts_backfilled()`), called from inside `top_sources()` itself, always from a background thread.

**Also found, NOT fixed here:** the same evidence trail turned up a larger, separate issue -- rapid back-to-back file imports can trigger nested/stacked Dashboard rebuilds (a py-spy dump caught the main thread three `_fetch_live_bundle`/`_rebuild` frames deep, plus two independent `DashboardRebuildWorker` threads running concurrently), and `ranked_issues()`/`active_alerts()`'s own 200,000-row detection passes account for MORE of the 258s than `top_sources()` did. See `claude/us-84-dashboard-rebuild-slowness-notes.md` for the full writeup -- reported to Gal, awaiting direction on whether to continue into it now.

**Tests.** `tests/test_source_counts.py` (new, 9 tests): trigger/backfill correctness, dedup-insert non-double-counting, retention-delete decrementing, retired-source exclusion, end-to-end `top_sources()`. All 3 pre-existing `top_sources()` tests pass unchanged. `bench_top_sources_source_counts_fix.py` (new): OLD vs. NEW query shape, 600K synthetic rows/50 sources.

**Test steps:**
1. `python -m pytest tests/test_source_counts.py -v` -- all 9 new tests pass.
2. `python -m pytest tests/test_search_service.py -k top_sources -v` -- all 3 pre-existing tests still pass unchanged.
3. `python3 bench_top_sources_source_counts_fix.py` -- confirms NEW result matches OLD exactly (same top-5 sources/counts).
4. `QT_QPA_PLATFORM=offscreen python -m pytest tests/ -q` -- full suite green, 0 regressions.
5. Manually: on a fresh/upgraded real database, open Overview Dashboard once (triggers the one-time backfill off the main thread) -- confirm the app doesn't freeze and a `ensure_source_counts_backfilled: backfilled source_counts in %.3fs` line appears once in the log, never again on subsequent launches.
6. Manually: with a large import actively running, watch `logscan.log` for `top_sources: N source(s) in %.3fs` lines -- confirm these stay in the tens-of-milliseconds range even as the database keeps growing, unlike the old 46.888s/70.492s pattern.

## v4.9.128 -- US-83: unbounded UNION-count fix, both severity UNION rewrites (2026-09-03)

**Report.** Right after v4.9.127 was deployed, Gal asked to update his machine, then uploaded three py-spy dumps plus "The search query response is very slow". Confirmed directly: "yes import is running all the time". Per this project's evidence-based discipline, I asked for a fresh `logscan.log` with a real `search: N/M matches in Xs` line before proposing any fix.

**Evidence.** Gal's log (421 lines, ~12 minutes of his real v4.9.127 session) showed his standard query (`severity:unknown or severity:n/a or severity:error or severity:fatal or "critical" or severity:warn`) taking 2.972s-55.628s repeatedly, while imports ran back-to-back with no gap. Total match count barely moved (337K -> 355K) across the whole window, ruling out "the query got more expensive" -- duration tracked concurrent import activity instead. The single cleanest data point: the SAME query, matching the SAME 344,125 rows, took 55.628s at 15:18:42 and 2.972s three seconds later at 15:18:46 -- an 18x swing, with the only difference being a concurrent WAL-checkpoint-busy retry sequence overlapping the slow run. A py-spy dump caught the exact code path live: `Thread 21020 (active)` inside `_union_severity_text_search`, at the same moment `Thread 10164 (active)` was inside `_insert_row` for a concurrent import.

**Investigation, at Gal's request ("investigate a real mitigation").** `_union_severity_search()`/`_union_severity_text_search()`'s own `true_total` COUNT ran an **unbounded** `SELECT COUNT(*) FROM (UNION ...)` -- a real, uncapped cost that scales with true_total, previously (2026-08-29) assumed "already-fast... no change needed" based on a small benchmark, never re-verified at Gal's real scale. `UNION` (not `UNION ALL`) must fully materialize a duplicate-removal structure over the entire matched set before it can return a count -- a trailing `LIMIT` can't make that early-exit, unlike `_bounded_count()`'s plain unordered-`LIMIT` count used elsewhere in this file. Every second spent there is a second the search's read transaction stays open, directly widening the WAL-checkpoint-contention window. Benchmarked directly (`bench_union_count_cap_fix.py`, 600K synthetic rows, ~417K broad match): the unbounded UNION count took 0.327s vs. 0.027s for a `_bounded_count()`-based alternative -- an 11.5x difference even in this fast sandbox, expected to be considerably larger on Gal's real, slower disk under real concurrent-write contention.

**Fix.** Both methods now compute `true_total` via `_bounded_count()` against a plain OR'd WHERE clause, **before** the UNION is ever built. Correctness: a plain SQL `OR` evaluates per-row, so a row matching more than one OR'd branch (e.g. `severity:error` AND contains "critical") is still counted exactly once -- no `UNION`-style dedup needed (verified with a new dedicated test). Once broad, the UNION is never built or run at all -- both COUNT and FETCH use the same capped/bounded WHERE clause; verified end-to-end that a broad `search()` call for Gal's exact query shape executes zero UNION statements. Below the cap, `_bounded_count()`'s `LIMIT` never triggers, so it returns the identical exact count the old UNION-based COUNT would have -- the UNION is still built for the narrow-case exact JOIN fetch exactly as before (that half was never the bottleneck, left unchanged).

**Honestly disclosed trade-off:** once broad, `total_matches` is now the same "at least N" capped floor every other broad-query branch in this file already returns, not an exact deduplicated count (previously an exact 344,125-style number, now "at least 50,000"). Not a new kind of imprecision -- the identical, already-accepted convention used elsewhere in this file since 2026-08-26, now extended to these two UNION rewrites.

**Tests:** 1 new correctness test (overlap dedup), 2 existing tests updated to assert the new behavior (UNION never runs once broad; `total_matches` is the capped floor) -- both previously asserted the now-superseded old behavior. Every other UNION-rewrite test (narrow-case exact counts, ordering, own_log exclusion in both narrow and broad cases, multi-severity/multi-text handling, source-filter interaction) passes unchanged. Full suite: **1264 passed, 0 regressions** (1263 baseline + 1 new).

**Not fixed here, disclosed:** the underlying single-writer WAL architecture is unchanged -- this shrinks the contention window (how long a broad search's read transaction stays open), it does not eliminate it. Gal's continuous back-to-back import workflow should see markedly shorter and rarer stalls, not zero. See `claude/us-83-union-count-checkpoint-contention-notes.md` for the full writeup.

### Test steps (US-83)

1. Run a broad severity+text query (e.g. `severity:unknown or severity:n/a or severity:error or severity:fatal or "critical" or severity:warn`) while an import is running. Confirm the search still returns results and the Explorer footer reads "Showing N of at least 50,000 matching records" once your database has that many matches (previously it showed an exact number like "at least 344,125").
2. Run the same query on a small/narrow database (well under 50,000 total matches) -- confirm `total_matches` is still an exact count, unchanged from before.
3. Run `QT_QPA_PLATFORM=offscreen python -m pytest tests/test_search_service.py -v -k union` -- expect all UNION-rewrite tests to pass, including the new `test_mixed_union_rewrite_does_not_double_count_a_row_matching_both_a_severity_and_a_text_branch`.
4. Run `python3 bench_union_count_cap_fix.py` -- expect the NEW (`_bounded_count()`) line to be noticeably faster than the OLD (unbounded UNION) line, and the end-to-end check to report "UNION SQL executed? False".
5. Run the full suite: `QT_QPA_PLATFORM=offscreen python -m pytest -q` -- expect 1264 passed, 0 regressions.
6. Real-world check (the one that actually matters): with imports running continuously as in your normal workflow, capture a fresh `logscan.log` after a day of use and check whether `search: N/M matches in Xs` durations for this query shape are shorter and more consistent than the 2.972s-55.628s spread in the log that led to this fix.

## v4.9.127 -- US-82: honeypot NDJSON log format support (2026-09-03)

**US-82.** Gal uploaded a real file, `honeypot.json` (447MB, 994,692
lines), plus a Log Explorer screenshot showing every row landing as
UNKNOWN severity with the raw, unparsed JSON dumped straight into
Message -- then asked directly: **"Please add US to add support in
parsing of honeypot logs lines."**

**What the file is, confirmed directly against the complete real
file:** a MongoDB extended-JSON NDJSON export (one JSON object per
physical line) from an hpfeeds-based honeypot network (Honeynet-Project-
style Glastopf/Amun/Dionaea/Snort sensors feeding one shared collection).
Same root cause class as US-35 (JSON bundle)/US-38 (CSV bundle): every
`LOG_FORMATS` pattern works line-by-line on real text lines, and this
file's physical lines are JSON syntax, not log lines -- so nothing could
ever match, regardless of the real event content inside each object.

**6 real channels, exactly this many records each (994,692 total, 0
others):** `glastopf.events` (7,199 -- a web-app honeypot),
`amun.events` (371,317 -- malware/exploit connections, `initial` vs
`exploit`), `snort.alerts` (40,446 -- IDS alerts as JSON), `dionaea.
connections` (575,180 -- connection log, `listen`/`reject`/`connect`/
`accept`), `dionaea.capture` (543 -- malware binary capture metadata),
`mwbinary.dionaea.sensorunique` (7 -- the captured malware binary itself
as raw hex, up to ~57KB).

**Fix:** new `honeypot_ingest.py`, mirroring `json_bundle_ingest.py`'s/
`csv_bundle_ingest.py`'s proven shape (one Source per real `channel`
value, e.g. `honeypot.json::glastopf.events`), with one real difference:
since this content has no pre-existing vendor line-syntax to reuse (5 of
6 channels' payloads are themselves JSON), this module synthesizes its
own fixed, deterministic single-line-per-record text format and 6 new
`LOG_FORMATS` patterns (one per real channel) to match it -- streamed
through the 447MB file ONCE, never materializing all 994,692 records in
memory at once. Detection is a real shape check (the first 20 lines must
each parse as a real honeypot record), not just the `.json` extension,
so ordinary `.json`/JSON-bundle files are completely unaffected. A new
timestamp format (`%Y-%m-%dT%H:%M:%S.%f%z`, e.g.
`2014-09-27T05:04:46.363+0000`) means every record gets its real,
precise timestamp -- never the fallback path. Severity is derived per
channel from real, mechanically-extractable signals only -- Snort's
alerts reuse this project's own already-established Priority convention
verbatim (1/2/3 -> ERROR/WARN/INFO); Amun's real `exploit` events (vs.
mere `initial` connections) -> ERROR; a Dionaea `listen` row (confirmed
never carries a real remote endpoint -- Dionaea's own bind/startup
activity, not attacker traffic) -> INFO, while `reject`/`connect`/
`accept` (real observed network contact on a honeypot expecting NO
legitimate traffic) -> WARN; every `dionaea.capture`/
`mwbinary.dionaea.sensorunique` record -> ERROR (an actual malware binary
was captured, no "nothing happened" variant of that event). The captured
binary's own raw hex is never dumped into Message -- summarized as a
byte count plus a short preview, matching this project's established
"don't parse raw binary content as text" precedent (US-29, US-78).

**Verified against the complete real 994,692-line file** (89.7s):
`total_count: 994692`, format counts matching this story's own
independent per-channel analysis exactly (7,199 + 371,317 + 40,446 +
575,180 + 543 + 7), **0 unrecognized records, 0 fallback timestamps, 0
warnings** -- 100% real-line coverage, same evidence bar as every format
in this project.

**Tests:** 30 new tests in `tests/test_honeypot_ingest.py` -- detection
(6 different "not a match" shapes correctly declined), full real-shape
ingestion, every severity branch for all 6 channels (real lines copied
verbatim from Gal's file, plus one labeled-synthetic Priority=1 Snort
case since that value never occurs in the real file), the mwbinary
byte-count/preview summarization, malformed-line/unrecognized-channel
defensive paths (never dropped), streaming parity, cancellation, and the
real `ingest_file()` dispatch wiring. One pre-existing test
(`test_parse_timestamp_format_cache.py`) updated for a real, harmless
`%z`-vs-`Z` raw-strptime string overlap the new timestamp format
surfaced (the two formats' own fast-path regexes -- what
`_parse_timestamp()` actually dispatches through -- remain fully
disjoint; see `claude/us-82-honeypot-log-format-notes.md` for the full
writeup).

### Test steps (US-82)

1. Import a honeypot NDJSON file (a MongoDB extended-JSON export with
   `_id`/`timestamp`/`payload`/`channel` fields, one JSON object per
   line). In Log Explorer's Source filter, confirm one Source per real
   `channel` value appears (e.g. `honeypot.json::glastopf.events`,
   `honeypot.json::snort.alerts`, ...) instead of one blob.
2. Open a few rows from each Source -- confirm Severity is no longer
   UNKNOWN/N-A and Message shows a readable summary (not raw `{...}`
   JSON syntax), and the Timestamp column shows the record's real
   original time (not an "Inferred timestamp" tag).
3. Spot-check severities: a Snort alert's Priority 2/3 should show
   WARN/INFO; an Amun `exploit` event should show ERROR while a bare
   `initial` connection shows INFO; any `dionaea.capture` or
   `mwbinary.dionaea.sensorunique` row should always show ERROR.
4. Run `QT_QPA_PLATFORM=offscreen python -m pytest tests/test_honeypot_ingest.py -v` -- expect 30 passed.
5. Run the full suite: `QT_QPA_PLATFORM=offscreen python -m pytest -q` -- expect 1263 passed, 0 regressions (1233 baseline + 30 new).

## v4.9.126 -- Fix: both UNION rewrites now exclude LogScan's own log rows by default (2026-09-02)

**No US number assigned**, same convention as the two fixes just below -- found from Gal's own report, mid-session, right after v4.9.125 shipped: **"log scans aren't hidden by default"**, backed by a real screenshot: his exact query (`severity:unknown or severity:n/a or severity:error or severity:fatal or "critical" or severity:warn`) showing 18 straight `logscan.log` rows at the top of Log Explorer's results, with the "LogScan's own log (hidden by default)" Tag checkbox clearly UNCHECKED in the same screenshot.

**Root cause, confirmed directly with a minimal reproduction before writing any fix:** `_union_severity_search()` (2026-08-29, predates US-81 entirely) and `_union_severity_text_search()` (2026-09-02, v4.9.124) both build their own separate UNION SQL directly -- neither one routes through `_search()`'s general-branch `where_sql` mutation that normally applies `exclude_own_log`. When US-81 (v4.9.123) added the own_log exclusion, it was wired into the true no-filter branch and the general branch, but never into either UNION rewrite -- and when v4.9.124 built `_union_severity_text_search()` by generalizing `_union_severity_search()`, it copied that method's existing docstring language ("deliberately not excluding is_timestamp_fallback/is_own_log rows here") without re-verifying that reasoning actually applied to `is_own_log` -- it didn't: that reasoning is specifically about `is_timestamp_fallback`'s interaction with `hidden_by_default_count`'s severity:N/A honesty mechanism (US-77), which `is_own_log` was deliberately designed WITHOUT (own_log is detected purely from a row's source path, never a content-shape tag with a co-occurrence risk -- see US-81's own `exclude_own_log` comment). Net effect: **any query reaching either UNION rewrite (a severity-OR-chain, with or without free text, typed as query_text and mixing in N/A) has never excluded LogScan's own operational log rows, since US-81 shipped** -- this bug is older than v4.9.124, just newly visible once Gal started using this exact query shape heavily.

Reproduced directly with a minimal test (a real ERROR row plus an own_log-tagged ERROR row, same severity) before writing any fix: both `severity:error or severity:n/a` (pure UNION rewrite) and `severity:error or severity:n/a or "critical"` (mixed UNION rewrite) returned the own_log row alongside the real one, matching Gal's screenshot exactly.

**Fixed:** both `_union_severity_search()` and `_union_severity_text_search()` now take a new `exclude_own_log: bool = False` parameter (passed from `_search()`'s already-computed `exclude_own_log` variable, the same one the general branch already uses); when true, every UNION branch's SQL gets `AND is_own_log = 0` appended, and the broad-case (`_TOTAL_MATCHES_SCAN_CAP`-exceeded) rebuilt WHERE clause gets the same treatment before being handed to `_bounded_rows()`. `is_timestamp_fallback` is deliberately left exactly as it was in both methods -- that omission was correct all along, only `is_own_log`'s was a real bug. The existing "explicitly check the Tag checkbox to reveal it" escape hatch (US-81) continues to work identically through both UNION paths, verified directly.

**Tests:** 5 new tests in `tests/test_search_service.py` -- the exact-reproduction bug fix for both the pure and mixed UNION rewrites, the Tag-checkbox reveal escape hatch for both, and a broad-case (over-the-cap, `_bounded_rows()`) exclusion test.

### Test steps (this fix)

1. Type a query mixing several severity checks including N/A (with or without a free-text OR term), e.g. `severity:unknown or severity:n/a or severity:error` -- with the "LogScan's own log" Tag checkbox UNCHECKED, confirm `logscan.log`'s own rows no longer appear in the results.
2. Check the "LogScan's own log" Tag checkbox -- confirm those rows reappear (the escape hatch still works).
3. Run `QT_QPA_PLATFORM=offscreen python -m pytest tests/test_search_service.py -v` -- expect 176 passed (171 from v4.9.125 + 5 new).
4. Run the full suite: `QT_QPA_PLATFORM=offscreen python -m pytest -q` -- expect 1233 passed, 0 regressions.

## v4.9.125 -- Fix: `_search()` now self-heals the `is_reference_file` index too (2026-09-02)

**No US number assigned**, same convention as v4.9.124 just below -- a follow-up gap found in v4.9.124's own fresh evidence, not a pre-planned backlog item.

Gal, right after v4.9.124 shipped, sent (with no separate commentary) a fresh `logscan.log` plus a live `py-spy dump --pid 10536`. The log confirmed v4.9.124's main fix DID work -- his real `severity:unknown or severity:n/a or severity:error or severity:fatal or "critical" or severity:warn` query, which used to take 24-57s, now mostly completed in 1-2s. But the SAME log also showed `search: 5/2157570 matches in 4.488s` -- **4-5 seconds for a query matching only 5-21 real rows** (`severity:unknown or severity:n/a or severity:trace or severity:error or severity:debug`, no free text at all), which should be near-instant -- and the py-spy dump caught the search thread active inside `_union_severity_text_search`'s own `COUNT` query. Presented directly to Gal as a separate, newly-found issue with the root cause explained; **Gal chose "Yes, fix it now (Recommended)."**

**Root cause, confirmed directly, not guessed:** `ensure_reference_file_index()` (the 2026-08-24 fix that makes `severity:n/a` compile to an indexed `lr.is_reference_file = 1` comparison instead of an un-indexable `EXISTS(json_each(tags)...)` scan) is -- deliberately, per its own docstring -- only ever called from two BACKGROUND workers (`startup_detection_worker.py`, `dashboard_rebuild_worker.py`), never from `_search()` itself, unlike `ensure_timestamp_fallback_index()`/`ensure_own_log_index()`, which both already self-heal directly inside `_search()`. That's a real gap: any UNION-rewrite query touching `severity:n/a` -- the existing `_union_severity_search()` (2026-08-29) AND v4.9.124's own new `_union_severity_text_search()` alike, since both compile N/A the exact same way -- silently falls back to a full `SCAN lr` over the WHOLE table for that one branch whenever a search runs before either background worker has gotten around to building the index. Confirmed directly: the identical UNION `COUNT` query against the identical database took ~1.02s with no index built yet vs. ~0.47s once `ensure_reference_file_index()` had actually run (`EXPLAIN QUERY PLAN` showing `SCAN lr` before, `SEARCH ... USING COVERING INDEX idx_log_records_is_reference_file` after). At Gal's real, much larger, continuously-growing table, under his real heavy-import load (where those background workers can easily be busy/queued behind the import itself), this gap is very likely the dominant cost behind the remaining 4-11s spikes seen even after v4.9.124's own fix.

**Fixed:** `_search()` now also calls `ensure_reference_file_index(self.store.connection)`, right alongside the two self-heal calls it already makes for `is_timestamp_fallback`/`is_own_log` -- same lazy, cheap-once-built idiom (a single `sqlite_master` metadata check on every call after the first real build), safe to call from here specifically because `_search()` always runs on a background search-worker thread (`search_worker.py`), never `MainWindow.__init__`'s synchronous startup connection -- the one context `ensure_reference_file_index()`'s own docstring actually warns against.

**Tests:** 2 new tests in `tests/test_search_service.py` -- a self-heal integration test (mirroring the existing `is_own_log` equivalent) confirming `_search()` builds the index when missing, and a direct regression test confirming a `severity:n/a`-involving UNION-rewrite query is indexed (never a full scan) on the very FIRST search against a brand-new database, with no background worker ever having run. Plus 4 pre-existing SQL-trace-counting tests updated (same mechanical fix as v4.9.123/US-81's own equivalent update) to account for the new self-heal statements. **Full suite: see test steps below for the exact command/expected count.**

### Test steps (this fix)

1. On a fresh database (or right after a large import finishes, before the app has been idle long enough for its background workers to catch up), run a query that includes `severity:n/a` (e.g. the default Explorer view, or any severity-checkbox chain including N/A) -- confirm it returns quickly even for a very small number of matches, instead of taking several seconds.
2. Run `QT_QPA_PLATFORM=offscreen python -m pytest tests/test_search_service.py -v` -- expect 171 passed (169 from v4.9.124 + 2 new).
3. Run the full suite: `QT_QPA_PLATFORM=offscreen python -m pytest -q` -- expect 1233 passed, 0 regressions.

## v4.9.124 -- Fix: severity-OR-chain-mixed-with-free-text searches no longer take 24-57 seconds (2026-09-02)

**No US number assigned** (a newly-discovered performance issue found while investigating Gal's own live evidence, not a pre-planned backlog item -- versioned directly, same convention this file already uses for several earlier fixes that also weren't tied to a backlog US number).

Gal, real evidence, two independent sources: (1) a real `logscan.log` showing `search: 2000/N matches in Xs` at **24.464s, 17.963s, 30.639s, then 56.672s**, as the database's `true_total` grew from ~1.06M to ~1.49M real rows, all for the same query, `severity:unknown or severity:n/a or severity:error or severity:fatal or "critical"`; (2) a live `py-spy dump --pid 21580` pasted alongside another `logscan.log`, showing `Thread 23632 (active)` sitting exactly inside `_search` at the free-text/window-function branch (`search_service.py:2193` at the time). Presented to Gal directly, with the root cause explained; **Gal chose "Yes, fix it now."**

**Root cause:** this project already has two narrow, targeted fixes for broad/expensive query shapes -- the 2026-08-29 UNION rewrite (`_severity_or_chain_values()`/`needs_union_rewrite`/`_union_severity_search()`, for a severity-only OR-chain mixing in N/A) and the 2026-08-24 "BROAD-FILTER FIX" (`_ast_contains_text()`, a cheap two-query split for a field-only query with no free text at all). Gal's query falls between both: `_severity_or_chain_values()` returns `None` the instant its walk hits the `"critical"` free-text term (by that function's own documented, deliberate design -- a `Text` leaf anywhere disqualifies the whole chain), so it never reached the UNION rewrite; and it also fails `_ast_contains_text(ast) == False` (it plainly does contain a `Text` node), so it never reached the cheap two-query split either. With both existing fixes declining to take it over, it fell all the way through to the single MOST expensive path left in this file: the free-text/window-function branch, which runs `SELECT *, COUNT(*) OVER() AS _total_matches FROM log_records lr WHERE {where_sql} ORDER BY lr.timestamp DESC LIMIT ?` as ONE query -- combining a non-index-eligible severity OR (spanning both the `severity` column and, once N/A is in the mix, the separate `is_reference_file` column) with an FTS5 `MATCH` clause, all inside a window function that SQL's own evaluation order forces to fully materialize and sort BEFORE `LIMIT` can trim it down. Confirmed directly via `EXPLAIN QUERY PLAN` against a real 1.5M-row synthetic benchmark shaped like Gal's own severity/text mix: the old query plan shows `SCAN lr` (a full table scan -- the combined OR isn't index-eligible as one clause) plus `USE TEMP B-TREE FOR ORDER BY` (a blocking sort over the entire matched set) -- the exact same cost class the 2026-08-29 UNION rewrite's own comment already root-caused for a different query shape, just reached here via a shape that fix didn't cover.

**Fix:** new `_severity_or_text_chain()` (`search_service.py`), mirroring `_severity_or_chain_values()`'s exact recursive-OR-walk discipline but permissive of `Text` leaves too -- if the AST is EXCLUSIVELY an OR-chain (any nesting) of severity and free-text leaves, returns `(severity_values, text_values)`; returns `None` for anything else (a `FieldIn` leaf, a different field name, an `And`/`Not` anywhere), same "unrecognized shapes fall through unchanged, never mishandled" discipline as every other narrow fix in this file. New gate `needs_mixed_union_rewrite` requires AT LEAST ONE severity term AND AT LEAST ONE text term (plus no severity/source checkboxes also applied, same precondition the existing UNION rewrite already uses) -- so a pure severity-only chain keeps using the existing, already-verified UNION rewrite unchanged, and a pure multi-text OR-chain (no severity at all, never shown to be slow) is left completely untouched. New `_union_severity_text_search()` generalizes `_union_severity_search()`: one independently-indexed UNION branch per severity value (via `_compile_field`, unchanged) PLUS one UNION branch per free-text value (via `compile_ast(Text(value))`, which compiles to an FTS5 `MATCH` against `log_records_fts`) -- forcing an index-driven plan (a real B-tree index for each severity branch, the FTS5 index itself for each text branch) for every branch instead of leaving SQLite's planner to weigh one combined OR spanning three different indexing mechanisms. Same broad-case treatment as the existing UNION rewrite: once the (fast, index-driven) `COUNT` crosses `_TOTAL_MATCHES_SCAN_CAP` (50,000 -- which is exactly Gal's real, very-broad-match case: 845,481 of 1.5M rows matched in the verification benchmark), the row FETCH routes through the same already-proven, already-shipped `_bounded_rows()` (`NOT INDEXED`, capped at `_ROW_FETCH_SCAN_CAP` = 100,000 rows scanned) instead of an unbounded scan+sort over the entire matched set -- a BOUNDED cost regardless of how large `true_total` or the table itself grows, unlike the old single-query path whose cost scaled directly with both.

**Verified directly** against a real 1.5M-row synthetic benchmark reproducing Gal's exact query shape and a comparably broad match rate (`bench_mixed_union_fix.py`, new): `EXPLAIN QUERY PLAN` confirms the fetch phase changes from `SCAN lr` + `USE TEMP B-TREE FOR ORDER BY` (unbounded, scales with match count) to a capped `SCAN log_records` limited to `_ROW_FETCH_SCAN_CAP` rows before the filter even runs (bounded, constant cost) -- the same structural fix already shipped and proven for `_union_severity_search()`'s own broad case. Wall-clock in this sandbox (a small, fast environment) doesn't reproduce Gal's 24-57s directly -- consistent with this project's own repeated history (v4, v4.4, v4.6, v4.7, the ANALYZE fix) of fixes that show a real structural difference in `EXPLAIN QUERY PLAN` before wall-clock catches up on Gal's actual machine; the structural (plan-level) evidence is what this fix's verification relies on, same precedent as those earlier fixes.

**Tests:** 9 new tests in `tests/test_search_service.py` (new section, right after the existing UNION-rewrite tests) -- an end-to-end reproduction of Gal's exact query shape (correct results, confirmed to take the new UNION path and NOT the old `COUNT(*) OVER()` path), a pure-severity-chain non-interference check, a pure-text-chain non-interference check, severity-checkbox and Source-filter exclusion checks (same precedent as the existing rewrite's own tests), a bounded-row-fetch-over-the-cap test, a below-cap-exact-JOIN test, a bounded-fetch-ordering test, and a multi-severity/multi-text-term coverage test. **Full suite: 1226 passed, 0 regressions (1217 before this fix + 9 new).**

### Test steps (this fix)

1. In Log Explorer's query line, type a query mixing several severity checks with a free-text OR term -- e.g. `severity:unknown or severity:n/a or severity:error or severity:fatal or "critical"` -- against a large database (several hundred thousand+ records). Confirm results appear quickly (well under a second in normal use) instead of visibly hanging.
2. Confirm the returned rows are actually correct: every row shown should either have one of the listed severities (or be tagged N/A/reference-file) OR contain the free-text term somewhere in its message -- spot-check a few rows against what's shown.
3. Try a pure severity-only OR-chain (no free-text term), e.g. `severity:unknown or severity:n/a or severity:error` -- confirm this still works exactly as it did before this fix (unaffected).
4. Try a query mixing this shape with a Severity checkbox filter or a Source filter selected at the same time -- confirm it still returns correct results (this specific optimization is deliberately skipped in that case, falling back to the existing, already-correct path).
5. Run `QT_QPA_PLATFORM=offscreen python -m pytest tests/test_search_service.py -v` -- expect 169 passed (160 existing + 9 new).

## v4.9.123 -- US-81: LogScan's own operational log no longer floods Log Explorer's default "latest" view (2026-09-02)

**US-81.** Gal, real screenshot: Log Explorer's default no-filter "latest" view (2,000 of at least 83,782 matching records) showing 18 straight rows, all `logscan.log` -- LogScan's own operational log, which Gal separately watches as a Source specifically to help debug the app -- with zero rows from any of the files he'd actually imported (2017-dated `access.log.*.gz` files, Snort `alert.full` alerts). Follow-up, after selecting a "Last 1 hour"/"Last 24 hours" preset and seeing the same shape: **"in addition the 'last hour' filter in search not working also"** (this specific symptom later stopped reproducing once the active bulk import settled -- see below).

**Root cause, confirmed directly against a real `logscan.log` upload captured mid-bulk-import:** every one of `logscan.log`'s own lines carries a genuinely-parsed, real timestamp (never a `timestamp_fallback` value) that is, by construction, always the current wall-clock second, because the app is actively writing that file live while Gal is looking at Explorer. Since every "latest" ranking sorts by `timestamp DESC` (US-72), this makes `logscan.log`'s own rows unconditionally outrank any real historical content -- 2017-dated access logs, 2012-dated Snort alerts -- for as long as the app keeps running. Same flooding shape as US-77's fabricated fallback timestamps, just via a genuinely real one this time, so US-77's own `is_timestamp_fallback` exclusion doesn't catch it. This also reaches `_search()`'s general (since/until) branch, not just the true no-filter one -- confirmed real evidence a "Last 1 hour"/"Last 24 hours" preset hits that exact code path, so without a fix there too, a time-range preset would show mostly/only `logscan.log`'s own diagnostic noise instead of real content.

Presented to Gal as a real design/UX tradeoff (same convention as US-72/US-77) with three options; **Gal chose "add a show/hide toggle."** Implemented matching this project's own existing convention for exactly this class of tag (administrative/self-referential noise that would otherwise dominate the default view) -- hidden from the default ranking unless the new "LogScan's own log" Tag-filter checkbox is explicitly checked, same treatment already used for "Blank source line"/"No native severity in source format." Unlike those two (a client-side, post-fetch filter -- fine for tags that don't cluster at the top of a timestamp-sorted fetch), `own_log` needed the same real, indexed-column, SQL-level exclusion `is_timestamp_fallback` uses (US-77): a post-fetch filter would fetch the top `limit` rows BY TIMESTAMP first (still ~100% `logscan.log` while the app is running) and only THEN filter them out, leaving Explorer showing almost nothing instead of the real content underneath.

**Fix:** new `_is_own_log_source()` (`normalizer.py`) tags a row "own_log" purely from its source path matching LogScan's own documented log location (`app_logging.py`'s `default_log_dir()`: `~/.logscan/logs/logscan.log`, rotated as `logscan.log.1` .. `.5`) -- never guessed from content shape. New indexed `is_own_log` column (same lazily-self-built pattern as `is_timestamp_fallback`/`is_reference_file`: `ensure_own_log_index()`, called from `StartupDetectionWorker`/`DashboardRebuildWorker`/`_search()` itself), kept in sync at write time. `_search()`'s true no-filter branch AND its general (since/until/severity) branch both exclude `is_own_log = 0` by default; `records_for_detection()`/`timestamps_for_volume()` (Issues/Alert Center/Dashboard) exclude it unconditionally, same as they already do for fallback rows. Deliberately does NOT apply when a Source filter is active at all (`_per_source_bounded_search()`, and the general branch when `sources` is set) -- a Source filter is an explicit ask for exactly those sources, so explicitly checking `logscan.log` itself in the Source picker still shows its content in full, preserving the "still fully visible by explicitly selecting it" escape hatch.

**On the "Last hour not working" report specifically:** by the time a fresh `logscan.log` was captured for direct investigation, the symptom had stopped reproducing (Gal: "its seems that now the search works ok") -- confirmed via the log that "Last 1 hour"/"Last 24 hours" was returning real, non-zero pages at that point. No separate fix was made for that report beyond this one (which independently helps: own_log rows were very likely a large part of what looked wrong in a time-range preset during the heavy import). If a since/until-only search ever again shows 0 rows despite a large true total, that would point at `_bounded_rows()`'s same global-rowid-window approximation US-80 already fixed for the Source-filtered case, not yet extended to the time-range-only case -- flagged here for the record, not fixed speculatively without real evidence.

**Tests:** 7 new tests in `tests/test_search_service.py` (US-81 section) -- no-filter exclusion, explicit tag-filter reveal, time-range-preset exclusion, explicit-Source-filter escape hatch, `records_for_detection()`/`timestamps_for_volume()` exclusion, and a self-heal/query-plan test -- plus a new `tests/test_own_log_index.py` (6 tests, mirroring `test_timestamp_fallback_index.py`) and `tests/test_own_log_detection.py` (14 tests: `_is_own_log_source()` unit coverage plus two real `ingest_file()` end-to-end checks). **Full suite: see test steps below for the exact command/expected count.**

### Test steps (US-81)

1. With a large database and the app actively importing (or right after a big import), open Log Explorer with the query line empty and no filters -- confirm the top rows are real imported content, not a run of `logscan.log` rows.
2. In the Tags panel, check "LogScan's own log (hidden by default)" -- confirm `logscan.log`'s own rows now appear (this is the show/hide toggle).
3. Uncheck it again, then select "Last 1 hour" (or "Last 24 hours") from the time-range preset -- confirm the results aren't dominated by `logscan.log` rows either.
4. In the Source filter, explicitly select `logscan.log` itself (and nothing else) -- confirm its own content still shows up in full (this must keep working even with the Tag checkbox unchecked).
5. Run `QT_QPA_PLATFORM=offscreen python -m pytest tests/test_search_service.py tests/test_own_log_index.py tests/test_own_log_detection.py -v` -- expect 171 passed.

## v4.9.122 -- US-80: Source-filtered "latest" searches no longer silently return 0 rows during a large bulk import (2026-09-02)

**US-80.** Gal, real report during an active bulk import of a whole folder of dissimilar files: **"the search now seems not to work for latest logs lines import please check it"**, then **"its now returns only the 2000 first rows in log explorer"**, then a real screenshot ("Showing 0 of at least 50,000 matching records" with the Source filter narrowed to `openstack_abnormal.log`/`openstack_normal1.log`/`openstack_normal2.log`/`network_log_samples.txt`), confirmed directly against 3 separate real `logscan.log` uploads (`search: 0/50000 matches ... sources=[...those exact 4 files...]`). Once traced and explained, Gal's own follow-up: **"please fix it to be latest 2000 when query line is empty."**

**Root cause, confirmed from the code and Gal's own real logscan.log:** `_search()`'s broad-query branch (true match count >= `_TOTAL_MATCHES_SCAN_CAP`, 50,000) was unconditionally routing every broad query -- Source-filtered ones included -- through `_bounded_rows()` (the mechanism built 2026-08-26 to avoid a different, real blocking-sort freeze). `_bounded_rows()` approximates "most recent" by grabbing only the most recently INSERTED `_ROW_FETCH_SCAN_CAP` (100,000) rows database-WIDE (by rowid, an insertion-order proxy) and only THEN applying the filter -- an approximation its own docstring already honestly discloses can under-return when "a broad query's matches are concentrated in OLDER data outside this window." Gal's real workflow (bulk-importing a whole folder of unrelated files, one after another) hits that exact extreme every time: `openstack_abnormal.log`/`openstack_normal1.log`/`openstack_normal2.log` (real 2017-dated content, 200,000+ records between them) were imported EARLIER in the session, and by the time he filtered to them, several hundred thousand OTHER rows (`Zookeeper.log`, `debug.log`, `Mac.log`, the `kavremvr*` files, a live `anomaly_label.csv` import still running) had been inserted afterward -- pushing every one of their rows completely outside the recent-100,000-by-rowid window, so the Source filter matched nothing left in it, even though `_bounded_count()` (a separate, correct, unbounded-scan count) honestly reported "at least 50,000" real matches.

**Fix:** a Source filter is always a small, closed set of exact values (Explorer's Source picker is checkboxes, never free text) -- unlike the arbitrary severity/since/until shapes `_bounded_rows()`'s `NOT INDEXED` trick still has to protect against a real `MULTI-INDEX OR` merge-sort risk, a single `source = ?` equality is one index range, never a multi-branch OR that needs merging. New `SearchService._per_source_bounded_search()`: one small, genuinely indexed query per selected source (`WHERE source = ? ORDER BY timestamp DESC LIMIT ?`, each independently capped at the page limit), merged and re-sorted by timestamp in Python. A new compound `idx_log_records_source_timestamp (source, timestamp)` index (lazily self-built, same proven pattern as every other index added this session) makes each of those per-source queries a single index-only scan -- no table-wide sort, no scan, bounded cost regardless of total table size.

Verified directly against a synthetic ~1M-row benchmark shaped like Gal's real database (one source holding ~140,000 rows, ~800,000 rows from other sources inserted afterward): the OLD `_bounded_rows()`-shaped query reproduced the exact bug (0 rows); the NEW per-source query returned the correct 2,000 rows in ~5ms with an index-only `EXPLAIN QUERY PLAN` (no scan, no sort). This is scoped narrowly -- only Source-filtered broad queries change; a query with no Source filter still uses the existing, unchanged `_bounded_rows()` path exactly as before.

**Tests:** 4 new tests in `tests/test_search_service.py` -- reproduces the exact bug shape with real inserted rows (a target source's rows inserted first, then enough rows from other sources inserted afterward to push the target outside the old window -- confirmed this returns the real data instead of 0), a multi-source interleaved-timestamp merge test, a combined Source+Severity filter test, and a SQL-shape test confirming the new indexed path (not `_bounded_rows()`'s `NOT INDEXED`) is actually used. **Full suite: 1190 passed, 0 regressions, twice back-to-back (~350s each run).**

### Test steps (US-80)

1. With a large database (well over 50,000 records for the sources you're about to pick), in Log Explorer, open the Source filter and narrow it down to one or a few specific, already-imported files.
2. Confirm the results table shows real rows from those sources (not "Showing 0 of at least N matching records") -- the "Showing X of at least N" banner should now show a real X close to 2000 (or the true count if smaller), not 0.
3. With 2+ sources selected at once, confirm the shown rows are a genuine mix from all selected sources (not just one), sorted by Timestamp descending.
4. Combine the Source filter with a Severity checkbox filter -- confirm every shown row matches both.
5. Run `QT_QPA_PLATFORM=offscreen python -m pytest tests/test_search_service.py -k source_filtered_broad -v` -- expect 4 passed.

## v4.9.121 -- US-76: Snort/Suricata "full alert" multi-line IDS log format support (2026-09-02)

**US-76.** Opened earlier after a Log Explorer screenshot showed UNKNOWN-severity rows from an "alert.full" file, blocked pending a real sample (the story's own notes doc said "needs the actual raw alert.full file"). Gal then uploaded 3 real files -- `alert.full.maccdc2012_00013.pcap` (captioned "alerts logs example"), `alert.full.maccdc2012_00002.pcap`, and `alert.full.maccdc2012_00003.pcap`.

**About the ".pcap" extension / Gal's follow-up "its pcap files":** despite the extension, and despite it looking like a binary packet capture, directly inspecting all 3 files (the `file` command, and reading their actual content) confirms they are genuinely plain ASCII text -- real Snort/Suricata "full alert" IDS log output, not a binary capture. The very first bytes of the first file are literally:

```
[**] [1:399:6] ICMP Destination Unreachable Host Unreachable [**]
[Classification: Misc activity] [Priority: 3]
03/16-16:26:48.330000 192.168.202.1 -> 192.168.202.76
ICMP TTL:255 TOS:0x0 ID:45501 IpLen:20 DgmLen:56
...
```

not a pcap file's binary magic number (`0xa1b2c3d4`/`0xd4c3b2a1`). This is the exact same false alarm already hit once before on this same MACCDC2012 dataset during US-56 (that story's own comment records Gal's matching follow-up at the time, "the new US is about pcap logs files and messages," confirming it was about alert content there too) -- most likely these tools kept the ".pcap" suffix because they were produced by running Snort/Suricata against a same-named `.pcap` capture file, not because the alert-output content itself is a capture.

**Real evidence, verified exhaustively before writing any code:** concatenated all 3 real uploaded files (337,717 total real lines, 44,735 real alert blocks) and ran a standalone match-rate script against the header regex plus a candidate set of continuation-line patterns -- iterated until reaching **100% line-shape coverage: 0 unmatched lines out of 337,717**, the same "verified against the complete file, never a guess" bar as every format in this project.

**Format.** Snort/Suricata's classic multi-line "full" alert mode (as opposed to `snort_fast_alert`'s one-line "fast" mode, US-56): one alert is a header line (`[**] [gid:sid:rev] message [**]`) followed by several fixed-shape detail lines -- Classification/Priority, timestamp+src->dst addresses, a protocol header (TCP/UDP/ICMP), TCP flags/Seq/Ack/Win or ICMP Type/Code, optional TCP Options, an optional nested "ORIGINAL DATAGRAM DUMP" / "END OF DUMP" payload-echo section (with its own nested address/protocol/Len lines), and optional `[Xref => url]` reference lines (sometimes several concatenated on one physical line with no separator) -- blank-line separated from the next alert.

Only the header line is registered as a new `snort_alert_full_header` `LOG_FORMATS` pattern; every detail line folds in as a continuation via a new, narrowly-scoped pattern list in `parser_layer.py` (`_SNORT_ALERT_FULL_CONTINUATION_PATTERNS`, 16 real-evidence-backed shapes), gated on `self._open_record.format == "snort_alert_full_header"` -- deliberately NOT the unconditional `skybox_trace`-style "any line continues" override, since that would swallow the blank line that has to close each alert block.

**Severity.** Reuses `snort_fast_alert`'s exact, already-shipped Priority->severity mapping (lower Priority number = more severe: 1->ERROR, 2->WARN, 3->INFO), pulled from the Classification/Priority continuation line via a small regex search rather than re-derived, for consistency between Snort's two alert output modes. Verified against the complete real evidence: every one of the 44,735 real alerts carries one of exactly these 3 values -- 0 unmatched, 0 left UNKNOWN.

**Message column.** Same "make the real captured fields visible at a glance" convention as `snort_fast_alert`: the Message column shows the real alert text plus the Classification/Priority and endpoint summary pulled back out of the continuation lines, e.g. `ET POLICY Outgoing Basic Auth Base64 HTTP Password detected unencrypted [Classification: Potential Corporate Privacy Violation] [Priority: 1] [192.168.202.76:54231 -> 192.168.229.156:80]`. The full raw detail (every continuation line, including nested dump sections and Xref references) is still shown in full in the record's stack-trace/detail panel.

**Timestamp.** Same year-less gap as `snort_fast_alert` (`MM/DD-HH:MM:SS.ffffff`, no year) -- deliberately not added to `_TIMESTAMP_FORMATS` (fabricating a year would misrepresent the real date), so it falls through to the existing `timestamp_fallback` mechanism (ingestion time + "Inferred timestamp" tag), same as every other year-less format in this codebase.

**Tests:** `tests/test_snort_alert_full_log_format.py`, 14 new tests, built from 5 real alert blocks copied verbatim out of the uploaded files (Priority 1/TCP, Priority 2/UDP with 4 concatenated Xrefs, Priority 3/ICMP with a nested DATAGRAM DUMP, Priority 3/TCP with TCP Options, Priority 3/ICMP Timestamp Reply) -- covering: no physical line dropped, every header recognized, blank-line separators stay their own record (not merged into either neighboring alert), no alert fragments into a bogus standalone "unrecognized" record, all 3 Priority->severity mappings, multi-Xref concatenation, the nested DATAGRAM DUMP section, TCP Options, the rare ICMP-timestamp-reply shape, the year-less-timestamp fallback, the Message column's built content, and a synthetic defensive test confirming an out-of-range Priority value stays honestly UNKNOWN rather than guessed.

Also directly re-ran `ingest_file()` against the complete, real, unmodified content of all 3 originally-uploaded files (not just the fixture excerpts) as a final check: 44,735/44,735 real alert blocks recognized as `snort_alert_full_header`, 0 non-blank unrecognized fragments, every alert resolved to a real severity (INFO 23,120 / WARN 16,778 / ERROR 4,837 -- 0 left UNKNOWN).

**Full suite: 1186 passed, 0 regressions (confirmed twice back-to-back, ~325s each run).**

### Test steps (US-76)

1. Take any real Snort/Suricata "full alert" file (e.g. one of Gal's own `alert.full.maccdc2012_*` files) and add it via Add Logs (drag-and-drop or Browse).
2. In Log Explorer, filter Source to that file. Confirm every alert block shows as ONE row (Format column reads `snort_alert_full_header`), not one row per physical line, and not fragmented into extra "unrecognized" rows.
3. Confirm severity is never UNKNOWN for a real alert row: Priority 1 alerts show ERROR, Priority 2 show WARN, Priority 3 show INFO.
4. Confirm the Message column shows the real alert text plus a `[Classification: ...] [Priority: N]` and `[src -> dst]` summary, e.g. `ET POLICY Outgoing Basic Auth Base64 HTTP Password detected unencrypted [Classification: Potential Corporate Privacy Violation] [Priority: 1] [192.168.202.76:54231 -> 192.168.229.156:80]`.
5. Open a row that had a nested "ORIGINAL DATAGRAM DUMP" section or `[Xref => ...]` reference lines (e.g. an ICMP Destination Unreachable alert) -- confirm the detail/stack-trace panel shows the FULL original multi-line block (Classification/Priority line, timestamp+address line, protocol header, dump section if present, all Xref lines), not truncated or dropped.
6. Confirm the Timestamp column shows a real value tagged "~ Inferred timestamp" (hover/tag filter) for every row, since this format's own timestamp text has no year -- this is expected, not a bug.
7. Run `QT_QPA_PLATFORM=offscreen python -m pytest tests/test_snort_alert_full_log_format.py -v` -- expect 14 passed.

## v4.9.120 -- US-79: Log Explorer results table gets click-to-sort column headers (Timestamp/Severity/Source/Message); also re-syncs a stale local test checkout (2026-09-02)

**US-79.** Gal: "Please open US to add support in sorting per any log lines tabs such as time/source/name etc. in log explorer section", then, resolving that US's own central design question: "re sort of the same page not rerun the query."

Clicking a Log Explorer results-table column header now sorts the currently-displayed page of rows by that column -- purely client-side, per Gal's own instruction, never a new backend query with a different `ORDER BY` (this app has repeatedly hit and fixed full-table-scan-and-sort freezes before -- the NO-FILTER FIX/v4.9.7, `COUNT(*) OVER()`/v4.9.3, US-77's own indexed-column approach -- a true full-dataset sort per column would have needed a new index per sortable column with no guarantee of staying fast at scale). Click once to sort ascending, click the same header again to reverse, click a different header to switch columns (starting ascending); a small arrow shows the active column/direction. All 4 columns are sortable:

- **Timestamp** -- chronological (the already millisecond-formatted display value sorts correctly as plain text).
- **Severity** -- by REAL severity rank (TRACE < DEBUG < INFO < WARN < ERROR < FATAL, UNKNOWN/"N/A" last), not alphabetically -- a plain text sort would wrongly put FATAL before WARN.
- **Source** -- alphabetical, case-insensitive.
- **Message** -- alphabetical, case-insensitive.

Whatever sort is active stays active across subsequent searches/filter changes (re-applied to each fresh page of results), rather than resetting to newest-first every time a filter checkbox is toggled.

See `claude/us-79-explorer-column-header-sorting-notes.md` for the full design-question writeup and resolution.

**Test steps (manual, for Gal):**
1. Ingest any log file with a mix of severities and sources, open Log Explorer, run a search/filter that returns several rows.
2. Click **Severity** once -- rows reorder low-to-high real severity (INFO/WARN/ERROR/FATAL -- FATAL last, not alphabetically second); a small arrow appears in that header.
3. Click **Severity** again -- order reverses, arrow flips.
4. Click **Timestamp** -- switches to chronological order (oldest first); Severity sort no longer active.
5. Toggle a filter checkbox so the query re-runs -- confirm the table stays sorted by Timestamp, not reset to newest-first.
6. Click **Source**, then **Message** -- each sorts alphabetically, case-insensitive.
7. Confirm none of these clicks show any query/search delay -- instant, since it never re-runs the search (per Gal's own "re sort of the same page not rerun the query" instruction).

New automated tests: `tests/test_explorer_column_sort.py`, 9 tests, all passing. Full suite run twice back-to-back: 1172 passed both times, no regressions.

**Separately: re-syncing a stale local test checkout.** Gal reported 9 test failures on his own machine (`tests/test_add_logs.py`, `tests/test_search_service.py`, `tests/test_spark_log4j_slash_timestamp_format.py`) that do NOT reproduce against this project's own source tree -- confirmed directly: his checkout's `logscan_desktop_app/__init__.py` still read `__version__ = "4.9.118"`, but its `tests/test_add_logs.py`/`tests/test_search_service.py` were missing test fixes that were already made (and already verified passing, twice, full-suite) earlier in this same v4.9.118 work -- i.e. the v4.9.118 delivery he received was built from an older snapshot than what those fixes actually landed in, before this v4.9.120 zip. Every one of the 9 failures he saw is a genuinely already-fixed test in the current tree, not a new regression -- this build simply re-syncs his checkout with the correct, fully-fixed files (bundled together with US-79 above and the previously-held-back v4.9.119 US-78 fix below, since a partial re-sync would leave the same staleness risk). Re-running the full suite from this fresh copy should show 1172 passed, 0 failed.

## v4.9.119 -- US-78: plain domain-list files (e.g. zeus_dga_domains.log) are now detected and skipped cleanly, not imported as thousands of fake UNKNOWN-severity log lines (2026-09-02)

Gal, after US-78 was opened for `zeus_dga_domains.log` (a real, 31,000-
line Zeus/GameOver Zeus DGA threat-intel wordlist -- bare domain names,
one per line, no timestamp or severity concept anywhere in the format)
and presented with the real design question of whether to treat it like
a reference file or build active domain cross-referencing, gave a third,
clearer direction: **"reg. zeus files if its not logs please don't
parse it and skipp this file with message to the user."**

**Fix:** same "detect a real, mechanical, conservative content signal
and skip cleanly with a clear message" treatment as US-29's binary-file
detection (v4.9.110) -- a new `_looks_like_domain_list_content()` check
in `ingest_pipeline.py`, placed right after the binary check and before
the ordinary text-reading path. Content-shape-based, not filename-based
(same reasoning as US-29's own binary check): samples up to the first 50
non-blank lines, and only treats the file as a domain list if EVERY one
of them is a bare dotted-hostname token (`label.label...`, e.g.
`1aofh7lcccs3i1dud6zm1vc2qb9.com`) with nothing else on the line -- no
timestamp, no separator, no second token. Requiring every sampled line
to match with zero exceptions is what makes this a safe, conservative
signal: no real log format this app already supports has every single
line be nothing but a bare dotted hostname, so a genuine log file
(recognized or not) essentially cannot trigger a false positive. Fewer
than 10 non-blank lines available (too small a sample to be confident)
falls through to normal ingestion, unchanged.

A file matching this shape is skipped entirely -- zero records created,
same `IngestResult.error`-based messaging AddLogsView already shows for
a skipped binary file ("Couldn't add \<filename\>: This file looks like a
plain list of domain names (e.g. a threat-intel wordlist), not a log
file with timestamped events -- skipped rather than importing every
domain as an UNKNOWN-severity log line.").

**Test coverage:** `tests/test_domain_list_detection.py` (8 new tests,
including Gal's real uploaded file end-to-end) -- the real
`zeus_dga_domains1.txt`-shaped content is skipped cleanly; content-shape
detection works regardless of filename; a too-short sample and an
ordinary text log are both left completely unaffected; a file with even
one non-domain-shaped line among the sample is correctly NOT treated as
a domain list (the conservative "every line must match" guard); a
missing file still gets its own clear error, not a domain-list one.
Full suite run twice back-to-back, 0 regressions.

Full writeup: `claude/us-78-zeus-dga-domains-log-format-notes.md`.

**Test steps:**
1. `python -m pytest tests/test_domain_list_detection.py tests/test_binary_file_detection.py tests/test_ingest_pipeline.py tests/test_archive_ingest.py -v` -- all pass.
2. `python -m pytest -q` (full suite) -- run twice back-to-back, 0 regressions.
3. Manually: drag/browse a real domain-list file (e.g. Gal's
   `zeus_dga_domains1.txt`) into Add Logs -- confirm it's skipped with a
   clear status-bar message ("Couldn't add ... this file looks like a
   plain list of domain names...") instead of importing 31,000
   UNKNOWN-severity rows.
4. Manually: import an ordinary, already-supported log file -- confirm
   it's completely unaffected (imports normally, same as before this
   change).
5. Manually: import a real HDFS.npz (or any binary file) again --
   confirm it still gets the binary-file skip message specifically, not
   the new domain-list one (regression check for the check ordering).

## v4.9.118 -- US-77: Log Explorer's default "latest" view no longer floods with fabricated timestamps; US-74 follow-up: http.log's real UNKNOWN-severity root cause found and fixed (2026-09-02)

**US-77.** Gal, explicit report during a live multi-file bulk import:
"its seems that the search in log explorer doesn't work correctly. It
not return all latest stored loglines when the query line is * or
empty." Confirmed against his own real logscan.log (the no-filter
view's visible count stuck at 462-465 records while the true total grew
by 165,000+ during the same few minutes) and his own screenshot (the
visible rows were almost entirely "~ Inferred timestamp" noise).

**Root cause:** `normalizer.py`'s pre-existing `timestamp_fallback`
mechanism sets `timestamp` to ingestion wall-clock ("now") for any line
that fails to parse its own timestamp -- a blank line, a reference
file, or any currently-unsupported format (this session's live example:
Snort's `alert.full`, see US-76). Since a fabricated "now" is by
construction always the most recent value in the column, these rows
permanently won every `ORDER BY timestamp DESC` ranking added by US-72,
crowding out real content no matter how much of it was actually being
imported at the same time. Not a US-72 regression to revert -- sorting
by the log's own real event time remains correct for genuinely-parsed
content, per Gal's own explicit US-72 choice; the bug is narrower than
that.

Presented to Gal as a real design/UX tradeoff (same convention as
US-72 itself), three options. **Gal chose: "Exclude fallback rows from
ranking."**

**Fix:** a real, indexed `is_timestamp_fallback` column added to
`log_records` (same proven pattern as US-54's `is_reference_file`:
unconditional, cheap `ALTER TABLE` at `connect()`, with backfill and
index build both staying lazy in a new `ensure_timestamp_fallback_
index()`, kept in sync at insert time). Log Explorer's true no-filter
default view now excludes `is_timestamp_fallback = 1` rows from both
the ranked fetch and the true total; `records_for_detection()`
(Issues/Alert Center clustering) and `timestamps_for_volume()`
(Dashboard's volume/error-rate charts) get the same unconditional
exclusion, so a burst of unsupported-format noise can no longer fake a
volume spike or dominate issue clustering either.

**Deliberately narrow scope**, after an initial broader attempt caused
real regressions against already-shipped, already-tested behavior: the
exclusion applies ONLY to the true no-filter branch (severities/
sources/tags/since/until/query all empty) -- not to the below-cap
severity/source-filtered branch, the free-text search branch, or the
`severity:N/A OR severity:X` union-rewrite branch, since fallback rows
there are exactly what an explicit tag/severity lookup is asking for,
and excluding them upstream would have silently broken the existing
`hidden_by_default_count` "real 0 results vs. fully-hidden page"
honesty fix (2026-08-23) for `severity:N/A`-style queries. Fallback
rows remain fully reachable everywhere via the existing "Inferred
timestamp" tag checkbox.

**One disclosed, real consequence of Gal's own chosen option, not a
bug:** a file whose content is ENTIRELY unsupported-format/timestamp-
less (every line fails a native timestamp parse) now shows 0 rows in
Explorer's true default view, since there's no real content left in it
to rank above the fallback rows. The content stays fully stored and
fully reachable via the "Inferred timestamp" tag filter -- this is the
direct, expected shape of "exclude fallback rows from ranking" at the
extreme where ALL of a file's rows are fallback-tagged, not a partial
or silent loss.

**US-74 follow-up.** The original US-74 investigation (v4.9.117) tested
`http.log`'s existing `zeek_http_data_row` parser (US-63) against two
real samples that both happened to have only numeric `status_code`
values -- both matched fine, so the gap Gal was actually seeing wasn't
reproducible yet and was left open. Gal then uploaded the real file
(`http1.log`) alongside a fresh screenshot showing UNKNOWN `http.log`
rows whose Message column displayed raw, un-reconstructed tab-separated
data instead of a readable sentence -- meaning these specific rows were
failing format recognition ENTIRELY, not just landing on UNKNOWN
severity. Confirmed directly against the real file (60 real data rows,
still exactly the same 27 tab-separated fields as the already-supported
shape): one row has `status_code = "-"`, Zeek's own real "unset field"
marker, for a `GET` that never got any HTTP response at all. The
existing pattern required `status_code` to be `\d+`-only, so this ONE
field failing to match failed the WHOLE `$`-anchored line -- not just
UNKNOWN severity, the entire row fell through to
`format="unrecognized"` and rendered as raw tabs, exactly Gal's
screenshot. **Fixed:** widened `status_code` to `\d+|-`. Confirmed
against Gal's real file end-to-end: 60/60 data rows now parse as
`zeek_http_data_row` (0 fall through to unrecognized); the one real
`status_code = "-"` row stays UNKNOWN severity, deliberately not
guessed. **Open design question, flagged for Gal, not decided here:**
should a "no response at all" row map to something other than UNKNOWN
(e.g. WARN, since no response often signals a blocked/dropped
connection)?

**Test coverage:** `tests/test_timestamp_fallback_index.py` (6 new
tests), 5 new + 3 updated tests in `tests/test_search_service.py`, 3
UI-level Log Explorer tests updated (`tests/test_add_logs.py`,
`tests/test_spark_log4j_slash_timestamp_format.py`) to reflect the new
default-view behavior, and 2 new tests in
`tests/test_zeek_dns_http_files_notice_weird_log_format.py` for the
`http.log` fix. Full suite: **1155 passed, 0 regressions**, run twice
back-to-back.

Full writeups: `claude/us-77-explorer-latest-view-timestamp-fallback-flooding-notes.md`, `claude/us-74-app-stats-http-log-unknown-severity-notes.md`.

**Test steps:**
1. `python -m pytest tests/test_timestamp_fallback_index.py tests/test_search_service.py tests/test_zeek_dns_http_files_notice_weird_log_format.py -v` -- all pass.
2. `python -m pytest -q` (full suite) -- 1155 passed, run twice back-to-back.
3. Manually, during a live bulk import mixing real timestamped content
   with any unsupported/unrecognized-format files: confirm Log
   Explorer's default (no-filter) "latest" view shows genuinely recent,
   real content -- not stuck at a small, flat count while the true
   total keeps climbing.
4. Manually: check the "Inferred timestamp" tag filter in Log Explorer
   -- confirm fallback rows (blank lines, reference files, unsupported
   formats) are still fully visible there, just no longer dominating
   the default view.
5. Manually: import a real `http.log` (Zeek/Bro) containing at least
   one request with no HTTP response at all -- confirm that row now
   shows a readable message ("GET host/uri -> - - (0 bytes)") instead
   of a raw tab-separated string, with UNKNOWN severity (not guessed).
6. Manually: run a `severity:n/a or severity:unknown`-style query
   against a database with real `no_native_severity`/`blank_line`-
   tagged rows -- confirm the existing "Showing 0 of at least N" vs.
   "N hidden by default" distinction (US-55/2026-08-23 fix) still works
   correctly (regression check for the deliberately-narrowed US-77
   scope).

## v4.9.116 -- US-73 part 1+2: Log Explorer search and Alert Center evaluate are now genuinely non-blocking, no more nested-QEventLoop wait (2026-09-01)

**Pushed to Gal's device 2026-09-01**, same day, after a fresh real py-spy
dump showed his machine's main thread frozen inside the OLD, pre-fix
`_run_search_uninstrumented` (confirmed that method no longer exists in the
current code -- proof the dump was from the stale build still running
locally, not a new/different bug) while an ingest thread held a WAL
checkpoint lock. Gal confirmed the push ("Yes, push it now").

**Trigger:** after reviewing two more real py-spy dumps against the ongoing
US-72 WAL/lock-contention investigation (concluded: not a new bug, same
already-tracked cost class), Gal declined further investment in that
specific optimization question and instead named a broader, structural
goal: **"I think for now its ok, we just need to make the UI responsive
anytime with no relation to backend actions."** Asked how far to take that
(full async rewrite everywhere / pilot the worst offenders first / just add
visible progress feedback), Gal chose **"Pilot on the worst offenders
first"** -- Explorer search and Alert Center evaluate, the two call sites
that have caused every actual "Not Responding" freeze report in this
project's history, converted to true async, verified thoroughly, with the
remaining 7 identified blocking-wait sites (Explorer's context-lines/
distinct-sources fetches, Dashboard's `_rebuild()`, Issues' `_rebuild()`,
Alert Center's `_run_alert_action()`, the alert-rule-dialog save flow) left
untouched for a separate decision later.

**Root cause this whole design pattern shared:** throughout this codebase,
a view method that needed a background SQL result blocked the CALLING
method via a nested `QEventLoop` (`loop = QEventLoop(self); ...;
loop.exec()`) until the worker's signal fired and called `loop.quit()`.
This kept Qt's own event loop pumping -- repaints and input were never
starved, so Windows never marked the window "(Not Responding)" -- but the
method itself, and every caller of it, still didn't RETURN until the
background work actually finished. That's a real, different problem from
the freezes already fixed: a caller waiting on `_run_search()`/`_rebuild()`
has no way to do anything else (show its own progress feedback, respond to
a second user action, let a coalesced rerun happen without recursing) until
the wait is over, no matter how responsive the window looks while it waits.

**Fix, `explorer_view.py` (US-73 part 1):** `_run_search_uninstrumented()`
renamed to `_start_search()` and rewritten to genuinely non-blocking --
`SearchWorker`'s `finished_ok`/`query_error`/`error` signals now connect to
completion handlers (`_on_ok`/`_on_query_error`/`_on_error`) that call the
new shared `_finish_search()`, and `_start_search()` returns immediately
after `worker.start()`, exactly the fire-and-forget `worker.finished.
connect(worker.deleteLater)` idiom `add_logs_view.py`'s `IngestWorker` has
always used. `_run_search()` itself is now a short trigger method: starts
the search (or hands off to `_finish_search()` outright for the "nothing
selected"/`:memory:` cases) and returns, every time -- the old 2026-08-25
`while True:` loop (added specifically to stop a burst of filter changes
from stacking multiple live nested QEventLoops, a real py-spy dump once
caught SIX) is gone; there's no stack left for a rerun to pile onto, so
`_finish_search()` just calls `_run_search()` again for a queued
`_search_pending_rerun`, from a fresh Qt-signal-callback frame every time.
`_fetch_distinct_sources()`/`_context_lines_records()` were deliberately
NOT converted -- part of the deferred 7, still block via the original
nested-QEventLoop pattern.

**Correctness fix required by the conversion, `explorer_view.py`
`_render_detail_once()`'s `_detail_render_generation` guard:** the
2026-08-21 "stale context-lines render after a re-filter" fix relied on
`_populate_table()` bumping this counter, which only worked because
`_run_search()` used to block until `_populate_table()` had already run --
guaranteeing a re-filter triggered from inside a context-lines lookup's own
nested QEventLoop fully finished (bump included) before that lookup's stale
-render check could run. Once search became async, that ordering guarantee
broke: a fast context-lines lookup could finish, and its stale-render check
run, BEFORE the search it raced against ever reached `_populate_table()` --
confirmed by a real test failure (`test_row_click_still_in_flight_when_
results_are_refiltered_never_shows_stale_detail`) that reproduced exactly
this race once search went async. Fixed by ALSO bumping
`_detail_render_generation` in `_run_search()` itself, the instant a new
filter/search cycle is triggered (whether it starts immediately or only
lands later via `_search_pending_rerun`) -- makes an in-flight render stale
from the moment the user's intent changed, not from whenever new results
happen to land, closing the race regardless of which finishes first. The
original bump in `_populate_table()` stays too (redundant but harmless,
and still what clears a now-dropped `_pending_detail_row`).

**Fix, `alerts_view.py` (US-73 part 2):** the old `_rebuild()`'s `while
True:` loop (2026-08-25, same fix/same reasoning as Explorer's, added
after a py-spy dump caught this method one frame from Explorer's own
six-deep pileup) and `_fetch_live_evaluation()`'s nested-QEventLoop wait
are replaced by the same trigger/start/finish split: `_rebuild()` decides
what to do (render placeholder, consume a seed, defer via
`_rebuild_pending` if `_evaluating`/`_action_in_progress`, or call the new
`_start_evaluate()`) and always returns immediately; `_start_evaluate()`
kicks off `AlertsEvaluateWorker` (or runs the `:memory:` synchronous test
path) and returns; `_finish_evaluate()` is the shared completion path --
fires the (already-capped, see v4.9.114) OS notifications, renders the
lists, clears `self._evaluating`, and loops back into a fresh `_rebuild()`
if `_rebuild_pending` was set while it ran. Every existing reentrancy
guard -- `self._evaluating` (v4.9.37, stops a second concurrent
`AlertsEvaluateWorker` from ever starting and racing the first one's
writes), `self._action_in_progress` (v4.9.73, defers a rebuild while an
Acknowledge/Resolve action is in flight) -- is unchanged in what it
guards, only in how the method it guards waits (or, now, doesn't wait) for
the work it starts. **`_run_alert_action()` itself was NOT converted** --
part of the deferred 7; Alert Center's Acknowledge/Resolve click still
blocks the caller until the write actually completes, via the original
nested-QEventLoop pattern, and its `finally` block's `self._rebuild()`
call (draining a deferred rebuild) is now fire-and-forget rather than a
call that used to block the whole action handler until a live evaluate()
pass finished too.

**Test coverage:** `test_explorer_filters.py` -- 15 of 55 tests needed
updating for the new async completion timing (a new `_wait_for_search()`
helper, `qtbot.waitUntil(lambda: not explorer._search_in_flight, ...)`,
inserted between each test's trigger and its assertions on
`_rows`/`results_table`/`match_count_label`/etc.); one test whose entire
premise (counting Python call-stack depth to prove the old recursive-
rerun bug was fixed) is now structurally moot was replaced with two direct
tests of `_finish_search()`'s pending-rerun loop-back mechanism instead.
All 55 tests pass, confirmed stable across multiple consecutive runs.
`test_alerts_view.py` -- same shape, 15 of 48 tests needed a new
`_wait_for_rebuild()` helper (`qtbot.waitUntil(lambda: not view._
evaluating, ...)`), and the same stack-depth test was replaced with two
direct `_finish_evaluate()` pending-rebuild tests. All 48 tests pass,
confirmed stable across 5 consecutive runs. `search_worker.py`'s and
`alerts_evaluate_worker.py`'s module docstrings updated to describe the
new async consumption pattern -- neither worker's own code changed at all,
only how each is waited on.

**Full suite: 1113 passed, 0 regressions** (confirmed twice back-to-back,
~8m40s each run).

**Manual test steps:**
1. Run `pytest tests/test_explorer_filters.py -v` -- expect all 55 tests
   to PASS.
2. Run `pytest tests/test_alerts_view.py -v` -- expect all 48 tests to
   PASS.
3. Run the full suite, `pytest tests/ -q` -- expect **1113 passed, 0
   failed**.
4. Manually, against a large real database: type a broad query (e.g.
   `error or skybox`) into Log Explorer's search box and, WHILE it's still
   running, try scrolling the results table, resizing the window, or
   typing in the filter box -- confirm the window stays fully interactive
   (not just "not frozen", but genuinely responsive to new input) the
   whole time, and the "Searching…" indicator is replaced with real
   results once the query actually finishes.
5. Manually: click a row to open its Record Detail panel, then
   immediately change a filter (before the context-lines lookup for that
   row would have finished) -- confirm the panel never shows stale
   content for a row that's no longer in the current results (this is
   the exact race `_detail_render_generation`'s new earlier bump fixes).
6. Manually, during a large batch import (several files queued): watch
   Alert Center -- confirm the active/history lists keep updating live as
   each file's `resultsChanged` fires, with no UI freeze, and that
   clicking Acknowledge/Resolve on an alert still works normally
   throughout.
7. Manually: with Alert Center open and a live import running, click
   Acknowledge on one alert, then immediately click Resolve on a
   different one -- confirm both complete correctly and the lists end up
   showing the correct final state (this exercises
   `self._action_in_progress` still correctly deferring a reentrant
   evaluate pass under the new async wiring).

## v4.9.117 -- US-74/US-75: six more real log formats no longer show UNKNOWN severity (app_stats.log, smtp.log, ssh.log, tunnel.log, signatures.log, ftp.log) (2026-09-01)

**Not yet pushed to Gal's device** -- built, tested, and documented, awaiting
a fresh explicit go-ahead for this specific delivery (the v4.9.116 push
already consumed the prior one).

**Trigger (US-74):** a Log Explorer screenshot (v4.9.115) showing a query
`severity:unknown or severity:n/a or severity:trace or severity:error`
returning 16 matches, all UNKNOWN, all sourced from `app_stats.log` or
`http.log`. Per Gal: "Please open new US to add support for logs format
parsing of severities of app_stats.log and http.log."

**Trigger (US-75):** while investigating US-74, two batches of real Zeek
`.log.gz` files arrived with no accompanying text (smtp/signatures/tunnel/
ssl/ssh, then ssl/ssh/smtp/signatures/ftp/dns). Rather than silently fold
unrequested formats into US-74's scope, asked Gal directly whether to open
a separate US for the rest -- confirmed twice: "yes please open US for
every format that we don't support yet."

**Investigation, US-74:** `http.log` turned out to already be fully
supported (`zeek_http_data_row`, US-63) -- confirmed against two
independent real samples with varied real status codes (200/301/404/500/
302), both matching the existing 27-field pattern and existing
status-code-based severity mapping exactly. The real root cause of Gal's
own currently-loaded http.log rows showing UNKNOWN remains unresolved
(the newly-uploaded sample has different, older epoch timestamps than the
screenshot's UNKNOWN rows, so it can't be proven to be the same file) --
flagged for follow-up if Gal can share that specific file. `app_stats.log`
had no parser at all: confirmed via real, complete files
(`app_stats.log`/`app_stats1.log`, identical) to be Zeek/Bro 2.2's
`misc/app-stats` script output (`ts, ts_delta, app, uniq_hosts, hits,
bytes`), independently cross-confirmed via a real `loaded_scripts.log`
from the same capture listing the exact app-stats plugin set (facebook/
gmail/google/netflix/pandora/youtube).

**Investigation, US-75:** five more real, complete Zeek log files were
decompressed and read in full: `smtp.log` (25 fields, 194 rows), `ssh.log`
(15 fields, 7,143 rows), `tunnel.log` (8 fields, 280 rows),
`signatures.log` (11 fields, 1 row), `ftp.log` (19 fields, 5,796 rows).
Unlike every other Zeek format already supported, none of these five carry
the usual `#separator`/`#fields`/`#types` header/footer at all -- pure
tab-separated data rows only, confirmed against each complete real file.
Field names for all five come from Zeek's own documented, versioned
schema for this era (2012-2014, matching app_stats.log/loaded_scripts.log),
cross-checked field-by-field against real content (status/reply codes,
real command tokens, a real bool, a real enum) wherever a column's real
values could only make sense in one position.

**Real bug found and fixed, not just a missing format:** two of the five
new formats collided with existing, already-shipped Zeek patterns that
happen to share the same real field count and use fully generic groups --
`tunnel.log` (8 fields) with `zeek_modbus_data_row` (US-27, also 8), and
`ftp.log` (19 fields) with `zeek_ssl_data_row` (US-68, also 19). Confirmed
directly against Gal's complete real files: every real tunnel.log/ftp.log
row was being silently mis-matched as modbus/ssl before this fix. Fixed by
reordering the new, already-correctly-anchored `zeek_tunnel_data_row`/
`zeek_ftp_data_row` patterns ahead of `zeek_modbus_data_row` in
`LOG_FORMATS` -- deliberately without touching either already-shipped
pattern's own regex. Verified safe in both directions: every real
tunnel.log/ftp.log row now reaches its own new format, and every real
modbus.log/ssl.log row still correctly reaches its own original format (0
newly intercepted either way).

**Severity mappings added** (see `_vendored_parsers.py`'s and
`normalizer.py`'s own US-74/US-75 writeups for the full real-evidence
backing each):
- `app_stats.log`: always INFO -- a periodic traffic-volume tally, no
  success/failure concept exists in this format at all.
- `smtp.log`: `last_reply`'s leading SMTP reply code, same 2xx/4xx/5xx
  bucket shape as `http.log`'s `status_code` -- 2xx (real, evidenced:
  221/250) -> INFO, 4xx (documented, not yet evidenced in this real data)
  -> WARN, 5xx (real, evidenced: 502/503) -> ERROR.
- `ssh.log`: `status` -- "failure" (real, evidenced) -> WARN,
  "undetermined" (real, evidenced) and "success" (documented, not yet
  evidenced) -> INFO.
- `tunnel.log`: `action` -- "Tunnel::DISCOVER"/"Tunnel::CLOSE" (both real,
  evidenced) -> INFO, "Tunnel::EXPIRE" (documented, not yet evidenced) ->
  WARN.
- `signatures.log`: every row is, by definition, an already-matched
  signature (same "no truly-nothing-happened value" floor as
  `notice.log`) -- WARN floor for every `note` value, "Multiple_Sig_
  Responders" (documented, not yet evidenced) escalated to ERROR.
- `ftp.log`: `reply_code`, same bucket shape as smtp.log/http.log --
  2xx/3xx (real, evidenced: 200/226/227/230) -> INFO, 4xx (real,
  evidenced: 421) -> WARN, 5xx (real, evidenced: 500/530/550) -> ERROR.

**Test coverage:** two new test files, 26 new tests, all passing --
`tests/test_zeek_app_stats_log_format.py` (US-74) and
`tests/test_zeek_smtp_ssh_tunnel_signatures_ftp_log_format.py` (US-75,
including explicit regression tests confirming `modbus.log`/`ssl.log`
still parse correctly after the collision-reorder fix). Full suite: 1139
passed, 0 regressions, confirmed twice back-to-back.

**Test steps:**
1. `python -m pytest tests/test_zeek_app_stats_log_format.py tests/test_zeek_smtp_ssh_tunnel_signatures_ftp_log_format.py -v` -- all 26 pass.
2. `python -m pytest -q` (full suite) -- 1139 passed, run twice back-to-back.
3. Manually: import a real `app_stats.log` -- confirm every row shows
   severity INFO (not UNKNOWN) and a readable message ("app-stats google:
   1 hosts, 1 hits, 11330 bytes (interval=900.0s)").
4. Manually: import a real `smtp.log`/`ftp.log` -- confirm rows with a
   2xx/success reply show INFO, and rows with a 5xx/failure reply show
   ERROR.
5. Manually: import a real `tunnel.log` -- confirm DISCOVER/CLOSE rows
   show INFO, not UNKNOWN.
6. Manually: import a real `ssh.log` -- confirm "failure"-status rows show
   WARN and "undetermined"-status rows show INFO.
7. Manually: import a real `signatures.log` -- confirm the row shows WARN
   (or higher), never UNKNOWN, with the real `event_msg` visible in the
   message column.
8. Manually: re-import a real `modbus.log` and `ssl.log` (already-shipped
   formats) -- confirm both still parse and classify exactly as before
   (regression check for the collision-reorder fix).

## v4.9.115 -- US-72: Log Explorer's "latest 2000" default view now sorts by the log's own timestamp, not import time (2026-08-31)

**Pushed to Gal's device (`C:\Dev\Claude_Log_Scan_Project`) 2026-08-31**,
per his explicit "please update my env when the build is ready and
update me when its ready please" -- delivered together with v4.9.112
(QComboBox), v4.9.113 (US-70), and v4.9.114 (US-71) in one archive
covering the full current source tree (`logscan_desktop_app/`, `tests/`,
`docs/`, `README.md`, `requirements.txt`, `pytest.ini`), since all four
were already built/tested/documented and awaiting a single go-ahead.
Verified post-extraction: `__version__`/`__build_date__` read
`4.9.115`/`2026-08-31` in the extracted `logscan_desktop_app/__init__.py`
on his machine, the new `ORDER BY ... timestamp DESC` sites are present
in `search_service.py` (8 occurrences), `_MAX_OS_NOTIFICATIONS_PER_
REBUILD = 5` is present in `alerts_view.py`, and the new `QComboBox`
rules are present in `theme.py`.

Gal, explicit request, with real evidence: two of his own screenshots of
Log Explorer's default (no-filter) "show everything" view, taken minutes
apart during a bulk historical-import session, showed wildly different
result sets from two different eras (2015-12-13 vs 2016-10-06). **"Please
open new bug to fix search to be consistent and return always the latest
2000 logs lines."**

**Root cause, confirmed from the code and real evidence, not guessed:**
Log Explorer's default/search ordering has ALWAYS sorted by
`ingested_at` (the row's DB-insertion wall-clock time), never by the
log's own embedded `timestamp` (event time) -- a deliberate historical
design choice (see `schema.py`'s `_DDL` comment on the `ingested_at`
column). That choice went stale once `normalizer.py`'s `normalize()`
started always falling back to `timestamp = detected_at` (tagged
`"timestamp_fallback"`) when a line's own timestamp text doesn't parse --
`timestamp` is effectively never NULL for newly-ingested records anymore,
so there was no longer a good reason to prefer `ingested_at`. For a live
single-system tail, `ingested_at` ≈ `timestamp`, so this never showed up
in earlier testing -- but Gal's current workflow is bulk-importing dozens
of old historical HDFS sample files with unrelated embedded date ranges
(2015 vs 2016), so "latest 2000 by `ingested_at`" kept jumping to
whichever FILE was currently mid-import, regardless of what's actually
newest in the log content. Confirmed directly by correlating the two
screenshots' exact match counts (10,024,446 then 10,164,446) against
Gal's real `logscan.log`, whose `search:` lines straddle
`hadoop-hdfs-secondarynamenode-mesos-01.log` finishing ingestion.

**Performance verified, not assumed:** a 2M-row synthetic SQLite
benchmark confirmed `EXPLAIN QUERY PLAN` for `ORDER BY timestamp DESC
LIMIT 2000` (no WHERE) uses `idx_log_records_timestamp` and is exactly as
fast (~11ms) as the old `ingested_at` version -- no performance
regression. `time_bounds()` (the "Last 1 hour"/"Last 24 hours" presets,
pre-existing, unrelated to this fix) already sorts by `timestamp` for
exactly this same reason ("the histogram is about when things happened in
the logs, not when LogScan happened to read them") -- strong precedent
for this fix's direction.

Before implementing, since this is a real design/UX tradeoff (not an
unambiguous bug -- "latest" could reasonably mean either thing), Gal was
asked directly how "latest" should be defined; he chose **"Sort by the
log's own Timestamp"**.

**Fix, in `search_service.py`:** every "exact order" query path that
promises most-recent-first now sorts by `timestamp DESC` instead of
`ingested_at DESC`: `_search()`'s no-filter default branch, its below-cap
filtered branch, its free-text/window-function (`COUNT(*) OVER()`)
branch, `_union_severity_search()`'s below-cap fetch branch, and (for
consistency with what Log Explorer now shows) `records_for_detection()`
(Issues/Alert Center clustering) and `timestamps_for_volume()`
(Dashboard's volume/error-rate widgets) -- both already documented as
"same ordering as search()'s no-filter case". A new self-healing
`ensure_timestamp_index(self.store.connection)` call was added to each of
these three methods (mirroring the existing `ensure_absence_alert_index()`
self-heal pattern in `latest_ingested_at_by_source()`): `idx_log_records_
timestamp` is normally already built proactively at startup by
`StartupDetectionWorker`, but this guarantees a real index-driven sort
even on a search that runs before that background build finishes, or
against an older database file -- instead of silently falling back to a
full-table-scan-and-blocking-sort freeze, exactly the freeze-bug class
this whole area of the app has repeatedly hit.

**Deliberately NOT changed** (each for its own documented reason):
`_bounded_rows()` (the broad/capped-query approximate-recency path -- its
inner window bounds by `rowid DESC`, an ingestion-order proxy; changing
only its outer sort would be inconsistent without also redesigning the
inner window, and this is real, separate, deeper work, not started here);
`latest_ingested_at_by_source()` (US-16 Absence/silence alert rule --
semantically about real-world activity staleness, must stay
`ingested_at`-based); the retention/deletion age cutoff in `store.py`
(unrelated to search ordering).

7 new tests in `tests/test_search_service.py`, including one that
reproduces Gal's exact bug shape directly: a record with an OLDER
`timestamp` but NEWER `ingested_at` must NOT outrank one with a NEWER
`timestamp` but OLDER `ingested_at` -- checked across the unfiltered,
filtered, free-text, and union-severity-rewrite search paths, plus
`records_for_detection()` and `timestamps_for_volume()`, plus a dedicated
self-heal integration test confirming `_search()` actually builds the
index when missing and the query plan actually uses it. 4 pre-existing
tests that counted exact SQL statement counts via `set_trace_callback`
were updated to also exclude the new self-heal statements from that
count (the same treatment already given to FTS5's own internal
`"--"`-prefixed statements) -- they're testing "how many queries does
the search itself issue", not "did the self-heal check also run".

**Full suite: 1111 passed, 0 regressions** (confirmed twice back-to-back).
Version bumped to 4.9.115.

**Manual test steps:**
1. Run `pytest tests/test_search_service.py -v` -- expect all 132 tests
   to PASS, including the 7 new `..._logs_own_timestamp...`/
   `..._self_heal...` tests.
2. Run the full suite, `pytest tests/ -q` -- expect **1111 passed, 0
   failed**.
3. Manually: bulk-import several old historical log files with different
   embedded date ranges (e.g. a 2015 file and a 2016 file), letting them
   import one after another. With no filters applied, confirm Log
   Explorer's default view consistently shows the records with the
   NEWEST log-content timestamps first, regardless of which file most
   recently finished importing -- it should NOT jump between eras
   depending on import order/timing.
4. Manually: apply a severity filter (e.g. `severity:ERROR`) during the
   same kind of bulk import and confirm the filtered results are also
   ordered by the log's own timestamp, most recent first.
5. Manually: run a free-text search (e.g. a word that appears in both the
   2015 and 2016 files) and confirm the free-text results are also
   ordered by the log's own timestamp.
6. Manually: check Issues and the Overview Dashboard's "volume over
   time"/"error rate trend" widgets after the same bulk import -- confirm
   they're consistent with what Log Explorer now shows (most-recent-by-
   log-content-timestamp), not still jumping around by import order.
7. Manually: confirm the "Last 1 hour"/"Last 24 hours"/"Last 7 days" time
   presets still work exactly as before (unrelated to this fix,
   unaffected).

## v4.9.114 -- Alert Center UI freeze, part 3: a burst of new alerts fired an unbounded storm of native OS toast notifications (2026-08-31)

**Pushed to Gal's device 2026-08-31**, delivered together with
v4.9.112/113/115 in one archive once he gave the go-ahead -- see
v4.9.115's own entry above for the delivery/verification details.

Gal, mid-session, unprompted: a real screenshot, "LogScan v4.9.111 (Not
Responding)", "Issues (5985)", "Alert Center (466)", plus a real
`py-spy dump --pid`. The MAIN thread (not a background worker) was caught
stuck at:
```
notify_alert (notifications.py:115)
<- _rebuild (alerts_view.py:469)
<- add_result (ingested_store.py:77)
<- _finish_file (add_logs_view.py:693)
<- _on_worker_finished (add_logs_view.py:479)
```

**Root cause, confirmed from the code:** `notifications.py`'s
`notify_alert()` calls `QSystemTrayIcon.showMessage()` -- a real,
synchronous call into the Windows shell's native toast-notification API,
despite its "fire and forget"-sounding name; there is no async path here
at all. `alerts_view.py`'s `_rebuild()` had a `for alert in newly_created:
notify_alert(...)` loop with NO cap, and `alert_service.py`'s
`_evaluate_new_error_type()` creates one new alert per distinct US-09
clustering signature that's never alerted before, ALSO with no cap of its
own -- so the first New-Error-Type evaluation against a big, freshly
imported batch with many distinct error signatures (exactly what Gal's
real "Issues (5985)" count shows) can hand this loop hundreds of alerts
at once. Hundreds of consecutive synchronous native OS calls on the main
thread, with no `processEvents()` anywhere in between to let Windows'
event loop breathe, is a real, sustained freeze -- matching the evidence
precisely (the background ingest worker thread was independently caught
idle in the very same dump, blocked behind the same main-thread
monopoly).

This is the THIRD, separate Alert Center freeze root cause found this way
in this codebase (see the two already-documented ones directly above
`_MAX_OS_NOTIFICATIONS_PER_REBUILD`'s own comment in `alerts_view.py`:
the 2026-08-23 unbounded-widget-rendering fix, and this project's
long-running Absence-rule query series) -- each a genuinely different
mechanism behind the same "(Not Responding)" symptom, not a repeat of an
old bug.

**Fix:** new `_MAX_OS_NOTIFICATIONS_PER_REBUILD = 5` in `alerts_view.py`.
`_rebuild()` now fires at most 5 individual native toasts per evaluate()
cycle, plus exactly one extra summary toast ("More new alerts -- N more
new alert(s) were created -- see Alert Center for the full list.") when
the burst was larger, and logs a WARNING with the real numbers. This
changes NOTHING about which alerts exist or are shown in-app --
`_render_lists()`, called right after this loop, still renders every real
alert exactly as before (Alert Center's header count is still the real
total); only how many separate native OS popups fire in one burst is
bounded. 5 chosen deliberately low: nobody reads more than a handful of
popup toasts appearing back to back anyway, so this is not a meaningful
loss of the notification feature's real purpose.

5 new tests in `tests/test_alerts_view.py` (a monkeypatched
`alert_service.evaluate()` simulates the burst directly, rather than
constructing hundreds of real distinct clustering signatures): a 300-alert
burst caps at exactly 5 individual + 1 summary toast (never 300 real
native calls), the exact-boundary case (exactly 5 new alerts) fires no
summary at all, a small burst well under the cap still notifies every
alert individually with no summary, and the warning log line fires with
the real counts. **Full suite: 1104 passed, 0 regressions.** Version
bumped to 4.9.114.

**Manual test steps:**
1. Run `pytest tests/test_alerts_view.py -v` -- expect all 47 tests to
   PASS, including the 5 new `..._notifications...`/`..._burst...` tests.
2. Run the full suite, `pytest tests/ -q` -- expect **1104 passed, 0
   failed**.
3. Manually, on Windows with a real system tray available: import a large
   batch of files with many distinct new error signatures (enough to
   trigger the New Error Type rule for well over 5 of them at once) --
   confirm the app stays fully responsive throughout (no "(Not
   Responding)" in the title bar), you see at most a handful of
   individual toast popups plus one "More new alerts" summary toast, and
   Alert Center's own list still shows every one of the real new alerts
   (the cap only affects OS popups, never the in-app list).
4. Manually: check `logscan.log` after such an import for a line like
   `Alerts: N new alert(s) created in one evaluate() cycle -- capped
   native OS notifications at 5, M more suppressed` -- confirm the
   numbers match what actually happened.
5. Manually: import a file that creates only 1-4 new alerts (a small,
   normal case) -- confirm every one still gets its own individual toast
   and there is no "More new alerts" summary toast (nothing was actually
   suppressed).

## v4.9.113 -- US-70: cross-path duplicate CONTENT detection, with an interactive per-file prompt (2026-08-31)

**Pushed to Gal's device 2026-08-31**, delivered together with
v4.9.112/114/115 in one archive once he gave the go-ahead -- see
v4.9.115's own entry above for the delivery/verification details.

Per Gal, testing v4.9.111 by dropping a batch of his own real sample
files: "Please open a bug for fixing duplications files parsing when the
same file import from different path logscan reimport and reparse it."
Backed by a real `logscan.log` and Add Logs screenshot showing two real
pairs imported minutes apart, each with identical byte size and record
count: `network_log_samples.txt`/`network_log_samples (1).txt` (1367
bytes, 16 records each) and `abnormal_label.txt`/`abnormal_label(1).txt`
(2265 bytes, 76 records each) -- the classic Windows/browser "keep both"
duplicate-download naming pattern, each parsed completely independently.

**Confirmed as a distinct bug from the already-resolved US-64** (the SAME
physical file reached via two differently-*spelled* paths to the
identical location -- fixed by `_fingerprint_key()` path normalization).
This is two genuinely different path strings, once normalized, that
happen to hold identical bytes -- nothing in the codebase had ever
compared file content ACROSS two different paths; both the skip-unchanged
check (keyed on path) and the per-record id (`file_path` baked directly
in) treat "source identity" as "path identity."

**Scope, confirmed directly with Gal** (three questions, plus one
follow-up): (1) match on an exact whole-file content hash (reusing the
existing `hash_file_contents()`); (2) once found, ASK the user every time
via a real interactive prompt -- never silently skip, never silently
import; (3) the match must also require the same size and the same base
name -- loosened, per Gal's explicit follow-up answer, to ignore a
Windows/browser " (1)"/"(1)"-style duplicate-download suffix, since a
literal exact-filename requirement would have missed both of his own real
examples.

**Implementation:** `search_service.py` gets `_normalized_basename()`
(strips a trailing " (1)"/"(1)"-style suffix before comparing names) and
two new `SearchService` methods, deliberately split cheap-first:
`find_cross_path_duplicate_candidates()` is a pure SQL lookup against the
existing `ingested_files` table (same size, same normalized base name, a
different path, a recorded content hash) that never touches the new
file's own bytes -- so it costs nothing extra for the common case of no
match at all. `find_cross_path_duplicate()` only pays the real cost of
hashing the new file when a plausible candidate already exists, then
confirms with an exact hash comparison before ever reporting a duplicate.
`add_logs_view.py`'s `ingest_paths()` calls this right after the existing
same-path skip-unchanged check; on a real cross-path match, a
`QMessageBox.question()` prompt (same established pattern as
`alert_rules_dialog.py`'s delete confirmation) names both files and asks
before queuing -- Yes imports it normally, No skips it with a visible
"duplicate content of \<other file\>" recent-list entry, exactly
mirroring the existing already-imported skip UX.

16 new tests: 11 in `tests/test_search_service.py` (the cheap-candidates
lookup in isolation -- size/name/hash-presence/self-exclusion filtering,
all pure SQL, no real files needed -- plus full real-file round trips:
matches confirmed via real content hashing, both real duplicate-suffix
shapes from Gal's own examples, a same-size/same-name-but-genuinely-
different-content false positive correctly rejected, and an unreadable
source file safely treated as "can't verify, don't flag"), 5 in
`tests/test_add_logs.py` (the real UI wiring end to end: the prompt fires
exactly once for a real cross-path duplicate, Yes imports it and its
records really land in `SearchService`, No skips it with the expected
recent-list entry, two genuinely unrelated files never trigger the
prompt at all, and -- the real false-positive this design specifically
guards against -- same size and same base name but genuinely different
content also never triggers it). **Full suite: 1104 passed, 0
regressions** (search_service + add_logs new tests run standalone first,
then the full suite). Version bumped to 4.9.113.

**Manual test steps:**
1. Run `pytest tests/test_search_service.py -k cross_path_duplicate -v`
   -- expect all 11 tests to PASS.
2. Run `pytest tests/test_add_logs.py -k duplicate -v` -- expect all 5
   tests to PASS (note: the "same name and size but different content"
   test doesn't match `-k duplicate` by name -- run
   `pytest tests/test_add_logs.py -v` for the full file if you want to
   confirm that one specifically too).
3. Run the full suite, `pytest tests/ -q` -- expect **1104 passed, 0
   failed**.
4. Manually: import a real file via Add Logs, let it finish, then save a
   COPY of that exact same file under a different name in the same or a
   different folder (or use Windows' own "Save As" / a browser's "keep
   both" \" (1)\" download) and drop that copy into Add Logs -- confirm a
   dialog appears naming both files and asking whether to import it
   anyway.
5. Manually: click "No" on that dialog -- confirm the file is skipped, no
   new records appear in Log Explorer for it, and the recent list shows a
   "duplicate content of \<original filename\>" entry for it.
6. Manually: repeat step 4, but click "Yes" this time -- confirm the file
   imports completely normally, its records DO appear in Log Explorer
   (imported twice, as explicitly requested).
7. Manually: drop two genuinely different, unrelated files -- confirm
   neither ever triggers this dialog.

## v4.9.112 -- QComboBox (Time range preset, Alert rule type) rendered with a near-black popup background (2026-08-31)

**Pushed to Gal's device 2026-08-31**, delivered together with
v4.9.113/114/115 in one archive once he gave the go-ahead -- see
v4.9.115's own entry above for the delivery/verification details.

Per Gal, with a real screenshot of Log Explorer's "Time range" preset
dropdown (a `QComboBox`) open: "Please open new bug to fix the black
background in the date and time picker" -- the popup listing "All
time"/"Last 1 hour"/"Last 24 hours"/"Last 7 days" rendered on a
near-black background with barely-visible text.

**Root cause, confirmed from the code:** the exact same bug class this
file has already hit and fixed for QLineEdit, QScrollArea,
QTableCornerButton, QScrollBar, QDialog, and QSplitter -- an unstyled
Qt widget silently falls back to the OS/Qt default dark palette instead
of this app's light theme. `theme.py`'s `build_stylesheet()` had never
included a `QComboBox` rule at all. `grep` confirms exactly two real
`QComboBox` widgets exist anywhere in the app: `explorer_view.py`'s
`time_preset_combo` (the one in Gal's screenshot) and
`alert_rules_dialog.py`'s `type_combo` -- both share this one app-wide
stylesheet rule, so neither needed its own separate fix.

**Fix, with one extra technical wrinkle beyond the usual pattern:** a
`QComboBox`'s open popup is a genuinely separate top-level Qt widget,
not a plain stylesheet-inheriting child of the closed box -- styling
only the closed box (as a first attempt easily could) would have left
the actual reported bug (the open dropdown) exactly as black as before.
The fix adds two rule blocks: `QComboBox { ... }` for the closed box
(white background, dark text, themed border/focus/disabled states) and
a separate `QComboBox QAbstractItemView { ... }` selector specifically
for the popup list (white background, dark text, the theme's light
selection-highlight color) -- both wired to the same `ACCENT` constant
every other themed control already uses.

5 new tests in `tests/test_theme.py`, including
`test_combobox_popup_is_styled_via_its_own_selector`, which asserts the
`QComboBox QAbstractItemView` selector specifically is present (not
just `QComboBox {`) -- the actual regression this bug was about, so a
future edit can't silently drop the popup-specific rule and reintroduce
this exact bug while the closed box still looks fine. **1084 tests
total, 0 regressions** (full suite re-run clean).

**Manual test steps:**
1. Run `pytest tests/test_theme.py -v` -- expect all 5 tests to PASS.
2. Run the full suite, `pytest tests/ -q` -- expect **1084 passed, 0
   failed**.
3. Manually: open Log Explorer, click the "Time range" preset dropdown
   -- confirm the open popup shows a white background with dark,
   readable text for every option, not a near-black background.
4. Manually: open Alert Center -> the rule-creation dialog -> the rule
   type dropdown -- confirm the same (this widget shares the identical
   fix, so it should never have shown the bug visibly, but confirm
   anyway since it's the second real instance in the app).
5. Manually: change the app's font scale (A-/A+ in Settings, if
   available) and re-check both dropdowns -- confirm the fix holds at
   every scale, not just the default.

## v4.9.111 -- Alert Center UI freeze, part 2: the batched Absence-rule query itself needed a covering index (2026-08-31)

**Pushed to Gal's device and verified there** (delivered together with
v4.9.108-110 below in one v4.9.111 build, per his "please update my env
and update when its ready"). His own follow-up `py-spy dump` + real
`logscan.log` confirmed the fix working: `latest_ingested_at_by_source`
dropped from 149.839s to 2.3-2.6s on his real database.

v4.9.105 fixed the Absence/silence alert rule's N+1 query pattern (~1000
sequential per-source queries collapsed into one batched `GROUP BY
source` query). That fix was already on Gal's machine. He then sent a
SECOND real `py-spy dump --pid` (twice, a few minutes apart -- the first
showing the evaluation thread `(idle)` inside
`latest_ingested_at_by_source`, the second showing it `(active)` at the
exact same line) plus a fresh `logscan.log`, all pointing at the same
place.

**Root cause (from the real logscan.log):** `latest_ingested_at_by_
source: 35 sources in 149.839s`, immediately followed by
`AlertsEvaluateWorker: computed evaluate() in 186.283s` -- with NO
concurrent ingest running at the time (confirmed: no `add_records`
activity logged in the surrounding several minutes), so this was not
lock contention, it was the single batched query itself being slow
against his real ~6.8 million row table. Confirmed via `EXPLAIN QUERY
PLAN` against a synthetic 3-million-row/35-source table built to the
same shape: the existing `idx_log_records_source` index lets SQLite
group by source without a separate sort, but `ingested_at` isn't in that
index, so computing `MAX(ingested_at)` per group still needs a real
table-row lookup for every row -- scattered, not sequential, disk
access.

**Fix:** new `ensure_absence_alert_index()` (`_vendored_storage/
schema.py`) lazily builds a genuine covering index,
`idx_log_records_source_ingested` on `(source, ingested_at)`, the same
"never build a new index synchronously on the startup path" pattern as
`idx_log_records_timestamp`/`idx_log_records_source_line` before it --
built once, off the main thread, from `StartupDetectionWorker.run()`,
plus defensively/self-healing from `latest_ingested_at_by_source()`
itself. With the covering index, the same query plans as `SCAN
log_records USING COVERING INDEX idx_log_records_source_ingested` --
SQLite answers it entirely from the index, never touching the
`log_records` table. Measured directly against the synthetic table:
**3.151s before this index vs. 0.275s after (11.4x faster) in this
sandbox alone** -- Gal's real machine, where the "before" cost was
already 149.839s against a smaller table than his current one, stands
to gain considerably more (this project's own recurring pattern: a
sandbox SSD benchmark undersells the real disk-I/O savings on Gal's
actual machine).

6 new tests in `tests/test_absence_alert_index_lazy_build.py`: the index
is never built by a plain `connect()`, `ensure_absence_alert_index()`
builds it when missing, a second call is a cheap no-op (no re-issued
`CREATE INDEX`), `EXPLAIN QUERY PLAN` confirms it's used as a genuine
COVERING index (not just used), `latest_ingested_at_by_source()`
self-heals by building the index itself if `StartupDetectionWorker`
hasn't run yet, and a real-ingestion correctness check confirms the
index changes nothing about the actual answer. **1079 tests total, 0
regressions** (full suite re-run clean).

**Manual test steps:**
1. Run `pytest tests/test_absence_alert_index_lazy_build.py -v` --
   expect all 6 tests to PASS.
2. Run the full suite, `pytest tests/ -q` -- expect **1079 passed, 0
   failed**.
3. Manually, on a large existing database: delete/rename the `.db` file
   so this is a fresh install, launch the app, wait for startup to
   finish, then check the log for `ensure_absence_alert_index: built
   idx_log_records_source_ingested in <N>s` -- confirm it appears once,
   during startup (background thread), not later during an alert
   evaluation cycle.
4. Manually: with an Absence rule configured (no specific source) and a
   large database already ingested, trigger an evaluation cycle (import
   any new file) and check the log for `AlertsEvaluateWorker: computed
   evaluate()` -- confirm it completes in well under a second once the
   index exists, not the 150-200+ seconds seen before this fix.
5. Manually, if `py-spy` is available: capture `py-spy dump --pid
   <logscan pid>` while an evaluation cycle is running against a large
   database -- confirm no thread is stuck inside
   `latest_ingested_at_by_source`.

## v4.9.110 -- HDFS.npz (and other binary files) now detected and skipped cleanly instead of force-decoded into garbled records (2026-08-31)

**Pushed to Gal's device and verified there** (delivered as part of the
v4.9.111 build).

Gal's Log Explorer showed a real HDFS.npz (a numpy `.npz` archive --
genuinely binary content) force-decoded into garbled pseudo-text rows.
His own real `logscan.log` for that import showed: `Ingest starting:
.../HDFS.npz (52907681 bytes)` -> `skipping one unstorable record ...
Python int too large to convert to SQLite INTEGER` -> `retag_source_as_
reference_file: tagged 11 row(s) for source='.../HDFS.npz'` -> `Import
finished: .../HDFS.npz -- 12 records in 0.04s (1 warnings)`.

**Root cause:** `watcher.py`'s file reader always opens every file as
text -- there was no earlier "is this even text?" check anywhere in the
pipeline, so a genuinely binary file gets decoded with UTF-8 replacement
characters and its bytes get force-parsed as if they were log lines. One
of the resulting "records" silently failed to store from an integer too
large for SQLite, out of what was really raw binary bytes misread as a
number.

**Fix, per Gal's own explicit choice ("Detect and skip cleanly
(recommended)"):** new `_looks_like_binary_content()`
(`ingest_pipeline.py`) sniffs the first 8KB of a file for a NUL byte --
the same real, mechanical signal `git`/`grep -I` use to call content
binary -- wired into `ingest_file()` right after the archive/JSON-bundle/
CSV-bundle dispatch checks (so real `.zip`/`.tar.gz`/`.gz` archives,
whose own compressed bytes routinely contain NUL bytes too, still route
correctly and are never wrongly skipped). A file that sniffs as binary
is now skipped with a clear, explained error instead of producing any
garbled or silently-dropped records.

11 new tests in `tests/test_binary_file_detection.py`. Fixing this also
exposed and fixed a real regression in a pre-existing test,
`test_ingest_file_survives_a_transient_readline_oserror`
(`tests/test_ingest_pipeline.py`): the new sniff's own `open()` call was
intercepted by that test's `builtins.open` monkeypatch (built only to
intercept `readline()` calls, not a context-manager-compatible open),
first raising a `TypeError`, then -- after widening the sniff's
exception handling -- silently consuming the test's "wrap only the
first open()" bookkeeping before the real read ever ran. Fixed by
widening `_looks_like_binary_content()`'s exception handling to `except
Exception:` and rewriting the test's flakiness trigger from "first
open() of this path" to "first real readline() call for this path".
**1073 tests total at this point in the sequence.**

**Manual test steps:**
1. Run `pytest tests/test_binary_file_detection.py tests/test_ingest_pipeline.py -v`
   -- expect all tests in both files to PASS.
2. Run the full suite, `pytest tests/ -q` -- expect 0 regressions.
3. Manually: add a real binary file (a `.npz`, image, or any file with a
   NUL byte near the start) via Add Logs -- confirm it's reported as
   skipped with a clear "looks like binary content" message, and that
   zero garbled records appear in Log Explorer for that source.
4. Manually: add a real `.zip`/`.tar.gz`/`.gz` archive containing real
   text logs -- confirm it still imports normally (this fix must never
   affect real supported archives).

## v4.9.109 -- reference_file_sources streaming ingestion fix: unrecognized archive/bundle members now correctly retagged (2026-08-31)

**Pushed to Gal's device and verified there** (delivered as part of the
v4.9.111 build).

**Root cause:** in `archive_ingest.py`/`json_bundle_ingest.py`/
`csv_bundle_ingest.py`'s streaming (`on_chunk`-driven) member loops,
`member_result.reference_file_sources` was populated from `first_source`
-- a plain string captured in `ingest_pipeline.py`'s
`_ingest_file_streaming()` BEFORE the caller's own per-chunk source
rewrite ever runs -- so it always held the ephemeral temp-extraction
path rather than the stable `<archive path>/<member>` (or `<archive
path>::<member>`) identity the member's actually-stored records use.
This made `SearchService.retag_source_as_reference_file()` always match
0 rows for a fully-unrecognized archive/bundle member (e.g. a real
README.md inside a zip) -- it silently failed to tag it, every time.

**Fix:** new `_rewrite_reference_file_sources_for_member()` helper
(same shape in all three files) rewrites `reference_file_sources` to the
same stable identity the member's own records already use, before
extending the accumulated list, for the streaming branch specifically.

9 new tests (3 each in `tests/test_archive_ingest.py`,
`tests/test_json_bundle_ingest.py`, `tests/test_csv_bundle_ingest.py`'s
new `TestReferenceFileSourcesStreamingFix` classes) -- verified these
tests actually catch the bug via a deliberate revert-then-restore cycle
(2 of 3 failed against the reverted code with the exact expected
ephemeral-tmp-path mismatch, then passed again once restored).

**Manual test steps:**
1. Run `pytest tests/test_archive_ingest.py tests/test_json_bundle_ingest.py tests/test_csv_bundle_ingest.py -v`
   -- expect all tests in all three files to PASS.
2. Run the full suite, `pytest tests/ -q` -- expect 0 regressions.
3. Manually: add a `.zip`/JSON bundle/CSV bundle containing one member
   in an unrecognized format (e.g. a plain README.md or prose notes
   file) via Add Logs, using a file large enough to trigger streaming
   ingestion -- confirm that member's records show the `reference_file`
   tag in Log Explorer, same as a non-streamed (small) unrecognized
   member already did.

## v4.9.108 -- hdfs_block_anomaly_label: dedicated test coverage added (2026-08-31)

**Pushed to Gal's device and verified there** (delivered as part of the
v4.9.111 build; test-only change, no production code modified).

Real evidence: Gal's uploaded `anomaly_label.csv` (575,062 lines, CRLF
line endings, 16,838 real "Anomaly" rows, 558,223 real "Normal" rows,
header `BlockId,Label`) -- the `hdfs_block_anomaly_label` format/
severity/message logic was already correctly in place from earlier work
(Normal -> INFO, Anomaly -> WARN), but had no dedicated test file of its
own.

12 new tests in `tests/test_hdfs_block_anomaly_label_format.py`, built
directly from the real file's own header and CRLF line endings (not
guessed): no record dropped, header stays unrecognized, data rows
recognized, Normal -> INFO, Anomaly -> WARN (two independent real
samples), message reconstruction, no-timestamp fallback, the file is no
longer 100% `reference_file`-tagged, positive block IDs also match,
malformed label/block-id stay unrecognized without crashing.

**Manual test steps:**
1. Run `pytest tests/test_hdfs_block_anomaly_label_format.py -v` --
   expect all 12 tests to PASS.
2. Run the full suite, `pytest tests/ -q` -- expect 0 regressions.

## v4.9.107 -- Zeek/Bro loaded_scripts.log severity support (2026-08-31)

Gal's Log Explorer showed real `loaded_scripts.log` rows (a real Bro 2.2
loaded-scripts capture, script paths under
`/usr/local/Cellar/bro/2.2/share/bro/...`) stuck at severity UNKNOWN,
highlighted yellow in a screenshot, alongside: "Please add US to add
support in loaded_scripts.log files."

**Root cause:** `loaded_scripts.log` is a Zeek/Bro self-describing TSV
log (same `#separator`/`#fields`/`#types`/etc. header framework as
conn.log/modbus.log/dns.log, already handled since US-27/US-68's
`zeek_modbus_meta_line`, which matches any of the 9 known directive
keywords regardless of the real `#path` value -- confirmed directly:
loaded_scripts.log's own header/footer lines already matched it before
this fix, with no changes needed there). The gap was the DATA rows:
`loaded_scripts.log` has only one real column (`#fields name`, a bare,
sometimes-indented script file path) -- no tab-separated columns at all
-- so none of the existing Zeek data-row patterns (all of which require
literal `\t` characters) could ever match it. Every real row was
falling straight through to `format="unrecognized"`/`severity=UNKNOWN`.

**Real evidence:** Gal's own real `loaded_scripts.log` (259 total
lines). Verified against the COMPLETE real file: 250 real data rows, 0
exceptions -- every single one ends in `.bro`, every one starts with
either `/` directly or 2/4/6/8/10 literal leading space characters
(confirmed via `cat -A`: real spaces, not tabs) then `/` -- Zeek's own
indentation convention for showing a script's position in the `@load`
dependency chain. 0 tabs, 0 blank lines anywhere in the 250 data rows.

**Fix:** new `zeek_loaded_scripts_data_row` format
(`_vendored_parsers.py`), scoped specifically to an (optionally
indented) absolute path ending in `.bro` -- not a bare "any indented
line" catch-all, so it can't accidentally swallow an unrelated indented
line in some other log file. Only `.bro` is evidenced (this is a real
Bro 2.2 capture, predating the Bro->Zeek rename); newer Zeek's
`.zeek`-suffixed scripts are explicitly NOT covered yet, same
"don't guess past what's evidenced" precedent as this file's other
not-yet-evidenced severity levels -- flagged to extend if/when Gal has
a real newer-Zeek sample.

- **Message:** no free-text message field (just the one bare path
  column) -- `normalizer.py` builds a clean `"Loaded script: <path>"`
  message, with the real indentation Zeek encoded surfaced as
  `(depth=N)` rather than shown as raw leading whitespace or dropped.
- **Severity:** Zeek has no severity concept for this log type at all --
  no `level` group, and unlike this app's other Zeek formats there's no
  other real field to derive one from either. A script's mere presence
  in this file IS the entire signal, and it only ever means
  "successfully loaded" -- same "unconditionally, safely inferable from
  the format alone, not itself an error condition" reasoning already
  established for `yarn_system_time_sync_note`'s own unconditional INFO
  fallback. Every real row becomes INFO, never derived from message
  content.

Verified against the real pipeline before writing any test: all 9 real
header/footer lines already matched `zeek_modbus_meta_line` (honestly
UNKNOWN, unchanged); all 250 real data rows were confirmed UNMATCHED
(`unrecognized`/UNKNOWN) before the fix, and correctly matched
`zeek_loaded_scripts_data_row`/INFO after it -- re-run against Gal's
real uploaded file post-fix: 250/250 data rows now INFO, 9/9 meta lines
still honestly UNKNOWN, 0 records dropped.

11 new tests in `tests/test_zeek_loaded_scripts_log_format.py`. **1041
tests total.**

**Manual test steps:**
1. Run `pytest tests/test_zeek_loaded_scripts_log_format.py -v` --
   expect all 11 tests to PASS.
2. Run the full suite, `pytest tests/ -q` -- expect **1041 passed, 0
   failed, 0 regressions**.
3. Manually: add a real `loaded_scripts.log` file (a Zeek/Bro
   loaded-scripts capture) as a log source -- confirm every script-path
   row shows format `zeek_loaded_scripts_data_row` with severity
   `INFO` (never `UNKNOWN`), and its Message column reads
   `Loaded script: <path>` (with `(depth=N)` for indented/nested
   scripts), not raw tab/whitespace-cluttered text.
4. Manually: confirm the file's own 9 `#`-prefixed header/footer lines
   (`#separator`/`#path`/`#fields`/etc.) still show format
   `zeek_modbus_meta_line` with severity `UNKNOWN` -- this is honest
   and expected (pure structural metadata, not a real log event), not a
   regression.

## v4.9.106 -- HDFS datanode/namenode log severity support extended to two more real timestamp-prefix shapes, plus a startup-banner continuation fix (2026-08-31)

Gal asked to open a bug for HDFS `datanode_mesos`-style lines showing no
severity, then pasted two large real samples directly: a classic Hadoop
`StringUtils.startupShutdownMessage()` DataNode startup banner plus many
`TIMESTAMP INFO logger: message` operational lines (block reports,
`FsDatasetAsyncDiskService: Deleted ...`, etc.), all with a real
ISO-timestamp-with-millis prefix and NO process-id field.

**Root cause:** the existing `hdfs_datanode_namenode_log` format
(US-61) requires a fixed `YYMMDD HHMMSS PID` prefix before
`LEVEL logger: message`. Two real shapes in Gal's data don't have that:
(1) a Mesos-style HDFS line with NO timestamp/pid prefix at all, just
`LEVEL logger: message`; (2) the newer HDFS V2 ISO-timestamp style
(`2015-12-03 14:37:47,611 INFO logger: message`), also with no
`PID` field. Neither could ever match the existing pattern, so every
real line fell through to `unrecognized`/UNKNOWN.

**Fix, two parts:**
1. `hdfs_datanode_namenode_log`'s regex now makes the entire
   `timestamp`+`pid` prefix OPTIONAL AS A UNIT (not just each field
   independently) -- covers the real Mesos-style no-prefix shape.
2. A new sibling format, `hdfs_v2_log4j_style_no_thread`, covers the
   ISO-timestamp-with-millis shape. **Not folded into the existing
   pattern** -- an early attempt to widen `hdfs_datanode_namenode_log`'s
   own regex passed isolated regex tests but FAILED against the real
   `ingest_file()` pipeline: an earlier, more generic catch-all pattern
   already in `LOG_FORMATS` (`skybox_timestamp_msg`) was claiming these
   lines first, list-order-first-match-wins (confirmed directly: a
   reproduction against the real pipeline showed
   `format=skybox_timestamp_msg, severity=UNKNOWN` for these lines
   before the fix). Same "place a new, more-specific format EARLIER in
   the list rather than widen an existing pattern" precedent already
   established in this file for `zookeeper_dash_level_bracket_context`
   and `spark_log4j_slash_timestamp_format`.
3. The real `StringUtils.startupShutdownMessage()` banner
   (`/****.../`, `STARTUP_MSG:   ...`, `****.../`) now folds into ONE
   logical multiline record instead of fragmenting into several bogus
   standalone ones -- 3 new entries in `parser_layer.py`'s
   `_CONTINUATION_PATTERNS` whitelist, same bug class as this project's
   existing Kryo-serialization-trace/YARN-container-killed/JVM-thread-
   dump-header continuation fixes.

Both new/widened formats derive severity purely from the real `level`
token via the existing generic `_SEVERITY_ALIASES` table -- no
format-specific severity code needed for either. Neither shape has a
timestamp that always parses (the no-prefix Mesos shape has none at
all) -- falls through to the existing `timestamp_fallback` mechanism
honestly, nothing fabricated.

11 new tests in `tests/test_hdfs_datanode_namenode_log_format.py` (5 for
the Mesos-style no-prefix shape, 6 for the HDFS V2 ISO-timestamp shape
including the startup-banner-folds-into-one-record check and a full
3-shape coexistence test). **1030 tests total.**

**Manual test steps:**
1. Run `pytest tests/test_hdfs_datanode_namenode_log_format.py -v` --
   expect all 20 tests to PASS.
2. Run the full suite, `pytest tests/ -q` -- expect **1030 passed, 0
   failed, 0 regressions**.
3. Manually: add an HDFS DataNode log with Mesos-style
   no-timestamp-prefix lines (`INFO org.apache.hadoop.hdfs...: message`)
   as a source -- confirm format `hdfs_datanode_namenode_log` and a
   real severity, not UNKNOWN.
4. Manually: add an HDFS V2-style log (ISO timestamps with millis, e.g.
   `2015-12-03 14:37:47,611 INFO ...`) including a DataNode startup
   banner -- confirm the banner appears as ONE record (not several
   fragments), format `hdfs_v2_log4j_style_no_thread` on the
   operational lines, and real severities throughout.

## v4.9.105 -- Alert Center UI freeze fixed: Absence rule's per-source query batched into one (2026-08-31)

Gal reported the previously-suspected-resolved "stale/frozen UI when
clicking Acknowledge in Alert Center" bug may have come back, then
pasted a real `py-spy dump --pid` capture of the actually-frozen app --
the exact smoking-gun evidence used to root-cause this.

**Root cause (from the real py-spy dump):** the main UI thread was
stuck in `alerts_view.py`'s `_fetch_live_evaluation()` (a nested
`QEventLoop.exec()` wait), which was blocked on `AlertsEvaluateWorker`,
which was blocked inside `AlertService._evaluate_absence()` (the US-16
Absence/silence alert rule) calling
`SearchService.latest_ingested_at(source=source)` **once per distinct
source** -- a classic N+1 query pattern. Gal's real database has 998
distinct sources, so every single Alert Center refresh (triggered after
every file/archive-member import finishes) ran nearly 1,000 separate
queries synchronously on the UI thread. A second real capture (from
Gal's own live `logscan.log`, taken independently of the py-spy dump)
confirms the real-world cost of this: `AlertsEvaluateWorker: computed
evaluate() in 1541.371s` -- **25.7 minutes** for one evaluation pass,
on a database grown large from that session's HDFS/Hadoop imports.

**Fix:** new `SearchService.latest_ingested_at_by_source()` -- one
batched `SELECT source, MAX(ingested_at) FROM log_records GROUP BY
source` query -- replacing the per-source loop in
`AlertService._evaluate_absence()` when no specific source is
configured on the rule (a rule with an explicit configured source still
uses the original single-source lookup, unchanged).

5 new tests: 3 in `tests/test_search_service.py` for the new batched
method, 1 in `tests/test_alert_service.py` confirming the Absence rule
still correctly distinguishes a quiet source from an active one after
the rewrite, plus a matching regression-test rewrite in
`tests/test_hdfs_log_official_drain_template_coverage.py` (an unrelated
pre-existing test needed updating after the `hdfs_block_anomaly_label`
format's real severity assignment made its old
all-rows-tagged-`reference_file` assertion no longer hold -- confirmed
that's the intended, correct new behavior, not a bug, before rewriting
the assertion). **1024 tests total.**

**Manual test steps:**
1. Run `pytest tests/test_search_service.py tests/test_alert_service.py -v`
   -- expect all tests in both files to PASS.
2. Run the full suite, `pytest tests/ -q` -- expect **1024 passed, 0
   failed, 0 regressions**.
3. Manually: with a large import actively running (or Alert Center
   configured with an Absence rule and no specific source), click
   Acknowledge or Resolve on an alert in Alert Center -- confirm it
   completes quickly (well under a second), not the multi-minute stall
   from before.
4. Manually, if `py-spy` is available: capture `py-spy dump --pid
   <logscan pid>` while a large import is running and Alert Center is
   open -- confirm no thread is stuck in `_evaluate_absence`'s old
   per-source loop.

## v4.9.104 -- US-69: HDFS log format investigated against all 29 official message templates -- already fully covered, no new parsing code needed (2026-08-30)

Gal uploaded the real, published `HDFS.log_templates.csv` (the standard
LogHub/Drain-mined list of all 29 distinct message shapes that appear in
the public HDFS_v1 dataset) and asked: "Please open US to add support for
more log formats of HDFS logs." Alongside it he also uploaded
`anomaly_label.csv` (the dataset's `BlockId,Label` ground-truth legend,
575,062 lines) and pasted a `BlockId,Label,Type,Features,TimeInterval,
Latency` block-session feature listing.

**Per this project's "verify before implementing, never guess" rule, this
was investigated as a real US (US-69) before any new parsing code was
written -- and the investigation found the request is already fully
satisfied by the existing US-61 format (v4.9.87), not by a new one.**

**Why:** `hdfs_datanode_namenode_log`'s regex (`_vendored_parsers.py`)
captures only the envelope -- `timestamp`, `pid`, `level`, `logger`,
and an unstructured `message` (`.*`, no shape matching at all). Severity
comes entirely from the real `level` token on each line via the generic
`_SEVERITY_ALIASES` table, never from message content. That means the
format was already template-shape-agnostic by construction: it does not
matter which of the 29 official message shapes follows the envelope, or
whether a 30th shape shows up tomorrow that nobody has seen yet -- as
long as a line has the real `YYMMDD HHMMSS PID LEVEL logger: message`
envelope, it matches, gets its real severity, and is never `UNKNOWN` or
`unrecognized`.

**Verification performed (all against the real code, no assumptions):**
1. Built one representative line per official template (all 29 EventIds,
   `E1`-`E29`) by filling each masked `[*]` placeholder with an
   illustrative block ID/IP/component/level, and confirmed all 29 match
   `hdfs_datanode_namenode_log`'s existing regex directly.
2. Ran all 29 lines together through the real `ingest_file()` pipeline:
   zero `unrecognized` records, every line assigned the single correct
   format, and a real severity split of 22 INFO / 7 WARN (the 7
   exception/error-shaped templates -- `E4`, `E7`, `E10`, `E12`, `E14`,
   `E17`, `E20` -- each carry a genuine `WARN` level token on their real
   HDFS log lines).
3. Confirmed Gal's real `anomaly_label.csv` does **not** match US-38's
   CSV-bundle detector (`csv_bundle_ingest.py`, which only triggers on a
   `vendor`/`message`-shaped 2-column header) -- it correctly falls
   through to ordinary text ingestion and, since every one of its lines
   is unrecognized as a log line, gets tagged `reference_file` (US-25,
   Severity shown as "N/A") rather than a misleading `UNKNOWN`. No code
   change needed.
4. Confirmed the same for the pasted block-session feature CSV
   (`BlockId,Label,Type,Features,TimeInterval,Latency`) -- also
   correctly tagged `reference_file`, also no code change needed.

**Honest disclosure:** the 29 test lines are constructed, not literal
lines copied from Gal's own files -- the official published template
list only gives masked `[*]` shapes, and neither of Gal's two uploaded
CSVs contains the raw HDFS log text itself (both are metadata/label
files derived from it). Each test line fills in the masked placeholders
with illustrative values so the real regex and severity pipeline can be
exercised end-to-end for every official template, but they should be
read as template-shape-faithful reconstructions, not verbatim captured
output.

**No `LOG_FORMATS` pattern was added, and no severity-mapping code was
changed** -- this release is tests-only, locking in and extending
confidence (previously only 3 of 29 templates had ever been exercised by
a test, via US-61's 2 real pasted samples) to all 29 official templates
plus both non-log artifacts, so a future refactor of this format can't
silently regress coverage without a test catching it. 65 new tests in
`tests/test_hdfs_log_official_drain_template_coverage.py`. **1015 tests
total, up from 950 in v4.9.103.**

**US-69 is Done.**

**Manual test steps:**
1. Run `pytest tests/test_hdfs_log_official_drain_template_coverage.py -v`
   -- expect all 65 tests to PASS (29 format-match checks, 29
   severity checks, plus 6 aggregate/edge-case checks).
2. Run the full suite, `pytest tests/ -q` -- expect **1015 passed, 0
   failed, 0 regressions**.
3. Manually (optional, needs a real HDFS `.log` file): add an HDFS
   DataNode/NameNode log containing any of the 29 official message
   shapes as a log source -- confirm every line shows format
   `hdfs_datanode_namenode_log` with a real severity (never `UNKNOWN`),
   and that exception/error-shaped lines (matching `E4`, `E7`, `E10`,
   `E12`, `E14`, `E17`, `E20`) show `WARN`.
4. Manually: add `anomaly_label.csv` or a `BlockId,Label,Type,Features,
   TimeInterval,Latency` block-session CSV as a source -- confirm it is
   tagged `reference_file` with Severity "N/A", not `UNKNOWN`.

## v4.9.103 -- real teardown crash fixed: count()/has_any_records() vs. an already-closed database connection (2026-08-30)

Gal ran the full test suite on his own Windows machine against v4.9.102 and hit a real,
new error (not a failure -- 947 passed, 1 error, at teardown):
`tests/test_live_rebuild_workers.py::test_alerts_list_updates_via_background_worker_on_real_db`
crashed with `sqlite3.ProgrammingError: Cannot operate on a closed database`, raised from
FOUR different places at once -- `DashboardView._rebuild()`, `ExplorerView._rebuild()`,
`IssuesView._rebuild()`, and `AlertsView._rebuild()`, all inside their own
`_has_real_data()`/`has_any_records()` check.

**Root cause: the exact same class of race US-59 (2026-08-27) already fixed for
`record_file_fingerprint()` -- just a different, previously-unguarded call site.**
Gal's own captured log shows the mechanism directly: a second test file (`b.log`)
finishes importing and `add_records` fires `resultsChanged` right as the test window is
closing. `IngestWorker`/`StoreWorker` finish on a background `QThread` and emit that
signal via a queued cross-thread connection -- `QThread.isRunning()` going `False`
only means the thread FUNCTION returned, not that the queued signal has actually been
delivered to and processed by the main thread yet. By the time Qt does deliver it, all
four views' `_rebuild()` methods run their real-data check against a connection the test
had already closed. The log even shows `record_file_fingerprint` correctly catching and
logging its own already-guarded version of this exact same race one line earlier
(`database already closed (window closed mid-import) -- skipping fingerprint for
b.log`) -- proving the mechanism, just not the crash site, was already understood.

**Fix, same shape as US-59's own fix (a guard at the exact call site, not a
`closeEvent()` restructure):** `SearchService.count()` -- the one shared choke point all
four views' crashes actually went through, since every one of them calls
`has_any_records()` -> `count()` as its first real-data check -- now catches
`sqlite3.ProgrammingError` and returns `0` with a warning log, instead of letting it
propagate. Safe for the same reason `record_file_fingerprint`'s guard is safe: if the
connection is already closed, the app (or, in a test, the widget asking) is already
being torn down, so answering "0 records" here is harmless, not a wrong answer to
anything that still matters.

3 new tests in `tests/test_search_service.py` (crash reproduction, warning-log
confirmation, and a normal-case regression check that the guard never fires when the
connection is genuinely still open). 950 tests total, up from 947 in v4.9.102.

**Manual test steps:**
1. Run `pytest tests/test_search_service.py -k count -v` -- expect the 3 new
   `test_count_*` tests to PASS.
2. Run `pytest tests/test_live_rebuild_workers.py -v` -- expect all 4 tests to PASS
   with no teardown error.
3. Run the full suite, `pytest tests/ -v` -- expect 950 passed, 0 failed, 0 errors, 0
   regressions.

## v4.9.102 -- US-67: Apache HTTP Server's ERROR log now parses with real severities (2026-08-30)

Gal, alongside a live Log Explorer screenshot showing severity UNKNOWN
rows sourced from `Apache.log`: "Please add US to add support in apache
logs parsing of severities." He also attached the real, complete file
itself -- `Apache.log`, 56,481 lines, the public LogHub Apache dataset (a
real Apache/2.0.49 (Fedora) error_log capture spanning June-December
2005).

**Not the same thing already supported.** This app already parses
Apache's *access* log (`web_access_log_ncsa`, US-33 -- one line per HTTP
request, NCSA Common/Combined shape). Apache's *error* log is a
completely different, separate file with its own envelope:
```
[Thu Jun 09 06:07:04 2005] [notice] LDAP: Built with OpenLDAP LDAP SDK
[Thu Jun 09 06:07:05 2005] [error] env.createBean2(): Factory error creating channel.jni:jni ( channel.jni, jni)
[Mon Feb 27 05:41:01 2006] [error] [client 212.34.140.103] File does not exist: /var/www/html/blog
```
`[client <ip>]` is present on request-triggered errors, absent on
server-lifecycle ones (LDAP/mod_jk/worker startup notices) -- both real
shapes are in the uploaded file.

**A subtle, worth-naming detail found while investigating:** a
`parse_apache_error_log()`/`APACHE_ERROR_RE` pair already existed
elsewhere in this codebase's parser file, looking for all the world like
Apache error_log support already existed -- but neither was ever actually
wired into the real `LOG_FORMATS` table the ingestion pipeline uses, so
it silently did nothing. This is very likely *why* this gap went
unnoticed for so long. Left that dead code untouched (this codebase
already carries a handful of other never-wired-in utility functions from
before the `LOG_FORMATS` system existed) and added a real, working
`apache_error_log` entry to `LOG_FORMATS` instead -- that's what actually
makes these lines parse correctly now.

**Severity needed zero new mapping code.** The real `level` token
(error/warn/notice -- all three directly evidenced in the uploaded file:
38,081 / 168 / 13,755 real lines respectively) already resolves correctly
through the *existing*, generic severity-alias table: NOTICE -> INFO,
WARN -> WARN, ERROR -> ERROR. Apache's fuller documented level vocabulary
(debug/info/crit/alert/emerg, configurable per-module via `LogLevel`)
also already resolves correctly through that same table -- a real,
documented Apache value, not yet evidenced in this one real file, same
"documented but not-yet-evidenced" precedent as this project's Cisco
severity-digit and FortiOS "emergency" handling.

**Timestamp** needed one new format,
`"%a %b %d %H:%M:%S %Y"` (`Thu Jun 09 06:07:04 2005`) -- close to, but
genuinely distinct from, the existing `unix_date_message` shape, which
requires an extra timezone-name token between the time and the year that
Apache's own error_log timestamp never carries.

**Message:** `[client <ip>]`, when present, is folded back into the
displayed message rather than silently dropped (the regex captures it
into its own group so severity/timestamp extraction stay clean) -- same
"don't lose real captured information from the visible message"
precedent as `snort_fast_alert`'s endpoint-splitting fix.

**Verified against the complete real uploaded file:** 52,004 of 56,481
real non-blank lines (92.1%) match the new pattern, with severity counts
(INFO 13,755 / ERROR 38,081 / WARN 168) exactly matching a raw
`grep -c` count of the file's own real `[level]` tokens. The remaining
4,478 lines (7.9%) are a real, disclosed, deliberately NOT-force-matched
gap -- same "don't guess" precedent as `web_access_log_ncsa`'s "-" 408
edge case and `squid_native_access_log`'s 2 corrupted lines: bare
standalone lines reading literally `script not found or unable to stat`
with no bracket/timestamp/level prefix at all. Confirmed this is genuine
truncation/corruption already present in the real capture, not a missed
pattern: the fuller, well-formed version of this exact message (`[error]
[client ...] script not found or unable to stat: <path>`) already parses
correctly elsewhere in the same file -- these specific occurrences are
just missing their own prefix in the source data. Left honestly
UNKNOWN/`unrecognized` rather than force-matched; nothing crashes,
nothing is silently dropped.

10 new tests in `tests/test_apache_error_log_format.py`, using real
excerpted lines from the uploaded file verbatim (cited by their real
line number), covering format recognition, all three evidenced severity
values, the client-IP-folded-into-message behavior, timestamp parsing
across two different months, the disclosed bare-corruption gap staying
honestly UNKNOWN, a mixed-file severity tally, a clearly-labeled
synthetic test for the documented-not-yet-evidenced debug/crit/alert/
emerg levels, and one true end-to-end test through Log Explorer's real
severity filter. One pre-existing test,
`test_no_two_named_formats_match_the_same_real_example`
(`tests/test_parse_timestamp_format_cache.py`), was updated to include
this new timestamp shape in its own mutual-exclusivity check -- the same
routine update every prior new `_TIMESTAMP_FORMATS` entry has required.
938 tests total, up from 928 in v4.9.101.

**Manual test steps:**
1. Add `Apache.log` (or any Apache error_log-format file) as a log
   source.
2. In Log Explorer, confirm rows that used to show severity UNKNOWN now
   show ERROR (for `[error]` lines), WARN (for `[warn]` lines), or INFO
   (for `[notice]` lines).
3. Click a row whose raw line included `[client <ip>]` (e.g. "Directory
   index forbidden by rule") and confirm the client IP is still visible
   in the message, not dropped.
4. Run `pytest tests/test_apache_error_log_format.py -v` -- expect all
   10 tests to PASS.
5. Run the full suite, `pytest tests/ -v` -- expect 938 passed, 0
   failed, 0 regressions.

**US-67 is now Done.**

## v4.9.102 (continued) -- US-68: three more real Zeek log types, a real dhcp/weird.log collision fixed, and Zeek meta-line clutter hidden from the default view

Gal, alongside a Log Explorer screenshot (running v4.9.101) showing
UNKNOWN-severity, visibly-garbled rows from `weird.log`/
`packet_filter.log`/`notice.log`: "Please open another US to check the
parsing of several logs format all severities are parsed as unknown,
need to check if we can parse them more precisely." He then uploaded a
real, complete small Zeek/Bro capture bundle (`conn.log`/`dhcp.log`/
`dns.log`/`dns.log.gz`/`files.log`/`http.log`/`loaded_scripts.log`/
`packet_filter.log`/`ssl.log`/`weird.log`) captioned "example for logs
that parsed as unknown."

Running that real bundle through the actual ingestion pipeline (not
guessed from the screenshot) found three distinct things:

**1. A real bug, not just an unsupported format: `dhcp.log` was
silently mis-parsing as `weird.log`.** Both formats have exactly 10 real
tab-separated fields, and neither pattern anchored anything beyond a
generic "any text" group per field -- so `dhcp.log`'s 2 real rows were
matching `zeek_weird_data_row` (US-63), misreading `dhcp.log`'s own
`lease_time`/`trans_id` fields as `weird.log`'s `notice`/`peer` fields
and producing a wrong, fabricated severity. Fixed by anchoring the one
field that's genuinely different between the two formats: `weird.log`'s
`notice` field is always the literal `T` or `F` (Zeek's real `bool`
type); `dhcp.log`'s own 9th field (`lease_time`) is a float like
`4.294967e+09`, which can never satisfy that. Confirmed both directions
of the fix: `weird.log`'s own real sample line still parses exactly as
it did before (US-63's existing tests re-run unchanged), and `dhcp.log`'s
2 real rows now correctly match their own new format instead.

**2. Two genuinely new, previously-unsupported real Zeek log types:**
`packet_filter.log` (5 fields) and `ssl.log` (19 fields) -- exactly two
of the four formats US-63 explicitly deferred as a lower-priority
scoping question ("app_stats.log, loaded_scripts.log, packet_filter.log,
and dhcp.log ... worth a separate scoping pass"), and this real bundle
turned out to carry real data for both. Added as their own named
formats, same "exact field count, anchored to end-of-line" discipline as
every other Zeek format in this app.

- `packet_filter.log`'s real `success` field (a real Zeek bool) directly
  says whether Zeek could actually install the requested BPF filter --
  `success=T` (the real evidenced value) -> INFO; `success=F` --
  documented Zeek semantics, not yet independently evidenced -- means
  Zeek isn't seeing the traffic it was told to filter for at all, a real
  monitoring blind spot, not a minor warning -> ERROR.
- `ssl.log`'s real `last_alert` field: a real "-" (no alert) and the
  real, evidenced `close_notify` (TLS's own normal, graceful
  session-end signal) both -> INFO. Any OTHER real alert value -- the
  second real sample row shows a genuine `unknown-59807`, an alert code
  Zeek itself couldn't name -- is real signal worth surfacing, but this
  field alone can't safely distinguish a merely-noteworthy alert from a
  hard TLS failure (Zeek's own alert *level* isn't captured by this
  field), so it maps to WARN rather than a guessed ERROR/FATAL.

**3. Not a parsing bug at all, but the actual dominant source of the
screenshot's clutter: Zeek's own structural header lines were never
tagged as severity-less.** `zeek_modbus_meta_line` (US-27) already
correctly matches every Zeek log type's 9 `#`-prefixed header/footer
lines (it checks only the directive keyword, not which log type it's
in) -- but those 9 lines-per-file were never tagged as metadata, so
they show up as 9 real UNKNOWN-severity rows for literally every Zeek
source, regardless of how well-supported its actual data rows are. This
is exactly what the screenshot's rows showing raw tab-separated
field-list text as "Message" actually were -- the real `#fields`/
`#types` header lines' own values, correctly captured, just with
nowhere to hide. Fixed by tagging these `no_native_severity`, the exact
same declutter mechanism US-48 already built for macOS syslog's
severity-less export -- still fully visible via the Tag filter, just no
longer dominating every Zeek source's default "unknown" view.

**Not fixed here, and not a format gap:** `loaded_scripts.log` (the 4th
format US-63 deferred) was confirmed, from the real uploaded file, to
have no per-line timestamp or severity concept at all (`#fields name` /
`#types string` -- a flat list of loaded script file paths from one Zeek
startup, not an event log) -- same "not actually a log" reasoning as
US-25's `abnormal_label.txt` precedent, so nothing was built for it.

Verified against the real uploaded bundle: `dhcp.log`'s 2 real rows now
match `zeek_dhcp_data_row` (both INFO); `packet_filter.log`'s 1 real row
matches `zeek_packet_filter_data_row` (INFO); `ssl.log`'s 2 real rows
both match `zeek_ssl_data_row` (INFO, then WARN for the real unnamed
alert code); every file's 9 meta lines are now tagged `no_native_severity`
and hidden from Log Explorer's default view. 9 new tests in
`tests/test_zeek_dhcp_packet_filter_ssl_log_format.py`, using the real
uploaded lines verbatim, including a direct regression check that the
collision fix doesn't disturb `weird.log`'s own already-shipped (US-63)
behavior. 947 tests total, up from 938 earlier in this same v4.9.102
delivery (US-67 above).

**Manual test steps:**
1. Add `dhcp.log`, `packet_filter.log`, or `ssl.log` (or the full
   bundle) as log sources.
2. Confirm `dhcp.log`'s rows now show format `zeek_dhcp_data_row` /
   severity INFO with a readable "DHCP `<mac>` -> `<ip>`" message,
   instead of a wrong, fabricated `zeek_weird_data_row` match.
3. Confirm `packet_filter.log`/`ssl.log` rows now show real
   severities/messages instead of UNKNOWN/raw jumbled text.
4. With no Tag filter checked, confirm the 9 `#`-prefixed header/footer
   rows per file no longer appear in Log Explorer's default view; check
   the "No native severity in source" tag checkbox and confirm they
   reappear.
5. Run `pytest tests/test_zeek_dhcp_packet_filter_ssl_log_format.py -v`
   -- expect all 9 tests to PASS.
6. Run the full suite, `pytest tests/ -v` -- expect 947 passed, 0
   failed, 0 regressions.

**US-68 is now Done.**

## v4.9.101 -- the mystery `test_cancelled_large_import_resumes_on_readd_instead_of_restarting_from_zero` failure, finally root-caused: a genuine test timeout on real hardware, not a bug (2026-08-29)

After v4.9.99 shipped, Gal reported that
`test_cancelled_large_import_resumes_on_readd_instead_of_restarting_from_zero`
kept FAILING on his real Windows machine, and every attempt to see
*why* ran into the same wall: the whole-suite run, and even just
running that one test file, silently stopped partway through with no
FAILURES section ever printed -- the terminal just returned to the
prompt with no traceback. Three rounds of increasingly targeted pytest
invocations were needed to get past this:

- A whole-suite `-v` run got through the CRLF-fixed test (confirming
  v4.9.99's fix worked) but then died silently right after this test's
  own FAILED line.
- Isolating to just `tests/test_import_resume_checkpoint.py -v` hit the
  exact same wall -- the file has another test *after* this one, and
  that was enough to reproduce the silent death.
- Only adding `-x` (stop at the first failure, so no further test ever
  starts) finally let pytest print the real traceback before anything
  could crash it.

**Why the run was silently dying before printing anything:** this
test's own background `IngestWorker` `QThread` was still running when
the test failed and moved on. The *next* test's `qtbot.addWidget()`
teardown then destroyed a widget that still owned that live thread --
a hard process abort (`Fatal Python error: Aborted` in this project's
own sandbox; on Gal's machine, the whole `pytest` process just stops
with no further output) that happens before pytest can ever reach its
own "print the FAILURES section" step. This is a real, if familiar,
gotcha of testing background-`QThread` code with `pytest-qt` and has
been noted in this project before -- it just took three rounds to
narrow in on the one flag (`-x`) that avoids it.

**The actual traceback, once visible:**

```
pytestqt.exceptions.TimeoutError: waitUntil timed out in 30000 milliseconds
```

at `tests/test_import_resume_checkpoint.py:457`, inside
`test_cancelled_large_import_resumes_on_readd_instead_of_restarting_from_zero`'s
own `qtbot.waitUntil(lambda: view.progress_row.isHidden(),
timeout=_RESUME_TO_COMPLETION_TIMEOUT_MS)` call -- a genuine timeout,
not a correctness failure. The resume/checkpoint mechanism itself
worked completely correctly; it simply didn't finish within the
30-second budget on Gal's real machine.

**Root cause:** `_RESUME_TO_COMPLETION_TIMEOUT_MS = 30000` was
calibrated against this project's own sandbox, which this project has
repeatedly measured (see the ANALYZE/query-planner-stats
investigation, v4.9.79-v4.9.83) to be 30-300x *faster* than Gal's real
disk. Gal's own captured "Captured log call" section gave the exact
numbers needed to confirm this precisely rather than just guess at it:
6 post-resume chunks of 20,000 records each (120,000 records total)
were stored in 3.553s + 3.176s + 3.473s + 3.964s + 3.611s + 4.126s =
21.903s on his machine. The test's resume needed 178,001 records total
(200,000 minus the 21,999 already stored before the cancel), which
projects to roughly 21.903 x (178,001 / 120,000) ≈ 32.5 seconds of real
work -- just barely *over* the old 30-second budget, with no margin
left for any further slowdown (antivirus scanning, background load, a
slightly fuller disk, etc). Not a new bug, not a regression: the same
"real disk is much slower than this sandbox" gap this project has hit
and documented multiple times before, this time tripping a hardcoded
test timeout rather than a live UI freeze.

**Fix:** `_RESUME_TO_COMPLETION_TIMEOUT_MS` raised from `30000` to
`180000` (six minutes' worth of headroom over the ~33s actually
needed) in `tests/test_import_resume_checkpoint.py`. Raised generously
rather than trimmed to the bare minimum that would have passed this
one run: a slow-but-passing test only costs wall-clock time on an
already-infrequent manual full-suite run, while a tight budget risks
this exact false failure again on a slightly slower day. This constant
gates the same `qtbot.waitUntil(...)` call in two tests --
`test_cancelled_large_import_resumes_on_readd_instead_of_restarting_from_zero`
and `test_a_changed_file_never_trusts_a_stale_checkpoint_falls_back_to_a_full_reparse`
-- both now use the more generous budget.

**Verified:**
- `tests/test_import_resume_checkpoint.py -v` alone: all 16 tests pass
  (36.33s), including both of the above.
- Full suite (`tests/ -q`): 928 passed, 0 regressions, confirming the
  only change in behavior is that these two tests now have more room to
  finish on real, slower-than-this-sandbox hardware.

**Test steps (for Gal, on his own machine):**
1. Pull this build, then run:
   `pytest tests/test_import_resume_checkpoint.py -v`
   Expect: all 16 tests PASS, including
   `test_cancelled_large_import_resumes_on_readd_instead_of_restarting_from_zero`
   and
   `test_a_changed_file_never_trusts_a_stale_checkpoint_falls_back_to_a_full_reparse`.
2. Run the full suite: `pytest tests/ -v` (or `python -m pytest
   tests/ -v` -- both now work identically thanks to v4.9.99's
   `pytest.ini` fix). Expect: every test passes, with no silent stop
   partway through.
3. If any test's own wait still times out on your machine (a much
   slower disk than even this budget expects, background load, etc),
   the failure will now show a clear `pytestqt.exceptions.TimeoutError`
   with a full traceback and captured log -- please paste that back
   rather than the bare "FAILED" line, so the exact timing can be
   checked against the new 180-second budget.

## v4.9.100 -- the UNION rewrite's own row-fetch bounded, closing the last known gap in the severity-OR-chain freeze investigation (2026-08-29)

Right after v4.9.99 shipped, Gal uploaded three fresh `logscan.log`
excerpts (from his live, running app) all showing the same pattern
recurring repeatedly: `_run_search: full filter->search->render cycle
took` 90.249s, 90.274s, 90.032s -- each one paired with a concurrent
`add_records: WAL checkpoint after large insert finished in` 70-90s.
Then a real `py-spy dump` caught it directly: `Thread 20988 (active)`
sitting inside `_union_severity_search` (search_service.py:1863) --
`_search`'s own OR-chain-with-N/A fast path added earlier the same day.

**Root cause:** `_union_severity_search()`'s WHERE-clause plan is fast
and correctly indexed (that's the whole point of the UNION rewrite --
see this file's own "v4.9.9x -- UNION REWRITE" section above) -- but its
own ROW-FETCH step (`SELECT lr.* FROM log_records lr JOIN (...) u ON
lr.rowid = u.rowid ORDER BY lr.ingested_at DESC LIMIT ?`) never got the
same `_ROW_FETCH_SCAN_CAP`/`_bounded_rows()` bounded-fetch treatment
`_search()`'s OTHER broad-query branch already has (see this file's
"_ROW_FETCH_SCAN_CAP" section above) -- simply because this method
didn't exist yet when that fix was built, so nothing was ever wired up
here. The JOIN's final `ORDER BY ingested_at DESC LIMIT` still has to
fully materialize and sort the entire matched set before trimming to a
page -- the identical blocking-sort mechanism, just recurring in a
different, newer code path.

**Fix:** once `_union_severity_search()`'s own (already fast, already
indexed, UNTOUCHED) COUNT confirms `true_total` meets or exceeds
`_TOTAL_MATCHES_SCAN_CAP`, the fetch now routes through the EXACT SAME
`_bounded_rows()` the general broad-query branch already uses, against a
plain OR-chain AST rebuilt from `severity_values`/`rest_clauses`.
`NOT INDEXED` (`_bounded_rows()`'s own mechanism) bypasses SQLite's query
planner entirely -- no index is used at all, so there's no plan for the
planner to choose badly -- which means it sidesteps the UNION rewrite's
whole reason for existing (a planner index-choice risk) for this bounded
path, with zero new SQL patterns needed. Below the cap, the UNION
rewrite's existing exact JOIN-based fetch is completely unchanged.

Same honestly-disclosed trade-off as `_bounded_rows()`'s own docstring
already describes for the general case: the bounded page is the most
recent matches found within the most recent `_ROW_FETCH_SCAN_CAP` rows
scanned, not a mathematically-guaranteed exact "true most-recent N
across the entire table" -- not a new kind of imprecision, the identical
one already accepted and shipped for the general broad-query case.

**Approved directly by Gal** ("Yes, fix it now (Recommended)"), after
confirming this is the same disclosed-but-deferred row-fetch cost, now
recurring consistently on his real, growing database.

**3 new tests** in `tests/test_search_service.py`, bringing the suite to
**928/928 passing** (up from 925):
`test_union_rewrite_uses_bounded_row_fetch_when_total_matches_is_capped`
(confirms the `NOT INDEXED` bounded path is used once over the cap, and
that `total_matches` stays exact since the COUNT half is untouched),
`test_union_rewrite_still_uses_the_exact_join_fetch_below_the_scan_cap`
(confirms the existing exact JOIN fetch is unchanged below the cap), and
`test_union_rewrite_bounded_row_fetch_returns_rows_ordered_by_recency`
(confirms the bounded page is still sorted by ingested_at DESC).

### Manual test steps (for Gal)

1. Restart the app (loads this fix).
2. Run your `severity:unknown or severity:n/a or severity:warn` (or
   similar OR-chain-with-N/A) query against your real, large database,
   ideally while an import is also running concurrently.
3. The search should now return noticeably faster than the ~90s you were
   seeing -- and the concurrent import's own `add_records`/WAL-checkpoint
   lines should no longer show a matching 70-90s stall right alongside
   it.
4. If the true match count is very large, the status line may show
   fewer than the usual page of results in rare cases (the same honest
   "at least N" trade-off already in place elsewhere) -- for your real
   problem-view queries (matching a large, dense, growing fraction of
   the table) this is expected to almost never happen in practice.
5. Run `pytest tests/ -v` -- expect 928/928 passing (up from 925 in
   v4.9.99).

## v4.9.99 -- a real Windows-only test-fixture bug and a real test-suite-importability bug, both fixed (not product bugs) (2026-08-29)

Gal ran `pytest tests/ -v` on his own Windows machine against v4.9.98 and
hit two problems this project's own Linux sandbox never surfaces:

**1. `test_file_watcher_add_source_with_a_start_offset_skips_ahead` FAILED.**
Same class of bug as v4.9.95 and US-34 before it (see those sections
above): the test writes its fixture with `Path.write_text(text,
encoding="utf-8")`, no `newline=""` argument. On Windows this silently
turns every `"\n"` into `"\r\n"` on disk. The test hardcodes a byte
offset (14) computed assuming plain 7-byte `"line-N\n"` lines -- on
Windows, with 8-byte `"line-N\r\n"` lines instead, that offset lands in
the middle of a line instead of at the start of the next one. Reproduced
directly (writing the exact CRLF bytes Gal's Windows write would have
produced, and confirming the test then fails the same way here), then
fixed the same way both prior times: added `newline=""` to this test's
own `write_text()` call and to this test file's two fixture-writing
helper functions (`_write()`, `_write_big_log()`, both used across every
layer of this suite), so every fixture this file writes now matches its
literal string byte-for-byte on any OS. No product code touched.

**2. A separate attempt to isolate one test with plain `pytest
tests/test_import_resume_checkpoint.py` failed to even COLLECT**,
with `ModuleNotFoundError: No module named 'logscan_desktop_app'`.
Root cause, confirmed by reproducing the identical error in this
project's own sandbox: this project has never had any packaging config
(no `setup.py`/`pyproject.toml`, no editable install) -- `logscan_
desktop_app` is just a plain sibling directory of `tests/`, importable
only because the project ROOT happens to already be on `sys.path`. That
only happens automatically when pytest is invoked as `python -m pytest`
(which inserts the current working directory onto `sys.path`) -- pytest's
own default import mechanism does NOT do this on its own; invoking the
installed `pytest` command directly (exactly what Gal did, with no `-m`)
never added the project root, and always would have failed the same way,
on any machine, going all the way back to before this fix -- it just
hadn't been hit yet. Fixed with a new `pytest.ini` (`pythonpath = .`,
pytest's own native fix for this, supported since pytest 7.0 -- both this
project's sandbox, pytest 9.0.3, and Gal's own machine, pytest 9.1.1,
comfortably support it): the project root is now always on `sys.path`
for every test run, regardless of how pytest is invoked or what directory
it's run from. Reproduced Gal's exact failure here first (plain `pytest
tests/test_import_resume_checkpoint.py`, no `-m`, from the project root),
confirmed this fix resolves it, only then shipped.

Both are test-infrastructure fixes only -- neither touches any shipped
app code. **925/925 tests passing** (unchanged count -- both fixes make
existing tests/invocations work correctly, no new tests needed), verified
BOTH as `python -m pytest tests/ -q` AND as plain `pytest tests/ -q` (the
exact two invocation styles whose difference caused problem #2), each
run producing the same 925/925 result.

### Manual test steps (for Gal)

1. Run `pytest tests/ -v` (no `-m python`, exactly as before) on your
   Windows machine against this build -- `test_file_watcher_add_source_
   with_a_start_offset_skips_ahead` should now pass.
2. Try isolating a single file the same way that hit the
   `ModuleNotFoundError` before: `pytest tests/test_import_resume_
   checkpoint.py -v` -- it should now collect and run normally (16/16
   passing), with no import error.
3. For completeness, also confirm `python -m pytest tests/ -v` still
   works exactly as before (it always did) -- expect 925/925 passing
   either way you invoke it.

## v4.9.98 -- two fixes for a live "imports getting slow" report: the context-lines index now builds at startup, not mid-import, and rapid row clicks no longer each start their own redundant lookup (2026-08-29)

Right after v4.9.97 shipped, Gal kept pasting live `logscan.log` excerpts
from his actual running environment showing escalating slowness:
`add_records` chunks stretching to 16-20s, a `search:` call taking
48.747s, an `add_records: WAL checkpoint after large insert finished in
43.668s`, an `ensure_context_lines_index: built idx_log_records_source_line
in 51.179s` logged 15s later, and then SEVEN separate
`_on_row_clicked: full click->detail cycle took` lines (32.565s through
51.614s EACH) all finishing within the same second -- plus a real
`py-spy dump` and a full uploaded `logscan.log`. Gal confirmed:
**"Yes, investigate now."**

**Root cause #1, confirmed against Gal's own log timestamps:**
`idx_log_records_source_line` (the index every "surrounding context"
lookup needs) was, until now, built lazily -- only the very first time
ANY row was ever clicked, on whatever database size existed at that
moment (see `ensure_context_lines_index()`'s own docstring). Building an
index over an already-multi-million-row table is one long, uninterrupted
write transaction, and SQLite allows only one writer at a time for the
whole database file -- so a concurrently-running import's own
commit/checkpoint has to wait behind it if the two happen to collide.
That's exactly what the 43.668s checkpoint stall lining up against the
51.179s index build shows: they were the same collision.

**Fix #1:** `ensure_context_lines_index()` now also runs from
`StartupDetectionWorker.run()`, at app launch, on a background thread --
the exact same "lazy, off-main-thread, run-once bootstrap" pattern
already used for `idx_log_records_timestamp`,
`idx_log_records_is_reference_file`, and the query-planner stats. By the
time a user is actively importing AND clicking rows, the index already
exists, so this exact collision can no longer happen. Every install
after its first post-upgrade startup pays nothing extra here --
`ensure_context_lines_index()`'s own `sqlite_master` pre-check is a
cheap, near-instant read.

**Root cause #2, confirmed by reading the code:** every single row
click started its own brand-new `ContextLinesWorker`, with its own new
database connection and its own query -- with no guard against a rapid
click landing while a PREVIOUS click's lookup was still running.
v4.9.15's `_detail_render_generation` guard already made this CORRECT (a
stale render can't corrupt the panel), but it never stopped the
REDUNDANT WORK: the seven overlapping 32-51s lookups in Gal's log were
seven separate clicks each paying the full cost of Root cause #1's
blocking window, compounding it into a pile of near-identical
multi-second-to-tens-of-seconds waits.

**Fix #2:** `ExplorerView._render_detail()` is now a coalescing wrapper
around the original logic (renamed `_render_detail_once()`).
`_context_lookup_in_flight` tracks whether a lookup is currently
running; a click that lands while one is already in flight doesn't
start a second one -- it just records itself as `_pending_detail_row`
(still bumping `_detail_render_generation`, so the in-flight lookup
still correctly recognizes it's gone stale) and returns immediately.
Once the in-flight lookup finishes, the wrapper's own loop notices the
pending row and runs exactly one more lookup for it -- and keeps doing
that for however many more clicks land in the meantime. A burst of N
rapid clicks now costs at most one lookup per real "settle point" along
the way, never one per click.

Both fixes were approved explicitly: **"Yes, build it proactively
(Recommended)"** for Fix 1, **"Yes, add the guard (Recommended)"** for
Fix 2.

**Separately noted, not addressed by either fix:** the steady (non-
spiking) ~8-10s/chunk `add_records` baseline in Gal's log is very likely
the already-documented "real disk is 30-300x slower than this sandbox"
finding from the earlier query-planner-stats investigation -- a harder,
architecture-level cost that neither of today's fixes touches. Flagged
here explicitly so it isn't mistaken for something this version claims
to have fixed.

**2 new tests**, bringing the suite to **925/925 passing** (up from 923):

- `tests/test_startup_detection_worker.py::test_worker_builds_the_context_lines_index`
  -- proves the worker's `run()` now builds
  `idx_log_records_source_line`, checked directly against the on-disk
  database via a fresh connection, mirroring the existing
  `test_worker_builds_the_timestamp_index` test exactly.
- `tests/test_explorer_filters.py::test_a_burst_of_rapid_clicks_while_a_lookup_is_in_flight_costs_only_one_more_lookup`
  -- fires a burst of 4 rapid clicks (rows A, B, C, D) with row A's
  lookup deliberately held in flight (same deterministic reentrant-hook
  technique as the existing v4.9.15 reentrancy test, extended to a
  3-click burst instead of 1), and asserts only 2 real
  `ContextLinesWorker.run()` calls happen -- A's own superseded one, plus
  exactly one more for D (the burst's final settle point) -- never one
  per click (which would be 4), while also confirming the panel ends up
  showing only D's content.

### Manual test steps (for Gal)

1. Update to this build and let the app fully launch once (this is the
   one-time startup that builds the context-lines index if it isn't
   already there from a prior click -- on your real database this may
   take a noticeable few seconds the FIRST time only; every launch after
   that should show no difference).
2. Start a large import (something that will take at least 30-60
   seconds), and WHILE it's running, click through several different
   rows in Log Explorer, including clicking a few rows rapidly in
   succession. Confirm the app stays responsive -- no more multi-second-
   to-tens-of-seconds freezes tied to the import.
3. Watch `logscan.log` during that same import: you should no longer see
   an `ensure_context_lines_index: built ...` line appear mid-import
   (it should only ever appear, if at all, once, right after a fresh
   launch) -- and you should no longer see a run of several
   `_on_row_clicked: full click->detail cycle took` lines all in the tens
   of seconds, one right after another.
4. Run `pytest tests/ -v` -- expect 925/925 passing (up from 923 in
   v4.9.97).

## v4.9.97 -- cancelled/interrupted large-file imports now resume where they left off, instead of re-parsing the whole file from byte 0 (2026-08-29)

Gal reported what looked like storage being broken ("I think import
storage part is not working"), backed by a live `logscan.log` excerpt
showing his `HDFS.log` (a ~1.58GB file whose import had previously been
cancelled partway through) logging `add_records: stored 0/20000 records`
chunk after chunk for over 20 minutes straight after being re-added, plus
a screenshot showing `HPC.log`/`debug.log` correctly marked "already
imported -- unchanged since last import, skipped" while `HDFS.log` kept
re-importing.

**Root cause, confirmed by reading the code, not guessed:** nothing was
actually broken. `normalizer.py`'s deterministic per-record id (source
path + byte offset + line number) plus `LogStore.insert_many()`'s
`INSERT OR IGNORE` correctly recognized every record as already stored
and correctly declined to duplicate it -- "stored 0/20000" is a CORRECT
outcome, not data loss. The real problem: the "already imported, skip
entirely" fingerprint (`record_file_fingerprint()`, checked via
`file_fingerprint()`) is only ever recorded on a full, clean,
non-cancelled, non-errored import finish (`add_logs_view.py`'s
`_finish_file()`). A cancelled (or app-closed-mid-import, or errored)
large file's import never gets that fingerprint, so re-adding it forced
a full re-read of the WHOLE file from byte 0 every single time --
correctly, but very expensively, rediscovering almost everything as an
already-stored duplicate.

**Fix:** a new, separate, lighter-weight "resume checkpoint" (deliberately
NOT the same table/columns as `ingested_files`'s full-completion
fingerprint, to avoid any risk of corrupting that table's meaning):
`search_service.py`'s new `resume_checkpoints` table plus
`resume_checkpoint()` / `record_resume_checkpoint()` /
`clear_resume_checkpoint()`, updated after EVERY successfully-stored
streaming chunk during a merged-worker (real database) import, not just
at final completion. `ingest_worker.py`'s `_run_streaming()` checks for a
checkpoint before starting: if the file's CURRENT size and modification
time EXACTLY match what was recorded at checkpoint time, the import
resumes from that exact byte offset/line number instead of byte 0; ANY
difference (the file changed at all) discards the checkpoint and falls
back to a full, safe re-parse from the start, same as before this fix.
A full, clean completion clears the checkpoint and records the ordinary
fingerprint, exactly as before.

Safe for every log format, including multi-line-grouped ones (a Java
stack trace spanning several physical lines): `ingest_pipeline.py`'s
streaming parser (`ParserLayer.feed()`) only ever hands back a fully-
closed logical record, never a half-open continuation group, so the
position recorded right after the last closed record is always a safe
place for a fresh parser to resume from, regardless of whether that
record was one line or several -- proven directly by a dedicated test,
not just argued.

**16 new tests** in `tests/test_import_resume_checkpoint.py`, across four
layers: `SearchService`'s own checkpoint persistence (CRUD, in isolation);
`ingest_pipeline.ingest_file()`'s `on_checkpoint`/resume parameters
directly (including the multi-line stack-trace safety case);
`FileWatcher.add_source()`'s own seek-on-first-open behavior in
isolation; and the full real wiring end-to-end (`IngestWorker`/
`AddLogsView`, via `qtbot`) -- proving a cancelled-then-re-added real
file resumes correctly and ends up with the exact right total record
count, no duplicates, and that a file that changed in between correctly
falls back to a full reparse instead of trusting a stale checkpoint.
**923/923 tests passing** across the full suite (up from 907) -- no
regressions anywhere else.

Scoped deliberately: this only covers the plain single-file streaming
ingest path (the one a large `.log`/`.csv`/etc file actually uses).
Archives (`.zip`/`.tar`/`.gz`/`.rar`), JSON bundles, and CSV bundles are
unaffected -- they keep their exact prior behavior (unchanged file: skip
entirely via the existing fingerprint; anything else: full reparse from
byte 0).

### Manual test steps (for Gal)

1. Add a large log file (large enough that the import takes at least a
   few seconds -- big enough to click Cancel while it's still in
   progress).
2. Click Cancel partway through. Confirm the status message still shows
   the partial "kept" count, same as before this fix.
3. Add the SAME file again, unchanged. Watch `logscan.log`: instead of a
   long run of `add_records: stored 0/20000 records`, you should see a
   line like `Resuming previously-interrupted import: ... -- picking up
   at line N (M record(s) already stored from before, unchanged since
   then)`, and the import should finish in roughly the time it takes to
   read the REMAINING portion of the file, not the whole thing again.
4. Let it finish. Confirm the final total record count for that file is
   exactly right (use Log Explorer's source filter, or the "Recently
   added" count) -- no records lost, none duplicated.
5. As a safety check: add a large file, cancel it partway through, then
   genuinely edit/append to that same file (or replace it) before adding
   it again. Confirm it does a full re-read from the start this time
   (not a resume) -- the checkpoint must never be trusted once the file
   has actually changed.
6. Run `pytest tests/ -v` -- expect 923/923 passing (up from 907 in
   v4.9.96).

## v4.9.96 -- root-caused and fixed the "Not Responding" search freeze, plus a systemic time-limit safety net for every future search (2026-08-29)

Gal reported the app going fully "Not Responding" on a real Log Explorer
search (screenshot: `severity:unknown or severity:n/a or severity:warn or
severity:error`, stuck "Searching..."), and separately pasted real
`logscan.log` lines showing that exact search taking 995s and 680s (16.6
and 11.3 MINUTES) on two separate runs. Per Gal's own instruction ("take
your time with the solution, do full research before starting to fix"),
this was root-caused with a real, disk-backed 5,000,000-row benchmark
database built through this app's OWN `SearchService.add_records()` (so
its schema/indexes/pragmas/FTS triggers exactly match a real install),
using `EXPLAIN QUERY PLAN` and real timing rather than guessing --
findings and the full research trail are on file at
`claude/us58-search-freeze-root-cause-research.md` in the project docs.

**Root cause, confirmed via EXPLAIN QUERY PLAN, not guessed:** `severity:n/a`
compiles to a DIFFERENT database column (`is_reference_file`) than a plain
`severity:x` comparison (an existing, deliberate v4.9.73 fix -- see
`_REFERENCE_FILE_TAG_SQL`'s own comment in `compiler.py`). Gal's query OR's
several plain-severity leaves together with one `severity:n/a` leaf, then
ANDs the whole thing with a since/until time range. That combination --
an OR across two DIFFERENT columns, ANDed with a range on a third -- is
exactly the shape where SQLite's query planner has to make a cost-based
judgment call from real table statistics about whether to combine the
per-column indexes efficiently (`MULTI-INDEX OR`) or fall back to a full
table scan (`SCAN lr`) -- confirmed both plans actually occur for the
IDENTICAL query text depending on which indexes/statistics are present.
On a large, long-running real database, a full scan of millions of rows
is exactly the 11-17-minute stall Gal's own log timings showed. (An
earlier idea floated before this research -- that lowering the existing
`_TOTAL_MATCHES_SCAN_CAP` would help -- was checked and confirmed WRONG:
the cost lives in the WHERE clause's chosen query plan, not in the
cap/count logic, so a lower cap would not have changed anything.)

**Fix, both parts approved by Gal ("Im going with your recommendation"):**

1. **Targeted fix (search_service.py, `_severity_or_chain_values()` +
   `_union_severity_search()`):** when a search's parsed query matches
   this exact risky shape (an OR-chain of only plain severities and/or
   `severity:n/a`, with no severity checkboxes also narrowing it), the
   query is restructured into one `SELECT rowid ... WHERE <leaf> AND
   <time range> UNION SELECT rowid ... WHERE <next leaf> AND <time
   range> ...` per leaf. This FORCES SQLite to use one index per branch
   -- verified via `EXPLAIN QUERY PLAN` and a correctness check against
   a known-truth row count -- instead of leaving the full-scan-or-not
   decision up to the planner's statistics. Reproduces Gal's exact
   freeze query against the 5,000,000-row benchmark in 0.48s (down from
   the 995s/680s observed live).
2. **Systemic safety net (search_service.py, `_SEARCH_TIME_LIMIT_SECONDS`
   + `_with_search_time_limit`):** `_search()` as a whole is now wrapped
   with a 90-second SQLite `progress_handler`-based time limit -- ANY
   search that runs longer than that (this specific shape, or any other
   query shape not yet known to be risky, including the free-text search
   path which still has no cap of its own) is aborted and turned into a
   friendly, already-wired `QueryError` ("This search matched too much
   data to complete quickly -- try narrowing the time range or filters,
   then search again."), shown via Log Explorer's existing error label,
   instead of freezing the whole window for minutes. 90 seconds was
   chosen with real margin above the slowest CONFIRMED-legitimate search
   in the same research pass (46.759s, a large but correctly-working
   bounded search on cold disk cache), so this cannot turn a slow but
   successful search into a false failure.

**105/105 tests passing** in `test_search_service.py` (7 new: 3 for the
UNION rewrite's correctness and narrow triggering conditions, 1 for the
`_severity_or_chain_values()` recognizer itself, 3 for the time-limit
safety net -- aborts a genuinely pathological query near the configured
limit, leaves a normal fast search untouched, and does not swallow an
unrelated genuine `sqlite3.OperationalError`). **907/907 passing** across
the full suite -- no regressions anywhere else.

Also flagged during this research, NOT yet investigated or fixed (left
open, on file in the research doc): a newly-noticed `time_bounds()` call
appearing stuck on the main thread in a live py-spy dump taken mid-freeze,
and the free-text/FTS5 search path still having no cap or bound of its
own (backstopped only by the new 90s systemic limit above, not by any
targeted fix -- this is the still-open "Task #24" item).

### Manual test steps (for Gal)

1. Re-run your exact original query (`severity:unknown or severity:n/a
   or severity:warn or severity:error`, with the same or a similar
   since/until time range) against your real, existing database -- it
   should now return results in well under a second instead of freezing.
   Log Explorer should never show "Searching..." for more than a moment
   on this shape again.
2. To confirm the systemic safety net without needing a genuinely broken
   query: this is intentionally hard to trigger by hand now that the
   known risky shape is fixed -- no manual reproduction is expected here;
   its 3 automated tests (above) directly exercise the abort-and-recover
   behavior instead.
3. Run a few of your normal, everyday searches (a plain severity filter,
   a free-text search, a source/tag filter) -- confirm none of them are
   slower or behave any differently than before; this fix is meant to be
   invisible for every search that was already working correctly.
4. Run `pytest tests/ -v` -- expect 907/907 passing (up from 900 in
   v4.9.95).

## v4.9.95 -- two Windows-only test-fixture bugs fixed, not product bugs (2026-08-27)

Gal ran `pytest tests/ -v` on his own Windows machine (against v4.9.94)
and hit 2 real failures that don't reproduce in this project's own Linux
sandbox:

1. `test_record_file_fingerprint_twice_for_the_same_source_updates_in_place`
   -- `assert row_count == 1` failed with `assert 0 == 1`.
2. `test_ingested_files_table_gains_content_hash_column_on_an_existing_database`
   -- `assert service.file_fingerprint(...) == (42, 111.0)` failed with
   `assert None == (42, 111.0)`.

**Root cause, confirmed by reading the code, not guessed** -- both are
the SAME underlying mechanism, and it's the same class of gap as the
CRLF `write_text()` test-fixture bug found on 2026-08-19 during US-34:
US-64 (v4.9.91, "Add Logs no longer treats the same file as two
different sources") made `record_file_fingerprint()`/`file_fingerprint()`
store and look up the `ingested_files` table's key through a new
`_fingerprint_key()` helper (`os.path.normcase(os.path.normpath(path))`)
instead of the raw path string. `normcase()` is a no-op on POSIX (this
project's own Linux sandbox), but on Windows it also rewrites `/` to `\`
via `normpath()` -- so `"/logs/app.log"` is actually stored under the key
`"\logs\app.log"`, not the literal forward-slash string.

Both failing tests predate US-64 and query the raw `ingested_files`
table directly with the ORIGINAL forward-slash literal, bypassing
`_fingerprint_key()` entirely -- on Linux this is a no-op difference
(so these tests never caught anything wrong), but on Windows it means
the tests were checking for a key that was never actually written,
regardless of whether the real product behavior (which both tests were
otherwise correctly set up to exercise) was working. Confirmed by
simulating Windows path semantics in this sandbox (monkeypatching
`os.path.normcase`/`normpath` to the stdlib `ntpath` module, the same
technique this project's own US-64 tests already use) and reproducing
both exact failures here, then confirming the fix below resolves them.

**This is a test-fixture bug only, not a product bug** -- `_fingerprint_key()`
itself, and every place that calls it, was already correct; these two
tests just assumed querying "the same path string that was passed in"
is equivalent to querying "the same key the product code actually
stores it under," which stopped being true on Windows the moment US-64
shipped.

**Fix:** both tests now use `_fingerprint_key()` themselves when
building the raw SQL query/seed row, so they check against the exact
key the product code really uses on whatever platform runs the suite,
rather than a platform-dependent literal.

No product code changed. 900/900 tests passing (unchanged count --
test-only fix, no new tests needed since the existing ones now correctly
exercise the platform-independent behavior).

### Manual test steps (for Gal)

1. Run `pytest tests/ -v` again on your Windows machine against this
   build -- both previously-failing tests should now pass, with no
   change in the total pass count otherwise (898 passed before -> 900
   passed now, i.e. these 2 recovering, nothing else changing).

## v4.9.94 -- US-21: user & technical documentation (2026-08-27)

Per the original Log_Scan_Proj.docx Section 7 task breakdown, task 21
("Write user & technical documentation") -- this project's own division
of labor lists it as Claude-led (owner "Product Lead" in the original
docx, reassigned to Claude in this project's Gal-led/Claude-led split),
but it had never actually been picked up, and a stale status note had
mistakenly lumped it in with the Gal-led items that need his own
hands-on input. It doesn't -- this one just needed writing.

Two new documents in `docs/`:

- **`docs/USER_GUIDE.md`** -- how to use the app day to day: getting
  started, adding logs (drag-and-drop, archives, CSV/JSON bundles,
  skip-unchanged behavior, chunked large-file imports), Log Explorer
  (query syntax, filters, histogram click/drag-to-navigate, record
  detail/context lines), Overview Dashboard, Issues, Alert Center, a
  supported-formats overview, and a tips/troubleshooting section for
  the messages people actually see day to day ("already imported,
  skipped", an ERROR badge not meaning the import failed, etc.).
- **`docs/TECHNICAL_DOCUMENTATION.md`** -- architecture overview (the
  six-component pipeline), the `NormalizedLogRecord` schema, the query
  language grammar, a complete reference table of all 48 currently
  supported log formats grouped by category (verified by enumerating
  the actual `LOG_FORMATS` list in code, not written from memory), this
  project's format-extension process, how to run the test suite, and
  the build/packaging discipline this project follows.

No product code changed -- documentation only. Full suite re-run as a
sanity check regardless: 900/900 passing (unchanged from v4.9.93, as
expected for a docs-only change).

### Manual test steps (for Gal)

1. Open `docs/USER_GUIDE.md` -- confirm it reads clearly as a guide for
   using the app, and that the described behavior (Add Logs messages,
   Explorer query syntax, Dashboard click-to-navigate, etc.) matches
   what you actually see in the app.
2. Open `docs/TECHNICAL_DOCUMENTATION.md` -- spot-check a few entries in
   the "Supported log formats reference" table against formats you know
   the app supports.
3. Let me know if either document is missing something you'd expect, or
   if you'd like a different structure/audience split (e.g. a shorter
   quick-start on top of the full guide).

## v4.9.93 -- US-66: every bar on the Dashboard's graphs is now clickable, straight to Log Explorer (2026-08-27)

Per Gal: "Please open US to add to dash tab in the graph records that every record in graph will be able to be clicked and the relevant logs lines appear in log explorer."

**What already existed:** Dashboard's "Volume Over Time" and "Error Rate Trend" charts (`HistogramWidget`) already supported click-**and-drag** to select a time range and jump to Log Explorer filtered to it (US-14's original zoom gesture, already wired to `_navigate("explorer", ...)` in `dashboard_view.py`). What was missing was Gal's specific ask: a plain **click** on one bar, no drag needed.

### The fix

`HistogramWidget.mouseReleaseEvent()` -- a plain click (0px of drag) on a bar now also emits `rangeSelected`, scoped to just that one bucket's own (start, end) time span, instead of being a pure no-op as before. Because `DashboardView` already wires `rangeSelected` on both histograms straight to Log Explorer navigation, this one widget-level change is what makes every bar clickable -- no `dashboard_view.py` changes needed.

The tricky part: a plain click's first press/release pair is *identical*, event-for-event, to the first half of a double-click (which resets the zoom -- an existing, unrelated gesture). Emitting immediately on every click-release would fire a spurious single-bar zoom right before a real double-click's reset undid it. Fixed by deferring the click-navigation by exactly `QApplication.doubleClickInterval()` (a `QTimer`, cancelled in `mouseDoubleClickEvent()` if a second click actually lands within that window) -- a genuine single click still navigates, just a fraction of a second later than a drag-zoom does; a double-click's reset is never followed by a stray jump.

### Files changed

- `logscan_desktop_app/histogram_widget.py` -- `mouseReleaseEvent()` now schedules a deferred single-bucket `rangeSelected` emit on a plain click; `mouseDoubleClickEvent()` cancels it; new `_pending_click_timer`/`_suppress_next_click` state, `_cancel_pending_click()` helper.

### Tests

4 new tests in `tests/test_histogram_widget.py`: a plain click on a bar navigates to just that bucket's own range (after the deferred interval); clicking a different bar navigates to that bar's own range; a click with no buckets loaded doesn't crash or emit; a double-click's reset is never followed by a stray single-bar navigation, even after waiting past the deferred interval (the critical regression this fix must never cause). One existing test (`test_a_tiny_drag_is_treated_as_a_click_and_does_not_zoom`) renamed/updated to match the new, intentional behavior.

**900/900 passing** (up from 896 in v4.9.92).

### Manual test steps (for Gal)

1. Restart the app (loads this fix).
2. Go to the Dashboard tab. Click once (no dragging) on any single bar in "Volume Over Time."
3. Confirm it navigates to Log Explorer, filtered to just that bar's time window (a few minutes/hours/etc., whatever bucket width the chart is currently showing).
4. Same thing on "Error Rate Trend" -- click one bar, confirm it navigates to Log Explorer filtered to that bar's time window AND to ERROR/FATAL severity (matching what the link button below that chart already does for the whole range).
5. Confirm double-clicking the chart still resets the zoom as before, with no stray extra navigation happening right after.
6. Confirm click-and-drag across several bars still selects that whole dragged range, same as before this fix (unchanged).

## v4.9.92 -- US-59: closing the app mid-import could crash on "Cannot operate on a closed database" (2026-08-27)

US-59 was opened after Gal's own pytest teardown run crashed with `sqlite3.ProgrammingError: Cannot operate on a closed database` inside `record_file_fingerprint()`. Filed as "To Do" (not yet fixed) with three explicitly open questions: is this test-only or a real production gap; if real, which fix approach; if test-only, what does the test need. Gal then asked "how can I assist with US-59" -- the honest answer turned out to be nothing further was needed: re-reading the actual code settled all three questions directly.

**Root cause, confirmed real (not a test-only artifact):** a background `IngestWorker`/`StoreWorker` QThread emits its `finished_ok` signal at the very end of `run()`, over a queued cross-thread connection, and then `run()` returns. `QThread.isRunning()` going False only means that thread FUNCTION has returned -- it says nothing about whether the main thread's event loop has actually dequeued and processed that already-posted signal yet, since Qt's queued connections are inherently decoupled from thread lifetime. `MainWindow.closeEvent()` waits for exactly `isRunning()` to go False on each worker (`worker.wait(5000)`, `store_worker.wait(5000)`), then immediately calls `self.search_service.close()` -- with no step in between that lets the main thread's event loop actually dispatch a `finished_ok` signal that was posted just before the thread exited. A worker finishing in that narrow window has its queued signal delivered (`_on_worker_finished`/`_on_store_finished` -> `_finish_file()` -> `record_file_fingerprint()`) AFTER the connection is already closed -- a real user closing the app in that exact instant could hit the identical crash Gal's test surfaced, not just pytest-qt's teardown ordering.

### The fix

Considered restructuring `closeEvent()` to drain Qt's event queue (e.g. `QApplication.processEvents()`) between waiting for each worker and closing the database -- rejected: pumping events there risks letting `_finish_file()`'s own `_start_next()` call kick off ANOTHER background worker while the app is already mid-teardown, trading one narrow bug for a subtler one.

Instead, `SearchService.record_file_fingerprint()` -- the exact method that crashed -- now catches `sqlite3.ProgrammingError` around its insert/commit and logs a warning instead of letting the exception propagate up through the Qt slot chain, matching this codebase's established pattern of guarding at the precise point of risk rather than restructuring broader flow (see `watcher.py`'s OSError handling, `add_logs_view.py`'s `_on_store_error`/`_on_worker_error`). This is safe because a file reaching this point has already had its actual log records durably committed by `add_records()` earlier in the same flow -- the only thing lost when this guard fires is the fingerprint optimization itself (this file will simply be re-parsed, not silently skipped, the next time it's dropped in -- no data loss, just one avoidable re-parse of a file added in the last instant before the app closed).

### Files changed

- `logscan_desktop_app/search_service.py` -- new `import sqlite3`; `record_file_fingerprint()`'s insert/commit wrapped in `try`/`except sqlite3.ProgrammingError` with a dated comment block explaining the full race.

### Tests

3 new tests in `tests/test_search_service.py`: recording a fingerprint after `close()` no longer raises (the exact crash reproduced directly); it logs a warning naming the file; a normal call before `close()` is completely unaffected by the new guard (still round-trips through `file_fingerprint()` exactly as before).

**896/896 passing** (up from 893 in v4.9.91).

### Manual test steps (for Gal)

1. Restart the app (loads this fix).
2. This one is inherently timing-dependent and hard to trigger by hand (it needs the app to close in a sub-second window right as a background import finishes) -- there isn't a reliable manual repro. The safest verification is: drop a large file into Add Logs, then close the app immediately while it's still importing (the existing Cancel-and-wait behavior in `closeEvent()` should still apply cleanly, same as before this fix) -- confirm the app still closes normally with no crash dialog, same as always.
3. If you ever do see a "Cannot operate on a closed database" crash again after this build, it's no longer expected -- please send the exact logscan.log tail around the crash so it can be re-opened.

## v4.9.91 -- US-64: Add Logs no longer treats the same file as two different sources (2026-08-27)

US-64 was opened per Gal: "please add US to fix this anomaly," attached to two Add Logs screenshots showing `debug.log`, `complex_network_logs.txt`, `complex_network_logs.json`, and `complex_network_logs.csv` each listed TWICE in one session -- once as "already imported -- unchanged since last import, skipped" (INFO badge), and once freshly re-parsed with a real ERROR badge and record/error counts (e.g. `debug.log -- 154070 records - 6 errors`).

**Root cause, confirmed from code:** `AddLogsView._should_skip_unchanged()` and `SearchService.file_fingerprint()`/`record_file_fingerprint()` looked up and stored the `ingested_files` table's key via a byte-exact string match on whatever path string was passed in (`WHERE source = ?`), with no normalization anywhere. Windows treats file paths case-insensitively and tolerates mixed `/`/`\` separators and redundant `.`/`..` segments -- this app's lookup didn't, so the exact same physical file reached via two differently-spelled paths (a case difference, a separator difference) was recorded as two unrelated sources: one correctly recognized as already-imported, the other treated as brand new and fully re-parsed.

Separately disclosed and NOT part of this fix: the ERROR badge's "N errors" text on the fresh entry is working as designed (it means the file's parsed content includes real ERROR/FATAL-severity records) -- `complex_network_logs.txt`/`.json`/`.csv` are Gal's own known multi-vendor test fixtures that deliberately include a few genuinely critical-severity sample lines. The actual anomaly was purely the duplicate listing, not the error counts themselves.

### The fix

All three of `SearchService`'s fingerprint methods (`file_fingerprint`, `file_content_hash`, `record_file_fingerprint`) now normalize their `source` parameter through one new `_fingerprint_key()` helper before using it as the `ingested_files` table's key: `os.path.normcase(os.path.normpath(path))`. `normcase()` lowercases on Windows (case-insensitive filesystem) and is a no-op on POSIX (case-sensitive); `normpath()` collapses `/` vs `\` separator differences and redundant `.`/`..` segments on both. This only changes the fingerprint table's internal key -- it does not touch `log_records.source` (the value actually displayed/searched/filtered on), so existing search, filtering, and `resync_source.py` behavior is unaffected. Deliberately does NOT resolve symlinks (no `realpath()`) -- that's a different, rarer scenario than the case/separator mismatches this fix targets.

### Files changed

- `logscan_desktop_app/search_service.py` -- new `_fingerprint_key()` helper (with a dated comment block); `file_fingerprint()`, `file_content_hash()`, and `record_file_fingerprint()` all route their `source` parameter through it.
- `tests/test_search_service.py` -- 6 new tests: redundant-path-segment normalization; case-folding (simulated via monkeypatched `os.path.normcase`, since this sandbox's POSIX filesystem is case-sensitive); the actual US-64 bug reproduced directly (same file, two casings, now recognized as one source); the same for a `/` vs `\` separator difference (simulated via the stdlib's `ntpath` module, deterministic regardless of which OS runs the suite); confirmation that two genuinely different files sharing a filename in different folders still fingerprint independently (the one behavior that must NOT change); and that `file_content_hash()` shares the same normalized key as the other two methods.

### Tests

893/893 passing (up from 887 in v4.9.90): 6 new tests.

### Manual test steps (for Gal)

1. Restart the app (loads this fix).
2. Drag in the same file twice via Add Logs (e.g. rename nothing, just drop it twice, or drop it once then drop its containing folder).
3. Confirm the second drop shows "already imported -- unchanged since last import, skipped" and does NOT show up a second time with a fresh ERROR/INFO badge and record counts.
4. If you still see a file listed both ways, it's most likely two genuinely different files that happen to share a filename in different folders (which this fix correctly keeps separate) -- check each entry's full path (shown after the em-dash in the row) to confirm.

## v4.9.90 -- US-65: timestamp parsing no longer pays a per-line locale-lookup tax (2026-08-27)

US-65 was opened from a real py-spy dump Gal took against his own live process, 5M+ records into an active HDFS.log import ("stored 20000/20000 records" batches climbing from 7-9s to sustained 12-27s, spiking to 44s as the table grew past 5.2M rows). The dump caught the ingest thread "(active+gil)" here:

```
normalize (locale.py:403)
_parse_localename (locale.py:483)
getlocale (locale.py:597)
_getlang (_strptime.py:31)
_strptime (_strptime.py:529)
_strptime_datetime_datetime (_strptime.py:815)
_parse_timestamp (normalizer.py:257)
```

**Root cause:** `datetime.strptime()` calls `locale.getlocale()` at the top of every single invocation, win or lose, purely to decide whether its internal locale-derived format cache needs rebuilding. The 2026-08-25 "last winning format" fix (`_last_format_index`) already cut the number of strptime *attempts* per line from up to 12 down to 1 in the steady state -- but that one remaining, successful call still pays this fixed per-call tax, which has nothing to do with which timestamp shape is actually being parsed.

### The fix

Replaced the strptime-based lookup with a hand-rolled parser for each of the 12 supported timestamp shapes: one compiled regex plus a small function that builds the `datetime` directly from the matched digit groups -- no locale lookup anywhere in that path. The per-thread "last winning format" cache still works exactly as before, now picking which regex to try first instead of which format string. If a value structurally matches a shape but carries a token the hand-parser doesn't specifically recognize (an unrecognized month abbreviation, or a `%Z` timezone name other than the one real, evidenced value "UTC"/"GMT"), it falls back to the real `datetime.strptime()` for that one line only -- correctness is never traded for speed.

**Benchmarked** (200,000 calls on a real timestamp, warm cache both ways): 1.618s for the old warm-cache-but-still-strptime path vs. 0.601s for the hand-parse path -- a ~2.7x reduction in CPU time per timestamp, on every line of every file this app ingests (smaller than the epoch fast path's ~97x, since that fix eliminated up to 11 *failed* calls per line while this one eliminates the *one remaining successful* call's fixed tax -- but still a real, direct win everywhere, not just for Zeek/HPC's epoch-shaped lines).

### Files changed

- `logscan_desktop_app/_vendored_ingestion/normalizer.py` -- 12 new hand-parser functions plus their compiled regexes (`_TIMESTAMP_FAST_PARSERS`), a `_try_timestamp_format()` helper, and `_parse_timestamp()` rewired to use it instead of calling `datetime.strptime()` directly.
- `tests/test_parse_timestamp_locale_bypass_fastpath.py` -- new file, 8 tests: every one of the 12 known shapes resolves without ever calling `strptime()`; the fallback safety net engages (and still returns the correct answer) for an unrecognized month abbreviation and an unrecognized timezone name; the 2-digit-year century pivot and fractional-second padding match real `strptime()` behavior at their boundary values.
- `tests/test_parse_timestamp_format_cache.py` -- 2 tests updated: they used to count `strptime()` calls to prove the cache's benefit; now count regex-match attempts against `_TIMESTAMP_FAST_PARSERS`, since a cache hit no longer touches `strptime()` at all.
- `tests/test_parse_timestamp_epoch_fastpath.py` -- 1 test renamed and flipped: it used to assert a normal named-format timestamp still calls `strptime()`; now asserts the opposite (that's the whole point of this fix).
- `logscan_desktop_app/__init__.py` -- version bumped 4.9.89 -> 4.9.90.

### Tests

887/887 passing (up from 879 in v4.9.89): 8 new tests, 3 existing tests updated to match the new mechanism.

### Manual test steps (for Gal)

1. Restart the app (loads this fix).
2. Start a large import (the same kind of multi-million-record HDFS.log import that surfaced this).
3. Watch `logscan.log`'s `add_records: stored 20000/20000 records in ...s` lines -- the parsing-side contribution to that time should be measurably lower than before, though the insert/WAL-checkpoint cost documented separately (US-40 family) is unaffected by this fix and may still dominate at very large table sizes.
4. Optional: `py-spy dump --pid <PID>` again during a large import -- the ingest thread should no longer show up inside `locale.py`/`_strptime.py` for any of this app's known timestamp shapes.

## v4.9.89 -- US-63: five Zeek/Bro network log types now supported (dns.log, http.log, files.log, notice.log, weird.log) (2026-08-27)

US-63 was opened while sourcing real evidence for US-60: Gal pointed the device bridge at `C:\Users\galwo\OneDrive\Documents\Log_examples` expecting Hadoop files, and it turned out to hold something else entirely -- 2,000 hash-named subfolders, each a complete Zeek/Bro network capture bundle (likely a malware-sandbox-analysis dataset -- one real sample's `notice.log` shows a genuine `TeamCymruMalwareHashRegistry::Match` hit). Flagged to Gal as a real, unrelated finding rather than folded silently into US-60; he approved opening it ("yes please open USs") and later said "please proceed with the USs."

This app already supported two Zeek log types (`conn.log`, `modbus.log`, both from US-27). Five more, real and evidenced from one actual subfolder staged via the device bridge, were missing: `dns.log`, `http.log`, `files.log`, `notice.log`, `weird.log`. All five share Zeek's standard self-describing TSV shape (`#fields`/`#types` header comments, tab-separated data rows, `-`/`(empty)` for unset fields) -- see `claude/us-63-zeek-dns-http-files-notice-weird-log-format-notes.md` for the real header + first data line captured from each file.

### The fix

Same pattern already established for `conn.log`/`modbus.log` (US-27): one exact-tab-count anchored regex per data-row shape added to `LOG_FORMATS`, reusing the existing generic `#`-directive Zeek meta-line pattern for header/comment lines (no changes needed there -- it already matches any `#path` value). None of these formats carry a native severity field, so each gets a dedicated, real-field-based severity rule in `normalizer.py` -- never guessed from free text:

- `dns.log` -- `rcode_name` (`NOERROR` -> INFO, anything else -> WARN)
- `http.log` -- `status_code` (5xx -> ERROR, 4xx -> WARN, else -> INFO)
- `files.log` -- `timedout`/`missing_bytes`/`overflow_bytes` (`T` or nonzero -> WARN, else INFO)
- `notice.log` -- `actions` substring (ALARM/EMAIL/PAGE/DROP -> ERROR, LOG -> WARN)
- `weird.log` -- `notice` (`T` -> WARN, `F` -> INFO)

Timestamps needed no new code: Zeek's Unix-epoch-with-fractional-seconds format is already handled by `normalizer.py`'s existing epoch-float fast path (added originally for `zeek_modbus_data_row`, US-27). Message reconstruction recombines each format's real captured fields into one readable string (`normalizer.py`) rather than falling back to the raw tab-separated line, which would render as jumbled text in Log Explorer.

### Files changed

- `logscan_desktop_app/_vendored_ingestion/_vendored_parsers.py` -- 5 new `LOG_FORMATS` entries (`zeek_dns_data_row`, `zeek_http_data_row`, `zeek_files_data_row`, `zeek_notice_data_row`, `zeek_weird_data_row`), with a dated comment block.
- `logscan_desktop_app/_vendored_ingestion/normalizer.py` -- 5 new message-reconstruction blocks and 5 new severity-fallback blocks, one per format.
- `tests/test_zeek_dns_http_files_notice_weird_log_format.py` -- new file, 26 tests: real pasted lines used verbatim for format recognition, timestamp, message, and evidenced-severity assertions; synthetic-but-disclosed tests for severity branches not directly seen in the one real sample line per format (same precedent as `zeek_conn_data_row`'s RSTR/RSTOS0/RSTRH tests); a malformed-row defensive test; cross-format collision guards against the existing `conn.log`/`modbus.log` patterns.
- `logscan_desktop_app/__init__.py` -- version bumped 4.9.88 -> 4.9.89.

### Tests

879/879 passing (up from 853): 26 new tests.

**Honestly disclosed caveat:** built and verified from one real header + one real data line per format (pulled from a single actual subfolder via the device bridge), not a complete bulk run across all 2,000 subfolders in that dataset -- the same evidence-scale caveat already carried by `hpc_cluster_numbered_event` and the original US-61 HDFS fix. Worth re-running against more of that dataset if Gal ever points at it again, particularly for any `rcode_name`, `status_code`, or `actions` value not covered by the branches above.

### Manual test steps (for Gal)

1. Restart the app (loads this fix).
2. Add any of the five newly-supported Zeek log files (`dns.log`, `http.log`, `files.log`, `notice.log`, `weird.log`, from any of the subfolders in your `Log_examples` dataset) via Add Logs.
3. In Log Explorer, confirm rows show a real timestamp (not blank/1970), a readable reconstructed message (not a raw tab-separated line), and a real severity other than UNKNOWN.
4. If any of these files were already ingested under an older build, the usual fingerprint-skip caveat applies: run `resync_source.py --match "<filename>" --yes` (with LogScan closed) and re-add, or drop a not-yet-seen file from the dataset instead.

## v4.9.88 -- US-60: YARN container-diagnostics and JVM thread-dump lines no longer fragment into bogus UNKNOWN records (2026-08-26)

US-60 was opened on Gal's "Please open US to add support hadoop logs lines," with a screenshot of `container_1445182159119_0018_02_000001.log` showing UNKNOWN-severity rows with messages "Container killed on request. Exit code is 137" / "Container exited with a non-zero exit code 137". It stayed blocked until Gal uploaded a real, complete `Hadoop.zip` (978 real `container_*.log` files across 55 real applications, 49MB, 183,274 total records) -- including the exact file from the original screenshot.

**Root cause: NOT a missing `LOG_FORMATS` pattern.** 98.7% of every file already parses correctly via the existing `log4j_style_level_bracket_thread` pattern (shipped v4.9.23). This is the same class of bug as the Kryo `Serialization trace:` fix (US-39, v4.9.45): two real, fixed-shape continuation blocks have no leading whitespace and matched nothing in `_CONTINUATION_PATTERNS`, so each line became its own standalone unrecognized/UNKNOWN record instead of folding into the real, already-correctly-parsed log4j header line above it:

1. A YARN container-kill diagnostics pair (716 occurrences each across the real zip): `"Container killed on request. Exit code is <N>"` / `"Container exited with a non-zero exit code <N>"`, always immediately following a `"Diagnostics report from attempt_...: Container killed by the ApplicationMaster."` line.
2. A JVM jstack-style thread dump's two unindented header shapes (~50 occurrences): `"<N> active threads"` and `"Thread <N> (<name>):"` -- every indented line under each thread block (`  State:`, `  Stack:`, indented frames) already folded correctly via the existing generic-whitespace continuation rule; only these two header shapes didn't.

### The fix

Two new patterns added to `_CONTINUATION_PATTERNS` in `parser_layer.py` for the container-kill pair (exit code generalized to `\d+`, since only 137 was observed in this real data but the field is clearly variable), and two more for the thread-dump header shapes. No changes needed to `_vendored_parsers.py` or `normalizer.py` -- the header lines these continuations attach to were already parsed correctly.

**Verified against the COMPLETE real 978-file, 183,274-record zip** (not a sample): before this fix, 2,377 records (1.30%) were unrecognized with a non-blank message; after, 0. Genuinely blank lines still correctly land as their own `blank_line`-tagged records (US-46), unaffected.

### Files changed

- `logscan_desktop_app/_vendored_ingestion/parser_layer.py` -- 4 new `_CONTINUATION_PATTERNS` entries, with a full dated comment block.
- `tests/test_hadoop_yarn_container_killed_and_thread_dump_grouping.py` -- new file, 8 tests, using real excerpted lines from Gal's uploaded zip verbatim.
- `logscan_desktop_app/__init__.py` -- version bumped 4.9.87 -> 4.9.88.

### Tests

853/853 passing (up from 845): 8 new tests.

### Manual test steps (for Gal)

1. Restart the app (loads this fix).
2. Re-ingest any of your real `container_*.log` files (or the whole `Hadoop.zip` set) via Add Logs.
3. In Log Explorer, confirm the "Container killed on request..."/"Container exited with a non-zero exit code..." lines no longer appear as their own UNKNOWN-severity rows -- they should now be part of the "Diagnostics report from attempt_...: Container killed by the ApplicationMaster." record's detail (visible in the Record Detail panel's stack-trace area when you click that row).
4. If your files were already ingested before this fix (same dedup-on-reingest caveat documented elsewhere in this file), you'll need to run `resync_source.py` against them and re-add, or the old fragmented rows will keep showing their pre-fix severity.

## v4.9.87 -- US-61: HDFS.log (DataNode/NameNode) format now parses with real severity, not UNKNOWN (2026-08-26)

US-61 opened on Gal's "Please add US to add support in hdfs.log parsing," then sat blocked -- confirmed still open when he asked "does hdfs.log was fixed already" -- on getting a real sample of his actual HDFS.log lines (see `claude/us-61-hdfs-datanode-namenode-log-format-notes.md`). Gal then pasted two large, real excerpts of actual HDFS.log lines (not a screenshot, not a guess), the second one labeled "hdfs example". Both are the standard LogHub/loghub public HDFS_v1 dataset shape: Apache Hadoop HDFS DataNode/NameNode (`FSNamesystem`) log output covering block-replication activity, e.g.:

```
081109 203518 143 INFO dfs.DataNode$DataXceiver: Receiving block blk_-1608999687919862906 src: /10.250.19.102:54106 dest: /10.250.19.102:50010
081109 203518 35 INFO dfs.FSNamesystem: BLOCK* NameSystem.allocateBlock: /mnt/hadoop/mapred/system/job_200811092030_0001/job.jar. blk_-1608999687919862906
081111 082109 24259 INFO dfs.DataNode$DataTransfer: 10.250.10.6:50010:Transmitted block blk_-1608999687919862906 to /10.250.10.6:50010
```

Shape: `<YYMMDD> <HHMMSS> <PID> <LEVEL> <component>: <message>` -- a 6-digit date, 6-digit time (no separators within either half), a variable-length numeric PID/thread token, a level word, a single whitespace-free component/logger token ending in `:` (including Java inner-class names with a literal `$`, e.g. `dfs.DataNode$DataXceiver`), then free-text message.

### The fix

- New `hdfs_datanode_namenode_log` entry in `LOG_FORMATS` (`_vendored_ingestion/_vendored_parsers.py`), with named groups `timestamp`, `pid`, `level`, `logger`, `message`.
- New `_TIMESTAMP_FORMATS` entry in `normalizer.py`: `"%y%m%d %H%M%S"` (e.g. `"081109 203518"`). Nothing existing covered a 2-digit-year, no-separator-within-each-half shape. Same century-pivot behavior already relied on for `spark_log4j_slash_timestamp`'s `"%y/%m/%d %H:%M:%S"` applies (Python's `%y`: 00-68 -> 2000-2068), which correctly resolves `"08"` -> 2008 for this dataset.
- `level` accepts the full standard Hadoop/log4j vocabulary (`INFO|WARN|WARNING|ERROR|FATAL|DEBUG`) even though only `INFO` was directly observed in both real samples -- same reasoning already used for `openstack_nova_service_log`: it's the literal vocabulary this log family's own log4j config can emit, and `_SEVERITY_ALIASES` already maps every one of those tokens correctly, so accepting them costs nothing.

**Honestly disclosed, same caveat class as `hpc_cluster_numbered_event`:** verified against both of Gal's real pasted samples (100% matched, all INFO) but NOT against a complete uploaded HDFS.log file -- built from representative real excerpts, not a full file. Worth re-testing against the real file once Gal can upload one, particularly if it turns out to contain a level other than INFO or a component name not seen in either sample.

### Files changed

- `logscan_desktop_app/_vendored_ingestion/_vendored_parsers.py` -- new `hdfs_datanode_namenode_log` format entry, with a full dated comment block.
- `logscan_desktop_app/_vendored_ingestion/normalizer.py` -- new `"%y%m%d %H%M%S"` entry in `_TIMESTAMP_FORMATS`.
- `tests/test_hdfs_datanode_namenode_log_format.py` -- new file, 9 tests, using Gal's real pasted sample lines verbatim as fixtures.
- `tests/test_parse_timestamp_format_cache.py` -- added the new timestamp shape to the existing mutual-exclusivity check's example list (it asserts 1 example per `_TIMESTAMP_FORMATS` entry).
- `logscan_desktop_app/__init__.py` -- version bumped 4.9.86 -> 4.9.87.

### Tests

845/845 passing (up from 836): 9 new tests in `tests/test_hdfs_datanode_namenode_log_format.py`, plus 1 existing test updated (`test_parse_timestamp_format_cache.py`) for the new timestamp format entry.

### Manual test steps (for Gal)

1. Restart the app (loads this fix).
2. Ingest your real `HDFS.log` file via Add Logs.
3. In Log Explorer, confirm lines from that file no longer show severity UNKNOWN / format "unrecognized" -- they should show INFO (or whatever real level each line carries) and format `hdfs_datanode_namenode_log`.
4. Spot-check a few records' timestamps in the results table -- confirm the year reads as 2008 (or whatever year your real file's `YYMMDD` values encode), not 1908/2108, and the date/time otherwise matches the raw line (e.g. `081109 203518` -> 2008-11-09 20:35:18).
5. If any lines in your real file still come back "unrecognized" (e.g. a level word other than INFO, or a component/message shape not covered above), please paste a few of those specific lines -- that's the fastest way to close the gap the sample-only caveat above flags.

## v4.9.86 -- Alert Center: nudge the top-level window too, not just the list widgets (2026-08-26)

Asked directly whether resizing the window still fixes the missing-buttons recurrence: **"yes resizing the alerts window fix the missing buttins issue"** -- confirmed AGAIN, on v4.9.82, which already shipped v4.9.81's automated list-widget-level resize nudge. That the bug still needed a real window resize to clear, even with the automated nudge already running on every render, is direct evidence the nudge wasn't reaching the actual gap: it only resizes `self.alerts_list`/`self.history_list`, not the window Gal actually drags.

### Why that's not the same thing

Dragging the window's edge forces Qt to re-run layout for the WHOLE widget chain, top-down: `MainWindow` -> `QStackedWidget` -> `AlertsView` -> `QTabWidget` -> each `QListWidget` -> every row's item widget. Resizing just the list widgets only forces a relayout of items *within* an already-correctly-sized list -- if the real gap sits a level higher (this view's own geometry, or the tab widget's, never having been fully propagated during a live re-render), nudging the list widgets alone can't reach it.

### The fix

`_render_lists()` now also nudges `self.window()` -- the real top-level `MainWindow` once this view is embedded in it -- through the same "+1px, then immediately back" resize, right after the existing list-widget nudges. Same guard (a no-op before the window has real on-screen geometry). This is the most literal possible automation of the exact action Gal has now confirmed twice actually works, rather than a guess at which level of the widget tree is equivalent.

**Still honestly disclosed:** the same sandbox-vs-real-desktop gap noted in v4.9.81 applies here too -- headless Qt in this environment doesn't reproduce a real window manager's resize-driven geometry propagation faithfully enough to prove this closes the gap end-to-end. What's verified here is that the nudge fires correctly (a unit test confirms the resize-and-back pair happens on `self.window()`), not that it eliminates the clipping on Gal's real machine -- that needs his own confirmation after restarting.

### Files changed

- `logscan_desktop_app/views/alerts_view.py` -- `_render_lists()` gained a second nudge block, after the existing list-widget one, targeting `self.window()`.
- `tests/test_alerts_view.py` -- 1 new test, `test_render_lists_also_nudges_the_top_level_window`, mirroring the existing list-widget nudge test's approach.
- `logscan_desktop_app/__init__.py` -- version bumped 4.9.85 -> 4.9.86.
- `README.md` -- this section, plus a "Test results" update.

### Tests

836/836 passing (up from 835): 1 new test in `tests/test_alerts_view.py`.

### Manual test steps (for Gal)

1. Restart the app (loads this fix).
2. Watch for the missing-buttons bug over the next few days of normal use, especially during a long import (the same trigger as both prior recurrences).
3. If it still happens: please note whether resizing the window still fixes it in that moment (confirms the mechanism is still the same one) and roughly what was on screen/running at the time -- that's the next diagnostic step if this doesn't fully close it.
4. If it does NOT happen again under the same conditions that used to trigger it (a long import running while Alert Center is open and live-updating), that's the strongest confirmation available that this closes the gap.

**2026-08-26 addendum:** Gal reported "alerts bug reproduced in 4.9.85" with a screenshot, i.e. on the build that has v4.9.81's list-widget-level nudge but NOT this v4.9.86 window-level nudge -- exactly the build/fix combination this section's own root-cause analysis predicts would still show the bug. This is consistent evidence for (not yet proof of) the diagnosis above, not a new data point against it. v4.9.86 itself has been built, tested (836/836 passing), and delivered to Gal as a file, but per his explicit "please don't update my env," it has NOT been pushed to his device -- that needs a fresh go-ahead from him first.

## v4.9.85 -- US-62: context-lines index build no longer races itself across concurrent row clicks (2026-08-26)

**Same live `py-spy dump` that confirmed v4.9.84 (below) also caught a second, unrelated mechanism live**: two separate threads both inside `ensure_context_lines_index()` (`schema.py`) at the same moment. Gal's own `logscan.log` from that window confirms it directly:

```
ensure_context_lines_index: built idx_log_records_source_line in 214.541s
context_lines: 301 records in 0.004s (source='C:/LocalLOGS/HDFS_v1.zip/HDFS.log' target_line=4800000)
ensure_context_lines_index: built idx_log_records_source_line in 214.770s
context_lines: 301 records in 0.006s (source='C:/LocalLOGS/HDFS_v1.zip/HDFS.log' target_line=4800000)
_on_row_clicked: full click->detail cycle took 214.913s
_on_row_clicked: full click->detail cycle took 217.347s
```

The SAME one-time index build ran twice, back to back, 0.2s apart -- each paying the full ~215s cost. This is not a crash or data-corruption risk (the v4.9.15 `CREATE INDEX IF NOT EXISTS` fix already made a race like this safe from that angle), but it is real, avoidable wasted time: Gal's second row click that day took 217.347s end-to-end for what should have been a near-instant lookup once the index already existed.

### Root cause

Each row click that needs a context-lines lookup runs on its own `ContextLinesWorker` background thread, and each worker opens its **own separate** SQLite connection to the same on-disk database (deliberately -- see `context_lines_worker.py`'s own docstring for why). `ensure_context_lines_index()`'s existence check is a plain, uncoordinated `sqlite_master` read: if two clicks land close together, both connections can pass that check (see "index doesn't exist yet") before either has committed its own build, so both proceed to build it, one after the other, each paying the full cost.

This is exactly the kind of reentrancy the app's own nested-QEventLoop design (v4.9.15, used so a slow background lookup doesn't freeze the window) makes possible in the first place -- see v4.9.84's writeup and the "cross-view nested-search reentrancy" note under US-58 for the same underlying shape recurring in different code paths across this project.

### The fix

A new in-process lock, one per database file path (`_context_lines_index_lock_for()`, keyed via `PRAGMA database_list` so unrelated databases -- e.g. separate `:memory:` connections in tests -- never serialize against each other). `ensure_context_lines_index()` now acquires this lock before its existence check. The first caller still pays the real, unavoidable ~215s build cost the first time. The second caller now blocks on this lock instead of racing SQLite's own write lock -- once the first caller finishes and releases it, the second's existence check (still the very first thing it does after acquiring the lock) sees the index already exists and returns immediately. Net effect: the second click still waits behind the first build in progress (nothing eliminates that -- the index genuinely isn't built yet), but it no longer pays a SECOND full ~215s build on top of it.

### Files changed

- `logscan_desktop_app/_vendored_storage/schema.py` -- new `_CONTEXT_LINES_INDEX_LOCKS` / `_CONTEXT_LINES_INDEX_LOCKS_GUARD` module-level state, new `_context_lines_index_lock_for()` helper, `ensure_context_lines_index()` now wraps its body in the per-db-path lock.
- `tests/test_context_lines_index_lazy_build.py` -- 3 new tests: the lock is shared across connections to the same db path, separate for different db paths, and (the core regression test) a real two-thread concurrency test confirming `CREATE INDEX` executes only once even when both threads' pre-checks would otherwise race.
- `logscan_desktop_app/__init__.py` -- version bumped 4.9.84 -> 4.9.85.
- `README.md` -- this section, plus a "Test results" update.

### Tests

835/835 passing (up from 832): 3 new tests in `tests/test_context_lines_index_lazy_build.py`. The one pre-existing, unrelated flaky test disclosed under v4.9.83/84 (`test_two_concurrent_ingest_style_writers_never_overlap_inside_the_write_path`, a race in that test's own two-real-threads setup) did not reproduce during this run.

### Manual test steps (for Gal)

1. Restart the app (loads this fix).
2. Reproduce the original trigger as closely as possible: right after upgrading (so the index genuinely needs to be built fresh), click two different result rows in quick succession in Log Explorer, ideally in different source files, while a large import is running in the background.
3. Check `logscan.log`: you should see `ensure_context_lines_index: built idx_log_records_source_line` logged only ONCE, not twice, even if you clicked quickly. The second click's own `_on_row_clicked: full click->detail cycle took ...` line should be close to whatever the first build's total time was (it still has to wait for that same build), not roughly double it.
4. Once the index exists, click through several more rows quickly -- each `_on_row_clicked` cycle should now be fast (well under a second), same as before this index was ever needed.

## v4.9.84 -- bound the ROW-FETCH half too, via `_ROW_FETCH_SCAN_CAP` -- direct py-spy confirmation (2026-08-26)

**Right after v4.9.83 shipped, Gal sent a live `py-spy dump` of his own running app**, catching the exact mechanism in the act, two threads at once:

```
Thread 1400 (active)
    _search (logscan_desktop_app\search_service.py:1147)
    search (logscan_desktop_app\search_service.py:981)
    run (logscan_desktop_app\search_worker.py:57)
Thread 40944 (idle)
    checkpoint_wal_truncate_with_retry (...\schema.py:165)
    _add_records_locked (...\search_service.py:630)
    add_records (...\search_service.py:532)
    ... (streaming ingest call chain) ...
```

Line 1147 (in the v4.9.82 code Gal was actually running) was the exact broad-filter row-fetch query -- `SELECT * FROM log_records lr WHERE {where_sql} ORDER BY lr.ingested_at DESC LIMIT ?` -- caught actively executing at the same instant the import thread was stuck retrying its post-insert WAL checkpoint. Live logs from the same window showed this escalating in real time as the match count grew: `search: ... 1996/78067 matches in 1483.086s`, then `2000/3422491 matches in 50.515s`, then `.../3562491 matches in 170.706s`, with `add_records: WAL checkpoint after large insert finished in 206.471s` right alongside it.

This is exactly the "honestly NOT fixed here" half flagged in v4.9.83's own writeup -- confirmed live, not just benchmarked.

### Investigation

Confirmed directly against the same real 11M-row benchmark database: **neither** `ORDER BY ingested_at DESC` **nor** `ORDER BY rowid DESC` avoids the blocking sort once the planner has committed to `MULTI-INDEX OR` for the WHERE clause -- the union of the two index scans doesn't come out in rowid order either. A plain `LIMIT` on that query (even with no ORDER BY change) still can't stop early: it was measured **slower** than today's query (101s at a 50,000-row LIMIT, vs. the original's own cost) because the sort has to fully complete before any row can be returned, and only then does `LIMIT` trim the output.

### The fix

`_bounded_rows()` forces SQLite away from the OR-indexed plan entirely, using `NOT INDEXED` on `log_records` combined with capping the **input** (not the output): an inner `SELECT * FROM log_records NOT INDEXED ORDER BY rowid DESC LIMIT ?` subquery, confirmed via `EXPLAIN QUERY PLAN` to produce a plain `SCAN log_records` -- no sort operator at all, since a rowid-keyed B-tree can be walked backward directly. The outer query then applies the real filter and the real `ORDER BY ingested_at DESC` / final `LIMIT` against only that bounded subset. Verified: 0.03s / 0.09s / 0.21s in this sandbox for scan caps of 50,000 / 200,000 / 500,000 rows -- a real, linear, predictable cost ceiling that cannot degrade into minutes, unlike the old query.

This bounded path is used **only** once `_bounded_count()` (v4.9.83) has already confirmed the query is broad (`true_total` capped at `_TOTAL_MATCHES_SCAN_CAP`) -- an ordinary, narrow search is completely unaffected and keeps its exact, guaranteed most-recent-first ordering unchanged.

**Honestly disclosed trade-off:** the bounded path scans the most recent `_ROW_FETCH_SCAN_CAP` (100,000) rows by rowid, then filters and sorts only that window. For Gal's own real problem-view queries (broad, dense, growing) this is expected to almost never under-return -- but in the extreme case where a broad query's matches are concentrated in much older data outside that window, the shown page could have fewer than `limit` rows even though `total_matches` reports many more exist. Same "shown count can honestly be less than the reported floor" precedent this file's own tag-hiding branch already uses -- not a new kind of imprecision, and exactly the trade-off Gal signed off on before this was built.

### Files changed

- `logscan_desktop_app/search_service.py` -- new `_ROW_FETCH_SCAN_CAP` constant and `_bounded_rows()` method; `_search()`'s Field/FieldIn-only branch now calls it whenever `_bounded_count()` reports a capped total, instead of the plain sorted fetch.
- `tests/test_search_service.py` -- 3 new tests: `test_search_uses_bounded_row_fetch_when_total_matches_is_capped` (confirms the `NOT INDEXED` query runs via `set_trace_callback`), `test_search_does_not_use_bounded_row_fetch_below_the_scan_cap` (confirms narrow queries are unaffected), `test_bounded_row_fetch_returns_rows_ordered_by_recency` (confirms the bounded path still returns correctly-ordered, correct results).
- `logscan_desktop_app/__init__.py` -- version bumped 4.9.83 -> 4.9.84.
- `README.md` -- this section, plus a "Test results" update.

### Tests

832/832 passing (up from 829): 3 new tests in `tests/test_search_service.py`.

### Manual test steps (for Gal)

1. Restart the app (loads this fix).
2. Run your default problem-view search (or any broad OR'd filter) against your real, large, actively-growing database.
3. If `total_matches` is capped (status line says "at least 50,000" or similar), the search itself should now return quickly -- no more multi-minute stalls, and no more `add_records` stalls piling up behind it waiting for the WAL checkpoint.
4. The shown page should still look like your most recent matching records. If you ever notice a broad search's results looking oddly old/sparse (fewer rows than expected, or clearly missing very recent activity you know exists), that would mean the bounded window under-returned -- please flag it with the exact query and roughly how large your database was at the time.

## v4.9.83 -- bound the COUNT half of a broad Log Explorer search's cost via `_TOTAL_MATCHES_SCAN_CAP` (2026-08-26)

**Gal confirmed the "second, separate, still-open issue" flagged at the bottom of v4.9.82's own writeup below**: asked what was running during the two multi-hour `add_records` stalls (3633.820s, 14448.558s), his answer was "only search was running" / "and imports" -- confirming this is the same mechanism `ensure_query_planner_stats()`'s v4.9.80 writeup already documented (a long-running search holds a WAL read snapshot open for its whole duration, so the concurrent import's own checkpoint can't truncate the WAL until the search finishes, and every subsequent insert gets slower for as long as that takes) -- just recurring worse, at bigger scale.

Gal then uploaded a fresh, real `logscan.log` with new, sharper evidence:

```
search: 1996/78067 matches in 1483.086s   (~24.7 minutes)
search: 1996/78118 matches in 1567.318s   (~26.1 minutes)
```

Both for his own default problem view, `severity:unknown or severity:n/a` -- a query matching only ~78,000 of ~11 million rows (a highly selective ~0.7%), yet still taking over 24 minutes each time, with every fix through v4.9.82 already in place and running (ANALYZE stats present and fresh, `is_reference_file` correctly indexed and backfilled -- confirmed directly in this same log: `ensure_reference_file_index: backfilled is_reference_file on 0 existing row(s) in 0.000s`, i.e. already done in an earlier session).

### Investigation

Confirmed directly against a real 11-million-row benchmark database, built with the exact same index/stats setup (`is_reference_file` column + index, `ANALYZE` run): `EXPLAIN QUERY PLAN` on this query's shape (`severity = ? OR is_reference_file = 1`, `ORDER BY ingested_at DESC LIMIT`) shows:

```
MULTI-INDEX OR
  SEARCH lr USING INDEX idx_log_records_severity (severity=?)
  SEARCH lr USING INDEX idx_log_records_is_reference_file (is_reference_file=?)
USE TEMP B-TREE FOR ORDER BY
```

SQLite correctly uses both indexes to find every matching row (no full table scan) -- but since neither index returns rows in `ingested_at` order, it **must** fully materialize and sort every single matching row in a temp B-tree before `ORDER BY`/`LIMIT` can trim the result down to a page. A sort is a *blocking* operator: it cannot emit a single output row until it has consumed all of its input. Its cost scales with the **total match count**, not with how few rows are ever actually shown -- confirmed directly: an unbounded exact `COUNT(*)` of a ~2.8-million-row match took 1.38s in this sandbox; the equivalent row-fetch with `ORDER BY ... LIMIT` took over 19s for the same query, and a simpler single-index variant with only 78,000 matches (mirroring Gal's real match count) still took 0.18s in this sandbox alone for the row-fetch -- these numbers, run through this project's own repeatedly-confirmed real-disk-is-30-300x-slower-than-this-sandbox gap, land squarely in the range of Gal's real 1483s/1567s.

This is a genuinely different mechanism from every earlier search-slowness fix in this project's history (v4.9.3's `COUNT(*) OVER()` double-evaluation, v4.9.7's no-filter full-table count, v4.9.68's broad-filter COUNT/SELECT split, v4.9.73's `is_reference_file` indexing, v4.9.80's ANALYZE stats) -- every one of those was about avoiding *redundant* work or a *misestimated* query plan. This one is a fundamentally blocking SQL operator that no amount of avoiding redundant work routes around.

### The fix (partial, honestly scoped)

Added `_TOTAL_MATCHES_SCAN_CAP = 50_000` and a new `SearchService._bounded_count()` method, used in place of the old unbounded `self._count(clauses)` call for any Field/FieldIn-only ("BROAD-FILTER FIX"-eligible) query. The new query has **no `ORDER BY`** -- confirmed via `EXPLAIN QUERY PLAN` that this lets SQLite stop the instant it finds `_TOTAL_MATCHES_SCAN_CAP` matching rows, regardless of which index/OR strategy the planner picks, dropping the same 2.8-million-row-match COUNT from 1.38s to 0.007s in this sandbox (roughly 200x faster) -- and scales cheaply and linearly below that (0.03s at the cap itself).

If the true match count is below the cap, this returns the exact number (unaffected -- SQLite simply runs out of matching rows first). Only a query whose true match count meets or exceeds the cap gets a floored, approximate result -- and Explorer's own existing "Showing N of **at least** M matching records" wording (`explorer_view.py`, already in place for the no-filter and tag-hiding cases) already renders that honestly, with **zero UI changes needed**.

**Honestly scoped, not the whole fix:** this only bounds the COUNT half of the query. The actual page of ROWS returned to Explorer pays the identical "sort everything before LIMIT" cost, confirmed in the same benchmark to be the larger share of the real 1483s/1567s. Bounding that side safely requires deciding what "a page of results" means once the exact most-recent matches can no longer be guaranteed without the full sort -- a real trade-off, explicitly **not yet approved**, flagged to Gal directly rather than silently changed. Asked and confirmed only the COUNT-bounding half described above before building it.

### Files changed

- `logscan_desktop_app/search_service.py` -- new `_TOTAL_MATCHES_SCAN_CAP` constant (full writeup in its own comment) and `_bounded_count()` method; `_search()`'s Field/FieldIn-only branch now calls it instead of the old unbounded `self._count(clauses)`.
- `tests/test_search_service.py` -- 3 new tests: `test_bounded_count_query_has_no_order_by` (confirms the query shape via `set_trace_callback`), `test_search_reports_the_exact_total_when_below_the_scan_cap`, `test_search_caps_total_matches_and_reports_at_least_above_the_scan_cap` (inserts 50,500 real matching records and confirms the reported total is exactly the 50,000 cap, not 50,500).
- `logscan_desktop_app/__init__.py` -- version bumped 4.9.82 -> 4.9.83.
- `README.md` -- this section, plus a "Test results" update.

### Tests

829/829 passing (up from 826): 3 new tests in `tests/test_search_service.py`. (One pre-existing test, `test_two_concurrent_ingest_style_writers_never_overlap_inside_the_write_path`, failed once with a `database is locked` error during a full-suite run but passed 3/3 in isolation immediately after -- a genuine race in that test's own two-real-threads setup, unrelated to this change; not touched here.)

### Manual test steps (for Gal)

1. Restart the app (loads this fix).
2. Run your default problem-view search (`severity:error or severity:warn or severity:unknown or severity:n/a`, or any broad OR'd filter) against your real, large database.
3. If the true match count is very large, the status line should now say "Showing 2,000 of at least 50,000 matching records" (or similar) rather than an exact multi-million number -- and the search itself should return noticeably faster than before, though **not necessarily instant**, since the row-fetch half of the cost (see above) is not bounded by this fix yet.
4. Please let me know whether this cuts the search time meaningfully, and whether you'd like the row-fetch half addressed next (it's the bigger remaining cost, but fixing it means accepting the same kind of "at least/approximate" trade-off for which rows get shown, not just the total count).

## v4.9.82 -- real regression fix: bound the v4.9.80 ANALYZE fix's own cost via `PRAGMA analysis_limit` (2026-08-26)

**A real, disclosed regression in v4.9.80/v4.9.81's own fix, found from Gal's live logscan.log while `conn.log` was still importing overnight.** Two lines that should never have been possible if v4.9.80's own honest disclosure had been fully borne out:

```
add_records: periodic ANALYZE log_records finished in 1068.704s
...
add_records: periodic ANALYZE log_records finished in 337.795s
```

Nearly 18 minutes, then 5.6 minutes, for a statistics refresh that v4.9.80's own writeup called "cheap enough at this scale that a staleness check would cost about as much as just doing the work." That claim was wrong at Gal's real scale, and this is directly why: `_add_records_locked()` runs this ANALYZE call synchronously, holding `_ADD_RECORDS_WRITE_LOCK` for its entire duration -- an 18-minute ANALYZE is itself a new multi-minute ingest stall, the exact class of problem this whole investigation started out trying to fix.

### Root cause

An unbounded `ANALYZE log_records` does a real full-table scan per index -- this table has 7 B-tree indexes plus FTS5, so that's several real full passes over the whole table. A synthetic 11-million-row benchmark in this sandbox (the same database file built for v4.9.80's own benchmark) measured this at 29.671s -- worse than the 3.856s originally reported for the same operation, and still nowhere near Gal's 1068.7s/337.8s. This confirms, with real evidence, the disk-I/O gap v4.9.80's own writeup flagged as an *unconfirmed* risk ("a real disk-I/O component ... that this sandbox doesn't reproduce") -- it wasn't hypothetical. It's real, and roughly 30-300x worse than anything measurable here.

### The fix

`PRAGMA analysis_limit=1000` set immediately before every `ANALYZE log_records` call, at both call sites (`ensure_query_planner_stats()`'s one-time bootstrap and `_add_records_locked()`'s periodic refresh) -- SQLite's own documented mechanism (available since 3.32.0) for bounding ANALYZE to a fixed sample size per index instead of a full scan; SQLite's own docs recommend pairing this exact pragma with periodic re-analysis of a large, growing table.

**Verified directly, not assumed:** against the same real 11-million-row synthetic database, `analysis_limit=1000` cut ANALYZE's cost from 29.671s to **0.002s** in this sandbox -- a ~15,000x reduction -- while still producing real, usable statistics (confirmed: `sqlite_stat1` still gets populated with real values). 1,000 sampled rows per index is plenty to tell the query planner "this column is highly selective" vs. "this matches almost everything," which is the only distinction that mattered for the original v4.9.80 bug -- it was never about knowing exact row counts, just avoiding a catastrophically wrong query plan.

### Files changed

- `logscan_desktop_app/_vendored_storage/schema.py` -- `ensure_query_planner_stats()` now sets `PRAGMA analysis_limit=1000` before its bootstrap `ANALYZE`; docstring updated with the full real-evidence writeup.
- `logscan_desktop_app/search_service.py` -- `_add_records_locked()`'s periodic re-ANALYZE now sets the same pragma before its own `ANALYZE` call; both comments updated.
- `tests/test_query_planner_stats.py` -- 2 new tests, both using `set_trace_callback` to confirm `PRAGMA analysis_limit` is actually issued, in the right order, before each of the two `ANALYZE` call sites.
- `logscan_desktop_app/__init__.py` -- version bumped 4.9.81 -> 4.9.82.
- `README.md` -- this section, plus a "Test results" update.

### Tests

826/826 passing (up from 824): 2 new tests in `tests/test_query_planner_stats.py`.

### Manual test steps (for Gal)

1. Restart the app (loads this fix).
2. During a long import, watch for `add_records: periodic ANALYZE log_records finished in X.XXXs` when it next fires (every ~1,000,000 records) -- it should now be well under a second, not multiple minutes.
3. If you still see a multi-minute or multi-hour `add_records: stored 20000/20000 records in X.XXXs` line that is NOT immediately followed by a "periodic ANALYZE" line, that is a SEPARATE, still-open issue (see the note below) -- please flag it with whatever you were doing at that moment (a search running in Explorer, Alert Center open, etc.).

### A second, separate, still-open issue -- flagged honestly, not yet fixed

The same log excerpt that surfaced the ANALYZE regression also shows two much larger outliers that this fix does **not** address:

```
add_records: stored 20000/20000 records in 3633.820s   (~1 hour)
add_records: stored 20000/20000 records in 14448.558s  (~4 hours)
```

Neither is adjacent to an ANALYZE log line -- these are the raw `insert_many()` time itself, confirmed by where the elapsed-time log statement sits in the code relative to the ANALYZE/checkpoint blocks (it's logged first, before either). This is the same "something holds a long-lived WAL read snapshot open, blocking checkpoint truncation and slowing every subsequent write" mechanism this whole investigation originally found (the search-vs-checkpoint bug) -- still recurring, and now worse than the original 3.03-hour outlier that started this investigation. v4.9.80/v4.9.81 made ordinary searches much faster when they run, but did not eliminate whatever is still holding a snapshot open for hours at a time. Not yet root-caused against direct evidence of what was running during those two specific windows (08:03 and 12:08) -- needs Gal's confirmation of what he was doing at those times (a live Explorer search left running, Alert Center open, anything else reading heavily) before a further fix can be proposed with confidence, per this project's "confirm before fix" discipline.

## v4.9.81 -- Alert Center: automate the "resize fixes the missing buttons" workaround (2026-08-26)

Gal, after upgrading to v4.9.80 and confirming the ANALYZE fix's real
performance win: **"its the missing alert button bug came back"** -- a
recurrence of the same symptom v4.9.66/the 2026-08-24 fix addressed
(Acknowledge/Resolve/Manage Rules buttons absent from Alert Center).

### Investigation

A full re-read of `alerts_view.py` confirmed every part of the existing
fix is still present and correctly wired, in every code path: `__init__`'s
`layout().activate()`, `_render_lists()`'s `doItemsLayout()` calls, the
2026-08-24 stale-item-widget-detach fix
(`_clear_list_widget_with_item_widgets()`), and the conditional
Acknowledge-button logic in `_add_active_row()`. Nothing had regressed in
the code itself.

Follow-up questions to Gal narrowed down what was different this time:
resizing the window makes the buttons reappear again (same symptom as
the original bug), and it happened **while a large import was actively
running** -- i.e. on a live `resultsChanged`-driven re-render of an Alert
Center that was already on screen (his own `logscan.log` shows
`add_records` completions, each one firing `resultsChanged`, roughly
every 8-10s during a long ingest) -- not on first construction, which is
the one case the existing 2026-08-24 regression tests actually exercise.

**Honest disclosure:** several headless (`QT_QPA_PLATFORM=offscreen`)
experiments were run to try to pin the exact remaining Qt timing
mechanism (leading theory: a word-wrap/heightForWidth-dependent
`sizeHint()` computed before a row widget has ever been given a real
column width). These gave inconsistent, untrustworthy results -- the
offscreen test platform doesn't reproduce a real window manager's
resize-driven geometry propagation faithfully enough to trust either
way. Same category of sandbox-vs-real-desktop gap already disclosed for
the v4.9.80 ANALYZE benchmark. Rather than guess at Qt internals that
couldn't be verified here, the fix below directly automates Gal's own
**confirmed, working** resize workaround instead of depending on the
exact mechanism.

### The fix

`_render_lists()` now nudges both `alerts_list` and `history_list` through
a real resize (out one pixel, then immediately back) right after adding
every row and calling `doItemsLayout()` -- on every render, not just at
construction. This forces the same underlying Qt resize-driven relayout
pass a manual window resize does, automatically, instead of requiring
Gal to trigger it by hand every time. Guarded to be a no-op before either
list widget has ever been given real on-screen geometry (nothing to
nudge yet -- initial construction is already covered by `__init__`'s own
`layout().activate()`).

This is **not presented as a proven fix** for the exact mechanism -- it's
a low-risk, evidence-grounded mitigation (it replicates something Gal
directly confirmed works) shipped while the precise Qt internals remain
unconfirmed in this sandbox.

### Files changed

- `logscan_desktop_app/views/alerts_view.py` -- `_render_lists()` gained
  the resize-nudge block after its existing `doItemsLayout()` calls.
- `tests/test_alerts_view.py` -- 2 new tests: one shows the view for real
  (unlike the existing 2026-08-24 tests, which deliberately never show
  it) and triggers a live `_rebuild()` to cover the specific moment Gal's
  logs point at; the other confirms the resize-nudge itself actually
  fires on a normal render.
- `logscan_desktop_app/__init__.py` -- version bumped 4.9.80 -> 4.9.81.
- `README.md` -- this section, plus a "Test results" update.

### Tests

824/824 passing (up from 822): 2 new tests in `tests/test_alerts_view.py`.

### Manual test steps (for Gal)

1. Start (or continue) a long import so `resultsChanged` fires
   repeatedly in the background.
2. While it's running, navigate into Alert Center and stay on it for at
   least one full ingest-chunk cycle (roughly 8-10s per your own logs) so
   at least one live rebuild happens while you're looking at it.
3. Confirm Acknowledge/Resolve buttons on active rows, and the "Manage
   Rules…" button in the header, are all visible without needing to
   resize the window.
4. If it still happens: please note whether it's EVERY row or only
   alerts that appeared/changed while you were already on the page --
   that would help narrow the remaining mechanism further, since this
   fix is disclosed as a mitigation, not a confirmed-root-caused cure.

### Delivery

Not yet pushed to Gal's machine -- awaiting his go-ahead, same as every
other change this session.

### Note on the master backlog doc

Filed as a plain bug fix, same convention as v4.9.80 -- documented here
and in this session's own investigation notes doc, not given its own
numbered User Story.

## v4.9.80 -- query planner statistics: `ANALYZE` now runs at least once, and periodically during long ingests (2026-08-25/26)

Root-caused directly against Gal's own real logscan.log at ~11 million
records, and confirmed live via two of his own `py-spy dump` captures:
`search: 2000/10406254 matches in 631.615s` for his own default problem
view (`severity:error or severity:warn or severity:unknown or
severity:n/a`), immediately followed by `add_records: WAL checkpoint
after large insert finished in 608.872s` -- the post-insert checkpoint
had to wait almost that entire duration for the search's own read
snapshot to clear before it could truncate the WAL. The same pattern
recurred multiple times the same session (665.221s, then 815.820s, then
a single import Gal eventually cancelled after 23,462.70s), and two live
`py-spy dump`s taken minutes apart both caught the ingest thread stuck
inside `checkpoint_wal_truncate_with_retry` while a search thread sat
inside `_search`, confirming this wasn't a one-off.

### Root cause

Every field in that query IS already index-eligible on its own --
`severity:error/warn/unknown` via `idx_log_records_severity`,
`severity:n/a` via the indexed `is_reference_file` column (v4.9.73). This
codebase had **never once called `ANALYZE`**, anywhere -- confirmed by
grepping the whole tree -- so SQLite's query planner has always been
choosing a plan with zero real statistics about column selectivity to go
on. Verified directly (not assumed): `PRAGMA optimize` -- SQLite's own
"call this periodically and it sorts out what needs analyzing" pragma --
does NOT reliably create these statistics on a connection that's mostly
doing inserts; an empirical check (a fresh connection, no prior SELECT
activity) left `sqlite_stat1` empty after calling it. An explicit,
targeted `ANALYZE log_records` does not have that gap.

**Honest disclosure:** a synthetic 11-million-row benchmark shaped like
Gal's real database, run in this sandbox, did NOT reproduce his
600-800+ second slowdown even *before* any `ANALYZE` had run (2.801s
before vs. 2.494s after -- only a 1.1x difference) -- `EXPLAIN QUERY
PLAN` showed this sandbox's SQLite already choosing the cheap plan
(`SCAN lr USING INDEX idx_log_records_ingested_at`) without any real
statistics at all. This means the bad-query-plan theory, while plausible
and directly supported by the "never once ANALYZE'd" fact, has NOT been
proven as the full explanation the way every other performance fix in
this project's history has been confirmed via a reproducing benchmark --
the real cost on Gal's machine may include a real-disk-I/O component
(a multi-GB database file that doesn't fit in memory the way this
sandbox's does) that `ANALYZE` alone can't address. Shipped anyway
because it's safe, cheap, and can only help or be neutral -- never
presented to Gal as a proven fix for the full 600-800s number, only as a
legitimate, low-risk improvement while the disk-I/O angle is still open.

### The fix

- `ensure_query_planner_stats()` (`_vendored_storage/schema.py`) --
  one-time bootstrap: runs `ANALYZE log_records` if this database has
  never had one. Same "must never run synchronously on the startup path"
  precedent as `ensure_context_lines_index()`/`ensure_timestamp_index()`/
  `ensure_reference_file_index()` (the v4.9.14 postmortem) -- called only
  from `startup_detection_worker.py` and `dashboard_rebuild_worker.py`,
  both already background-thread workers, never from `MainWindow.
  __init__`'s synchronous startup connection.
- `SearchService._add_records_locked()` (`search_service.py`) -- a
  complementary PERIODIC refresh: re-runs `ANALYZE log_records` every
  `_ANALYZE_REFRESH_THRESHOLD` (1,000,000) cumulative records stored on
  one `SearchService` instance, mirroring the existing
  `_records_since_checkpoint`/`_WAL_CHECKPOINT_THRESHOLD` pattern exactly
  -- so a single long streaming ingest that keeps growing the table well
  past whatever row count the one-time bootstrap first ran at doesn't
  leave statistics stale for the ingest's entire duration.

This is a read-only statistics refresh, not a schema change -- it changes
nothing about what's stored or what a query can find, only how
efficiently SQLite chooses to find it.

### Files changed

- `logscan_desktop_app/_vendored_storage/schema.py` -- new
  `ensure_query_planner_stats()` function, added to `__all__`.
- `logscan_desktop_app/search_service.py` -- new
  `_ANALYZE_REFRESH_THRESHOLD` constant, `_records_since_analyze` counter
  (initialized in `__init__`), periodic re-`ANALYZE` block in
  `_add_records_locked()`.
- `logscan_desktop_app/startup_detection_worker.py` -- calls
  `ensure_query_planner_stats()` alongside the existing
  `ensure_timestamp_index()`/`ensure_reference_file_index()` calls.
- `logscan_desktop_app/dashboard_rebuild_worker.py` -- same addition, same
  call site pattern.
- `tests/test_query_planner_stats.py` -- 6 new tests (see below).
- `logscan_desktop_app/__init__.py` -- version bumped 4.9.79 -> 4.9.80.
- `README.md` -- this section, plus a "Test results" update.
- `bench_analyze_fix.py` (repo root, not part of the shipped app) -- the
  synthetic-benchmark script used for the honest disclosure above;
  standalone, same category as `generate_synthetic_load.py`/
  `run_load_test.py`.

### Tests

6 new tests in `tests/test_query_planner_stats.py`: `connect()` never
runs `ANALYZE` on its own; `ensure_query_planner_stats()` builds stats
when missing and is a cheap no-op once they exist; `add_records()`
triggers `ANALYZE` once `_ANALYZE_REFRESH_THRESHOLD` is crossed and
resets its counter so a later crossing fires again; both background
worker call sites are confirmed wired up. Full suite passing (see "Test
results" below).

### Manual test steps (for Gal)

1. On your real database, run your usual broad severity search (or any
   search that matches most of the table) again after upgrading and
   restarting -- the very first startup after upgrading runs the
   one-time `ANALYZE` bootstrap in the background (Dashboard/Issues'
   startup workers), so by the time you search, stats should already be
   in place.
2. Check `logscan.log` for a line like `ensure_query_planner_stats: ran
   initial ANALYZE log_records in X.XXXs` on that first startup after
   upgrading -- confirms the bootstrap actually ran.
3. During a long import, watch for `add_records: periodic ANALYZE
   log_records finished in X.XXXs` roughly every 1,000,000 records
   stored -- confirms the periodic refresh is firing during a real long
   ingest, not just once at startup.
4. Re-run the exact search from your logs (`severity:error or
   severity:warn or severity:unknown or severity:n/a`) and time it --
   compare against the 631.615s/665.221s/815.820s numbers already on
   record. Given the honest disclosure above, this may or may not fully
   resolve it on its own; whatever number you get is real, useful
   evidence either way, not a pass/fail on this fix alone.

### Delivery

Pushed to Gal's machine together with v4.9.79's real cancel fix, per his
"yes please update my env" (2026-08-26).

### Note on the master backlog doc

Filed as a plain bug fix per this project's own convention (a real
performance fix, not a new log format) -- documented here and in this
session's investigation notes, not given its own numbered User Story.

## v4.9.79 -- US-57 (fix): Cancel now only stops the current file -- the rest of the queue keeps going (2026-08-25)

Same-day follow-up, per Gal: **"Please add a bug that canceling one
import cancels all the imports in q"** -- backed by a real, fresh
`logscan.log` upload showing exactly this: a Cancel click during file 1 of
a 14-file queue produced a real, logged cancellation for that one file,
but the other 13 queued files never got their own "Ingest starting"/
"Ingest cancelled" log lines at all -- they simply vanished. The very
next `ingest_paths()` call, over a minute later, showed `queue depth
before: 0`, confirming the whole queue had been silently cleared by that
one click.

This was filed first as a tracked bug only (`claude/us-57-cancel-queue-
bug-notes.md`), then, once Gal picked a direction (of three options laid
out in that note), implemented the same day.

### What changed

**Root cause (unchanged from the original filing):** `_on_cancel_clicked()`
called `self._queue.clear()` in all three of its cancel branches (STORE
via background worker, STORE via the `":memory:"` synchronous test path,
and PARSE) before cancelling the in-flight worker. This was original,
intentional behavior from an earlier AC ("keep working" was read at the
time as "stop and move on, not silently continue with the next file") --
not a regression. Gal's fresh report is a genuine change of that AC, not
evidence the old code was buggy against its own original spec.

**The fix (Gal's chosen direction, Option A of the three offered):**
Cancel now stops ONLY the file it interrupts. `_on_cancel_clicked()` no
longer clears `self._queue` in any of its three branches -- each one
already ends (via `_on_worker_cancelled()` or `_finish_file()`) by
calling `self._start_next()` regardless of whether anything was
cancelled, so simply not clearing the queue first is enough to make that
call pick up the next file automatically instead of finding an empty
queue.

The two "Cancelled..." status messages (parse-phase and store-phase) now
also append `" Any other queued files will continue processing."`
whenever the queue is still non-empty at cancel time -- so the fact that
another file starts right after this one finishes cancelling is never a
silent surprise, matching this file's existing convention of disclosing
what happens to the rest of a queue (see `_on_store_error()`'s/
`_on_worker_error()`'s own "Any other queued files will still be
processed" messages, which already did this for the error case).

### Files changed

- `logscan_desktop_app/views/add_logs_view.py` -- `_on_cancel_clicked()`'s
  three branches no longer call `self._queue.clear()`; `_on_worker_
  cancelled()` and `_finish_file()`'s cancelled-message branch each gained
  a conditional "continuing" note; module docstring updated to describe
  and date this reversal of the original queue-clearing behavior.
- `tests/test_add_logs.py` -- `test_cancel_button_stops_an_in_flight_
  ingest_and_adds_no_records` rewritten to assert the queue keeps going
  (previously asserted it was dropped); two new tests added:
  `test_cancel_message_mentions_continuing_files_when_queue_is_non_empty`
  (deterministic check of the exact message text) and `test_cancel_with_
  nothing_else_queued_does_not_mention_continuing_files` (the note must
  not appear when there's nothing left to continue).
- `logscan_desktop_app/__init__.py` -- version bumped 4.9.78 -> 4.9.79.
- `README.md` -- this section, plus a "Test results" update.

### Tests

816/816 passing (up from 814): the rewritten cancel test plus 2 new ones.
Command:
```
QT_QPA_PLATFORM=offscreen python -m pytest tests/ -q
```

### Manual test steps (for Gal)

1. Queue up several files at once (drag/drop or Browse-select multiple),
   large enough that the first one is still parsing/storing when you
   click Cancel.
2. Click Cancel while the first file is in flight. Confirm:
   - The status message says the first file was cancelled, and (since
     others are still queued) ends with "Any other queued files will
     continue processing."
   - The remaining files start automatically, one after another, exactly
     as if Cancel had never been clicked -- check the "Recently Added"
     list fills in for each of them.
3. Repeat with only ONE file queued (nothing behind it) and confirm the
   "Any other queued files..." sentence does NOT appear this time.
4. Check `logscan.log` (or the in-app Logs folder) after a multi-file
   cancel: the cancelled file still gets its own "Cancelled ingesting..."/
   "Ingest cancelled during parsing" log line, and every file that
   continues afterward gets its own normal "Ingest starting"/"Import
   finished" lines too -- nothing should vanish from the log the way the
   original bug report showed.

### Delivery

Initially delivered via zip only (`LogScan_v4.9.79.zip`), **not pushed to
Gal's machine** at the time, per his explicit "don't update my env yet"
for that round. **Update, 2026-08-26:** subsequently pushed to Gal's
machine together with v4.9.80 (below), per his "yes please update my
env" -- this line originally said "NOT pushed," corrected here now that
it actually has been, rather than left stale.

### Note on the master backlog doc

**Folded in, 2026-08-25.** `claude/backlog-user-stories-v1.md` now
carries this resolution -- see that doc's own "2026-08-25 addition: US-57
resolved" section.

## v4.9.78 -- US-53 (new): Alert Center -- visible alert IDs on every row + a live status/rule-name filter (2026-08-25)

Same-day follow-up, per Gal: after wrapping up US-56's three same-day
confirmations, Gal asked **"what is US 53?"**, then, once told, replied
**"yes - please do it now thanks!"**. US-53's two acceptance criteria:
(1) show each alert's real ID on every row, in both the Active Alerts
list and the History list; (2) add a search/filter field so Gal/Dev/CS
can narrow the list down by status (Triggered/Acknowledged/Resolved) or
by rule/title name, instead of scrolling and reading every row by eye.

### 1. Visible alert ID on every row

Every row in both `alerts_list` (Active) and `history_list` (History) now
carries a small, muted `"#<id>"` label -- the exact same `alert.id` the
Acknowledge/Resolve buttons' own `objectName`s and `_run_alert_action()`
already key off of, so it was always a real, stable, already-in-use
identifier; it just wasn't shown anywhere on screen. This closes a real
gap: without a citable id, referring to "that alert" when talking to
Dev/CS meant describing a row in prose ("the New error type one about
node-7 from this morning") instead of a precise, stable number.

### 2. Live filter box: status, rule/title, description, or ID

A new `QLineEdit` (`self.filter_box`, placeholder "Filter by status,
rule/title, or alert ID…") sits between the action-status banner and the
Active/History tabs. It mirrors the exact same live-filter convention
`explorer_view.py`'s `SourcePickerDialog.search_box` already established
in this codebase: `textChanged` fires a case-insensitive substring match
over an already-in-memory list, with **no new database read** on every
keystroke.

Design details worth calling out:

- **The match itself** (`_alert_matches_filter()`) checks `status`,
  `title`, `description`, and the id (`"12"` matches alert `#12`, so
  Gal doesn't need to type the leading `#`) -- any one substring hit
  matches the whole alert.
- **The header count never lies.** `Alert Center (N)` and the
  `countChanged` signal (which drives the left-nav badge) always report
  the real, unfiltered total, exactly as before this feature -- typing a
  filter that matches nothing shows an empty list with the header still
  correctly reading the true count, never `(0)`. Same "never lie about
  the true total" rule this view already applied to the
  `_MAX_RENDERED_ACTIVE_ALERTS` render-cap truncation (v4.9.66/US-51).
- **Composes correctly with the existing 200-row render cap.** The
  filter is applied FIRST, then the existing cap/truncation-note logic
  runs on the filtered set -- so "Showing the 200 most recently
  triggered of N active alerts" always describes what's actually being
  narrowed by the filter, not a stale pre-filter grand total (which
  would misleadingly read "of 5000" while only 3 rows actually match).
- **Placeholder mode (nothing ingested yet):** `sample_data.
  PlaceholderAlert` (the fixed two-item US-13 sample) has no real `id`
  field at all, so the filter box is deliberately disabled (with an
  explanatory tooltip) rather than silently doing nothing or crashing,
  until real alert data is rendered -- it re-enables itself the instant
  `_render_lists()` runs with real data.
- **No extra DB work.** `_render_lists()` now caches the full,
  unfiltered `active`/`history` lists it's given
  (`self._all_active`/`self._all_history`); `_apply_filter()` (the
  `textChanged` handler) just re-invokes `_render_lists()` with those
  same cached lists -- every keystroke is a pure in-memory re-render, not
  a new `evaluate()`/DB read.

### Test steps

1. Run `python -m pytest tests/test_alerts_view.py -v` -- confirm all 40
   tests pass (the 26 pre-existing ones, unmodified, plus 14 new US-53
   tests: visible id labels on both Active and History rows, filter-box
   existence/placeholder text, disabled-in-placeholder-mode /
   re-enabled-on-real-data, filtering by status / rule-title / bare
   numeric id substring / case-insensitivity, filtering the History tab,
   filtering to zero results while the header count stays true, clearing
   the filter restores the full list, and the filter composing correctly
   with the pre-existing render-cap truncation note).
2. Run `python -m pytest tests/ -q` (with `QT_QPA_PLATFORM=offscreen`
   set) -- confirm all 814 tests pass, no regressions (up from 800).
3. Manually: open Alert Center with at least one active and one resolved
   alert. Confirm every row, in both the Active and History tabs, shows
   a small `#<number>` next to its severity badge.
4. Manually: type part of a status word (e.g. `ack` or `resolved`) into
   the new filter box at the top of Alert Center -- confirm only
   matching rows remain visible in whichever tab you're on, and the
   "Alert Center (N)" header count in the title/nav badge does NOT
   change just because the filter hid some rows.
5. Manually: type an alert's own id number (read it off one of the
   `#<id>` labels from step 3) into the filter box -- confirm that exact
   alert's row is the one shown.
6. Manually: type text that matches nothing -- confirm both lists go
   empty (no crash, no stale rows left behind) and the header count is
   still the real total.
7. Manually: clear the filter box back to empty -- confirm the full,
   unfiltered list of alerts reappears.
8. Manually: with no logs imported yet (placeholder Alert Center), open
   the view and confirm the filter box is visibly disabled (grayed out)
   rather than silently accepting typed text that does nothing.

## v4.9.77 -- US-56: Snort/Suricata IDS "fast alert" log format support (2026-08-25)

Gal uploaded a real file, `maccdc2012_fast_alert.7z` (the public MACCDC
2012 Collegiate Cyber Defense Competition IDS alert dataset), with a Log
Explorer screenshot showing UNKNOWN-severity rows carrying real
ATTACK-RESPONSES-style Snort message text, and asked: **"Please open US
to add support to this kind of logs lines"** -- confirmed via follow-up
("the new US is about pcap logs files and messages") that this is about
the Snort/IDS alert content itself, not a request to parse real binary
pcap capture files. Opened as US-56 (see the backlog doc's own
2026-08-25 entry) and implemented the same session.

**Real evidence, extracted and verified from the complete uploaded
archive (py7zr), not a screenshot guess.** 17 member files (misleadingly
named `alert.fast.maccdc2012_0000N.pcap` -- every member is plain text,
not binary pcap data, confirmed by reading the actual bytes), one
genuinely empty. 2,750,422 total real lines, matched 2,750,422/2,750,422
(100%) by this format's new regex, verified with a standalone Python
match-rate check against the complete extracted content before any code
was written -- 0 unrecognized, same "verified against the complete file,
never a guess" bar as every other format in this project. Uniform,
single-line shape, no continuation lines observed anywhere:

```
03/16-07:30:00.000000  [**] [1:2009358:5] ET SCAN Nmap Scripting Engine User-Agent Detected (Nmap Scripting Engine) [**] [Classification: Web Application Attack] [Priority: 1] {TCP} 192.168.202.79:50465 -> 192.168.229.251:80
```

**Fix:** one new `snort_fast_alert` pattern in `_vendored_parsers.py`,
capturing the alert's real free-text message directly (no message
rebuild needed, unlike Zeek/Squid/NCSA's structured-columns formats --
Snort's own message field is already human-readable). Severity comes
from Snort's own real `Priority` field -- a small, closed, 3-value enum
confirmed across the complete file (1: 1,603,621 lines / 2: 526,617
lines / 3: 620,184 lines), the same "safely inferable from the format
alone" reasoning already used for pfSense's `action` field, Cisco's
severity digit, and Palo Alto's `Severity`/`Action` fields. Standard,
documented Snort/Suricata convention (lower Priority number = more
severe alert): Priority 1 -> ERROR, Priority 2 -> WARN, Priority 3 ->
INFO -- every line in this format is already a triggered IDS alert (a
fast-alert line only exists because a rule fired), so even Priority 3
resolves to a real severity rather than staying UNKNOWN, unlike formats
whose enum has a genuine "nothing happened" value.

**Real, previously-uncaptured evidence found while re-verifying this
session's numbers:** the protocol distribution now shows a distinct
`{IPV6-ICMP}` tag (2,282 real lines) separate from plain `{ICMP}`
(771,783 lines) -- not folded together. Full corrected distribution: TCP
1,890,702 / ICMP 771,783 / UDP 85,654 / IPV6-ICMP 2,282 / IGMP 1 (sums
to the real 2,750,422 total). `{PROTO}`, `SRC[:PORT] -> DST[:PORT]`
endpoints are captured as one raw `endpoints` group rather than split
into structured fields -- deliberately, since some real UDP lines carry
IPv6 link-local addresses with embedded colons on both sides
(`fe80::4c3a:e571:4cfc:b70c:55060 -> ff02::c:1900`), which would make a
naive "split on the last colon for the port" rule wrong for those
lines; splitting endpoints into real src/dst/port fields is left as a
possible future refinement.

**Timestamp, same year-less gap already handled for pfSense/Cisco IOS:**
`MM/DD-HH:MM:SS.ffffff` carries no year at all. Rather than fabricate
one, this format's timestamp text simply doesn't match any existing
`_TIMESTAMP_FORMATS` entry (confirmed, not assumed) and falls through to
the existing `timestamp_fallback` mechanism (ingestion time + the
"Inferred timestamp" tag) -- an existing, working mechanism, nothing new
built here.

Verified end-to-end through the real ingestion pipeline (not just the
regex): ran a real 6,708-line member file (`_00003.pcap`) through
`ingest_file()` directly -- 0 unrecognized, every record resolved to a
real severity (1,923 ERROR / 1,971 WARN / 2,814 INFO), all 6,708
correctly tagged `timestamp_fallback`. 11 new tests in
`tests/test_snort_fast_alert_log_format.py`, using real excerpted lines
from the uploaded archive verbatim (including the IPV6-ICMP/IGMP
protocol tags and the IPv6-link-local-endpoints edge case), plus one
defensive test for an out-of-range Priority value (not observed in the
real file, correctly stays honestly UNKNOWN).

795 tests total, up from 784 in v4.9.76. Full suite verified clean.
Version bumped to 4.9.77.

**Same-day follow-up, per Gal ("keep on with US 56", then all three of
the offered follow-ups): three further real-evidence confirmations, all
now complete.**

**1. Full 2,750,422-line real archive through the complete production
pipeline** (not a 6,708-line sample) -- every one of the 17 extracted
members run through `ingest_file()`. Result: 0 unrecognized across the
whole file; `severity_counts` = `{'ERROR': 1603621, 'WARN': 526617,
'INFO': 620184}`, an **exact** match to the real Priority-field
distribution already cited above (1,603,621 / 526,617 / 620,184) --
this is the strongest possible confirmation the severity mapping is
correct, since it isn't a sample check, it's every real line. 100% of
records correctly tagged `timestamp_fallback`, 0 pipeline errors. Real
total processing time in this sandbox: 617.2s.

**2. Endpoints now split into real, disambiguated src/dst/port fields**
(the deliberate future-refinement noted above, done this session).
`{PROTO}` `SRC[:PORT] -> DST[:PORT]` cannot be split by the regex alone
-- Python's `re` can't make a sub-pattern's matching depend on the
*value* of an earlier captured group, only on whether it matched -- so
the split runs in code (`normalizer.py`), keyed on the already-captured
`proto`. Verified against all 2,750,422 real lines before writing the
rule: for `TCP`/`UDP`, splitting each side on the **last** colon
(`rpartition(":")`) always yields a purely-numeric port, 0 failures.
For `ICMP`/`IGMP`/`IPV6-ICMP` (no port concept), the endpoint text is
left as a whole address, never split. This resolves a genuine
ambiguity: `fe80::4c3a:e571:4cfc:b70c:55060` is syntactically a
complete, valid standalone IPv6 address on its own (the trailing
`:55060` could be its own last hextet) -- only knowing the protocol
(UDP, here) confirms it's really `...b70c` plus port `55060`. Real
alert text confirms this reading: destination port 1900 is SSDP/UPnP's
well-known port, matching the actual message "SCAN UPnP service
discover attempt."

Since the schema has no room for new per-format columns (the same
constraint every other structured format in this project -- Zeek,
NCSA, Squid -- already works within), the split result is appended to
the Message column: `"{alert text} [{PROTO} {src}[:{port}] -> {dst}[:{port}]]"`.
**Deliberate, disclosed behavior change** from the original delivery
above (which left endpoints out of Message entirely). Example: `"GPL
SNMP public access udp [UDP 192.168.202.89:58332 -> 10.20.250.49:161]"`.
5 new tests + 1 rewritten test (`test_snort_fast_alert_log_format.py`
now has 16 tests total), covering TCP/UDP real ports, ICMP/IGMP/IPV6-
ICMP bare addresses (defensively asserting no fabricated `"None"` port
ever appears), and the real IPv6-link-local last-colon-is-the-port
case.

**3. `.7z` auto-extraction path (US-32) re-verified end-to-end against
the real archive file itself** -- called `ingest_file()` directly on
the original uploaded `.7z` (not the pre-extracted members), exercising
the real `archive_ingest.py` extraction path. Result: identical to the
direct-file run -- 2,750,422 records, 0 errors, `severity_counts`
`{'ERROR': 1603621, 'WARN': 526617, 'INFO': 620184}` (exact match, same
as above), 16 distinct sources (the 17th member is the one genuinely
empty file, correctly produces 0 records and no source entry). Sample
record confirms the endpoint-splitting from item 2 also works correctly
through the `.7z` path: `"ET POLICY Http Client Body contains
passwd=***REDACTED*** cleartext [TCP 192.168.202.102:2658 -> 192.168.28.202:80]"`.
Real total time (extraction + full pipeline, in this sandbox): 656.0s.

**800 tests total, up from 795 earlier this same session (5 net new:
the 6 endpoint-splitting tests minus the 1 test they replaced). Full
suite (`pytest tests/ -q`) verified clean: 800 passed.** Version stays
4.9.77 -- same US-56 delivery, not a new version.

**US-56 is now Done, all three same-day follow-ups confirmed.** Full
story: US-56 in the backlog doc / the `logscan-backlog` artifact
(artifact sync currently blocked -- see note in the backlog doc).

### Test steps (manual, once you're running this build)

1. Confirm the version bar reads **v4.9.77 (built 2026-08-25)** after
   restarting -- this is your check that you're actually on this build,
   not a stale copy.
2. Automated: run `python -m pytest tests/test_snort_fast_alert_log_format.py -v`
   with `QT_QPA_PLATFORM=offscreen` set -- confirm all 16 tests pass.
3. Manually, if you still have the extracted `maccdc2012_fast_alert.7z`
   content (or re-upload the archive -- US-32's `.7z` archive support
   now confirmed to extract and process it correctly end-to-end): re-add
   one of the `alert.fast.maccdc2012_0000N.pcap` files, or the whole
   `.7z`, to Log Explorer. Confirm rows now show real severities
   (ERROR/WARN/INFO, not UNKNOWN), the real Snort alert message text
   (e.g. "ET SCAN Nmap Scripting Engine User-Agent Detected..."), AND a
   trailing `[PROTO src[:port] -> dst[:port]]` summary on every row (no
   `None` ever appearing in it). The Timestamp column should show the
   amber-italic "inferred" style, same as every other year-less format
   in this project (pfSense, Cisco IOS) -- expected, not a bug.
4. Run the full suite (`python -m pytest tests/ -q`) -- confirm 800/800
   passing.

## v4.9.76 -- per-record import-machinery contention fix, the multi-writer SQLite lock fix, a histogram ZeroDivisionError fix, plus a trace confirming the rest of "UI isn't responding from time to time" was the (now fixed) multi-writer contention issue, not a new bug (US-40 parts 6-7) (2026-08-25)

Four things in this build: two real evidenced fixes to the ongoing
concurrent-ingest performance issue (including the big one -- multi-writer
SQLite lock contention), one unrelated pre-existing bug found and fixed
along the way, and one investigation that found NO new bug -- all
prompted by Gal running v4.9.75 under the same 3-4-concurrent-import load
as before, reporting "UI isn't responding from time to time" and "it
seems that import and storing takes longest time now," and sending two
more py-spy dumps that pinned down exactly what was left.

**1. `LogStore._insert_row()` was doing a real Python `import` on every
single record (`_vendored_storage/store.py`).** The new py-spy dump
caught an ingest worker thread `active+gil`, stuck directly inside
CPython's own import loader, called from this exact line:

```
feature_import (loader.py:63)
_insert_row (logscan_desktop_app/_vendored_storage/store.py:144)
insert_many (logscan_desktop_app/_vendored_storage/store.py:250)
add_records (logscan_desktop_app/search_service.py:446)
```

Line 144 was `import time` -- sitting inside `_insert_row()`'s function
body instead of at the top of the file, the only local import anywhere
in `store.py`. `insert_many()` calls `_insert_row()` once per record with
no batching (see v4.9.12's fix for why the *commit* is batched -- the
per-record *import* was a separate, previously-undiscovered thing), so a
20,000-record chunk paid for 20,000 real passes through Python's import
machinery instead of one. Even though `time` is already cached in
`sys.modules` after the first call, CPython still acquires that module's
import lock on every call -- and with 2-4 ingest worker threads all doing
this simultaneously, they contend on that same lock thousands of times
per chunk. The same dump showed exactly that: one thread `active+gil`
inside the import call, other threads sitting `idle` inside their own
concurrent `_insert_row()` calls, waiting their turn.

Fix: moved `import time` to a normal top-of-file import in `store.py`,
same as every other import in that module. Zero behavior change --
`stored_at` still defaults to a real `time.time()` value per record when
the caller doesn't supply one (covered by a new automated test) -- just
one fewer contended import-machinery call in the hottest loop in the
whole ingestion path.

**2. Traced whether `context_lines()` (Issues row-click detail panel)
and the Dashboard rebuild run synchronously on the UI thread -- they
don't, and this was already fixed years earlier in this project's own
timeline (v4.9.12-14 for `context_lines()`, v4.9.21 for the Dashboard).**
Both route through dedicated background `QThread` workers
(`ContextLinesWorker`, `DashboardRebuildWorker`), using the same
nested-`QEventLoop`-blocking-wait pattern as every other worker call site
in this app (`explorer_view.py`'s `_run_search_uninstrumented()`,
`alerts_view.py`'s `_fetch_live_evaluation()`) -- the calling method
blocks until the background thread's signal fires, but Qt keeps pumping
paint/input events throughout, which is why overall navigation
(`Navigated: X -> Y`) stayed instant in every logscan.log excerpt Gal
sent throughout this whole investigation, even during the worst
contention.

What that nested-wait pattern does NOT protect against: when the
underlying SQLite database is genuinely busy (a concurrent large import
holding or contending for the write lock -- the still-open, NOT fixed in
this build, multi-writer contention issue flagged back in the v4.9.75
notes), the background query itself just takes longer, and the specific
view/action the user is looking at visibly hangs for exactly that long --
`Dashboard: rebuilt in 5.415s`, `context_lines: 16 records in 2.141s`,
`_run_search: full filter->search->render cycle took 4.995s`, `evaluate()
in 62.959s`, all from Gal's own v4.9.75 log. Multiplied across whichever
of the four views he happens to be interacting with at that moment, this
is the most likely explanation for "UI isn't responding from time to
time": not a full app freeze (Windows never marked the window "Not
Responding" in any of these excerpts, and navigation itself never
stalled), but real, repeated, multi-second-to-tens-of-seconds delays on
specific actions, directly caused by the same unfixed multi-writer SQLite
contention as before -- now more noticeable because v4.9.75's GIL and
stack-pileup fixes removed two things that were previously adding to
(and partially masking the shape of) the same symptom.

No code change came out of this half of the investigation on its own --
the existing background-worker architecture is already correct. What it
established is that the remaining "slow/unresponsive" symptom traced
directly to the multi-writer contention item below, which this same
build now fixes.

**3. Multi-writer SQLite lock contention -- the real remaining
bottleneck, now fixed (`search_service.py`).** After fix #1 above removed
the per-record import stall, Gal's next py-spy dump (still 3-4 concurrent
imports) showed something different and more fundamental: **three**
separate `IngestWorker` thread stacks alive at once, all rooted at the
exact same place --

```
run (ingest_worker.py:136)
...
_insert_row (logscan_desktop_app/_vendored_storage/store.py:182)
```

-- one thread `active`, actually executing; the other two `idle`, just
sitting there waiting their turn. That's not import-lock contention
anymore (fix #1 already removed the only per-record import in this path)
-- it's threads piling up on SQLite itself. This app's architecture lets
each concurrently-streaming import (`IngestWorker._run_streaming()`) open
its own `SearchService`/`LogStore` connection and call `add_records()`
independently. SQLite's WAL mode allows exactly **one writer at a time**,
globally, no matter how many separate connections want to write --
multiple concurrent `add_records()` calls never actually run in
parallel, they just collide at the SQLite level, burning real wall-clock
time retrying against `SQLITE_BUSY` and colliding WAL checkpoints. This
is the direct cause of every `WAL checkpoint busy on attempt N/10 ...
still busy after 10 attempts (5.0s total)` line Gal has been seeing in
logscan.log throughout this whole investigation, and almost certainly
the direct cause of "it seems that import and storing takes longest time
now" -- with the import-lock stall gone, the SQLite collision is now the
single dominant cost, no longer partly masked by the other bug.

Fix: a single process-wide `threading.Lock()`
(`search_service._ADD_RECORDS_WRITE_LOCK`), held for the full duration of
`add_records()`'s real write (the `insert_many()` call plus the
post-insert WAL checkpoint), so at most one thread is ever inside the
actual write path at once -- decided cleanly in Python before any thread
reaches SQLite, instead of letting several threads reach the SQLite-level
lock simultaneously and fight over it. `add_records()` itself is
unchanged in behavior (same inputs, same return value, same dedup) --
it's now a thin wrapper that takes the lock and calls the original body,
renamed `_add_records_locked()`, unchanged. Concurrent imports still run
their file-reading and parsing fully in parallel (that part was never the
problem); only the actual database write is now serialized, which is
exactly the part SQLite was only ever going to do one at a time anyway --
so this isn't a slowdown, it's removing wasted retry/collision time.
Proven with a genuine two-real-thread test (not a simulation) -- see
"Test steps" below.

One open question this investigation could not fully pin down: exactly
*why* three separate `IngestWorker`s end up alive and writing at the same
moment, given that `add_logs_view.py` appears designed to run only one
worker at a time (`_current_worker`). The lock-based fix above is
correct and effective regardless of that mechanism -- it protects the
database no matter how many worker threads exist -- but the underlying
"why three at once" question is noted here honestly as a real gap, not
swept under the rug, in case it's worth its own look later.

**4. Unrelated pre-existing bug found and fixed along the way:
`compute_histogram()` could raise `ZeroDivisionError` for a very small,
real timestamp span (`search_service.py`).** Found while running this
build's full test suite for a clean pass count, not from anything Gal
reported. `compute_histogram()` already guarded against a exactly-zero or
negative span (widens the window to 1 second), but not against a
positive span so small that dividing it by the bucket count (40 by
default) rounds *down* to exactly zero via `timedelta`'s
microsecond-level rounding -- confirmed by direct reproduction: 3 real
log records landing only 6-18 microseconds apart divided by 40 buckets
produced a zero-width bucket, and the very next line
(`int((ts - window_start) / bucket_width)`) divides by that zero. Fix:
the same widen-to-1-second treatment now also applies whenever the
computed `bucket_width` comes out to zero or less, not just when the
input `span` does.

### Test steps (manual, once you're running this build)

1. Confirm the version bar reads **v4.9.76 (built 2026-08-25)** after
   restarting -- this is your check that you're actually on this build,
   not a stale copy (see this file's `__init__.py` docstring for why that
   check exists).
2. Import-fix (#1) and histogram-fix (#4): no user-visible behavior
   change to check directly -- correctness is covered by automated tests
   (see below).
3. **The big one to actually feel -- multi-writer fix (#3):** queue 3-4
   large concurrent imports, same as every prior contention report.
   Watch logscan.log while they run: the repeated `WAL checkpoint busy on
   attempt N/10` lines from every prior build's logs should now be rare
   to absent, and total time for all concurrent imports to finish should
   be noticeably better than v4.9.75 on the same file set -- each
   individual import's DB write now happens without fighting the others
   for the SQLite lock.
4. Manually: with several large imports running concurrently, click
   around Issues (row clicks -> detail panel), Overview Dashboard, and
   Log Explorer. These should now feel responsive even during concurrent
   imports; if something still feels slow, check logscan.log for the
   matching timing line (`context_lines:`, `Dashboard: rebuilt in`,
   `_run_search:`) -- a real number there tells you what it's waiting on,
   and a stall with NO matching log line would be a new, different bug
   worth reporting immediately.
5. Automated: run the full test suite (`python -m pytest tests/ -q` with
   `QT_QPA_PLATFORM=offscreen` set) -- see "Test results" below for the
   v4.9.76 pass count. The two new test files most relevant to this
   build's fixes are `tests/test_store_no_per_row_import.py` (fix #1) and
   `tests/test_add_records_write_serialization.py` (fix #3, including the
   genuine two-real-thread concurrency proof).

## v4.9.75 -- Timestamp-parsing GIL fix + two stack-pileup fixes (US-40 part 6, real py-spy dump under concurrent imports) (2026-08-25)

Two real, live-profiled fixes, both found from the SAME py-spy dump
Gal captured at my request while three imports of different files were
running concurrently -- see `claude/` project notes for the full
live-monitoring session this came out of.

**1. Timestamp parsing: a real `getlocale()` CPU/GIL tax on every
non-epoch `strptime()` call (`normalizer.py`).** The 2026-08-24 epoch
fast path (v4.9.68... this project's ongoing US-40 series) only helps
Zeek/HPC's epoch-shaped timestamps. The dump caught a DIFFERENT
concurrent import's ingest thread "(active+gil)" one frame lower this
time:

```
getlocale (locale.py:594)
_getlang (_strptime.py:31)
_strptime (_strptime.py:529)
_strptime_datetime_datetime (_strptime.py:815)
_parse_timestamp (normalizer.py:201)
```

-- inside the NAMED-format strptime loop, for a shape that was never
epoch-like. `datetime.strptime()` pays a real `locale.getlocale()` tax
on every call, win or lose, so a file whose real timestamp shape sits
late in `_TIMESTAMP_FORMATS` (or just isn't the first one tried) paid
that tax repeatedly, once per failed attempt, for every single line.

Fix: a per-thread (`threading.local()`, deliberately NOT a shared
global -- this app runs multiple ingest workers concurrently, confirmed
live, and a shared cache would thrash between their different formats)
"last winning format index" cache. Within one ingest worker thread,
essentially every line comes from the same file and therefore the same
shape, so after the first line pays the full 11-format scan, every
later line on that thread gets exactly one `strptime()` call instead of
up to eleven. Benchmarked (200,000 calls, a late-in-list real shape):
29.142s cold (every call rescanning from format 0) vs. 1.650s warm --
a 17.7x reduction. Correctness is unaffected: trying a format first
can't change which one wins (a format either matches a string or it
doesn't, independent of trial order), verified empirically that none of
the 11 named formats' real-world example timestamps are matched by any
other format in the list, so there is no ambiguity for reordering to
expose. On any cache miss the code falls through to the exact same
ordered full list as before -- correctness never depends on the cache
being right, only speed does.

**2. Two genuine stack-depth pileups, both from tail RECURSION instead
of iteration (`explorer_view.py`'s `_run_search`, `alerts_view.py`'s
`_rebuild`).** The same dump caught MainThread itself, not idle, sitting
ten-plus frames deep:

```
_run_search (explorer_view.py:1026)   <- x5, each nested inside the last
_run_search (explorer_view.py:1026)
_run_search (explorer_view.py:1026)
_run_search (explorer_view.py:1026)
_run_search (explorer_view.py:1026)
_run_search (explorer_view.py:1017)
_run_search_uninstrumented (explorer_view.py:1153)
_on_worker_finished (add_logs_view.py:462)   <- an unrelated import finished mid-wait
_finish_file (add_logs_view.py:676)
add_result (ingested_store.py:77)             <- fires resultsChanged
_rebuild (alerts_view.py:373)                 <- AlertsView reacting, reentrant
_fetch_live_evaluation (alerts_view.py:420)   <- MainThread stuck HERE
```

Both `_run_search`'s "rerun once the in-flight search finishes" logic
and `_rebuild`'s "drain a queued rebuild once the in-flight evaluate
finishes" logic were correct in WHAT they did (the `_search_in_flight`/
`_evaluating`/`_action_in_progress` guards that prevent a SECOND
concurrent worker from ever starting are untouched by this fix and
still exactly as correct as before) but ended each rerun with a genuine
recursive call to themselves. Python doesn't tail-call-optimize, so
each recursive call kept its caller's stack frame -- and that frame's
own nested `QEventLoop.exec()` wait -- alive underneath the new one. A
burst of filter changes / `resultsChanged` emissions landing
back-to-back (exactly what a multi-file import queue produces) stacked
multiple of these on top of each other; the real dump caught SIX
`_run_search` frames, with an unrelated ingest-finished signal landing
inside one of the innermost loops and cascading into `AlertsView`'s own
slow synchronous evaluate() wait. Because none of the outer frames could
return until the innermost, completely unrelated wait did, one logged
instance of this: `AlertsEvaluateWorker: computed evaluate() in
152.084s` immediately followed by `_run_search: full filter->search
->render cycle took 252.014s` for what should have been a sub-second
search.

Fix: converted both trailing recursive calls into `while True: ...
continue` loops -- byte-for-byte the same guard checks, the same early
returns, the same per-pass behavior as before, just reusing one stack
frame instead of stacking a new one on every rerun/rebuild. This bounds
each method's OWN contribution to the pileup at one frame regardless of
how many reruns queue up back-to-back. It does NOT, on its own, fix the
deeper cross-view question of whether `AlertsView._rebuild()` should
ever run synchronously while reentered from inside another view's own
nested loop -- that's a bigger architectural question about this
already-tested, load-bearing nested-QEventLoop pattern, left alone here
rather than risked in the same change as two contained, mechanically
verifiable stack-depth fixes.

### Test steps (manual, once you're running this build)

1. Timestamp fix: run a large import of a NON-Zeek/HPC file (a syslog-
   style file works well) alongside another concurrent import, same as
   before -- there is no user-visible behavior change to check here
   beyond overall responsiveness; correctness is covered by the new
   automated tests (see below).
2. Stack-pileup fix: reproduce the original conditions if you can --
   queue 2-3 large imports at once, keep using Log Explorer (typing in
   the search box, changing filters) while they run. If a search or
   Alert Center rebuild still gets slow, it should now correspond to
   real background work actually happening (checkable against
   logscan.log's own timing lines), not a stack of stale nested waits.
3. Manually: general regression pass -- Log Explorer search, Alert
   Center Acknowledge/Resolve (still fixed from v4.9.74), Issues row
   clicks -- confirm nothing new broke.

## v4.9.74 -- Alert Center Acknowledge/Resolve crash fix (real crash from Gal's live logscan.log) (2026-08-25)

Real, 100%-reproducible crash from Gal's own `logscan.log`, caught live
while he was working through the Alert Center on a ~23M-row database:
clicking either **Acknowledge** or **Resolve** on any per-row alert
button threw an uncaught exception before the actual action ever ran, so
neither button worked at all:

```
AttributeError: 'IngestedStore' object has no attribute 'text'
```

**Root cause.** `_on_acknowledge_clicked`/`_on_resolve_clicked` used
`self.sender()` to recover the `QPushButton` that was clicked, then
passed it into `_run_alert_action`, whose very first step is
`original_text = button.text()` (remembering the button's original label
before relabeling it "Acknowledging…"/"Resolving…" for the in-flight
feedback added back in v4.9.41). `self.sender()` is fragile: it reports
whichever `QObject` Qt was last dispatching a signal for at the moment
it's called, not necessarily the object whose signal originally
triggered the currently-running slot. This view already runs a nested
`QEventLoop.exec()` (v4.9.20's alert-action fix) and reentrant
`_rebuild()` passes driven by background workers' signals -- including
`IngestedStore.resultsChanged` itself -- either of which landing at the
wrong moment left `sender()` pointing at an unrelated `IngestedStore`
instance instead of the button, crashing on `button.text()` before the
real acknowledge/resolve call ever ran. Not timing-dependent in
practice -- Gal hit it on both buttons, every time he tried, in his real
usage (two separate real tracebacks, one per button, both landing on the
exact same line).

**Fix.** Removed the dependency on `self.sender()` entirely. Both
buttons now bind themselves directly into their own `clicked` lambda as
a default argument -- the exact same pattern this code already used for
`aid=alert.id` -- so `_on_acknowledge_clicked`/`_on_resolve_clicked`
receive the real button object straight from the signal connection, with
no reliance on Qt's notion of "current sender" at all.

**New test** (`tests/test_alerts_view.py`,
`test_real_clicks_do_not_crash_when_sender_is_not_the_button`): forces
the exact failure condition by monkeypatching `AlertsView.sender()` to
return a bogus `IngestedStore` instance (reproducing Gal's real crash
verbatim), then fires real `qtbot.mouseClick()`s on both the Acknowledge
and Resolve buttons and confirms the alert's status actually changes
instead of crashing.

### Test steps (manual, once you're running this build)

1. Open Alert Center with at least one Triggered alert visible.
2. Click **Acknowledge** on a Triggered alert -- confirm it moves to
   Acknowledged with no crash, and no traceback appears in `logscan.log`.
3. Click **Resolve** on any active alert (Triggered or Acknowledged) --
   confirm it moves to the History tab with no crash.
4. Repeat on a couple more alerts in the same session -- this bug
   reproduced on literally every click Gal tried before the fix, so one
   clean pair of clicks is enough to confirm it, but a couple more rules
   out any residual timing sensitivity.

## v4.9.73 -- Four items, all held for Gal until his live conn.log import finished ("please proceed with the fixes") (2026-08-24)

Four separate items, all deliberately queued behind Gal's own "hold until
my import finishes" instruction earlier in the same live-monitored
session, released together once he said "please proceed with the fixes":

**1. Zeek `conn.log` `conn_state` severity re-classification (US-49, third
follow-up).** Two real, evidence-driven reversals of earlier "genuinely
ambiguous, left UNKNOWN" decisions:

- `conn_state=="OTH"` for TCP (any protocol other than icmp, which was
  already INFO since v4.9.65) -> now `INFO`. Gal: "all of them are access
  rules logs need to be with INFO IMO can you convince me other way?" --
  after a real screenshot of his complete conn.log import showing every
  UNKNOWN row as TCP+OTH, followed by two further real pasted batches
  (600+ raw conn.log lines total) specifically hunting for a genuinely-
  ambiguous counter-example. None was found. Previously grouped with
  S1/S2/S3 as "Zeek missed the connection's real start, don't guess" --
  reversed because, in Gal's real, complete dataset, every actual
  occurrence is ordinary access-rule/firewall traffic.
- `conn_state` in `S1`/`S2`/`S3` -> now `WARN`. Gal, citing Zeek's own
  documented semantics directly: "all the logs with s1,s2 etc need to be
  with severity = warning ... conn_state=S1 means the connection was
  established, but it was not terminated cleanly through a normal
  teardown". Structurally the same "incomplete/abnormal termination"
  family `SH`/`SHR` and the `RSTO` group were already `WARN` for.

Every `conn_state` value this format's parser can produce now maps to a
real severity -- nothing in `zeek_conn_data_row` is left UNKNOWN anymore.

**2. `severity:N/A or severity:unknown` search slowdown -- real, indexed
fix.** This is Gal's own default Log Explorer view, and it got dramatically
worse as his live import grew: `search: 2000/22650 matches in 4.126s` early
in the session, `2000/29195 matches in 174.577s` and then
`2000/29700 matches in 214.286s` later against the same growing table --
each one also stalling the next WAL checkpoint behind it (up to 212.461s),
since `TRUNCATE`-mode checkpoints must wait for any reader still holding a
snapshot.

Root cause: `severity:N/A` compiles to
`EXISTS(SELECT 1 FROM json_each(lr.tags) WHERE json_each.value =
'reference_file')` -- there is no way to index a JSON array column for
membership. OR'd with the indexed `severity:unknown` half, SQLite's OR
optimization can't combine one indexed and one un-indexable predicate into
a rowid union, so the un-indexable half poisons the whole query into a
full table scan (`SCAN lr`) regardless of how selective the indexed half
alone would have been. The 2026-08-24 "BROAD-FILTER FIX" (COUNT/SELECT
split, same day, see `search_service.py`) helped a different cost (the
double-materialize-and-sort `COUNT(*) OVER()` was doing) but both halves
of its two-query split still ran this exact same un-indexable WHERE
clause underneath -- it couldn't fix this.

Fixed with a real, indexed `is_reference_file` column on `log_records`,
kept in sync at write time (`store.py`'s `_insert_row()` and
`retag_source_as_reference_file()`). `connect()` now unconditionally adds
the column (a cheap O(1) `ALTER TABLE`, safe even on the startup path
against Gal's multi-million-row database -- SQLite never rewrites
existing rows for a new column with a constant default); the expensive
one-time backfill of existing rows and the index build both stay lazy,
in schema.py's new `ensure_reference_file_index()`, called from
background-thread workers only (`startup_detection_worker.py`,
`dashboard_rebuild_worker.py`) -- same "never run an O(n) operation
synchronously on the startup path" precedent v4.9.14/v4.9.17 already
established for the context-lines/timestamp indexes. `_REFERENCE_FILE_TAG_SQL`
(`_vendored_query/compiler.py`) is now a plain, indexed
`lr.is_reference_file = 1` comparison, so both halves of the OR are
index-eligible.

One disclosed, self-correcting gap: there's a brief window (typically
seconds, since it's triggered from startup-time background workers)
between an upgraded app's first launch and the one-time backfill
completing, during which a pre-existing reference_file-tagged row could
be briefly under-matched by a `severity:N/A` query. Self-heals
permanently once the backfill finishes; never affects any row stored by
this version or later.

**3. Alert Center "old ack bug", second distinct root cause found and
fixed.** Gal: "the old nasty ack. bug came back" -- confirmed live, twice,
even with the v4.9.71 widget-cleanup fix still correctly in place (checked
directly against the code, not reverted). A `py-spy` dump caught the real
mechanism: a completely different view's render cycle executing reentrant,
nested inside `_run_alert_action()`'s own call stack, while an alert action
was still in flight.

Root cause: `_run_alert_action()`'s nested `QEventLoop` (waiting on
`AlertActionWorker`) pumps the Qt event queue, exactly like `_rebuild()`'s
own nested loop does -- so a `resultsChanged` emission landing during that
wait (e.g. a concurrent import's next file finishing its store commit)
reenters `_rebuild()` while the action is still mid-flight. Nothing
coordinated the two: if that reentrant `_rebuild()` call finished AFTER
`_run_alert_action()`'s own `_refresh_lists()` call, it silently
overwrote the correct, just-acknowledged/resolved view with stale data
fetched before the action's write landed -- a different interleaving than
the v4.9.71 widget-cleanup bug, but the same visible symptom (a
resize-fixable-looking stale/duplicate row).

Fixed the same way `_rebuild()` already guards against re-entering
itself: a new `self._action_in_progress` flag makes `_rebuild()` defer
(via the existing `self._rebuild_pending` queue, not race) while an
action is in flight, and `_run_alert_action()` drains any deferred
rebuild in its `finally` block once it's done, so nothing is lost --
just correctly ordered.

**4. `raw_line`/`stack_trace` FTS5-exclusion tradeoff -- investigated,
NOT implemented.** This was raised as a possible further store-speed
lever (excluding these two columns from the FTS5 index to reduce
per-insert indexing work). Investigated by reading how `message` and
`stack_trace` are actually populated (`normalizer.py`):

- `stack_trace` is populated from `record.continuation_text` --
  multi-line continuation text (Java/Python-style stack traces, etc.)
  that is COMPLETELY separate from `message` (which only ever reflects
  the first/header line). Excluding it from FTS5 would make every
  exception's stack frames, file paths, and class names permanently
  unsearchable -- for a tool whose entire purpose (per this project's own
  brief) is helping debug complex bugs, that's a direct hit to the core
  use case, not a minor tradeoff.
- `raw_line` is largely, but not entirely, redundant with `message` for
  the formats checked (e.g. `zeek_conn_data_row` reformats most fields
  into readable form, but drops the Zeek connection UID entirely --
  `message` never includes it, only `raw_line` does).

Given the store-speed problem this was originally proposed for is now
substantially addressed by v4.9.72's automerge fix, and the
search-speed problem is now addressed by item 2 above, the tradeoff
isn't favorable: real, permanent search-coverage loss (especially for
stack traces) in exchange for a store-speed benefit that hasn't been
shown to still be needed. **Recommendation: don't implement this** unless
future evidence shows store speed is still a real problem after the
automerge fix. No code changed for this item.

### Test steps

1. `python -m pytest tests/ -v` -- 770/770 pass (762 pre-existing + 8 new
   in `test_reference_file_index.py`, plus updated assertions in
   `test_zeek_conn_log_format.py` and 2 new tests in `test_alerts_view.py`).
2. Ingest a real Zeek `conn.log` containing TCP rows with `conn_state=OTH`
   and `conn_state` in `S1`/`S2`/`S3` -- confirm they now show `INFO` and
   `WARN` respectively in Log Explorer (previously `UNKNOWN`), and that
   `severity:unknown` no longer matches them.
3. On a real, large existing database (not fresh), launch the app and
   confirm in `logscan.log` a one-time
   `ensure_reference_file_index: backfilled is_reference_file on N
   existing row(s) in T s` line appears once, then run
   `severity:N/A or severity:unknown` in Log Explorer twice -- first run
   may still be slow if it races the backfill, second run should be fast
   (well under a second, versus the multi-second-to-multi-minute times
   seen before this fix).
4. Trigger an Acknowledge/Resolve click during a live, actively-importing
   file -- confirm the Alert Center list ends up showing the correct,
   current state with no stale/duplicate-looking rows, without needing a
   manual window resize to "fix" it.
5. Read `_vendored_storage/__init__.py`'s module docstring -- confirms
   deviations 8/9/10 are now disclosed (8 and 9 were real, undisclosed
   gaps found and backfilled into the list while doing this work; 10 is
   this version's own `is_reference_file` column).

## v4.9.72 -- Store-stage speed: FTS5 automerge tuning removes periodic multi-second spikes (2026-08-24)

Gal, live, repeatedly, while his ~2.7GB Zeek `conn.log` import (millions of
records) was in progress: "still slow storing" -- reported three times in
a row, each accompanied by a fresh `py-spy dump` and a `logscan.log`
excerpt, after v4.9.70's WAL-checkpoint fix had already been confirmed
working (checkpoints in his own logs were consistently succeeding on
attempt 1/10 in milliseconds, with no contention).

**What the evidence showed.** His `logscan.log` showed per-20,000-record
store chunks fluctuating in a noisy but broadly climbing band (roughly
6-11s), with periodic sharp spikes well above that band -- 13.9s, 15.2s,
14.3s -- that didn't correlate with WAL checkpoints (those stayed fast the
whole time) or with search activity. A `py-spy dump` taken during one of
these chunks showed the ingest thread as `(active)` -- not `(idle)`,
meaning it was burning CPU inside SQLite's C extension, not blocked on
disk I/O -- at the exact same `insert_many`/`_insert_row` call site every
time.

**Root cause, isolated via a controlled benchmark before touching
production code** (same schema -- same 6 B-tree indexes, same
`log_records_fts` FTS5 virtual table + its 3 `AFTER INSERT` triggers --
and the identical 20,000-row chunk size used by the real streaming ingest
path): `log_records_fts` (the full-text index behind free-text search in
Log Explorer) writes to append-only internal segments on every insert.
SQLite's FTS5 has a default "automerge" threshold of 4 -- once 4+
segments accumulate, it automatically merges them, and that merge is
real, CPU-bound work that lands entirely inside whichever single
`insert_many()` call happens to trigger it. That's the spike.

Benchmark results (1,000,000 rows, 20,000-row chunks, otherwise identical
schema/settings):

- No FTS5 at all: 0.25s -> 0.42s per chunk, smooth, no spike ever.
- FTS5, default automerge (4): 1.4s -> 1.7s per chunk (5-7x the no-FTS5
  baseline just from tokenization), *plus* one clear 4.47s spike -- a
  merge event, same shape as Gal's 13-17s spikes on his slower disk.
- FTS5, automerge raised to 16: 1.4s -> 2.2s per chunk, **zero spikes
  above 3s** across the full 1,000,000-row run.
- Also tried: `cache_size`/`mmap_size` bumped way up (200MB/512MB) --
  no meaningful change either way. This confirmed the cost is CPU-bound
  (tokenization + segment-merge work), not disk-cache-bound, so a bigger
  cache was never going to help.
- Also tried: automerge lowered to 1 -- measurably *worse* (near-constant
  small merges instead of batched ones); not used.

**Why automerge=16 is safe to ship.** `automerge` only controls *when*
FTS5 tidies up its own internal segment structure -- it has no effect on
what gets indexed or what a search can find. Every record stays exactly
as searchable as before; this is purely an internal-housekeeping timing
knob, unlike an alternative that was considered and explicitly NOT taken
(excluding `raw_line`/`stack_trace` from the FTS index to cut token
volume, which WOULD have reduced what free-text search can match on --
a real behavior change, not shipped without Gal's explicit sign-off).

**What this does and doesn't fix.** It removes the periodic multi-second
merge spikes layered on top of the baseline store cost. It does NOT
reduce the baseline itself -- tokenizing every row's `message`/
`stack_trace`/`raw_line` into the full-text index is real, unavoidable
per-insert work at this data volume; that cost is inherent to having
real-time full-text search over a live, multi-million-row import, not a
bug.

**Fix.** `schema.connect()` now reads the current automerge value from
SQLite's own `log_records_fts_config` shadow table first, and only issues
`INSERT INTO log_records_fts(log_records_fts, rank) VALUES('automerge',
16)` when it isn't already at that value -- the exact same
avoidable-writer-lock-avoidance idiom already used for the
`auto_vacuum`/`schema_version` checks in the same function (v4.9.12): the
config write needs SQLite's single writer lock just like a real insert
does, and it's a persistent, whole-database-file setting (stored on
disk in a shadow table, not per-connection), so it only ever needs
setting once per `.db` file. It also self-corrects: if a database is
ever found with automerge set to something other than 16, the next
`connect()` call sets it back.

Because this is a whole-database-file setting, it takes effect for
**existing** data too -- Gal's already-imported millions of records
benefit from the smoother merge behavior on their next merge event, no
rebuild needed.

**Test evidence.** New `tests/test_fts_automerge_tuning.py` (4 tests):
a fresh database ends up with automerge correctly set to 16; the config
write is not reissued on a second `connect()` against an already-tuned
database (mirroring `test_connect_lock_avoidance.py`'s existing pattern
for `auto_vacuum`/`schema_version`); an existing database found with a
*different* automerge value gets corrected back to 16 on the next
connect; and a guard pinning that the target stays above SQLite's own
default of 4. Also verified directly (not just via the test suite): a
record inserted after this change is still found by an FTS5 `MATCH`
query, confirming automerge tuning has zero effect on search
correctness.

**Full suite: 759 tests total, up from 755 in v4.9.71 (4 new).** Version
bumped to 4.9.72 in `logscan_desktop_app/__init__.py`.

**Applying this to an import in progress.** This requires restarting the
app (the running process already has the old code loaded in memory), so
it can't apply itself mid-import. Per Gal's own choice (given the option
to wait for the current import to finish, or restart now): Cancel the
current import in the Add Logs view first (this keeps every record
already stored -- see `store.py`'s `insert_many()` docstring, "kept, not
rolled back"), update to this build, then re-add the exact same file.
Re-adding is safe and does NOT duplicate anything: every record's `id` is
a deterministic hash of `file_path:byte_offset:line_number`
(`normalizer.py`), and storage uses `INSERT OR IGNORE` keyed on that
`id` -- so re-parsing from the start of the file will silently skip every
line already stored and only insert what's genuinely new, picking up
right where the cancelled run left off. The file does still get
re-*parsed* from the beginning (parsing itself isn't skipped, only the
now-redundant disk writes are), so there is real re-parse time to expect
before reaching new ground -- but no data loss and no duplicate rows.

### Test steps

1. Run `python -m pytest tests/test_fts_automerge_tuning.py -v` -- confirm
   all 4 pass.
2. Run `python -m pytest tests/ -q` (with `QT_QPA_PLATFORM=offscreen` set)
   -- confirm all 759 tests pass, no regressions.
3. Manually, on a fresh database: launch the app, import any file, then
   check `logscan.log` for storing activity -- confirm behavior is
   otherwise unchanged (records store, search finds them).
4. Manually, on your existing large database: relaunch the app on this
   build, start (or resume) a large import, and watch `logscan.log` for
   `add_records: stored ...` lines over an extended run -- confirm the
   previous pattern of occasional store times far above the surrounding
   baseline (the 13-17s-vs-7-11s spikes) no longer appears; ordinary
   chunk-to-chunk variation is still expected, just not sharp multi-second
   outliers tied to no other visible cause.
5. Manually: after re-adding a file that was previously cancelled
   partway through, confirm (a) no errors during the re-import, (b) the
   final total record count for that source is correct (not doubled),
   and (c) a search that matches content from BOTH the previously-stored
   portion and the newly-completed portion returns results from both.

## v4.9.71 -- Alert Center rendering fix, plus import-completion logging made more visible (2026-08-24)

Two independent items shipped together.

**1. Alert Center visual "duplicate" row fixed.** Gal reported "our old
acknowledge bug returned", with a screenshot showing what looked like two
rows for the same "Interface GigabitEthernet0/1... changed state to down"
condition -- one Acknowledged, one still Triggered -- and said resizing
the window made the duplicate disappear. Confirmed directly with Gal: the
Alert Center header COUNT stayed the same (6) through the resize -- proof
this was never a real duplicate alert in the data, since that would have
changed the count.

Root cause: plain `QListWidget.clear()` does not reliably detach the
custom per-row widgets assigned via `setItemWidget()` from the list's
viewport -- a real Qt/PySide behavior, verified directly rather than
guessed: a synthetic 3-render burst (2 rows, then 3, then 1) left
4/7/8 top-level widgets parented to the viewport using plain `clear()`
alone (accumulating instead of resetting), and even `removeItemWidget()`
alone (without also hiding/reparenting/scheduling deletion) still left
4/7/8 -- `removeItemWidget()` only clears the item<->widget mapping, it
doesn't remove the widget from the viewport's own child list.
`AlertsView._rebuild()`'s own pending-rebuild mechanism (v4.9.37) is
exactly what can call `_render_lists()` several times back-to-back during
a burst of rapid live updates -- Gal's own logscan.log showed 5-6
`AlertsEvaluateWorker` completions within about 1.5 seconds at the exact
moment this was observed, as a freshly-imported file produced several new
"New error type" alerts in quick succession. A stale row widget left
behind from an earlier render in that burst, still parented to the
viewport, would render alongside the correct current rows until
something forced a full repaint -- exactly why a manual resize "fixed"
it (same underlying "Qt deferred layout/paint hasn't caught up" class of
issue as the v4.9.66 missing-buttons bug, just triggered by rapid
rebuilds instead of one-time initial construction).

Fix: a new `_clear_list_widget_with_item_widgets()` helper in
`alerts_view.py` explicitly hides, reparents away (`setParent(None)`),
and schedules deletion (`deleteLater()`) of each row's widget before
removing the item -- verified this produces the correct 2/3/1 widget
count across the same synthetic burst that showed 4/7/8 before. Used at
all three `.clear()` call sites (`_render_lists()`'s two lists,
`_render_placeholder()`'s active list).

**2. Import-completion log lines bumped to WARNING, wording standardized.**
Gal asked: "please add to app logs the total duration of every imported
files with name and duration time." This information already existed --
`ingest_worker.py` logged `"Ingest finished: <path> -- <count> records in
<elapsed>s (<warnings> warnings)"` and `store_worker.py` logged `"Stored
<count> records for <filename> in <elapsed>s"` -- both at INFO level,
with different wording. The real gap was visibility: at INFO level these
lines were easy to lose among the WARNING-level `add_records`/`search`
timing lines Gal has been actively watching all session. Both now log at
WARNING with matching wording ("Import finished: <path/filename> -- ...
records in ...s"), easy to find with the same grep regardless of which
import path a given file went through.

**Test evidence.** 1 new test in `tests/test_alerts_view.py`
(`test_rapid_successive_renders_do_not_leave_stale_row_widgets_behind`,
reproducing the render burst directly against `_render_lists()` and
asserting the viewport ends up with exactly the last render's widget
count, not an accumulation). 1 new test in `tests/test_add_logs.py`
(`test_a_completed_import_logs_filename_and_duration_at_warning_level`,
confirming the WARNING-level line fires with the real path and duration
text).

**Full suite: 755 tests total, up from 753 in v4.9.70 (2 new).** Version
bumped to 4.9.71 in `logscan_desktop_app/__init__.py`.

### Test steps

1. Run `python -m pytest tests/test_alerts_view.py tests/test_add_logs.py -v`
   -- confirm all pass, including the 2 new tests named above.
2. Run `python -m pytest tests/ -q` (with `QT_QPA_PLATFORM=offscreen` set)
   -- confirm all 755 tests pass, no regressions.
3. Manually: with a large import actively running and creating several
   new "New error type" alerts in quick succession, open Alert Center
   while that burst is happening -- confirm no row visually looks
   duplicated, without needing to resize the window.
4. Manually: import any file, then check your `logscan.log` -- confirm a
   `WARNING` line reading `Import finished: <full path> -- <N> records in
   <X>s` appears, easy to spot alongside the other WARNING-level timing
   lines.
5. Manually: import several files in one session -- confirm each one gets
   its own `Import finished:` WARNING line with its own filename and
   duration, so the full set is easy to review together.

## Real-world confirmation, v4.9.83-85 (2026-08-26)

Fresh `logscan.log` from Gal's actual running app, post-restart, with an active import (`Event_occurrence_matrix.csv`, 53MB) alongside normal Explorer/Dashboard/Alert Center use:

- `search: 2000/50000 matches in 0.177s-3.506s` for the exact `severity:unknown or severity:n/a` query that used to take 1483s -- and the count is exactly `50000`, confirming `_TOTAL_MATCHES_SCAN_CAP` (v4.9.83) is active and working as designed.
- `add_records: WAL checkpoint after large insert finished in 0.007s-0.731s` -- no multi-minute (let alone multi-hour) stalls anywhere in this excerpt.
- `AlertsEvaluateWorker: computed evaluate() in 1.319s` -- down from the 1157-1195s (and even the "improved" 340s) seen earlier the same day.
- `Dashboard: rebuilt in 1.755s`, `distinct_sources: ... in 0.098s-0.215s`, `top_sources: ... in 0.231s` -- all fast.
- `AlertActionWorker: resolve(1)`/`acknowledge(4) completed (background thread)` -- alert actions working normally alongside an active import, no lock contention.

**Caveat, raised by Gal immediately after this was written: "Im not so sure its clean DB with only 800k of logs lines."** A fair, important correction -- this excerpt doesn't establish how many total records were in the database at the time, and if it's sitting around ~800k rather than the ~10-11M scale that originally produced the 600-1500+ second stalls, fast numbers here are much weaker evidence than they'd be at the original scale. The one data point that still carries some weight regardless of table size: the match count landed at exactly `50000`, meaning the query genuinely had 50,000+ real matches to contend with (the cap only bites once the true count reaches it) -- so the specific broad-OR-query mechanism this whole investigation targets was genuinely exercised, just not necessarily proven at full original scale. Gal: "lets wait abit" -- holding off on treating this as closed-out until more/larger-scale evidence comes in naturally through continued use. Not re-opening anything, not walking back the fixes -- just correcting how much this specific excerpt should be allowed to prove.

## Test results

**Update, v4.9.88 (2026-08-26):** All 853 tests pass, up from 845 in
v4.9.87 below (8 new, in
`tests/test_hadoop_yarn_container_killed_and_thread_dump_grouping.py`).
US-60 (Hadoop/YARN container log lines) was blocked pending real
container log files -- Gal uploaded a real, complete `Hadoop.zip` (978
files, 183,274 records), unblocking it. Root cause turned out to be a
continuation-grouping gap, not a missing format pattern: two real,
fixed-shape multi-line blocks (a YARN container-kill diagnostics pair,
and a JVM thread-dump's header lines) weren't recognized as
continuations of their already-correctly-parsed log4j header lines.
Fixed with 4 new `_CONTINUATION_PATTERNS` entries in `parser_layer.py` --
no new `LOG_FORMATS`/`normalizer.py` changes needed. Verified against
the complete real zip: unrecognized-with-a-message records dropped from
2,377 (1.30%) to 0. See "v4.9.88" above for the full writeup. Delivered
to Gal as a file; per his still-standing "please don't update my env,"
NOT pushed to his device without a fresh go-ahead.

**Update, v4.9.87 (2026-08-26):** All 845 tests pass, up from 836 in
v4.9.86 below (9 new, in `tests/test_hdfs_datanode_namenode_log_format.py`;
1 existing test updated for the new timestamp-format entry). US-61
(HDFS.log DataNode/NameNode format support) was blocked pending a real
sample of Gal's actual HDFS.log lines -- he pasted two large real excerpts
(standard LogHub HDFS_v1 shape), unblocking it. New
`hdfs_datanode_namenode_log` LOG_FORMATS entry plus one new
`_TIMESTAMP_FORMATS` entry (`"%y%m%d %H%M%S"`) for the format's
no-separator 2-digit-year timestamp. Verified against both of Gal's real
pasted samples (100% matched), not against a full uploaded file -- see
"v4.9.87" above for the full writeup, including the disclosed
sample-only caveat. Delivered to Gal as a file; per his still-standing
"please don't update my env," NOT pushed to his device without a fresh
go-ahead.

**Update, v4.9.86 (2026-08-26):** All 836 tests pass, up from 835 in
v4.9.85 below (1 new, in `tests/test_alerts_view.py`). Asked directly,
Gal confirmed the Alert Center missing-buttons bug recurring in v4.9.82
again fixes itself with a real window resize -- meaning v4.9.81's
already-shipped list-widget-level nudge wasn't equivalent to what
actually works. `_render_lists()` now also nudges `self.window()` (the
real top-level window once embedded), the most literal possible
automation of the exact action Gal has confirmed twice. Same disclosed
sandbox limitation as v4.9.81: verified the nudge fires correctly via a
unit test, not that it closes the real clipping end-to-end -- that needs
Gal's own confirmation after restarting and continued normal use. See
"v4.9.86" above for the full writeup.

**Update, v4.9.85 (2026-08-26):** All 835 tests pass, up from 832 in
v4.9.84 below (3 new, all in `tests/test_context_lines_index_lazy_build.py`).
The same live `py-spy dump` that confirmed v4.9.84's fix also caught a
second, unrelated mechanism live: two threads both inside
`ensure_context_lines_index()` at once, because each `ContextLinesWorker`
opens its own separate connection and the existence check has no
cross-connection coordination -- confirmed directly from Gal's own log
(`idx_log_records_source_line` built twice back to back, 214.541s then
214.770s, 0.2s apart). Fixed with a new per-database-file-path
`threading.Lock` (`_context_lines_index_lock_for()`) that
`ensure_context_lines_index()` now holds for its whole check-and-build --
the second concurrent caller now waits behind the first (same as before)
but, once it acquires the lock, finds the index already built and returns
immediately instead of repeating the ~215s build. Opened and fixed same
day as US-62. See "v4.9.85" above for the full writeup, including the
real two-thread concurrency regression test. Full suite verified clean
(the one pre-existing, unrelated flaky test in the suite's own two-thread
write-serialization setup, disclosed under v4.9.83/84, did not reproduce
this run). Delivered to Gal as `LogScan_v4.9.85.zip`; pushed to his
device the same day, per his "update my env" go-ahead.

**Update, v4.9.84 (2026-08-26):** All 832 tests pass, up from 829 in
v4.9.83 below (3 new, all in `tests/test_search_service.py`). Right
after v4.9.83 shipped, Gal sent a live `py-spy dump` of his real running
app that caught the exact mechanism in progress: one thread executing
the broad-filter row-fetch query, a second thread stuck retrying its WAL
checkpoint at the same instant. Confirmed via `EXPLAIN QUERY PLAN`
against a real 11M-row benchmark that neither `ORDER BY ingested_at
DESC` nor `ORDER BY rowid DESC` avoids a blocking sort once the planner
picks `MULTI-INDEX OR`. Fixed via `_bounded_rows()` -- `NOT INDEXED` +
an inner `ORDER BY rowid DESC LIMIT` subquery, confirmed to produce a
plain `SCAN log_records` with no sort, bounding cost to a fixed,
predictable ceiling (0.03s/0.09s/0.21s in this sandbox at 50k/200k/500k
row caps) regardless of table size. Only used once v4.9.83's count fix
has already confirmed a query is broad; narrow searches are completely
unaffected. Honestly disclosed trade-off (an extreme case could
under-return) confirmed and approved by Gal before building. See
"v4.9.84" above for the full writeup. Full suite verified clean.
**Pushed to Gal's device on 2026-08-26** (together with v4.9.83 and
v4.9.85), per his "please proceed with priority" go-ahead.

**Update, v4.9.83 (2026-08-26):** All 829 tests pass, up from 826 in
v4.9.82 below (3 new, all in `tests/test_search_service.py`). Gal
confirmed the multi-hour insert stalls flagged as unresolved in v4.9.82
below coincide with a long Log Explorer search ("only search was
running, and imports") -- the same WAL-snapshot mechanism v4.9.80
documented, recurring worse at bigger scale. New evidence from his own
logscan.log (`search: 1996/78067 matches in 1483.086s`) plus a real
11M-row benchmark's `EXPLAIN QUERY PLAN` pinned the cause precisely: a
broad OR'd filter forces SQLite into a blocking "sort every match before
LIMIT" plan, costing time proportional to the match count, not the page
shown. `_TOTAL_MATCHES_SCAN_CAP` bounds the COUNT half of that cost (~200x
faster in this sandbox for a large match); the row-fetch half is honestly
disclosed as NOT yet fixed, pending Gal's input on the trade-off involved.
See "v4.9.83" above for the full writeup. Full suite verified clean
(one pre-existing flaky test unrelated to this change, see above). Not
yet pushed to Gal's device.

**Update, v4.9.82 (2026-08-26):** All 826 tests pass, up from 824 in
v4.9.81 below (2 new, both in `tests/test_query_planner_stats.py`). This
version fixes a real regression in v4.9.80's own ANALYZE fix, found from
Gal's live logscan.log: an unbounded ANALYZE took 1068.7s then 337.8s on
his real machine (29.671s in this sandbox's own 11M-row benchmark) --
each one a new multi-minute ingest stall. Fixed with `PRAGMA
analysis_limit=1000`, verified in this sandbox to cut the same 11M-row
ANALYZE to 0.002s. See "v4.9.82" above for the full writeup, including a
second, separate, still-open issue this fix does NOT address (a
multi-hour insert stall recurring independently of ANALYZE, worse than
the original one that started this whole investigation). Full suite
verified clean. **Pushed to Gal's device on 2026-08-26** (this and
v4.9.81 together, per his go-ahead).

**Update, v4.9.81 (2026-08-26):** All 824 tests pass, up from 822 in
v4.9.80 below (2 new, both in `tests/test_alerts_view.py` -- the Alert
Center resize-nudge mitigation for the recurring missing-buttons report).
See "v4.9.81" above for the full writeup, including the honest disclosure
that the exact remaining Qt timing mechanism could not be confirmed in
this sandbox, so this is shipped as an evidence-grounded mitigation
(it automates Gal's own confirmed resize workaround) rather than a
proven root-cause fix. Full suite verified clean. **Not yet pushed** to
Gal's device -- awaiting his go-ahead.

**Update, v4.9.80 (2026-08-25/26):** All 822 tests pass, up from 816 in
v4.9.79 below (6 new, all in `tests/test_query_planner_stats.py` -- the
`ANALYZE`/query-planner-statistics fix). See "v4.9.80" above for the full
writeup, including the honest disclosure that a synthetic benchmark did
NOT reproduce Gal's real 600-800+ second slowdown, so this fix is shipped
as a safe, legitimate improvement rather than a proven cure. Full suite
verified clean. Pushed to Gal's device together with v4.9.79, per his
"yes please update my env" (2026-08-26).

**Update, v4.9.79 (2026-08-25):** All 816 tests pass, up from 814 in
v4.9.78 below (1 rewritten + 2 new, all in `tests/test_add_logs.py` --
US-57's cancel-only-stops-the-current-file fix). See "v4.9.79" above for
the full writeup. Full suite verified clean. **Update, 2026-08-26:**
subsequently pushed to Gal's device together with v4.9.80, per his "yes
please update my env" -- this paragraph originally said "NOT delivered
this round," corrected here now that it has been.

**Update, v4.9.78 (2026-08-25):** All 814 tests pass, up from 800 in the
US-56 same-day follow-up below (14 new, all in `tests/test_alerts_view.py`
-- US-53's visible alert-ID labels and live status/rule-name filter box
in Alert Center). See "v4.9.78" above for the full writeup. This build
WAS subsequently delivered to Gal's device (v4.9.76 -> v4.9.78, per his
later "please update my env and update when ready"), alongside v4.9.77's
Snort fix and other pending files -- see that push's own summary in
chat; this paragraph is left as the original, point-in-time note.

**Update, v4.9.77 (2026-08-25):** All 795 tests pass, up from 784 in
v4.9.76 (11 new, all in `tests/test_snort_fast_alert_log_format.py` --
Snort/Suricata "fast alert" IDS log format support, US-56). See
"v4.9.77" above for the full writeup, including the real end-to-end
pipeline verification against an actual 6,708-line extracted archive
member. Full suite verified clean; not yet delivered to Gal's device
per his active "don't update my env yet" instruction (delivered as a
zip only).

**Same-day follow-up (2026-08-25):** All 800 tests pass, up from 795
(5 net new in `tests/test_snort_fast_alert_log_format.py`, now 16
tests -- endpoint-splitting into src/dst/port fields). Plus two
non-test confirmations run directly against real data, outside pytest:
the complete 2,750,422-line real archive through the full production
pipeline (0 unrecognized, severity counts an exact match to the real
Priority distribution), and the real `.7z` archive re-verified
end-to-end through the actual US-32 auto-extraction path (identical
2,750,422/2,750,422 result). Full suite verified clean; still NOT
delivered to Gal's device per his active "don't update my env yet"
instruction (delivered as a zip only).

**Update, v4.9.76 (2026-08-25):** All 784 tests pass, up from 777 in
v4.9.75 (7 new: 3 in `tests/test_store_no_per_row_import.py` for fix #1
-- the per-record `import time` removal --, and 4 in
`tests/test_add_records_write_serialization.py` for fix #3 -- the
multi-writer SQLite write-lock, including a genuine two-real-thread
concurrency proof that the lock actually serializes two separate
`SearchService` connections writing to the same database at once). Fix
#4 (the `compute_histogram()` `ZeroDivisionError`) has no new dedicated
test file -- it made an existing, previously-failing test in
`tests/test_explorer_filters.py`
(`test_match_count_explains_a_fully_hidden_page_instead_of_looking_like_zero_matches`)
pass again; that test was already covering the right behavior, it just
needed the guard fixed underneath it. See "v4.9.76" above for the full
writeup on all four items. Full suite verified clean from a fresh zip
extraction before delivery, same bar as every prior release.

**Update, v4.9.75 (2026-08-25):** All 777 tests pass, up from 771 in
v4.9.74 (6 new: 4 in `tests/test_parse_timestamp_format_cache.py`, 1 in
`tests/test_explorer_filters.py`
(`test_repeated_pending_reruns_do_not_grow_the_call_stack`), 1 in
`tests/test_alerts_view.py`
(`test_repeated_pending_rebuilds_do_not_grow_the_call_stack`)). See
"v4.9.75" above for the full writeup -- a real `getlocale()`/`strptime()`
GIL-contention fix in timestamp parsing plus two stack-depth pileup
fixes (`explorer_view.py`'s `_run_search`, `alerts_view.py`'s
`_rebuild`), all three found from one real py-spy dump against Gal's
live process during a concurrent multi-file import. Full suite verified
clean from a fresh zip extraction before delivery, same bar as every
prior release.

**Update, v4.9.74 (2026-08-25):** All 771 tests pass, up from 770 in
v4.9.73 (1 new: `tests/test_alerts_view.py`,
`test_real_clicks_do_not_crash_when_sender_is_not_the_button`). See
"v4.9.74" above for the full writeup -- a real, 100%-reproducible crash
on both Alert Center per-row buttons (Acknowledge and Resolve), caught
live via two real tracebacks in Gal's own `logscan.log` (`self.sender()`
returning an unrelated `IngestedStore` instance instead of the clicked
button). Full suite verified clean from a fresh zip extraction before
delivery, same bar as every prior release.

**Update, v4.9.73 (2026-08-24):** All 770 tests pass, up from 759 in
v4.9.72 (11 new: 8 in `tests/test_reference_file_index.py`, 2 in
`tests/test_alerts_view.py`, plus 1 net-new test count from
`tests/test_zeek_conn_log_format.py`'s split of the old TCP+OTH test into
a reclassified test plus a separate S1/S2/S3 test). See "v4.9.73" above
for the full writeup -- four items released together per Gal's "please
proceed with the fixes": the TCP+OTH/S1-S2-S3 conn.log severity
reclassification, a real indexed `is_reference_file` column fixing the
`severity:N/A or severity:unknown` search slowdown (evidenced up to
214.286s against Gal's real, growing database), a second distinct
Alert Center reentrancy fix, and a raw_line/stack_trace investigation
that concluded no code change was warranted. Full suite verified clean
from a fresh zip extraction before delivery, same bar as every prior
release.

**Update, v4.9.72 (2026-08-24):** All 759 tests pass, up from 755 in
v4.9.71 (4 new: `tests/test_fts_automerge_tuning.py`). See "v4.9.72" above
for the full writeup -- raising FTS5's automerge threshold from SQLite's
default (4) to 16 removes the periodic multi-second store spikes Gal kept
reporting live ("still slow storing"), confirmed via a controlled
benchmark isolating the cause to FTS5 segment-merge events, not the
already-fixed WAL-checkpoint contention. Full suite verified clean from a
fresh zip extraction before delivery, same bar as every prior release.

**Update, v4.9.71 (2026-08-24):** All 755 tests pass, up from 753 in
v4.9.70 (2 new: `tests/test_alerts_view.py`,
`tests/test_add_logs.py`). See "v4.9.71" above for the full writeup (an
Alert Center rendering fix plus more visible per-file import-completion
logging). Full suite verified clean from a fresh zip extraction before
delivery, same bar as every prior release.

**Update, v4.9.70 (2026-08-24):** All 753 tests pass, up from 748 in
v4.9.69 (5 new, `tests/test_check_wal_bloat_threading.py`) -- closes a gap
v4.9.68 left open (4 more `SearchService` callers with the same
opened-and-closed-every-UI-action shape), caught live via a real WAL-
checkpoint collision in Gal's own logscan.log. See "v4.9.70" above for the
full writeup. Full suite verified clean from a fresh zip extraction before
delivery, same bar as every prior release.

**Update, v4.9.69 (2026-08-24):** All 748 tests pass, up from 727 in
v4.9.68 (21 new, `tests/test_parse_timestamp_epoch_fastpath.py`) -- see
"v4.9.69" above for the full root-cause writeup (a real, live-profiled
GIL-contention/CPU-cost fix, not just a query-plan fix this time). Full
suite verified clean from a fresh zip extraction before delivery, same
bar as every prior release.

**Update, v4.9.68 (2026-08-24):** All 727 tests pass, up from 713 in
v4.9.67 -- 14 new (3 in `tests/test_watcher_tell_perf.py`, 4 in
`tests/test_check_wal_bloat_threading.py`, 2 in
`tests/test_startup_wal_checkpoint.py`, 6 in `tests/test_search_service.py`)
for the three "still looking slow" follow-up fixes: a dead-code per-line
`tell()` call in file reading, WAL-checkpoint contention on ephemeral
read-only connections, and a full-table-scan bug in Log Explorer's own
default search. See "v4.9.68" above for the full writeup, including real
`EXPLAIN QUERY PLAN` evidence and benchmark numbers.

**Update, v4.9.67 (2026-08-24):** All 713 tests pass, up from 712 in
v4.9.66 -- 1 new in `tests/test_search_service.py`, for the
streaming-ingest WAL-checkpoint fix (cumulative tracking, plus
`synchronous=NORMAL`). See "v4.9.67" above for the full writeup,
including real load-test numbers.

**Update, v4.9.66 (2026-08-24):** All 712 tests pass, up from 710 in
v4.9.65 -- 2 new in `tests/test_alerts_view.py`, for the Alert Center
missing-buttons fix. See "v4.9.66" above for the full writeup.

**Update, v4.9.65 (2026-08-23):** All 710 tests pass, up from 707 in
v4.9.64 -- net +3 in `tests/test_zeek_conn_log_format.py` (icmp+OTH
severity fix, now backed by real data, plus a new RSTO test). See
"v4.9.65" above for the full writeup.

**Update, v4.9.64 (2026-08-23):** All 707 tests pass, up from 695 in
v4.9.63 -- 12 new in `tests/test_zeek_conn_log_format.py`, for Zeek/Bro
conn.log support. See "v4.9.64" above for the full writeup.

**Update, v4.9.63 (2026-08-23):** All 695 tests pass, up from 684 in
v4.9.62 -- 11 new (9 in `tests/test_search_service.py`, 2 in
`tests/test_add_logs.py`) for the OneDrive-mtime-drift wasted-reparse
fix. See "v4.9.63" above for the full writeup.

**Update, v4.9.62 (2026-08-23):** All 684 tests pass, up from 683 in
v4.9.61 -- 1 new in `tests/test_explorer_filters.py`, for the
results/detail splitter drag-does-nothing fix. See "v4.9.62" above for
the full writeup.

**Update, v4.9.61 (2026-08-23):** All 683 tests pass, up from 682 in
v4.9.60 -- 1 net new (2 added, 1 replaced) in `tests/test_search_service.py`
and 1 rewritten in `tests/test_explorer_filters.py`, correcting US-55's
"every tag checked" behavior. See "v4.9.61" above for the full writeup.

**Update, v4.9.60 (2026-08-23):** All 682 tests pass, up from 679 in
v4.9.59 -- 2 new in `tests/test_search_service.py` and 1 new in
`tests/test_explorer_filters.py`, for US-55's Tag-filter multi-select
OR fix. See "v4.9.60" above for the full writeup.

**Update, v4.9.59 (2026-08-23):** All 679 tests pass, up from 674 in
v4.9.58 -- 2 new in `tests/test_hpc_cluster_event_format.py` (US-11's
"Link ok" fix) and 3 new in `tests/test_reference_file_tagging.py`
(US-54's `severity:N/A` fix). See "v4.9.59" above for the full writeup.

**Update, v4.9.58 (2026-08-23):** All 674 tests pass, up from 667 in
v4.9.57 -- 7 new (all in `tests/test_redaction.py`) for US-19's
card-number redaction rule and the real false-positive fix found while
building it. See "v4.9.58" above for the full writeup.

**Update, v4.9.57 (2026-08-23):** All 667 tests pass, up from 663 in
v4.9.56 -- 4 new (3 in `tests/test_search_service.py`, 1 in
`tests/test_explorer_filters.py`) for US-52: Log Explorer's "0 of at
least N matching records" bug when a query explicitly targets a
default-hidden category (e.g. `severity:unknown` against no-native-
severity records). See "v4.9.57" above for the full writeup.

**Update, v4.9.56 (2026-08-23):** All 663 tests pass, up from 656 in
v4.9.55 -- 7 new (1 in `tests/test_hpc_cluster_event_format.py`, 2 in
`tests/test_detection_service.py`, 4 in `tests/test_alerts_view.py`) for
three bundled fixes: US-49's real-file-evidenced HPC.log severity
mapping, US-50's shared cross-instance detection cache (fixes the
post-large-import "(Not Responding)" freeze), and a separate Alert
Center freeze on Acknowledge/Resolve (unbounded active-alert widget
render + a click-reentrancy pile-up). See "v4.9.56" above for the full
writeup.

**Update, v4.9.55 (2026-08-21):** All 656 tests pass, up from 645 in
v4.9.54 -- 11 new (9 in `tests/test_macos_syslog_format.py`, 2 in
`test_search_service.py`) for the Mac.log severity-less-format
recognition + default-hide fix (Gal's real Mac.log upload, "Is there any
technical way to solve it?"). See "v4.9.55" above for the full writeup.

**Update, v4.9.54 (2026-08-21):** All 645 tests pass, up from 641 in
v4.9.53 -- 4 new in `tests/test_skybox_multiline_continuation.py` for
the Skybox `debug.log` multi-line DEBUG message grouping fix (Gal's
"FCA Query"/"Client request"/"Entity: id=" real excerpts). See
"v4.9.54" above for the full writeup.

**Update, v4.9.53 (2026-08-21):** All 641 tests pass, up from 639 in
v4.9.52 -- 1 new in `tests/test_ingest_pipeline.py`, 2 new in
`tests/test_search_service.py`, for blank source lines being hidden
from Explorer's default view (still real, never-dropped records) after
Gal's own "remove all parsing of empty message line" question and my
recommended middle ground, which he approved. See "v4.9.53" above for
the full writeup.

**Update, v4.9.52 (2026-08-21):** All 639 tests pass, up from 637 in
v4.9.51 -- 2 new in `tests/test_ingest_pipeline.py` for the "a file's
last line was silently dropped forever if it had no trailing newline"
fix (found while investigating Gal's "blank message line" report). See
"v4.9.52" above for the full root-cause writeup, including the still-
unconfirmed `debug.log` half of the original report.

**Update, v4.9.51 (2026-08-21):** All 637 tests pass, up from 636 in
v4.9.50 -- 1 new in `tests/test_explorer_filters.py` for the Record
Detail stale-render fix (record_details_display_bug). See "v4.9.51"
above for the full root-cause writeup, plus the separately-confirmed
(not yet fixed) Acknowledge-button delay root cause.

**Update, v4.9.50 (2026-08-20):** All 636 tests pass, up from 628 in
v4.9.49 -- 8 new in `tests/test_kavremover_log_format.py` for US-41
(Kaspersky KAVRemover trace log support). See "v4.9.50" above for the
full writeup, including the two design questions asked directly and
Gal's answers.

**Update, v4.9.49 (2026-08-20):** All 628 tests pass, up from 623 in
v4.9.48 -- 5 new in `tests/test_pfsense_log_format.py` for the
`pfsense_dhcpd` severity fix, plus 1 existing test in
`tests/test_watcher_oserror_handling.py` rewritten in place (portable
`os.stat` mocking instead of a real filesystem delete) to fix a genuine
Windows-only test bug Gal caught running the full suite on his own
machine. See "v4.9.49" above for the full root-cause writeup on both.

**Update, v4.9.48 (2026-08-20):** All 623 tests pass, up from 619 in
v4.9.47 -- 4 new in `tests/test_explorer_filters.py` (plus 1
pre-existing test there rewritten in place to assert the new, correct
behavior instead of the old, now-fixed gap), for US-36 (total results
counter for every Log Explorer query, not just the truncated case). See
"v4.9.48" above for the full root-cause writeup.

**Update, v4.9.47 (2026-08-20):** All 619 tests pass, up from 613 in
v4.9.46 -- 3 new in `tests/test_alert_action_worker.py`, 3 new in
`tests/test_alerts_view.py`, for the real Acknowledge/Resolve
"appears to do nothing during a large import" fix (lock-retry +
honest UI feedback). See "v4.9.47" above for the full root-cause
writeup.

**Update, v4.9.46 (2026-08-19):** All 613 tests pass, up from 596 in
v4.9.45 -- 9 new in `tests/test_streaming_chunked_ingest.py`, 6 new in
`tests/test_retag_reference_file.py`, 2 new in `tests/test_add_logs.py`
(plus 1 existing test there rewritten in place), for US-40 (streaming/
chunked ingest architecture, fixing the real multi-GB-import memory and
time problem confirmed on Gal's own `conn.log`). See "v4.9.46" above for
the full root-cause writeup.

**Update, v4.9.45 (2026-08-19):** All 596 tests pass, up from 591 in
v4.9.44 -- 5 new in `tests/test_kryo_serialization_trace_grouping.py`
for US-39 (Kryo serialization exception severity fix). See "v4.9.45"
above for the full writeup.

**Update, v4.9.44 (2026-08-19):** All 591 tests pass, up from 570 in
v4.9.43 -- 16 new in `tests/test_csv_bundle_ingest.py` for US-38 (CSV log
bundle ingestion), 3 new in `tests/test_watcher_oserror_handling.py` and
2 new in `tests/test_add_logs.py` for the real uncaught-OSError/stalled-
import-queue crash fix. See "v4.9.44" above for the full writeup.

**Update, v4.9.43 (2026-08-19):** All 570 tests pass, same count as
v4.9.42 -- a real, confirmed-intermittent flake in
`tests/test_lazy_main_window_construction.py` (a fixed-timing race, not
a regression) was fixed by replacing a fixed `qtbot.wait(200)` with a
polling `qtbot.waitUntil(...)`. See "v4.9.43" above for the full
root-cause writeup.

**Update, v4.9.42 (2026-08-19):** All 570 tests pass, up from 563 in
v4.9.41 -- 6 new in `tests/test_alert_rule_action_worker.py`, 1 new in
`tests/test_alert_rules_dialog.py`, for extending the Acknowledge/Resolve
freeze fix to "Manage Rules" (Add/Edit/Delete). See "v4.9.42" above for
the full writeup.

**Update, v4.9.41 (2026-08-19):** All 563 tests pass, up from 556 in
v4.9.40 -- 7 new (5 in `tests/test_alert_action_worker.py`, 2 in
`tests/test_alerts_view.py`) for the real "UI freezing" crash found and
fixed in Alert Center's Acknowledge/Resolve buttons. See "v4.9.41" above
for the full root-cause writeup.

**Update, v4.9.40 (2026-08-19):** All 556 tests pass, up from 543 in
v4.9.39 -- 13 new in `tests/test_json_bundle_ingest.py` for US-35 (JSON
log bundle ingestion). See "v4.9.40" above for the full writeup.

**Update, v4.9.39 (2026-08-19):** All 543 tests pass, up from 532 in
v4.9.38 -- 11 new in `tests/test_squid_access_log_format.py` for US-34
(Squid proxy access log), plus 3 previously-failing tests in
`tests/test_web_access_log_format.py` now fixed (a Windows-only
test-fixture bug, not a product bug -- see "v4.9.39" above for the full
root-cause writeup). See "v4.9.39" above for the full writeup.

**Update, v4.9.38 (2026-08-19):** All 532 tests pass, up from 503 in
v4.9.37 -- new files `tests/test_palo_alto_log_format.py` (8),
`tests/test_cisco_asa_log_format.py` (7), `tests/test_cisco_ios_log_format.py`
(8), and a new `TestSevenZip` class (6) in `tests/test_archive_ingest.py`,
for US-29/US-30/US-31/US-32. See "v4.9.38" above for the full writeup.

**Update, v4.9.37 (2026-08-19):** All 503 tests pass, up from 501 in
v4.9.36 -- 2 new in `tests/test_alerts_view.py` for the Alert Center
reentrancy fix (real "database is locked" crash during a large batch
import). See "v4.9.37" above for the full writeup.

**Update, v4.9.36 (2026-08-19):** All 501 tests pass, up from 490 in
v4.9.35 -- 11 new in `tests/test_web_access_log_format.py` for US-33
(NCSA Common/Combined web access log support). See "v4.9.36" above for
the full writeup.

**Update, v4.9.35 (2026-08-19):** All 490 tests pass, up from 486 in
v4.9.34 -- 4 new in `tests/test_checkpoint_retry.py` for the WAL-
checkpoint retry fix (UI hangs during search/tab-switching). See
"v4.9.35" above for the full writeup.

**Update, v4.9.34 (2026-08-19):** All 486 tests pass, up from 478 in
v4.9.33 -- 8 new in `tests/test_fortinet_log_format.py` for US-28
(Fortinet FortiGate syslog support). See "v4.9.34" above for the full
writeup.

**Update, v4.9.33 (2026-08-19):** Packaging-only change (US-20) — all
478 tests remain unchanged from v4.9.32, none re-run differently. See
"v4.9.33" above for the full writeup.

**Update, v4.9.32 (2026-08-19):** All 478 tests pass, up from 461 in
v4.9.31 -- 17 new in `tests/test_archive_ingest.py` for US-26 (archived/
compressed log file support). See "v4.9.32" above for the full writeup,
including the honestly-disclosed `.rar` sandbox limitation.

**Update, v4.9.31 (2026-08-19):** All 461 tests pass, up from 449 in
v4.9.30 -- 12 new in `tests/test_zeek_modbus_log_format.py` for US-27
(Zeek/Bro Modbus support). See "v4.9.31" above for the full writeup.

**Update, v4.9.30 (2026-08-18):** All 449 tests pass, up from 436 in
v4.9.29 -- 13 new in `tests/test_pfsense_log_format.py` for US-25 (pfSense
syslog support). See "v4.9.30" above for the full writeup.

**Update, v4.9.29 (2026-08-18):** All 436 tests pass, up from 425 in
v4.9.28 -- 10 new in
`tests/test_yarn_expired_token_and_system_time_note_format.py`, 1 new
in `tests/test_explorer_filters.py`, 1 existing test updated in place.
See "v4.9.29" above for the full writeup, covering both the new YARN
format fix and the Record Detail panel UX fix.

**Update, v4.9.28 (2026-08-18):** All 425 tests pass, up from 418 in
v4.9.27 -- 7 new in `tests/test_redaction.py` for the redaction
false-positive fix. See "v4.9.28" above for the full writeup, including
the raw-file evidence that severity parsing itself was correct all along.

**Update, v4.9.27 (2026-08-18):** All 418 tests pass, up from 412 in
v4.9.26 -- 6 new for the log4j_internal_diagnostic format fix, closing
out US-24. See "v4.9.27" above for the full writeup.

**Update, v4.9.26 (2026-08-18):** All 412 tests pass, up from 405 in
v4.9.25 -- 7 new for the java_uncaught_exception format fix (US-24). See
"v4.9.26" above for the full writeup, including the new "every
unsupported format gets a numbered User Story" policy.

**Update, v4.9.25 (2026-08-18):** All 405 tests pass, up from 387 in
v4.9.24 -- 9 new for the reference-file tagging feature, 9 new for the
OpenStack Nova log format fix. See "v4.9.25" above for the full writeup.

**Update, v4.9.24 (2026-08-18):** All 387 tests pass, up from 379 in
v4.9.23 -- 8 new for the HPC.log format fix. See "v4.9.24" above for the
full writeup, including the resolved root cause of the "still UNKNOWN
after the fix" mystery from v4.9.22/v4.9.23.

**Update, v4.9.23 (2026-08-17):** All 379 tests pass, up from 361 in
v4.9.22 -- 18 new (11 for the log4j-style-format fix, 7 for the Spark
slash-timestamp-format fix). See "v4.9.23" above for the full writeup.

**Update, v4.9.22 (2026-08-17):** All 361 tests pass, up from 354 in
v4.9.21 -- 7 new for the Zookeeper log-format fix. See "v4.9.22" above
for the full writeup.

**Update, v4.9.21 (2026-08-17):** All 354 tests pass, up from 330 in
v4.9.20 -- 16 new for the live-rebuild backgrounding fix, 8 new for the
collapsible sidebar/filter-panel fix. See "v4.9.21" above for the full
writeup.

**Update, v4.9.20 (2026-08-17):** All 330 tests pass (same count as
v4.9.19 -- this fix extended two existing end-to-end tests rather than
adding new ones). See "v4.9.20" above for the full writeup.

**Update, v4.9.19 (2026-08-16):** All 330 tests pass, up from 328 in
v4.9.18 -- 2 new in `test_notifications.py`, specifically designed to
reproduce (not just work around) the real `QSystemTrayIcon` crash Gal hit
on his own Windows machine. See "v4.9.19" above for the full root-cause
writeup, including why this project's own offscreen test sandbox
structurally could not have caught it without today's new test approach.

**Update, v4.9.18 (2026-08-16):** All 328 tests pass, up from 285 in
v4.9.17 -- US-16's alert-rule engine: 18 new in `test_alert_service.py`,
3 new in `test_notifications.py`, 11 new in `test_alert_rules_dialog.py`,
`test_alerts_view.py` rewritten (4 carried over + 4 new, net +4), 7 new
in `test_search_service.py`, plus `test_startup_detection_worker.py`/
`test_add_logs.py` updated for the extended worker signal and the new
default alert behavior. See "v4.9.18" above for the full writeup,
including the two deliberately-different time-anchoring design choices
and the schema-safety reasoning for the two new tables.

**Update, v4.9.17 (2026-08-16):** All 285 tests pass, up from 280 in
v4.9.16 -- 4 new in `test_timestamp_index_lazy_build.py`, 1 new in
`test_startup_detection_worker.py`. See "v4.9.17" above for the full
root-cause writeup and the honest disclosure that this is inspection-based,
not yet confirmed via reproduction against Gal's real database.

**Update, v4.9.16 (2026-08-16):** All 280 tests pass, up from 257 in
v4.9.15 -- US-15's Overview Dashboard: 7 new in `test_search_service.py`
(`top_sources()`/`timestamps_for_volume()` in isolation), 4 new in
`test_explorer_filters.py` (`apply_external_filter()`), 12 new in the new
`test_dashboard.py` (real widgets, deep links, auto-refresh), plus
`test_startup_detection_worker.py`'s existing tests updated for the
extended `finished_ok` signal (now also carries Dashboard's aggregate
startup reads). See "v4.9.16" above for the full writeup.

**Update, v4.9.14 (2026-08-16):** All 256 tests pass, up from 248 in
v4.9.13 -- 4 new in `test_context_lines_index_lazy_build.py` (proving
`connect()` never builds the `idx_log_records_source_line` index and
that `ensure_context_lines_index()` does, lazily and idempotently -- see
"EMERGENCY FIX" above for the full incident writeup), 3 new in
`test_search_service.py` for US-23's IN-list shorthand and
unsupported-operator-error query-language additions
(`test_search_in_list_shorthand_matches_the_same_records_as_the_equivalent_or`,
`test_search_in_list_combines_with_and`,
`test_search_operator_like_symbol_raises_a_clear_error_not_a_silent_zero_matches`),
and 1 new in `test_explorer_filters.py` for US-23 AC3's syntax-hint
tooltip (`test_search_box_and_help_label_show_the_query_syntax_hint_tooltip`).
The standalone `logscan_query` source package (US-23's language changes,
vendored byte-for-byte into `_vendored_query/`) passes its own full
suite independently: 38/38 (23 original + 15 new for IN-list/operator
tests).

All 248 tests pass as of v4.9.13 (`python -m pytest tests/ -v`, from the outer folder,
with `.venv` active, `QT_QPA_PLATFORM=offscreen` for headless runs): the
original 7 (`test_shell_navigation.py`), 11 for the v2 design
requirements (`test_design_v2.py`), 9 for the v2.1/v3.3
surrounding-log-context requirement (`test_context_lines.py`), 19 for
v3, 8 for v3.1's performance/cancel fix, 2 for v3.2's
exact-timestamp/inferred-flag fix, 42 for US-14's real
search/filter/histogram, 14 for v4's re-freeze fix and diagnostic
logging, 3 for v4.1's search/render timing instrumentation, 4 for v4.2's
duplicate-record id fix, 10 for v4.4's real freeze
root-cause/OverflowError fixes (4 in `test_store_batched_insert.py`'s
on_progress coverage, 5 in the new `test_store_overflow_handling.py`, 1
in `test_add_logs.py` — see "Found it for real this time" above), and 7
new for v4.6/v4.7's cancel-during-store and background-storing fixes (1
in `test_add_logs.py` for v4.6's cancel, 2 more in `test_add_logs.py` for
v4.7's real StoreWorker dispatch + closeEvent() handling, 4 in the new
`test_store_worker.py` — see "Cancel during storing, then moving storing
off the UI thread entirely" above for the full writeup), and 18 new for
v4.8's real Issues/Alert Center data (8 in the new
`test_detection_service.py`, 5 in the new `test_issues_view.py`, 4 in
the new `test_alerts_view.py`, 1 more in `test_add_logs.py` — see "Real
Issues + Alert Center data" above for the full writeup), and 5 new for
v4.9's Log Explorer UI polish + tailer crash fix (4 in
`test_explorer_filters.py` for the source picker dialog + collapsible
detail panel, 1 in `test_ingest_pipeline.py` confirming `ingest_file()`
survives a transient `readline()` `OSError` — see "Log Explorer UI polish
+ tailer crash fix" above for the full writeup; the matching fix-at-source
test lives in the separate standalone `logscan_ingestion` package's own
suite, 7/7 passing there), and 6 new for v4.9.2's freeze root-cause fix
+ resizable detail panel (4 in the new `test_ingested_store.py` covering
`IngestedStore`'s throttled `resultsChanged`, 2 more in
`test_explorer_filters.py` for the since/until display fix and the new
results/detail `QSplitter` -- see "Root-caused the actual freeze,
resizable detail panel, more black-widget fixes" above for the full
writeup), 3 new for v4.9.3's search-performance fixes (double-FTS-query
elimination via `COUNT(*) OVER()`, WAL checkpoint after large in-session
inserts -- see "Search still slow at multi-million-row scale" above), and
4 new for v4.9.4's startup WAL checkpoint (the new
`test_startup_wal_checkpoint.py` -- see "Nothing happens on launch" above
for the full writeup), 6 new for v4.9.5's lazy-construction fix (the new
`test_lazy_main_window_construction.py` -- see "Still silent even after
the WAL fix" above), 9 new for v4.9.6's background-threaded Issues/
Alerts fix (the new `test_startup_detection_worker.py` -- see "Issues/
Alert Center still froze the UI right after the window appeared" above),
4 new for v4.9.7's no-filter search fix (see "Log Explorer's
unfiltered search stalled at multi-million-row scale" above), 3 new
for v4.9.8's diagnostic logging (2 in `test_search_service.py`, 1 in
`test_explorer_filters.py` -- see "Log Explorer froze again after v4.9.7"
above), 1 new for v4.9.9's Issues placeholder-click crash fix (see
"Fixed a real crash" above), 7 new for v4.9.10's background-threaded
search fix (4 in the new `test_search_worker.py`, 3 more in
`test_explorer_filters.py` -- see "Moved Log Explorer's search() to a
background thread" above), and 17 new for v4.9.11's already-imported-skip
+ database-is-locked fixes (5 in `test_search_service.py`, 5 in
`test_add_logs.py`, 3 in the new `test_busy_timeout.py`, 4 more in
`test_explorer_filters.py` -- see "Skip already-imported files, and fix a
real 'database is locked' search bug" above), 8 new for v4.9.12's
search-stall-crash + db-lock resilience fixes (5 in the new
`test_connect_lock_avoidance.py`, 3 rewritten/re-targeted in
`test_busy_timeout.py` -- see "Fixed two real bugs: 'search stall' crash
+ a much more resilient fix for database locks" above), and 18 new for
v4.9.13's context_lines() freeze fix + app-flow logging (3 in the new
`test_context_lines_worker.py`, 3 more in `test_explorer_filters.py` for
the real-database `ContextLinesWorker` wiring, 4 more in
`test_explorer_filters.py` for filter/time-range/detail-panel-toggle
logging, 4 in `test_add_logs.py` for queue-lifecycle logging, 2 in
`test_issues_view.py` for row-click logging, 2 in
`test_shell_navigation.py` for navigation logging -- see "Fixed the
newest 'UI not responding' report, plus logging for every step in the
app flow" above) -- 248 in total:

- `test_connect_lock_avoidance.py` (5 tests, NEW for v4.9.12) -- the
  read-before-write lock-avoidance fix in `schema.py`'s `connect()`, in
  isolation: `PRAGMA auto_vacuum` is read (not blindly set) on every
  call, the `=INCREMENTAL` SET only fires on a genuinely fresh database,
  the `schema_meta` row is checked with a plain `SELECT` before the
  `INSERT OR IGNORE`, and -- the real regression test -- a second
  `connect()` against an already-initialized database, made while
  another connection holds a real write lock, returns instantly instead
  of waiting for a lock it never actually needed (verified via SQLite's
  own `set_trace_callback()`, spying on the exact SQL statements each
  `connect()` call issues).
- `test_context_lines_worker.py` (3 tests, NEW for v4.9.13) --
  `ContextLinesWorker` in isolation, mirroring `test_search_worker.py`'s
  own pattern for `SearchWorker`: a real on-disk-database lookup matches
  what a direct `context_lines()` call would return, the computation
  genuinely happens off the calling thread, and a bad db path emits an
  `error` signal instead of raising.
- `test_context_lines_index_lazy_build.py` (4 tests, NEW for v4.9.14) --
  the core regression proof for the "EMERGENCY FIX" above: a plain
  `connect()` (the exact call that hung Gal's real launch) never builds
  `idx_log_records_source_line`, no matter how many times it's called;
  `ensure_context_lines_index()` builds it when missing, is a cheap
  idempotent no-op on a second call (verified via `set_trace_callback`,
  not just timing), and the built index is confirmed actually usable by
  SQLite's own query planner via `EXPLAIN QUERY PLAN`.
- `test_timestamp_index_lazy_build.py` (4 tests, NEW for v4.9.17) --
  the same proof, same pattern, for `idx_log_records_timestamp` and
  `ensure_timestamp_index()` -- see "v4.9.17" above for the root cause
  this fixes (`ExplorerView`'s time-range presets calling
  `time_bounds()` synchronously on the main thread, over an until-now
  unindexed column).
- `test_search_service.py` (51 tests as of v4.9.16, +7 new for US-15's
  `top_sources()`/`timestamps_for_volume()` — see "v4.9.16" above; 23 new
  for US-14 + 2 new for v4.1 + 1 new for v4.2 + 3 new for v4.9.3 + 4 new
  for v4.9.7 + 2 new for v4.9.8 + 5 new for v4.9.11 + 3 new for US-23
  before that) — `SearchService` in isolation, no Qt: records persist and dedupe
  correctly on replay, and genuinely persist across two separate
  `SearchService` instances sharing the same on-disk file (the actual
  "survives an app restart" behavior); `search()`'s filter composition
  (severity, source, tag, free-text query, US-08 query-language field
  filters, time range, and combinations
  of all of them) against real ingested records; an invalid query raises
  `QueryError` rather than returning silent empty results (US-08 AC3);
  result capping reports an honest true total; `distinct_sources()` and
  `time_bounds()`; `context_lines()` correctly scopes to the same source
  file and respects a narrow before/after window; `compute_histogram()`'s
  bucketing (bucket counts sum to the input, an explicit since/until
  window is respected, a single-instant timestamp doesn't divide by
  zero, an empty input returns no buckets); **v4.9.3:** a truncated
  search issues exactly one top-level SQL query (verified via SQLite's
  own `set_trace_callback`, not just reading the SQL source), a
  60,000-record insert triggers a `PRAGMA wal_checkpoint`, a 100-record
  insert does not, and a checkpoint failure never fails `add_records()`
  itself; **v4.9.11:** `file_fingerprint()`/`record_file_fingerprint()`
  round-trip correctly, a second recording for the same source path
  overwrites in place rather than accumulating a second row, fingerprints
  for different source paths stay isolated from each other, and a
  fingerprint recorded against a real on-disk database survives being
  closed and reopened as a fresh `SearchService` instance (simulating an
  app restart).
- `test_busy_timeout.py` (3 tests, new for v4.9.11) — the `connect()`
  busy-timeout fix in isolation, against real on-disk databases (SQLite's
  locking model has no meaning for `:memory:`): the long timeout is
  genuinely passed through to `sqlite3.connect()`, not just declared and
  unused; a real write lock held on another connection, released partway
  through the configured window, is waited out rather than causing a
  failure; a lock that outlasts the configured timeout still correctly
  raises `sqlite3.OperationalError` (proving this is a real ceiling, not
  an infinite wait) -- see "Skip already-imported files, and fix a real
  'database is locked' search bug" above for the full root-cause writeup.
- `test_histogram_widget.py` (7 tests, new) — `HistogramWidget` in
  isolation: renders without crashing on an empty bucket list, stores
  whatever buckets it's given, a real click-and-drag emits `rangeSelected`
  with the correct since/until, a sub-4px drag is treated as a click (no
  spurious zoom), a drag against an empty chart doesn't emit or crash, a
  double-click emits `resetRequested`, and a fresh `set_buckets()` call
  clears any drag in progress.
- `test_explorer_filters.py` (43 tests as of v4.9.16, +4 new for
  `apply_external_filter()` — US-15's deep-link entry point, see
  "v4.9.16" above; 12 new for US-14 + 1 new for v4.1 + 4 new for v4.9 +
  2 new for v4.9.2 + 1 new for v4.9.8 + 3 new for v4.9.10 + 4 new for
  v4.9.11 + 3 new for v4.9.12/v4.9.13's deleteLater/ContextLinesWorker
  coverage + 1 new for US-23 AC3's syntax-hint tooltip + 1 new for
  v4.9.15's reentrancy fix before that) — the filter panel and
  histogram wired through the real `MainWindow`/`AddLogsView`/
  `ExplorerView`/`SearchService` stack: the filter panel and histogram
  stay hidden until real data exists and appear once it does; unchecking
  a severity narrows the table AND the histogram together (and unchecking
  every severity shows zero results, not "no filter"); deselecting a
  source narrows to just the other file; the query box runs a real search
  on Enter and shows a clear error for invalid syntax; the time-range
  preset combo and direct since/until edits both narrow results; a
  histogram click-and-drag narrows the table to that window and switches
  the preset to "Custom"; a histogram double-click (`resetRequested`)
  resets back to "All time"; a tag checkbox filters to only
  inferred-timestamp rows; **v4.9:** `SourcePickerDialog`'s search box
  filters the checkbox list and Select all/Clear only ever touch the
  currently-filtered (visible) checkboxes, choosing sources via the
  dialog updates both the sidebar's summary label and the results table,
  the Record detail panel's collapse button hides its content while
  keeping the header visible and toggles back, and clicking a new row
  always reopens a previously-collapsed panel expanded; **v4.9.2:**
  since/until fields never show sub-second precision or an over-long
  value after picking a time-range preset, and the results/detail panel
  splitter exists, is vertical, isn't collapsible-to-zero, with the
  detail panel's content living in a resizable `QScrollArea`; **v4.9.10:**
  against a real on-disk (not `:memory:`) database, a filtered search run
  through `ExplorerView` still returns the correct records and total via
  the new background `SearchWorker`, an invalid query still surfaces its
  `QueryError` in the query-error label exactly as before, and triggering
  a second search while one is still in flight defers into exactly one
  follow-up search rather than starting a second overlapping worker;
  **v4.9.11:** the "Searching…" indicator is genuinely visible (checked
  via `isHidden()`, not `isVisible()` -- see this file's own established
  gotcha note) the instant a real background search starts, and is always
  replaced by the true final state once results land, whether that state
  ends up hidden (no truncation) or visible with real text (a truncated
  result); a simulated genuine `SearchWorker.error` shows the new visible
  "Search couldn't complete" message rather than silently rendering as an
  empty table; **v4.9.16:** `apply_external_filter()` (US-15's Dashboard
  deep-link entry point) narrows by source, narrows by severity, sets a
  time range, and — the point of `blockSignals()` around the checkbox
  updates — runs exactly one search no matter how many of its five
  independent filter arguments are set in the same call (verified by
  temporarily removing the `blockSignals()` guard and confirming the test
  then fails with 4 searches instead of 1, before restoring the fix).
- `test_dashboard.py` (12 tests, NEW for v4.9.16) — US-15's Overview
  Dashboard through the real `MainWindow`/`AddLogsView`/`DashboardView`/
  `DetectionService`/`SearchService` stack: placeholder sample data shows
  before any file is ingested; Top Sources shows real per-source counts,
  most first; Top Issues/Active Alerts reflect real US-09/US-10/US-11
  detection; the Volume Over Time histogram covers every ingested record
  and the Error Rate Trend histogram covers only ERROR/FATAL records;
  Dashboard rebuilds automatically the moment a new file finishes storing
  (`IngestedStore.resultsChanged`); clicking a Top Sources row lands on
  Log Explorer filtered to just that source, clicking a Top Issues/Active
  Alerts row lands on Issues/Alert Center; a histogram drag-zoom on
  either chart deep-links to Explorer with that exact time window (the
  error chart also pre-selects ERROR/FATAL); the "View in Log Explorer →"
  buttons under each chart do the same without a drag gesture.
- `test_startup_detection_worker.py` (10 tests, updated for v4.9.17) —
  `StartupDetectionWorker`'s `finished_ok` signal now carries a third
  result (`DashboardStartupResult`: `top_sources`/`volume`/
  `error_volume`), computed on the same background thread as Issues'/
  Alerts' own startup reads — extending, not replacing, v4.9.6's original
  freeze fix (see "Issues + Alert Center" below for that history). The
  worker-in-isolation test now also proves the new bundle matches a
  direct call the same way `ranked_issues()`/`active_alerts()` already
  did; the `MainWindow(lazy=True)` end-to-end tests now also confirm
  Dashboard's placeholder (a real `DashboardView` even before the swap,
  unlike Explorer/Issues/Alerts' plain-`QWidget` placeholders — object
  identity is checked, not `isinstance`) gets correctly replaced with the
  real, seeded one. **v4.9.17:** one new test confirms `run()` itself now
  also builds `idx_log_records_timestamp` (checked against a fresh
  connection to the on-disk database, the same way a next real launch
  would see it).
- `test_search_worker.py` (4 tests, new for v4.9.10) — `SearchWorker` in
  isolation, mirroring `test_startup_detection_worker.py`'s own pattern:
  a background search computes the same result a direct, synchronous
  `SearchService.search()` call would; the computation genuinely runs off
  the main thread (the `finished_ok` callback fires with a captured
  thread id, proving it isn't silently synchronous); an invalid query
  emits `query_error` rather than raising; and a bad/nonexistent database
  path emits `error` rather than crashing the worker thread.
- `test_ingested_store.py` (4 tests, new for v4.9.2) — `IngestedStore`'s
  throttled `resultsChanged` in isolation: the first-ever `add_result()`
  call always emits immediately; a rapid burst of 20 back-to-back calls
  (simulating a large batch import with no real time between files)
  collapses into far fewer than 20 emissions while every result is still
  stored, in order, regardless of whether its own notification fired;
  `force_notify=True` always emits even mid-throttle window (what
  `AddLogsView` passes for the last file in a queue); results stay
  correctly most-recent-first ordered whether or not their notification
  was throttled away.

- `test_ingest_pipeline.py` (16 tests, 4 from v3.1, 3 new for v4.2, 1 new
  for v4.9) — the real ingestion pipeline against actual temp files on
  disk (not mocked): correct severities,
  the record's `source` field carrying the real full file path,
  multi-line stack-trace grouping, severity-count tallying, graceful
  handling of a missing/empty file (no crash), `real_context_lines()`
  correctly slicing the real 150-before/150-after window (widened from
  25/25 per Gal 2026-08-12) without overrunning a short file; **v4.2:**
  ingesting the same file twice produces identical record ids record-for-
  record, every record within one file gets its own distinct id, and the
  same line number in two different files gets two different ids;
  **v4.9:** `ingest_file()` survives a transient `readline()` `OSError`
  (simulated OneDrive-placeholder-style failure) — the first attempt
  comes back with a clear error instead of raising, and a retry recovers
  every real line, matching the fix in `_vendored_ingestion/watcher.py`.
- `test_add_logs.py` (18 tests, 4 from v3.1, 2 new for v3.2, 1 new for
  v4.4, 1 new for v4.6, 2 new for v4.7, 5 new for v4.9.11 -- plus its
  separate v4 additions bullet below, 31 total in this file, matching
  `pytest --collect-only`) — `AddLogsView.ingest_paths()`
  (the seam both drag-drop and Browse funnel into) adding a real file,
  showing a friendly error for a missing one, newest-on-top ordering;
  that ingested records actually appear at the top of the Log Explorer
  table and its detail panel (real source path, real stack trace when
  present); that placeholder rows still work exactly as before; the
  `make_source_path_row()` widget's Open-file/Copy-path buttons
  (`QDesktopServices.openUrl` monkeypatched so tests never actually
  launch an OS file association); **v3.1:** the progress row appears the
  instant ingestion starts and hides once it's done, the Cancel button
  stops an in-flight ingest against a real 100,000-line file and adds no
  records (and drops anything still queued behind it), the view accepts
  a fresh ingest normally right after a cancel (proves it isn't left in
  a stuck state), and (updated for US-14) a file bigger than
  `search_service.MAX_RESULTS` renders exactly the capped number of rows
  with an honest "N of at least M" notice visible; **v3.2:** a real row with a
  non-round millisecond value (`,884`) in its log line shows exactly
  that in both the table and detail panel (not truncated to whole
  seconds), and a line with no recognizable timestamp gets the visible
  `~ inferred` marker -- table cell, tooltip, and a distinct detail-panel
  line -- while a normally-parsed row shows none of that; **v4.9.11:**
  re-dropping an unchanged, already-fully-imported file never calls
  `ingest_file()` a second time and shows a real, visible "already
  imported" recent-list entry instead; a genuinely modified file (a real
  append, with its mtime explicitly forced forward so the test doesn't
  depend on wall-clock timing) IS re-ingested, not skipped; a fatal
  ingest error, and a cancelled ingest, both correctly leave no
  fingerprint recorded, so neither would ever be wrongly skipped on a
  later retry.
- `test_ingest_pipeline.py`'s v3.1 additions (4 of its 12 tests) —
  `ingest_file()`'s new `on_progress`/`should_cancel` parameters
  directly: progress is reported for both the "reading" and "parsing"
  stages with strictly increasing, accurate counts; cancelling before
  ingestion starts, partway through reading, and partway through parsing
  all correctly return `cancelled=True` with zero records -- never a
  half-parsed result.
- `test_store_batched_insert.py` (8 tests, 4 from v4 + 4 new for v4.4) —
  the fix for the re-freeze bug, against a REAL file-backed database
  (`tmp_path`, not `:memory:` -- see the file's module docstring for why
  that distinction is the whole point): `insert_many()` commits exactly
  once regardless of record count (a deterministic `COMMIT`-statement
  count via `set_trace_callback`, not a timing budget); dedup-by-id still
  works correctly within one batched call; 150,000 records insert in well
  under the old multi-minute freeze; standalone `insert()` is untouched
  and still commits immediately per call; **v4.4:** `on_progress` fires
  at every checkpoint plus one final call with the true total; that final
  call isn't duplicated when the total lands exactly on a checkpoint; the
  single most important one -- reporting progress mid-batch still commits
  **exactly once** (this is the actual regression real hardware numbers
  from Gal's machine showed: an extra commit at every checkpoint would
  have reintroduced the 1.6-6.5s-per-commit stall); omitting `on_progress`
  entirely (existing call sites) behaves exactly as before.
- `test_store_overflow_handling.py` (5 tests, new for v4.4) — the
  `OverflowError`/`sqlite3.Error` fix for `_insert_row()`: a record with
  an out-of-range `file_offset` is skipped, not fatal; same for an
  out-of-range `line_number`; one poisoned record in the middle of a
  100-record batch still leaves the other 98 stored (the actual
  user-visible fix -- before this, the whole file was lost); a batch
  where every record is bad still returns cleanly (0 stored, no raise);
  the skipped record's id is named in the logged warning so it's
  diagnosable from `logscan.log`.
- `test_store_worker.py` (4 tests, new for v4.7) — `StoreWorker` in
  isolation, run against a REAL on-disk database (not `:memory:`,
  deliberately -- see the file's module docstring): the single most
  important one,
  `test_store_worker_persists_records_visible_from_a_separate_connection`,
  proves a totally separate `SearchService` reading the same file
  afterward sees every record the worker committed (the actual point of
  giving the worker its own connection); progress fires with increasing
  counts and a correct final total; cancelling mid-store stops early AND
  leaves exactly what was reported as "stored" actually committed to disk
  (not silently rolled back); a storage failure emits the `error` signal
  instead of crashing the worker thread or the process.
- `test_startup_wal_checkpoint.py` (4 tests, new for v4.9.4) —
  `_vendored_storage/schema.py`'s startup WAL checkpoint, against a REAL
  on-disk database with its WAL deliberately grown past the (patched-down,
  for the test) threshold via `PRAGMA wal_autocheckpoint=0` + a real batch
  insert: an already-bloated WAL shrinks once the checkpoint runs; a small
  WAL, nowhere near the threshold, is left alone (no checkpoint statement
  issued at all, verified via `set_trace_callback`); `connect()` itself,
  not just the private helper called directly, triggers the checkpoint on
  a fresh connection to an already-bloated database (the actual code path
  `MainWindow`'s startup hits); a checkpoint failure (simulated via the
  same raising-proxy pattern as `test_search_service.py`'s equivalent
  test) never raises out of `connect()`.
- `test_app_logging.py` (6 tests, new for v4) — `setup_logging()` creates
  the log directory and writes a startup line; messages logged via
  `get_logger()` land in the configured file, tagged with the calling
  module's name; calling `setup_logging()` twice doesn't attach duplicate
  handlers (which would double-write every line); an uncaught exception
  is logged with its full traceback via the installed `sys.excepthook`
  before the default hook runs; `default_log_dir()` resolves to a `logs/`
  subfolder next to the database.
- `test_add_logs.py`'s v4 additions (4 of its tests) — a file bigger than
  one progress checkpoint (`_STORE_PROGRESS_EVERY`, renamed from
  `_STORE_CHUNK_SIZE` in v4.4 -- see that constant's comment for why)
  still lands every single record in `SearchService`, and `_storing` is
  reliably reset to `False` afterward; a file dropped while a previous
  one is still in its store phase is queued rather than starting a second
  concurrent write through the same SQLite connection; `MainWindow.
  closeEvent()` refuses to close (and doesn't touch `search_service`'s
  connection) while `_storing` is `True`; the "📂 Logs" topbar button
  creates the log folder if it doesn't exist yet, without invoking the
  real OS file browser in tests.
- `test_add_logs.py`'s v4.4 addition (1 test) —
  `test_a_storage_failure_on_one_file_still_lets_the_next_queued_file_process`:
  reproduces Gal's real `OverflowError` traceback via a monkeypatched
  `add_records()`, confirms the failure surfaces as a visible error
  (`status_label`) rather than a stuck progress bar, confirms `_storing`
  isn't left `True`, and confirms a second file dropped afterward still
  processes normally -- proving the queue doesn't get permanently stuck.
- `test_add_logs.py`'s v4.6 addition (1 test) —
  `test_clicking_cancel_mid_store_stops_early_keeps_partial_records_and_shows_a_cancelled_message`:
  simulates a real Cancel click landing mid-store (via a monkeypatched
  `QApplication.processEvents()` that clicks Cancel on its first call --
  the only point control returns to Qt during a synchronous store), then
  confirms the loop actually stopped early (fewer records stored than the
  file contained), the queue was cleared, and a distinct amber "Cancelled
  saving..." message appeared (not the generic red error style).
- `test_add_logs.py`'s v4.7 additions (2 tests) —
  `test_ingest_paths_with_a_real_file_backed_db_actually_uses_a_background_store_worker`:
  end-to-end, with a REAL file-backed `SearchService` (not `:memory:`),
  confirms a real `StoreWorker` gets constructed (via a spy subclass, not
  a timing-dependent poll) and that its stored records are visible
  through the same `search_service` instance Log Explorer reads from;
  `test_main_window_closes_by_cancelling_and_waiting_for_an_in_flight_store_worker`:
  confirms `closeEvent()`'s new branch for a real `StoreWorker` in flight
  cancels-and-waits it (and lets the window close), distinct from the
  existing `test_main_window_refuses_to_close_while_a_file_is_mid_store`
  test just above it, which covers the OTHER, ":memory:"-only branch
  that still refuses to close.
- `test_detection_service.py` (10 tests, 8 new for v4.8, 2 new for
  v4.9.1) — `DetectionService`
  in isolation, no Qt, against real ingested records (via `ingest_file()`,
  same as `test_search_service.py`): 5 occurrences of the same underlying
  error (differing only by an id number inside the message) cluster into
  ONE issue via US-09's normalization, and that cluster outranks a
  1-occurrence different error via US-11's occurrence-count factor;
  INFO/WARN records are correctly excluded from clustering by default; a
  real burst of 6 errors 90 minutes after a lone earlier one (comfortably
  past the default 60-minute baseline window) is correctly detected as
  ONE spike event; a steady, non-bursty trickle of errors correctly
  detects no spike; `records_for_detection()`'s `limit`/`truncated`
  contract and its severity filter, tested directly; a perf sanity check
  timing `cluster_records()`+`rank_issues()`+`detect_spikes()` together
  against 200,000 synthetic records, justifying `DETECTION_MAX_RECORDS`;
  **v4.9.1:** `ranked_issues()` immediately followed by `active_alerts()`
  makes exactly one `records_for_detection()` call (not two), and the
  cache correctly refreshes rather than serving stale data once new
  records are stored in between two calls.
- `test_issues_view.py` (6 tests, 5 new for v4.8 + 1 new for v4.9.9) — `IssuesView` in
  isolation: falls back to the placeholder sample with no
  `detection_service` at all, AND separately with a `detection_service`
  but a still-empty `SearchService` (proving it's `has_any_records()`
  gating real mode, not merely whether a service object was passed in);
  once real data exists, shows exactly one real issue row for 4 clustered
  occurrences with the real count in the title and "Real ranked list" in
  the subtitle, and clicking it opens the detail panel; that detail panel
  specifically shows a REAL source path (the actual temp file's real
  resolved path) and a REAL stack trace frame from an actual stored
  occurrence, not placeholder sample text; auto-refreshes from placeholder
  to real mode when `IngestedStore.resultsChanged` fires.
- `test_alerts_view.py` (4 tests, new for v4.8) — `AlertsView` in
  isolation: placeholder fallback with no `detection_service`; a real
  detected spike renders exactly one row with the real count in the
  title; real mode with real data but zero currently-spiking bursts still
  shows "Alert Center (0)" and "Real detected volume spikes" in the
  subtitle (proving real-mode-with-nothing-to-show is distinguishable
  from not-yet-wired-up placeholder mode, not the same as it); auto-
  refreshes on `IngestedStore.resultsChanged`.
- `test_add_logs.py`'s v4.8 addition (1 test) —
  `test_ingested_file_records_flow_all_the_way_to_issues_and_alerts`:
  the true end-to-end proof, driving the exact same production seam a
  real drag-and-drop or Browse click would (`ingest_paths()` ->
  `StoreWorker` -> `IngestedStore.resultsChanged`), confirming a real
  ingested file's one ERROR record shows up as a real ranked issue in
  Issues (title "Issues (1)") and is correctly reflected in Alert Center
  (title "Alert Center (0)" -- a single occurrence can never clear US-10's
  spike floor) -- not just reachable via SearchService/DetectionService
  called directly, the way the more focused unit tests above do.

Four real bugs were caught and fixed during this work, each only
visible once real end-to-end wiring was exercised (small isolated unit
tests never would have caught any of them):

1. (v3) Rebuilding the Explorer table after a file is added could leave
   a stale severity-badge cell widget visually layered behind the new
   one for a reused row index (`setCellWidget`'s replacement is deferred
   via `deleteLater`). Fixed by dropping the table to 0 rows before
   repopulating it, forcing a full teardown first.
2. (v3.1, the one Gal found) A 50MB/~480,000-line file left the whole
   app "Not Responding" for minutes, with no way to stop it -- root
   cause was ingestion running on the UI thread plus per-row custom Qt
   widgets in the Explorer table. See "Performance & Cancel" above for
   the full writeup, measurements, and test steps.
3. (US-14) `AddLogsView._on_worker_finished()` was inserting into
   `IngestedStore` (which synchronously fires the `resultsChanged` signal
   Explorer listens to) BEFORE inserting the same records into
   `SearchService`. The result: Explorer would rebuild itself and query
   `SearchService` a moment before that file's records actually existed
   there, so newly-added files silently kept showing the old placeholder
   rows until the NEXT unrelated refresh. Caught immediately by
   `test_add_logs.py`'s existing "records appear at top of Explorer"
   tests once they were updated for US-14's new ordering -- every one of
   them started timing out. Fixed by reordering the two writes so
   `SearchService` is always populated first.
4. (v4, the one Gal found right after US-14 shipped) Reordering the two
   writes to fix bug #3 above meant `SearchService.add_records()` -- and
   underneath it, `LogStore.insert_many()`, which committed once per
   record -- now ran synchronously on the UI thread for every ingested
   file. For a real 51MB/~150,000-record file that's ~150,000 disk
   flushes, which re-created the exact "Not Responding" freeze v3.1 had
   already fixed, just via a new code path (storage, not parsing). See
   "Fixing the freeze again, plus diagnostic logs (v4)" above for the
   full root-cause writeup, fix, and measurements.

Mapped to the backlog's actual US-13 test steps:

1. **"Gal builds and launches the app locally and confirms it opens
   without errors."**
   `test_main_window_constructs_and_shows_without_error` automates the
   "constructs and shows without raising" half of this — verified here
   headlessly (Qt's `offscreen` platform plugin) with 4 rendered
   screenshots confirming the layout looks right (delivered alongside
   this package). **The literal "Gal launches it on his own Windows
   machine" step is Gal-only and not claimed as done** — this is why
   US-13 should stay "In Progress" on the board until Gal runs
   `run_app.py` himself and confirms.
2. **"Click through all four main views and confirm each loads (even
   with placeholder data)."**
   Fully automated: `test_all_four_views_are_reachable_via_nav_buttons`
   clicks each of the 4 sidebar buttons via `qtbot.mouseClick` and
   confirms the correct view becomes visible and the correct button
   shows checked (and only that one). `test_each_view_shows_its_placeholder_data`
   confirms each view isn't just an empty page — the Top Issues list,
   Active Alerts list, log results table, Issues list, and Alert Center
   list all contain their expected placeholder rows.
3. **"Disconnect from the network and confirm the app still
   functions."**
   Not literally reproducible as an automated test (can't unplug this
   sandbox's network mid-test), so instead proven structurally:
   `test_no_networking_imports_anywhere` statically confirms no
   networking-capable import exists anywhere in the package — see
   "Offline verification" above. If Gal wants to additionally confirm
   this by hand: disable Wi-Fi/Ethernet, launch `run_app.py`, click
   through all 4 views — nothing should behave differently, since
   nothing in the app was ever able to reach the network.

Plus 2 supporting regression tests: `test_starts_on_the_dashboard_view`
(the correct default landing view per the wireframe),
`test_switching_views_repeatedly_does_not_duplicate_or_lose_widgets` and
`test_go_to_unknown_view_raises` (defensive coverage for the navigation
method every future story will call into).

Mapped to the backlog's actual US-14 test steps:

1. **"Load sample data, apply a severity+time filter, confirm the
   histogram and log list both update to match."**
   `test_unchecking_a_severity_narrows_the_table_and_histogram_together`
   and `test_time_preset_all_time_then_last_1_hour_narrows_results`
   automate this against real ingested data — the histogram's own bucket
   counts are asserted to sum to exactly what the table shows, not just
   "both changed."
2. **"Click-and-drag on the histogram to zoom; confirm the log list
   narrows to that window."**
   `test_histogram_drag_zoom_narrows_the_table_to_that_window` drives a
   real `QTest.mousePress`/`mouseMove`/`mouseRelease` sequence across the
   widget (the same gesture a person would make) and confirms the table
   row count and histogram bucket sum agree afterward, plus the preset
   combo switches to "Custom". `test_histogram_widget.py` separately unit
   -tests the widget's own drag-to-range-selected mapping in isolation.
3. **"Expand a log line and confirm surrounding context lines are shown
   correctly."**
   Unchanged behavior, re-verified against the new `SearchService`-backed
   data path: `test_explorer_detail_for_a_real_row_shows_the_real_source_path_and_open_link`
   and the context-lines-specific coverage in `test_context_lines.py`
   still pass; `test_search_service.py`'s `context_lines()` tests cover
   the new lookup mechanism (by source + line-number range) directly.

## Not yet in scope (flagged for later stories)

- **"The expand button doesn't work" in Log Explorer -- reported by Gal
  (2026-08-16), not yet reproduced or root-caused.** Investigated by
  reading the Record detail panel's collapse/expand code
  (`_toggle_detail_collapsed()` in `explorer_view.py`) directly: no bug
  found by inspection, and `test_explorer_filters.py` already has a
  passing, dedicated test that clicks the exact "▲ Collapse"/"▼ Expand"
  button both directions and asserts the panel's content and the button's
  own label update correctly each time. Two real possibilities this
  doesn't rule out: (1) Gal could have been on a build older than
  v4.9.10/v4.9.11 when the pattern last changed underneath this button --
  this project has hit that exact "stale build" confusion before (see
  `__init__.py`'s own comment on the version marker); (2) there could be
  a rendering-only issue that only shows up on Gal's real machine, the
  same bug CLASS as the v4.5/v4.9/v4.9.2 black-widget rendering bugs,
  which this project's headless offscreen tests can't catch by
  construction. Deliberately not guessed at further without real
  evidence, per this project's own established pattern -- a screenshot
  (and confirmation of the exact title-bar version at the time) would
  pinpoint this precisely, the same way it has for every other UI bug in
  this project so far. **v4.9.13 update:** `_toggle_detail_collapsed()`
  now logs `Detail panel toggled: now collapsed/expanded` on every real
  invocation -- still not reproduced, but the next report can now be
  diagnosed conclusively from `logscan.log` alone: the log line's
  presence or absence right after the click pins down whether the click
  is reaching this handler at all (rendering-only bug) or not (an
  event-wiring/hit-testing bug instead) -- see "Fixed the newest 'UI not
  responding' report, plus logging for every step in the app flow"
  above.
- ~~**Search results could be silently wrong (empty) during a concurrent
  import -- "database is locked".**~~ **Fixed in v4.9.11** (see "Skip
  already-imported files, and fix a real 'database is locked' search bug"
  above) -- `connect()` now waits out a contended lock instead of failing
  after 5 seconds. Left here, struck through, for the same reason as the
  entries below: the original diagnosis stays easy to find.
- **Dashboard still reads placeholder data.** Log Explorer (US-14) and
  Issues/Alert Center (v4.8, see "Real Issues + Alert Center data" above)
  now show real data once anything's been ingested; the Overview
  Dashboard's widgets are the one remaining view still on
  `sample_data.py`'s fixed numbers. Wiring the Dashboard to real
  aggregates is US-15.
- **Alert Center's rule engine and lifecycle (US-16).** v4.8 wired real
  US-10 volume-spike detection into Alert Center, but every real alert
  shown is "Triggered" only -- there's no persisted
  Triggered -> Acknowledged -> Resolved state (acknowledging/resolving an
  alert does nothing yet), and the other three rule types the wireframe
  names (Threshold / New error type / Absence) aren't implemented, only
  volume spikes. Both are US-16's own rule-engine work.
- **Sidebar nav badge counts are still static.** `Issues (107)` /
  `Alert Center (2)` in the left sidebar are still US-13's fixed
  placeholder numbers even once the views themselves show real, live
  counts (v4.8) -- only each view's own title/list updates live.
  Wiring the sidebar badges to the same real counts is straightforward
  follow-up work, not done in this pass.
- ~~**`resultsChanged` fires once per file, not once per batch**~~ --
  **fixed in v4.9.2** via a synchronous wall-clock throttle in
  `IngestedStore.add_result()` (see "Root-caused the actual freeze,
  resizable detail panel, more black-widget fixes" above). Left here,
  struck through, so the earlier "a QTimer debounce was tried and broke
  things" writeup stays easy to find for context on why the eventual fix
  deliberately avoided a timer.
- ~~**Log Explorer's search() still runs on the UI thread.**~~ **Fixed in
  v4.9.10** (see "Moved Log Explorer's search() to a background thread"
  above) -- search() now runs on a background `SearchWorker` thread the
  same way storing was moved to one in v4.7 (`store_worker.py`). v4.9.6
  had deliberately scoped Explorer's own initial search out of its
  background-threading fix (see "Issues/Alert Center still froze the UI
  right after the window appeared" above), so Issues/Alert Center's
  equivalent reads were backgrounded well before Explorer's were; v4.9.10
  closes that gap. Left here, struck through, for the same reason as the
  entries above: the original diagnosis stays easy to find.
  ~~Gal's real `logscan.log` (2026-08-15, database now ~5 million
  records) showed an unfiltered search taking **507 seconds**, fully
  blocking the UI. Root cause: `search()`'s `COUNT(*) OVER()`
  optimization (added v4.9.3 to avoid a second query for the total match
  count) is fast when a filter narrows the row set first, but for an
  unfiltered "match everything" search, SQLite had to materialize and
  count the window function over the full table before `LIMIT` could be
  applied.~~ **Fixed in v4.9.7** (see "Log Explorer's unfiltered search
  stalled at multi-million-row scale" above) -- the no-filter branch now
  uses a plain `SELECT COUNT(*)` plus an index-satisfied `ORDER BY
  ingested_at DESC LIMIT ?`, both independent of total table size, in
  place of the window-function query. Left here, struck through, for the
  same reason as the `resultsChanged` entry above: the original
  diagnosis stays easy to find. Elasticsearch was considered as an
  alternative when Gal first reported the stalls, and deliberately
  deferred in favor of this targeted fix -- see "Log Explorer's
  unfiltered search stalled at multi-million-row scale" above for that
  reasoning; ES remains a future option only if SQLite genuinely can't
  keep up after this fix. **A NEW, different freeze was reported right
  after v4.9.7 shipped** -- confirmed via Gal's own logscan.log that this
  is NOT a recurrence of the 507s regression above (the exact search shown
  frozen in his screenshot logged as 0.119s/0.127s) -- v4.9.8 added timing
  to the two previously-uninstrumented reads on Explorer's post-search
  critical path (`distinct_sources()`, `context_lines()`) plus the
  row-click cycle around them, and that instrumentation, combined with
  Gal's next `logscan.log`, pinpointed the real cause: a broad filtered
  free-text query (`error or skybox`, 446,085 matches) taking 5.6-12+
  seconds inside `search()` itself, on the UI thread. **Fixed in
  v4.9.10** -- see "Moved Log Explorer's search() to a background
  thread" above. See "Log Explorer froze again after v4.9.7" above for
  the original diagnostic writeup.
- **Issues/Alert Center's detection cap (v4.8).** Clustering/ranking/
  spike-detection read at most `search_service.DETECTION_MAX_RECORDS`
  (200,000) ERROR/FATAL records at once, most-recent-first, with an
  honest "based on the most recent records" note if that's ever hit --
  same reasoning as Explorer's own `MAX_RESULTS` cap below, sized much
  larger since this isn't a user-narrowed page of results.
- **Explorer's search-result cap (US-14).** A single search can show at
  most `search_service.MAX_RESULTS` (2,000) matching records at once,
  with an honest "N of at least M" notice -- this replaced v3.1's
  per-file 5,000-row cap with a global, filter-aware one, but the
  underlying reasoning is the same: rendering an unbounded table is still
  the freeze risk v3.1 fixed. In practice this only matters for a very
  broad, unfiltered search across a huge dataset; narrowing with any
  filter (severity/source/tag/time/query) almost always brings the true
  match count well under 2,000.
- **Cross-view drill-through.** The wireframe's click-through behavior
  *between screens* (dashboard chart → filtered Log Explorer, alert →
  underlying issue, etc.) isn't implemented — that's UI logic that
  belongs with each view's real story, not the shell. (Within-view
  detail panels — row → stack trace, surrounding context, source path
  — *are* implemented.)
- **Packaging/installer.** This runs from source via `run_app.py`.
  Producing a PyInstaller `--onedir` build Gal can install is US-20.
