"""Tests for SearchService (US-14: "Implement log search / filter /
timeline view") -- the persistence + filter-composition layer wiring
US-07's Storage & Index and US-08's Query Language into the desktop app.

Pure Python/pytest, no qtbot -- SearchService deliberately has zero Qt
imports (see its module docstring) so this layer is testable without a
QApplication, the same reasoning test_ingest_pipeline.py already applies
to ingest_file().

Run with: python -m pytest tests/ -v
"""

import logging
import time

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file
from logscan_desktop_app.search_service import QueryError, SearchService, compute_histogram


class _FakeRecord:
    """Duck-typed stand-in for NormalizedLogRecord -- same shape as
    test_store_batched_insert.py's own _FakeRecord (LogStore.insert()
    only reads these 14 attributes), reused here so the WAL-checkpoint
    tests below can generate tens of thousands of records without a real
    (slow) ingest_file() run for each one."""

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

_SAMPLE_LOG = """\
2026-08-11 09:14:00,000 INFO - starting up
2026-08-11 09:14:01,000 INFO - connected to db
2026-08-11 09:14:02,000 ERROR - java.lang.Exception: timeout calling gateway
\tat com.example.Foo.bar(Foo.java:10)
\tat com.example.Foo.baz(Foo.java:20)
2026-08-11 09:14:03,000 WARN - retrying request
2026-08-11 09:14:04,000 INFO - request served
"""

_OTHER_LOG = """\
2026-08-11 10:00:00,000 ERROR - java.lang.Exception: auth failure
2026-08-11 10:00:01,000 INFO - retry scheduled
"""

_UNRECOGNIZED_LOG = """\
2026-08-11 09:14:02,884 ERROR - java.lang.Exception: timeout calling gateway
this line matches no known log format at all
"""


@pytest.fixture
def populated_service(tmp_path):
    """One SearchService with two ingested files' worth of real records --
    shared setup for most tests below."""
    service = SearchService(db_path=":memory:")
    path_a = tmp_path / "sample.log"
    path_a.write_text(_SAMPLE_LOG, encoding="utf-8")
    path_b = tmp_path / "other.log"
    path_b.write_text(_OTHER_LOG, encoding="utf-8")

    service.add_records(ingest_file(str(path_a)).records)
    service.add_records(ingest_file(str(path_b)).records)
    return service, str(path_a), str(path_b)


# ==== writes / persistence ====

def test_add_records_persists_and_counts_correctly(populated_service):
    service, path_a, path_b = populated_service
    assert service.count() == 7  # 5 from sample.log + 2 from other.log
    assert service.has_any_records()


def test_add_records_is_a_dedup_safe_noop_on_replay(tmp_path):
    """NOTE: this reuses the SAME `records` list object for both calls,
    which only proves LogStore's INSERT OR IGNORE mechanics work when the
    ids are already identical -- it does NOT prove a second, independent
    ingest_file() call produces matching ids (that's a real, separate
    question -- see test_add_records_dedupes_across_two_independent_ingest_file_calls
    below, added 2026-08-12 after this test alone let a real bug ship:
    normalizer.py was generating a fresh random id on every call, so two
    independent ingests of the same file never actually deduped despite
    this test passing)."""
    service = SearchService(db_path=":memory:")
    path = tmp_path / "sample.log"
    path.write_text(_SAMPLE_LOG, encoding="utf-8")
    records = ingest_file(str(path)).records

    first = service.add_records(records)
    second = service.add_records(records)  # same objects, same ids by construction
    assert first == 5
    assert second == 0
    assert service.count() == 5


def test_add_records_dedupes_across_two_independent_ingest_file_calls(tmp_path):
    """The actual real-world scenario (2026-08-12, AC per Gal: Log
    Explorer's "matching records" count kept climbing across retries --
    155,017, then 390,172, for what should have been ONE file): a user
    drops the same file into Add Logs twice (e.g. because the app looked
    stuck the first time and they reasonably tried again). That's TWO
    separate ingest_file() calls, each producing its own fresh list of
    NormalizedLogRecord objects -- unlike the test above, this is the
    scenario that actually broke when normalizer.py's ids were random."""
    service = SearchService(db_path=":memory:")
    path = tmp_path / "sample.log"
    path.write_text(_SAMPLE_LOG, encoding="utf-8")

    first = service.add_records(ingest_file(str(path)).records)  # first "drop"
    second = service.add_records(ingest_file(str(path)).records)  # user tries again
    third = service.add_records(ingest_file(str(path)).records)  # and again

    assert first == 5
    assert second == 0, "re-ingesting the same file must not add a second copy of every record"
    assert third == 0
    assert service.count() == 5, "the database must not grow across repeated ingests of the same file"


def test_records_persist_across_separate_service_instances_sharing_a_file(tmp_path):
    """The actual "persists across app restarts" AC -- two independent
    SearchService instances (standing in for two separate app launches)
    pointed at the same on-disk file see the same data."""
    db_path = str(tmp_path / "logscan.db")
    path = tmp_path / "sample.log"
    path.write_text(_SAMPLE_LOG, encoding="utf-8")

    first_launch = SearchService(db_path=db_path)
    first_launch.add_records(ingest_file(str(path)).records)
    first_launch.close()

    second_launch = SearchService(db_path=db_path)
    assert second_launch.count() == 5
    assert second_launch.has_any_records()
    second_launch.close()


def test_empty_service_has_no_records(tmp_path):
    service = SearchService(db_path=":memory:")
    assert not service.has_any_records()
    assert service.count() == 0
    assert service.time_bounds() is None


# ==== search(): filter composition ====

def test_search_with_no_filters_returns_everything_most_recent_first(populated_service):
    service, _a, _b = populated_service
    result = service.search()
    assert len(result.records) == 7
    assert not result.truncated
    # other.log was ingested second -- its records were the most recently
    # written, so they sort first with no filters applied.
    assert result.records[0]["message"] == "retry scheduled"


def test_search_by_severity_matches_only_that_severity(populated_service):
    service, _a, _b = populated_service
    result = service.search(severities=["ERROR"])
    assert len(result.records) == 2
    assert all(r["severity"] == "ERROR" for r in result.records)


def test_search_by_severity_ORs_multiple_values(populated_service):
    service, _a, _b = populated_service
    result = service.search(severities=["ERROR", "WARN"])
    assert len(result.records) == 3
    assert {r["severity"] for r in result.records} == {"ERROR", "WARN"}


def test_search_by_source_matches_only_that_file(populated_service):
    service, path_a, path_b = populated_service
    result = service.search(sources=[path_b])
    assert len(result.records) == 2
    assert all(r["source"] == path_b for r in result.records)


def test_search_free_text_query_matches_message_content(populated_service):
    service, _a, _b = populated_service
    result = service.search(query_text="timeout")
    assert len(result.records) == 1
    assert "timeout" in result.records[0]["message"]


def test_search_query_language_field_filters_work(populated_service):
    service, path_a, _b = populated_service
    result = service.search(query_text=f'severity:ERROR AND source:"{path_a}"')
    assert len(result.records) == 1
    assert result.records[0]["source"] == path_a


def test_search_combines_checkbox_filters_and_free_text_query(populated_service):
    service, path_a, _b = populated_service
    # UI state: only ERROR checked, plus a free-text query -- both apply
    # (AND), matching how the Explorer filter panel composes them.
    result = service.search(severities=["ERROR"], query_text="auth")
    assert len(result.records) == 1
    assert result.records[0]["message"] == "java.lang.Exception: auth failure"


def test_search_invalid_query_raises_query_error_not_empty_results(populated_service):
    service, _a, _b = populated_service
    with pytest.raises(QueryError):
        service.search(query_text="severity:ERROR AND")


# ==== US-23: IN-list shorthand + unsupported-operator errors, exercised
# end-to-end through SearchService (real gap found while checking the
# existing US-08 query language -- see claude/us-23-query-operators-notes.md.
# The lexer/parser/compiler changes are unit-tested directly in the
# standalone logscan_query package's own suite; these confirm the same
# behavior survives being vendored into the desktop app and wired through
# SearchService.search()'s query_text path, unmodified.) ====

def test_search_in_list_shorthand_matches_the_same_records_as_the_equivalent_or(populated_service):
    service, _a, _b = populated_service
    via_or = service.search(query_text="severity:ERROR OR severity:WARN")
    via_in = service.search(query_text="severity:(ERROR,WARN)")
    assert {r["id"] for r in via_in.records} == {r["id"] for r in via_or.records}
    assert len(via_in.records) == 3


def test_search_in_list_combines_with_and(populated_service):
    service, path_a, _b = populated_service
    result = service.search(query_text=f'severity:(ERROR,WARN) AND source:"{path_a}"')
    assert len(result.records) == 2
    assert all(r["source"] == path_a for r in result.records)


def test_search_operator_like_symbol_raises_a_clear_error_not_a_silent_zero_matches(populated_service):
    """The exact real-world scenario that motivated US-23 AC2: Gal's own
    logscan.log showed `error + warn` returning 0/0 matches twice, with no
    indication why -- `+` was silently treated as a required literal
    character. Now it raises a clear, actionable QueryError instead."""
    service, _a, _b = populated_service
    with pytest.raises(QueryError) as exc_info:
        service.search(query_text="error + warn")
    message = str(exc_info.value).lower()
    assert "isn't a supported operator" in message
    assert "and" in message and "or" in message


def test_search_time_range_filters_by_since_and_until(populated_service):
    service, _a, _b = populated_service
    result = service.search(since="2026-08-11T09:14:02", until="2026-08-11T09:14:03")
    messages = {r["message"] for r in result.records}
    assert messages == {"java.lang.Exception: timeout calling gateway", "retrying request"}


def test_search_by_tag_filters_client_side(tmp_path):
    service = SearchService(db_path=":memory:")
    path = tmp_path / "unrec.log"
    path.write_text(_UNRECOGNIZED_LOG, encoding="utf-8")
    service.add_records(ingest_file(str(path)).records)

    result = service.search(tags=["timestamp_fallback"])
    assert len(result.records) == 1
    assert "timestamp_fallback" in result.records[0]["tags"]


# ==== "blank_line" default-hide (2026-08-21, per Gal, "blank message
# line" investigation follow-up: a genuinely blank source line still
# becomes a real record (never silently dropped), but is hidden from
# Explorer's default view since it's pure noise -- see search_service.py's
# _HIDDEN_BY_DEFAULT_TAGS and normalizer.py's own "blank_line" tag
# comment for the full writeup) ====

_BLANK_LINE_SHAPED_LOG = (
    "The following VM instances have injected anomalies as observed in "
    "openstack_abnormal.log.\n"
    "\n"  # a genuinely blank line -- gets tagged "blank_line"
    "544fd51c-4edc-4780-baae-ba1d80a0acfc\n"
)


def test_search_hides_blank_line_tagged_rows_by_default(tmp_path):
    service = SearchService(db_path=":memory:")
    path = tmp_path / "anomaly_labels.txt"
    path.write_text(_BLANK_LINE_SHAPED_LOG, encoding="utf-8")
    service.add_records(ingest_file(str(path)).records)

    result = service.search()  # no filters at all -- the default view

    assert service.count() == 3, "the blank line is still a real, stored record"
    messages = [r["message"] for r in result.records]
    assert "" not in messages, "a blank-line row must not appear in the default view"
    assert len(result.records) == 2  # the header sentence + the one UUID


def test_search_still_shows_blank_line_rows_when_that_tag_is_explicitly_selected(tmp_path):
    service = SearchService(db_path=":memory:")
    path = tmp_path / "anomaly_labels.txt"
    path.write_text(_BLANK_LINE_SHAPED_LOG, encoding="utf-8")
    service.add_records(ingest_file(str(path)).records)

    result = service.search(tags=["blank_line"])

    assert len(result.records) == 1
    assert result.records[0]["message"] == ""
    assert "blank_line" in result.records[0]["tags"]


# ==== "no_native_severity" default-hide (2026-08-21, US-48, per Gal's real
# Mac.log upload + "Is there any technical way to solve it?" re: 342,000+
# UNKNOWN-severity rows -- Gal explicitly chose "declutter only". Real
# excerpt from that file; see test_macos_syslog_format.py for the format-
# recognition tests themselves) ====

_MACOS_SYSLOG_SHAPED_LOG = (
    "Jul  1 09:00:55 calvisitor-10-105-160-95 kernel[0]: AirPort: Link Down on awdl0. Reason 1 (Unspecified).\n"
    "Jul  1 09:01:00 authorMacBook-Pro kernel[0]: AppleCamIn::handleWakeEvent_gated\n"
    "Jul  1 09:01:00 --- last message repeated 1 time ---\n"
)


def test_search_hides_no_native_severity_tagged_rows_by_default(tmp_path):
    service = SearchService(db_path=":memory:")
    path = tmp_path / "Mac.log"
    path.write_text(_MACOS_SYSLOG_SHAPED_LOG, encoding="utf-8")
    service.add_records(ingest_file(str(path)).records)

    result = service.search()  # no filters at all -- the default view

    assert service.count() == 3, "every macos_syslog_* line is still a real, stored record"
    assert len(result.records) == 0, "all 3 real rows here are macos_syslog_text/repeat_marker -- none should show by default"


def test_search_still_shows_no_native_severity_rows_when_that_tag_is_explicitly_selected(tmp_path):
    service = SearchService(db_path=":memory:")
    path = tmp_path / "Mac.log"
    path.write_text(_MACOS_SYSLOG_SHAPED_LOG, encoding="utf-8")
    service.add_records(ingest_file(str(path)).records)

    result = service.search(tags=["no_native_severity"])

    assert len(result.records) == 3
    assert all("no_native_severity" in r["tags"] for r in result.records)
    assert all(r["severity"] == "UNKNOWN" for r in result.records)


# ==== real bug, 2026-08-23, per Gal's real logscan.log + screenshot: a
# free-text query that explicitly targets the hidden category itself
# (`severity:N/A OR severity:unknown`) against a database containing
# Mac.log-shaped rows showed "Showing 0 of at least 191,862 matching
# records -- narrow your filters or query to see more precisely." --
# every one of the 191,862 real matches carried "no_native_severity"
# (that's exactly what the tag means), so the default-hide filter above
# silently stripped the ENTIRE fetched page while total_matches stayed
# at the true, unadjusted total. "Narrow your filters" was actively
# wrong advice -- the records exist, they were just hidden. Fixed by
# having _search() report how many of the just-fetched page's rows got
# stripped (`hidden_by_default_count`), so a real zero can be told apart
# from a fully-hidden page. See search_service.py's SearchResult and
# explorer_view.py's _show_results() for the full writeup. ====


def test_search_reports_hidden_by_default_count_when_a_query_targets_the_hidden_category(tmp_path):
    service = SearchService(db_path=":memory:")
    path = tmp_path / "Mac.log"
    path.write_text(_MACOS_SYSLOG_SHAPED_LOG, encoding="utf-8")
    service.add_records(ingest_file(str(path)).records)

    # This is the exact query text from Gal's real report -- no tag
    # selected (the default Explorer view), same as before this fix.
    result = service.search(query_text="severity:N/A OR severity:unknown")

    assert result.total_matches == 3, "the real total is still honestly reported, unadjusted"
    assert len(result.records) == 0, "every matching row here is no_native_severity-tagged, so still hidden by default"
    assert result.hidden_by_default_count == 3, "now explicitly reported, instead of silently indistinguishable from a real zero"


def test_search_hidden_by_default_count_is_zero_for_an_ordinary_query(tmp_path):
    service = SearchService(db_path=":memory:")
    lines = "".join(f"2026-08-11 09:{i % 60:02d}:00,000 INFO - request {i} handled\n" for i in range(5))
    path = tmp_path / "ordinary.log"
    path.write_text(lines, encoding="utf-8")
    service.add_records(ingest_file(str(path)).records)

    result = service.search(query_text="severity:INFO")

    assert len(result.records) == 5
    assert result.hidden_by_default_count == 0, "no hidden-tagged rows were ever in the fetched page, so nothing should be reported as stripped"


def test_search_hidden_by_default_count_is_zero_when_a_tag_is_explicitly_selected(tmp_path):
    service = SearchService(db_path=":memory:")
    path = tmp_path / "Mac.log"
    path.write_text(_MACOS_SYSLOG_SHAPED_LOG, encoding="utf-8")
    service.add_records(ingest_file(str(path)).records)

    result = service.search(query_text="severity:N/A OR severity:unknown", tags=["no_native_severity"])

    assert len(result.records) == 3, "explicitly selecting the tag reveals the rows, exactly like before this fix"
    assert result.hidden_by_default_count == 0, "the `if tags:` branch never runs the default-hide filter at all"


# ==== US-55, 2026-08-23: multiple Tag checkboxes checked at once must be a
# real OR filter, not silently fall back to "no filter" -- real bug per
# Gal, reported via a screenshot + logscan.log showing that checking all 7
# Tag checkboxes still displayed the "hidden by default -- check that tag"
# message. Root cause was in explorer_view.py (`tag = checked_tags[0] if
# len(checked_tags) == 1 else None`), not here -- but these tests lock in
# the corrected SearchService.search()/`_search()` contract the UI fix now
# depends on: `tags` (plural) is a real multi-value OR, and unlike
# severities/sources, "every tag checked" must NOT collapse to "no
# filter", since a record can carry zero tags. ====

def test_search_by_multiple_tags_is_a_real_or_not_a_silent_no_filter(tmp_path):
    """This is the exact shape of Gal's bug, reproduced directly against
    SearchService: two DIFFERENT single-tag records, searched with BOTH
    tags checked at once. Before the fix, explorer_view.py would have
    collapsed this to tags=None (unfiltered) well before search() was
    ever called -- this test instead locks in search()'s own contract,
    so a future regression here fails immediately without needing a full
    Qt/qtbot round-trip.

    Uses a Mac.log-shaped line (tagged "no_native_severity") and a
    recognized-format log with a genuine blank line in it (tagged
    "blank_line") -- two independently-tagged rows, plus two ordinary,
    completely untagged rows that must NOT show up in an OR of the two
    checked tags."""
    service = SearchService(db_path=":memory:")
    mac_path = tmp_path / "Mac.log"
    mac_path.write_text(
        "Jul  1 09:00:55 calvisitor-10-105-160-95 kernel[0]: AirPort: Link Down on awdl0. Reason 1 (Unspecified).\n",
        encoding="utf-8",
    )
    service.add_records(ingest_file(str(mac_path)).records)
    blank_path = tmp_path / "sample_with_blank.log"
    blank_path.write_text(
        "2026-08-11 09:14:00,000 INFO - starting up\n\n2026-08-11 09:14:02,000 INFO - after blank\n",
        encoding="utf-8",
    )
    service.add_records(ingest_file(str(blank_path)).records)

    result = service.search(tags=["no_native_severity", "blank_line"])

    messages = {r["message"] for r in result.records}
    assert "AirPort: Link Down on awdl0. Reason 1 (Unspecified)." in messages, "the no_native_severity row must match (OR, not AND)"
    assert "" in messages, "the blank_line row must match (OR, not AND)"
    assert "starting up" not in messages, "an ordinary, untagged row must not match either checked tag"
    assert "after blank" not in messages, "an ordinary, untagged row must not match either checked tag"
    assert len(result.records) == 2, "only rows carrying at least one of the two checked tags should match"


def test_search_with_every_known_tag_checked_still_filters_not_matches_everything(tmp_path):
    """The core of US-55's design fix: unlike severities/sources, checking
    EVERY tag box must NOT collapse to "no filter" -- a plain, untagged
    record must still be excluded, because "all tags checked" means "show
    tagged records" not "show everything"."""
    from logscan_desktop_app.search_service import KNOWN_TAGS

    service = SearchService(db_path=":memory:")
    ordinary_path = tmp_path / "ordinary.log"
    # Plain, single-line INFO records -- no stack trace, no blank lines, no
    # unrecognized-format lines, so none of these should carry ANY tag.
    ordinary_path.write_text(
        "2026-08-11 09:14:00,000 INFO - starting up\n"
        "2026-08-11 09:14:01,000 INFO - connected to db\n",
        encoding="utf-8",
    )
    service.add_records(ingest_file(str(ordinary_path)).records)
    unrec_path = tmp_path / "unrec.log"
    unrec_path.write_text(_UNRECOGNIZED_LOG, encoding="utf-8")  # carries "timestamp_fallback"
    service.add_records(ingest_file(str(unrec_path)).records)

    result = service.search(tags=list(KNOWN_TAGS))

    assert len(result.records) >= 1
    assert all(set(r["tags"]) & set(KNOWN_TAGS) for r in result.records), "every returned row must carry at least one known tag"
    assert not any(r["message"] == "starting up" for r in result.records), "an ordinary, untagged row must NOT appear even with every tag box checked"


def test_search_result_is_capped_and_reports_true_total(tmp_path):
    service = SearchService(db_path=":memory:")
    lines = "".join(f"2026-08-11 09:{i % 60:02d}:00,000 INFO - request {i} handled\n" for i in range(50))
    path = tmp_path / "many.log"
    path.write_text(lines, encoding="utf-8")
    service.add_records(ingest_file(str(path)).records)

    result = service.search(limit=10)
    assert len(result.records) == 10
    assert result.truncated
    assert result.total_matches == 50


def test_truncated_search_runs_only_one_sql_query_not_two(tmp_path):
    # 2026-08-13 (AC per Gal: "not responding again" -- a real logscan.log
    # this time showed a single free-text search against a ~1.8-million-
    # record database taking 16.7s for the SQL alone, 29.4s for the full
    # render cycle). Root cause: whenever a search's true result set was
    # bigger than the page size (the common case for a broad query), the
    # old code ran the ENTIRE WHERE clause -- including any FTS5 MATCH,
    # the expensive part at real scale -- a SECOND time as a separate
    # `SELECT COUNT(*)` just to learn the true total. Fixed via
    # `COUNT(*) OVER()` computing the total in the SAME query as the
    # LIMIT'd SELECT. This test counts actual `connection.execute()` calls
    # made by search() itself to prove there's only one now, rather than
    # trusting the SQL source doesn't regress back to two queries later.
    service = SearchService(db_path=":memory:")
    lines = "".join(f"2026-08-11 09:{i % 60:02d}:00,000 ERROR - failure {i} in gateway\n" for i in range(50))
    path = tmp_path / "many.log"
    path.write_text(lines, encoding="utf-8")
    service.add_records(ingest_file(str(path)).records)

    # sqlite3.Connection.execute is a built-in/read-only attribute --
    # can't be monkeypatched directly (AttributeError) -- so this counts
    # statements the real way, via SQLite's own trace callback, which
    # fires once per statement actually executed against the connection --
    # including ones SQLite's FTS5 module issues internally (walking the
    # index's own segment b-trees) to resolve a single MATCH query;
    # those are prefixed with "--" by the trace callback, so filtering
    # them out leaves only the statement(s) THIS code actually issued via
    # connection.execute(), which is what the "one query, not two" fix is
    # actually about.
    statements = []
    service.store.connection.set_trace_callback(statements.append)
    try:
        result = service.search(query_text="failure", limit=10)
    finally:
        service.store.connection.set_trace_callback(None)
    top_level = [s for s in statements if not s.strip().startswith("--")]

    assert result.truncated
    assert result.total_matches == 50
    assert len(top_level) == 1, f"expected exactly 1 top-level SQL query, got {len(top_level)}: {top_level}"


# ==== No-filter search avoids the COUNT(*) OVER() full-table scan (v4.9.7) ====
#
# 2026-08-15 (AC per Gal: "several stalls in log explorer when searching
# while logs where imported and stored" -- confirmed against his own real
# logscan.log: `search: 2000/4996986 matches in 507.604s` for an
# UNFILTERED search (severities=None sources=None tag=None since=None
# until=None query=''), against a database that had grown to ~5 million
# records. The COUNT(*) OVER() query from v4.9.3 above is fast once a
# WHERE clause narrows the row set down first -- with NO clauses at all
# (Explorer's default "show everything" view, or every filter cleared),
# the window function had to materialize and count the ENTIRE table
# before LIMIT could apply, since window functions evaluate before LIMIT
# in SQL's execution order. See _search()'s own "NO-FILTER FIX" comment
# for the full mechanism. These tests prove the no-filter branch now (a)
# never issues a window-aggregate query, and (b) still reports correct
# results, at the correct order, including the empty-database case.

def test_unfiltered_search_does_not_use_a_window_aggregate_query(tmp_path):
    service = SearchService(db_path=str(tmp_path / "no_filter.db"))
    lines = "".join(f"2026-08-11 09:{i % 60:02d}:00,000 INFO - request {i} handled\n" for i in range(50))
    path = tmp_path / "many.log"
    path.write_text(lines, encoding="utf-8")
    service.add_records(ingest_file(str(path)).records)

    statements = []
    service.store.connection.set_trace_callback(statements.append)
    try:
        result = service.search(limit=10)
    finally:
        service.store.connection.set_trace_callback(None)
    top_level = [s for s in statements if not s.strip().startswith("--")]

    assert result.truncated
    assert result.total_matches == 50
    assert not any("over(" in s.lower() for s in top_level), (
        "expected no window-aggregate (COUNT(*) OVER()) query for an "
        f"unfiltered search, got: {top_level}"
    )
    # Two cheap queries now (a plain SELECT COUNT(*) plus an index-order
    # SELECT ... ORDER BY ingested_at DESC LIMIT), replacing the single
    # query that used to scan/count the whole table via COUNT(*) OVER() --
    # both individually far cheaper than the one they replace at real
    # scale, see this test section's docstring above.
    assert len(top_level) == 2, f"expected exactly 2 top-level SQL queries, got {len(top_level)}: {top_level}"


def test_unfiltered_search_still_reports_correct_true_total_and_truncation(tmp_path):
    service = SearchService(db_path=str(tmp_path / "no_filter2.db"))
    records = [_FakeRecord(i) for i in range(500)]
    service.add_records(records)

    result = service.search(limit=25)
    assert len(result.records) == 25
    assert result.truncated
    assert result.total_matches == 500


def test_unfiltered_search_orders_most_recent_first_at_scale(tmp_path):
    service = SearchService(db_path=str(tmp_path / "no_filter3.db"))
    base = time.time()
    records = []
    for i in range(200):
        record = _FakeRecord(i)
        record.ingested_at = base + i  # strictly increasing -- record 199 is newest
        records.append(record)
    service.add_records(records)

    result = service.search(limit=5)
    assert [r["id"] for r in result.records] == ["rec-199", "rec-198", "rec-197", "rec-196", "rec-195"]


def test_unfiltered_search_with_no_records_returns_empty_not_an_error(tmp_path):
    service = SearchService(db_path=str(tmp_path / "no_filter4.db"))
    result = service.search()
    assert result.records == []
    assert result.total_matches == 0
    assert not result.truncated


# ==== WAL checkpoint after a large insert (v4.9.3) ====
#
# 2026-08-13 (AC per Gal: "not responding again" -- the same real
# logscan.log that justified the COUNT(*) OVER() fix above also showed a
# search matching only 84 rows, nowhere near MAX_RESULTS/never truncated
# (so even the old double-query code only ran ONE query for it), still
# taking 21.033s -- logged right after a single file finished storing
# 1,033,150 records in 396.6s. journal_mode=WAL means a transaction that
# large can leave a huge, uncheckpointed .wal file sitting next to the
# real database, and EVERY subsequent read has to reconcile against it.
# add_records() now runs `PRAGMA wal_checkpoint(TRUNCATE)` after any
# insert of _WAL_CHECKPOINT_THRESHOLD+ records to fold that back into the
# main file (see add_records()'s own comment). Real on-disk databases (not
# :memory:) throughout -- WAL mode has no meaning for an in-memory
# database, so a checkpoint test against one would prove nothing.

def test_large_insert_triggers_a_wal_checkpoint(tmp_path):
    service = SearchService(db_path=str(tmp_path / "big.db"))
    records = [_FakeRecord(i) for i in range(60_000)]  # over _WAL_CHECKPOINT_THRESHOLD (50,000)

    statements = []
    service.store.connection.set_trace_callback(statements.append)
    try:
        inserted = service.add_records(records)
    finally:
        service.store.connection.set_trace_callback(None)

    assert inserted == 60_000
    assert any("wal_checkpoint" in s.lower() for s in statements), (
        "expected a PRAGMA wal_checkpoint after inserting 60,000 records "
        f"(over the 50,000-record threshold), got: {statements}"
    )


def test_small_insert_does_not_trigger_a_wal_checkpoint(tmp_path):
    service = SearchService(db_path=str(tmp_path / "small.db"))
    records = [_FakeRecord(i) for i in range(100)]  # well under the threshold

    statements = []
    service.store.connection.set_trace_callback(statements.append)
    try:
        service.add_records(records)
    finally:
        service.store.connection.set_trace_callback(None)

    assert not any("wal_checkpoint" in s.lower() for s in statements), (
        "a small (100-record) insert should never pay for a WAL checkpoint -- "
        f"got: {statements}"
    )


def test_wal_checkpoint_failure_does_not_fail_add_records(tmp_path, monkeypatch):
    # A checkpoint that can't complete (e.g. a concurrent reader briefly
    # holding a lock) must never turn an otherwise-successful store into a
    # failure -- add_records() wraps the checkpoint in try/except for
    # exactly this reason. sqlite3.Connection.execute is read-only/can't
    # be monkeypatched directly (see the "one query" test above), so this
    # swaps LogStore's underlying `_conn` attribute (not the `connection`
    # property itself) for a thin proxy that raises only for the
    # checkpoint statement and forwards everything else to the real
    # connection captured beforehand.
    service = SearchService(db_path=str(tmp_path / "big2.db"))
    real_conn = service.store.connection

    class _RaisingOnCheckpoint:
        def execute(self, sql, *args, **kwargs):
            if "wal_checkpoint" in sql.lower():
                raise RuntimeError("simulated checkpoint failure")
            return real_conn.execute(sql, *args, **kwargs)

        def __getattr__(self, name):
            return getattr(real_conn, name)

    monkeypatch.setattr(service.store, "_conn", _RaisingOnCheckpoint())

    records = [_FakeRecord(i) for i in range(60_000)]
    inserted = service.add_records(records)  # must not raise
    assert inserted == 60_000


# ==== distinct_sources / time_bounds ====

def test_distinct_sources_lists_every_ingested_file(populated_service):
    service, path_a, path_b = populated_service
    assert set(service.distinct_sources()) == {path_a, path_b}


def test_time_bounds_spans_earliest_to_latest_timestamp(populated_service):
    service, _a, _b = populated_service
    earliest, latest = service.time_bounds()
    assert earliest.startswith("2026-08-11T09:14:00")
    assert latest.startswith("2026-08-11T10:00:01")


# ==== top_sources()/timestamps_for_volume() (US-15: Dashboard's "top
# sources"/"volume over time"/"error rate trend" widgets) ====

def test_top_sources_orders_by_count_descending(populated_service):
    service, path_a, path_b = populated_service
    # sample.log (path_a) has 5 records, other.log (path_b) has 2 -- see
    # populated_service's own docstring/_SAMPLE_LOG/_OTHER_LOG above.
    assert service.top_sources() == [(path_a, 5), (path_b, 2)]


def test_top_sources_respects_limit(populated_service):
    service, path_a, _b = populated_service
    assert service.top_sources(limit=1) == [(path_a, 5)]


def test_top_sources_empty_store_returns_empty_list(tmp_path):
    service = SearchService(db_path=":memory:")
    assert service.top_sources() == []


def test_timestamps_for_volume_unfiltered_returns_every_record(populated_service):
    service, _a, _b = populated_service
    timestamps, truncated = service.timestamps_for_volume()
    assert len(timestamps) == 7  # 5 + 2, same total as test_add_records_persists_and_counts_correctly
    assert truncated is False


def test_timestamps_for_volume_filters_by_severity(populated_service):
    service, _a, _b = populated_service
    timestamps, truncated = service.timestamps_for_volume(severities=("ERROR", "FATAL"))
    # One ERROR in sample.log (09:14:02) + one ERROR in other.log (10:00:00).
    assert len(timestamps) == 2
    assert truncated is False


def test_timestamps_for_volume_reports_truncation_when_over_the_limit(populated_service):
    service, _a, _b = populated_service
    timestamps, truncated = service.timestamps_for_volume(limit=3)
    assert len(timestamps) == 3
    assert truncated is True


def test_timestamps_for_volume_feeds_compute_histogram_directly(populated_service):
    """The whole point of returning plain ISO strings (not row dicts): a
    caller wraps each one as {"timestamp": ts} and hands the list straight
    to compute_histogram(), same as Explorer's own histogram already does
    with search() results -- proves that round-trip actually works, not
    just that the two pieces look compatible on paper."""
    service, _a, _b = populated_service
    timestamps, _truncated = service.timestamps_for_volume()
    buckets = compute_histogram([{"timestamp": t} for t in timestamps], bucket_count=5)
    assert sum(b.count for b in buckets) == 7


# ==== distinct_sources()/context_lines() timing instrumentation (v4.9.8,
# 2026-08-15, AC per Gal: "again UI freezing for long seconds" -- a
# screenshot showed Log Explorer frozen with a search already completed
# and rendered, and his own logscan.log proved that particular search was
# fast (0.119s), so v4.9.7's fix is confirmed working and this is a
# DIFFERENT, not-yet-pinpointed stall. distinct_sources() (called on every
# Explorer rebuild) and context_lines() (called on every row click) were
# the two real reads on Explorer's post-search critical path with no
# timing at all, unlike search()/add_records() -- these tests just prove
# the new logging fires, mirroring test_search_logs_its_own_duration_and_
# match_counts above. ====

def test_distinct_sources_logs_its_own_duration(populated_service, caplog):
    service, _a, _b = populated_service
    caplog.set_level(logging.INFO, logger="logscan")

    service.distinct_sources()

    matches = [r for r in caplog.records if "distinct_sources:" in r.message]
    assert matches, "distinct_sources() should log its own duration"
    assert "2 sources" in matches[-1].message  # sample.log + other.log


def test_context_lines_logs_its_own_duration(populated_service, caplog):
    service, path_a, _b = populated_service
    target = next(r for r in service.search().records if r["source"] == path_a and r["severity"] == "ERROR")
    caplog.set_level(logging.INFO, logger="logscan")
    caplog.clear()

    service.context_lines(path_a, target["line_number"], before=150, after=150)

    matches = [r for r in caplog.records if "context_lines:" in r.message]
    assert matches, "context_lines() should log its own duration"
    assert "5 records" in matches[-1].message


# ==== context_lines(): real surrounding-context lookup by source + line_number ====

def test_context_lines_returns_neighbors_from_the_same_source_only(populated_service):
    service, path_a, path_b = populated_service
    target = next(r for r in service.search().records if r["source"] == path_a and r["severity"] == "ERROR")

    context = service.context_lines(path_a, target["line_number"], before=150, after=150)
    assert all(r["source"] == path_a for r in context)
    assert any(r["id"] == target["id"] for r in context)
    # sample.log has 5 records total (one spans 3 physical lines) -- all of
    # them fall within a +/-150 line_number window of any target line.
    assert len(context) == 5


def test_context_lines_respects_a_narrow_before_after_window(populated_service):
    service, path_a, _b = populated_service
    target = next(r for r in service.search().records if r["source"] == path_a and r["severity"] == "ERROR")

    context = service.context_lines(path_a, target["line_number"], before=0, after=0)
    assert len(context) == 1
    assert context[0]["id"] == target["id"]


# ==== compute_histogram(): pure bucketing logic ====

def test_compute_histogram_buckets_sum_to_the_input_count():
    records = [{"timestamp": f"2026-08-11T09:14:{i:02d}+00:00"} for i in range(20)]
    buckets = compute_histogram(records, bucket_count=5)
    assert len(buckets) == 5
    assert sum(b.count for b in buckets) == 20


def test_compute_histogram_empty_input_and_no_window_returns_no_buckets():
    assert compute_histogram([]) == []


def test_compute_histogram_respects_explicit_since_until_window():
    records = [
        {"timestamp": "2026-08-11T09:00:00+00:00"},  # outside the window below
        {"timestamp": "2026-08-11T10:30:00+00:00"},
    ]
    buckets = compute_histogram(
        records, since="2026-08-11T10:00:00+00:00", until="2026-08-11T11:00:00+00:00", bucket_count=4
    )
    assert sum(b.count for b in buckets) == 1  # only the 10:30 record falls inside


def test_compute_histogram_single_instant_does_not_divide_by_zero():
    buckets = compute_histogram([{"timestamp": "2026-08-11T09:14:00+00:00"}], bucket_count=3)
    assert len(buckets) == 3
    assert sum(b.count for b in buckets) == 1


# ==== search() timing instrumentation (2026-08-12, AC per Gal: "still not
# responding" -- Log Explorer froze over a 155,017-record file right
# after add_records() was already fixed). Every individual piece measured
# locally at that same scale, well under a second -- these tests just
# confirm the new logging line actually fires with real numbers, so if
# this happens again on Gal's machine, logscan.log has the answer instead
# of another guess. ====

def test_search_logs_its_own_duration_and_match_counts(populated_service, caplog):
    service, _path_a, _path_b = populated_service
    caplog.set_level(logging.INFO, logger="logscan")

    service.search()

    matches = [r for r in caplog.records if "search:" in r.message]
    assert matches, "search() should log a line starting with 'search:'"
    # The record count and total_matches this test's own fixture produces
    # (7 records across sample.log + other.log, see populated_service)
    # should be visible in the logged line -- not just "something happened".
    assert "7/7 matches" in matches[-1].message


def test_search_logs_at_warning_level_when_slow(populated_service, caplog, monkeypatch):
    """A slow search should be easy to spot in the log file (grep for
    WARNING) rather than buried among hundreds of routine INFO lines --
    same convention as add_records()'s >1s WARNING threshold."""
    caplog.set_level(logging.INFO, logger="logscan")

    real_perf_counter = __import__("time").perf_counter
    calls = {"n": 0}

    def fake_perf_counter():
        calls["n"] += 1
        # First call is search()'s "started" timestamp, second is
        # "elapsed" -- fake a 2-second gap between them without an actual
        # sleep, so this test stays fast.
        return real_perf_counter() + (0 if calls["n"] == 1 else 2.0)

    monkeypatch.setattr("logscan_desktop_app.search_service.time.perf_counter", fake_perf_counter)

    service, _path_a, _path_b = populated_service
    service.search()

    warning_records = [r for r in caplog.records if r.levelname == "WARNING" and "search:" in r.message]
    assert warning_records, "a search() call measured as taking over 1s should log at WARNING, not INFO"


# ==== "already imported" file fingerprints (2026-08-16, AC per Gal: "we
# need to add check for already imported logs that won't enter
# duplications to the db"). See search_service.py's own "already imported"
# section for the full writeup -- duplicate ROWS were already impossible
# before this (deterministic per-record ids + INSERT OR IGNORE), this is
# purely the "skip the wasted re-parse work" optimization AddLogsView
# uses. Covered here in isolation, at the SearchService/SQL level; the
# AddLogsView wiring (skip-before-queuing, recording on success only) is
# covered separately in test_add_logs.py. ====

def test_file_fingerprint_is_none_for_a_never_imported_source():
    service = SearchService(db_path=":memory:")
    assert service.file_fingerprint("/some/never/seen.log") is None


def test_record_file_fingerprint_then_file_fingerprint_round_trips():
    service = SearchService(db_path=":memory:")
    service.record_file_fingerprint("/logs/app.log", size=12345, mtime=1786800000.5)
    assert service.file_fingerprint("/logs/app.log") == (12345, 1786800000.5)


def test_record_file_fingerprint_twice_for_the_same_source_updates_in_place():
    """A file that's been re-imported (e.g. appended to, then re-added)
    must overwrite its old fingerprint, not accumulate a second row --
    `source` is the primary key specifically so a later import's fresh
    (size, mtime) always wins."""
    service = SearchService(db_path=":memory:")
    service.record_file_fingerprint("/logs/app.log", size=100, mtime=1000.0)
    service.record_file_fingerprint("/logs/app.log", size=999, mtime=2000.0)

    assert service.file_fingerprint("/logs/app.log") == (999, 2000.0)
    row_count = service.store.connection.execute(
        "SELECT COUNT(*) FROM ingested_files WHERE source = ?", ("/logs/app.log",)
    ).fetchone()[0]
    assert row_count == 1


def test_file_fingerprint_is_isolated_per_source_path():
    service = SearchService(db_path=":memory:")
    service.record_file_fingerprint("/logs/a.log", size=1, mtime=1.0)
    service.record_file_fingerprint("/logs/b.log", size=2, mtime=2.0)

    assert service.file_fingerprint("/logs/a.log") == (1, 1.0)
    assert service.file_fingerprint("/logs/b.log") == (2, 2.0)
    assert service.file_fingerprint("/logs/c.log") is None


def test_fingerprint_table_survives_a_real_on_disk_reopen(tmp_path):
    """Fingerprints must persist across app restarts the same way ingested
    records do -- a real on-disk database, closed and reopened as a fresh
    SearchService instance (simulating relaunching the app), still has the
    fingerprint recorded before it closed."""
    db_path = str(tmp_path / "fingerprints.db")
    service = SearchService(db_path=db_path)
    service.record_file_fingerprint("/logs/app.log", size=42, mtime=555.5)
    service.close()

    reopened = SearchService(db_path=db_path)
    assert reopened.file_fingerprint("/logs/app.log") == (42, 555.5)
    reopened.close()


# ==== count_in_range()/latest_ingested_at() (US-16: Threshold/Absence
# alert rules) ====

def test_count_in_range_counts_every_record_with_no_filters(populated_service):
    service, _a, _b = populated_service
    assert service.count_in_range() == 7  # 5 + 2, same total as elsewhere in this file


def test_count_in_range_filters_by_severity(populated_service):
    service, _a, _b = populated_service
    assert service.count_in_range(severities=["ERROR"]) == 2  # one per file


def test_count_in_range_filters_by_since_and_until(populated_service):
    service, _a, _b = populated_service
    # Only sample.log's own window -- excludes other.log's 10:00:00/10:00:01.
    # `until` needs to be >= the last record's own (millisecond-precision)
    # stored string, same "until must not floor past a real timestamp"
    # lesson _preset_bounds() already documents in explorer_view.py.
    assert service.count_in_range(since="2026-08-11T09:14:00", until="2026-08-11T09:14:04.999") == 5


def test_count_in_range_empty_store_returns_zero():
    service = SearchService(db_path=":memory:")
    assert service.count_in_range() == 0
    assert service.count_in_range(severities=["ERROR"]) == 0


def test_latest_ingested_at_returns_none_for_an_empty_store():
    service = SearchService(db_path=":memory:")
    assert service.latest_ingested_at() is None
    assert service.latest_ingested_at(source="/no/such/file.log") is None


def test_latest_ingested_at_reflects_real_watcher_observed_time(populated_service):
    import time

    service, path_a, path_b = populated_service
    before = time.time()
    overall = service.latest_ingested_at()
    after = time.time()
    # ingested_at is real wall-clock time set at ingest (well before this
    # test even started, in the populated_service fixture) -- so it must
    # be a real, sane number in the past, not None/zero/in-the-future.
    assert overall is not None
    assert 0 < overall <= after

    # Per-source scoping: both sources were ingested at roughly the same
    # moment in this fixture, so both should report a real, similar value.
    a_latest = service.latest_ingested_at(source=path_a)
    b_latest = service.latest_ingested_at(source=path_b)
    assert a_latest is not None and b_latest is not None
    assert abs(a_latest - b_latest) < 5.0


def test_latest_ingested_at_for_unknown_source_returns_none(populated_service):
    service, _a, _b = populated_service
    assert service.latest_ingested_at(source="/never/ingested.log") is None
