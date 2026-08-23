"""Tests for the 2026-08-19 fix to FileWatcher's three _open() call sites
(add_source(), _check_and_read()'s retry-open, and its rotation reopen) --
see watcher.py's own comments at each site for the full writeup.

Real bug this closes: Gal caught a live "OSError: [Errno 22] Invalid
argument" in PyCharm's debugger while opening a freshly-extracted
archive-member temp file (archive_ingest.py's own extraction). Before this
fix, all three _open() call sites only caught FileNotFoundError/
PermissionError -- a bare OSError (Errno 22 is neither of those) propagated
straight out of FileWatcher.add_source()/ingest_once(), through
ingest_pipeline.ingest_file() (which only catches FileWatcherError), and
killed the whole background IngestWorker thread with no error ever shown
(see test_add_logs.py's test_an_unexpected_ingest_exception_still_lets_the_
queue_continue for the full end-to-end version of this same regression,
and ingest_worker.py's own outer try/except for the second, independent
layer of defense against ANY future uncaught exception, not just this one).

These tests are deliberately narrow and don't touch the real filesystem's
error behavior (Errno 22 is Windows-specific and hard to trigger for real
on this Linux test machine) -- they monkeypatch `open` itself to raise the
exact real exception Gal hit, confirming each of the three call sites
degrades to a warning instead of an unhandled exception.
"""

import os

import pytest

from logscan_desktop_app._vendored_ingestion.watcher import FileWatcher


def _real_invalid_argument_oserror() -> OSError:
    """The exact exception class/errno Gal's own PyCharm screenshot showed
    -- not FileNotFoundError, not PermissionError, just a bare OSError."""
    return OSError(22, "Invalid argument")


def test_add_source_survives_a_bare_oserror_from_open(tmp_path, monkeypatch):
    path = str(tmp_path / "some_temp_extracted_member.txt")
    # The path doesn't even need to exist -- open() is monkeypatched below
    # to raise unconditionally, exactly simulating what Gal hit against a
    # real, freshly-written temp file that DID exist.
    warnings = []
    watcher = FileWatcher(on_line=lambda e: None, on_warning=lambda p, m: warnings.append((p, m)))

    real_open = open

    def _flaky_open(file, *args, **kwargs):
        if file == path:
            raise _real_invalid_argument_oserror()
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr("builtins.open", _flaky_open)

    # Must not raise -- this is the actual regression (before the fix, this
    # call raised OSError straight out of add_source()).
    source_id = watcher.add_source(path)

    assert source_id  # still registered, just not yet opened
    assert len(warnings) == 1
    assert warnings[0][0] == path
    assert "Invalid argument" in warnings[0][1]


def test_ingest_once_retry_open_survives_a_bare_oserror(tmp_path, monkeypatch):
    """add_source() itself never opens successfully (file doesn't exist
    yet at registration time, same as the FileNotFoundError case already
    covered), so the retry-open inside _check_and_read() (driven by
    ingest_once(), which is what every real ingest_file() call actually
    uses) is the one that hits the flaky open() this time."""
    path = str(tmp_path / "some_temp_extracted_member.txt")
    warnings = []
    watcher = FileWatcher(on_line=lambda e: None, on_warning=lambda p, m: warnings.append((p, m)))

    source_id = watcher.add_source(path)  # file doesn't exist yet -- FileNotFoundError, already handled
    assert len(warnings) == 1
    assert "not found" in warnings[0][1]

    real_open = open

    def _flaky_open(file, *args, **kwargs):
        if file == path:
            raise _real_invalid_argument_oserror()
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr("builtins.open", _flaky_open)

    # Must not raise -- this is the call ingest_file() actually drives for
    # every real single-pass ingest (ingest_once(), not poll()).
    count = watcher.ingest_once(source_id)

    assert count == 0
    assert len(warnings) == 2
    assert "Invalid argument" in warnings[1][1]


def test_rotation_reopen_survives_a_bare_oserror(tmp_path, monkeypatch):
    """The third _open() call site: after detecting rotation (the path now
    points to a different file than the open handle), reopening the new
    file also needs the same OSError handling."""
    path = tmp_path / "rotating.log"
    path.write_text("line one\n", encoding="utf-8")

    warnings = []
    events = []
    watcher = FileWatcher(on_line=lambda e: events.append(e), on_warning=lambda p, m: warnings.append((p, m)))
    source_id = watcher.add_source(str(path))
    watcher.ingest_once(source_id)
    assert len(events) == 1

    # 2026-08-20: real, Windows-only test bug -- Gal caught this running
    # the full suite on his own machine. The ORIGINAL version of this test
    # simulated rotation with `os.remove(str(path))` while
    # `FileWatcher`'s own handle from `ingest_once()` above was still
    # open -- that raised a real `PermissionError: [WinError 32] ... being
    # used by another process` on his machine. Root cause: Python's plain
    # `open()` on Windows does not grant FILE_SHARE_DELETE by default, so
    # `os.remove()` on a path with ANY open handle (even our own, in the
    # same process) fails with a real sharing violation. On Linux (where
    # this suite was originally written/run), POSIX allows unlinking a
    # file while a handle to it stays open, which is why this was never
    # caught until Gal ran it on Windows for the first time.
    #
    # Fixed by not touching the real filesystem for the "rotation" at
    # all: `os.stat` is monkeypatched to report a different inode for
    # this one path, which is exactly the signal `_check_and_read()`'s
    # rotation check (`_identity(path_st) != state.sig`) actually looks
    # at -- so this exercises the real detect-rotation/reopen code path
    # deterministically, on any OS, without any delete/rename that a
    # platform's file-locking rules could get in the way of. The file's
    # real on-disk content is never even changed; the fake stat result is
    # what makes the rotation look real.
    real_stat = os.stat
    real_result = real_stat(str(path))

    class _RotatedStat:
        st_dev = real_result.st_dev
        st_ino = real_result.st_ino + 1  # a different inode -- "renamed/replaced"
        st_size = real_result.st_size

    def _stat_reports_a_rotated_file(p, *args, **kwargs):
        if str(p) == str(path):
            return _RotatedStat()
        return real_stat(p, *args, **kwargs)

    monkeypatch.setattr(os, "stat", _stat_reports_a_rotated_file)

    real_open = open

    def _flaky_open(file, *args, **kwargs):
        if file == str(path):
            raise _real_invalid_argument_oserror()
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr("builtins.open", _flaky_open)

    # Must not raise even though rotation was detected and reopening the
    # new file fails with the same real-world OSError.
    watcher.poll()

    assert any("Invalid argument" in msg or "reopen" in msg for _, msg in warnings)
