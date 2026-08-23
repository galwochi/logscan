"""Tests for NCSA Common/Combined web access log support (US-33, opened
2026-08-19 after Gal asked: "do we have support already in access rules
logs?" while uploading a real file, `access.log.20170101`).

Real evidence, not a guess: `access.log.20170101` (815 lines, a real
public web-server access log from secrepo.com's demo/honeypot site) ran
through the real `group_into_records()`/`ingest_file()` pipeline BEFORE
this fix -- 0/815 lines matched any existing `LOG_FORMATS` pattern, all
815 came back `format="unrecognized"`/`severity=UNKNOWN`, and the file
even mis-tagged as a non-log "reference_file" (US-25's 100%-unrecognized
heuristic), hiding real traffic data behind a misleading label.

This is the industry-standard NCSA Common/Combined Log Format used by
both Apache and Nginx by default -- confirmed a SECOND time against this
project's own pre-existing `access_log` project doc (a different, older
real capture from a TWiki/mailman server, 2004-03-07 through
2004-03-12), which uses the same format minus the trailing quoted
referrer/useragent pair (Common Log Format rather than Combined). Both
real files are excerpted verbatim below (line content only, not
reproducing either file in full).

One real, disclosed, NOT-fixed edge case from this project's own
access_log doc, deliberately left unmatched rather than force-matched:
`h194n2fls308o1033.telia.com - - [09/Mar/2004:13:49:05 -0800] "-" 408 -`
-- Apache logs a literal `"-"` for the whole request field when a client
disconnects before sending a parseable request line. Covered by its own
test below (asserting it stays unrecognized), not silently ignored.

Run with: python -m pytest tests/ -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

# Real excerpted lines, verbatim, from Gal's uploaded access.log.20170101
# (secrepo.com public access log).
_GAL_REAL_LOG_TEXT = """\
14.139.187.130 - - [01/Jan/2017:02:16:51 -0800] "GET / HTTP/1.1" 200 10267 "https://www.google.co.in/" "Mozilla/5.0 (Windows NT 6.1) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/55.0.2883.87 Safari/537.36"
68.180.228.229 - - [01/Jan/2017:02:17:59 -0800] "GET /robots.txt HTTP/1.1" 200 233 "-" "Mozilla/5.0 (compatible; Yahoo! Slurp; http://help.yahoo.com/help/us/ysearch/slurp)"
195.154.191.64 - - [01/Jan/2017:04:08:07 -0800] "GET /udd.php HTTP/1.0" 404 295 "-" "Mozilla/5.0 (Windows NT 6.1) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/41.0.2228.0 Safari/537.36"
144.32.170.29 - - [01/Jan/2017:04:05:20 -0800] "GET / HTTP/1.1" 304 189 "-" "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/55.0.2883.87 Safari/537.36"
"""

# Real excerpted lines, verbatim, from this project's own `access_log` doc
# (a TWiki/mailman server capture, 2004-03-07 through 2004-03-12 -- plain
# Common Log Format, no trailing referrer/useragent pair).
_PROJECT_DOC_REAL_LOG_TEXT = """\
64.242.88.10 - - [07/Mar/2004:16:05:49 -0800] "GET /twiki/bin/edit/Main/Double_bounce_sender?topicparent=Main.ConfigurationVariables HTTP/1.1" 401 12846\r
80-219-148-207.dclient.hispeed.ch - - [07/Mar/2004:19:47:36 -0800] "OPTIONS * HTTP/1.0" 200 -\r
h194n2fls308o1033.telia.com - - [09/Mar/2004:13:49:05 -0800] "-" 408 -\r
h24-71-236-129.ca.shawcable.net - - [09/Mar/2004:14:43:02 -0800] "GET /mailman HTTP/1.1" 302 301\r
206-15-133-181.dialup.ziplink.net - - [07/Mar/2004:20:04:03 -0800] "HEAD /twiki/bin/view/Main/SpamAssassinDeleting HTTP/1.1" 200 0\r
"""


@pytest.fixture
def gal_access_log_file(tmp_path):
    path = tmp_path / "access.log.20170101"
    path.write_text(_GAL_REAL_LOG_TEXT, encoding="utf-8")
    return str(path)


@pytest.fixture
def project_doc_access_log_file(tmp_path):
    path = tmp_path / "access_log"
    # newline="" is required here: _PROJECT_DOC_REAL_LOG_TEXT already embeds
    # literal "\r\n" line endings (matching the real access_log doc's own
    # CRLF format). Without newline="", Path.write_text()'s default
    # universal-newline translation additionally rewrites every "\n" to
    # os.linesep on write -- a no-op on Linux (os.linesep == "\n") but on
    # Windows (os.linesep == "\r\n") it turns the existing "...\r\n" into
    # "...\r\r\n". Reading that back through any universal-newlines text
    # reader (including this project's own file reads) then decodes the
    # doubled "\r\r\n" as TWO line breaks instead of one, silently
    # inserting a spurious blank line after every real line and shifting
    # every subsequent record -- which is exactly why
    # test_common_format_lines_without_referrer_useragent_are_recognized,
    # test_401_status_from_project_doc_maps_to_warn, and
    # test_malformed_dash_request_line_stays_honestly_unrecognized failed
    # on Windows (Gal's machine) while passing on Linux, even though the
    # actual parsing/normalization code under test was never at fault --
    # this was purely a test-fixture write bug. newline="" disables that
    # translation so the file written to disk matches the fixture string
    # byte-for-byte on every OS.
    path.write_text(_PROJECT_DOC_REAL_LOG_TEXT, encoding="utf-8", newline="")
    return str(path)


def test_combined_format_lines_are_recognized(gal_access_log_file):
    result = ingest_file(gal_access_log_file)
    assert not result.error
    records = [r for r in result.records if r.format == "web_access_log_ncsa"]
    assert len(records) == 4


def test_common_format_lines_without_referrer_useragent_are_recognized(project_doc_access_log_file):
    """This project's own access_log doc uses plain Common Log Format
    (no trailing quoted referrer/useragent pair) -- the optional trailing
    group must still match when it's absent."""
    result = ingest_file(project_doc_access_log_file)
    records = [r for r in result.records if r.format == "web_access_log_ncsa"]
    # 5 lines total, 1 (the "-" malformed request) deliberately unmatched -- see below.
    assert len(records) == 4


def test_2xx_status_maps_to_info(gal_access_log_file):
    result = ingest_file(gal_access_log_file)
    records = [r for r in result.records if r.format == "web_access_log_ncsa"]
    two_hundred = next(r for r in records if "-> 200 " in r.message)
    assert two_hundred.severity.value == "INFO"


def test_3xx_status_maps_to_info(gal_access_log_file):
    """Real value: 304 Not Modified on the 4th real sample line."""
    result = ingest_file(gal_access_log_file)
    records = [r for r in result.records if r.format == "web_access_log_ncsa"]
    three_oh_four = next(r for r in records if "-> 304 " in r.message)
    assert three_oh_four.severity.value == "INFO"


def test_4xx_status_maps_to_warn(gal_access_log_file):
    """Real value: 404 Not Found on the /udd.php request."""
    result = ingest_file(gal_access_log_file)
    records = [r for r in result.records if r.format == "web_access_log_ncsa"]
    four_oh_four = next(r for r in records if "-> 404 " in r.message)
    assert four_oh_four.severity.value == "WARN"


def test_401_status_from_project_doc_maps_to_warn(project_doc_access_log_file):
    """Real value: 401 Unauthorized, from this project's own access_log doc."""
    result = ingest_file(project_doc_access_log_file)
    records = [r for r in result.records if r.format == "web_access_log_ncsa"]
    four_oh_one = next(r for r in records if "-> 401 " in r.message)
    assert four_oh_one.severity.value == "WARN"


def test_5xx_status_maps_to_error():
    """No real 5xx line exists in either real sample file -- a
    documented HTTP-standard value (server-side failure), not yet
    evidenced in real LogScan data, same "real, documented, not-yet-
    evidenced" precedent as fortinet_kv_log's EMERGENCY alias. Verified
    via a synthetic line matching the real pattern, clearly not claimed
    as real-world evidence."""
    from logscan_desktop_app._vendored_ingestion.normalizer import Normalizer
    from logscan_desktop_app._vendored_ingestion.parser_layer import group_into_records
    from logscan_desktop_app._vendored_ingestion.watcher import RawLineEvent

    line = '10.0.0.1 - - [01/Jan/2017:00:00:00 -0800] "GET /broken HTTP/1.1" 500 12\n'
    event = RawLineEvent(
        source_id="synthetic.log", file_path="synthetic.log", line_number=1,
        byte_offset=0, raw_text=line, detected_at=1700000000.0,
    )
    records = list(group_into_records([event]))
    assert records[0].format == "web_access_log_ncsa"
    normalized = Normalizer().normalize(records[0])
    assert normalized.severity.value == "ERROR"


def test_real_timestamp_is_extracted_not_ingestion_time(gal_access_log_file):
    result = ingest_file(gal_access_log_file)
    records = [r for r in result.records if r.format == "web_access_log_ncsa"]
    first = records[0]
    assert "timestamp_fallback" not in first.tags
    assert first.timestamp.year == 2017
    assert first.timestamp.month == 1
    assert first.timestamp.day == 1
    assert first.timestamp.hour == 2
    assert first.timestamp.minute == 16
    assert first.timestamp.second == 51


def test_message_is_a_clean_recombination_not_the_raw_line(gal_access_log_file):
    result = ingest_file(gal_access_log_file)
    records = [r for r in result.records if r.format == "web_access_log_ncsa"]
    first = records[0]
    assert first.message == "GET / HTTP/1.1 -> 200 (10267 bytes)"


def test_file_no_longer_mistags_as_reference_file(gal_access_log_file):
    """Before this fix, 100% of this file's records were
    format="unrecognized", which US-25's reference_file heuristic
    mis-tagged as non-log reference material."""
    result = ingest_file(gal_access_log_file)
    assert not any("reference_file" in r.tags for r in result.records)


def test_malformed_dash_request_line_stays_honestly_unrecognized(project_doc_access_log_file):
    """Real value from this project's own access_log doc: Apache logs a
    literal "-" for the whole request field when a client disconnects
    before sending a parseable request line. Deliberately NOT
    force-matched -- left unrecognized rather than guessed at."""
    result = ingest_file(project_doc_access_log_file)
    dash_request = next(r for r in result.records if "408" in r.raw_line)
    assert dash_request.format == "unrecognized"
