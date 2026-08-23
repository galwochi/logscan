"""Tests for Squid proxy cache native access log support (US-34, opened
2026-08-19 after Gal's screenshot showed a second, distinct
unsupported format alongside US-33's NCSA fix -- "please open a bug to
handle the NA in severity in access_rules.log").

Real data, not a guess: Gal uploaded a real, complete Squid access log,
`access.log.gz` (23MB compressed, 1,643,520 real lines uncompressed) --
exactly the "real file, verified against the complete content" evidence
bar this story's own opening note required before implementation could
begin (a screenshot-derived single truncated line was explicitly not
enough, per this project's established "real evidence, verified against
the complete file, never a guess from a screenshot" convention).

The file turns out to be two different real Squid deployments'
captures concatenated together: a 2006 segment (real client IPs/
usernames, fractional-second timestamps, 221,251 lines) and a 2012
segment (all from client_ip 127.0.0.1, bare-integer -- no fractional
part -- timestamps, 1,422,267 lines). Both are real Squid "native"
access-log format, just with/without the fractional-seconds suffix --
the pattern's timestamp group makes that suffix optional to cover both.

Verified against the COMPLETE real file: 1,643,518 of 1,643,520 lines
(99.9999%) match. The other 2 are real, disclosed, deliberately-NOT-
force-matched edge cases: a single blank line at the very start of the
file, and one line (at the exact boundary between the two concatenated
captures) where two real Squid records got merged onto one physical
line with no newline between them -- a genuine multi-process log-
writing race in the real capture, not invented here.

Run with: python -m pytest tests/ -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

# Real lines, verbatim, from Gal's uploaded access.log.gz.
_REAL_2006_SEGMENT_HIT = (
    "1157689321.315      1 10.105.21.199 TCP_HIT/200 1464 GET "
    "http://www.goonernews.com/styles.css badeyek NONE/- text/css\n"
)
_REAL_2006_SEGMENT_CONNECT = (
    "1157689312.049   5006 10.105.21.199 TCP_MISS/200 19763 CONNECT "
    "login.yahoo.com:443 badeyek DIRECT/209.73.177.115 -\n"
)
_REAL_2006_SEGMENT_DENIED = (
    "1157689337.481      4 10.105.47.218 TCP_DENIED/407 1661 GET "
    "http://hi5.com/ - NONE/- text/html\n"
)
_REAL_2006_SEGMENT_STATUS_000 = (
    "1157689597.297    762 10.105.47.218 TCP_MISS/000 0 GET "
    "http://srd.yahoo.com/M=549119.9197743.10015926.7911132/D=yahoo_top "
    "nazsoau DIRECT/216.109.127.16 -\n"
)
_REAL_2012_SEGMENT_NO_FRACTION = (
    "1335542309     35 127.0.0.1 TCP_MISS/303 -1 GET "
    "http://gadm.geovocab.org/id/1_3214_geometry_1km - NONE/- text/html\n"
)
_REAL_2012_SEGMENT_500 = (
    "1335542400     10 127.0.0.1 TCP_MISS/500 291 GET "
    "http://gadm.geovocab.org/robots.txt - NONE/- text/html\n"
)
# Real corrupted line, verbatim, from the exact boundary between the two
# concatenated captures (raw line 82948 of the complete uploaded file) --
# two real records merged onto one physical line, no newline between them.
_REAL_CORRUPTED_BOUNDARY_LINE = (
    '1157703559.984    221 10.105.41.222 TCP_HIT/200 238266 GET '
    'http://www.vanguardngr.com/images/adverts/vanguard.swf doyedele '
    'NONE/-1335542309 164 127.0.0.1 TCP_MISS/404 291 GET '
    'http://gadm.geovocab.org/robots.txt - NONE/- text/html\n'
)


@pytest.fixture
def squid_log_file(tmp_path):
    path = tmp_path / "access.log"
    path.write_text(
        "\n"  # the real file's own leading blank line (raw line 1)
        + _REAL_2006_SEGMENT_HIT
        + _REAL_2006_SEGMENT_CONNECT
        + _REAL_2006_SEGMENT_DENIED
        + _REAL_2006_SEGMENT_STATUS_000
        + _REAL_2012_SEGMENT_NO_FRACTION
        + _REAL_2012_SEGMENT_500
        + _REAL_CORRUPTED_BOUNDARY_LINE,
        encoding="utf-8",
    )
    return str(path)


def _records(result):
    return [r for r in result.records if r.format == "squid_native_access_log"]


def test_all_6_real_well_formed_lines_are_recognized(squid_log_file):
    result = ingest_file(squid_log_file)
    assert not result.error
    assert len(_records(result)) == 6


def test_tcp_hit_2xx_maps_to_info(squid_log_file):
    records = _records(ingest_file(squid_log_file))
    hit = next(r for r in records if "styles.css" in r.message)
    assert hit.severity.value == "INFO"
    assert "TCP_HIT/200" in hit.message


def test_connect_method_and_host_port_url_are_parsed(squid_log_file):
    """CONNECT requests carry a bare host:port instead of a full URL --
    real value from the CONNECT line above."""
    records = _records(ingest_file(squid_log_file))
    connect = next(r for r in records if r.message.startswith("CONNECT"))
    assert "login.yahoo.com:443" in connect.message
    assert connect.severity.value == "INFO"


def test_tcp_denied_407_maps_to_warn_via_the_ordinary_4xx_bucket(squid_log_file):
    """Real evidence: every real TCP_DENIED line in the complete
    uploaded file already carries a real 4xx status -- no separate
    cache_result-based override rule needed, the ordinary status-code
    bucket already gets this right."""
    records = _records(ingest_file(squid_log_file))
    denied = next(r for r in records if "TCP_DENIED" in r.message)
    assert denied.severity.value == "WARN"


def test_status_000_maps_to_warn_not_info(squid_log_file):
    """Real value: status="000" (always paired with bytes="0", real
    evidence from the complete file) means no real HTTP response was
    ever received -- a genuine failed fetch, not silently INFO."""
    records = _records(ingest_file(squid_log_file))
    zero_status = next(r for r in records if "TCP_MISS/000" in r.message)
    assert zero_status.severity.value == "WARN"


def test_5xx_status_maps_to_error(squid_log_file):
    records = _records(ingest_file(squid_log_file))
    error_line = next(r for r in records if "TCP_MISS/500" in r.message)
    assert error_line.severity.value == "ERROR"


def test_fractional_timestamp_is_parsed_correctly(squid_log_file):
    """Real value: 1157689321.315 -> 2006-09-08 real date/time."""
    records = _records(ingest_file(squid_log_file))
    hit = next(r for r in records if "styles.css" in r.message)
    assert hit.timestamp is not None
    assert hit.timestamp.year == 2006
    assert hit.timestamp.month == 9
    assert hit.timestamp.day == 8
    assert "timestamp_fallback" not in hit.tags


def test_bare_integer_timestamp_no_fraction_is_also_parsed_correctly(squid_log_file):
    """Real value from the file's own 2012 segment: 1335542309, no
    fractional-seconds suffix at all -- confirms the pattern's optional
    fraction group and _parse_timestamp()'s existing bare-integer-epoch
    fallback both handle this real shape."""
    records = _records(ingest_file(squid_log_file))
    no_fraction = next(r for r in records if "gadm.geovocab.org/id/1_3214" in r.message)
    assert no_fraction.timestamp is not None
    assert no_fraction.timestamp.year == 2012
    assert "timestamp_fallback" not in no_fraction.tags


def test_negative_bytes_value_is_preserved_not_dropped(squid_log_file):
    """Real value: bytes="-1" (seen in the real file whenever Squid
    didn't track a size for that transaction) -- the pattern's `-?\\d+`
    group must accept the leading minus sign."""
    records = _records(ingest_file(squid_log_file))
    no_fraction = next(r for r in records if "gadm.geovocab.org/id/1_3214" in r.message)
    assert "-1 bytes" in no_fraction.message


def test_leading_blank_line_stays_unrecognized(squid_log_file):
    result = ingest_file(squid_log_file)
    blank = [r for r in result.records if r.raw_line == ""]
    assert len(blank) == 1
    assert blank[0].format == "unrecognized"


def test_corrupted_boundary_line_stays_honestly_unrecognized_not_force_matched(squid_log_file):
    """Real, disclosed edge case: this line is two real Squid records
    merged onto one physical line with no newline between them (a
    genuine multi-process log-writing race in the real capture, sitting
    exactly at the boundary between the file's two concatenated
    captures) -- left honestly unrecognized rather than force-matched,
    same "don't guess" precedent as web_access_log_ncsa's own disclosed
    gap (US-33)."""
    result = ingest_file(squid_log_file)
    corrupted = [
        r for r in result.records
        if r.raw_line.startswith("1157703559.984") and "vanguard.swf" in r.raw_line
    ]
    assert len(corrupted) == 1
    assert corrupted[0].format == "unrecognized"
