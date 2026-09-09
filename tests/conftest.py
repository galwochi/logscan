"""Shared pytest fixtures for the whole tests/ suite.

US-14 (2026-08-12) gave MainWindow a real, persistent SQLite-backed
search index (`SearchService`, defaulting to a dotfile under the user's
home directory -- see search_service.default_db_path()). Tests must never
read/write that real file: besides being a strange side effect of running
a test suite, an on-disk default would also leak ingested records between
tests that happen to run in the same session (a file-backed SQLite
database outlives any one test; ":memory:" does not).

This autouse fixture redirects every test's `MainWindow()` (and anything
else that ends up calling `search_service.default_db_path()`) to an
isolated in-memory database, so the ~80 existing `MainWindow()` /
`AddLogsView(store)` call sites across the suite didn't all need to be
touched to pass db_path explicitly.
"""

import pytest


@pytest.fixture(autouse=True)
def _isolated_logscan_db(monkeypatch):
    monkeypatch.setattr("logscan_desktop_app.search_service.default_db_path", lambda: ":memory:")


@pytest.fixture(autouse=True)
def _isolated_logscan_settings(monkeypatch, tmp_path):
    """US-90 (2026-09-04): same reasoning as `_isolated_logscan_db` above,
    for the new persisted dark-mode preference (app_settings.py). Unlike
    the database, a JSON settings file has no ":memory:"-equivalent
    in-process-only mode -- it always needs a real path to read/write --
    so this redirects it to a fresh, isolated file under pytest's own
    per-test `tmp_path` instead, which is just as effective at preventing
    one test's dark-mode toggle from leaking into another's, or any test
    from ever touching Gal's real ~/.logscan/settings.json."""
    settings_path = tmp_path / "settings.json"
    monkeypatch.setattr("logscan_desktop_app.app_settings.default_settings_path", lambda: str(settings_path))


@pytest.fixture(autouse=True)
def _isolated_logscan_disk_free(monkeypatch):
    """2026-09-08: `LogStore`'s new opportunistic retention check (added
    for the "13 gb disk space, both" fix -- see store.py's
    `_maybe_enforce_retention_opportunistically()`) reads REAL free disk
    space via `shutil.disk_usage()` by default (`LogStore.
    _real_disk_free_bytes`). That's correct for production, but it means
    every test's `insert_many()` calls were silently at the mercy of
    however much free space happens to be on whatever machine/CI runner
    actually executes the suite: below `_RETENTION_CHECK_MARGIN_BYTES`
    (10GB), the very FIRST checkpoint of ANY test's bulk insert would
    trigger a REAL `enforce_retention()` call -- and because most tests'
    fixtures use a fixed, long-past synthetic `ingested_at` (e.g. the
    1_700_000_000.0-based records all over this suite), that call's
    age-based deletion would silently delete rows mid-test purely because
    the test RUNNER's disk happened to be tight that day, not because of
    anything the test itself was doing.

    Caught in review: test_query_planner_stats.py::
    test_add_records_analyze_counter_resets_after_firing (which inserts
    3,000,000 synthetic records, twice, all with `ingested_at` fixed in
    the past) ran more than 2x slower after the retention wiring landed,
    in a sandbox whose real free disk sits right at that 10GB margin
    (repeated real DELETE + incremental_vacuum + commit cycles, not just
    the cheap "are we fine?" stat check the design intends for the common
    case).

    This defaults every `LogStore` that doesn't explicitly override
    `disk_free_bytes_fn` (the constructor param every disk-pressure test
    in test_disk_full_handling.py and test_retention_wiring.py already
    uses to opt back IN to this behavior on purpose) to report abundant
    free space, so ordinary tests are deterministic and isolated from the
    real test-runner's disk state -- same reasoning as
    _isolated_logscan_db/_isolated_logscan_settings above, just for a
    filesystem-state leak instead of a file-path one."""
    from logscan_desktop_app._vendored_storage.store import LogStore

    monkeypatch.setattr(LogStore, "_real_disk_free_bytes", lambda self: 100 * 1024 ** 3)
