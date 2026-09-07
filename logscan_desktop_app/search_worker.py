"""Background-thread runner for Log Explorer's search() calls (v4.9.10,
2026-08-15).

Root-caused via v4.9.8's own diagnostic logging: a broad filtered query
(Gal's `error or skybox`, matching 446K+ of his ~6M-record database) took
5.6-12+ seconds, entirely on the UI thread -- long enough for Windows to
mark the window "(Not Responding)". This mirrors StoreWorker's/
StartupDetectionWorker's already-proven "own SQLite connection, safe
under WAL mode" pattern: this worker cannot reuse ExplorerView's existing
`search_service` (it belongs to the UI thread), so it opens its own,
connected to the same on-disk db_path, entirely within `run()`.

Through v4.9.115, ExplorerView consumed this worker's result via a
nested `QEventLoop` that blocked the caller until a result was ready --
kept the window responsive (repaints, accepts input) while it waited,
but the calling method itself, and every caller of it, still didn't
return until the search actually finished.

v4.9.116 (2026-08-31, US-73 part 1, per Gal: "we just need to make the
UI responsive anytime with no relation to backend actions"): ExplorerView
now consumes this worker the same way add_logs_view.py's IngestWorker
always has -- a genuine queued/async callback. `explorer_view.py`'s
`_start_search()` connects `finished_ok`/`query_error`/`error` to
handlers that finish the search whenever this thread actually gets
there, and returns immediately after `worker.start()`. Nothing about
this worker itself changed -- it still just runs one `search()` call on
its own connection and emits one of three signals -- only how the caller
waits on it did.

v4.9.148 (2026-09-07) diagnostic timing, per real evidence in Gal's own
logscan.log during a heavy concurrent-ingest stress test (importing the
full LogHub benchmark corpus -- HDFS/Hadoop/HPC/SSH/Proxifier/Apache/
HealthApp/Mac -- several GB total, some intentionally cancelled mid-
import, while also actively using Log Explorer): `_run_search`'s own
full-cycle timing (explorer_view.py) showed a 64.337s total against
SearchService.search()'s own internal timing of only 1.622s for the
SAME search -- a ~62.7s gap with no existing instrumentation to explain
it. Smaller versions of the same gap (5.533s/6.526s cycle vs. sub-0.2s
search) appeared earlier in the same session, every time overlapping a
concurrent large `add_records()` chunk (a single streamed 20,000-row
insert, sometimes itself taking 10-117s on Gal's real, ~5.6GB database).

Two controlled benchmarks against this exact codebase (real
`schema.connect()`/`SearchService()` calls, run concurrently with a
genuinely held-open write transaction on another thread) directly RULED
OUT the two most likely code-level causes: (1) `executescript(_DDL)` (or
the `ingested_files`/`resume_checkpoints` "CREATE TABLE IF NOT EXISTS"
calls in `SearchService.__init__`) blocking behind a concurrent writer's
open transaction on an ALREADY-ESTABLISHED database -- it does not
(confirmed: a real no-op `CREATE TABLE IF NOT EXISTS` on a table that
already exists returns in under 1ms even while another connection holds
a genuine multi-second uncommitted transaction open; only the very
FIRST-ever creation of a brand-new table blocks, which cannot explain a
gap recurring minutes apart on a database that's been running for
weeks); (2) the `sqlite3` module holding the GIL for the whole duration
of `insert_many()`'s per-row `execute()` calls, starving other Python
threads -- also ruled out (a synthetic spinner thread kept ~96% of its
unhindered throughput running concurrently with a real multi-second span
of repeated `INSERT` calls on another thread).

Neither reproduces at this project's own (much smaller/differently-
provisioned) sandbox database scale, so the real mechanism needs to be
pinpointed from Gal's own real numbers next -- same "add logging first,
don't guess" discipline as v4.9.8's original `_run_search`/
`context_lines`/`distinct_sources` instrumentation, which is exactly how
every real freeze in this project's history (v4 through v4.9.105) was
actually root-caused. `_constructed_at` marks the moment this worker
object is created (always immediately before `.start()`, see
explorer_view.py's `_start_search()`), so the NEXT real log can show
whether the missing time is (a) OS/Qt thread-scheduling delay before
`run()` even begins, (b) inside `run()` itself (already covered by
`SearchService.search()`'s own timing, and now also by a fresh
`SearchService()` construction timer below -- ruled out above at this
project's own db scale, but worth confirming against Gal's real one
too), or (c) Qt's queued-signal delivery back to the main thread after
this worker's own work is already done (see `_emitted_at` below and
explorer_view.py's `_on_ok()`, which logs the corresponding delivery
delay). Purely additive -- no behavior change, matching every other
diagnostic-only log line already in this file/search_service.py."""

from __future__ import annotations

import time
from typing import Optional

from PySide6.QtCore import QThread, Signal

from logscan_desktop_app.app_logging import get_logger
from logscan_desktop_app.search_service import QueryError, SearchService

logger = get_logger(__name__)


class SearchWorker(QThread):
    """Runs ONE SearchService.search(**params) call on a background
    thread. `params` is the exact kwargs dict search() accepts
    (query_text/severities/sources/tags/since/until)."""

    finished_ok = Signal(object)  # SearchResult
    query_error = Signal(str)     # str(QueryError) -- invalid query syntax
    error = Signal(str)           # str(exception) -- anything else unexpected

    def __init__(self, db_path: str, params: dict, parent=None) -> None:
        super().__init__(parent)
        self._db_path = db_path
        self._params = params
        # v4.9.148 diagnostic timing -- see this module's own docstring
        # update for the full real-evidence writeup. Recorded here (always
        # immediately before explorer_view.py calls .start()) rather than
        # at the top of run(), specifically so the gap BETWEEN the two can
        # be measured -- that gap is OS/Qt thread-scheduling delay, not
        # anything this worker's own code controls.
        self._constructed_at = time.perf_counter()
        self.emitted_at: Optional[float] = None

    def run(self) -> None:  # noqa: D102 -- QThread override
        # v4.9.148 diagnostic timing -- see this module's own docstring.
        scheduling_delay = time.perf_counter() - self._constructed_at
        level = logger.warning if scheduling_delay > 1.0 else logger.info
        level(
            "SearchWorker: thread scheduling delay (construction -> run() starting): %.3fs",
            scheduling_delay,
        )
        search_service = None
        try:
            # check_wal_bloat=False (2026-08-24): see schema.connect()'s
            # own docstring for the full writeup -- this is a pure-read,
            # opened-and-closed-every-search connection, and proactively
            # checkpointing a possibly-bloated WAL here was real,
            # evidenced contention against add_records()'s own concurrent
            # checkpoint, not this call's job.
            #
            # v4.9.148: SearchService() construction now timed separately
            # from search() itself -- see this module's own docstring.
            # Real evidence (Gal's log) showed the full cycle taking far
            # longer than search()'s own internal SQL timing could account
            # for; this isolates whether connection setup/schema-ensure
            # calls are the (so far, only partially ruled-out) culprit.
            construct_started = time.perf_counter()
            search_service = SearchService(db_path=self._db_path, check_wal_bloat=False)
            construct_elapsed = time.perf_counter() - construct_started
            level = logger.warning if construct_elapsed > 1.0 else logger.info
            level("SearchWorker: SearchService() construction took %.3fs", construct_elapsed)
            result = search_service.search(**self._params)
        except QueryError as exc:
            self.query_error.emit(str(exc))
            return
        except Exception as exc:
            logger.exception("SearchWorker: background search failed")
            self.error.emit(str(exc))
            return
        finally:
            if search_service is not None:
                search_service.close()
        # v4.9.148: recorded right before emit() so explorer_view.py's
        # _on_ok() (running on the MAIN thread, whenever Qt actually
        # delivers this queued signal) can compute how long delivery
        # itself took -- see this module's own docstring.
        self.emitted_at = time.perf_counter()
        self.finished_ok.emit(result)
