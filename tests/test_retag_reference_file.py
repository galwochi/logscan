"""Tests for US-40's (2026-08-19) new LogStore.retag_source_as_reference_file()
and SearchService.retag_source_as_reference_file() -- the streaming-ingest
counterpart to US-25's inline reference_file tagging (see
ingest_pipeline.py's own IngestResult docstring for why streaming mode
needs a separate, after-the-fact tagging step rather than tagging records
directly before they're returned).

Run with: python -m pytest tests/test_retag_reference_file.py -v
"""

import time

from logscan_desktop_app._vendored_storage.store import LogStore
from logscan_desktop_app.search_service import SearchService


class _FakeRecord:
    """Same duck-typed stand-in test_store_batched_insert.py already uses
    -- LogStore.insert()/insert_many() only read these 14 attributes."""

    def __init__(self, i: int, source: str, tags=None):
        self.id = f"rec-{source}-{i}"
        self.timestamp = None
        self.severity = "INFO"
        self.source = source
        self.logger = "app"
        self.message = f"message number {i}"
        self.stack_trace = None
        self.tags = list(tags or [])
        self.raw_line = f"line {i}"
        self.format = "unrecognized"
        self.redacted_fields = []
        self.file_offset = i * 10
        self.line_number = i
        self.ingested_at = time.time()


def _tags_of(store: LogStore, record_id: str):
    row = store.get_by_id(record_id)
    return row["tags"]


def test_retag_adds_the_tag_to_every_row_for_that_source(tmp_path):
    store = LogStore(str(tmp_path / "t.db"))
    records = [_FakeRecord(i, "labels.txt") for i in range(5)]
    store.insert_many(records)

    updated = store.retag_source_as_reference_file("labels.txt")

    assert updated == 5
    for r in records:
        assert "reference_file" in _tags_of(store, r.id)


def test_retag_only_touches_the_named_source_not_others(tmp_path):
    store = LogStore(str(tmp_path / "t.db"))
    a = [_FakeRecord(i, "a.log") for i in range(3)]
    b = [_FakeRecord(i, "b.log") for i in range(3)]
    store.insert_many(a + b)

    store.retag_source_as_reference_file("a.log")

    for r in a:
        assert "reference_file" in _tags_of(store, r.id)
    for r in b:
        assert "reference_file" not in _tags_of(store, r.id)


def test_retag_preserves_existing_tags_rather_than_overwriting_them(tmp_path):
    store = LogStore(str(tmp_path / "t.db"))
    record = _FakeRecord(1, "labels.txt", tags=["multiline"])
    store.insert_many([record])

    store.retag_source_as_reference_file("labels.txt")

    tags = _tags_of(store, record.id)
    assert set(tags) == {"multiline", "reference_file"}


def test_retag_is_idempotent_does_not_double_tag_on_a_second_call(tmp_path):
    store = LogStore(str(tmp_path / "t.db"))
    record = _FakeRecord(1, "labels.txt")
    store.insert_many([record])

    store.retag_source_as_reference_file("labels.txt")
    second_call_updated = store.retag_source_as_reference_file("labels.txt")

    assert second_call_updated == 0, "a row that already has the tag must not be counted/touched again"
    tags = _tags_of(store, record.id)
    assert tags.count("reference_file") == 1


def test_retag_against_an_unknown_source_updates_nothing_and_does_not_raise(tmp_path):
    store = LogStore(str(tmp_path / "t.db"))
    store.insert_many([_FakeRecord(1, "a.log")])

    updated = store.retag_source_as_reference_file("nonexistent-source")

    assert updated == 0


def test_search_service_wrapper_delegates_to_the_store(tmp_path):
    search_service = SearchService(db_path=str(tmp_path / "t.db"))
    search_service.store.insert_many([_FakeRecord(i, "labels.txt") for i in range(2)])

    updated = search_service.retag_source_as_reference_file("labels.txt")

    assert updated == 2
    results = search_service.store.search(source="labels.txt", limit=10)
    assert all("reference_file" in r["tags"] for r in results)
