"""Tests for the log4j_internal_diagnostic format (added 2026-08-18, second
half of US-24 -- the story opened under the "every unsupported log format
gets a numbered User Story" policy, per Gal: "we need to open USs for all
log formats we aren't support yet, please create USs from now on for every
log files format we fail to parse correctly").

Real data, not a guess from a screenshot: this is the EXACT file from Gal's
original bug-report screenshot --
container_1485248649253_0187_02_000001.log -- which he tracked down and
uploaded after the first half of US-24 (java_uncaught_exception) had
already shipped against a different application's files. Verified against
the real, complete 580-line file: 0 lines dropped, only the two literal
`log4j:ERROR ...` lines from the original screenshot (raw lines 1 and 26)
were UNKNOWN before this fix, and both now correctly show severity=ERROR.

`log4j:ERROR ...` is log4j's own internal self-diagnostic output (emitted
by org.apache.log4j.helpers.LogLog when log4j fails to initialize itself),
printed to stderr with no PatternLayout formatting and no timestamp --
distinct from every other log line in the file, which log4j itself
formats via spark_log4j_slash_timestamp once it does initialize.

Run with: python -m pytest tests/ -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

# Real content from Gal's container_1485248649253_0187_02_000001.log
# upload, raw lines 1-30 verbatim (the file's literal first 26 lines --
# log4j's self-diagnostic dump -- plus the first few real
# spark_log4j_slash_timestamp lines that follow it).
_REAL_LOG_TEXT = """\
log4j:ERROR setFile(null,true) call failed.
java.io.FileNotFoundException: /opt/hdfs/spark.log (Permission denied)
\tat java.io.FileOutputStream.open(Native Method)
\tat java.io.FileOutputStream.<init>(FileOutputStream.java:221)
\tat java.io.FileOutputStream.<init>(FileOutputStream.java:142)
\tat org.apache.log4j.FileAppender.setFile(FileAppender.java:294)
\tat org.apache.log4j.FileAppender.activateOptions(FileAppender.java:165)
\tat org.apache.log4j.DailyRollingFileAppender.activateOptions(DailyRollingFileAppender.java:223)
\tat org.apache.log4j.config.PropertySetter.activate(PropertySetter.java:307)
\tat org.apache.log4j.config.PropertySetter.setProperties(PropertySetter.java:172)
\tat org.apache.log4j.config.PropertySetter.setProperties(PropertySetter.java:104)
\tat org.apache.log4j.PropertyConfigurator.parseAppender(PropertyConfigurator.java:842)
\tat org.apache.log4j.PropertyConfigurator.parseCategory(PropertyConfigurator.java:768)
\tat org.apache.log4j.PropertyConfigurator.configureRootCategory(PropertyConfigurator.java:648)
\tat org.apache.log4j.PropertyConfigurator.doConfigure(PropertyConfigurator.java:514)
\tat org.apache.log4j.PropertyConfigurator.doConfigure(PropertyConfigurator.java:580)
\tat org.apache.log4j.helpers.OptionConverter.selectAndConfigure(OptionConverter.java:526)
\tat org.apache.log4j.LogManager.<clinit>(LogManager.java:127)
\tat org.apache.spark.Logging$class.initializeLogging(Logging.scala:121)
\tat org.apache.spark.Logging$class.initializeIfNecessary(Logging.scala:106)
\tat org.apache.spark.Logging$class.log(Logging.scala:50)
\tat org.apache.spark.deploy.yarn.ApplicationMaster$.log(ApplicationMaster.scala:635)
\tat org.apache.spark.deploy.yarn.ApplicationMaster$.main(ApplicationMaster.scala:649)
\tat org.apache.spark.deploy.yarn.ExecutorLauncher$.main(ApplicationMaster.scala:674)
\tat org.apache.spark.deploy.yarn.ExecutorLauncher.main(ApplicationMaster.scala)
log4j:ERROR Either File or DatePattern options are not set for appender [FILE].
17/07/27 21:38:33 INFO ApplicationMaster: Registered signal handlers for [TERM, HUP, INT]
17/07/27 21:38:34 INFO ApplicationMaster: ApplicationAttemptId: appattempt_1485248649253_0187_000002
17/07/27 21:38:35 INFO SecurityManager: Changing view acls to: yarn,curi
17/07/27 21:38:35 INFO SecurityManager: Changing modify acls to: yarn,curi
"""


@pytest.fixture
def container_log_file(tmp_path):
    path = tmp_path / "container_1485248649253_0187_02_000001.log"
    path.write_text(_REAL_LOG_TEXT, encoding="utf-8")
    return str(path)


def test_both_log4j_error_lines_are_recognized(container_log_file):
    result = ingest_file(container_log_file)
    assert not result.error
    recs = [r for r in result.records if r.format == "log4j_internal_diagnostic"]
    assert len(recs) == 2


def test_both_log4j_error_lines_get_severity_error(container_log_file):
    result = ingest_file(container_log_file)
    recs = [r for r in result.records if r.format == "log4j_internal_diagnostic"]
    assert all(r.severity.value == "ERROR" for r in recs)


def test_first_line_message_and_stack_trace(container_log_file):
    result = ingest_file(container_log_file)
    recs = [r for r in result.records if r.format == "log4j_internal_diagnostic"]
    first = recs[0]
    assert first.message == "setFile(null,true) call failed."
    assert first.stack_trace is not None
    assert "java.io.FileNotFoundException: /opt/hdfs/spark.log (Permission denied)" in first.stack_trace
    assert "at java.io.FileOutputStream.open(Native Method)" in first.stack_trace
    assert "at org.apache.spark.deploy.yarn.ExecutorLauncher.main(ApplicationMaster.scala)" in first.stack_trace


def test_second_line_has_no_stack_trace(container_log_file):
    # The second log4j:ERROR line (raw line 26) has no exception dump after
    # it -- it must stand alone, not accidentally swallow the following
    # real INFO lines as a "stack trace".
    result = ingest_file(container_log_file)
    recs = [r for r in result.records if r.format == "log4j_internal_diagnostic"]
    second = recs[1]
    assert second.message == "Either File or DatePattern options are not set for appender [FILE]."
    assert not second.stack_trace


def test_surrounding_real_log4j_lines_are_unaffected(container_log_file):
    # The ordinary spark_log4j_slash_timestamp-formatted INFO lines that
    # follow must keep parsing exactly as before -- this fix must not
    # regress the v4.9.23/v4.9.26 fixes it sits next to.
    result = ingest_file(container_log_file)
    normal_recs = [r for r in result.records if r.format == "spark_log4j_slash_timestamp"]
    assert len(normal_recs) == 4
    assert all(r.severity.value == "INFO" for r in normal_recs)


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
