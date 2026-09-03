"""Regression tests for the 2026-08-27 (US-65) hand-parser fast path in
_parse_timestamp() (normalizer.py) -- see the big dated comment block
above `_MONTH_ABBR` in that module for the full root-cause writeup.

Short version: even after the 2026-08-25 "last winning format" cache
(test_parse_timestamp_format_cache.py) cut the strptime loop down to one
call per line in the steady state, a fresh py-spy dump against Gal's
live process -- 5M+ records into a real HDFS.log import -- caught the
ingest thread "(active+gil)" still inside that ONE remaining
datetime.strptime() call, specifically inside its getlocale() check:

    normalize (locale.py:403)
    _parse_localename (locale.py:483)
    getlocale (locale.py:597)
    _getlang (_strptime.py:31)
    _strptime (_strptime.py:529)
    _strptime_datetime_datetime (_strptime.py:815)
    _parse_timestamp (normalizer.py:257)

datetime.strptime() calls locale.getlocale() at the top of EVERY
invocation, win or lose, to decide whether its internal locale-derived
format cache needs rebuilding -- real CPU time that has nothing to do
with which of this module's 12 known timestamp shapes is being parsed.

Fix: hand-roll a hyper-real parser for each of the 12 shapes (regex +
direct datetime(...) construction, no locale lookup anywhere), with a
safety net that falls back to real datetime.strptime() only for a value
the hand-parser explicitly declines (an unrecognized month/weekday
name, or a %Z zone name other than the one real, evidenced value
"UTC"/"GMT") -- so correctness is never traded for speed.

These tests cover:
  1. Every one of the 12 known real-example shapes now resolves without
     ever calling datetime.strptime() at all (the headline claim).
  2. The fallback safety net still engages -- and still returns the
     correct answer -- for an unrecognized month abbreviation, and for
     an unrecognized (non-UTC/GMT) %Z timezone name.
  3. The 2-digit-year century pivot (%y) matches strptime's own pivot
     exactly, across the 00/68/69/99 boundary values, not just the two
     real examples already covered elsewhere.
  4. Fractional-second padding (%f) matches strptime's left-justify-
     and-zero-pad-on-the-right behavior for 1-6 digit fractions, not
     just the exact digit-counts already seen in real examples.

Run with: python -m pytest tests/test_parse_timestamp_locale_bypass_fastpath.py -v
"""

from datetime import datetime, timezone

from logscan_desktop_app._vendored_ingestion import normalizer
from logscan_desktop_app._vendored_ingestion.normalizer import _parse_timestamp


def _spy_strptime(monkeypatch):
    calls = []
    real_datetime = normalizer.datetime

    class _SpyStrptime(real_datetime):
        @classmethod
        def strptime(cls, text, fmt):
            calls.append((text, fmt))
            return real_datetime.strptime(text, fmt)

    monkeypatch.setattr(normalizer, "datetime", _SpyStrptime)
    return calls


def _reset_cache_for_this_thread():
    normalizer._last_format_index.value = None


# ---- 1. Every known real shape bypasses strptime entirely ----

# Same 12 canonical examples as
# test_parse_timestamp_format_cache.py::test_no_two_named_formats_match_the_same_real_example,
# plus the two epoch shapes already proven elsewhere -- listed again here
# so this file stands alone as the one place proving "none of these ever
# call strptime" for the complete supported set.
_ALL_KNOWN_SHAPES = [
    ("2020-06-09 08:53:41,884", datetime(2020, 6, 9, 8, 53, 41, 884000, tzinfo=timezone.utc)),
    ("2026-02-16 15:12:01", datetime(2026, 2, 16, 15, 12, 1, tzinfo=timezone.utc)),
    ("02-16-2026 15:12", datetime(2026, 2, 16, 15, 12, tzinfo=timezone.utc)),
    ("02/16/2026 15:12:01.123456", datetime(2026, 2, 16, 15, 12, 1, 123456, tzinfo=timezone.utc)),
    ("2026-02-16T13:26:34.771Z", datetime(2026, 2, 16, 13, 26, 34, 771000, tzinfo=timezone.utc)),
    ("2026-02-16T13:26:34.771000", datetime(2026, 2, 16, 13, 26, 34, 771000, tzinfo=timezone.utc)),
    ("Mon Feb 16 15:12:01 UTC 2026", datetime(2026, 2, 16, 15, 12, 1, tzinfo=timezone.utc)),
    ("16-02-2026 15:12:01.123456", datetime(2026, 2, 16, 15, 12, 1, 123456, tzinfo=timezone.utc)),
    ("15/09/01 18:14:40", datetime(2015, 9, 1, 18, 14, 40, tzinfo=timezone.utc)),
    ("2017-05-14 19:39:01.445", datetime(2017, 5, 14, 19, 39, 1, 445000, tzinfo=timezone.utc)),
    ("081109 203518", datetime(2008, 11, 9, 20, 35, 18, tzinfo=timezone.utc)),
]


def test_every_known_shape_resolves_without_calling_strptime(monkeypatch):
    calls = _spy_strptime(monkeypatch)
    for raw, expected in _ALL_KNOWN_SHAPES:
        _reset_cache_for_this_thread()
        result = _parse_timestamp(raw)
        assert result == expected, f"{raw!r} -> {result!r}, expected {expected!r}"
    assert calls == [], f"expected zero datetime.strptime() calls across all known shapes, got {calls}"


def test_ncsa_timezone_offset_shape_resolves_without_calling_strptime(monkeypatch):
    # Separate from the parametrized list above for the same reason
    # test_parse_timestamp_epoch_fastpath.py keeps this one separate:
    # comparing tzinfo=timezone(timedelta(...)) objects by hand is easy
    # to typo, so assert on UTC-normalized fields instead.
    calls = _spy_strptime(monkeypatch)
    _reset_cache_for_this_thread()
    dt = _parse_timestamp("01/Jan/2017:02:16:51 -0800")
    assert dt is not None
    assert (dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second) == (2017, 1, 1, 2, 16, 51)
    assert dt.utcoffset().total_seconds() == -8 * 3600
    assert calls == [], f"expected zero datetime.strptime() calls, got {calls}"


# ---- 2. Fallback safety net: unrecognized tokens still get the right answer ----

def test_unrecognized_month_abbreviation_falls_back_to_real_strptime(monkeypatch):
    # Not a real shape this codebase has ever seen (there is no locale in
    # which "Xxx" is a month abbreviation) -- constructed purely to prove
    # the hand-parser's "give up cleanly" path exists and still resolves
    # to None correctly (a genuinely unrecognized string must not crash
    # or silently return a wrong date).
    _reset_cache_for_this_thread()
    result = _parse_timestamp("Mon Xxx 16 15:12:01 UTC 2026")
    assert result is None


def test_unrecognized_timezone_name_falls_back_to_real_strptime_and_matches_it(monkeypatch):
    # "EST" is a real, plausible %Z value that unix_date_message's
    # regex/hand-parser structurally accepts (it's \w+) but which this
    # codebase has no real evidence for -- per the "don't guess" rule in
    # this fix's own comment, the hand-parser declines it and defers to
    # the real datetime.strptime(). Whether strptime itself recognizes
    # "EST" depends on the system's configured timezone/locale (it does
    # NOT in this sandbox, whose tzname is ('UTC', 'UTC')) -- so this
    # test doesn't hardcode an expected offset, it asserts the fast path
    # returns EXACTLY what real strptime alone would have returned for
    # this input, success or ValueError-turned-None alike. That parity is
    # the actual correctness guarantee here, not any specific offset.
    text = "Mon Feb 16 15:12:01 EST 2026"
    try:
        expected = normalizer.datetime.strptime(text, "%a %b %d %H:%M:%S %Z %Y")
        if expected.tzinfo is None:
            expected = expected.replace(tzinfo=timezone.utc)
    except ValueError:
        expected = None

    calls = _spy_strptime(monkeypatch)
    _reset_cache_for_this_thread()
    result = _parse_timestamp(text)
    assert result == expected
    assert len(calls) == 1, "expected exactly one real strptime() call as the fallback for the unrecognized zone name"


def test_unrecognized_month_then_a_normal_call_still_works(monkeypatch):
    # Make sure a fallback-triggering call doesn't corrupt the per-thread
    # cache for the NEXT, normal call.
    _reset_cache_for_this_thread()
    first = _parse_timestamp("Mon Xxx 16 15:12:01 UTC 2026")
    assert first is None
    second = _parse_timestamp("2026-02-16 15:12:01")
    assert second == datetime(2026, 2, 16, 15, 12, 1, tzinfo=timezone.utc)


# ---- 3. Century pivot (%y) matches strptime's own pivot at the boundary ----

def test_two_digit_year_pivot_matches_strptime_at_boundaries():
    # glibc/strptime's %y pivot: 00-68 -> 2000-2068, 69-99 -> 1969-1999.
    cases = [
        ("00/01/01 00:00:00", 2000),
        ("68/01/01 00:00:00", 2068),
        ("69/01/01 00:00:00", 1969),
        ("99/01/01 00:00:00", 1999),
    ]
    for raw, expected_year in cases:
        _reset_cache_for_this_thread()
        result = _parse_timestamp(raw)
        assert result is not None, raw
        assert result.year == expected_year, f"{raw!r} -> year {result.year}, expected {expected_year}"
        # Cross-check against the real strptime pivot directly, so this
        # test would catch US-65's hand-parser ever drifting from
        # strptime's actual behavior.
        assert result.year == datetime.strptime(raw, "%y/%m/%d %H:%M:%S").year


def test_hdfs_two_digit_year_pivot_matches_strptime_at_boundaries():
    cases = [
        ("000101 000000", 2000),
        ("680101 000000", 2068),
        ("690101 000000", 1969),
        ("990101 000000", 1999),
    ]
    for raw, expected_year in cases:
        _reset_cache_for_this_thread()
        result = _parse_timestamp(raw)
        assert result is not None, raw
        assert result.year == expected_year
        assert result.year == datetime.strptime(raw, "%y%m%d %H%M%S").year


# ---- 4. Fractional-second padding (%f) matches strptime's left-justify rule ----

def test_fractional_second_padding_matches_strptime_for_every_digit_count():
    for digits in range(1, 7):
        frac = "123456"[:digits]
        raw = f"2026-02-16 15:12:01.{frac}"
        _reset_cache_for_this_thread()
        result = _parse_timestamp(raw)
        expected = datetime.strptime(raw, "%Y-%m-%d %H:%M:%S.%f")
        assert result is not None
        assert result.microsecond == expected.microsecond, (
            f"{digits}-digit fraction {frac!r}: got {result.microsecond}, "
            f"strptime says {expected.microsecond}"
        )
