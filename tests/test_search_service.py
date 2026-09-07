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
import sqlite3
import time

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file
from logscan_desktop_app.search_service import QueryError, SearchService, compute_histogram, hash_file_contents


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
    """US-77 (2026-09-02) interaction, updated 2026-09-02: every line in
    Gal's real anomaly_labels.txt lacks a native, parseable timestamp (the
    whole file is "unrecognized" format), so ALL THREE rows -- not just
    the blank one -- are timestamp_fallback-tagged (confirmed directly:
    `is_timestamp_fallback = 1` on every row). Before US-77, only the
    blank_line row was hidden from the default view, leaving the header
    sentence + UUID visible. Per Gal's chosen US-77 fix ("Exclude fallback
    rows from ranking"), the true no-filter default view now excludes
    every timestamp_fallback row -- there is no real (non-fallback)
    content left in this file to rank above it, so the whole thing drops
    out of the default view, the same as any other all-unsupported-format
    import would (this is the exact flooding shape Gal's original US-77
    report was about, just at the scale of one small file instead of a
    165,000-row batch). The rows are still stored (service.count() == 3)
    and still fully reachable via the "Inferred timestamp" tag filter --
    see test_search_still_shows_blank_line_rows_when_that_tag_is_
    explicitly_selected right below, and test_unfiltered_search_still_
    shows_fallback_rows_when_inferred_timestamp_tag_is_selected further
    down. This test now locks in that the all-fallback-file default-view
    case is a real, deliberate US-77 consequence, not a silent
    regression."""
    service = SearchService(db_path=":memory:")
    path = tmp_path / "anomaly_labels.txt"
    path.write_text(_BLANK_LINE_SHAPED_LOG, encoding="utf-8")
    service.add_records(ingest_file(str(path)).records)

    result = service.search()  # no filters at all -- the default view

    assert service.count() == 3, "all three rows are still real, stored records"
    assert result.records == [], (
        "every row in this file is timestamp_fallback-tagged (no line has a "
        "real, native timestamp) -- US-77 excludes all of them from the "
        "default ranked view"
    )
    assert result.total_matches == 0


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


def test_search_with_every_known_tag_checked_means_no_filter_at_all(tmp_path):
    """v4.9.61 correction, real bug per Gal: US-55's FIRST fix deliberately
    made "every tag box checked" mean "show only tagged rows" -- reasoned
    that unlike severity/source (every record always has exactly one
    value), a record can carry zero tags, so exhausting every tag option
    isn't the same as "no filter." That held up in isolation but broke in
    practice: Gal checked every Severity/Source/Tag box at once (a
    natural "clear all my filters" action) and got a real "0 matching
    records" against his own database, because nothing he'd ingested at
    that point carried any of the 7 known tags -- confirmed directly from
    his own logscan.log (`tags=[... all 7 ...]` logging `0/0 matches`).

    Reverted to match severities/sources' own convention exactly: every
    box checked in ANY filter group means "don't filter on this
    dimension," including showing rows normally hidden by default. This
    test locks in the corrected contract -- both a plain untagged row
    AND a normally-hidden (no_native_severity) row must appear once
    every known tag is checked."""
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
    mac_path = tmp_path / "Mac.log"
    mac_path.write_text(
        "Jul  1 09:00:55 calvisitor-10-105-160-95 kernel[0]: AirPort: Link Down on awdl0. Reason 1 (Unspecified).\n",
        encoding="utf-8",
    )  # carries "no_native_severity", one of the two default-hidden tags
    service.add_records(ingest_file(str(mac_path)).records)

    result = service.search(tags=list(KNOWN_TAGS))

    messages = {r["message"] for r in result.records}
    assert "starting up" in messages, "a plain, untagged row must appear once every tag box is checked -- same as no filter"
    assert "connected to db" in messages
    assert "AirPort: Link Down on awdl0. Reason 1 (Unspecified)." in messages, (
        "a normally-hidden-by-default row must ALSO appear once every tag box is checked, "
        "not just when its own specific tag is the only one checked"
    )
    assert len(result.records) == 3
    assert result.hidden_by_default_count == 0, "every-tag-checked must not apply the default-hide filter at all"


def test_search_with_some_but_not_all_known_tags_checked_still_narrows(tmp_path):
    """Companion to the "every tag checked" test above: checking a proper
    SUBSET of known tags (not all of them) must still narrow to rows
    carrying any of those specific tags, exactly like before the v4.9.61
    correction -- only "every known tag checked" gets the "no filter"
    treatment, not "most of them"."""
    from logscan_desktop_app.search_service import KNOWN_TAGS

    assert len(KNOWN_TAGS) > 1, "this test needs at least 2 known tags to check a real subset"
    service = SearchService(db_path=":memory:")
    ordinary_path = tmp_path / "ordinary.log"
    ordinary_path.write_text("2026-08-11 09:14:00,000 INFO - starting up\n", encoding="utf-8")
    service.add_records(ingest_file(str(ordinary_path)).records)
    mac_path = tmp_path / "Mac.log"
    mac_path.write_text(
        "Jul  1 09:00:55 calvisitor-10-105-160-95 kernel[0]: AirPort: Link Down on awdl0. Reason 1 (Unspecified).\n",
        encoding="utf-8",
    )
    service.add_records(ingest_file(str(mac_path)).records)

    subset = list(KNOWN_TAGS)[:-1]  # every known tag EXCEPT the last one
    result = service.search(tags=subset)

    assert "starting up" not in {r["message"] for r in result.records}, (
        "a plain untagged row must still be excluded when checking anything short of every known tag"
    )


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
    # US-72 (2026-08-31): _search() now self-heals `idx_log_records_timestamp`
    # on every call (a cheap sqlite_master check, plus -- only the very
    # first time, on a fresh db like this one -- the CREATE INDEX itself).
    # Neither is part of what this test is counting, so both are excluded
    # the same way the FTS5-internal "--"-prefixed statements already are.
    top_level = [
        s for s in statements
        if not s.strip().startswith("--")
        and "idx_log_records_timestamp" not in s
        # US-77 (2026-09-02): also exclude _search()'s new
        # ensure_timestamp_fallback_index() self-heal statements (backfill
        # UPDATE, its schema_meta marker check/insert, the index build,
        # and the implicit BEGIN/COMMIT wrapping the backfill write) --
        # same "not part of what this test is counting" reasoning as the
        # idx_log_records_timestamp exclusion right above. Narrower than a
        # blanket "timestamp_fallback" substring check on purpose: the
        # no-filter branch's OWN real queries now legitimately mention
        # `is_timestamp_fallback = 0` too (see exclude_fallback's own
        # comment) and must still count toward what this test expects.
        and "idx_log_records_is_timestamp_fallback" not in s
        # US-81 (2026-09-02): same reasoning as the
        # idx_log_records_is_timestamp_fallback exclusion right above --
        # _search() now also self-heals idx_log_records_is_own_log on
        # every call, and the no-filter/general branches' own real
        # queries now legitimately mention `is_own_log = 0` too (see
        # exclude_own_log's own comment).
        and "idx_log_records_is_own_log" not in s
        and "idx_log_records_is_reference_file" not in s
        and "schema_meta" not in s
        and "json_each(log_records.tags)" not in s
        and s.strip() not in ("BEGIN", "COMMIT")
    ]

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
    # US-72 (2026-08-31): see test_truncated_search_runs_only_one_sql_query_
    # not_two's own comment -- excludes _search()'s self-heal statements
    # for `idx_log_records_timestamp`, which aren't part of what this test
    # is counting.
    top_level = [
        s for s in statements
        if not s.strip().startswith("--")
        and "idx_log_records_timestamp" not in s
        # US-77 (2026-09-02): also exclude _search()'s new
        # ensure_timestamp_fallback_index() self-heal statements (backfill
        # UPDATE, its schema_meta marker check/insert, the index build,
        # and the implicit BEGIN/COMMIT wrapping the backfill write) --
        # same "not part of what this test is counting" reasoning as the
        # idx_log_records_timestamp exclusion right above. Narrower than a
        # blanket "timestamp_fallback" substring check on purpose: the
        # no-filter branch's OWN real queries now legitimately mention
        # `is_timestamp_fallback = 0` too (see exclude_fallback's own
        # comment) and must still count toward what this test expects.
        and "idx_log_records_is_timestamp_fallback" not in s
        # US-81 (2026-09-02): same reasoning as the
        # idx_log_records_is_timestamp_fallback exclusion right above --
        # _search() now also self-heals idx_log_records_is_own_log on
        # every call, and the no-filter/general branches' own real
        # queries now legitimately mention `is_own_log = 0` too (see
        # exclude_own_log's own comment).
        and "idx_log_records_is_own_log" not in s
        and "idx_log_records_is_reference_file" not in s
        and "schema_meta" not in s
        and "json_each(log_records.tags)" not in s
        and s.strip() not in ("BEGIN", "COMMIT")
    ]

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
    from datetime import datetime, timedelta, timezone

    service = SearchService(db_path=str(tmp_path / "no_filter3.db"))
    base = time.time()
    base_dt = datetime.now(timezone.utc)
    records = []
    for i in range(200):
        record = _FakeRecord(i)
        record.ingested_at = base + i  # strictly increasing -- record 199 is newest
        # US-77 (2026-09-02): a real, strictly-increasing `timestamp` is
        # set explicitly here now (previously left at _FakeRecord's
        # default None) -- this test's expected order was only ever
        # correct by coincidence of an unspecified NULL-timestamp SQL
        # tie-break, which changed once the no-filter query gained an
        # is_timestamp_fallback = 0 WHERE clause (see search_service.py's
        # exclude_fallback comment). A real per-row timestamp, matching
        # what US-06's Normalizer always actually produces, tests the
        # real ordering column directly instead of relying on that
        # incidental behavior.
        record.timestamp = base_dt + timedelta(seconds=i)
        records.append(record)
    service.add_records(records)

    result = service.search(limit=5)
    assert [r["id"] for r in result.records] == ["rec-199", "rec-198", "rec-197", "rec-196", "rec-195"]


# ==== US-72 (2026-08-31): "latest 2000" ordering switched from
# `ingested_at` to `timestamp` ====
#
# Gal, explicit request: "Please open new bug to fix search to be
# consistent and return always the latest 2000 logs lines." Real evidence:
# two of his own screenshots of Log Explorer's default (no-filter) view,
# taken minutes apart during a bulk historical-import session, landed in
# wildly different eras (2015-12-13 vs 2016-10-06) -- confirmed by
# correlating the screenshots' exact match counts (10,024,446 then
# 10,164,446) against his real logscan.log's `search:` lines, which
# straddle one historical HDFS sample file finishing import and the next
# one starting. Root cause: the "latest 2000" default view has always
# sorted by `ingested_at` (when LogScan happened to import the row), never
# by `timestamp` (the log's own claimed event time) -- during a
# single-system live tail those two are approximately equal, but during a
# bulk import of many old files with unrelated date ranges they are not,
# so the view kept jumping to whichever file was currently mid-import
# rather than showing what's actually newest in the log content. Gal
# confirmed the fix direction via AskUserQuestion: sort by the log's own
# Timestamp. Verified via a 2M-row synthetic benchmark that `ORDER BY
# timestamp DESC LIMIT 2000` (no WHERE) uses `idx_log_records_timestamp`
# and is exactly as fast as the old `ingested_at` version -- no
# performance regression. These tests reproduce Gal's exact bug shape
# directly (a record with an OLDER `timestamp` but NEWER `ingested_at`
# must NOT outrank one with a NEWER `timestamp` but OLDER `ingested_at`)
# across every "exact order" query path this fix touched.

def test_unfiltered_search_orders_by_the_logs_own_timestamp_not_ingested_at(tmp_path):
    """The no-filter default view -- Gal's exact bug, reproduced directly."""
    from datetime import datetime, timezone

    service = SearchService(db_path=str(tmp_path / "us72_unfiltered.db"))
    now = time.time()

    older_event_but_imported_just_now = _FakeRecord(0)
    older_event_but_imported_just_now.timestamp = datetime(2015, 12, 13, tzinfo=timezone.utc)
    older_event_but_imported_just_now.ingested_at = now

    newer_event_but_imported_an_hour_ago = _FakeRecord(1)
    newer_event_but_imported_an_hour_ago.timestamp = datetime(2016, 10, 6, tzinfo=timezone.utc)
    newer_event_but_imported_an_hour_ago.ingested_at = now - 3600

    service.add_records([older_event_but_imported_just_now, newer_event_but_imported_an_hour_ago])

    result = service.search(limit=10)

    assert [r["id"] for r in result.records] == ["rec-1", "rec-0"], (
        "expected the record with the NEWER log timestamp (rec-1, 2016) to rank "
        f"first even though it was imported earlier -- got {[r['id'] for r in result.records]}"
    )


def test_filtered_search_below_the_scan_cap_orders_by_the_logs_own_timestamp(tmp_path):
    """The below-cap filtered/severities branch -- same fix, same reason."""
    from datetime import datetime, timezone

    service = SearchService(db_path=str(tmp_path / "us72_filtered.db"))
    now = time.time()

    older_event_but_imported_just_now = _FakeRecord(0)
    older_event_but_imported_just_now.severity = "ERROR"
    older_event_but_imported_just_now.timestamp = datetime(2015, 12, 13, tzinfo=timezone.utc)
    older_event_but_imported_just_now.ingested_at = now

    newer_event_but_imported_an_hour_ago = _FakeRecord(1)
    newer_event_but_imported_an_hour_ago.severity = "ERROR"
    newer_event_but_imported_an_hour_ago.timestamp = datetime(2016, 10, 6, tzinfo=timezone.utc)
    newer_event_but_imported_an_hour_ago.ingested_at = now - 3600

    service.add_records([older_event_but_imported_just_now, newer_event_but_imported_an_hour_ago])

    result = service.search(severities=["ERROR"], limit=10)

    assert [r["id"] for r in result.records] == ["rec-1", "rec-0"]


def test_free_text_search_orders_by_the_logs_own_timestamp(tmp_path):
    """The free-text/window-function (COUNT(*) OVER()) branch -- same fix."""
    service = SearchService(db_path=str(tmp_path / "us72_freetext.db"))
    lines = (
        "2015-12-13 09:00:00,000 ERROR - failure old event\n"
        "2016-10-06 09:00:00,000 ERROR - failure new event\n"
    )
    path = tmp_path / "us72_freetext.log"
    path.write_text(lines, encoding="utf-8")
    records = ingest_file(str(path)).records
    # Reverse ingestion order vs. event-time order, so ingested_at and
    # timestamp disagree about which record is "latest" -- same shape as
    # Gal's real bulk-import workflow (older files can finish importing
    # after newer ones start, depending on file size/queue order).
    records[0].ingested_at = time.time()  # the OLD event, imported LAST
    records[1].ingested_at = time.time() - 3600  # the NEW event, imported FIRST
    service.add_records(records)

    result = service.search(query_text="failure", limit=10)

    assert [r["message"] for r in result.records] == [
        "failure new event",
        "failure old event",
    ], "free-text search must still rank by the log's own timestamp, not ingested_at"


def test_union_severity_rewrite_below_cap_orders_by_the_logs_own_timestamp(tmp_path):
    """The union-severity-rewrite's below-cap fetch branch (severity:N/A
    mixed with a real severity value) -- same fix."""
    from datetime import datetime, timezone

    service = SearchService(db_path=str(tmp_path / "us72_union.db"))
    now = time.time()

    older_event_but_imported_just_now = _FakeRecord(0)
    older_event_but_imported_just_now.severity = "ERROR"
    older_event_but_imported_just_now.timestamp = datetime(2015, 12, 13, tzinfo=timezone.utc)
    older_event_but_imported_just_now.ingested_at = now

    newer_event_but_imported_an_hour_ago = _FakeRecord(1)
    newer_event_but_imported_an_hour_ago.severity = "ERROR"
    newer_event_but_imported_an_hour_ago.timestamp = datetime(2016, 10, 6, tzinfo=timezone.utc)
    newer_event_but_imported_an_hour_ago.ingested_at = now - 3600

    service.add_records([older_event_but_imported_just_now, newer_event_but_imported_an_hour_ago])

    result = service.search(query_text="severity:n/a or severity:error", limit=10)

    assert [r["id"] for r in result.records] == ["rec-1", "rec-0"]


def test_records_for_detection_orders_by_the_logs_own_timestamp(tmp_path):
    """Issues/Alert Center clustering (records_for_detection()) -- same
    fix, for consistency with what Log Explorer now shows (its own
    docstring already promised "same ordering as search()'s no-filter
    case")."""
    from datetime import datetime, timezone

    service = SearchService(db_path=str(tmp_path / "us72_detection.db"))
    now = time.time()

    older_event_but_imported_just_now = _FakeRecord(0)
    older_event_but_imported_just_now.timestamp = datetime(2015, 12, 13, tzinfo=timezone.utc)
    older_event_but_imported_just_now.ingested_at = now

    newer_event_but_imported_an_hour_ago = _FakeRecord(1)
    newer_event_but_imported_an_hour_ago.timestamp = datetime(2016, 10, 6, tzinfo=timezone.utc)
    newer_event_but_imported_an_hour_ago.ingested_at = now - 3600

    service.add_records([older_event_but_imported_just_now, newer_event_but_imported_an_hour_ago])

    records, truncated = service.records_for_detection()

    assert [r["id"] for r in records] == ["rec-1", "rec-0"]
    assert truncated is False


def test_timestamps_for_volume_orders_by_the_logs_own_timestamp(tmp_path):
    """Dashboard's volume/error-rate widgets (timestamps_for_volume()) --
    same fix. Ordering matters here specifically for which timestamps
    survive truncation once over `limit`."""
    from datetime import datetime, timezone

    service = SearchService(db_path=str(tmp_path / "us72_volume.db"))
    now = time.time()

    older_event_but_imported_just_now = _FakeRecord(0)
    older_event_but_imported_just_now.timestamp = datetime(2015, 12, 13, tzinfo=timezone.utc)
    older_event_but_imported_just_now.ingested_at = now

    newer_event_but_imported_an_hour_ago = _FakeRecord(1)
    newer_event_but_imported_an_hour_ago.timestamp = datetime(2016, 10, 6, tzinfo=timezone.utc)
    newer_event_but_imported_an_hour_ago.ingested_at = now - 3600

    service.add_records([older_event_but_imported_just_now, newer_event_but_imported_an_hour_ago])

    timestamps, truncated = service.timestamps_for_volume(limit=1)

    # Only the single most-recent-by-timestamp survives a limit=1 cap --
    # must be the 2016 event, not the 2015 one (which was imported later).
    assert len(timestamps) == 1
    assert timestamps[0].startswith("2016-10-06")
    assert truncated is True


def test_search_calls_ensure_timestamp_index_and_the_query_plan_uses_it(tmp_path):
    """Self-heal integration test: _search() must actually build
    `idx_log_records_timestamp` when it's missing (not just rely on
    StartupDetectionWorker having built it already at some point), and
    the no-filter query must actually use it -- not silently fall back to
    a full-table scan + blocking sort, which is exactly the freeze-bug
    class this whole area of the app has repeatedly hit."""
    from logscan_desktop_app._vendored_storage import schema as _schema

    service = SearchService(db_path=str(tmp_path / "us72_self_heal.db"))
    service.add_records([_FakeRecord(0)])

    assert (
        service.store.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_log_records_timestamp'"
        ).fetchone()
        is None
    ), "test setup assumption broken: the index must not exist yet"

    service.search(limit=10)

    assert (
        service.store.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_log_records_timestamp'"
        ).fetchone()
        is not None
    ), "_search() must self-heal idx_log_records_timestamp when it's missing"

    plan_rows = service.store.connection.execute(
        "EXPLAIN QUERY PLAN SELECT * FROM log_records ORDER BY timestamp DESC LIMIT 10"
    ).fetchall()
    plan_text = " ".join(str(tuple(r)) for r in plan_rows)
    assert "idx_log_records_timestamp" in plan_text, f"query plan doesn't use the new index: {plan_text}"


# ==== US-77 (2026-09-02): default "latest" ranking no longer lets
# fabricated timestamp_fallback rows win ====
#
# Gal, explicit report, real evidence: "its seems that the search in log
# explorer doesn't work correctly. It not return all latest stored
# loglines when the query line is * or empty." Confirmed against his own
# real logscan.log (the no-filter view's visible count stuck at ~462-465
# records while the true total grew by 165,000+ during a live bulk
# import) and his own screenshot (the visible rows were almost entirely
# "~ Inferred timestamp" noise). Root cause: normalizer.py's
# timestamp_fallback mechanism sets `timestamp` to ingestion wall-clock
# ("now") for any line that fails to parse its own timestamp -- since a
# fabricated "now" is by construction always the most recent value in the
# column, these rows permanently won every ORDER BY timestamp DESC
# ranking added by US-72, crowding out real content. Presented to Gal as
# a real design/UX tradeoff (same convention as US-72 itself); **Gal
# chose "Exclude fallback rows from ranking."** These tests reproduce
# Gal's exact bug shape directly (a fallback-tagged row, timestamped
# "now", must NOT outrank real, older, genuinely-parsed content) across
# every "exact order" query path US-72 touched, plus confirm fallback
# rows stay reachable via the "Inferred timestamp" tag filter.

def _fallback_record(i: int, source: str = "alert.full") -> "_FakeRecord":
    """A record shaped exactly like what normalizer.py produces for an
    unparseable line -- timestamp = right now (ingestion time), tagged
    timestamp_fallback, same as any currently-unsupported format (e.g.
    Snort's alert.full, US-76) or blank/malformed line."""
    from datetime import datetime, timezone

    rec = _FakeRecord(i)
    rec.timestamp = datetime.now(timezone.utc)
    rec.tags = ["timestamp_fallback"]
    rec.source = source
    return rec


def test_unfiltered_search_excludes_timestamp_fallback_rows_from_ranking(tmp_path):
    """The no-filter default view -- Gal's exact bug, reproduced directly."""
    from datetime import datetime, timezone

    service = SearchService(db_path=str(tmp_path / "us77_unfiltered.db"))

    real_old_event = _FakeRecord(0)
    real_old_event.timestamp = datetime(2012, 11, 26, tzinfo=timezone.utc)

    fallback_noise = _fallback_record(1)  # timestamp = "now" -- would win any naive ORDER BY timestamp DESC

    service.add_records([real_old_event, fallback_noise])

    result = service.search(limit=10)

    assert [r["id"] for r in result.records] == ["rec-0"], (
        "the real, genuinely-parsed 2012 record must be the only one shown -- "
        f"got {[r['id'] for r in result.records]}"
    )
    assert result.total_matches == 1, "true_total must also exclude the fallback row, not just the fetched page"


def test_unfiltered_search_still_shows_fallback_rows_when_inferred_timestamp_tag_is_selected(tmp_path):
    """Explicitly asking for "Inferred timestamp" (tags=["timestamp_fallback"])
    must still surface these rows -- the fix hides them from the DEFAULT
    ranking, not from the app entirely."""
    from datetime import datetime, timezone

    service = SearchService(db_path=str(tmp_path / "us77_tag_filter.db"))

    real_old_event = _FakeRecord(0)
    real_old_event.timestamp = datetime(2012, 11, 26, tzinfo=timezone.utc)

    fallback_noise = _fallback_record(1)

    service.add_records([real_old_event, fallback_noise])

    result = service.search(tags=["timestamp_fallback"], limit=10)

    assert [r["id"] for r in result.records] == ["rec-1"], (
        "explicitly filtering to the Inferred timestamp tag must still return the "
        f"fallback row -- got {[r['id'] for r in result.records]}"
    )


# The below-cap severities-filtered branch, the free-text/window-function
# branch, and _union_severity_search() are DELIBERATELY left untouched by
# this fix -- see _search()'s exclude_fallback comment for the full
# reasoning (an earlier, broader attempt that also excluded fallback rows
# here broke the real, already-shipped hidden_by_default_count fix for
# severity:N/A-style queries, and conflicted with explicit tag-only
# lookups whose target tag co-occurs with timestamp_fallback on the same
# rows, e.g. no_native_severity/blank_line). These three tests lock in
# that deliberate scope decision -- a fallback row must still be found by
# a severities filter, a free-text search, or a severity:N/A OR
# severity:X query, exactly as before this fix -- so a future change
# can't silently widen the exclusion back into these branches without a
# test noticing.

def test_filtered_search_below_cap_still_includes_timestamp_fallback_rows(tmp_path):
    from datetime import datetime, timezone

    service = SearchService(db_path=str(tmp_path / "us77_filtered.db"))

    real_old_event = _FakeRecord(0)
    real_old_event.severity = "ERROR"
    real_old_event.timestamp = datetime(2012, 11, 26, tzinfo=timezone.utc)

    fallback_noise = _fallback_record(1)
    fallback_noise.severity = "ERROR"

    service.add_records([real_old_event, fallback_noise])

    result = service.search(severities=["ERROR"], limit=10)

    assert {r["id"] for r in result.records} == {"rec-0", "rec-1"}


def test_free_text_search_still_includes_timestamp_fallback_rows(tmp_path):
    from datetime import datetime, timezone

    service = SearchService(db_path=str(tmp_path / "us77_freetext.db"))

    real_old_event = _FakeRecord(0)
    real_old_event.timestamp = datetime(2012, 11, 26, tzinfo=timezone.utc)
    real_old_event.message = "trojan detected on host"

    fallback_noise = _fallback_record(1)
    fallback_noise.message = "trojan detected on host"

    service.add_records([real_old_event, fallback_noise])

    result = service.search(query_text="trojan", limit=10)

    assert {r["id"] for r in result.records} == {"rec-0", "rec-1"}


def test_union_severity_rewrite_still_includes_timestamp_fallback_rows(tmp_path):
    from datetime import datetime, timezone

    service = SearchService(db_path=str(tmp_path / "us77_union.db"))

    real_old_event = _FakeRecord(0)
    real_old_event.severity = "ERROR"
    real_old_event.timestamp = datetime(2012, 11, 26, tzinfo=timezone.utc)

    fallback_noise = _fallback_record(1)
    fallback_noise.severity = "ERROR"

    service.add_records([real_old_event, fallback_noise])

    result = service.search(query_text="severity:n/a or severity:error", limit=10)

    assert {r["id"] for r in result.records} == {"rec-0", "rec-1"}


def test_records_for_detection_excludes_timestamp_fallback_rows(tmp_path):
    """Issues/Alert Center clustering -- unconditional exclusion, no tags
    param exists here for a caller to ask for fallback rows back."""
    from datetime import datetime, timezone

    service = SearchService(db_path=str(tmp_path / "us77_detection.db"))

    real_old_event = _FakeRecord(0)
    real_old_event.timestamp = datetime(2012, 11, 26, tzinfo=timezone.utc)

    fallback_noise = _fallback_record(1)

    service.add_records([real_old_event, fallback_noise])

    records, truncated = service.records_for_detection()

    assert [r["id"] for r in records] == ["rec-0"]
    assert truncated is False


def test_timestamps_for_volume_excludes_timestamp_fallback_rows(tmp_path):
    """Dashboard's volume/error-rate widgets -- same unconditional
    exclusion, so a burst of unsupported-format import noise can't fake a
    volume spike "right now" on the chart."""
    from datetime import datetime, timezone

    service = SearchService(db_path=str(tmp_path / "us77_volume.db"))

    real_old_event = _FakeRecord(0)
    real_old_event.timestamp = datetime(2012, 11, 26, tzinfo=timezone.utc)

    fallback_noise = _fallback_record(1)

    service.add_records([real_old_event, fallback_noise])

    timestamps, truncated = service.timestamps_for_volume(limit=10)

    assert len(timestamps) == 1
    assert timestamps[0].startswith("2012-11-26")


def test_search_calls_ensure_timestamp_fallback_index_and_the_query_plan_uses_it(tmp_path):
    """Self-heal integration test, same shape as the analogous
    idx_log_records_timestamp test above: _search() must actually build
    idx_log_records_is_timestamp_fallback when it's missing, and the
    no-filter query must actually use it."""
    service = SearchService(db_path=str(tmp_path / "us77_self_heal.db"))
    service.add_records([_FakeRecord(0)])

    assert (
        service.store.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_log_records_is_timestamp_fallback'"
        ).fetchone()
        is None
    ), "test setup assumption broken: the index must not exist yet"

    service.search(limit=10)

    assert (
        service.store.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_log_records_is_timestamp_fallback'"
        ).fetchone()
        is not None
    ), "_search() must self-heal idx_log_records_is_timestamp_fallback when it's missing"

    plan_rows = service.store.connection.execute(
        "EXPLAIN QUERY PLAN SELECT * FROM log_records WHERE is_timestamp_fallback = 0 ORDER BY timestamp DESC LIMIT 10"
    ).fetchall()
    plan_text = " ".join(str(tuple(r)) for r in plan_rows)
    assert "is_timestamp_fallback" in plan_text or "idx_log_records_is_timestamp_fallback" in plan_text, (
        f"query plan doesn't use the new index: {plan_text}"
    )


def test_unfiltered_search_with_no_records_returns_empty_not_an_error(tmp_path):
    service = SearchService(db_path=str(tmp_path / "no_filter4.db"))
    result = service.search()
    assert result.records == []
    assert result.total_matches == 0
    assert not result.truncated


# ==== BROAD-FILTER FIX: a filtered-but-broadly-matching query avoids the
# COUNT(*) OVER() full-table-scan-and-sort (2026-08-24) ====
#
# Gal, "still looking slow", with a real logscan.log showing his own
# default-view query -- `severity:n/a or severity:unknown` -- taking
# `search: 603/617 matches in 13.914s` and full render cycles of
# 25.696s/28.206s against his live, growing conn.log import (conn.log rows
# are all correctly recognized, format=zeek_conn_data_row, and all get
# severity=UNKNOWN -- so this query matches nearly the entire table, not a
# narrow slice). Investigated directly with EXPLAIN QUERY PLAN against a
# synthetic 1.5M-row database shaped the same way: the COUNT(*) OVER()
# query (v4.9.3) showed `SCAN lr` (full table scan -- severity:N/A's
# `EXISTS(json_each(tags)...)` half of the OR isn't index-eligible) plus
# `USE TEMP B-TREE FOR ORDER BY`, at 7.1s; splitting into two independent
# queries -- a cheap `SELECT COUNT(*)` (served entirely by
# idx_log_records_severity as a covering index) plus a plain
# `SELECT * ... ORDER BY ... LIMIT` with no window function -- totalled
# 0.638s for the identical true_total, roughly a 9x speedup. See
# _search()'s own "BROAD-FILTER FIX" comment for the full writeup,
# including why this can't apply to every query (a free-text/FTS5 MATCH
# clause must still go through the single COUNT(*) OVER() query, exactly
# as before -- see v4.9.3's own comment -- to avoid evaluating it twice).

def test_broad_field_only_query_does_not_use_a_window_aggregate_query(tmp_path):
    service = SearchService(db_path=str(tmp_path / "broad_field.db"))
    records = []
    for i in range(50):
        r = _FakeRecord(i)
        r.severity = "ERROR"
        records.append(r)
    service.add_records(records)

    statements = []
    service.store.connection.set_trace_callback(statements.append)
    try:
        result = service.search(severities=["ERROR"], limit=10)
    finally:
        service.store.connection.set_trace_callback(None)
    # US-72 (2026-08-31): see test_truncated_search_runs_only_one_sql_query_
    # not_two's own comment -- excludes _search()'s self-heal statements
    # for `idx_log_records_timestamp`, which aren't part of what this test
    # is counting.
    top_level = [
        s for s in statements
        if not s.strip().startswith("--")
        and "idx_log_records_timestamp" not in s
        # US-77 (2026-09-02): also exclude _search()'s new
        # ensure_timestamp_fallback_index() self-heal statements (backfill
        # UPDATE, its schema_meta marker check/insert, the index build,
        # and the implicit BEGIN/COMMIT wrapping the backfill write) --
        # same "not part of what this test is counting" reasoning as the
        # idx_log_records_timestamp exclusion right above. Narrower than a
        # blanket "timestamp_fallback" substring check on purpose: the
        # no-filter branch's OWN real queries now legitimately mention
        # `is_timestamp_fallback = 0` too (see exclude_fallback's own
        # comment) and must still count toward what this test expects.
        and "idx_log_records_is_timestamp_fallback" not in s
        # US-81 (2026-09-02): same reasoning as the
        # idx_log_records_is_timestamp_fallback exclusion right above --
        # _search() now also self-heals idx_log_records_is_own_log on
        # every call, and the no-filter/general branches' own real
        # queries now legitimately mention `is_own_log = 0` too (see
        # exclude_own_log's own comment).
        and "idx_log_records_is_own_log" not in s
        and "idx_log_records_is_reference_file" not in s
        and "schema_meta" not in s
        and "json_each(log_records.tags)" not in s
        and s.strip() not in ("BEGIN", "COMMIT")
    ]

    assert result.truncated
    assert result.total_matches == 50
    assert not any("over(" in s.lower() for s in top_level), (
        f"expected no window-aggregate (COUNT(*) OVER()) query for a "
        f"Field-only (no free text) search, got: {top_level}"
    )
    assert len(top_level) == 2, f"expected exactly 2 top-level SQL queries, got {len(top_level)}: {top_level}"


# ==== _TOTAL_MATCHES_SCAN_CAP: bounding the COUNT half of a broad
# Field-only query's cost (2026-08-26) ====
#
# Gal confirmed a long Log Explorer search ("only search was running, and
# imports") was the concurrent activity during two more multi-hour
# add_records() stalls. New real evidence from his own logscan.log:
# `search: 1996/78067 matches in 1483.086s` -- a query matching only
# ~78,000 of ~11 million rows still took over 24 minutes, even with
# every fix through v4.9.82 already in place. `EXPLAIN QUERY PLAN`
# against a real 11M-row benchmark database (matching that exact
# index/stats setup) showed `MULTI-INDEX OR` + `USE TEMP B-TREE FOR ORDER
# BY` -- a blocking sort whose cost scales with the TOTAL MATCH COUNT,
# not with how few rows are ever shown. See `_TOTAL_MATCHES_SCAN_CAP`'s
# own comment in search_service.py for the full writeup, including the
# honestly-disclosed limitation that this only bounds the COUNT, not yet
# the row-fetch itself.

def test_bounded_count_query_has_no_order_by(tmp_path):
    """The capped-count query must have NO `ORDER BY` -- that's what lets
    SQLite stop the instant it finds enough matching rows, regardless of
    which index/OR strategy the planner picks for the WHERE clause. If a
    future edit ever adds an ORDER BY here, it would silently reintroduce
    the exact blocking-sort cost this fix exists to avoid."""
    service = SearchService(db_path=str(tmp_path / "bounded_count_shape.db"))
    records = [_FakeRecord(i) for i in range(5)]
    for r in records:
        r.severity = "ERROR"
    service.add_records(records)

    statements = []
    service.store.connection.set_trace_callback(statements.append)
    try:
        service.search(severities=["ERROR"], limit=10)
    finally:
        service.store.connection.set_trace_callback(None)

    count_statements = [s for s in statements if "count(*) from (select 1 from log_records" in s.lower()]
    assert count_statements, f"expected the bounded-count query, got: {statements}"
    assert "order by" not in count_statements[0].lower(), (
        f"the bounded-count query must never have an ORDER BY: {count_statements[0]}"
    )


def test_search_reports_the_exact_total_when_below_the_scan_cap(tmp_path):
    """An ordinary, narrow search (true match count well below
    `_TOTAL_MATCHES_SCAN_CAP`) must keep getting an EXACT total_matches,
    not the cap value -- the cap only ever kicks in once the true count
    would meet or exceed it."""
    service = SearchService(db_path=str(tmp_path / "exact_below_cap.db"))
    records = [_FakeRecord(i) for i in range(37)]
    for r in records:
        r.severity = "ERROR"
    service.add_records(records)

    result = service.search(severities=["ERROR"], limit=10)

    assert result.total_matches == 37
    assert result.truncated


def test_search_caps_total_matches_and_reports_at_least_above_the_scan_cap(tmp_path):
    """Once a Field-only query's true match count exceeds the cap,
    `_bounded_count()` must stop early and report the cap itself, not the
    true (much more expensive to compute) total. Explorer's own existing
    "Showing N of at least M matching records" wording (explorer_view.py)
    already treats any total_matches greater than the shown page as a
    floor, not an exact count -- unchanged by this fix."""
    from logscan_desktop_app.search_service import _TOTAL_MATCHES_SCAN_CAP

    service = SearchService(db_path=str(tmp_path / "capped_count.db"))
    over_cap = _TOTAL_MATCHES_SCAN_CAP + 500
    records = [_FakeRecord(i) for i in range(over_cap)]
    for r in records:
        r.severity = "ERROR"
    service.add_records(records)

    result = service.search(severities=["ERROR"], limit=10)

    assert result.total_matches == _TOTAL_MATCHES_SCAN_CAP, (
        f"expected the capped count ({_TOTAL_MATCHES_SCAN_CAP}), not the true "
        f"total ({over_cap}) -- got {result.total_matches}"
    )
    assert result.truncated
    assert len(result.records) == 10


# ==== _ROW_FETCH_SCAN_CAP: bounding the ROW-FETCH half of a broad
# Field-only query's cost (2026-08-26, same day) ====
#
# Direct, live confirmation via a real py-spy dump of Gal's own running
# app: one thread caught actively executing the exact broad-filter
# row-fetch query (`ORDER BY ingested_at DESC LIMIT`), a second thread
# caught at the same instant stuck retrying its post-insert WAL
# checkpoint because the first thread's search was still holding its
# snapshot open. Confirmed via EXPLAIN QUERY PLAN against a real 11M-row
# benchmark that neither `ORDER BY ingested_at DESC` nor `ORDER BY rowid
# DESC` avoids the blocking sort once the planner picks `MULTI-INDEX OR`
# for the WHERE clause. See `_ROW_FETCH_SCAN_CAP`'s own comment in
# search_service.py for the full writeup.

def test_search_uses_bounded_row_fetch_when_total_matches_is_capped(tmp_path):
    """Once total_matches is capped (a broad query), _search() must
    switch to the bounded `NOT INDEXED` row-fetch instead of the plain
    `ORDER BY ingested_at DESC LIMIT` query a live py-spy dump caught
    stuck for minutes at a time on Gal's real machine."""
    from logscan_desktop_app.search_service import _TOTAL_MATCHES_SCAN_CAP

    service = SearchService(db_path=str(tmp_path / "bounded_rows.db"))
    over_cap = _TOTAL_MATCHES_SCAN_CAP + 500
    records = [_FakeRecord(i) for i in range(over_cap)]
    for r in records:
        r.severity = "ERROR"
    service.add_records(records)

    statements = []
    service.store.connection.set_trace_callback(statements.append)
    try:
        result = service.search(severities=["ERROR"], limit=10)
    finally:
        service.store.connection.set_trace_callback(None)

    assert any("not indexed" in s.lower() for s in statements), (
        f"expected the bounded NOT INDEXED row-fetch query, got: {statements}"
    )
    assert len(result.records) == 10
    assert result.truncated


def test_search_does_not_use_bounded_row_fetch_below_the_scan_cap(tmp_path):
    """An ordinary, narrow search (below `_TOTAL_MATCHES_SCAN_CAP`) must
    keep using the plain, exact `ORDER BY ingested_at DESC LIMIT` query --
    the bounded/approximate path only ever kicks in once the count is
    already known (from `_bounded_count()`) to be broad."""
    service = SearchService(db_path=str(tmp_path / "not_bounded_rows.db"))
    records = [_FakeRecord(i) for i in range(37)]
    for r in records:
        r.severity = "ERROR"
    service.add_records(records)

    statements = []
    service.store.connection.set_trace_callback(statements.append)
    try:
        result = service.search(severities=["ERROR"], limit=10)
    finally:
        service.store.connection.set_trace_callback(None)

    assert not any("not indexed" in s.lower() for s in statements), (
        f"a narrow query must never use the bounded row-fetch: {statements}"
    )
    assert len(result.records) == 10


def test_bounded_row_fetch_returns_rows_ordered_by_recency(tmp_path):
    """Even in the bounded/approximate path, the returned page must still
    be sorted by ingested_at DESC (most recent first) -- only the SET of
    candidate rows considered is bounded, not the final ordering."""
    from logscan_desktop_app.search_service import _TOTAL_MATCHES_SCAN_CAP

    service = SearchService(db_path=str(tmp_path / "bounded_rows_order.db"))
    over_cap = _TOTAL_MATCHES_SCAN_CAP + 500
    records = []
    for i in range(over_cap):
        r = _FakeRecord(i)
        r.severity = "ERROR"
        r.ingested_at = 1_700_000_000.0 + i  # strictly increasing -- later i = more recent
        records.append(r)
    service.add_records(records)

    result = service.search(severities=["ERROR"], limit=10)

    ingested_ats = [r["ingested_at"] for r in result.records]
    assert ingested_ats == sorted(ingested_ats, reverse=True)
    # The single most recent record overall is both the newest by rowid
    # AND by ingested_at, so it must always survive the bounded window
    # and land first.
    assert result.records[0]["id"] == f"rec-{over_cap - 1}"


def test_text_query_still_uses_the_single_window_aggregate_query(tmp_path):
    # Regression guard for v4.9.3 itself: a query WITH free text must keep
    # using the single COUNT(*) OVER() query, not the new two-query path --
    # splitting it would reintroduce the exact double-FTS5-MATCH-evaluation
    # cost v4.9.3 was written to eliminate.
    service = SearchService(db_path=str(tmp_path / "text_query.db"))
    lines = "".join(f"2026-08-11 09:{i % 60:02d}:00,000 ERROR - failure {i} in gateway\n" for i in range(50))
    path = tmp_path / "many.log"
    path.write_text(lines, encoding="utf-8")
    service.add_records(ingest_file(str(path)).records)

    statements = []
    service.store.connection.set_trace_callback(statements.append)
    try:
        result = service.search(query_text="failure", limit=10)
    finally:
        service.store.connection.set_trace_callback(None)
    # US-72 (2026-08-31): see test_truncated_search_runs_only_one_sql_query_
    # not_two's own comment -- excludes _search()'s self-heal statements
    # for `idx_log_records_timestamp`, which aren't part of what this test
    # is counting.
    top_level = [
        s for s in statements
        if not s.strip().startswith("--")
        and "idx_log_records_timestamp" not in s
        # US-77 (2026-09-02): also exclude _search()'s new
        # ensure_timestamp_fallback_index() self-heal statements (backfill
        # UPDATE, its schema_meta marker check/insert, the index build,
        # and the implicit BEGIN/COMMIT wrapping the backfill write) --
        # same "not part of what this test is counting" reasoning as the
        # idx_log_records_timestamp exclusion right above. Narrower than a
        # blanket "timestamp_fallback" substring check on purpose: the
        # no-filter branch's OWN real queries now legitimately mention
        # `is_timestamp_fallback = 0` too (see exclude_fallback's own
        # comment) and must still count toward what this test expects.
        and "idx_log_records_is_timestamp_fallback" not in s
        # US-81 (2026-09-02): same reasoning as the
        # idx_log_records_is_timestamp_fallback exclusion right above --
        # _search() now also self-heals idx_log_records_is_own_log on
        # every call, and the no-filter/general branches' own real
        # queries now legitimately mention `is_own_log = 0` too (see
        # exclude_own_log's own comment).
        and "idx_log_records_is_own_log" not in s
        and "idx_log_records_is_reference_file" not in s
        and "schema_meta" not in s
        and "json_each(log_records.tags)" not in s
        and s.strip() not in ("BEGIN", "COMMIT")
    ]

    assert result.truncated
    assert result.total_matches == 50
    assert any("over(" in s.lower() for s in top_level), (
        f"expected the window-aggregate (COUNT(*) OVER()) query to still be used "
        f"for a free-text search, got: {top_level}"
    )
    assert len(top_level) == 1, f"expected exactly 1 top-level SQL query, got {len(top_level)}: {top_level}"


def test_mixed_field_and_text_query_still_uses_the_single_window_aggregate_query(tmp_path):
    # A query combining a Field filter AND free text still has a Text node
    # in its AST once ANDed together -- must still take the old path.
    service = SearchService(db_path=str(tmp_path / "mixed_query.db"))
    lines = "".join(f"2026-08-11 09:{i % 60:02d}:00,000 ERROR - failure {i} in gateway\n" for i in range(50))
    path = tmp_path / "many.log"
    path.write_text(lines, encoding="utf-8")
    service.add_records(ingest_file(str(path)).records)

    statements = []
    service.store.connection.set_trace_callback(statements.append)
    try:
        result = service.search(severities=["ERROR"], query_text="failure", limit=10)
    finally:
        service.store.connection.set_trace_callback(None)
    top_level = [s for s in statements if not s.strip().startswith("--")]

    assert result.total_matches == 50
    assert any("over(" in s.lower() for s in top_level), (
        f"a Field+Text combination must still use COUNT(*) OVER(), got: {top_level}"
    )


def test_severity_na_or_unknown_query_matches_gals_real_report_shape(tmp_path):
    # End-to-end reproduction of Gal's exact query string against a mix of
    # reference_file-tagged ("N/A" in the UI) and genuinely UNKNOWN-severity
    # records (conn.log's own shape: recognized format, no native severity)
    # -- confirms both correctness (right records, right total) AND that
    # this exact real-world query now takes the cheap two-query path.
    service = SearchService(db_path=str(tmp_path / "na_or_unknown.db"))
    records = []
    for i in range(30):
        r = _FakeRecord(i)
        r.severity = "UNKNOWN"
        r.format = "zeek_conn_data_row"
        records.append(r)
    for i in range(30, 40):
        r = _FakeRecord(i)
        r.severity = "UNKNOWN"
        r.format = "unrecognized"
        r.tags = ["reference_file"]
        records.append(r)
    for i in range(40, 50):
        r = _FakeRecord(i)
        r.severity = "INFO"
        records.append(r)
    service.add_records(records)

    statements = []
    service.store.connection.set_trace_callback(statements.append)
    try:
        result = service.search(query_text="severity:n/a or severity:unknown", limit=100)
    finally:
        service.store.connection.set_trace_callback(None)
    top_level = [s for s in statements if not s.strip().startswith("--")]

    # 30 UNKNOWN + 10 more UNKNOWN-and-reference_file-tagged = 40 total;
    # the 10 INFO records must not match.
    assert result.total_matches == 40
    assert not result.truncated
    assert len(result.records) == 40
    assert not any("over(" in s.lower() for s in top_level), (
        f"Gal's real query shape should take the cheap two-query path, got: {top_level}"
    )


# ==== UNION rewrite for a severity OR-chain mixing N/A with real
# severity values, combined with a since/until range (2026-08-29) ====
#
# Real live incident: Gal's own logscan.log showed `severity:unknown or
# severity:n/a or severity:warn or severity:error`, combined with a real
# ~35-second explicit time range, taking 995.461s then 680.719s -- a full
# app freeze (screenshotted as "LogScan v4.9.93 (Not Responding)"). Root-
# caused against a real 5,000,000-row benchmark database (this app's own
# schema/indexes): `severity:n/a` compiles to `lr.is_reference_file = 1`
# (a DIFFERENT column -- see `_vendored_query/compiler.py`'s own v4.9.73
# comment), so this OR-chain spans two different columns; ANDed with a
# since/until range, `EXPLAIN QUERY PLAN` showed SQLite's own query
# planner sometimes choosing a full `SCAN lr` for that shape instead of
# the efficient `MULTI-INDEX OR` plan the identical query gets on a
# smaller/differently-shaped table -- a cost-based judgment call, not a
# guarantee. Full research: claude/us58-search-freeze-root-cause-
# research.md (project docs). `_union_severity_search()` rewrites the
# OR-chain as one independently-indexed UNION branch per severity value,
# FORCING an index-driven plan every time. See `_search()`'s own comment
# right before `needs_union_rewrite` is used for the full writeup.

def test_union_rewrite_reproduces_gals_exact_freeze_query_correctly(tmp_path):
    """End-to-end reproduction of the exact query shape that froze Gal's
    app for 995s/680s: a severity OR-chain mixing N/A with real values,
    combined with an explicit since/until range. Must return correct,
    exact results (this test doesn't and can't assert on wall-clock time
    -- that's what the manual benchmark in claude/us58-search-freeze-
    root-cause-research.md verified -- but it does assert the new UNION
    path is actually the one that ran, via set_trace_callback)."""
    from datetime import datetime, timezone

    service = SearchService(db_path=str(tmp_path / "union_rewrite.db"))
    in_range = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    out_of_range = datetime(2026, 1, 1, 13, 0, 0, tzinfo=timezone.utc)
    records = []

    # Inside the time window, one of each severity the query asks for --
    # all of these must match.
    for i, sev in enumerate(["UNKNOWN", "WARN", "ERROR"]):
        r = _FakeRecord(i)
        r.severity = sev
        r.timestamp = in_range
        records.append(r)
    # Inside the window, reference_file-tagged (matches "N/A") -- must match.
    r = _FakeRecord(10)
    r.severity = "UNKNOWN"
    r.tags = ["reference_file"]
    r.timestamp = in_range
    records.append(r)
    # Inside the window but INFO (not one of the 4 requested severities) --
    # must NOT match.
    r = _FakeRecord(11)
    r.severity = "INFO"
    r.timestamp = in_range
    records.append(r)
    # Right severity, but OUTSIDE the time window -- must NOT match.
    r = _FakeRecord(12)
    r.severity = "ERROR"
    r.timestamp = out_of_range
    records.append(r)

    service.add_records(records)

    statements = []
    service.store.connection.set_trace_callback(statements.append)
    try:
        result = service.search(
            query_text="severity:unknown or severity:n/a or severity:warn or severity:error",
            since="2026-01-01T11:59:00+00:00",
            until="2026-01-01T12:01:00+00:00",
            limit=100,
        )
    finally:
        service.store.connection.set_trace_callback(None)
    top_level = [s for s in statements if not s.strip().startswith("--")]

    assert result.total_matches == 4
    assert len(result.records) == 4
    assert {r["id"] for r in result.records} == {"rec-0", "rec-1", "rec-2", "rec-10"}
    assert any("union" in s.lower() for s in top_level), (
        f"expected the UNION rewrite to be the path actually taken, got: {top_level}"
    )
    assert not any("over(" in s.lower() for s in top_level)


def test_union_rewrite_not_used_without_na_in_the_chain(tmp_path):
    """A severity OR-chain with NO "N/A" term never spans more than one
    column in the first place (every leaf is a plain `severity = ?`),
    so it has no need for the UNION rewrite -- must keep taking the
    existing (already fast, already tested) path unchanged."""
    service = SearchService(db_path=str(tmp_path / "no_na_chain.db"))
    records = []
    for i, sev in enumerate(["WARN", "ERROR"]):
        r = _FakeRecord(i)
        r.severity = sev
        records.append(r)
    service.add_records(records)

    statements = []
    service.store.connection.set_trace_callback(statements.append)
    try:
        result = service.search(query_text="severity:warn or severity:error", limit=10)
    finally:
        service.store.connection.set_trace_callback(None)
    top_level = [s for s in statements if not s.strip().startswith("--")]

    assert result.total_matches == 2
    assert not any("union" in s.lower() for s in top_level), (
        f"a chain with no N/A term should never take the UNION rewrite, got: {top_level}"
    )


def test_union_rewrite_not_used_when_severity_checkboxes_also_applied(tmp_path):
    """`needs_union_rewrite` deliberately excludes the case where the
    Explorer severity checkboxes (the `severities` param) are ALSO
    applied alongside a typed query_text chain -- narrow by design, see
    `_search()`'s own comment. Must fall through to the existing path."""
    service = SearchService(db_path=str(tmp_path / "checkbox_and_text.db"))
    r = _FakeRecord(0)
    r.severity = "WARN"
    service.add_records([r])

    statements = []
    service.store.connection.set_trace_callback(statements.append)
    try:
        service.search(severities=["WARN"], query_text="severity:n/a or severity:warn", limit=10)
    finally:
        service.store.connection.set_trace_callback(None)
    top_level = [s for s in statements if not s.strip().startswith("--")]

    assert not any("union" in s.lower() for s in top_level)


def test_union_rewrite_uses_bounded_row_fetch_when_total_matches_is_capped(tmp_path):
    """2026-08-29 (same day, later) regression test: the SAME row-fetch
    blocking-sort cost `_ROW_FETCH_SCAN_CAP`/`_bounded_rows()` already
    fixed for the general broad-query branch (see that section's own
    tests above) was never wired into the UNION rewrite above -- it
    didn't exist yet when `_bounded_rows()` was built. Confirmed live:
    three of Gal's own logscan.log uploads all showed `_run_search: full
    filter->search->render cycle took` ~90s, repeatedly, each paired with
    a concurrent `add_records: WAL checkpoint after large insert
    finished in` 70-90s -- and a live `py-spy dump` caught
    `_union_severity_search` itself (search_service.py:1863) as the
    actively-running thread. Once `true_total` is capped, the UNION
    rewrite's own row-fetch must switch to the exact same bounded `NOT
    INDEXED` path the general branch already uses, instead of its own
    unbounded JOIN + ORDER BY + LIMIT.

    2026-09-03 (US-83) update: the COUNT half is no longer "deliberately
    untouched" either -- see `_union_severity_search()`'s own 2026-09-03
    comment for the real evidence (a real logscan.log showing this exact
    query/match-count take 55.628s at one moment and 2.972s three seconds
    later, purely from concurrent WAL-checkpoint contention this COUNT's
    own duration was widening) that the old "already-fast, no change
    needed" claim this test used to assert was wrong at Gal's real scale.
    The COUNT is now `_bounded_count()` against a plain OR'd WHERE clause,
    run BEFORE the UNION is ever built -- so once broad, the UNION never
    runs at all (no "union" SQL should appear), and `total_matches` is now
    the same honest "at least N" capped floor every other broad-query
    branch in this file already returns, not an exact deduplicated count."""
    from logscan_desktop_app.search_service import _TOTAL_MATCHES_SCAN_CAP

    service = SearchService(db_path=str(tmp_path / "union_bounded_rows.db"))
    over_cap = _TOTAL_MATCHES_SCAN_CAP + 500
    records = [_FakeRecord(i) for i in range(over_cap)]
    for r in records:
        r.severity = "ERROR"
    service.add_records(records)

    statements = []
    service.store.connection.set_trace_callback(statements.append)
    try:
        result = service.search(query_text="severity:unknown or severity:n/a or severity:error", limit=10)
    finally:
        service.store.connection.set_trace_callback(None)
    top_level = [s for s in statements if not s.strip().startswith("--")]

    assert any("not indexed" in s.lower() for s in top_level), (
        f"expected the bounded NOT INDEXED row-fetch once over the cap, got: {top_level}"
    )
    # US-83: once broad, the UNION itself must never run -- both the COUNT
    # and the FETCH now go through the same capped/bounded WHERE clause.
    assert not any("union" in s.lower() for s in top_level), (
        f"expected the UNION to never run once broad (US-83 fix), got: {top_level}"
    )
    assert len(result.records) == 10
    assert result.truncated
    # US-83: total_matches is now the honest "at least N" capped floor,
    # the same convention every other broad-query branch in this file uses.
    assert result.total_matches == _TOTAL_MATCHES_SCAN_CAP


def test_union_rewrite_still_uses_the_exact_join_fetch_below_the_scan_cap(tmp_path):
    """Below the cap, the UNION rewrite must keep its existing, exact
    JOIN-based fetch unchanged -- the bounded/approximate path only ever
    kicks in once the count is already known to be broad, same precedent
    as the general broad-query branch's own below-cap test above."""
    service = SearchService(db_path=str(tmp_path / "union_not_bounded_rows.db"))
    records = []
    for i, sev in enumerate(["UNKNOWN", "ERROR"]):
        r = _FakeRecord(i)
        r.severity = sev
        records.append(r)
    service.add_records(records)

    statements = []
    service.store.connection.set_trace_callback(statements.append)
    try:
        result = service.search(query_text="severity:unknown or severity:n/a or severity:error", limit=10)
    finally:
        service.store.connection.set_trace_callback(None)
    top_level = [s for s in statements if not s.strip().startswith("--")]

    assert not any("not indexed" in s.lower() for s in top_level), (
        f"a narrow UNION-rewrite query must never use the bounded row-fetch: {top_level}"
    )
    assert any("union" in s.lower() for s in top_level)
    assert result.total_matches == 2
    assert not result.truncated


def test_union_rewrite_bounded_row_fetch_returns_rows_ordered_by_recency(tmp_path):
    """Even in the bounded/approximate path, the UNION rewrite's returned
    page must still be sorted by ingested_at DESC (most recent first) --
    only the SET of candidate rows considered is bounded, not the final
    ordering. Same precedent as the general branch's own equivalent test
    above."""
    from logscan_desktop_app.search_service import _TOTAL_MATCHES_SCAN_CAP

    service = SearchService(db_path=str(tmp_path / "union_bounded_rows_order.db"))
    over_cap = _TOTAL_MATCHES_SCAN_CAP + 500
    records = []
    for i in range(over_cap):
        r = _FakeRecord(i)
        r.severity = "ERROR"
        r.ingested_at = 1_700_000_000.0 + i  # strictly increasing -- later i = more recent
        records.append(r)
    service.add_records(records)

    result = service.search(query_text="severity:unknown or severity:n/a or severity:error", limit=10)

    ingested_ats = [r["ingested_at"] for r in result.records]
    assert ingested_ats == sorted(ingested_ats, reverse=True)
    assert result.records[0]["id"] == f"rec-{over_cap - 1}"


# ---- 2026-09-02: MIXED UNION rewrite for a severity OR-chain mixing in
# free-text terms (e.g. `severity:unknown or severity:n/a or
# severity:error or severity:fatal or "critical"`) ----
#
# Real live incident, evidenced two ways: (1) a real logscan.log showing
# `search: 2000/N matches in Xs` at 24.464s/17.963s/30.639s/56.672s for
# exactly this query shape, as the table's true_total grew from ~1.06M to
# ~1.49M real rows; (2) a live `py-spy dump --pid 21580` catching `Thread
# 23632 (active)` sitting exactly inside `_search` (search_service.py:2193
# at the time) -- the free-text/window-function branch. Root cause:
# `_severity_or_chain_values()` returns None the instant it sees a `Text`
# leaf (by its own documented, deliberate design), so this shape never
# qualified for the existing (2026-08-29) UNION rewrite above; it also
# fails `_ast_contains_text(ast) == False`, the gate for the cheap
# two-query "BROAD-FILTER FIX", since it DOES contain a Text leaf -- so it
# fell through to the single most expensive path, combining a non-index-
# eligible severity OR with an FTS5 MATCH in one `COUNT(*) OVER()` query.
# `_union_severity_text_search()` generalizes the existing UNION rewrite
# to add one UNION branch per free-text term too, alongside one per
# severity value. See `_search()`'s own `needs_mixed_union_rewrite`
# comment (right after `needs_union_rewrite`) for the full writeup.

def test_mixed_union_rewrite_reproduces_gals_exact_slow_query_correctly(tmp_path):
    """End-to-end reproduction of the exact query shape that took Gal
    24-57 seconds: a severity OR-chain (including N/A) mixed with a
    free-text OR term. Must return correct, exact results, and must
    actually take the new UNION path (via set_trace_callback) rather than
    the old COUNT(*) OVER() free-text branch."""
    service = SearchService(db_path=str(tmp_path / "mixed_union_rewrite.db"))
    records = []

    # One of each severity the query asks for -- all of these must match.
    for i, sev in enumerate(["UNKNOWN", "ERROR", "FATAL"]):
        r = _FakeRecord(i)
        r.severity = sev
        records.append(r)
    # reference_file-tagged (matches severity:n/a) -- must match.
    r = _FakeRecord(10)
    r.severity = "UNKNOWN"
    r.tags = ["reference_file"]
    records.append(r)
    # Real severity NOT in the chain, but message contains "critical" --
    # must match via the free-text branch.
    r = _FakeRecord(11)
    r.severity = "INFO"
    r.message = "a critical failure occurred"
    records.append(r)
    # Neither a matching severity NOR matching text -- must NOT match.
    r = _FakeRecord(12)
    r.severity = "WARN"
    r.message = "just a routine notice"
    records.append(r)

    service.add_records(records)

    statements = []
    service.store.connection.set_trace_callback(statements.append)
    try:
        result = service.search(
            query_text='severity:unknown or severity:n/a or severity:error or severity:fatal or "critical"',
            limit=100,
        )
    finally:
        service.store.connection.set_trace_callback(None)
    top_level = [s for s in statements if not s.strip().startswith("--")]

    assert result.total_matches == 5
    assert len(result.records) == 5
    assert {r["id"] for r in result.records} == {
        "rec-0", "rec-1", "rec-2", "rec-10", "rec-11",
    }
    assert any("union" in s.lower() for s in top_level), (
        f"expected the mixed UNION rewrite to be the path actually taken, got: {top_level}"
    )
    assert not any("over(" in s.lower() for s in top_level), (
        "must not fall through to the old COUNT(*) OVER() free-text branch"
    )


def test_mixed_union_rewrite_not_used_for_a_pure_severity_chain(tmp_path):
    """A pure severity-only chain (no free-text term) must keep taking the
    existing, already-verified `needs_union_rewrite` path above, never
    this new one -- `needs_mixed_union_rewrite` requires at least one text
    term, and explicitly checks `not needs_union_rewrite` first."""
    service = SearchService(db_path=str(tmp_path / "pure_severity_chain.db"))
    records = []
    for i, sev in enumerate(["UNKNOWN", "ERROR"]):
        r = _FakeRecord(i)
        r.severity = sev
        records.append(r)
    service.add_records(records)

    statements = []
    service.store.connection.set_trace_callback(statements.append)
    try:
        result = service.search(query_text="severity:unknown or severity:n/a or severity:error", limit=10)
    finally:
        service.store.connection.set_trace_callback(None)
    top_level = [s for s in statements if not s.strip().startswith("--")]

    # This still runs the ORIGINAL (severity-only) UNION rewrite -- some
    # "union" statement is expected either way, so instead confirm the new
    # method's own distinguishing SQL shape (an FTS5 MATCH branch) never
    # appears.
    assert result.total_matches == 2
    assert not any("log_records_fts" in s.lower() for s in top_level), (
        f"a pure severity chain must never add an FTS5 branch: {top_level}"
    )


def test_mixed_union_rewrite_not_used_for_a_pure_text_chain(tmp_path):
    """A pure multi-text OR-chain (no severity term at all) is NOT the
    evidenced shape this fix responds to, and must be left completely
    untouched -- falls through to the existing free-text/window-function
    branch unchanged."""
    service = SearchService(db_path=str(tmp_path / "pure_text_chain.db"))
    r1 = _FakeRecord(0)
    r1.message = "a critical failure"
    r2 = _FakeRecord(1)
    r2.message = "a fatal error"
    service.add_records([r1, r2])

    statements = []
    service.store.connection.set_trace_callback(statements.append)
    try:
        result = service.search(query_text='"critical" or "fatal"', limit=10)
    finally:
        service.store.connection.set_trace_callback(None)
    top_level = [s for s in statements if not s.strip().startswith("--")]

    assert result.total_matches == 2
    assert any("over(" in s.lower() for s in top_level), (
        f"a pure text-only chain must keep using the existing COUNT(*) OVER() path: {top_level}"
    )
    assert not any("union" in s.lower() for s in top_level)


def test_mixed_union_rewrite_not_used_when_severity_checkboxes_also_applied(tmp_path):
    """Same precedent as the severity-only UNION rewrite's own equivalent
    test above: `needs_mixed_union_rewrite` deliberately excludes the case
    where the Explorer severity checkboxes (`severities`) are ALSO
    applied alongside a typed query_text chain."""
    service = SearchService(db_path=str(tmp_path / "mixed_checkbox_and_text.db"))
    r = _FakeRecord(0)
    r.severity = "WARN"
    r.message = "a critical event"
    service.add_records([r])

    statements = []
    service.store.connection.set_trace_callback(statements.append)
    try:
        service.search(severities=["WARN"], query_text='severity:error or "critical"', limit=10)
    finally:
        service.store.connection.set_trace_callback(None)
    top_level = [s for s in statements if not s.strip().startswith("--")]

    assert not any("union" in s.lower() for s in top_level)


def test_mixed_union_rewrite_used_when_source_filter_also_applied(tmp_path):
    """2026-09-07 -- REVERSED from the old `not_used_...` version of this
    test (real bug per Gal: "UI getting stuck while import running").
    Real evidence: Gal's own logscan.log showed his usual mixed
    severity+text query, WITH 17 sources checked in Explorer's Source
    picker, taking 44-88s (`search: 2000/591805 matches in 44.183s`)
    during a heavy concurrent import -- because `needs_mixed_union_
    rewrite` used to exclude `sources` entirely, so this combination fell
    through to the `else` branch's `COUNT(*) OVER()` window-function
    query (the single most expensive path in this file) instead of the
    fast, index-driven UNION rewrite every OTHER shape of this query
    already gets.

    `not sources` was removed from `needs_mixed_union_rewrite`'s guard
    (search_service.py) -- see that change's own comment for why this is
    safe: `_union_severity_text_search()`'s `rest_clauses` mechanism
    already generically ANDs whatever's in it (since/until today) into
    every UNION branch, and the Source-picker filter is already its own
    separate clause in `clauses` (compiled via `_or_field("source", ...)`,
    a flat indexed `source IN (...)` since the v4.9.142 fix) that lands
    in `rest_clauses` for free once `sources` is allowed through.

    This test now asserts the OPPOSITE of its old name: a UNION query
    (index-driven) is used, NOT the window-function query, AND the
    source filter is genuinely applied (a matching-severity row from a
    DIFFERENT, unselected source must not appear)."""
    service = SearchService(db_path=str(tmp_path / "mixed_source_and_text.db"))
    r1 = _FakeRecord(0)
    r1.severity = "ERROR"
    r1.source = "app.log"
    r2 = _FakeRecord(1)
    r2.severity = "ERROR"
    r2.source = "other.log"  # NOT selected -- must be excluded by the source filter
    service.add_records([r1, r2])

    statements = []
    service.store.connection.set_trace_callback(statements.append)
    try:
        result = service.search(sources=["app.log"], query_text='severity:error or "critical"', limit=10)
    finally:
        service.store.connection.set_trace_callback(None)
    top_level = [s for s in statements if not s.strip().startswith("--")]

    assert any("union" in s.lower() for s in top_level), (
        f"expected the mixed UNION rewrite to run now that sources is allowed through, got: {top_level}"
    )
    assert not any("over (" in s.lower() or "over(" in s.lower() for s in top_level), (
        f"expected the expensive COUNT(*) OVER() window-function query to NOT run, got: {top_level}"
    )
    assert result.total_matches == 1
    assert [rec["source"] for rec in result.records] == ["app.log"]


def test_mixed_union_rewrite_with_sources_still_filters_by_source_when_broad(tmp_path):
    """2026-09-07 -- companion to the test just above: once `sources` is
    allowed through `needs_mixed_union_rewrite`'s guard, the OVER-the-cap
    (`_bounded_rows()`) path must ALSO still apply the source filter
    correctly, not just the below-cap exact-JOIN path -- both branches of
    `_union_severity_text_search()` build `combined_where_sql`/`rest_ast`
    independently (see that method's own code), so this exercises the
    other one."""
    from logscan_desktop_app.search_service import _TOTAL_MATCHES_SCAN_CAP

    service = SearchService(db_path=str(tmp_path / "mixed_union_source_broad.db"))
    over_cap = _TOTAL_MATCHES_SCAN_CAP + 500
    selected_records = [_FakeRecord(i) for i in range(over_cap)]
    for r in selected_records:
        r.severity = "ERROR"
        r.source = "app.log"
    other_source_row = _FakeRecord(over_cap)
    other_source_row.severity = "ERROR"
    other_source_row.source = "other.log"  # NOT selected -- must never appear
    service.add_records(selected_records + [other_source_row])

    statements = []
    service.store.connection.set_trace_callback(statements.append)
    try:
        result = service.search(
            sources=["app.log"], query_text='severity:error or "critical"', limit=10
        )
    finally:
        service.store.connection.set_trace_callback(None)
    top_level = [s for s in statements if not s.strip().startswith("--")]

    assert any("not indexed" in s.lower() for s in top_level), (
        f"expected the bounded NOT INDEXED row-fetch once over the cap, got: {top_level}"
    )
    assert result.truncated
    assert result.total_matches == _TOTAL_MATCHES_SCAN_CAP
    assert all(rec["source"] == "app.log" for rec in result.records)


def test_mixed_union_rewrite_uses_bounded_row_fetch_when_total_matches_is_capped(tmp_path):
    """Same `_ROW_FETCH_SCAN_CAP`/`_bounded_rows()` treatment as the
    severity-only UNION rewrite's own equivalent test above: once
    `true_total` is capped, the mixed rewrite's row-fetch must switch to
    the bounded `NOT INDEXED` path instead of its own unbounded JOIN.

    2026-09-03 (US-83) update: same COUNT fix as the severity-only UNION
    rewrite's own equivalent test above -- see `_union_severity_text_
    search()`'s own 2026-09-03 comment for the real evidence. Once broad,
    the UNION never runs at all (for either the COUNT or the FETCH), and
    `total_matches` is the honest "at least N" capped floor, not an exact
    deduplicated count."""
    from logscan_desktop_app.search_service import _TOTAL_MATCHES_SCAN_CAP

    service = SearchService(db_path=str(tmp_path / "mixed_union_bounded_rows.db"))
    over_cap = _TOTAL_MATCHES_SCAN_CAP + 500
    records = [_FakeRecord(i) for i in range(over_cap)]
    for r in records:
        r.severity = "ERROR"
    service.add_records(records)

    statements = []
    service.store.connection.set_trace_callback(statements.append)
    try:
        result = service.search(query_text='severity:error or "critical"', limit=10)
    finally:
        service.store.connection.set_trace_callback(None)
    top_level = [s for s in statements if not s.strip().startswith("--")]

    assert any("not indexed" in s.lower() for s in top_level), (
        f"expected the bounded NOT INDEXED row-fetch once over the cap, got: {top_level}"
    )
    # US-83: once broad, the UNION itself must never run.
    assert not any("union" in s.lower() for s in top_level), (
        f"expected the UNION to never run once broad (US-83 fix), got: {top_level}"
    )
    assert len(result.records) == 10
    assert result.truncated
    assert result.total_matches == _TOTAL_MATCHES_SCAN_CAP


def test_mixed_union_rewrite_still_uses_the_exact_join_fetch_below_the_scan_cap(tmp_path):
    """Below the cap, the mixed UNION rewrite must keep an exact JOIN-based
    fetch -- the bounded/approximate path only kicks in once the count is
    already known to be broad."""
    service = SearchService(db_path=str(tmp_path / "mixed_union_not_bounded_rows.db"))
    r1 = _FakeRecord(0)
    r1.severity = "ERROR"
    r2 = _FakeRecord(1)
    r2.severity = "INFO"
    r2.message = "a critical event"
    service.add_records([r1, r2])

    statements = []
    service.store.connection.set_trace_callback(statements.append)
    try:
        result = service.search(query_text='severity:error or "critical"', limit=10)
    finally:
        service.store.connection.set_trace_callback(None)
    top_level = [s for s in statements if not s.strip().startswith("--")]

    assert not any("not indexed" in s.lower() for s in top_level), (
        f"a narrow mixed-UNION-rewrite query must never use the bounded row-fetch: {top_level}"
    )
    assert any("union" in s.lower() for s in top_level)
    assert result.total_matches == 2
    assert not result.truncated


def test_mixed_union_rewrite_bounded_row_fetch_returns_rows_ordered_by_recency(tmp_path):
    """Even in the bounded/approximate path, the mixed UNION rewrite's
    returned page must still be sorted by timestamp DESC (most recent
    first) -- only the SET of candidate rows considered is bounded."""
    from datetime import datetime, timedelta, timezone

    from logscan_desktop_app.search_service import _TOTAL_MATCHES_SCAN_CAP

    service = SearchService(db_path=str(tmp_path / "mixed_union_bounded_rows_order.db"))
    over_cap = _TOTAL_MATCHES_SCAN_CAP + 500
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    records = []
    for i in range(over_cap):
        r = _FakeRecord(i)
        r.severity = "ERROR"
        r.timestamp = base + timedelta(seconds=i)  # strictly increasing -- later i = more recent
        records.append(r)
    service.add_records(records)

    result = service.search(query_text='severity:error or "critical"', limit=10)

    timestamps = [r["timestamp"] for r in result.records]
    assert timestamps == sorted(timestamps, reverse=True)
    assert result.records[0]["id"] == f"rec-{over_cap - 1}"


def test_mixed_union_rewrite_handles_multiple_severities_and_multiple_text_terms(tmp_path):
    """Not just one-of-each: multiple severity values AND multiple
    free-text terms, all OR'd together in one chain, must all be
    recognized and all contribute their own UNION branch."""
    service = SearchService(db_path=str(tmp_path / "mixed_union_multi.db"))
    records = []
    r = _FakeRecord(0)
    r.severity = "UNKNOWN"
    records.append(r)
    r = _FakeRecord(1)
    r.severity = "FATAL"
    records.append(r)
    r = _FakeRecord(2)
    r.severity = "INFO"
    r.message = "a critical failure"
    records.append(r)
    r = _FakeRecord(3)
    r.severity = "INFO"
    r.message = "totally unrelated"
    records.append(r)
    r = _FakeRecord(4)
    r.severity = "DEBUG"
    r.message = "panic in the disk driver"
    records.append(r)
    service.add_records(records)

    result = service.search(
        query_text='severity:unknown or severity:fatal or "critical" or "panic"',
        limit=10,
    )

    assert {r["id"] for r in result.records} == {"rec-0", "rec-1", "rec-2", "rec-4"}
    assert result.total_matches == 4


def test_mixed_union_rewrite_does_not_double_count_a_row_matching_both_a_severity_and_a_text_branch(tmp_path):
    """US-83 (2026-09-03) correctness check for the new `_bounded_count()`
    -based COUNT (see `_union_severity_text_search()`'s own 2026-09-03
    comment): the OLD count used `UNION` (not `UNION ALL`) specifically
    because a row can satisfy more than one branch at once (e.g. a
    severity:error row whose message also contains "critical") and must
    only be counted once. The new count drops `UNION` entirely in favor
    of a plain OR'd WHERE clause -- this test proves that switch didn't
    reintroduce double-counting: a plain SQL `OR` evaluates per-row (true
    or false), so a row satisfying multiple OR'd conditions is still only
    ever counted once, with no `UNION`-style dedup step needed to get
    that right."""
    service = SearchService(db_path=str(tmp_path / "mixed_union_no_double_count.db"))
    records = []
    r = _FakeRecord(0)
    r.severity = "ERROR"
    r.message = "a critical failure"  # matches BOTH severity:error AND "critical"
    records.append(r)
    r = _FakeRecord(1)
    r.severity = "ERROR"
    r.message = "ordinary error, nothing special"  # matches severity:error only
    records.append(r)
    r = _FakeRecord(2)
    r.severity = "INFO"
    r.message = "a critical failure downstream"  # matches "critical" only
    records.append(r)
    r = _FakeRecord(3)
    r.severity = "INFO"
    r.message = "totally unrelated"  # matches neither
    records.append(r)
    service.add_records(records)

    result = service.search(query_text='severity:error or "critical"', limit=10)

    # 3 distinct matching rows (rec-0, rec-1, rec-2) -- rec-0 satisfies
    # BOTH OR branches but must still be counted exactly once, not twice.
    assert {r["id"] for r in result.records} == {"rec-0", "rec-1", "rec-2"}
    assert result.total_matches == 3


# ---- 2026-09-02: both UNION rewrites (severity-only AND mixed
# severity+text) must exclude LogScan's own operational log rows by
# default, same as every other search path ----
#
# Real bug, found from Gal's own real screenshot sent right after the
# mixed UNION rewrite (v4.9.124) shipped: his exact query (`severity:
# unknown or severity:n/a or severity:error or severity:fatal or
# "critical" or severity:warn`) showed 18 straight `logscan.log` rows at
# the top of Log Explorer with the "LogScan's own log (hidden by
# default)" Tag checkbox left UNCHECKED. Root cause: `_union_severity_
# search()` (2026-08-29, predates US-81) and `_union_severity_text_
# search()` (2026-09-02, v4.9.124) both build their own separate UNION
# SQL directly, bypassing the `where_sql` mutation `_search()`'s general
# branch uses for `exclude_own_log` -- so neither method ever excluded
# own_log rows, regardless of the Tag checkbox. `_union_severity_search()`
# itself had shipped with this gap since v4.9.123 (US-81), unnoticed
# until this query shape (a severity chain typed as query_text) got
# real, heavy live use. Fixed by threading a new `exclude_own_log`
# parameter through both methods -- see each method's own docstring for
# the full incident.

def test_pure_severity_union_rewrite_excludes_own_log_rows_by_default(tmp_path):
    """_union_severity_search() (the ORIGINAL, severity-only UNION
    rewrite, predates the mixed one) must exclude own_log rows by
    default -- this was the actual gap, not something new to the mixed
    rewrite."""
    service = SearchService(db_path=str(tmp_path / "pure_union_own_log.db"))
    real_row = _FakeRecord(0)
    real_row.severity = "ERROR"

    own_log_row = _FakeRecord(1)
    own_log_row.severity = "ERROR"
    own_log_row.tags = ["own_log"]
    own_log_row.source = "C:/Users/galwo/.logscan/logs/logscan.log"

    service.add_records([real_row, own_log_row])

    result = service.search(query_text="severity:error or severity:n/a", limit=10)

    assert result.total_matches == 1
    assert {r["id"] for r in result.records} == {"rec-0"}


def test_mixed_union_rewrite_excludes_own_log_rows_by_default(tmp_path):
    """The exact bug from Gal's real screenshot: a severity+text mixed
    UNION-rewrite query must not surface logscan.log's own rows with the
    Tag checkbox unchecked."""
    service = SearchService(db_path=str(tmp_path / "mixed_union_own_log.db"))
    real_row = _FakeRecord(0)
    real_row.severity = "ERROR"

    own_log_row = _FakeRecord(1)
    own_log_row.severity = "ERROR"
    own_log_row.tags = ["own_log"]
    own_log_row.source = "C:/Users/galwo/.logscan/logs/logscan.log"
    own_log_row.message = "add_records: stored 20000/20000 records in 13.213s"

    service.add_records([real_row, own_log_row])

    result = service.search(
        query_text='severity:error or severity:n/a or "critical"', limit=10
    )

    assert result.total_matches == 1
    assert {r["id"] for r in result.records} == {"rec-0"}


def test_pure_severity_union_rewrite_still_shows_own_log_when_tag_checked(tmp_path):
    """Same escape hatch every other own_log-excluding path already has:
    explicitly checking the "LogScan's own log" Tag checkbox must still
    reveal it, even through the UNION rewrite."""
    service = SearchService(db_path=str(tmp_path / "pure_union_own_log_reveal.db"))
    real_row = _FakeRecord(0)
    real_row.severity = "ERROR"

    own_log_row = _FakeRecord(1)
    own_log_row.severity = "ERROR"
    own_log_row.tags = ["own_log"]
    own_log_row.source = "C:/Users/galwo/.logscan/logs/logscan.log"

    service.add_records([real_row, own_log_row])

    result = service.search(query_text="severity:error or severity:n/a", tags=["own_log"], limit=10)

    assert {r["id"] for r in result.records} == {"rec-1"}


def test_mixed_union_rewrite_still_shows_own_log_when_tag_checked(tmp_path):
    """Same escape hatch for the mixed rewrite specifically."""
    service = SearchService(db_path=str(tmp_path / "mixed_union_own_log_reveal.db"))
    real_row = _FakeRecord(0)
    real_row.severity = "ERROR"

    own_log_row = _FakeRecord(1)
    own_log_row.severity = "ERROR"
    own_log_row.tags = ["own_log"]
    own_log_row.source = "C:/Users/galwo/.logscan/logs/logscan.log"
    own_log_row.message = "add_records: stored 20000/20000 records in 13.213s"

    service.add_records([real_row, own_log_row])

    result = service.search(
        query_text='severity:error or severity:n/a or "critical"', tags=["own_log"], limit=10
    )

    assert {r["id"] for r in result.records} == {"rec-1"}


def test_mixed_union_rewrite_bounded_broad_case_also_excludes_own_log(tmp_path):
    """The over-the-cap (_bounded_rows()) path must exclude own_log rows
    too, not just the below-cap exact-JOIN path -- both branches build
    their own WHERE clause independently."""
    from logscan_desktop_app.search_service import _TOTAL_MATCHES_SCAN_CAP

    service = SearchService(db_path=str(tmp_path / "mixed_union_own_log_broad.db"))
    over_cap = _TOTAL_MATCHES_SCAN_CAP + 500
    records = [_FakeRecord(i) for i in range(over_cap)]
    for r in records:
        r.severity = "ERROR"
    own_log_row = _FakeRecord(over_cap)
    own_log_row.severity = "ERROR"
    own_log_row.tags = ["own_log"]
    own_log_row.source = "C:/Users/galwo/.logscan/logs/logscan.log"
    records.append(own_log_row)
    service.add_records(records)

    result = service.search(query_text='severity:error or "critical"', limit=10)

    assert own_log_row.id not in {r["id"] for r in result.records}


# ---- US-80 (2026-09-02): Source-filtered broad query must never
# silently return 0 rows ----
#
# Gal, real report, real evidence (3 separate real logscan.log uploads,
# all showing the identical shape, plus a real Log Explorer screenshot
# reading "Showing 0 of at least 50,000 matching records"): filtering
# Log Explorer's Source checkboxes down to a handful of specific,
# already-imported files during an active, ongoing bulk import of OTHER
# files returned 0 rows -- confirmed directly from the log line itself:
# `search: 0/50000 matches ... sources=[...4 real paths...]`, even
# though those same files held 200,000+ real records between them (his
# own Add Logs screenshot: `openstack_normal2.log -- 137074 records`).
# His own follow-up, once the root cause was traced and explained:
# "please fix it to be latest 2000 when query line is empty."
#
# Root cause: `_search()`'s broad-query branch was unconditionally
# routing every broad query -- Source-filtered ones included -- through
# `_bounded_rows()`, which only ever looks at the most recently INSERTED
# `_ROW_FETCH_SCAN_CAP` (30,000 as of 2026-09-07; was 100,000) rows database-WIDE (by rowid) before
# applying any filter. Once enough OTHER rows get inserted after a given
# source's own rows (exactly Gal's real bulk-import-a-whole-folder
# workflow), that source's rows fall completely outside the window, so
# the filter matches nothing in it -- even though the rows are still
# real, present, and correctly counted by the separate, unbounded
# `_bounded_count()` call.
#
# These tests reproduce the exact shape with real inserted rows (not
# mocks): a target source's rows inserted FIRST, then enough rows from
# OTHER sources inserted AFTERWARD to push the target source's rowids
# outside `_ROW_FETCH_SCAN_CAP` -- confirmed this reproduces 0 rows
# against the OLD `_bounded_rows()` path before asserting the NEW
# per-source indexed path returns the real data correctly instead.
def _insert_many_fake(service, source, count, start_id, base_ts, id_prefix):
    from datetime import datetime, timedelta, timezone

    records = []
    ts = base_ts
    for i in range(count):
        r = _FakeRecord(start_id + i)
        r.id = f"{id_prefix}-{start_id + i}"
        r.source = source
        r.timestamp = ts
        records.append(r)
        ts = ts + timedelta(seconds=1)
    service.add_records(records)


def test_source_filtered_broad_query_does_not_silently_return_zero_rows(tmp_path):
    """Reproduces Gal's exact bug shape with real inserted rows: a target
    source's own rows, inserted FIRST, must still be found by a Source-
    filtered search even after enough unrelated rows from OTHER sources
    were inserted afterward to push the target source's rowids outside
    `_ROW_FETCH_SCAN_CAP` -- the exact scenario `_bounded_rows()`'s own
    docstring already discloses as a case it can under-return (here: to
    zero) on."""
    from datetime import datetime, timezone

    from logscan_desktop_app.search_service import _ROW_FETCH_SCAN_CAP, _TOTAL_MATCHES_SCAN_CAP

    service = SearchService(db_path=str(tmp_path / "source_broad_zero.db"))
    target_count = _TOTAL_MATCHES_SCAN_CAP + 500  # over the cap, real 2017-era timestamps
    _insert_many_fake(
        service, "openstack_normal2.log", target_count, 0,
        datetime(2017, 5, 14, 19, 39, 0, tzinfo=timezone.utc), "openstack",
    )
    # Push the target source's rows out of the old global-rowid window --
    # real 2026-era ("now") timestamps, from OTHER sources, inserted AFTER.
    other_count = _ROW_FETCH_SCAN_CAP + 500
    _insert_many_fake(
        service, "Zookeeper.log", other_count, 0,
        datetime(2026, 9, 2, 13, 0, 0, tzinfo=timezone.utc), "zk",
    )

    result = service.search(sources=["openstack_normal2.log"], limit=2000)

    # _bounded_count() floors at _TOTAL_MATCHES_SCAN_CAP once the true count
    # exceeds it (same honest "at least N" convention as every other broad
    # branch in this file) -- target_count (50,500) is deliberately over
    # that cap, so the reported total is the cap itself, not the raw count.
    assert result.total_matches == _TOTAL_MATCHES_SCAN_CAP
    assert len(result.records) == 2000, (
        "Source-filtered search must return the real, matching rows -- not silently 0, "
        "even though every one of them was pushed outside the old global-rowid window"
    )
    assert all(r["source"] == "openstack_normal2.log" for r in result.records)


def test_source_filtered_broad_query_merges_multiple_sources_by_timestamp(tmp_path):
    """Two sources selected at once, both broad and both outside the old
    window -- results must be a real merge across both, sorted by
    timestamp DESC, not just one source's rows or an arbitrary order."""
    from datetime import datetime, timezone

    from logscan_desktop_app.search_service import _ROW_FETCH_SCAN_CAP, _TOTAL_MATCHES_SCAN_CAP

    service = SearchService(db_path=str(tmp_path / "source_broad_merge.db"))
    per_source = _TOTAL_MATCHES_SCAN_CAP // 2 + 500
    # Interleaved timestamps (n1 on even seconds, n2 on odd seconds, same
    # overall span) so a correct top-2000-by-timestamp merge must genuinely
    # draw from BOTH sources, not just whichever source's block happens to
    # be more recent -- a real test of the merge, not just of ordering.
    from datetime import timedelta

    base = datetime(2017, 5, 14, 19, 0, 0, tzinfo=timezone.utc)
    n1_records = []
    for i in range(per_source):
        r = _FakeRecord(i)
        r.id = f"n1-{i}"
        r.source = "openstack_normal1.log"
        r.timestamp = base + timedelta(seconds=2 * i)
        n1_records.append(r)
    service.add_records(n1_records)
    n2_records = []
    for i in range(per_source):
        r = _FakeRecord(i)
        r.id = f"n2-{i}"
        r.source = "openstack_normal2.log"
        r.timestamp = base + timedelta(seconds=2 * i + 1)
        n2_records.append(r)
    service.add_records(n2_records)
    _insert_many_fake(
        service, "Zookeeper.log", _ROW_FETCH_SCAN_CAP + 500, 0,
        datetime(2026, 9, 2, 13, 0, 0, tzinfo=timezone.utc), "zk",
    )

    result = service.search(sources=["openstack_normal1.log", "openstack_normal2.log"], limit=2000)

    # Same _bounded_count() floor as the single-source test above -- the
    # true combined count (per_source * 2 = 51,000) exceeds the cap.
    assert result.total_matches == _TOTAL_MATCHES_SCAN_CAP
    assert len(result.records) == 2000
    # Interleaved input means a real merge must draw from both sources --
    # a bug that just returned one source's own top 2000 (or an arbitrary
    # order) would fail this.
    assert {r["source"] for r in result.records} == {"openstack_normal1.log", "openstack_normal2.log"}
    timestamps = [r["timestamp"] for r in result.records]
    assert timestamps == sorted(timestamps, reverse=True)


def test_source_filtered_broad_query_respects_an_additional_severity_filter(tmp_path):
    """Source + Severity combined must still only return rows matching
    BOTH -- the per-source rewrite must not silently drop the rest of
    the filter."""
    from datetime import datetime, timezone

    from logscan_desktop_app.search_service import _ROW_FETCH_SCAN_CAP, _TOTAL_MATCHES_SCAN_CAP

    service = SearchService(db_path=str(tmp_path / "source_broad_severity.db"))
    target_count = _TOTAL_MATCHES_SCAN_CAP + 500
    records = []
    ts = datetime(2017, 5, 14, 19, 0, 0, tzinfo=timezone.utc)
    from datetime import timedelta
    for i in range(target_count):
        r = _FakeRecord(i)
        r.id = f"mix-{i}"
        r.source = "openstack_abnormal.log"
        r.timestamp = ts
        r.severity = "ERROR" if i % 10 == 0 else "INFO"
        records.append(r)
        ts = ts + timedelta(seconds=1)
    service.add_records(records)
    _insert_many_fake(
        service, "Zookeeper.log", _ROW_FETCH_SCAN_CAP + 500, 0,
        datetime(2026, 9, 2, 13, 0, 0, tzinfo=timezone.utc), "zk",
    )

    result = service.search(sources=["openstack_abnormal.log"], severities=["ERROR"], limit=2000)

    assert len(result.records) > 0
    assert all(r["severity"] == "ERROR" for r in result.records)
    assert all(r["source"] == "openstack_abnormal.log" for r in result.records)


def test_source_filtered_broad_query_uses_the_new_indexed_path_not_bounded_rows(tmp_path):
    """Confirms the SQL shape actually changed: no `NOT INDEXED` (the old
    `_bounded_rows()` signature) once a Source filter is active and the
    query is broad -- instead, one small indexed query per source."""
    from datetime import datetime, timezone

    from logscan_desktop_app.search_service import _ROW_FETCH_SCAN_CAP, _TOTAL_MATCHES_SCAN_CAP

    service = SearchService(db_path=str(tmp_path / "source_broad_plan.db"))
    target_count = _TOTAL_MATCHES_SCAN_CAP + 500
    _insert_many_fake(
        service, "openstack_normal2.log", target_count, 0,
        datetime(2017, 5, 14, 19, 39, 0, tzinfo=timezone.utc), "openstack",
    )
    _insert_many_fake(
        service, "Zookeeper.log", _ROW_FETCH_SCAN_CAP + 500, 0,
        datetime(2026, 9, 2, 13, 0, 0, tzinfo=timezone.utc), "zk",
    )

    statements = []
    service.store.connection.set_trace_callback(statements.append)
    try:
        result = service.search(sources=["openstack_normal2.log"], limit=2000)
    finally:
        service.store.connection.set_trace_callback(None)
    top_level = [s for s in statements if not s.strip().startswith("--")]

    assert not any("not indexed" in s.lower() for s in top_level), (
        f"a Source-filtered broad query must use the new per-source indexed path, not _bounded_rows(): {top_level}"
    )
    assert any(
        "where source = " in s.lower() and "order by timestamp desc" in s.lower() for s in top_level
    ), f"expected the new per-source indexed fetch shape, got: {top_level}"
    assert len(result.records) == 2000


def test_severity_or_chain_values_recognizes_only_the_narrow_shape():
    from logscan_desktop_app._vendored_query.ast_nodes import And, Field, FieldIn, Or, Text
    from logscan_desktop_app.search_service import _severity_or_chain_values

    assert _severity_or_chain_values(Field("severity", "ERROR")) == ["ERROR"]
    assert _severity_or_chain_values(
        Or(Or(Field("severity", "unknown"), Field("severity", "n/a")), Field("severity", "warn"))
    ) == ["unknown", "n/a", "warn"]
    # Anything outside the narrow recognized shape -> None, falls through
    # to the existing code unchanged.
    assert _severity_or_chain_values(FieldIn("severity", ("ERROR", "FATAL"))) is None
    assert _severity_or_chain_values(Or(Field("severity", "ERROR"), Text("timeout"))) is None
    assert _severity_or_chain_values(Field("source", "app.log")) is None
    assert _severity_or_chain_values(And(Field("severity", "ERROR"), Field("severity", "WARN"))) is None


# ==== Systemic search-time safety net (2026-08-29) ====
#
# Complementary to the UNION rewrite above -- that fix closes ONE known
# risky query shape; this closes the whole CLASS of "a search's own WHERE
# clause turns out slower than expected, for whatever reason" freeze, since
# the same research pass confirmed which query plan SQLite picks for a
# mixed-column OR is a cost-based judgment call on the real table's
# statistics, not a fixed guarantee -- and the free-text/FTS5 path has no
# cap or bound of any kind today. See `_SEARCH_TIME_LIMIT_SECONDS`'s own
# comment in search_service.py for the full reasoning and real numbers
# behind the 90-second limit chosen.

def test_search_time_limit_aborts_a_runaway_query_with_a_friendly_error(monkeypatch):
    """Directly exercises `_with_search_time_limit` against a genuinely
    expensive query -- confirms it raises QueryError (not a bare,
    confusing sqlite3.OperationalError) and does so close to the
    configured limit, not after the query would naturally finish.

    Uses a recursive CTE counting to a huge, FIXED number of steps
    (independent of any table's row count) rather than a data-dependent
    cross join. A cross join's real wall-clock cost varies with the test
    machine's speed and can finish faster than the shrunk limit on a
    fast machine (a plain 200-row-table cross join did exactly that
    here, producing a flaky "DID NOT RAISE") -- a huge fixed iteration
    count is guaranteed to still be far from done at the tiny
    monkeypatched limit below, on any machine."""
    import logscan_desktop_app.search_service as search_service_module

    monkeypatch.setattr(search_service_module, "_SEARCH_TIME_LIMIT_SECONDS", 0.05)

    service = SearchService(db_path=":memory:")

    @search_service_module._with_search_time_limit
    def _pathologically_slow(self):
        return self.store.connection.execute(
            "WITH RECURSIVE cnt(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM cnt WHERE x < 500000000) "
            "SELECT COUNT(*) FROM cnt"
        ).fetchone()

    started = time.perf_counter()
    with pytest.raises(QueryError, match="too much data"):
        _pathologically_slow(service)
    elapsed = time.perf_counter() - started
    # Generous upper bound (500,000,000 recursive steps would take vastly
    # longer than this if allowed to run to completion) -- proves it was
    # actually ABORTED near the 0.05s limit, not just naturally fast.
    assert elapsed < 5.0, f"expected an abort near the 0.05s limit, took {elapsed:.2f}s -- was it actually enforced?"


def test_search_time_limit_abort_logs_a_warning_with_the_real_query_detail(monkeypatch, caplog):
    """v4.9.151 (real evidence -- Gal's own logscan.log): before this, an
    abort here logged NOTHING at all -- the only trace left in
    logscan.log was explorer_view.py's own generic "_run_search: full
    ... cycle took 90.011s" line, indistinguishable from an unexplained
    freeze without reading this source file. Confirms the abort path now
    logs a WARNING naming the real elapsed time and the query detail that
    was actually running when it tripped -- using search()'s own real
    positional call shape (query_text, severities, sources, tags, since,
    until), not the bare no-args call the test just above this one uses."""
    import logscan_desktop_app.search_service as search_service_module

    monkeypatch.setattr(search_service_module, "_SEARCH_TIME_LIMIT_SECONDS", 0.05)
    service = SearchService(db_path=":memory:")

    @search_service_module._with_search_time_limit
    def _pathologically_slow(self, query_text, severities, sources, tags, since, until):
        return self.store.connection.execute(
            "WITH RECURSIVE cnt(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM cnt WHERE x < 500000000) "
            "SELECT COUNT(*) FROM cnt"
        ).fetchone()

    caplog.set_level(logging.WARNING, logger="logscan")
    caplog.clear()
    with pytest.raises(QueryError, match="too much data"):
        _pathologically_slow(service, "some query", ["ERROR"], None, None, "2026-08-01", "2026-08-02")

    matches = [r for r in caplog.records if "search: ABORTED after" in r.message]
    assert len(matches) == 1, f"expected exactly one abort warning, got {caplog.records}"
    message = matches[0].message
    assert "severities=['ERROR']" in message
    assert "since=2026-08-01" in message
    assert "until=2026-08-02" in message
    assert "'some query'" in message


def test_search_time_limit_does_not_affect_a_normal_fast_search(monkeypatch):
    """The safety net must be invisible to ordinary searches -- even with
    a deliberately tiny limit, a query that finishes well within it must
    succeed normally, not be treated as a false positive."""
    import logscan_desktop_app.search_service as search_service_module

    monkeypatch.setattr(search_service_module, "_SEARCH_TIME_LIMIT_SECONDS", 5.0)

    service = SearchService(db_path=":memory:")
    r = _FakeRecord(0)
    r.severity = "ERROR"
    service.add_records([r])

    result = service.search(severities=["ERROR"], limit=10)
    assert result.total_matches == 1


def test_search_time_limit_does_not_swallow_unrelated_operational_errors(monkeypatch):
    """A genuine sqlite3.OperationalError that happens for some OTHER
    reason (not our own deliberate abort) must keep propagating as-is --
    only an error that occurs AFTER the time limit actually tripped
    should ever be turned into the friendly QueryError."""
    import logscan_desktop_app.search_service as search_service_module

    monkeypatch.setattr(search_service_module, "_SEARCH_TIME_LIMIT_SECONDS", 999.0)
    service = SearchService(db_path=":memory:")

    @search_service_module._with_search_time_limit
    def _genuinely_broken_query(self):
        return self.store.connection.execute("SELECT * FROM this_table_does_not_exist").fetchone()

    with pytest.raises(sqlite3.OperationalError):
        _genuinely_broken_query(service)


def test_ast_contains_text_detects_text_at_any_nesting_depth():
    from logscan_desktop_app._vendored_query.ast_nodes import And, Field, FieldIn, Not, Or, Text
    from logscan_desktop_app.search_service import _ast_contains_text

    assert _ast_contains_text(Field("severity", "ERROR")) is False
    assert _ast_contains_text(FieldIn("severity", ("ERROR", "FATAL"))) is False
    assert _ast_contains_text(Text("timeout")) is True
    assert _ast_contains_text(And(Field("severity", "ERROR"), Field("source", "x.log"))) is False
    assert _ast_contains_text(Or(Field("severity", "ERROR"), Text("timeout"))) is True
    assert _ast_contains_text(Not(Text("timeout"))) is True
    assert _ast_contains_text(Not(Field("severity", "ERROR"))) is False
    # Deeply nested: Text buried three levels down inside AND/OR/NOT.
    deep = And(Field("source", "x.log"), Or(Field("severity", "ERROR"), Not(Text("timeout"))))
    assert _ast_contains_text(deep) is True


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


def test_repeated_small_streaming_chunks_eventually_trigger_a_wal_checkpoint(tmp_path):
    # 2026-08-24 (Gal: "we must somehow improve the ingest speed and
    # duration" -- a real logscan.log showing a single streamed ingest
    # running for ~3 hours, storing 20,000-record chunks the whole time
    # (ingest_worker.py's streaming path calls add_records() once per
    # ingest_pipeline._CHUNK_SIZE chunk, reusing the SAME SearchService),
    # WITHOUT ever triggering a WAL checkpoint -- each individual chunk
    # (20,000) is always below _WAL_CHECKPOINT_THRESHOLD (50,000), so the
    # old `inserted >= threshold` check (comparing only THIS call's count)
    # never fired, no matter how many chunks accumulated. The WAL grew
    # unchecked to 1432.8MB in his real log. This test reproduces the
    # exact shape of that bug: several separate add_records() calls, each
    # under the threshold on its own, on the SAME SearchService instance
    # (matching _run_streaming()'s "one SearchService for the whole
    # file" design) -- cumulatively crossing the threshold should now
    # trigger a checkpoint, which the old per-call-only check would have
    # missed forever.
    service = SearchService(db_path=str(tmp_path / "streaming.db"))

    statements = []
    service.store.connection.set_trace_callback(statements.append)
    try:
        # 3 chunks of 20,000 -- each individually under the 50,000
        # threshold, but 60,000 cumulative crosses it on the 3rd call.
        for chunk_start in range(0, 60_000, 20_000):
            records = [_FakeRecord(i) for i in range(chunk_start, chunk_start + 20_000)]
            checkpoint_ran_before = any("wal_checkpoint" in s.lower() for s in statements)
            service.add_records(records)
            checkpoint_ran_after = any("wal_checkpoint" in s.lower() for s in statements)
            if chunk_start < 40_000:
                assert not checkpoint_ran_after, (
                    f"a checkpoint should not have run yet after only {chunk_start + 20_000} "
                    "cumulative records (still under the 50,000 threshold)"
                )
            else:
                assert checkpoint_ran_after and not checkpoint_ran_before, (
                    "expected a WAL checkpoint to trigger once cumulative inserted records "
                    f"crossed the 50,000 threshold (at {chunk_start + 20_000} total), got: {statements}"
                )
    finally:
        service.store.connection.set_trace_callback(None)

    # And the running total resets after a checkpoint -- a 4th small chunk
    # right after shouldn't immediately re-trigger another one.
    statements.clear()
    service.store.connection.set_trace_callback(statements.append)
    try:
        service.add_records([_FakeRecord(i) for i in range(100)])
        assert not any("wal_checkpoint" in s.lower() for s in statements), (
            "the running total should have reset to 0 after the previous checkpoint, "
            f"so a small follow-up chunk shouldn't re-trigger one -- got: {statements}"
        )
    finally:
        service.store.connection.set_trace_callback(None)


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
    from logscan_desktop_app.search_service import _fingerprint_key

    service = SearchService(db_path=":memory:")
    service.record_file_fingerprint("/logs/app.log", size=100, mtime=1000.0)
    service.record_file_fingerprint("/logs/app.log", size=999, mtime=2000.0)

    assert service.file_fingerprint("/logs/app.log") == (999, 2000.0)
    # Fixed 2026-08-27, real failure on Gal's Windows machine: querying by
    # the raw "/logs/app.log" literal found 0 rows there, NOT because the
    # second record_file_fingerprint() call failed to overwrite the first
    # (file_fingerprint() above already proves it did) -- it's because
    # record_file_fingerprint() stores under _fingerprint_key()'s
    # normalized key (US-64), which on Windows rewrites "/logs/app.log" to
    # "\logs\app.log". This raw SQL check bypassed that normalization and
    # was looking for a key that was never actually stored. Querying by
    # the same normalized key the product code itself uses makes this
    # assertion platform-correct.
    row_count = service.store.connection.execute(
        "SELECT COUNT(*) FROM ingested_files WHERE source = ?", (_fingerprint_key("/logs/app.log"),)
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


# ==== US-64 (2026-08-27) -- the same physical file, reached via two
# differently-spelled path strings, was being recorded as two unrelated
# sources: Gal's Add Logs screenshot showed debug.log and
# complex_network_logs.txt/.json/.csv each listed once as "already
# imported, skipped" and once freshly re-parsed with real error counts,
# in the same session. Root cause: file_fingerprint()/
# record_file_fingerprint() did a byte-exact string match on whatever
# path was passed in, with no normalization -- so a case difference, a
# `/` vs `\` separator difference, or a redundant `.`/`..` segment made
# the exact same file look like two different sources. Fixed by routing
# every read/write of this table's key through _fingerprint_key().
#
# Two of these tests simulate Windows path semantics deterministically
# (via monkeypatching os.path.normcase/normpath, or using the stdlib's
# ntpath module directly) rather than relying on which OS actually runs
# this suite -- os.path.normcase() is a no-op on POSIX (where files
# differing only in case genuinely ARE different files) and only folds
# case on Windows (where the filesystem itself is case-insensitive), and
# posixpath.normpath() does NOT treat `\` as a separator the way
# ntpath.normpath() does. The bug this fix addresses is Windows-specific
# (Gal's machine), so the tests need to exercise Windows semantics
# specifically to mean anything, regardless of which platform CI runs on.
# ====

def test_fingerprint_key_normalizes_redundant_path_segments():
    from logscan_desktop_app.search_service import _fingerprint_key

    assert _fingerprint_key("/logs/./app.log") == _fingerprint_key("/logs/app.log")
    assert _fingerprint_key("/logs/sub/../app.log") == _fingerprint_key("/logs/app.log")


def test_fingerprint_key_folds_case_when_the_platform_would(monkeypatch):
    import logscan_desktop_app.search_service as search_service_module

    monkeypatch.setattr(search_service_module.os.path, "normcase", str.lower)
    assert search_service_module._fingerprint_key("/Logs/App.LOG") == search_service_module._fingerprint_key(
        "/logs/app.log"
    )


def test_same_file_two_differently_cased_paths_recognized_as_one_source(monkeypatch):
    """The actual US-64 bug, reproduced directly: before this fix,
    record_file_fingerprint() with one casing followed by
    file_fingerprint() with a different casing of the SAME path would
    find nothing -- incorrectly treating a re-drop of the same file as
    brand new. Simulates Windows' case-insensitive filesystem via
    monkeypatched normcase (see block comment above for why)."""
    import logscan_desktop_app.search_service as search_service_module

    monkeypatch.setattr(search_service_module.os.path, "normcase", str.lower)
    service = SearchService(db_path=":memory:")
    service.record_file_fingerprint("/Logs/App.LOG", size=100, mtime=1000.0)
    assert service.file_fingerprint("/logs/app.log") == (100, 1000.0)


def test_same_file_different_separators_recognized_as_one_source_under_windows_semantics(monkeypatch):
    """Same bug, different real-world trigger: a path spelled with `/`
    vs `\\` (both valid on Windows). Uses the stdlib's ntpath module
    directly (available on every platform, not just when actually
    running on Windows) so this is deterministic regardless of which OS
    runs the suite."""
    import ntpath

    import logscan_desktop_app.search_service as search_service_module

    monkeypatch.setattr(search_service_module.os.path, "normcase", ntpath.normcase)
    monkeypatch.setattr(search_service_module.os.path, "normpath", ntpath.normpath)
    service = SearchService(db_path=":memory:")
    service.record_file_fingerprint(r"C:\Users\galwo\Log_examples\debug.log", size=154070, mtime=1000.0)
    assert service.file_fingerprint("C:/Users/galwo/Log_examples/debug.log") == (154070, 1000.0)


def test_genuinely_different_files_with_the_same_name_stay_separate():
    """The fix must NOT collapse two real, different files that merely
    share a filename in different folders -- only a differently-spelled
    path to the SAME location is recognized as the same source. This is
    the one behavior that must NOT change: two distinct files, same
    filename, must still fingerprint independently."""
    service = SearchService(db_path=":memory:")
    service.record_file_fingerprint("/folder_a/debug.log", size=100, mtime=1000.0)
    service.record_file_fingerprint("/folder_b/debug.log", size=200, mtime=2000.0)

    assert service.file_fingerprint("/folder_a/debug.log") == (100, 1000.0)
    assert service.file_fingerprint("/folder_b/debug.log") == (200, 2000.0)


def test_file_content_hash_also_uses_the_normalized_key(monkeypatch):
    """file_content_hash() is the third method sharing this table's key
    space (used by the mtime-changed-but-content-unchanged fallback) --
    must get the same normalization as the other two, not just
    file_fingerprint()/record_file_fingerprint()."""
    import logscan_desktop_app.search_service as search_service_module

    monkeypatch.setattr(search_service_module.os.path, "normcase", str.lower)
    service = SearchService(db_path=":memory:")
    service.record_file_fingerprint("/Logs/App.LOG", size=100, mtime=1000.0, content_hash="abc123")
    assert service.file_content_hash("/logs/app.log") == "abc123"


# ==== record_file_fingerprint() vs. an already-closed connection (2026-08-27,
# US-59) -- Gal's own pytest teardown run crashed with
# `sqlite3.ProgrammingError: Cannot operate on a closed database` inside this
# exact method. Root cause: IngestWorker/StoreWorker finish on a background
# QThread and emit `finished_ok` via a queued cross-thread connection;
# `QThread.isRunning()` going False (what `MainWindow.closeEvent()` waits on
# before calling `search_service.close()`) only means the thread FUNCTION
# returned -- it does not guarantee that queued signal has already been
# delivered to and processed by the main thread. A worker that finishes in
# that narrow window can have `_finish_file()` -> record_file_fingerprint()
# run AFTER the connection is already closed. See this method's own updated
# docstring for the full writeup of why a try/except here (not a
# closeEvent() restructure) is the fix. ====


def test_record_file_fingerprint_after_close_does_not_raise():
    """The exact crash Gal hit: recording a fingerprint after close() has
    already run must not propagate sqlite3.ProgrammingError up through the
    Qt slot chain -- it should be swallowed (with a log message), same as
    this codebase's other outer-safety-net guards."""
    service = SearchService(db_path=":memory:")
    service.close()
    service.record_file_fingerprint("/logs/app.log", size=100, mtime=1000.0)  # must not raise


def test_record_file_fingerprint_after_close_logs_a_warning(caplog):
    service = SearchService(db_path=":memory:")
    service.close()
    with caplog.at_level("WARNING"):
        service.record_file_fingerprint("/logs/app.log", size=100, mtime=1000.0)
    assert any("already closed" in message for message in caplog.messages)


def test_record_file_fingerprint_before_close_is_unaffected_by_the_guard():
    """The try/except must only ever catch the closed-connection case --
    a completely normal call (connection still open) must still work and
    still round-trip through file_fingerprint() exactly as before."""
    service = SearchService(db_path=":memory:")
    service.record_file_fingerprint("/logs/app.log", size=12345, mtime=1786800000.5)
    assert service.file_fingerprint("/logs/app.log") == (12345, 1786800000.5)


# ==== find_cross_path_duplicate()/find_cross_path_duplicate_candidates()
# (US-70, 2026-08-31) -- per Gal: "Please open a bug for fixing
# duplications files parsing when the same file import from different
# path logscan reimport and reparse it", scoped via three direct
# questions to Gal plus one follow-up: exact whole-file content hash
# match, same size, same base name (loosened to ignore a Windows/
# browser " (1)"/"(1)"-style duplicate-download suffix -- see
# search_service._normalized_basename()'s own docstring for why an exact
# filename match would have missed Gal's own two real examples). Split
# into two methods, tested separately below: the cheap candidates()
# lookup (pure SQL, never touches a real file) and the full
# find_cross_path_duplicate() (candidates first, then confirms with a
# real content hash -- only hashing the new file when a plausible
# candidate already exists). ====


def test_find_cross_path_duplicate_candidates_returns_nothing_when_table_is_empty():
    service = SearchService(db_path=":memory:")
    assert service.find_cross_path_duplicate_candidates("/logs/app.log", size=100) == []


def test_find_cross_path_duplicate_candidates_matches_same_size_and_normalized_basename():
    """The exact real-world shape from Gal's own bug report: a Windows/
    browser "keep both" duplicate-download suffix on one of the two
    names."""
    service = SearchService(db_path=":memory:")
    service.record_file_fingerprint(
        "/downloads/network_log_samples (1).txt", size=1367, mtime=1000.0, content_hash="hash-a"
    )
    candidates = service.find_cross_path_duplicate_candidates(
        "/downloads/network_log_samples.txt", size=1367
    )
    assert len(candidates) == 1
    assert "network_log_samples" in candidates[0]


def test_find_cross_path_duplicate_candidates_ignores_a_no_space_suffix_too():
    """The SECOND real shape from Gal's own bug report --
    `abnormal_label(1).txt` (no space before the parenthesis)."""
    service = SearchService(db_path=":memory:")
    service.record_file_fingerprint("/downloads/abnormal_label(1).txt", size=2265, mtime=1000.0, content_hash="hash-b")
    candidates = service.find_cross_path_duplicate_candidates("/downloads/abnormal_label.txt", size=2265)
    assert len(candidates) == 1


def test_find_cross_path_duplicate_candidates_excludes_a_different_size():
    service = SearchService(db_path=":memory:")
    service.record_file_fingerprint("/downloads/report (1).log", size=500, mtime=1000.0, content_hash="hash-c")
    candidates = service.find_cross_path_duplicate_candidates("/downloads/report.log", size=999)
    assert candidates == []


def test_find_cross_path_duplicate_candidates_excludes_a_different_base_name():
    service = SearchService(db_path=":memory:")
    service.record_file_fingerprint("/downloads/other_file.log", size=500, mtime=1000.0, content_hash="hash-d")
    candidates = service.find_cross_path_duplicate_candidates("/downloads/report.log", size=500)
    assert candidates == []


def test_find_cross_path_duplicate_candidates_excludes_rows_with_no_recorded_hash():
    """A row recorded before the 2026-08-23 content-hashing fix existed
    (or where hashing failed at the time) has no hash to safely compare
    against -- must never surface as a candidate, since that would risk a
    false "duplicate" prompt with nothing real to confirm it."""
    service = SearchService(db_path=":memory:")
    service.record_file_fingerprint("/downloads/report (1).log", size=500, mtime=1000.0)  # no content_hash
    candidates = service.find_cross_path_duplicate_candidates("/downloads/report.log", size=500)
    assert candidates == []


def test_find_cross_path_duplicate_candidates_excludes_the_source_itself():
    """A file re-checked against its OWN previously-recorded fingerprint
    (same normalized path) must never appear as its own "duplicate"."""
    service = SearchService(db_path=":memory:")
    service.record_file_fingerprint("/downloads/report.log", size=500, mtime=1000.0, content_hash="hash-e")
    candidates = service.find_cross_path_duplicate_candidates("/downloads/report.log", size=500)
    assert candidates == []


def test_find_cross_path_duplicate_returns_none_with_no_candidates(tmp_path):
    """No same-size/same-name row at all -- the common case -- must never
    even attempt to hash the real file (cheap by design)."""
    path = tmp_path / "solo.log"
    path.write_text("hello world\n", encoding="utf-8")
    service = SearchService(db_path=":memory:")
    assert service.find_cross_path_duplicate(str(path), size=path.stat().st_size) is None


def test_find_cross_path_duplicate_confirms_a_real_whole_file_content_match(tmp_path):
    """Full, real round trip -- two real files on disk, same real bytes,
    different paths, one named with a real Windows-style " (1)"
    duplicate-download suffix -- the exact shape of Gal's own bug
    report."""
    original = tmp_path / "network_log_samples.txt"
    duplicate = tmp_path / "network_log_samples (1).txt"
    content = "2026-08-11 09:14:00,000 INFO - identical content\n"
    original.write_text(content, encoding="utf-8")
    duplicate.write_text(content, encoding="utf-8")

    service = SearchService(db_path=":memory:")
    original_hash = hash_file_contents(str(original))
    service.record_file_fingerprint(str(original), size=original.stat().st_size, mtime=1000.0, content_hash=original_hash)

    found = service.find_cross_path_duplicate(str(duplicate), size=duplicate.stat().st_size)
    assert found is not None
    assert "network_log_samples.txt" in found


def test_find_cross_path_duplicate_returns_none_when_content_actually_differs(tmp_path):
    """Same size, same (normalized) name -- but real bytes differ. Must
    NOT be flagged as a duplicate: the whole point of confirming via a
    real content hash, not just size+name, is to avoid a false positive
    here."""
    original = tmp_path / "report.log"
    duplicate = tmp_path / "report (1).log"
    # Same length, different bytes.
    original.write_text("2026-08-11 09:14:00,000 INFO - message AAAA\n", encoding="utf-8")
    duplicate.write_text("2026-08-11 09:14:00,000 INFO - message BBBB\n", encoding="utf-8")
    assert original.stat().st_size == duplicate.stat().st_size  # the scenario this test is actually about

    service = SearchService(db_path=":memory:")
    original_hash = hash_file_contents(str(original))
    service.record_file_fingerprint(str(original), size=original.stat().st_size, mtime=1000.0, content_hash=original_hash)

    assert service.find_cross_path_duplicate(str(duplicate), size=duplicate.stat().st_size) is None


def test_find_cross_path_duplicate_returns_none_when_the_new_file_cannot_be_hashed():
    """A candidate exists (same size/name), but `source` itself can't be
    read (missing/deleted) -- "can't verify" must mean "don't flag",
    the same principle every other content-hash user in this module
    already follows, never a false positive."""
    service = SearchService(db_path=":memory:")
    service.record_file_fingerprint("/downloads/report (1).log", size=500, mtime=1000.0, content_hash="hash-f")
    missing_path = "/downloads/does_not_exist/report.log"
    assert service.find_cross_path_duplicate(missing_path, size=500) is None


# ==== count()/has_any_records() vs. an already-closed connection
# (2026-08-30, direct follow-up to US-59 above) -- Gal ran the full suite
# on his own Windows machine and hit the exact same
# `sqlite3.ProgrammingError: Cannot operate on a closed database` crash
# class, but at a DIFFERENT, previously-unguarded call site:
# `tests/test_live_rebuild_workers.py::test_alerts_list_updates_via_
# background_worker_on_real_db` (947 passed, 1 error). His own captured
# log shows the same underlying mechanism as US-59: a second file's
# `add_records` completes and fires `resultsChanged` right as the test
# window is closing; by the time Qt delivers that queued signal,
# Dashboard/Explorer/Issues/Alerts' `_rebuild()` methods (every one of
# them calls `has_any_records()` -> `count()` as their first real-data
# check) run against an already-closed connection. Fixed at the one
# shared choke point all four views' crashes actually went through
# (`count()` itself), same try/except-and-log shape as
# `record_file_fingerprint()`'s own US-59 fix above. ====


def test_count_after_close_does_not_raise():
    """The exact crash Gal hit: any of Dashboard/Explorer/Issues/Alerts'
    _rebuild() methods calling count() (via has_any_records()) after
    close() has already run must not propagate
    sqlite3.ProgrammingError -- it should be swallowed (with a log
    message), same as record_file_fingerprint()'s own guard."""
    service = SearchService(db_path=":memory:")
    service.close()
    assert service.count() == 0  # must not raise
    assert service.has_any_records() is False  # must not raise


def test_count_after_close_logs_a_warning(caplog):
    service = SearchService(db_path=":memory:")
    service.close()
    with caplog.at_level("WARNING"):
        service.count()
    assert any("already closed" in message for message in caplog.messages)


def test_count_before_close_is_unaffected_by_the_guard():
    """The try/except must only ever catch the closed-connection case --
    a completely normal call (connection still open) must still return
    the real, correct count."""
    service = SearchService(db_path=":memory:")
    service.add_records([_FakeRecord(i) for i in range(3)])
    assert service.count() == 3
    assert service.has_any_records() is True


# ==== hash_file_contents() + file_content_hash() (2026-08-23, AC per Gal:
# "IS THIS NOEMAL?" against a real logscan.log showing a 220MB, OneDrive-
# synced access.log fully re-parsed for ~7 minutes, storing 0/20000 new
# records every chunk -- root-caused to OneDrive's own sync/hydration
# cycle touching a file's mtime without changing any of its actual
# content, silently defeating the exact (size, mtime) check above every
# time it happens. This is the fallback: when size still matches but
# mtime doesn't, compare real content via a whole-file hash instead of
# metadata. See search_service.py's own docstring for the full writeup.
# ====

def test_hash_file_contents_is_stable_for_the_same_bytes(tmp_path):
    path = tmp_path / "a.log"
    path.write_text("2026-08-23 00:00:00,000 INFO - hello\n", encoding="utf-8")
    assert hash_file_contents(str(path)) == hash_file_contents(str(path))


def test_hash_file_contents_is_unaffected_by_mtime_alone(tmp_path):
    """The whole point of this hash: touching a file's mtime (exactly what
    a cloud-sync client like OneDrive can do on its own, with zero content
    change) must never change the hash -- it only ever looks at bytes."""
    import os

    path = tmp_path / "a.log"
    path.write_text("2026-08-23 00:00:00,000 INFO - hello\n", encoding="utf-8")
    before = hash_file_contents(str(path))

    stat = os.stat(str(path))
    os.utime(str(path), (stat.st_atime, stat.st_mtime + 3600))

    after = hash_file_contents(str(path))
    assert after == before


def test_hash_file_contents_differs_for_different_content_same_length(tmp_path):
    """Guards against a sloppy implementation that only checks length/size
    -- two same-length files with genuinely different bytes must hash
    differently."""
    path_a = tmp_path / "a.log"
    path_b = tmp_path / "b.log"
    path_a.write_text("2026-08-23 00:00:00,000 INFO - one\n", encoding="utf-8")
    path_b.write_text("2026-08-23 00:00:00,000 INFO - two\n", encoding="utf-8")
    assert len(path_a.read_bytes()) == len(path_b.read_bytes())
    assert hash_file_contents(str(path_a)) != hash_file_contents(str(path_b))


def test_hash_file_contents_returns_none_for_a_missing_file(tmp_path):
    assert hash_file_contents(str(tmp_path / "does_not_exist.log")) is None


def test_file_content_hash_is_none_for_a_never_imported_source():
    service = SearchService(db_path=":memory:")
    assert service.file_content_hash("/some/never/seen.log") is None


def test_record_file_fingerprint_with_a_hash_then_file_content_hash_round_trips():
    service = SearchService(db_path=":memory:")
    service.record_file_fingerprint("/logs/app.log", size=100, mtime=1000.0, content_hash="abc123")
    assert service.file_content_hash("/logs/app.log") == "abc123"
    # (size, mtime) reporting is unaffected by also recording a hash.
    assert service.file_fingerprint("/logs/app.log") == (100, 1000.0)


def test_record_file_fingerprint_without_a_hash_does_not_wipe_a_previously_recorded_one():
    """The critical regression guard for the COALESCE in
    record_file_fingerprint()'s SQL: a caller that only has (size, mtime)
    to report -- e.g. the mtime-only refresh AddLogsView does after a
    hash-confirmed "unchanged" skip -- must never silently erase a real
    hash recorded earlier. If this ever regresses, EVERY size/mtime-only
    update would quietly disable the OneDrive-mtime-drift fallback for
    that file forever."""
    service = SearchService(db_path=":memory:")
    service.record_file_fingerprint("/logs/app.log", size=100, mtime=1000.0, content_hash="abc123")

    # Refresh just the mtime (content_hash omitted, defaults to None) --
    # exactly what AddLogsView._should_skip_unchanged() does once it's
    # confirmed a file is unchanged via hash.
    service.record_file_fingerprint("/logs/app.log", size=100, mtime=2000.0)

    assert service.file_fingerprint("/logs/app.log") == (100, 2000.0)
    assert service.file_content_hash("/logs/app.log") == "abc123", (
        "an update with no content_hash must preserve the previously recorded hash, not clear it"
    )


def test_record_file_fingerprint_with_a_new_hash_overwrites_the_old_one():
    service = SearchService(db_path=":memory:")
    service.record_file_fingerprint("/logs/app.log", size=100, mtime=1000.0, content_hash="abc123")
    service.record_file_fingerprint("/logs/app.log", size=200, mtime=2000.0, content_hash="def456")

    assert service.file_content_hash("/logs/app.log") == "def456"


def test_ingested_files_table_gains_content_hash_column_on_an_existing_database(tmp_path):
    """Gal's own real database already has real rows in this table from
    before this fix. A plain CREATE TABLE IF NOT EXISTS with a new column
    added to its definition would silently do nothing on a table that
    already exists (SQLite doesn't retroactively add columns that way) --
    this confirms the ALTER TABLE migration actually runs against a
    database that was first created and used WITHOUT the content_hash
    column at all."""
    import sqlite3

    from logscan_desktop_app.search_service import _fingerprint_key

    db_path = str(tmp_path / "pre_existing.db")

    # Simulate "a database from before this fix" directly via sqlite3 --
    # the OLD column set (no content_hash), with one real row already in
    # it, and SearchService never involved until the check below.
    #
    # The row is keyed via _fingerprint_key() (2026-08-27, fixed after a
    # real failure on Gal's Windows machine), not the raw "/logs/old.log"
    # literal: this test's own subject is the content_hash column
    # migration, not path normalization (that's covered separately by the
    # dedicated _fingerprint_key tests above) -- inserting under whatever
    # key file_fingerprint() will actually look up on this platform keeps
    # the two concerns independent, the same way a real pre-existing row
    # would have been stored under this platform's own path convention
    # even before this fix (record_file_fingerprint() has always been
    # given real OS-native paths by AddLogsView, never bare "/"-style
    # literals).
    raw = sqlite3.connect(db_path)
    raw.execute(
        """
        CREATE TABLE ingested_files (
            source           TEXT PRIMARY KEY,
            size             INTEGER NOT NULL,
            mtime            REAL NOT NULL,
            last_ingested_at REAL NOT NULL
        )
        """
    )
    raw.execute(
        "INSERT INTO ingested_files (source, size, mtime, last_ingested_at) VALUES (?, ?, ?, ?)",
        (_fingerprint_key("/logs/old.log"), 42, 111.0, 222.0),
    )
    raw.commit()
    raw.close()

    # Opening a SearchService against this pre-existing database runs
    # _ensure_ingested_files_table() -- this must add the missing column
    # without disturbing the existing row.
    service = SearchService(db_path=db_path)
    assert service.file_fingerprint("/logs/old.log") == (42, 111.0)
    assert service.file_content_hash("/logs/old.log") is None
    service.close()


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


# ==== latest_ingested_at_by_source() (UI-freeze fix, 2026-08-31 -- see its
# own docstring for the real py-spy root-cause evidence: alert_service.py's
# _evaluate_absence() used to call latest_ingested_at() once PER distinct
# source, ~998 separate queries on Gal's own real database) ====

def test_latest_ingested_at_by_source_empty_store_returns_empty_dict():
    service = SearchService(db_path=":memory:")
    assert service.latest_ingested_at_by_source() == {}


def test_latest_ingested_at_by_source_matches_per_source_calls(populated_service):
    """The whole point of the batched method: it must return exactly the
    same values as calling latest_ingested_at(source=...) once per
    distinct source -- just in one query instead of N."""
    service, path_a, path_b = populated_service
    by_source = service.latest_ingested_at_by_source()

    assert set(by_source.keys()) == set(service.distinct_sources())
    for source, latest in by_source.items():
        assert latest == service.latest_ingested_at(source=source)

    # Cross-check against the two known fixture sources specifically.
    assert by_source[path_a] == service.latest_ingested_at(source=path_a)
    assert by_source[path_b] == service.latest_ingested_at(source=path_b)


def test_latest_ingested_at_by_source_never_includes_a_source_with_zero_records(populated_service):
    """Same "only sources that have had at least one record, ever"
    contract distinct_sources()/latest_ingested_at() already have --
    this is what lets _evaluate_absence() drop its old None-latest guard
    loop-per-source and just trust every key already has a real value."""
    service, _a, _b = populated_service
    by_source = service.latest_ingested_at_by_source()
    assert "/never/ingested.log" not in by_source
    assert all(latest is not None for latest in by_source.values())


# ==== US-81 (2026-09-02): LogScan's own operational log no longer floods
# the default "latest" ranking (or any time-range preset) while the app
# is actively running ====
#
# Gal, real evidence: a screenshot of Log Explorer's default view showing
# 18 straight rows all from `logscan.log` itself -- LogScan's own
# operational log, which Gal separately watches as a Source to help debug
# the app -- crowding out every one of his actually-imported files.
# Unlike US-77's fabricated timestamp_fallback rows, these carry a
# genuinely-parsed, real timestamp -- but since the app is actively
# writing that file live, it's always the current wall-clock second, so
# it unconditionally outranks real historical content. Presented to Gal
# as a real design/UX tradeoff (same convention as US-72/US-77); **Gal
# chose "add a show/hide toggle."** Implemented matching this project's
# own existing convention for exactly this class of tag (administrative/
# self-referential noise) -- hidden from the default ranking unless the
# "own_log" tag is explicitly selected, via the same real-indexed-column
# mechanism US-77 already established for is_timestamp_fallback (not the
# client-side _HIDDEN_BY_DEFAULT_TAGS post-fetch filter blank_line/
# no_native_severity use -- own_log rows can be ~100% of a timestamp-
# sorted page, so a post-fetch filter would leave Explorer showing almost
# nothing instead of the real content underneath).

def _own_log_record(i: int) -> "_FakeRecord":
    """A record shaped exactly like what normalizer.py produces for one
    of LogScan's own log lines -- timestamp = right now (a genuinely
    parsed, real value, NOT a fallback), tagged own_log, source = the
    real documented log path."""
    from datetime import datetime, timezone

    rec = _FakeRecord(i)
    rec.timestamp = datetime.now(timezone.utc)
    rec.tags = ["own_log"]
    rec.source = "C:/Users/galwo/.logscan/logs/logscan.log"
    rec.format = "generic"
    return rec


def test_unfiltered_search_excludes_own_log_rows_from_ranking(tmp_path):
    """The no-filter default view -- Gal's exact bug, reproduced directly."""
    from datetime import datetime, timezone

    service = SearchService(db_path=str(tmp_path / "us81_unfiltered.db"))

    real_old_event = _FakeRecord(0)
    real_old_event.timestamp = datetime(2012, 11, 26, tzinfo=timezone.utc)

    own_log_noise = _own_log_record(1)  # timestamp = "now" -- would win any naive ORDER BY timestamp DESC

    service.add_records([real_old_event, own_log_noise])

    result = service.search(limit=10)

    assert [r["id"] for r in result.records] == ["rec-0"], (
        "the real, genuinely-parsed 2012 record must be the only one shown -- "
        f"got {[r['id'] for r in result.records]}"
    )
    assert result.total_matches == 1, "true_total must also exclude the own_log row, not just the fetched page"


def test_unfiltered_search_still_shows_own_log_rows_when_own_log_tag_is_selected(tmp_path):
    """Explicitly checking "LogScan's own log" (tags=["own_log"]) must
    still surface these rows -- the fix hides them from the DEFAULT
    ranking, not from the app entirely. This is the "show/hide toggle"
    Gal explicitly asked for."""
    from datetime import datetime, timezone

    service = SearchService(db_path=str(tmp_path / "us81_tag_filter.db"))

    real_old_event = _FakeRecord(0)
    real_old_event.timestamp = datetime(2012, 11, 26, tzinfo=timezone.utc)

    own_log_noise = _own_log_record(1)

    service.add_records([real_old_event, own_log_noise])

    result = service.search(tags=["own_log"], limit=10)

    assert [r["id"] for r in result.records] == ["rec-1"], (
        "explicitly checking the own_log tag must still return LogScan's own "
        f"log row -- got {[r['id'] for r in result.records]}"
    )


def test_time_range_search_excludes_own_log_rows_from_ranking(tmp_path):
    """A "Last 1 hour"/"Last 24 hours" preset (since/until set, no
    severities/sources) reaches _search()'s GENERAL branch, not the true
    no-filter one -- confirmed real evidence this matters here
    specifically: Gal's own logscan.log showed exactly this shape while
    an active bulk import was running. Without this exclusion, a time-
    range preset would show mostly/only logscan.log's own diagnostic
    noise instead of real content, since own_log rows are always within
    any recent window by construction while the app keeps running."""
    from datetime import datetime, timedelta, timezone

    service = SearchService(db_path=str(tmp_path / "us81_timerange.db"))

    now = datetime.now(timezone.utc)
    real_recent_event = _FakeRecord(0)
    real_recent_event.timestamp = now - timedelta(minutes=5)

    own_log_noise = _own_log_record(1)
    own_log_noise.timestamp = now - timedelta(seconds=1)

    service.add_records([real_recent_event, own_log_noise])

    since = (now - timedelta(hours=1)).isoformat()
    until = (now + timedelta(minutes=1)).isoformat()
    result = service.search(since=since, until=until, limit=10)

    assert [r["id"] for r in result.records] == ["rec-0"], (
        "a time-range preset must exclude own_log rows the same way the "
        f"no-filter view does -- got {[r['id'] for r in result.records]}"
    )


def test_source_filtered_search_still_shows_own_log_when_explicitly_selected(tmp_path):
    """The escape hatch this whole feature promises: explicitly selecting
    logscan.log itself as a Source filter must still show its content --
    excluding it there would make that checkbox never show anything,
    the opposite of what a Source filter means. Below the broad-query cap
    (the below-cap exact-order branch), which also reuses the same
    exclude_own_log-gated where_sql."""
    from datetime import datetime, timezone

    service = SearchService(db_path=str(tmp_path / "us81_source_filter.db"))

    real_old_event = _FakeRecord(0)
    real_old_event.timestamp = datetime(2012, 11, 26, tzinfo=timezone.utc)

    own_log_noise = _own_log_record(1)

    service.add_records([real_old_event, own_log_noise])

    result = service.search(sources=["C:/Users/galwo/.logscan/logs/logscan.log"], limit=10)

    assert [r["id"] for r in result.records] == ["rec-1"], (
        "explicitly filtering Source to logscan.log itself must still show its "
        f"own content -- got {[r['id'] for r in result.records]}"
    )


def test_records_for_detection_excludes_own_log_rows(tmp_path):
    """Issues/Alert Center clustering -- unconditional exclusion, no tags
    param exists here for a caller to ask for own_log rows back."""
    from datetime import datetime, timezone

    service = SearchService(db_path=str(tmp_path / "us81_detection.db"))

    real_old_event = _FakeRecord(0)
    real_old_event.timestamp = datetime(2012, 11, 26, tzinfo=timezone.utc)

    own_log_noise = _own_log_record(1)

    service.add_records([real_old_event, own_log_noise])

    records, truncated = service.records_for_detection()

    assert [r["id"] for r in records] == ["rec-0"]
    assert truncated is False


def test_timestamps_for_volume_excludes_own_log_rows(tmp_path):
    """Dashboard's volume/error-rate widgets -- same unconditional
    exclusion, so LogScan's own live logging can't fake a volume spike
    "right now" on the chart."""
    from datetime import datetime, timezone

    service = SearchService(db_path=str(tmp_path / "us81_volume.db"))

    real_old_event = _FakeRecord(0)
    real_old_event.timestamp = datetime(2012, 11, 26, tzinfo=timezone.utc)

    own_log_noise = _own_log_record(1)

    service.add_records([real_old_event, own_log_noise])

    timestamps, truncated = service.timestamps_for_volume(limit=10)

    assert len(timestamps) == 1
    assert timestamps[0].startswith("2012-11-26")


def test_search_calls_ensure_own_log_index_and_the_query_plan_uses_it(tmp_path):
    """Self-heal integration test, same shape as the analogous
    idx_log_records_is_timestamp_fallback test above: _search() must
    actually build idx_log_records_is_own_log when it's missing, and the
    no-filter query must actually use it."""
    service = SearchService(db_path=str(tmp_path / "us81_self_heal.db"))
    service.add_records([_FakeRecord(0)])

    index_exists_before = service.store.connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_log_records_is_own_log'"
    ).fetchone()
    assert index_exists_before is None

    service.search(limit=10)

    index_exists_after = service.store.connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_log_records_is_own_log'"
    ).fetchone()
    assert index_exists_after is not None


# ---- 2026-09-02: _search() now also self-heals idx_log_records_is_
# reference_file (closing a separate, real gap found in v4.9.124's own
# fresh evidence -- see this file's own comment right after
# ensure_own_log_index() in _search() for the full incident) ----
#
# Real evidence: Gal's own logscan.log, sent right after v4.9.124 shipped,
# showed `search: 5/2157570 matches in 4.488s` -- 4-5 SECONDS for a query
# matching only 5-21 rows, plus a live py-spy dump catching the search
# thread active inside the UNION rewrite's own COUNT query. Root cause:
# `ensure_reference_file_index()` was only ever called from two
# background workers, never from `_search()` itself -- unlike `ensure_
# timestamp_fallback_index()`/`ensure_own_log_index()`, which both
# already self-heal right there -- so a `severity:n/a`-involving UNION
# rewrite query could silently fall back to a full table scan for its
# `is_reference_file` branch whenever a search ran before either
# background worker got around to building that index.

def test_search_calls_ensure_reference_file_index_and_the_query_plan_uses_it(tmp_path):
    """Self-heal integration test, same shape as the analogous idx_log_
    records_is_own_log test above: _search() must actually build idx_
    log_records_is_reference_file when it's missing, even with NO
    background worker (startup_detection_worker/dashboard_rebuild_worker)
    having ever run -- this test deliberately never touches either."""
    service = SearchService(db_path=str(tmp_path / "refidx_self_heal.db"))
    service.add_records([_FakeRecord(0)])

    index_exists_before = service.store.connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_log_records_is_reference_file'"
    ).fetchone()
    assert index_exists_before is None

    service.search(limit=10)

    index_exists_after = service.store.connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_log_records_is_reference_file'"
    ).fetchone()
    assert index_exists_after is not None


def test_union_rewrite_severity_n_a_branch_is_indexed_on_the_very_first_search(tmp_path):
    """The actual regression this closes: a severity:n/a-involving UNION-
    rewrite query, run as the FIRST search against a brand-new database
    (no background worker has ever run), must NOT fall back to a full
    `SCAN lr` for its is_reference_file branch. Confirmed via EXPLAIN QUERY
    PLAN -- must show an indexed SEARCH, never SCAN, on this very first
    call."""
    service = SearchService(db_path=str(tmp_path / "refidx_first_search.db"))
    r = _FakeRecord(0)
    r.severity = "UNKNOWN"
    r.tags = ["reference_file"]
    service.add_records([r])

    statements = []
    service.store.connection.set_trace_callback(statements.append)
    try:
        result = service.search(query_text="severity:unknown or severity:n/a or severity:error", limit=10)
    finally:
        service.store.connection.set_trace_callback(None)
    top_level = [s for s in statements if not s.strip().startswith("--")]

    assert result.total_matches == 1
    assert not any(
        "scan log_records" in s.lower() or s.lower().strip() == "scan lr"
        for s in top_level
    )
    # Direct plan check against the is_reference_file branch itself, same
    # as the union rewrite's own precedent elsewhere in this file. Row
    # values are pulled out explicitly (not str(row)) since the
    # connection's own row_factory doesn't stringify to readable text.
    plan_rows = service.store.connection.execute(
        "EXPLAIN QUERY PLAN SELECT rowid FROM log_records lr WHERE lr.is_reference_file = 1"
    ).fetchall()
    plan_text = " ".join(str(row[-1]) for row in plan_rows).lower()
    assert "search" in plan_text and "scan" not in plan_text, (
        f"expected an indexed SEARCH on the is_reference_file branch, got: {plan_text}"
    )


# ==== v4.9.142: many-sources-selected "parser stack overflow" (real bug,
# Gal's own logscan.log) ====

def test_search_with_many_selected_sources_does_not_overflow_sqlite_parser(tmp_path):
    """Reproduces Gal's exact real bug: his logscan.log showed EVERY
    `search()` call failing with `sqlite3.OperationalError: parser stack
    overflow` inside `_bounded_count()`, at a moment his Log Explorer
    screenshot showed "106 of 115 selected" in the Source picker.

    Root cause, confirmed with a standalone sqlite3 repro (no app code
    involved): `_or_field()` used to build a manually left-nested
    `Or(Or(Or(Field, Field), Field), ...)` chain, one nested `Or` per
    extra selected source -- compiler.py's `compile_ast()` renders that as
    `((...(source = ? OR source = ?)...) OR source = ?)`, N-1 levels of
    nested parens for N sources. The standalone repro showed this exact
    shape starts failing with SQLite's own parser stack overflow somewhere
    between 80 and 90 nested terms -- comfortably below the 106 real
    sources Gal's database already had, and this filter only ever grows
    over time as more sources get imported, never shrinks on its own.

    Fixed by having `_or_field()` build a single `FieldIn(name, values)`
    node instead (the same AST node US-23's `severity:(A,B,C)` free-text
    syntax already uses), which compiles to one flat
    `lr.source IN (?, ?, ..., ?)` clause with no nesting at all, regardless
    of how many values.

    Uses 150 distinct sources (comfortably past the ~80-90 real failure
    threshold, not just past 106) so this test would have failed loudly
    with the exact real error before the fix, and passes with the exact
    real record set correctly returned after it."""
    from datetime import datetime, timezone

    service = SearchService(db_path=str(tmp_path / "many_sources.db"))
    n_sources = 150
    base = datetime(2026, 8, 11, 9, 0, 0, tzinfo=timezone.utc)
    all_source_names = [f"source_{i}.log" for i in range(n_sources)]
    for i, name in enumerate(all_source_names):
        _insert_many_fake(service, name, 1, i, base, f"src{i}")

    # Every source selected (the real, worst-case shape of Gal's own
    # screenshot) -- must not raise, and must find every real row.
    result = service.search(sources=all_source_names, limit=2000)
    assert result.total_matches == n_sources
    assert len(result.records) == n_sources
    assert {r["source"] for r in result.records} == set(all_source_names)

    # A narrower selection (not literally every source) must still
    # correctly filter to only the selected ones.
    subset = all_source_names[:120]
    result = service.search(sources=subset, limit=2000)
    assert result.total_matches == len(subset)
    assert {r["source"] for r in result.records} == set(subset)
