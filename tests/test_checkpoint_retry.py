"""Regression tests for the v4.9.35 WAL-checkpoint retry fix.

Real evidence (Gal's `logscan.log`, 2026-08-19): `PRAGMA
wal_checkpoint(TRUNCATE)` came back `busy=1` -- not an exception, just a
result row saying it couldn't fully complete because another connection
still held an active read snapshot on older WAL frames -- at both existing
checkpoint call sites (`search_service.py`'s post-large-insert checkpoint
and `schema.py`'s startup-bloat checkpoint). Both call sites tried exactly
ONCE and silently gave up on busy=1, leaving the WAL bloated (up to
3699.7MB in Gal's real logs) until some unrelated later opportunity
happened to succeed -- directly causing the "UI hang for several seconds
while searching/moving from tab to tab" he reported, since every read
against a bloated WAL has to reconcile the whole file.

`checkpoint_wal_truncate_with_retry()` (schema.py) is the fix: a shared,
bounded retry loop (10 attempts x 0.5s delay, sized from the real
evidence -- both real busy=1 cases in Gal's log resolved within 2-3
seconds) now used by both call sites instead of each trying once inline.

These tests exercise the helper directly against a fake connection that
returns scripted `(busy, log_pages, checkpointed_pages)` rows, so the
retry/give-up/exception paths are deterministic and don't depend on
actually racing a second real SQLite connection. `time.sleep` is
monkeypatched to a no-op so the give-up path (which sleeps 9 times at
0.5s each) doesn't slow the suite down -- the *values* passed to sleep
are still asserted on, so a regression that changes the delay or attempt
count would still be caught.

v4.9.152 (2026-09-08): the helper gained a `mode` parameter (defaults to
"TRUNCATE", unchanged) so `schema._checkpoint_if_wal_already_bloated()`
could switch to "PASSIVE" -- real evidence (Gal's logscan.log) showed a
single `PRAGMA wal_checkpoint(TRUNCATE)` call at that call site blocking
for 136.5 real seconds, and, in the same session, contributing to a
`sqlite3.OperationalError: database is locked` once contention got
severe enough to exceed even this app's 300s busy-timeout ceiling.
PASSIVE never blocks. `_ScriptedConnection` now records the exact SQL
each call received so these two new tests can confirm which mode
actually gets sent, on top of the four pre-existing tests below (which
never pass `mode`, so they keep covering the default/TRUNCATE path
`search_service.py`'s post-insert call site still uses, completely
unchanged).

Run with: python -m pytest tests/test_checkpoint_retry.py -v
"""

import sqlite3

import pytest

from logscan_desktop_app._vendored_storage import schema
from logscan_desktop_app._vendored_storage.schema import checkpoint_wal_truncate_with_retry


class _ScriptedConnection:
    """Fake connection whose `.execute("PRAGMA wal_checkpoint...")` returns
    a pre-scripted sequence of (busy, log_pages, checkpointed_pages) rows,
    one per call -- standing in for a real SQLite connection hitting
    busy=1 some number of times before (or without ever) resolving."""

    def __init__(self, results):
        self._results = list(results)
        self.calls = 0
        self.sql_calls = []

    def execute(self, sql, *args, **kwargs):
        assert "wal_checkpoint" in sql.lower(), f"unexpected statement: {sql}"
        self.calls += 1
        self.sql_calls.append(sql)
        row = self._results[self.calls - 1]

        class _Cursor:
            def fetchone(_self):
                return row

        return _Cursor()


@pytest.fixture(autouse=True)
def _no_real_sleeping(monkeypatch):
    """Every test in this file exercises the retry loop's *logic*, not
    real wall-clock timing -- patch schema.time.sleep to a no-op (but
    still record what it was called with) so a full give-up run (9
    sleeps x 0.5s = 4.5s) doesn't slow the suite down."""
    calls = []
    monkeypatch.setattr(schema.time, "sleep", lambda seconds: calls.append(seconds))
    return calls


def test_succeeds_immediately_when_first_attempt_is_not_busy(_no_real_sleeping):
    conn = _ScriptedConnection([(0, 100, 100)])
    checkpoint_wal_truncate_with_retry(conn, "test: immediate-success")
    assert conn.calls == 1
    assert _no_real_sleeping == [], "should never sleep if the very first attempt succeeds"


def test_retries_past_busy_results_and_then_succeeds(_no_real_sleeping):
    # Mirrors the real evidence: busy=1 a couple of times, then busy=0 --
    # e.g. Gal's log resolving from busy at 14:01:59 to clear by 14:02:02.
    conn = _ScriptedConnection([
        (1, 500, 100),
        (1, 500, 250),
        (0, 500, 500),
    ])
    checkpoint_wal_truncate_with_retry(conn, "test: eventual-success")
    assert conn.calls == 3
    assert _no_real_sleeping == [0.5, 0.5], (
        "should sleep once between each retry (2 sleeps for 2 busy results "
        f"before success), got: {_no_real_sleeping}"
    )


def test_gives_up_after_all_attempts_still_busy(_no_real_sleeping, caplog):
    # Always busy=1 -- e.g. a reader that genuinely never finishes. The
    # helper must exhaust its bounded budget and return quietly rather
    # than retrying forever or raising.
    conn = _ScriptedConnection([(1, 500, 100)] * schema._CHECKPOINT_RETRY_ATTEMPTS)
    with caplog.at_level("WARNING"):
        checkpoint_wal_truncate_with_retry(conn, "test: give-up")

    assert conn.calls == schema._CHECKPOINT_RETRY_ATTEMPTS
    # One sleep between each attempt, none after the final one.
    assert _no_real_sleeping == [0.5] * (schema._CHECKPOINT_RETRY_ATTEMPTS - 1)
    assert any("still busy after" in message for message in caplog.messages), (
        f"expected a give-up warning to be logged, got: {caplog.messages}"
    )


def test_default_mode_still_sends_truncate(_no_real_sleeping):
    # search_service.py's post-large-insert call site never passes `mode`,
    # so the default must keep sending exactly what it always has --
    # TRUNCATE -- unchanged by the v4.9.152 addition of the parameter.
    conn = _ScriptedConnection([(0, 100, 100)])
    checkpoint_wal_truncate_with_retry(conn, "test: default-mode")
    assert conn.sql_calls == ["PRAGMA wal_checkpoint(TRUNCATE)"]


def test_passive_mode_sends_passive_not_truncate(_no_real_sleeping):
    # schema._checkpoint_if_wal_already_bloated() (the startup/new-ingest
    # call site) now passes mode="PASSIVE" -- confirm the actual PRAGMA
    # text sent reflects that, and never falls back to TRUNCATE.
    conn = _ScriptedConnection([(0, 100, 100)])
    checkpoint_wal_truncate_with_retry(conn, "test: passive-mode", mode="PASSIVE")
    assert conn.sql_calls == ["PRAGMA wal_checkpoint(PASSIVE)"]


def test_exception_on_first_attempt_is_swallowed_with_no_retry(_no_real_sleeping, caplog):
    class _RaisingConnection:
        def __init__(self):
            self.calls = 0

        def execute(self, sql, *args, **kwargs):
            self.calls += 1
            raise sqlite3.OperationalError("simulated failure")

    conn = _RaisingConnection()
    with caplog.at_level("WARNING"):
        checkpoint_wal_truncate_with_retry(conn, "test: exception")  # must not raise

    assert conn.calls == 1, "an exception should be swallowed on the spot, never retried"
    assert _no_real_sleeping == [], "should never sleep after an exception"
    assert any("failed (non-fatal)" in message for message in caplog.messages), (
        f"expected a failure warning to be logged, got: {caplog.messages}"
    )

    # Note: a real end-to-end busy=1 scenario (a second real connection
    # holding an open read snapshot while this one checkpoints) was tried
    # here and dropped -- against a real SQLite file, `PRAGMA
    # wal_checkpoint(TRUNCATE)` blocks on the connection's own
    # busy_timeout (300s, see `_BUSY_TIMEOUT_SECONDS`) while a concurrent
    # writer/committer is in play, rather than reliably returning a
    # same-call busy=1 result row the way Gal's real log shows it doing in
    # production. Reproducing the exact production interleaving would
    # need real multi-process contention, not a same-process thread, and
    # risks a genuinely hanging test. The four scripted tests above
    # already cover the helper's actual logic (retry/success/give-up/
    # exception) deterministically and fast; `test_startup_wal_checkpoint.py`
    # and `test_search_service.py` separately cover the real, file-backed,
    # non-contended checkpoint-shrinks-the-WAL path end-to-end.
