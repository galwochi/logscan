"""Tests for the "reference_file" tag (added 2026-08-18, AC per Gal).

Gal uploaded two real files alongside a Hadoop/OpenStack log dataset --
abnormal_label.txt and anomaly_labels.txt -- that aren't logs at all: no
line in either has a timestamp or severity, they're plain-text ground
truth documentation ("Machine down: + application_1445087491445_0001",
lists of VM instance UUIDs, etc). LogScan still happily ingested them
(nothing crashes -- every line becomes its own standalone "unrecognized"
record, per parser_layer.py's existing design), but every row then showed
a misleading severity=UNKNOWN in Log Explorer, indistinguishable from a
real log this app just failed to parse.

Asked directly "leave them out" vs. "flag them distinctly in the UI",
Gal's answer was to flag them: "Detect files where no line has a
recognizable timestamp, and tag them distinctly (e.g. 'reference file')
instead of showing a wall of misleading UNKNOWN-severity rows."

This covers both ends of that fix:
  - ingest_pipeline.py's detection (every record in a file tagged
    "reference_file" only when ALL of that file's records are
    "unrecognized" -- never a false positive on a real log that's mostly
    parsed correctly but has a few stray unrecognized lines)
  - explorer_view.py's display (a tagged record shows severity "N/A"
    instead of "UNKNOWN", and the tag is in KNOWN_TAGS/tag_labels so it's
    a checkbox in the Explorer Tag filter)

Run with: python -m pytest tests/ -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file
from logscan_desktop_app.search_service import KNOWN_TAGS

# Real content from Gal's abnormal_label.txt upload (trimmed) -- prose
# section headers and "+ application_..." lines, no timestamp/severity
# anywhere in the file.
_REFERENCE_FILE_TEXT = """\
The logs are generated from a Hadoop cluster using two testing applications: WordCount and PageRank.

### WordCount
Normal:
+ application_1445087491445_0005
+ application_1445087491445_0007

Machine down:
+ application_1445087491445_0001
+ application_1445087491445_0002
"""

# Real content shape from Gal's anomaly_labels.txt upload -- a sentence
# plus a bare list of UUIDs, again no timestamp/severity anywhere.
_ANOMALY_LABELS_TEXT = """\
The following VM instances have injected anomalies as observed in openstack_abnormal.log.

544fd51c-4edc-4780-baae-ba1d80a0acfc
ae651dff-c7ad-43d6-ac96-bbcd820ccca8
"""

_REAL_LOG_TEXT = """\
2026-08-11 09:14:00,000 INFO - starting up
2026-08-11 09:14:01,000 INFO - connected to db
2026-08-11 09:14:02,000 ERROR - java.lang.Exception: timeout calling gateway
2026-08-11 09:14:03,000 WARN - retrying request
"""

# A real log with a handful of stray unrecognized lines mixed in (e.g. a
# banner or a line in a format this build doesn't know) -- the normal,
# expected case per every format fix's own "N of M lines matched"
# writeup. This must NEVER get tagged "reference_file" -- it's a real log
# LogScan mostly understood, not a non-log reference document.
_MOSTLY_REAL_LOG_TEXT = """\
2026-08-11 09:14:00,000 INFO - starting up
2026-08-11 09:14:01,000 INFO - connected to db
=== unrecognized banner line that matches no format ===
2026-08-11 09:14:02,000 ERROR - java.lang.Exception: timeout calling gateway
2026-08-11 09:14:03,000 WARN - retrying request
"""


@pytest.fixture
def reference_file(tmp_path):
    path = tmp_path / "abnormal_label.txt"
    path.write_text(_REFERENCE_FILE_TEXT, encoding="utf-8")
    return str(path)


@pytest.fixture
def anomaly_labels_file(tmp_path):
    path = tmp_path / "anomaly_labels.txt"
    path.write_text(_ANOMALY_LABELS_TEXT, encoding="utf-8")
    return str(path)


@pytest.fixture
def real_log_file(tmp_path):
    path = tmp_path / "real.log"
    path.write_text(_REAL_LOG_TEXT, encoding="utf-8")
    return str(path)


@pytest.fixture
def mostly_real_log_file(tmp_path):
    path = tmp_path / "mostly_real.log"
    path.write_text(_MOSTLY_REAL_LOG_TEXT, encoding="utf-8")
    return str(path)


def test_reference_file_records_all_get_the_reference_file_tag(reference_file):
    result = ingest_file(reference_file)
    assert not result.error
    assert result.records, "expected every non-blank line to become its own standalone record"
    assert all("reference_file" in r.tags for r in result.records)


def test_anomaly_labels_shaped_file_also_gets_tagged(anomaly_labels_file):
    result = ingest_file(anomaly_labels_file)
    assert not result.error
    assert result.records
    assert all("reference_file" in r.tags for r in result.records)


def test_reference_file_records_are_all_format_unrecognized(reference_file):
    # The detection signal itself: every record's format is "unrecognized"
    # (no LOG_FORMATS pattern matched any line in this file).
    result = ingest_file(reference_file)
    assert all(r.format == "unrecognized" for r in result.records)


def test_real_log_file_is_never_tagged_reference_file(real_log_file):
    result = ingest_file(real_log_file)
    assert not result.error
    assert len(result.records) == 4
    assert all("reference_file" not in r.tags for r in result.records)


def test_a_real_log_with_a_few_stray_unrecognized_lines_is_not_tagged(mostly_real_log_file):
    # The critical false-positive guard: SOME unrecognized records (the
    # banner line) must not be enough to tag the whole file. Only 100%
    # unrecognized trips this.
    result = ingest_file(mostly_real_log_file)
    assert not result.error
    formats = [r.format for r in result.records]
    assert "unrecognized" in formats, "fixture should actually contain one unrecognized line"
    assert not all(f == "unrecognized" for f in formats), "fixture should also contain real, recognized lines"
    assert all("reference_file" not in r.tags for r in result.records)


def test_empty_file_is_not_tagged_reference_file(tmp_path):
    # all() on an empty list is vacuously True -- guard against that
    # trivial edge case tagging a genuinely empty file.
    path = tmp_path / "empty.log"
    path.write_text("", encoding="utf-8")
    result = ingest_file(str(path))
    assert result.records == []


def test_severity_na_query_finds_the_same_rows_the_explorer_table_labels_na(tmp_path, reference_file):
    # US-54 (2026-08-23), per Gal: "please open a bug on search query
    # that returns 0 while there are matching severity in results." Real
    # bug: the Explorer table shows "N/A" in the Severity column for
    # reference_file-tagged rows (see the display-only test above), but
    # before this fix, typing that exact same text into the query bar
    # (`severity:N/A`) compiled to `lr.severity = 'N/A'` -- a condition
    # no row could ever satisfy, since the real stored severity for these
    # rows is UNKNOWN, not the literal string "N/A". Confirmed from Gal's
    # own logscan.log: `severity:N/A OR severity:unknown` found real
    # matches (the "OR unknown" half doing all the work) while bare
    # `severity:N/A` alone always returned 0.
    from logscan_desktop_app.search_service import SearchService

    svc = SearchService(str(tmp_path / "search_na.db"))
    result = ingest_file(reference_file)
    assert not result.error
    svc.add_records(result.records)

    found = svc.search(query_text="severity:N/A")
    # total_matches is the real, correct SQL count over ALL 10 reference
    # rows; the fetched page can be smaller than that if some of them
    # also carry a hidden-by-default tag (US-52/US-48's
    # blank_line/no_native_severity client-side filter) -- a separate,
    # already-correct behavior, not something this fix should change.
    assert found.total_matches == len(result.records)
    assert found.records, "expected at least some reference_file rows to actually show"
    assert all(r["severity"] == "UNKNOWN" for r in found.records), (
        "the real stored severity is still UNKNOWN -- N/A is a query alias, not a stored value"
    )
    assert all("reference_file" in r["tags"] for r in found.records)

    # Case-insensitive, same as every other severity value in this query language.
    found_lower = svc.search(query_text="severity:n/a")
    assert found_lower.total_matches == found.total_matches


def test_severity_na_query_does_not_match_ordinary_unclassified_log_lines(tmp_path, mostly_real_log_file):
    # Regression guard: "N/A" must stay narrower than "unknown" -- it
    # means "the non-log reference-file rows", not "every record whose
    # severity we couldn't classify". A real log's own genuinely-
    # unparseable line (the banner row in mostly_real_log_file, tagged
    # "unrecognized" but NOT "reference_file") must NOT show up under
    # severity:N/A.
    from logscan_desktop_app.search_service import SearchService

    svc = SearchService(str(tmp_path / "search_na_negative.db"))
    result = ingest_file(mostly_real_log_file)
    assert not result.error
    svc.add_records(result.records)

    found = svc.search(query_text="severity:N/A")
    assert found.total_matches == 0


def test_severity_na_combines_correctly_with_a_real_severity_value(tmp_path, reference_file, real_log_file):
    # severity:(N/A,ERROR) and severity:N/A OR severity:ERROR must both
    # still find real ERROR-severity rows alongside the N/A ones -- the
    # fix splits N/A into its own tag-based predicate internally, so this
    # confirms that split still composes correctly with a normal value.
    from logscan_desktop_app.search_service import SearchService

    svc = SearchService(str(tmp_path / "search_na_combined.db"))
    ref_result = ingest_file(reference_file)
    log_result = ingest_file(real_log_file)
    svc.add_records(ref_result.records)
    svc.add_records(log_result.records)

    found = svc.search(query_text="severity:N/A OR severity:ERROR")
    severities = {r["severity"] for r in found.records}
    assert "UNKNOWN" in severities  # the reference_file rows
    assert "ERROR" in severities    # real.log's one ERROR line
    assert found.total_matches == len(ref_result.records) + 1


def test_reference_file_tag_is_a_known_explorer_tag_filter_option():
    # Wired into search_service.py's KNOWN_TAGS -- this is what drives
    # ExplorerView's dynamic Tag filter checkboxes (see explorer_view.py's
    # tag_labels dict for the matching display label).
    assert "reference_file" in KNOWN_TAGS


def test_reference_file_tagged_record_displays_severity_as_na_not_unknown():
    # explorer_view.py's _row_from_record() is what actually turns a
    # search-result dict (severity=UNKNOWN, tags=[...]) into what the
    # table renders -- the "wall of misleading UNKNOWN-severity rows"
    # Gal asked to fix is a display concern, not a storage concern (the
    # underlying stored severity is still legitimately UNKNOWN; it's just
    # never shown that way for a reference file's records).
    from logscan_desktop_app.views.explorer_view import _row_from_record

    record = {
        "id": "abc123",
        "line_number": 1,
        "timestamp": None,
        "severity": "UNKNOWN",
        "source": "/tmp/abnormal_label.txt",
        "message": "+ application_1445087491445_0001",
        "tags": ["reference_file"],
    }
    row = _row_from_record(record)
    assert row.severity == "N/A"


def test_non_reference_file_record_still_displays_unknown_severity():
    from logscan_desktop_app.views.explorer_view import _row_from_record

    record = {
        "id": "def456",
        "line_number": 1,
        "timestamp": None,
        "severity": "UNKNOWN",
        "source": "/tmp/mystery.log",
        "message": "some unparseable line",
        "tags": ["unrecognized"],
    }
    row = _row_from_record(record)
    assert row.severity == "UNKNOWN"
