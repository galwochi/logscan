"""
LogScan Parser Layer (US-06, part 1 of 2)

Implements the "Parser Layer" component from the approved US-04 architecture
doc (LogScan_US04_Architecture.docx, Section 2):

    Input:  RawLineEvent objects from the File Watcher/Tailer (US-05)
    Output: ParsedLine objects grouped into logical records (one record per
            log entry, even when that entry spans multiple physical lines
            e.g. a Java stack trace)
    Responsibilities: format detection (reusing parsers.py's LOG_FORMATS),
                       multi-line continuation grouping

This module deliberately depends on nothing from logscan_ingestion (US-05)
except duck-typing: anything with .source_id, .file_path, .line_number,
.byte_offset, .raw_text, .detected_at works as input, so this module can be
unit-tested and reused independently of the watcher.

--- Multi-line grouping: the gap flagged in US-04 ---

parsers.py's LOG_FORMATS matches one physical line at a time. Real logs
don't work that way -- a single logical error can be a header line followed
by N lines of Java stack trace, e.g. (this project's error.log):

    2020-06-09 08:53:41,884 ERROR {1005 - Cisco ASA} [com.skybox.view.util.Prefs] (Prefs.java:307) <@127.0.0.1:TASK:1> Properties file 'sb_server.properties' not found...
    java.io.FileNotFoundException: sb_server.properties (No such file or directory)
    	at java.base/java.io.FileInputStream.open0(Native Method)
    	at java.base/java.io.FileInputStream.open(FileInputStream.java:216)
    	at com.skybox.view.util.Prefs.load(Prefs.java:307)
    Caused by: java.io.IOException: ...
    	... 15 more

Feeding that straight into LOG_FORMATS produces one matched "header" record
plus 6 "unrecognized" records -- which is wrong and would flood the UI/
Detection Engine with junk. The grouping rule implemented here:

  1. A line that matches a LOG_FORMATS pattern always STARTS a new logical
     record (closing whatever record was open before it).
  2. A line that does NOT match any LOG_FORMATS pattern is a CONTINUATION of
     the currently-open record if it looks like stack-trace continuation
     text (see `_looks_like_continuation`) AND a record is currently open.
  3. A line that does not match any format and either (a) doesn't look like
     continuation text, or (b) has no open record to attach to, becomes its
     own standalone "unrecognized" record -- this is what satisfies the
     "malformed line captured as raw/unstructured without crashing" test
     step: it is never dropped, and it never raises.

This heuristic mirrors the standard approach log shippers use (e.g.
Logstash's multiline codec default pattern for Java: lines starting with
whitespace, "at ", "Caused by:", or "... N more" continue the previous
event). It is intentionally conservative: unrecognized lines only attach
when they have a strong continuation signal, so unrelated garbage lines
don't get silently swallowed into an unrelated record.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, Iterator, List, Optional

from ._vendored_parsers import LOG_FORMATS

__all__ = ["LogicalRecord", "ParserLayer", "group_into_records"]


# Lines that continue a previous record's stack trace, in order of how
# common each shape is in real JVM/.NET/Python tracebacks:
_CONTINUATION_PATTERNS = [
    re.compile(r"^\s+"),                                   # indented (tab or spaces) -- "\tat ..."
    re.compile(r"^\s*at\s+\S"),                             # unindented "at <frame>" (some loggers strip leading tab)
    re.compile(r"^\s*Caused by:\s*\S"),                     # "Caused by: <ExceptionClass>: <message>"
    re.compile(r"^\s*\.\.\.\s+\d+\s+more\s*$"),             # "... 15 more"
    re.compile(r"^[\w.$]+(?:Exception|Error)\b"),           # bare "java.io.FileNotFoundException: ..." header line
    re.compile(r"^\s*Suppressed:\s*\S"),                    # "Suppressed: <ExceptionClass>: <message>"
    re.compile(r'^\s*at\s+.*\(.*\)\s*$'),                   # belt-and-suspenders: "at X.Y(Z.java:1)" with no leading ws
    re.compile(r'^\s{2,}\S'),                                # any line with meaningful leading whitespace
    re.compile(r'^Traceback \(most recent call last\):\s*$'),  # Python traceback header
    re.compile(r'^\s*File ".*", line \d+, in \S+\s*$'),        # Python traceback frame
    # Added 2026-08-19 (US-39, real bug: Gal's debug.log, a Kryo
    # serialization exception). Kryo's KryoException dump includes a
    # "Serialization trace:" block listing the object-graph path that was
    # being serialized when the failure happened, e.g.:
    #     Serialization trace:
    #     fwObjectsGraphString (com.skybox.view.transfer.modelview.HostGroupView)
    #     response (com.skybox.view.invocation.InvocationContext)
    #     context (com.skybox.view.invocation.Invocation)
    #         at com.esotericsoftware.kryo.io.Output.flush(Output.java:188)
    #         ...
    # None of these 4 lines have any leading whitespace and none matched
    # any pattern above, so each one was being treated as the START of a
    # brand new record instead of a continuation of the real ERROR line
    # above it -- fragmenting one real log entry into five bogus ones.
    # The last fragment ("context (...)") then absorbed the ENTIRE actual
    # Java stack trace that followed (those lines DO start with a tab, so
    # they correctly continue -- just onto the wrong record), which is
    # exactly why Gal's screenshot showed a UNKNOWN-severity, no-timestamp
    # row whose detail panel contained real Tomcat/Catalina stack frames.
    re.compile(r'^Serialization trace:\s*$'),               # Kryo's own fixed block header
    re.compile(r'^[\w$]+\s+\([\w.$]+\)\s*$'),                # Kryo's own "fieldName (fully.Qualified.ClassName)" trace lines
    # Added 2026-08-26 (US-60, real bug: Gal's screenshot showed
    # `container_1445182159119_0018_02_000001.log` rows with
    # severity=UNKNOWN and messages "Container killed on request. Exit
    # code is 137" / "Container exited with a non-zero exit code 137").
    # Gal uploaded a real, complete Hadoop.zip (978 real container_*.log
    # files across 55 real applications, 49MB, 183,274 total records) --
    # confirmed this is the SAME bug class as the Kryo fix above, not a
    # missing LOG_FORMATS pattern: 98.7% of every file already parses
    # correctly via the existing `log4j_style_level_bracket_thread`
    # pattern (shipped in v4.9.23). The real gap is exactly these two
    # lines, which are the multi-line BODY of a real log4j header line
    # already parsed correctly on its own, e.g.:
    #     2015-10-18 18:03:56,096 INFO [AsyncDispatcher event handler] org.apache.hadoop.mapreduce.v2.app.job.impl.TaskAttemptImpl: Diagnostics report from attempt_1445144423722_0022_m_000003_0: Container killed by the ApplicationMaster.
    #     Container killed on request. Exit code is 137
    #     Container exited with a non-zero exit code 137
    # Neither continuation line has any leading whitespace and neither
    # matched any pattern above, so each became its own standalone
    # "unrecognized"/UNKNOWN record instead of folding into the real
    # (already correctly-parsed) INFO/WARN diagnostics line above it --
    # fragmenting one real log entry into three, and hiding the real
    # exit-code detail inside two bogus records. Verified across the
    # complete real zip: this exact pair (716 lines each, always
    # together, always immediately following a "Diagnostics report from
    # attempt_...: Container killed by the ApplicationMaster." line)
    # accounts for the overwhelming majority of this file set's 2,377
    # unrecognized records (1.30% of 183,274 total). The exit code is a
    # real variable field (only 137 -- SIGKILL -- observed in this real
    # dataset, but the shape clearly isn't fixed to that one value), so
    # both patterns generalize on `\d+` rather than hardcoding 137.
    re.compile(r'^Container killed on request\.\s*Exit code is \d+\s*$'),
    re.compile(r'^Container exited with a non-zero exit code \d+\s*$'),
    # Same investigation, a second, much smaller (~50 records total
    # across the same real zip) real continuation gap found in the same
    # file family: a JVM jstack-style thread dump, e.g.:
    #     2015-10-18 18:05:50,587 INFO [communication thread] org.apache.hadoop.mapred.Task: Process Thread Dump: Communication exception
    #     12 active threads
    #     Thread 21 (SpillThread):
    #       State: WAITING
    #       ...
    #     Thread 20 (org.apache.hadoop.hdfs.PeerCache@60ec1f20):
    #       State: TIMED_WAITING
    #       ...
    # Every indented line under a `Thread N (...):` block ("  State:",
    # "  Stack:", indented frames) already correctly continues via the
    # generic leading-whitespace pattern above -- only the two UNindented
    # header lines ("N active threads" and each "Thread N (name):" line)
    # didn't match anything, splitting one real Process-Thread-Dump log
    # entry into several bogus unrecognized fragments, same mechanism as
    # the Container-killed pair above.
    re.compile(r'^\d+ active threads\s*$'),
    re.compile(r'^Thread \d+ \(.*\):\s*$'),
    # Added 2026-08-31 (US-69 follow-up, "HDFS V2 sample" Gal pasted
    # while asking for datanode_mesos severity support): the classic
    # Hadoop daemon startup banner every Hadoop process
    # (StringUtils.startupShutdownMessage()) logs on launch, e.g.:
    #     2015-12-03 14:37:47,611 INFO ...DataNode: STARTUP_MSG:
    #     /************************************************************
    #     STARTUP_MSG: Starting DataNode
    #     STARTUP_MSG:   host = mesos-master-1/10.10.34.11
    #     STARTUP_MSG:   args = []
    #     ...
    #     ************************************************************/
    # None of the body lines have any leading whitespace and none
    # matched any pattern above, so each was becoming its own
    # standalone "unrecognized"/UNKNOWN record instead of folding into
    # the real "STARTUP_MSG:" header line above it -- same fragmenting
    # bug class as the Kryo/Container-killed/Thread-dump fixes above,
    # confirmed directly against Gal's own real pasted excerpt (ran it
    # through ingest_file() before writing this fix). Not DataNode-
    # specific -- every Hadoop daemon (NameNode, ResourceManager,
    # NodeManager, ...) logs this exact same banner shape on startup,
    # so this is a generically useful fix, not narrowly scoped to one
    # deployment.
    re.compile(r'^/\*+\s*$'),                               # banner opening delimiter "/************.../"
    re.compile(r'^\*+/\s*$'),                                # banner closing delimiter "************/"
    re.compile(r'^STARTUP_MSG:'),                             # banner body lines ("STARTUP_MSG:   host = ...")
]


def _looks_like_continuation(text: str) -> bool:
    return any(p.match(text) for p in _CONTINUATION_PATTERNS)


# Added 2026-09-02 (US-76, real evidence: 3 uploaded Snort alert.full
# files, 337,717 total real lines / 44,735 real alert blocks -- see
# _vendored_parsers.py's "snort_alert_full_header" comment for the full
# background, including the ".pcap"-extension false alarm this dataset
# already triggered once before during US-56).
#
# Deliberately a SEPARATE, narrowly-scoped pattern list rather than
# adding these shapes to the generic _CONTINUATION_PATTERNS above: every
# pattern above is a stack-trace/banner shape that's safe to recognize
# globally, on any open record. These Snort detail-line shapes are not --
# e.g. a bare "192.168.1.1:80 -> 10.0.0.1:443" nested-address line or a
# "Len: 325" line could plausibly appear as genuine unrelated content
# inside some other format's continuation text, so they're only checked
# while a "snort_alert_full_header" record is actually open (see feed()
# below), the same "scoped override, not a global relaxation" reasoning
# already used for skybox_trace just below.
#
# Each pattern here corresponds to one confirmed real line shape from the
# complete uploaded evidence, in the order they typically appear within
# one alert block:
_SNORT_ALERT_FULL_CONTINUATION_PATTERNS = [
    re.compile(r"^\[Classification: [^\]]*\] \[Priority: \d+\] *$"),        # "[Classification: ...] [Priority: N]"
    re.compile(r"^\d{2}/\d{2}-\d{2}:\d{2}:\d{2}\.\d+ \S+ -> \S+ *$"),        # "MM/DD-HH:MM:SS.ffffff src -> dst"
    re.compile(r"^[A-Za-z0-9_-]+ TTL:\d+ TOS:0x[0-9A-Fa-f]+ ID:\d+ IpLen:\d+ DgmLen:\d+.*$"),  # protocol header, e.g. "TCP TTL:64 TOS:0x0 ID:1 IpLen:20 DgmLen:60 DF"
    re.compile(r"^\S+ Seq: 0x[0-9A-Fa-f]+  Ack: 0x[0-9A-Fa-f]+  Win: 0x[0-9A-Fa-f]+  TcpLen: \d+.*$"),  # full TCP flags/Seq/Ack/Win line
    re.compile(r"^Seq: 0x[0-9A-Fa-f]+\s*$"),                                 # truncated TCP flags line (only Seq captured -- seen inside "ORIGINAL DATAGRAM DUMP" sections where the dump is cut short)
    re.compile(r"^Type:\d+  Code:\d+.*$"),                                  # ICMP "Type:N  Code:N  <description>" line
    re.compile(r"^Type: \d+  Code: \d+  Csum: \d+  Id: \d+  SeqNo: \d+\s*$"),  # alternate ICMP echo-request/reply detail line (space after colon, different field set)
    re.compile(r"^Orig: \d+ Rtime: \d+  Ttime: \d+\s*$"),                    # ICMP timestamp-reply detail line
    re.compile(r"^TCP Options.*$"),                                         # "TCP Options (N) => MSS: ... SackOK ..."
    re.compile(r"^\*\* ORIGINAL DATAGRAM DUMP:\s*$"),                       # nested payload-echo section opening marker
    re.compile(r"^\*\* END OF DUMP\s*$"),                                   # nested payload-echo section closing marker
    re.compile(r"^\S+ -> \S+\s*$"),                                         # nested src->dst address line inside a DATAGRAM DUMP section (no timestamp prefix, unlike the top-level one above)
    re.compile(r"^Len: \d+  Csum: \d+\s*$"),                                # "Len: N  Csum: N"
    re.compile(r"^Len: \d+\s*$"),                                           # "Len: N" alone (no Csum)
    re.compile(r"^\(\d+ more bytes of original packet\)\s*$"),              # dump truncation trailer, e.g. "(300 more bytes of original packet)"
    re.compile(r"^\[Xref => .*\]\s*$"),                                     # one or more "[Xref => url]" reference lines, sometimes concatenated on one physical line with no separator
]


def _looks_like_snort_alert_full_continuation(text: str) -> bool:
    return any(p.match(text) for p in _SNORT_ALERT_FULL_CONTINUATION_PATTERNS)


def _match_format(text: str) -> Optional[tuple]:
    """Try every LOG_FORMATS pattern in order (same order US-02 validated). Returns
    (format_name, groupdict) for the first match, or None."""
    for fmt_name, pattern in LOG_FORMATS:
        m = pattern.match(text)
        if m:
            return fmt_name, m.groupdict()
    return None


@dataclass
class LogicalRecord:
    """One logical log entry: a header line (matched or not) plus zero or more
    continuation lines folded in underneath it."""
    format: str  # LOG_FORMATS name, or "unrecognized"
    header_fields: Dict[str, Any]  # groupdict from the matched pattern ({} if unrecognized)
    header_event: Any  # the RawLineEvent (or duck-typed equivalent) that started this record
    continuation_events: List[Any] = field(default_factory=list)

    @property
    def continuation_text(self) -> Optional[str]:
        if not self.continuation_events:
            return None
        return "\n".join(ev.raw_text for ev in self.continuation_events)

    @property
    def is_multiline(self) -> bool:
        return bool(self.continuation_events)


class ParserLayer:
    """Stateful grouper: feed it RawLineEvents one at a time (matches the
    FileWatcher's on_line callback style from US-05), and it emits a
    completed LogicalRecord each time a new header line closes the previous
    one. Call flush() at end-of-stream to emit whatever's still open.
    """

    def __init__(self):
        self._open_record: Optional[LogicalRecord] = None

    def feed(self, event: Any) -> Optional[LogicalRecord]:
        """Returns a completed LogicalRecord if this event closed one, else None."""
        text = event.raw_text
        matched = _match_format(text)

        if matched is not None:
            fmt_name, fields = matched
            completed = self._open_record
            self._open_record = LogicalRecord(format=fmt_name, header_fields=fields, header_event=event)
            return completed

        if self._open_record is not None and (
            _looks_like_continuation(text)
            or self._open_record.format == "skybox_trace"
            or (
                self._open_record.format == "snort_alert_full_header"
                and _looks_like_snort_alert_full_continuation(text)
            )
        ):
            # 2026-08-21 (per Gal, real evidence: debug.log): a skybox_trace
            # header line's OWN message can legitimately continue onto
            # further physical lines with NO recognizable shape at all --
            # unlike a Java stack trace (which always looks like "at ...",
            # "Caused by:", indentation, etc, per _looks_like_continuation
            # above), Skybox's app-level DEBUG/INFO statements sometimes
            # dump arbitrary multi-line content straight into their own log
            # message: a free-text ticket comment field embedded verbatim
            # (real example: a "Client request: ..." dump whose userComment
            # field contained literal newlines -- "10.20.155.1 ->
            # szeremi_prod", "10.181.4.204 -> intra,systemDescription=...",
            # etc, each with zero resemblance to a stack trace), a firewall
            # access-rule field dump (real example: "FCA Query for host:
            # dataplex_dcfw-0. Flags: ..." followed by "Source Entities:
            # reth3.889(id:22108), ", "Use ranges (src): 172.28.150.72",
            # "Target Entities: ...", "Applications groups:[]", "Not:false",
            # "destSendToRanges: 1"), or a bare entity-id list (real
            # example: "Entity: id=57697; " repeated on consecutive lines
            # with no other structure). Before this fix, every one of those
            # continuation lines was becoming its own standalone
            # "unrecognized" record with severity UNKNOWN -- not because
            # LogScan couldn't determine a real severity for them, but
            # because they were never real standalone log events in the
            # first place: they're fragments of one DEBUG-level (or
            # whatever level the real header carries) record whose severity
            # was ALREADY being parsed correctly on the header line, before
            # this fix ever ran. Scoped specifically to format ==
            # "skybox_trace" (not a global relaxation of the continuation
            # rule) precisely because there's no learnable common shape to
            # require here, unlike every _CONTINUATION_PATTERNS entry above
            # -- the justification is "this one real, evidenced tool's log
            # format is known to do this", the same reasoning already
            # applied per-format everywhere else in this codebase (e.g.
            # normalizer.py's per-format severity fallbacks), not a
            # loosening of the "unrelated garbage lines don't get silently
            # swallowed" principle this module's own docstring describes.
            self._open_record.continuation_events.append(event)
            return None

        # Standalone unrecognized line: close whatever was open, emit it,
        # and immediately emit the standalone record too by returning it
        # after stashing the previous one -- but feed() can only return one
        # record per call, so we close the previous record here and treat
        # THIS event as already fully closed (it has no continuations yet).
        completed = self._open_record
        self._open_record = LogicalRecord(format="unrecognized", header_fields={}, header_event=event)
        if completed is not None:
            return completed
        return None

    def flush(self) -> Optional[LogicalRecord]:
        """Call once the input stream has ended to get the last open record."""
        completed = self._open_record
        self._open_record = None
        return completed


def group_into_records(events: Iterable[Any]) -> Iterator[LogicalRecord]:
    """Convenience batch/test wrapper around ParserLayer for a finite sequence
    of already-collected RawLineEvents (e.g. everything read from a static
    file). Yields one LogicalRecord per logical log entry, in order."""
    layer = ParserLayer()
    for event in events:
        record = layer.feed(event)
        if record is not None:
            yield record
    tail = layer.flush()
    if tail is not None:
        yield tail
