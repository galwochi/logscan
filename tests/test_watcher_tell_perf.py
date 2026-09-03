"""Tests for the 2026-08-24 perf fix to watcher.py's `_readlines_available()`
-- see that function's own comment (right above the `pos = None if
flush_partial_line else f.tell()` line) for the full root-cause writeup.

Real report this addresses: Gal, "still looking slow", with a real
logscan.log showing a 2.72GB conn.log ingest where each 20,000-record
chunk's `add_records()` DB insert only accounted for ~15% of the wall-clock
gap between consecutive "stored 20000/20000" log lines -- the other ~85%
happens before add_records() is ever called, in the reading/parsing stage
this file's `_readlines_available()` sits at the very start of.

Root cause: `pos = f.tell()` was called before EVERY readline(), but `pos`
is only ever consumed by the `f.seek(pos)` branch below it -- which is
unreachable whenever `flush_partial_line=True`. `ingest_once()` (US-05,
used by every "Add Logs" import including the one-shot streaming path from
US-40) always passes `flush_partial_line=True`, so for that entire code
path every tell() call was computed and then silently discarded, never
used. `TextIOWrapper.tell()` has to reconstruct decoder state rather than
return a cached counter, so this was a real, measurable cost (see the fix
comment for a direct plain-readline()-vs-tell()-every-line benchmark: ~8x
slower for 200,000 lines in-sandbox, and worse still on top of `_drain()`'s
own separate, still-necessary tell() call for byte_offset).

These tests confirm the fix precisely: no tell() call at all when
flush_partial_line=True (the "Add Logs" one-shot path this bug report is
about), and the exact pre-fix behavior --tell()-before-every-line, used
for a real seek-back on a trailing partial line -- completely unchanged
when flush_partial_line=False (poll()/live tailing)."""

import io

from logscan_desktop_app._vendored_ingestion.watcher import _readlines_available


class _TellCountingTextIO(io.StringIO):
    """Wraps io.StringIO (a real, working TextIO) to additionally count how
    many times .tell() is called, without changing any other behavior --
    StringIO's own .tell()/.seek()/.readline() are all real and correct, so
    this only adds instrumentation, not a fake/mocked file."""

    def __init__(self, initial_value: str = "") -> None:
        super().__init__(initial_value)
        self.tell_call_count = 0

    def tell(self) -> int:
        self.tell_call_count += 1
        return super().tell()


def test_flush_partial_line_true_never_calls_tell_even_once():
    # Every line ends in "\n" except the last -- this is exactly the "Add
    # Logs" one-shot shape (ingest_once() always passes
    # flush_partial_line=True), and per the fix, `pos` is never needed in
    # this mode since the only place that reads it (f.seek(pos)) is
    # unreachable when flush_partial_line=True.
    f = _TellCountingTextIO("line one\nline two\nline three (no trailing newline)")

    lines = list(_readlines_available(f, flush_partial_line=True))

    assert lines == ["line one\n", "line two\n", "line three (no trailing newline)"]
    assert f.tell_call_count == 0, (
        f"expected zero tell() calls with flush_partial_line=True (this is exactly "
        f"the dead-code path the 2026-08-24 perf fix removes), got {f.tell_call_count}"
    )


def test_flush_partial_line_false_still_calls_tell_and_still_seeks_back_correctly():
    # Live-tailing shape: a trailing line with no newline yet (still being
    # written) must be withheld, and the file position must be rewound to
    # before that partial line so a later poll() can pick up the complete
    # line once the rest of it has been written -- this is the ONE case
    # `pos`/tell() is genuinely needed for, and the fix must not touch it.
    f = _TellCountingTextIO("line one\nline two\npartial line no newline yet")

    lines = list(_readlines_available(f, flush_partial_line=False))

    assert lines == ["line one\n", "line two\n"]
    # tell() must still be called (at least once per line attempted,
    # matching pre-fix behavior exactly) -- this mode is untouched by the fix.
    assert f.tell_call_count > 0, (
        "flush_partial_line=False must still call tell() -- it's needed for the "
        "real f.seek(pos) rewind below, and this fix must not change tailing behavior"
    )
    # And the rewind must have actually worked: the file position is back at
    # the START of "partial line no newline yet" (byte 18 -- "line one\n" is
    # 9 chars, "line two\n" is 9 more), not left sitting at EOF where that
    # partial line would be lost. A later poll() reading from here picks up
    # the WHOLE line once the rest of it has been written, not a
    # duplicate/truncated one.
    assert f.tell() == len("line one\nline two\n")
    assert f.read() == "partial line no newline yet"


def test_flush_partial_line_true_reads_far_fewer_tell_calls_than_false_for_the_same_file():
    # Direct, quantified regression guard: for the SAME input, the
    # streaming "Add Logs" mode (flush_partial_line=True) must make
    # dramatically fewer tell() calls than live-tailing mode
    # (flush_partial_line=False) -- if a future change accidentally
    # reintroduces an unconditional tell() call, this test catches it
    # even if the two single-mode tests above are individually satisfied.
    content = "line\n" * 500 + "trailing partial, no newline"

    f_streaming = _TellCountingTextIO(content)
    list(_readlines_available(f_streaming, flush_partial_line=True))

    f_tailing = _TellCountingTextIO(content)
    list(_readlines_available(f_tailing, flush_partial_line=False))

    assert f_streaming.tell_call_count == 0
    assert f_tailing.tell_call_count >= 500
