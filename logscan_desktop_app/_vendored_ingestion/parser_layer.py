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
]


def _looks_like_continuation(text: str) -> bool:
    return any(p.match(text) for p in _CONTINUATION_PATTERNS)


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
            _looks_like_continuation(text) or self._open_record.format == "skybox_trace"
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
