"""Tests for the yarn_expired_token_detail and yarn_system_time_sync_note
formats (added 2026-08-18, continuing the "every unsupported log format
gets a numbered User Story" policy from US-24).

Real data, not a guess from a screenshot: Gal uploaded two files --
container_1485248649253_0187_02_0000011.log and logscan.log -- with
"another instance of messages with unknown severity". This is the exact
gap v4.9.26's own writeup already disclosed but deliberately did not fix
at the time: two lines that sit inside a YarnException's "Caused by:"
block --

    This token is expired. current time is <ts> found <ts>
    Note: System times on machines may be out of sync. Check system time and time zones.

-- have no leading whitespace and don't match any of parser_layer.py's
vendored continuation patterns, so they break out of the preceding
YarnException record as their own standalone "unrecognized"/UNKNOWN
records instead of folding into its stack_trace.

Verified against the real, complete 580-line
container_1485248649253_0187_02_0000011.log: grep-confirmed exactly 3
occurrences of each line (raw lines 178/199/557 for "This token is
expired...", 179/200/558 for "Note: System times..."). Before this fix:
54 unrecognized/UNKNOWN records in that file (per v4.9.27's writeup).
After this fix: 48 (the 6 lines above are now correctly classified,
leaving only the already-disclosed "===...===" / "YARN executor launch
context:" banner lines, which carry no real severity signal at all and
stay out of scope here).

This fix does NOT re-attach these two lines to the YarnException record
they're really part of -- doing that would require changing
parser_layer.py's vendored continuation heuristic, which stays out of
scope per this project's established convention. What it fixes is the
actual visible symptom Gal reported: these lines no longer show a
misleading severity=UNKNOWN.

Run with: python -m pytest tests/ -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

# Real content from Gal's container_1485248649253_0187_02_0000011.log
# upload, raw lines 165-203 (excerpted/trimmed) -- two full occurrences
# of the "This token is expired.../Note: System times..." pair, each
# sitting inside a real YarnException "Caused by:" block, surrounded by
# real spark_log4j_slash_timestamp and java_uncaught_exception lines so
# this test also proves the fix doesn't disturb either of those.
_REAL_LOG_TEXT = """\
17/07/27 21:38:36 INFO ContainerManagementProtocolProxy: Opening proxy : mesos-slave-09:51130
17/07/27 21:38:36 INFO ContainerManagementProtocolProxy: Opening proxy : mesos-slave-15:33449
17/07/27 21:38:36 INFO ContainerManagementProtocolProxy: Opening proxy : mesos-slave-22:42600
Exception in thread "ContainerLauncher-3" Exception in thread "ContainerLauncher-2" java.lang.Error: org.apache.spark.SparkException: Exception while starting container container_1485248649253_0187_02_000005 on host mesos-slave-09
\tat java.util.concurrent.ThreadPoolExecutor.runWorker(ThreadPoolExecutor.java:1151)
\tat java.util.concurrent.ThreadPoolExecutor$Worker.run(ThreadPoolExecutor.java:615)
\tat java.lang.Thread.run(Thread.java:745)
Caused by: org.apache.spark.SparkException: Exception while starting container container_1485248649253_0187_02_000005 on host mesos-slave-09
\tat org.apache.spark.deploy.yarn.ExecutorRunnable.startContainer(ExecutorRunnable.scala:125)
\tat org.apache.spark.deploy.yarn.ExecutorRunnable.run(ExecutorRunnable.scala:68)
\tat java.util.concurrent.ThreadPoolExecutor.runWorker(ThreadPoolExecutor.java:1145)
\t... 2 more
Caused by: org.apache.hadoop.yarn.exceptions.YarnException: Unauthorized request to start container.
This token is expired. current time is 1501163118927 found 1501162978221
Note: System times on machines may be out of sync. Check system time and time zones.
\tat sun.reflect.NativeConstructorAccessorImpl.newInstance0(Native Method)
\tat sun.reflect.NativeConstructorAccessorImpl.newInstance(NativeConstructorAccessorImpl.java:57)
\tat sun.reflect.DelegatingConstructorAccessorImpl.newInstance(DelegatingConstructorAccessorImpl.java:45)
\tat java.lang.reflect.Constructor.newInstance(Constructor.java:526)
\tat org.apache.hadoop.yarn.api.records.impl.pb.SerializedExceptionPBImpl.instantiateException(SerializedExceptionPBImpl.java:168)
\tat org.apache.hadoop.yarn.api.records.impl.pb.SerializedExceptionPBImpl.deSerialize(SerializedExceptionPBImpl.java:106)
\tat org.apache.hadoop.yarn.client.api.impl.NMClientImpl.startContainer(NMClientImpl.java:206)
\tat org.apache.spark.deploy.yarn.ExecutorRunnable.startContainer(ExecutorRunnable.scala:122)
\t... 4 more
java.lang.Error: org.apache.spark.SparkException: Exception while starting container container_1485248649253_0187_02_000004 on host mesos-slave-15
\tat java.util.concurrent.ThreadPoolExecutor.runWorker(ThreadPoolExecutor.java:1151)
\tat java.util.concurrent.ThreadPoolExecutor$Worker.run(ThreadPoolExecutor.java:615)
\tat java.lang.Thread.run(Thread.java:745)
Caused by: org.apache.spark.SparkException: Exception while starting container container_1485248649253_0187_02_000004 on host mesos-slave-15
\tat org.apache.spark.deploy.yarn.ExecutorRunnable.startContainer(ExecutorRunnable.scala:125)
\tat org.apache.spark.deploy.yarn.ExecutorRunnable.run(ExecutorRunnable.scala:68)
\tat java.util.concurrent.ThreadPoolExecutor.runWorker(ThreadPoolExecutor.java:1145)
\t... 2 more
Caused by: org.apache.hadoop.yarn.exceptions.YarnException: Unauthorized request to start container.
This token is expired. current time is 1501162988520 found 1501162978220
Note: System times on machines may be out of sync. Check system time and time zones.
\tat sun.reflect.NativeConstructorAccessorImpl.newInstance0(Native Method)
\tat sun.reflect.NativeConstructorAccessorImpl.newInstance(NativeConstructorAccessorImpl.java:57)
\tat sun.reflect.DelegatingConstructorAccessorImpl.newInstance(DelegatingConstructorAccessorImpl.java:45)
"""


@pytest.fixture
def container_log_file(tmp_path):
    path = tmp_path / "container_1485248649253_0187_02_0000011.log"
    path.write_text(_REAL_LOG_TEXT, encoding="utf-8")
    return str(path)


def test_expired_token_lines_are_recognized(container_log_file):
    result = ingest_file(container_log_file)
    assert not result.error
    token_records = [r for r in result.records if r.format == "yarn_expired_token_detail"]
    assert len(token_records) == 2


def test_expired_token_lines_get_severity_error(container_log_file):
    result = ingest_file(container_log_file)
    token_records = [r for r in result.records if r.format == "yarn_expired_token_detail"]
    assert all(r.severity.value == "ERROR" for r in token_records)


def test_expired_token_message_text_is_preserved(container_log_file):
    result = ingest_file(container_log_file)
    token_records = [r for r in result.records if r.format == "yarn_expired_token_detail"]
    assert token_records[0].message == (
        "This token is expired. current time is 1501163118927 found 1501162978221"
    )
    assert token_records[1].message == (
        "This token is expired. current time is 1501162988520 found 1501162978220"
    )


def test_system_time_sync_note_lines_are_recognized(container_log_file):
    result = ingest_file(container_log_file)
    sync_records = [r for r in result.records if r.format == "yarn_system_time_sync_note"]
    assert len(sync_records) == 2


def test_system_time_sync_note_lines_get_severity_info(container_log_file):
    # This is Hadoop/YARN's own generic troubleshooting hint text, not
    # itself an error condition -- unlike the token-expiry detail line
    # right above it, which unconditionally describes a real failure.
    result = ingest_file(container_log_file)
    sync_records = [r for r in result.records if r.format == "yarn_system_time_sync_note"]
    assert all(r.severity.value == "INFO" for r in sync_records)


def test_system_time_sync_note_message_text_is_preserved(container_log_file):
    result = ingest_file(container_log_file)
    sync_records = [r for r in result.records if r.format == "yarn_system_time_sync_note"]
    assert all(
        r.message == "Note: System times on machines may be out of sync. Check system time and time zones."
        for r in sync_records
    )


def test_surrounding_java_uncaught_exception_lines_are_unaffected(container_log_file):
    # This fix sits right next to v4.9.26's java_uncaught_exception fix
    # in the same file -- must not regress it. Only 1 of the 2
    # "java.lang.Error: ..." lines in this excerpt is genuinely prefixed
    # with 'Exception in thread "..."' (the other, real to the source
    # file, is a bare "java.lang.Error: ..." line with no such prefix --
    # correctly NOT matched by this format, not a regression).
    result = ingest_file(container_log_file)
    exc_records = [r for r in result.records if r.format == "java_uncaught_exception"]
    assert len(exc_records) == 1
    assert all(r.severity.value == "ERROR" for r in exc_records)


def test_surrounding_spark_log4j_lines_are_unaffected(container_log_file):
    # Same reasoning for v4.9.23's spark_log4j_slash_timestamp fix.
    result = ingest_file(container_log_file)
    log4j_records = [r for r in result.records if r.format == "spark_log4j_slash_timestamp"]
    assert len(log4j_records) == 3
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


def test_no_record_is_unrecognized(container_log_file):
    # Before this fix, every "This token is expired.../Note: System
    # times..." line in this excerpt fell through to
    # format="unrecognized". After this fix, none should.
    result = ingest_file(container_log_file)
    unrecognized = [r for r in result.records if r.format == "unrecognized"]
    assert unrecognized == []
