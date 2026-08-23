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
