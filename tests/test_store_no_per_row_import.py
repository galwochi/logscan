"""Regression tests for the 2026-08-25 fix to LogStore._insert_row()'s
per-record `import time` (US-40 part 6).

Root cause: `import time` sat inside _insert_row()'s function body instead
of at module level, meaning it ran once per call -- and insert_many()
calls _insert_row() once per record with no batching (see
test_store_batched_insert.py for the batching story, which is about
commits, not this). A live py-spy dump Gal captured on his machine
(2026-08-25, 3-4 concurrent imports running) caught a worker thread
`active+gil` stuck inside CPython's own import loader, called directly
from that line, while other ingest worker threads sat `idle` inside their
own concurrent _insert_row() calls -- genuine cross-thread contention on
the import system's per-module lock, repeated on every single row.

These tests prove two independent things: (1) the local import is
actually gone from the function body (a simple, definitive source check),
and (2) the fix doesn't change insert_many()'s behavior at all --
`stored_at` still defaults to a real wall-clock time.time() value per
record when the caller doesn't supply one.

Run with: python -m pytest tests/test_store_no_per_row_import.py -v
"""

from __future__ import annotations

import ast
import builtins
import inspect
import textwrap
import time

import pytest

from logscan_desktop_app._vendored_storage import store as store_module
from logscan_desktop_app._vendored_storage.store import LogStore


class _FakeRecord:
    """Duck-typed stand-in for NormalizedLogRecord -- same shape as
    test_store_batched_insert.py's, see that file for why this is enough
    to exercise _insert_row()/insert_many() without a real ingest run."""

    def __init__(self, i: int):
        self.id = f"rec-{i}"
        self.timestamp = None
        self.severity = "INFO"
        self.source = "debug.log"
        self.logger = "app"
        self.message = f"message number {i}"
        self.stack_trace = None
        self.tags = []
        self.raw_line = f"line {i}"
        self.format = "generic"
        self.redacted_fields = []
        self.file_offset = i * 10
        self.line_number = i
        self.ingested_at = time.time()


@pytest.fixture
def file_backed_store(tmp_path):
    """Real on-disk database, matching test_store_batched_insert.py's own
    fixture -- not load-bearing for this particular bug (unlike the
    commit-batching one), but keeping it consistent with the rest of this
    test module's neighbors."""
    db_path = tmp_path / "regression.db"
    store = LogStore(str(db_path))
    yield store
    store.close()


def test_time_is_imported_at_module_level_not_inside_insert_row():
    """Definitive, can't-be-flaky check: `time` must appear in store.py's
    own module-level namespace (i.e. a top-of-file import), and
    _insert_row()'s function BODY (not its docstring, which now discusses
    the fix in prose and legitimately contains the words "import time")
    must contain no actual `import` statement AST node."""
    assert hasattr(store_module, "time"), (
        "store.py has no module-level `time` -- the fix moved `import time` "
        "to the top of the file; if this fails, that import was removed "
        "instead of relocated."
    )

    source = inspect.getsource(LogStore._insert_row)
    tree = ast.parse(textwrap.dedent(source))
    import_nodes = [
        node for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))
    ]
    assert import_nodes == [], (
        f"_insert_row() still contains {len(import_nodes)} real import statement(s) "
        "in its body -- this is the exact per-record import-machinery call the "
        "2026-08-25 py-spy dump caught contending across concurrent ingest worker "
        "threads. (This check parses the AST, not the docstring text, so mentioning "
        "'import time' in prose while explaining the fix is fine.)"
    )


def test_insert_many_does_not_reimport_time_per_record(monkeypatch):
    """Behavioral version of the check above: patch builtins.__import__ to
    count calls requesting the 'time' module, run a real insert_many()
    batch, and confirm it's not called once per record. (Python's import
    system caches modules in sys.modules regardless, so this isn't about
    correctness -- it's about proving the redundant per-row call is
    actually gone, not just that the literal source line moved somewhere
    that still gets hit once per row some other way.)"""
    real_import = builtins.__import__
    time_import_calls = []

    def _counting_import(name, *args, **kwargs):
        if name == "time":
            time_import_calls.append(name)
        return real_import(name, *args, **kwargs)

    db_path_holder = {}

    def _make_store(tmp_path):
        db_path = tmp_path / "regression.db"
        db_path_holder["path"] = db_path
        return LogStore(str(db_path))

    # Build the store BEFORE patching __import__ -- LogStore.__init__ itself
    # does real imports (sqlite3, schema, etc.) that have nothing to do with
    # this bug and would only add noise to the count.
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        store = _make_store(Path(tmp))
        try:
            monkeypatch.setattr(builtins, "__import__", _counting_import)
            records = [_FakeRecord(i) for i in range(2_000)]
            inserted = store.insert_many(records)
        finally:
            monkeypatch.setattr(builtins, "__import__", real_import)
            store.close()

    assert inserted == 2_000
    assert len(time_import_calls) == 0, (
        f"builtins.__import__ was asked for 'time' {len(time_import_calls)} times "
        "while inserting 2,000 records -- expected 0 (module-level import, "
        "resolved once at import time, never re-triggered per row). Any "
        "count > 0 here is the regression this fix removed."
    )


def test_stored_at_still_defaults_to_real_wall_clock_time(file_backed_store):
    """Pure behavioral-equivalence check: moving `import time` to module
    level must not change what _insert_row() actually stores when the
    caller doesn't supply `stored_at` -- it should still be a real
    time.time() value, same as before the fix."""
    before = time.time()
    record = _FakeRecord(1)
    inserted = file_backed_store.insert(record)  # stored_at=None -> defaults internally
    after = time.time()

    assert inserted is True
    row = file_backed_store.connection.execute(
        "SELECT stored_at FROM log_records WHERE id = ?", (record.id,)
    ).fetchone()
    assert row is not None
    stored_at = row[0]
    assert before <= stored_at <= after, (
        f"stored_at={stored_at!r} is not within the [{before}, {after}] window "
        "the insert happened in -- the module-level time import may not be "
        "wired up correctly."
    )
