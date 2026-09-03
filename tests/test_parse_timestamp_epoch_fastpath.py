"""Regression tests for the 2026-08-24 epoch-fast-path reordering in
_parse_timestamp() (normalizer.py) -- see that function's own docstring
comment for the full root-cause writeup.

Short version: Gal ran `py-spy dump --pid <PID>` against his live,
actively-ingesting process (a 2.72GB Zeek conn.log import) at my request,
investigating a "same search, sometimes fast sometimes slow" report.
Two separate dumps, minutes apart, both caught the ingest thread
"(active+gil)" deep inside _parse_timestamp()'s old strptime loop. Zeek's
timestamp shape ("1445499126.906705", an epoch with fractional seconds)
used to have to fail all 11 _TIMESTAMP_FORMATS strptime() attempts before
falling through to the epoch-with-fraction regex that used to sit at the
very bottom of the function -- 11 raised-and-caught ValueErrors per line,
for every single line of the file. Benchmarked at ~97x slower than
checking the epoch shape first (27.590s vs 0.285s for 200,000 calls on a
real conn.log timestamp -- see /tmp/bench_ts.py, not checked in).

These tests cover two different things:
  1. Correctness parity -- every timestamp shape this module has ever
     supported (11 named strptime formats + bare epoch + epoch-with-
     fraction + None/empty/garbage) must return the exact same result
     before and after the reordering. This is NOT a performance-only
     change; a mistake here would silently corrupt timestamps.
  2. Proof the fast path is actually taken -- a monkeypatched
     datetime.strptime that raises if ever called proves the epoch
     shapes never reach the strptime loop at all (not just "happen to be
     fast", but structurally bypass the expensive path entirely).

Run with: python -m pytest tests/ -v
"""

from datetime import datetime, timezone

import pytest

from logscan_desktop_app._vendored_ingestion import normalizer
from logscan_desktop_app._vendored_ingestion.normalizer import _parse_timestamp


# ---- 1. Correctness parity across every supported shape ----

# (input, expected) -- expected values hand-verified against the old
# (pre-2026-08-24) implementation's actual output for each case.
_CASES = [
    ("2020-06-09 08:53:41,884", datetime(2020, 6, 9, 8, 53, 41, 884000, tzinfo=timezone.utc)),
    ("2026-02-16 15:12:01", datetime(2026, 2, 16, 15, 12, 1, tzinfo=timezone.utc)),
    ("02-16-2026 15:12", datetime(2026, 2, 16, 15, 12, tzinfo=timezone.utc)),
    ("02/16/2026 15:12:01.123456", datetime(2026, 2, 16, 15, 12, 1, 123456, tzinfo=timezone.utc)),
    ("2026-02-16T13:26:34.771Z", datetime(2026, 2, 16, 13, 26, 34, 771000, tzinfo=timezone.utc)),
    # pycharm_bracket_iso, 7-digit fraction -- exercises the truncate-to-6-digits regex.
    ("2026-02-16T13:26:34.7710000", datetime(2026, 2, 16, 13, 26, 34, 771000, tzinfo=timezone.utc)),
    ("Mon Feb 16 15:12:01 UTC 2026", datetime(2026, 2, 16, 15, 12, 1, tzinfo=timezone.utc)),
    ("16-02-2026 15:12:01.123456", datetime(2026, 2, 16, 15, 12, 1, 123456, tzinfo=timezone.utc)),
    ("15/09/01 18:14:40", datetime(2015, 9, 1, 18, 14, 40, tzinfo=timezone.utc)),
    ("2017-05-14 19:39:01.445", datetime(2017, 5, 14, 19, 39, 1, 445000, tzinfo=timezone.utc)),
    # hpc_cluster_numbered_event: bare Unix epoch, real value from Gal's HPC.log.
    ("1141674579", datetime(2006, 3, 6, 19, 49, 39, tzinfo=timezone.utc)),
    # zeek_conn_data_row / zeek_modbus_data_row: epoch with fraction, real
    # value from Gal's uploaded modbus.1.log.
    ("1445499126.906705", datetime(2015, 10, 22, 7, 32, 6, tzinfo=timezone.utc)),
    ("not a timestamp at all", None),
    ("", None),
    (None, None),
    # All-digit but not 9-10 digits long: not a valid epoch shape, and no
    # strptime format could ever match a pure-digit string either.
    ("12345", None),
    ("123456789012345", None),
]


@pytest.mark.parametrize("raw,expected", _CASES)
def test_parse_timestamp_matches_pre_fastpath_behavior(raw, expected):
    assert _parse_timestamp(raw) == expected


def test_web_access_log_ncsa_timezone_offset_shape_still_parses():
    # "%d/%b/%Y:%H:%M:%S %z" -- separate from the parametrized cases above
    # because comparing tzinfo=timezone(timedelta(...)) objects for
    # equality is exact but easy to typo by hand; asserting on the
    # UTC-normalized fields instead is clearer here.
    dt = _parse_timestamp("01/Jan/2017:02:16:51 -0800")
    assert dt is not None
    assert (dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second) == (2017, 1, 1, 2, 16, 51)
    assert dt.utcoffset().total_seconds() == -8 * 3600


# ---- 2. Proof the epoch shapes structurally bypass the strptime loop ----

# datetime.datetime is an immutable C type -- monkeypatch.setattr() can't
# rebind an attribute directly on it ("cannot set 'strptime' attribute of
# immutable type 'datetime.datetime'"). Instead, monkeypatch the *module-
# level name* `datetime` inside normalizer.py (from "from datetime import
# datetime, timezone") to point at a subclass whose overridden strptime()
# is the one _parse_timestamp() actually calls -- normalizer.py resolves
# the bare `datetime` identifier from its module globals at call time, so
# this reaches the same code path monkeypatching the real class couldn't.


def test_zeek_epoch_fraction_timestamp_never_calls_strptime(monkeypatch):
    class _BoomOnStrptime(normalizer.datetime):
        @classmethod
        def strptime(cls, *args, **kwargs):
            raise AssertionError(
                "datetime.strptime() was called for an epoch-with-fraction "
                "timestamp -- the 2026-08-24 fast path is supposed to "
                "return before the strptime loop is ever reached for this "
                "shape"
            )

    monkeypatch.setattr(normalizer, "datetime", _BoomOnStrptime)
    result = _parse_timestamp("1445499126.906705")
    assert result == datetime(2015, 10, 22, 7, 32, 6, tzinfo=timezone.utc)


def test_bare_epoch_timestamp_never_calls_strptime(monkeypatch):
    class _BoomOnStrptime(normalizer.datetime):
        @classmethod
        def strptime(cls, *args, **kwargs):
            raise AssertionError(
                "datetime.strptime() was called for a bare-epoch "
                "timestamp -- the 2026-08-24 fast path is supposed to "
                "return before the strptime loop is ever reached for this "
                "shape"
            )

    monkeypatch.setattr(normalizer, "datetime", _BoomOnStrptime)
    result = _parse_timestamp("1141674579")
    assert result == datetime(2006, 3, 6, 19, 49, 39, tzinfo=timezone.utc)


def test_named_format_shapes_also_never_call_strptime(monkeypatch):
    # 2026-08-27 (US-65) update: this test used to assert the OPPOSITE --
    # that a normal named-format timestamp still goes through
    # datetime.strptime(). That was true before US-65's hand-parser fast
    # path existed. It's no longer true: see
    # test_parse_timestamp_locale_bypass_fastpath.py for the full
    # writeup of why (datetime.strptime() pays a real per-call
    # locale.getlocale() tax even on a cache hit, so US-65 replaced the
    # strptime-based cached-format lookup with a hand-rolled parser that
    # never touches strptime for any of this module's 12 known shapes).
    # Kept here, renamed, as the "sanity check the spy technique actually
    # intercepts calls" companion to the two "never calls strptime" tests
    # above -- see test_parse_timestamp_locale_bypass_fastpath.py's
    # test_spy_technique_sanity_check_unrecognized_value_does_call_strptime
    # for the real proof that the spy still fires when it should.
    class _BoomOnStrptime(normalizer.datetime):
        @classmethod
        def strptime(cls, *args, **kwargs):
            raise AssertionError(
                "datetime.strptime() was called for a normal named-format "
                "timestamp -- US-65's hand-parser fast path is supposed to "
                "handle every one of this module's 12 known shapes without "
                "ever reaching strptime"
            )

    monkeypatch.setattr(normalizer, "datetime", _BoomOnStrptime)
    result = _parse_timestamp("2026-02-16 15:12:01")
    assert result == datetime(2026, 2, 16, 15, 12, 1, tzinfo=timezone.utc)
