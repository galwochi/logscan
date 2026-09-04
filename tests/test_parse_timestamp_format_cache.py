"""Regression tests for the 2026-08-25 per-thread "last winning format"
cache in _parse_timestamp() (normalizer.py) -- see that function's own
comment above `_last_format_index` for the full root-cause writeup.

Short version: a real py-spy dump against Gal's live process, taken while
three imports of different files (different timestamp shapes) were
running concurrently, caught the ingest thread "(active+gil)" inside
`datetime.strptime()`'s `getlocale()` call -- a real, non-trivial
per-call tax the 2026-08-24 epoch fast path doesn't help with, since
that fix only applies to Zeek/HPC's epoch-shaped timestamps. Within one
ingest worker thread, essentially every line comes from the same file
and therefore the same timestamp shape, so remembering which of the 11
named formats won last time and trying it first turns "up to 11
strptime() calls per line" into "1 strptime() call per line" in the
steady state.

**2026-08-27 update (US-65):** a later py-spy dump showed that even the
ONE remaining strptime() call this cache leaves in place still pays a
real per-call locale.getlocale() tax -- so US-65 replaced the strptime
call itself with a hand-rolled, locale-free parser (see
test_parse_timestamp_locale_bypass_fastpath.py). This cache is still
exactly as valuable as before: it now determines which of the 12
(regex, hand-parser) pairs in `_TIMESTAMP_FAST_PARSERS` gets tried
first, instead of which strptime format string does. The tests below
were updated to count regex-match attempts against
`_TIMESTAMP_FAST_PARSERS` instead of `datetime.strptime()` calls -- same
claims, same invariants, just measured at the new layer where the work
actually happens now.

These tests cover three things:
  1. Correctness is untouched by this file -- already covered
     exhaustively by test_parse_timestamp_epoch_fastpath.py's parity
     cases, which still pass unchanged with this fix in place.
  2. The cache actually reduces how many formats get tried on repeated
     calls with the same shape (the actual performance claim).
  3. The cache is per-thread, not global -- two threads parsing two
     different formats concurrently don't thrash each other's cache.
  4. A stale/wrong cache (this thread last saw a different shape) still
     falls through to the full list and returns the correct answer --
     correctness never depends on the cache being right, only speed
     does.

Run with: python -m pytest tests/test_parse_timestamp_format_cache.py -v
"""

import threading
from datetime import datetime, timezone

from logscan_desktop_app._vendored_ingestion import normalizer
from logscan_desktop_app._vendored_ingestion.normalizer import _parse_timestamp


def _spy_strptime(monkeypatch):
    """Wraps normalizer.datetime.strptime to record every call, the same
    monkeypatch technique test_parse_timestamp_epoch_fastpath.py already
    uses (datetime is an immutable C type, so the module-level `datetime`
    name is what gets patched, not the class itself). Post-US-65, this
    should record ZERO calls for any of the 12 known shapes -- kept
    around for tests that want to confirm that explicitly."""
    calls = []
    real_datetime = normalizer.datetime

    class _SpyStrptime(real_datetime):
        @classmethod
        def strptime(cls, text, fmt):
            calls.append((text, fmt))
            return real_datetime.strptime(text, fmt)

    monkeypatch.setattr(normalizer, "datetime", _SpyStrptime)
    return calls


class _CountingRegex:
    """Wraps a compiled regex's .match(), recording every text it's
    called with. re.Pattern is an immutable C type (like datetime), so
    the fix is the same shape as _spy_strptime above: replace the
    *list* `_TIMESTAMP_FAST_PARSERS` holds (a plain, patchable list),
    not the regex objects inside it."""

    def __init__(self, pattern, calls):
        self._pattern = pattern
        self._calls = calls

    def match(self, text):
        self._calls.append(text)
        return self._pattern.match(text)


def _spy_fast_parser_attempts(monkeypatch):
    """Records which _TIMESTAMP_FAST_PARSERS index(es) get tried, in
    order, for each _parse_timestamp() call made after this is set up --
    this is where "how many formats did we try" now lives post-US-65,
    since a hit no longer needs strptime at all."""
    calls = []
    wrapped = [
        (_CountingRegex(regex, calls), hand_parse)
        for regex, hand_parse in normalizer._TIMESTAMP_FAST_PARSERS
    ]
    monkeypatch.setattr(normalizer, "_TIMESTAMP_FAST_PARSERS", wrapped)
    return calls


def _reset_cache_for_this_thread():
    normalizer._last_format_index.value = None


def test_second_call_with_same_shape_only_tries_one_format(monkeypatch):
    _reset_cache_for_this_thread()
    calls = _spy_fast_parser_attempts(monkeypatch)

    # A late-in-the-list format (index 9, "%Y-%m-%d %H:%M:%S.%f") -- on a
    # cold cache this must try formats 0-9 (10 regex attempts) before
    # succeeding on index 9 (the 10th attempt).
    first = _parse_timestamp("2017-05-14 19:39:01.445")
    assert first == datetime(2017, 5, 14, 19, 39, 1, 445000, tzinfo=timezone.utc)
    assert len(calls) == 10, f"expected the cold-cache full scan to try 10 formats, got {len(calls)}"

    calls.clear()
    # Same shape again -- with the format now cached, this must be exactly
    # ONE attempt (the cached format's regex, straight to a match), not
    # another 10-deep scan.
    second = _parse_timestamp("2017-05-14 20:01:02.999")
    assert second == datetime(2017, 5, 14, 20, 1, 2, 999000, tzinfo=timezone.utc)
    assert len(calls) == 1, f"expected the warm-cache call to try exactly 1 format, got {len(calls)}"

    # And post-US-65, none of this should have touched datetime.strptime()
    # at all -- both shapes above are hand-parseable.
    strptime_calls = _spy_strptime(monkeypatch)
    third = _parse_timestamp("2017-05-14 21:00:00.001")
    assert third == datetime(2017, 5, 14, 21, 0, 0, 1000, tzinfo=timezone.utc)
    assert strptime_calls == [], "expected the warm-cache hand-parse path to never call datetime.strptime()"


def test_cache_miss_falls_through_to_full_list_and_still_returns_correct_result(monkeypatch):
    _reset_cache_for_this_thread()

    # Warm the cache on one shape...
    first = _parse_timestamp("2026-02-16 15:12:01")
    assert first == datetime(2026, 2, 16, 15, 12, 1, tzinfo=timezone.utc)

    # ...then parse a DIFFERENT shape. The stale cache (pointing at
    # "%Y-%m-%d %H:%M:%S") must not corrupt or block this -- it should
    # fail the cached format, fall through to the rest of the list in
    # original order, find the right one, and return the correct value.
    second = _parse_timestamp("15/09/01 18:14:40")
    assert second == datetime(2015, 9, 1, 18, 14, 40, tzinfo=timezone.utc)

    # And the cache should now have re-locked onto the new shape.
    calls = _spy_fast_parser_attempts(monkeypatch)
    third = _parse_timestamp("15/09/02 09:00:00")
    assert third == datetime(2015, 9, 2, 9, 0, 0, tzinfo=timezone.utc)
    assert len(calls) == 1, "cache should have re-locked onto the new shape after the fall-through"


def test_cache_is_per_thread_not_shared_globally():
    # Two threads, each repeatedly parsing a DIFFERENT timestamp shape --
    # if the cache were a plain global instead of thread-local, one
    # thread's writes would corrupt the other's, and at least one of them
    # would eventually get a wrong/None result. Every result across both
    # threads must be correct, every single time, for this to prove
    # there's no cross-thread interference.
    results = {"a": [], "b": []}
    errors = []

    def worker_a():
        try:
            for _ in range(200):
                dt = _parse_timestamp("2026-02-16 15:12:01")
                results["a"].append(dt == datetime(2026, 2, 16, 15, 12, 1, tzinfo=timezone.utc))
        except Exception as exc:  # pragma: no cover -- defensive, surfaced via errors list
            errors.append(exc)

    def worker_b():
        try:
            for _ in range(200):
                dt = _parse_timestamp("15/09/01 18:14:40")
                results["b"].append(dt == datetime(2015, 9, 1, 18, 14, 40, tzinfo=timezone.utc))
        except Exception as exc:  # pragma: no cover -- defensive, surfaced via errors list
            errors.append(exc)

    t1 = threading.Thread(target=worker_a)
    t2 = threading.Thread(target=worker_b)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert not errors, f"worker thread(s) raised: {errors}"
    assert len(results["a"]) == 200 and all(results["a"]), "thread A got a wrong result at least once"
    assert len(results["b"]) == 200 and all(results["b"]), "thread B got a wrong result at least once"


def test_no_two_named_formats_match_the_same_real_example():
    # Empirical mutual-exclusivity check backing this fix's correctness
    # argument (see _last_format_index's own comment): reordering which
    # format is tried first can only change the answer if two formats
    # could both match the same string. None of them do, for any of this
    # module's own real-world example timestamps.
    #
    # 2026-09-03 (US-82): this now goes through _try_timestamp_format()
    # (the real function _parse_timestamp()'s cache actually calls) rather
    # than calling datetime.strptime() directly against every raw format
    # string. Real reason: honeypot_* formats' new
    # "%Y-%m-%dT%H:%M:%S.%f%z" entry and lsp_log/claude_tool_call's
    # existing "%Y-%m-%dT%H:%M:%S.%fZ" entry DO textually collide under
    # raw strptime (Python's own %z directive is documented to also
    # accept a bare "Z" as UTC) -- but never collide in the ACTUAL
    # dispatch path this test exists to protect, because
    # _try_timestamp_format() always checks each format's own strict fast
    # regex first (see _TIMESTAMP_FAST_PARSERS), and those two formats'
    # regexes are genuinely disjoint (one requires a literal "Z", the
    # other requires a literal numeric [+-]HHMM offset -- confirmed
    # neither example matches the other's regex). Testing the real
    # dispatch function instead of bypassing it is a strictly more
    # accurate test of the invariant this test's own docstring describes.
    examples = [
        "2020-06-09 08:53:41,884",
        "2026-02-16 15:12:01",
        "02-16-2026 15:12",
        "02/16/2026 15:12:01.123456",
        "2026-02-16T13:26:34.771Z",
        "2026-02-16T13:26:34.771000",
        "Mon Feb 16 15:12:01 UTC 2026",
        "16-02-2026 15:12:01.123456",
        "15/09/01 18:14:40",
        "2017-05-14 19:39:01.445",
        "01/Jan/2017:02:16:51 -0800",
        "081109 203518",
        "Thu Jun 09 06:07:04 2005",
        "2014-09-27T05:04:46.363+0000",
        "20171223-22:15:29:606",
    ]
    assert len(examples) == len(normalizer._TIMESTAMP_FORMATS)

    for i, example in enumerate(examples):
        matches = []
        for j in range(len(normalizer._TIMESTAMP_FORMATS)):
            if normalizer._try_timestamp_format(example, j) is not None:
                matches.append(j)
        assert matches == [i], f"example {example!r} matched format indices {matches}, expected only [{i}]"
