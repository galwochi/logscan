"""Tests for the 2026-08-19 fix to parser_layer.py's multi-line
continuation grouping (US-39): a real Kryo `KryoException`'s
"Serialization trace:" block was fragmenting one real ERROR log entry
into five bogus records, one of which (a bare "context (...)" line) then
silently absorbed the ENTIRE rest of the real Java stack trace.

Real bug report: Gal asked "Please open bug to fix the severity to error
due to kryo exception", with a Log Explorer screenshot showing a row with
severity UNKNOWN, no real timestamp (fell back to ingestion time), message
text "context (com.skybox.view.invocation.Invocation)", and a record-detail
panel containing real Tomcat/Catalina stack frames
(org.apache.catalina.connector.OutputBuffer.realWriteBytes, etc.). He then
provided the real raw debug.log excerpt this file's fixture is built from
verbatim (copied exactly as pasted, not retyped/paraphrased).

Root cause, confirmed by reading parser_layer.py's `_CONTINUATION_PATTERNS`
directly: none of the existing patterns matched any of the 4 real,
non-indented lines Kryo emits between its exception header and the actual
(tab-indented, correctly-continuing) Java stack frames:

    Serialization trace:
    fwObjectsGraphString (com.skybox.view.transfer.modelview.HostGroupView)
    response (com.skybox.view.invocation.InvocationContext)
    context (com.skybox.view.invocation.Invocation)
        at com.esotericsoftware.kryo.io.Output.flush(Output.java:188)
        ...

Each of those 4 lines has zero leading whitespace and doesn't match "at ",
"Caused by:", "... N more", a bare Exception/Error class name, or
"Suppressed:" -- so each one, in turn, closed whatever record was
currently open and started a brand new standalone "unrecognized" record.
The last of the four ("context (...)") then became the record that ALL
the subsequent tab-indented "at ..."/"Caused by:"/"Suppressed:" lines
correctly continued onto -- just onto the WRONG record, since the real
ERROR header line (matched via the existing log4j-style pattern) was
several fragments back by that point, orphaned with almost none of its
real stack trace attached.

Fix: two new entries in `_CONTINUATION_PATTERNS` -- a literal match for
Kryo's fixed "Serialization trace:" header line, and a narrow
"identifier (dotted.Class.Name)" shape for the trace lines themselves.
See parser_layer.py's own comment at the new patterns for the full
writeup.
"""

from logscan_desktop_app._vendored_ingestion.parser_layer import group_into_records
from logscan_desktop_app._vendored_ingestion.normalizer import Normalizer
from logscan_desktop_app._vendored_ingestion.watcher import RawLineEvent

# Real content, copied verbatim from Gal's own debug.log paste (2026-08-19,
# US-39) -- not retyped or paraphrased. This is the exact excerpt he sent,
# a real Kryo serialization failure during a Skybox View servlet response,
# preceded and followed by real, ordinary DEBUG lines from the same file.
_REAL_KRYO_EXCERPT = """\
2020-01-16 14:06:34,023 DEBUG [skybox.telekom.intra ] {findTicketViews-0.0.0.0-8443-26} [com.skybox.view.invocation.AbstractInvoker] (AbstractInvoker.java:72) <gyarmati1ta630@127.0.0.1:DASHBOARD:1> Server request: {clazz=interface com.skybox.view.logic.netmodel.NetModelServiceLocal,method={name=findTicketViews}}
2020-01-16 14:06:34,074 DEBUG [skybox.telekom.intra ] {findTicketViews-0.0.0.0-8443-26} [com.skybox.view.entity.dao.TicketAnalysis] (TicketAnalysis.java:223) <gyarmati1ta630@127.0.0.1:DASHBOARD:1> Selecting types [Access Change] in ticket analysis
2020-01-16 14:06:34,177 DEBUG [skybox.telekom.intra ] {findTicketViews-0.0.0.0-8443-26} [com.skybox.view.entity.dao.TicketAnalysis] (TicketAnalysis.java:2471) <gyarmati1ta630@127.0.0.1:DASHBOARD:1> ticket analysis in user context gyarmati1ta630
2020-01-16 14:06:34,180 DEBUG [skybox.telekom.intra ] {findTicketViews-0.0.0.0-8443-26} [com.skybox.view.util.Gauge] (Gauge.java:115) <gyarmati1ta630@127.0.0.1:DASHBOARD:1> EXTRAS -- Elapsed time: 0.0 seconds, Used heap delta: 22MB (41054MB --> 41077MB), Total heap: 78000MB, Active threads: 208
2020-01-16 14:06:39,609 DEBUG [skybox.telekom.intra ] {Thread-0.0.0.0-8443-1} [com.skybox.view.util.Gauge] (Gauge.java:115) <bajmoczib@10.3.87.156:SFA:1> Serialization -- Elapsed time: 1042.0 seconds, Used heap delta: -978MB (38718MB --> 37739MB), Total heap: 78001MB, Active threads: 208
2020-01-16 14:06:39,610 ERROR [skybox.telekom.intra ] {Thread-0.0.0.0-8443-1} [org.apache.catalina.core.ContainerBase.[jboss.web].[localhost].[/skyboxview/management].[businessserviceinvoker]] (StandardWrapperValve.java:283) Servlet.service() for servlet businessserviceinvoker threw exception
com.esotericsoftware.kryo.KryoException: ClientAbortException:  java.net.SocketException: Connection timed out (Write failed)
Serialization trace:
fwObjectsGraphString (com.skybox.view.transfer.modelview.HostGroupView)
response (com.skybox.view.invocation.InvocationContext)
context (com.skybox.view.invocation.Invocation)
\tat com.esotericsoftware.kryo.io.Output.flush(Output.java:188)
\tat com.esotericsoftware.kryo.io.Output.require(Output.java:164)
\tat com.esotericsoftware.kryo.io.Output.writeString_slow(Output.java:467)
\tat com.esotericsoftware.kryo.io.Output.writeString(Output.java:368)
\tat com.esotericsoftware.kryo.serializers.DefaultSerializers$StringSerializer.write(DefaultSerializers.java:194)
\tat org.apache.catalina.connector.CoyoteAdapter.service(CoyoteAdapter.java:330)
\tat java.lang.Thread.run(Thread.java:748)
\tSuppressed: com.esotericsoftware.kryo.KryoException: ClientAbortException:  javax.net.ssl.SSLException: Connection has been shutdown: javax.net.ssl.SSLException: java.net.SocketException: Connection timed out (Write failed)
\t\tat com.esotericsoftware.kryo.io.Output.flush(Output.java:188)
\t\tat com.esotericsoftware.kryo.io.Output.close(Output.java:196)
\t\t... 22 more
\tCaused by: ClientAbortException:  javax.net.ssl.SSLException: Connection has been shutdown: javax.net.ssl.SSLException: java.net.SocketException: Connection timed out (Write failed)
\t\tat org.apache.catalina.connector.OutputBuffer.realWriteBytes(OutputBuffer.java:399)
\t\tat org.apache.tomcat.util.buf.ByteChunk.flushBuffer(ByteChunk.java:449)
\t\t... 32 more
Caused by: ClientAbortException:  java.net.SocketException: Connection timed out (Write failed)
\tat org.apache.catalina.connector.OutputBuffer.realWriteBytes(OutputBuffer.java:399)
\tat com.esotericsoftware.kryo.io.Output.flush(Output.java:186)
\t... 45 more
\t[CIRCULAR REFERENCE:java.net.SocketException: Connection timed out (Write failed)]
2020-01-16 14:06:47,243 DEBUG [skybox.telekom.intra ] {Thread-0.0.0.0-8443-12} [com.skybox.view.invocation.ProxyFactory] (ProxyFactory.java:322) <bozoki1andrc25@127.0.0.1:DASHBOARD:1> Client request: <https://127.0.0.1:8443> {clazz=interface com.skybox.view.changemanager.logic.controllers.ChangeManagerServiceLocal}
2020-01-16 14:06:47,255 DEBUG [skybox.telekom.intra ] {findAccessChangeTicketViewById-0.0.0.0-8443-26} [com.skybox.view.invocation.AbstractInvoker] (AbstractInvoker.java:72) <gyarmati1ta630@127.0.0.1:DASHBOARD:1> Server request: {clazz=interface com.skybox.view.changemanager.logic.controllers.ChangeManagerServiceLocal}
2020-01-16 14:06:47,257 DEBUG [skybox.telekom.intra ] {findAccessChangeTicketViewById-0.0.0.0-8443-26} [com.skybox.view.entity.dao.TicketAnalysis] (TicketAnalysis.java:209) <gyarmati1ta630@127.0.0.1:DASHBOARD:1> Selecting all types in ticket analysis by unknown context
"""


def _events_from_text(text: str):
    events = []
    for i, line in enumerate(text.splitlines(), start=1):
        events.append(
            RawLineEvent(
                source_id="src1",
                file_path="debug.log",
                line_number=i,
                byte_offset=0,
                raw_text=line,
                detected_at=0.0,
            )
        )
    return events


def test_the_real_error_line_and_its_full_kryo_stack_trace_group_into_one_record():
    events = _events_from_text(_REAL_KRYO_EXCERPT)
    records = list(group_into_records(events))

    error_records = [r for r in records if "threw exception" in r.header_event.raw_text]
    assert len(error_records) == 1, "the ERROR header line must produce exactly one logical record"
    error_record = error_records[0]

    # The whole real Kryo dump -- the "Serialization trace:" block AND
    # every "at .../Caused by:/Suppressed:/... N more" line that follows
    # -- must now be part of THIS record's continuation text, not
    # fragmented off into standalone records.
    assert error_record.is_multiline
    assert "Serialization trace:" in error_record.continuation_text
    assert "fwObjectsGraphString (com.skybox.view.transfer.modelview.HostGroupView)" in error_record.continuation_text
    assert "response (com.skybox.view.invocation.InvocationContext)" in error_record.continuation_text
    assert "context (com.skybox.view.invocation.Invocation)" in error_record.continuation_text
    assert "at org.apache.catalina.connector.OutputBuffer.realWriteBytes(OutputBuffer.java:399)" in error_record.continuation_text
    assert "[CIRCULAR REFERENCE:java.net.SocketException: Connection timed out (Write failed)]" in error_record.continuation_text


def test_no_bogus_standalone_records_for_the_kryo_trace_lines():
    """Before the fix, "Serialization trace:" and each "fieldName (Class)"
    line became its own standalone unrecognized record. None of them
    should appear as a header_event any more -- they must all now be
    continuation lines of the real ERROR record."""
    events = _events_from_text(_REAL_KRYO_EXCERPT)
    records = list(group_into_records(events))

    header_texts = [r.header_event.raw_text for r in records]
    assert "Serialization trace:" not in header_texts
    assert "fwObjectsGraphString (com.skybox.view.transfer.modelview.HostGroupView)" not in header_texts
    assert "response (com.skybox.view.invocation.InvocationContext)" not in header_texts
    assert "context (com.skybox.view.invocation.Invocation)" not in header_texts


def test_real_error_record_ends_up_with_severity_error_not_unknown():
    """The actual end-to-end regression: once grouping is correct, the
    existing, untouched log4j-style-format + normalizer severity mapping
    (already proven for every other ERROR line in this codebase) takes
    over -- no format-specific severity code needed for this fix."""
    events = _events_from_text(_REAL_KRYO_EXCERPT)
    records = list(group_into_records(events))
    error_records = [r for r in records if "threw exception" in r.header_event.raw_text]
    assert len(error_records) == 1

    normalizer = Normalizer()
    normalized = normalizer.normalize(error_records[0])
    assert normalized.severity.value == "ERROR"
    assert normalized.format != "unrecognized"


def test_ordinary_debug_lines_immediately_around_the_exception_are_unaffected():
    """The DEBUG lines before and after the exception block -- including
    one that legitimately contains the word "Serialization" itself (a
    Gauge.java timing log, "Serialization -- Elapsed time: ..."), which
    must NOT be confused with Kryo's literal "Serialization trace:"
    header -- must each still become their own correctly-matched,
    single-line DEBUG record, completely unaffected by this fix."""
    events = _events_from_text(_REAL_KRYO_EXCERPT)
    records = list(group_into_records(events))

    gauge_records = [r for r in records if "Serialization -- Elapsed time" in r.header_event.raw_text]
    assert len(gauge_records) == 1
    assert not gauge_records[0].is_multiline
    assert gauge_records[0].format != "unrecognized"

    ticket_records = [r for r in records if "Selecting all types in ticket analysis" in r.header_event.raw_text]
    assert len(ticket_records) == 1
    assert not ticket_records[0].is_multiline


def test_the_next_real_log_line_after_the_exception_correctly_closes_it():
    """The next real, format-matching DEBUG line (`Client request: ...`)
    must close the ERROR record and start its own -- confirming the fix
    doesn't over-absorb lines past the real end of the exception dump."""
    events = _events_from_text(_REAL_KRYO_EXCERPT)
    records = list(group_into_records(events))

    client_request_records = [r for r in records if "Client request:" in r.header_event.raw_text]
    assert len(client_request_records) == 1
    assert not client_request_records[0].is_multiline

    error_records = [r for r in records if "threw exception" in r.header_event.raw_text]
    assert "Client request:" not in error_records[0].continuation_text
