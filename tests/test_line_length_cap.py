"""Tests for the 2026-09-04 line-length-cap fix (watcher.py's
MAX_RAW_LINE_CHARS), AC per Gal: a real live incident -- "UI is not
responsive several minutes already", screenshotted as "LogScan v4.9.136
(Not Responding)".

Root cause, confirmed by directly measuring Gal's real uploaded file on
his own machine: `thunderbird_test_abnormal` (842MB, extracted from a
.tar.gz he'd imported expecting real Thunderbird syslog content) contains
one single "line" that is ~44.5MB (46,716,330 bytes at line 4303 of 4309).
That file turned out to be the same kind of ML anomaly-detection
training/testing sequence data already flagged in a different story (not
genuine Thunderbird log text at all) -- but the underlying risk is
general: no per-line size limit anywhere in the ingestion pipeline meant
ANY pathologically large single line (a genuinely malformed file, a
non-log file mistakenly imported, or a legitimate log corrupted in
transit) could flow whole through per-line format-detection regex,
normalizer.py's multi-pass redaction regex, FTS5 indexing, and ultimately
Explorer's table/detail-panel rendering -- which is what actually froze
the Qt UI thread on Gal's machine (ingestion of the same file was already
independently confirmed catastrophically slow before that: 4309 records
took 637s, 55.5s of which was just the SQLite store phase).

The fix (watcher.py's `_drain()`, gated by `MAX_RAW_LINE_CHARS`) truncates
any single line's `raw_text` to 64 KiB before it reaches ANY downstream
stage, appends a visible marker explaining what happened and how large
the real line was, and tags the resulting record "line_truncated" (added
to search_service.py's KNOWN_TAGS, deliberately NOT to
_HIDDEN_BY_DEFAULT_TAGS -- unlike blank_line/no_native_severity, a
truncated line is a genuine anomaly in the source file Gal would want to
notice, not routine noise to hide by default) -- so the record is safely
bounded everywhere else while staying fully visible and honestly labeled,
per this project's established "every line is accounted for" principle
(never silently dropped).

Critically, `RawLineEvent.byte_offset` (and the running `_SourceState.
_byte_offset` counter it comes from) is unaffected by this fix -- it's
computed from the REAL, full line before any truncation happens (see
_drain()'s own comment), so a later line's offset, and the resume-
checkpoint/seek-back feature that depends on real file positions, are
both still exactly correct even after a truncated line.

Run with: python -m pytest tests/test_line_length_cap.py -v
"""

import os

from logscan_desktop_app._vendored_ingestion.watcher import (
    MAX_RAW_LINE_CHARS,
    FileWatcher,
    RawLineEvent,
)
from logscan_desktop_app.ingest_pipeline import ingest_file
from logscan_desktop_app.search_service import (
    KNOWN_TAGS,
    SearchService,
    _HIDDEN_BY_DEFAULT_TAGS,
)


# ==== RawLineEvent itself ====

def test_raw_line_event_truncated_defaults_to_false():
    """Every pre-existing call site/test that constructs a RawLineEvent
    without this new argument (there is no other real one in this
    project besides watcher.py's own _drain()) must keep working
    unchanged."""
    event = RawLineEvent(
        source_id="s1",
        file_path="/tmp/x.log",
        line_number=1,
        byte_offset=10,
        raw_text="hello",
        detected_at=0.0,
    )
    assert event.truncated is False


# ==== FileWatcher / _drain() ====

def test_short_line_is_not_truncated(tmp_path):
    path = tmp_path / "normal.log"
    path.write_text("2026-08-11 09:14:00,000 INFO - starting up\n", encoding="utf-8")

    events = []
    watcher = FileWatcher(on_line=lambda e: events.append(e))
    source_id = watcher.add_source(str(path))
    watcher.ingest_once(source_id)

    assert len(events) == 1
    assert events[0].truncated is False
    assert events[0].raw_text == "2026-08-11 09:14:00,000 INFO - starting up"


def test_line_exactly_at_the_cap_is_not_truncated(tmp_path):
    """Boundary check: exactly MAX_RAW_LINE_CHARS characters must NOT be
    treated as oversized -- only a line genuinely LONGER than the cap
    is."""
    path = tmp_path / "boundary.log"
    exact_line = "A" * MAX_RAW_LINE_CHARS
    path.write_text(exact_line + "\n", encoding="utf-8")

    events = []
    watcher = FileWatcher(on_line=lambda e: events.append(e))
    source_id = watcher.add_source(str(path))
    watcher.ingest_once(source_id)

    assert len(events) == 1
    assert events[0].truncated is False
    assert events[0].raw_text == exact_line
    assert len(events[0].raw_text) == MAX_RAW_LINE_CHARS


def test_oversized_line_is_capped_with_a_visible_marker(tmp_path):
    path = tmp_path / "pathological.log"
    real_len = MAX_RAW_LINE_CHARS + 1000
    oversized_line = "A" * real_len
    path.write_text(oversized_line + "\n", encoding="utf-8")

    events = []
    watcher = FileWatcher(on_line=lambda e: events.append(e))
    source_id = watcher.add_source(str(path))
    watcher.ingest_once(source_id)

    assert len(events) == 1
    event = events[0]
    assert event.truncated is True
    # The kept content is exactly the first MAX_RAW_LINE_CHARS characters
    # of the real line -- never re-cut mid-fix, never silently dropped.
    assert event.raw_text.startswith("A" * MAX_RAW_LINE_CHARS)
    # A human-readable marker, naming the TRUE original size, is appended
    # -- so Gal can tell "this is a truncated anomaly" apart from "this is
    # just a genuinely long line" at a glance in Log Explorer.
    assert "TRUNCATED" in event.raw_text
    assert f"{real_len:,}" in event.raw_text  # comma-formatted, e.g. "66,536"
    assert "tag filter" in event.raw_text  # points Gal at the UI mechanism for finding these


def test_oversized_line_byte_offset_uses_the_real_untruncated_length(tmp_path):
    """The critical correctness guarantee: byte_offset accounting (and
    therefore any later resume/seek) must reflect the REAL file position,
    never the truncated in-memory length -- otherwise every line after an
    oversized one would have a permanently wrong offset."""
    path = tmp_path / "pathological_then_normal.log"
    oversized_line = "B" * (MAX_RAW_LINE_CHARS + 5000)
    second_line = "2026-08-11 09:14:00,000 INFO - after the big one"
    content = oversized_line + "\n" + second_line + "\n"
    path.write_bytes(content.encode("utf-8"))
    real_size = os.path.getsize(str(path))

    events = []
    watcher = FileWatcher(on_line=lambda e: events.append(e))
    source_id = watcher.add_source(str(path))
    watcher.ingest_once(source_id)

    assert len(events) == 2
    first, second = events
    assert first.truncated is True
    assert second.truncated is False
    # The first event's byte_offset must equal the REAL number of bytes
    # consumed by the full (untruncated) oversized line + its newline --
    # not len(first.raw_text) (which is capped) or anything smaller.
    assert first.byte_offset == len(oversized_line.encode("utf-8")) + 1
    # And the second (normal) line's offset must land exactly on the true
    # end of file -- proof the running counter never got thrown off by
    # the truncation.
    assert second.byte_offset == real_size


# ==== normalizer.py tag propagation, end to end via ingest_file() ====

def test_end_to_end_ingest_tags_the_truncated_record(tmp_path):
    path = tmp_path / "pathological.log"
    # Deliberately prefixed with a real, parseable timestamp+severity --
    # otherwise this line would ALSO pick up the unrelated
    # "timestamp_fallback" tag (no date anywhere in a bare "CCCC...."
    # line) and get excluded from Explorer's default view by US-77's own,
    # separate exclude_fallback mechanism, which would make a failure of
    # THIS test look like a line_truncated hiding bug when it's actually
    # a different, already-established, already-correct behavior. Keeping
    # the two mechanisms cleanly separated is the whole point of this
    # test file only asserting on "line_truncated" specifically.
    oversized_line = "2026-08-11 09:14:00,000 INFO - " + "C" * (MAX_RAW_LINE_CHARS + 5000)
    normal_line = "2026-08-11 09:14:00,000 INFO - a completely normal line"
    path.write_text(oversized_line + "\n" + normal_line + "\n", encoding="utf-8")

    result = ingest_file(str(path))

    assert not result.error
    assert len(result.records) == 2
    truncated_record, normal_record = result.records

    assert "line_truncated" in truncated_record.tags
    assert len(truncated_record.raw_line) < len(oversized_line)  # genuinely capped, not just tagged
    assert "line_truncated" not in normal_record.tags


def test_untruncated_records_never_carry_the_tag(tmp_path):
    path = tmp_path / "ordinary.log"
    path.write_text(
        "2026-08-11 09:14:00,000 INFO - starting up\n"
        "2026-08-11 09:14:01,000 ERROR - a normal-sized failure\n",
        encoding="utf-8",
    )

    result = ingest_file(str(path))

    assert not result.error
    assert len(result.records) == 2
    assert all("line_truncated" not in r.tags for r in result.records)


# ==== search_service.py: known tag, NOT hidden by default ====

def test_line_truncated_is_a_known_tag():
    assert "line_truncated" in KNOWN_TAGS


def test_line_truncated_is_not_hidden_by_default():
    """Unlike blank_line/no_native_severity (routine noise, hidden from
    Explorer's default view), a truncated line is a genuine anomaly Gal
    would want to notice -- it must NOT be swept into the same
    default-hide behavior."""
    assert "line_truncated" not in _HIDDEN_BY_DEFAULT_TAGS


def test_truncated_record_appears_in_the_default_no_filter_search(tmp_path):
    """End-to-end confirmation of the search_service.py contract above:
    a truncated-line record must show up in Explorer's plain, no-filter
    default view, unlike a blank_line/no_native_severity row which
    test_search_service.py's own precedent tests confirm are hidden in
    that same default view."""
    service = SearchService(db_path=":memory:")
    path = tmp_path / "pathological.log"
    # Real, parseable timestamp+severity prefix -- see the matching
    # comment in test_end_to_end_ingest_tags_the_truncated_record above
    # for why this matters: a line with NO real timestamp would also
    # pick up "timestamp_fallback" and get excluded from this exact
    # default view by the unrelated, already-established US-77 mechanism,
    # which would make this test fail for the wrong reason.
    oversized_line = "2026-08-11 09:14:00,000 INFO - " + "D" * (MAX_RAW_LINE_CHARS + 5000)
    path.write_text(oversized_line + "\n", encoding="utf-8")
    service.add_records(ingest_file(str(path)).records)

    result = service.search()  # no filters at all -- the default view

    assert len(result.records) == 1
    assert "line_truncated" in result.records[0]["tags"]
    assert result.hidden_by_default_count == 0
