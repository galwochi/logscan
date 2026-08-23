"""Tests for the java_uncaught_exception format (added 2026-08-18, US-24 --
the first story opened under the new "every unsupported log format gets a
numbered User Story" policy, per Gal: "we need to open USs for all log
formats we aren't support yet, please create USs from now on for every
log files format we fail to parse correctly").

Real data, not a guess from a screenshot: Gal uploaded three real Hadoop
YARN/Spark container log files from application_1485248649253_0180
(container_1485248649253_0180_01_0000012.log -- the ApplicationMaster's
own log, container_1485248649253_0180_01_000001.log -- a byte-identical
duplicate upload, and container_1485248649253_0180_01_0000021.log -- a
Spark executor log) plus three files from application_1440487435730_0039
(the same application v4.9.23's spark_log4j_slash_timestamp fix was
already built and verified against -- confirms that fix still holds and
these three are not new gaps).

The real, previously-unrecognized lines this format covers are raw JVM
uncaught-exception dumps -- Java's default Thread.UncaughtExceptionHandler
output, printed directly to stderr with NO log4j PatternLayout formatting
at all (unlike every other Hadoop/Spark fix in this project). Verified:
in the real ApplicationMaster log, exactly 2 lines start with literal
"Exception in thread " (grep-confirmed at raw lines 239 and 528), and
both are now correctly recognized with severity=ERROR, their `\\tat ...`/
"Caused by: ..." continuation lines still correctly grouped into
stack_trace exactly as before (this format doesn't touch the vendored
continuation heuristic).

Run with: python -m pytest tests/ -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

# Real content from Gal's container_1485248649253_0180_01_0000012.log
# upload (the ApplicationMaster log), lines around the two real
# "Exception in thread" dumps (raw lines 239-280, excerpted/trimmed).
_REAL_LOG_TEXT = """\
17/07/27 15:25:08 INFO ExecutorRunnable: Starting Executor Container
17/07/27 15:25:08 INFO ContainerManagementProtocolProxy: Opening proxy : mesos-slave-13:38324
Exception in thread "ContainerLauncher-2" Exception in thread "ContainerLauncher-1" java.lang.Error: org.apache.spark.SparkException: Exception while starting container container_1485248649253_0180_01_000004 on host mesos-slave-09
\tat java.util.concurrent.ThreadPoolExecutor.runWorker(ThreadPoolExecutor.java:1151)
\tat java.util.concurrent.ThreadPoolExecutor$Worker.run(ThreadPoolExecutor.java:615)
\tat java.lang.Thread.run(Thread.java:745)
Caused by: org.apache.spark.SparkException: Exception while starting container container_1485248649253_0180_01_000004 on host mesos-slave-09
\tat org.apache.spark.deploy.yarn.ExecutorRunnable.startContainer(ExecutorRunnable.scala:125)
\tat org.apache.spark.deploy.yarn.ExecutorRunnable.run(ExecutorRunnable.scala:68)
\tat java.util.concurrent.ThreadPoolExecutor.runWorker(ThreadPoolExecutor.java:1145)
\t... 2 more
17/07/27 15:25:08 INFO ExecutorRunnable: Prepared Local resources Map(__spark__.jar -> resource)
Exception in thread "ContainerLauncher-15" java.lang.Error: org.apache.spark.SparkException: Exception while starting container container_1485248649253_0180_01_000015 on host mesos-slave-16
\tat java.util.concurrent.ThreadPoolExecutor.runWorker(ThreadPoolExecutor.java:1151)
\tat java.util.concurrent.ThreadPoolExecutor$Worker.run(ThreadPoolExecutor.java:615)
\tat java.lang.Thread.run(Thread.java:745)
17/07/27 15:25:08 INFO ExecutorRunnable: Setting up ContainerLaunchContext
"""


@pytest.fixture
def container_log_file(tmp_path):
    path = tmp_path / "container_1485248649253_0180_01_0000012.log"
    path.write_text(_REAL_LOG_TEXT, encoding="utf-8")
    return str(path)


def test_exception_header_lines_are_recognized(container_log_file):
    result = ingest_file(container_log_file)
    assert not result.error
    exc_records = [r for r in result.records if r.format == "java_uncaught_exception"]
    assert len(exc_records) == 2


def test_exception_header_lines_get_severity_error(container_log_file):
    result = ingest_file(container_log_file)
    exc_records = [r for r in result.records if r.format == "java_uncaught_exception"]
    assert all(r.severity.value == "ERROR" for r in exc_records)


def test_interleaved_double_exception_line_keeps_second_threads_text_in_message(container_log_file):
    # The real YARN concurrency artifact: two ContainerLauncher threads'
    # dumps landed on ONE physical line. The pattern anchors on the FIRST
    # `Exception in thread "..."` prefix; everything after it -- including
    # the second, embedded "Exception in thread ..." -- must survive in
    # the message, not be lost or silently truncated.
    result = ingest_file(container_log_file)
    exc_records = [r for r in result.records if r.format == "java_uncaught_exception"]
    first = exc_records[0]
    assert 'Exception in thread "ContainerLauncher-1"' in first.message
    assert "java.lang.Error" in first.message
    assert "container_1485248649253_0180_01_000004" in first.message


def test_ordinary_single_exception_line_still_matches(container_log_file):
    result = ingest_file(container_log_file)
    exc_records = [r for r in result.records if r.format == "java_uncaught_exception"]
    second = exc_records[1]
    assert second.message.startswith("java.lang.Error: org.apache.spark.SparkException")
    assert "container_1485248649253_0180_01_000015" in second.message


def test_stack_trace_continuation_lines_still_group_correctly(container_log_file):
    # Confirms this new format doesn't disturb parser_layer.py's existing
    # (vendored, untouched) continuation grouping -- the "at ..." and
    # "Caused by: ..." lines following the first exception must still be
    # attached as its stack_trace, exactly as they were before this fix.
    result = ingest_file(container_log_file)
    exc_records = [r for r in result.records if r.format == "java_uncaught_exception"]
    first = exc_records[0]
    assert first.stack_trace is not None
    assert "at java.util.concurrent.ThreadPoolExecutor.runWorker" in first.stack_trace
    assert "Caused by: org.apache.spark.SparkException" in first.stack_trace
    assert "... 2 more" in first.stack_trace


def test_surrounding_real_log4j_lines_are_unaffected(container_log_file):
    # The ordinary spark_log4j_slash_timestamp-formatted lines around the
    # exception dumps must keep parsing exactly as they did before --
    # this fix must not regress the v4.9.23 fix it sits next to.
    result = ingest_file(container_log_file)
    log4j_records = [r for r in result.records if r.format == "spark_log4j_slash_timestamp"]
    assert len(log4j_records) == 4
    assert all(r.severity.value == "INFO" for r in log4j_records)


def test_no_record_is_dropped(container_log_file):
    # Every non-blank input line must still become part of some record
    # (either its own header or folded into a stack_trace) -- never
    # silently lost.
    result = ingest_file(container_log_file)
    total_lines = sum(1 for line in _REAL_LOG_TEXT.splitlines() if line.strip())
    accounted_lines = 0
    for r in result.records:
        accounted_lines += 1
        if r.stack_trace:
            accounted_lines += len(r.stack_trace.splitlines())
    assert accounted_lines == total_lines
