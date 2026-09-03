"""Tests for the US-60 fix (2026-08-26): YARN container-diagnostics and
JVM thread-dump continuation lines no longer fragment into bogus UNKNOWN
records.

Gal opened US-60 with a screenshot of real, currently-UNKNOWN-severity
rows from `container_1445182159119_0018_02_000001.log`, with messages
"Container killed on request. Exit code is 137" and "Container exited
with a non-zero exit code 137". He then uploaded a real, complete
`Hadoop.zip` (978 real container_*.log files across 55 real
applications, 49MB, 183,274 total records) -- the exact file the
original screenshot came from is
`application_1445182159119_0018/container_1445182159119_0018_02_000001.log`.

Investigation found this is NOT a missing LOG_FORMATS pattern -- these
files already parse almost entirely correctly via the existing
`log4j_style_level_bracket_thread` pattern (shipped v4.9.23). The real
gap is a continuation-grouping one, same class of bug as the Kryo
`Serialization trace:` fix (US-39): two fixed-shape lines with no
leading whitespace (a YARN "Container killed on request..."/"Container
exited with a non-zero exit code..." pair, and a JVM jstack-style thread
dump's "N active threads"/"Thread N (name):" header lines) weren't
recognized as continuations of the real log4j header line above them,
so each became its own standalone unrecognized/UNKNOWN record.

Verified against the COMPLETE real 978-file, 183,274-record zip before
writing this file: 0 unrecognized records with a non-blank message
remain (genuinely blank lines still correctly land as their own
`blank_line`-tagged records, unaffected by this fix). These tests use
real excerpted lines from that real zip, verbatim.

Run with: python -m pytest tests/test_hadoop_yarn_container_killed_and_thread_dump_grouping.py -v
"""

from logscan_desktop_app.ingest_pipeline import ingest_file

# Real lines, verbatim, from Gal's uploaded Hadoop.zip,
# application_1445144423722_0022/container_1445144423722_0022_01_000001.log
# (lines 654-656 -- the Container-killed diagnostics pair).
_CONTAINER_KILLED_LOG = (
    "2015-10-18 18:03:56,096 INFO [AsyncDispatcher event handler] "
    "org.apache.hadoop.mapreduce.v2.app.job.impl.TaskAttemptImpl: "
    "Diagnostics report from attempt_1445144423722_0022_m_000003_0: "
    "Container killed by the ApplicationMaster.\n"
    "Container killed on request. Exit code is 137\n"
    "Container exited with a non-zero exit code 137\n"
    "\n"
    "2015-10-18 18:03:56,531 INFO [IPC Server handler 22 on 29630] "
    "org.apache.hadoop.mapred.TaskAttemptListenerImpl: Progress of "
    "TaskAttempt attempt_1445144423722_0022_m_000001_0 is : 0.8966434\n"
)

# Real lines, verbatim, from Gal's uploaded Hadoop.zip,
# application_1445144423722_0022/container_1445144423722_0022_01_000006.log
# (lines 147-154 -- the start of a JVM thread-dump block, trimmed).
_THREAD_DUMP_LOG = (
    "2015-10-18 18:05:50,587 INFO [communication thread] "
    "org.apache.hadoop.mapred.Task: Process Thread Dump: Communication "
    "exception\n"
    "12 active threads\n"
    "Thread 21 (SpillThread):\n"
    "  State: WAITING\n"
    "  Blocked count: 0\n"
    "  Waited count: 6\n"
    "  Waiting on java.util.concurrent.locks.AbstractQueuedSynchronizer"
    "$ConditionObject@2e498b1\n"
    "  Stack:\n"
    "    sun.misc.Unsafe.park(Native Method)\n"
    "Thread 20 (org.apache.hadoop.hdfs.PeerCache@60ec1f20):\n"
    "  State: TIMED_WAITING\n"
)


def _ingest(tmp_path, name, content):
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return ingest_file(str(path))


def test_container_killed_lines_fold_into_the_real_diagnostics_record(tmp_path):
    result = _ingest(
        tmp_path, "container_1445144423722_0022_01_000001.log", _CONTAINER_KILLED_LOG
    )
    assert not result.error
    # 3 records: the diagnostics header (now carrying both continuation
    # lines), the genuinely-blank line between the two log4j headers
    # (correctly its own blank_line record, per US-46 -- unaffected by
    # this fix), and the unrelated Progress line -- NOT 5 (which is what
    # this looked like before the fix: header + 2 bogus unrecognized rows
    # + the blank line + the Progress line).
    assert len(result.records) == 3
    diag = result.records[0]
    assert diag.format == "log4j_style_level_bracket_thread"
    assert diag.severity.value == "INFO"
    assert diag.message == (
        "Diagnostics report from attempt_1445144423722_0022_m_000003_0: "
        "Container killed by the ApplicationMaster."
    )


def test_container_killed_continuation_lines_are_captured_in_stack_trace(tmp_path):
    result = _ingest(
        tmp_path, "container_1445144423722_0022_01_000001.log", _CONTAINER_KILLED_LOG
    )
    diag = result.records[0]
    assert diag.stack_trace == (
        "Container killed on request. Exit code is 137\n"
        "Container exited with a non-zero exit code 137"
    )


def test_container_killed_lines_no_longer_appear_as_their_own_unknown_records(tmp_path):
    result = _ingest(
        tmp_path, "container_1445144423722_0022_01_000001.log", _CONTAINER_KILLED_LOG
    )
    messages = [r.message for r in result.records]
    assert "Container killed on request. Exit code is 137" not in messages
    assert "Container exited with a non-zero exit code 137" not in messages
    assert not any(r.format == "unrecognized" and r.message.strip() for r in result.records)


def test_thread_dump_header_lines_fold_into_the_real_process_thread_dump_record(tmp_path):
    result = _ingest(
        tmp_path, "container_1445144423722_0022_01_000006.log", _THREAD_DUMP_LOG
    )
    assert not result.error
    assert len(result.records) == 1
    rec = result.records[0]
    assert rec.format == "log4j_style_level_bracket_thread"
    assert rec.severity.value == "INFO"
    assert rec.message == "Process Thread Dump: Communication exception"


def test_thread_dump_continuation_is_captured_in_stack_trace_including_indented_frames(tmp_path):
    result = _ingest(
        tmp_path, "container_1445144423722_0022_01_000006.log", _THREAD_DUMP_LOG
    )
    rec = result.records[0]
    assert rec.stack_trace.startswith("12 active threads\nThread 21 (SpillThread):")
    assert "Thread 20 (org.apache.hadoop.hdfs.PeerCache@60ec1f20):" in rec.stack_trace
    assert "sun.misc.Unsafe.park(Native Method)" in rec.stack_trace


def test_thread_dump_lines_no_longer_appear_as_their_own_unknown_records(tmp_path):
    result = _ingest(
        tmp_path, "container_1445144423722_0022_01_000006.log", _THREAD_DUMP_LOG
    )
    assert not any(r.format == "unrecognized" and r.message.strip() for r in result.records)


def test_an_unrelated_bare_number_line_does_not_falsely_continue_as_a_thread_dump(tmp_path):
    # Defensive: "12 active threads" is a narrow, anchored pattern -- a
    # bare number on its own line (no open record, or an unrelated
    # context) should NOT be swallowed silently. With no open record at
    # all, it becomes its own standalone unrecognized record, same as
    # any other unmatched line with nothing to attach to.
    result = _ingest(tmp_path, "standalone.log", "42\n")
    assert len(result.records) == 1
    assert result.records[0].format == "unrecognized"
    assert result.records[0].message == "42"


# ==== End-to-end: the real record is findable via the UI, not just parsed ====

def test_container_killed_record_is_findable_via_severity_filter(qtbot, tmp_path):
    from logscan_desktop_app.main_window import MainWindow

    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]

    path = tmp_path / "container_1445144423722_0022_01_000001.log"
    path.write_text(_CONTAINER_KILLED_LOG, encoding="utf-8")
    win._views["add-logs"].ingest_paths([str(path)])
    qtbot.waitUntil(lambda: win.search_service.count() == 3, timeout=15000)

    # Default view shows 2, not 3 -- the genuinely-blank line is hidden by
    # default (US-46), unaffected by this fix.
    assert explorer.results_table.rowCount() == 2

    for sev, checkbox in explorer._severity_checks.items():
        checkbox.setChecked(sev == "INFO")
    assert explorer.results_table.rowCount() == 2
