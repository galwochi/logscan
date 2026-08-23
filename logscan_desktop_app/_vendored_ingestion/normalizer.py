"""
LogScan Normalizer (US-06, part 2 of 2)

Consumes LogicalRecord objects from the Parser Layer (parser_layer.py) and
produces the Normalized Log Record -- the schema the approved US-04
architecture doc defines as the contract between the Parser Layer and
Storage & Index (SQLite + FTS5), and everything downstream of it (Detection
Engine, UI).

Fields (per LogScan_US04_Architecture.docx, Section 3 -- "Normalized Log
Record schema"): id, timestamp, severity, source, logger, message,
stack_trace, tags, raw_line, format, redacted_fields, file_offset,
line_number, ingested_at. (file_offset and line_number are kept as two
concrete fields here, both covered by that schema's "file_offset/line_number"
entry.)

Also implements the redaction priority order confirmed in US-01:
  1. passwords
  2. passkeys
  3. emails
  4. tokens / key-exchange secrets
  5. card-like numbers (2026-08-23, US-19 -- closes the fast-follow this
     docstring used to flag as not-yet-implemented; see the "card" rule's
     own comment below for the Luhn-checksum design that keeps it from
     mangling ordinary long digit runs -- order IDs, thread IDs, etc.)
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional

from .parser_layer import LogicalRecord

__all__ = ["Severity", "NormalizedLogRecord", "Normalizer"]

# US-41 (2026-08-20): KAVRemover trace logs carry no date at all in-line
# (just HH:MM:SS.mmm) -- the date only exists in the source FILENAME
# (e.g. kavremvr_20260804_020727_pid_12008.log). Confirmed directly with
# Gal (asked explicitly rather than assumed) that deriving the date from
# the filename is preferred here over this codebase's usual "fall back to
# ingestion time" treatment for date-less formats (pfSense's BSD syslog,
# cisco_ios_syslog's year-less uptime stamp, etc.) -- this is the first
# format in this codebase to do so. Matches only the 8-digit YYYYMMDD
# segment; the trailing _HHMMSS_pid_PID part of the filename is ignored
# here since the line's own HH:MM:SS.mmm is more precise than the
# filename's start-of-run time.
_KAVREMOVER_FILENAME_DATE_RE = re.compile(r"(\d{8})_\d{6}")


class Severity(str, Enum):
    TRACE = "TRACE"
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARN = "WARN"
    ERROR = "ERROR"
    FATAL = "FATAL"
    UNKNOWN = "UNKNOWN"


_SEVERITY_ALIASES = {
    "TRACE": Severity.TRACE,
    "FINEST": Severity.TRACE,
    "FINER": Severity.TRACE,
    "DEBUG": Severity.DEBUG,
    "FINE": Severity.DEBUG,
    "CONFIG": Severity.DEBUG,
    "INFO": Severity.INFO,
    "INFORMATION": Severity.INFO,
    "NOTICE": Severity.INFO,
    "WARN": Severity.WARN,
    "WARNING": Severity.WARN,
    "ERROR": Severity.ERROR,
    "ERR": Severity.ERROR,
    "SEVERE": Severity.ERROR,
    "FATAL": Severity.FATAL,
    "CRITICAL": Severity.FATAL,
    "CRIT": Severity.FATAL,
    "EMERG": Severity.FATAL,
    # fortinet_kv_log (parsers.py, US-28): FortiOS's own documented log
    # `level` field spells this value out in full ("emergency"), not the
    # syslog-style abbreviation "EMERG" already aliased above -- a real,
    # documented FortiOS value (not yet evidenced in one of Gal's real
    # sample lines, which only showed notice/alert/warning), added here
    # rather than in a format-scoped fallback since it's a generically
    # useful spelling, same reasoning as "NORMAL" below.
    "EMERGENCY": Severity.FATAL,
    "ALERT": Severity.FATAL,
    # hpc_cluster_numbered_event (parsers.py): "normal" is a real value
    # seen in Gal's pasted HPC.log sample lines ("<state> temperature",
    # message="normal"/"warning"/"critical") -- nothing existing covered it.
    "NORMAL": Severity.INFO,
}


def _normalize_severity(raw: Optional[str]) -> Severity:
    if not raw:
        return Severity.UNKNOWN
    return _SEVERITY_ALIASES.get(raw.strip().upper(), Severity.UNKNOWN)


# ---- Timestamp parsing: try every format seen across LOG_FORMATS, best-effort ----
# Each entry: (strptime pattern, whether the parsed value already has a year/date)
_TIMESTAMP_FORMATS = [
    "%Y-%m-%d %H:%M:%S,%f",       # skybox_* formats: 2020-06-09 08:53:41,884
    "%Y-%m-%d %H:%M:%S",          # skybox_bracket_component (inside brackets): 2026-02-16 15:12:01
    "%m-%d-%Y %H:%M",             # mm_dd_yyyy_colon
    "%m/%d/%Y %H:%M:%S.%f",       # office_telemetry_tsv
    "%Y-%m-%dT%H:%M:%S.%fZ",      # lsp_log, claude_tool_call: 2026-02-16T13:26:34.771Z
    "%Y-%m-%dT%H:%M:%S.%f",       # pycharm_bracket_iso (no trailing Z, 7-digit fraction truncated below)
    "%a %b %d %H:%M:%S %Z %Y",    # unix_date_message
    "%d-%m-%Y %H:%M:%S.%f",       # zopener
    "%y/%m/%d %H:%M:%S",          # spark_log4j_slash_timestamp: 15/09/01 18:14:40
    "%Y-%m-%d %H:%M:%S.%f",       # openstack_nova_service_log: 2017-05-14 19:39:01.445 (period, not comma)
    "%d/%b/%Y:%H:%M:%S %z",       # web_access_log_ncsa (US-33): 01/Jan/2017:02:16:51 -0800
]


def _parse_timestamp(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    text = raw.strip()
    # skybox_bracket_component wraps its timestamp in brackets that the regex already stripped,
    # but pycharm_bracket_iso's fractional seconds can run to 7 digits (.NET ticks-ish), which
    # strptime's %f (max 6 digits) rejects -- truncate to 6 before trying.
    m = re.match(r"^(.*\.\d{6})\d+(Z?)$", text)
    if m:
        text = m.group(1) + m.group(2)
    for fmt in _TIMESTAMP_FORMATS:
        try:
            dt = datetime.strptime(text, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except ValueError:
            continue
    # hpc_cluster_numbered_event (parsers.py): a bare Unix epoch, e.g.
    # "1141674579" (real value from Gal's pasted HPC.log sample lines).
    # None of the strptime formats above can match a pure digit string --
    # there's no strptime directive for "the whole string is a raw epoch"
    # -- so this needs its own path, tried last since it's the most
    # permissive (every _TIMESTAMP_FORMATS candidate above is tried first
    # in case some other format's timestamp ever happened to be all-digit
    # for an unrelated reason). 9-10 digits covers roughly 2001-09-09
    # through 2286-11-20 -- comfortably wide for real log data, narrow
    # enough not to misread some other short all-digit field as a
    # timestamp.
    if text.isdigit() and 9 <= len(text) <= 10:
        try:
            return datetime.fromtimestamp(int(text), tz=timezone.utc)
        except (OSError, OverflowError, ValueError):
            pass
    # zeek_modbus_data_row (parsers.py, US-27): Zeek's own "time" type is a
    # Unix epoch WITH fractional seconds, e.g. "1445499126.906705" (a real
    # value from Gal's uploaded modbus.1.log). The bare-integer-epoch
    # fallback just above requires a pure digit string with no decimal
    # point, so it can't match this -- needs its own path, tried last for
    # the same "most permissive, so try everything more specific first"
    # reasoning as that fallback.
    m2 = re.match(r"^(\d{9,10})\.\d+$", text)
    if m2:
        try:
            return datetime.fromtimestamp(int(m2.group(1)), tz=timezone.utc)
        except (OSError, OverflowError, ValueError):
            pass
    return None


# ---- Redaction, in US-01's confirmed priority order ----
# Each pattern replaces the *value* half of a key:value/key=value pair (or, for
# emails, any bare match) with a fixed marker, and reports which category fired.
_REDACTION_RULES = [
    ("password", re.compile(r"(?i)\b(password|pwd|passwd)\b\s*[:=]\s*(\S+)")),
    ("passkey", re.compile(r"(?i)\b(passkey)\b\s*[:=]\s*(\S+)")),
    ("email", re.compile(r"(?i)\b[\w.+-]+@[\w-]+\.[\w.-]+\b")),
    # `sep`/`value` are named groups (instead of the plain positional groups
    # every other rule uses) specifically so _redact()'s "token" branch below
    # can tell a real `key=value`/`key: value` secret apart from the word
    # "token" simply appearing mid-sentence -- see that branch's comment for
    # the real false-positive this fixes.
    ("token", re.compile(r"(?i)\b(api[_-]?key|token|secret|access[_-]?key|bearer)\b\s*(?P<sep>[:=])\s*(?P<value>\S+)")),
    # 2026-08-23 (US-19, the one AC1 gap this module's own docstring/comment
    # above had left explicitly open: "card numbers are an explicit US-01
    # fast-follow, not implemented here"). Matches any run of 13-19 digits,
    # optionally grouped with single spaces or dashes (covers every major
    # card network's real length range and the common "4111 1111 1111 1111"/
    # "4111-1111-1111-1111" display formats) -- but see _card_redact_sub()
    # below: the regex alone is deliberately loose, real filtering happens
    # via a Luhn checksum, same design principle as the "token" category's
    # own plausibility guard (added 2026-08-18 after a real false-positive
    # bug: an ungated pattern here would just as easily mangle real message
    # content -- order IDs, session IDs, thread IDs, byte offsets, and any
    # other long digit run that happens to be 13-19 digits long). Luhn
    # rejects roughly 9 of every 10 random digit strings of a given length,
    # so it's a real, well-established filter (the same one PCI-DSS scanning
    # tools use), not a rubber stamp -- but it is probabilistic, not proof: a
    # non-card digit run CAN coincidentally pass Luhn. Documented here rather
    # than silently assumed, so a future false-positive report has this
    # comment to start from instead of another blind investigation.
    ("card", re.compile(r"\b\d(?:[ -]?\d){12,18}\b")),
]

_REDACTED_MARKER = "***REDACTED***"

# Added 2026-08-18, after Gal reported (re. openstack_normal1.log) a message
# that read "Unable to validate token=***REDACTED*** to fetch token data
# from identity server" and asked to recheck the parsing. Investigation
# traced it to this redaction step, not to severity/format parsing (which
# was verified correct -- see README.md's "v4.9.28" section for the full
# writeup, including the raw grep-confirmed proof that ERROR/CRITICAL really
# are literal tokens in the real file). The real raw line is:
#   "Unable to validate token: Failed to fetch token data from identity server"
# -- ordinary English sentence punctuation ("token:" followed by the next
# word of the sentence), not a real key=value secret -- but the OLD token
# regex's unconditional `\s*[:=]\s*(\S+)` treated ANY word right after
# "token:" as a secret value, so it redacted "Failed" (an ordinary word) and,
# in a second real line in the same file ("Bad response code while
# validating token: 503"), the literal HTTP status code "503". Both are real
# message content, not secrets -- redacting them actively made the message
# harder to understand, the opposite of what this feature is for.
#
# Fix, scoped ONLY to the "token" category (api_key/token/secret/access_key/
# bearer) since that's the one with real, demonstrated false positives --
# "password"/"passkey" are left exactly as before, since there's no reported
# or demonstrated problem there and this project's convention is to fix the
# evidenced bug, not speculatively rewrite adjacent, unverified-working code:
# a `token: value`-shaped match (colon separator) is only treated as a real
# secret if `value` is at least this many characters -- real tokens/API
# keys/JWTs/hashes are essentially always well past this length in practice,
# while ordinary sentence words ("Failed") and short status-code-like
# numbers ("503") fall under it. Deliberately NOT applied to the `=` form
# (`token=value`) at all -- an equals sign is essentially never natural
# sentence punctuation, so `token=<anything>` keeps redacting unconditionally
# exactly as before, with no risk of under-redacting a short real secret
# written that way.
_MIN_COLON_TOKEN_VALUE_LEN = 8


def _token_redact_sub(m: "re.Match") -> str:
    if m.group("sep") == ":" and len(m.group("value")) < _MIN_COLON_TOKEN_VALUE_LEN:
        # Not plausibly a secret value -- almost certainly ordinary sentence
        # punctuation. Leave this specific match's text untouched rather
        # than mangling a real word/number.
        return m.group(0)
    return f"{m.group(1)}={_REDACTED_MARKER}"


def _luhn_valid(digits: str) -> bool:
    """Standard Luhn (mod 10) checksum -- every real card number satisfies
    this; a random 13-19 digit run satisfies it only about 1 time in 10.
    See the "card" rule's own comment above for why this is the real
    filter, not the regex."""
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


# 2026-08-23, real bug found while writing this feature's own tests (run
# against this file's real fixtures, not hypothesized): a real YARN log
# line already covered by tests/test_yarn_expired_token_and_system_time_
# note_format.py, "This token is expired. current time is 1501163118927
# found 1501162978221", has its second real epoch-millis timestamp
# (1501162978221, 13 digits) coincidentally pass the Luhn check and get
# silently redacted -- Luhn alone rejects only ~9/10 random digit runs of
# a given length, nowhere near selective enough against how common bare
# 13-19 digit numbers (epoch millis, thread ids, byte offsets, order ids)
# actually are in real logs. Fixed the same way the "token" category's
# own false positive was fixed above: a bare, ungrouped digit run now also
# needs a card-related keyword nearby, the same "require context, don't
# trust the value shape alone" principle password/passkey/token already
# use. A digit run written WITH grouping separators ("4111 1111 1111
# 1111" / "4111-1111-1111-1111" -- the standard real display formats for
# an actual card number) is a strong enough signal on its own and does
# NOT need a keyword, since ordinary logs essentially never write a
# timestamp/ID that way.
_CARD_CONTEXT_KEYWORDS = re.compile(r"(?i)\b(card|cc|credit|debit|visa|mastercard|amex|discover|pan)\b")
_CARD_CONTEXT_LOOKBACK_CHARS = 30


def _card_redact_sub(m: "re.Match") -> str:
    raw = m.group(0)
    digits = re.sub(r"[ -]", "", raw)
    if not _luhn_valid(digits):
        # Not plausibly a real card number -- almost certainly an order ID,
        # session ID, thread ID, byte offset, or other ordinary long digit
        # run. Leave this specific match's text untouched, same principle
        # as _token_redact_sub() above.
        return raw
    if " " not in raw and "-" not in raw:
        # Bare, ungrouped digit run -- only redact if a card-related
        # keyword appears shortly before it (see the real false-positive
        # this guards against, in the comment above).
        window = m.string[max(0, m.start() - _CARD_CONTEXT_LOOKBACK_CHARS):m.start()]
        if not _CARD_CONTEXT_KEYWORDS.search(window):
            return raw
    return _REDACTED_MARKER


def _redact(text: str) -> tuple:
    """Returns (redacted_text, sorted list of categories that fired), applied in
    US-01 priority order so a value matching more than one rule still reports
    every category that would have caught it."""
    redacted_fields: List[str] = []
    result = text
    for category, pattern in _REDACTION_RULES:
        if category in ("token", "card"):
            # Can't use the simple "pattern.search then unconditionally sub"
            # shape every other rule uses below: the callback itself decides,
            # per match, whether to redact (see _token_redact_sub/
            # _card_redact_sub) -- so "did this category actually fire" has
            # to be judged by whether the text really changed, not by
            # whether the regex matched at all (a match the plausibility
            # guard/Luhn check declined to redact must NOT count as this
            # category firing).
            callback = _token_redact_sub if category == "token" else _card_redact_sub
            new_result = pattern.sub(callback, result)
            if new_result != result:
                redacted_fields.append(category)
            result = new_result
            continue
        if not pattern.search(result):
            continue
        redacted_fields.append(category)
        if category == "email":
            result = pattern.sub(_REDACTED_MARKER, result)
        else:
            result = pattern.sub(lambda m: f"{m.group(1)}={_REDACTED_MARKER}", result)
    return result, redacted_fields


@dataclass
class NormalizedLogRecord:
    id: str
    timestamp: Optional[datetime]
    severity: Severity
    source: str
    logger: Optional[str]
    message: str
    stack_trace: Optional[str]
    tags: List[str]
    raw_line: str
    format: str
    redacted_fields: List[str]
    file_offset: int
    line_number: int
    ingested_at: float

    def to_dict(self) -> Dict[str, Any]:
        d = dict(self.__dict__)
        d["severity"] = self.severity.value
        d["timestamp"] = self.timestamp.isoformat() if self.timestamp else None
        return d


class Normalizer:
    """Turns LogicalRecords into NormalizedLogRecords. One instance can be
    reused across an entire ingestion run; it holds no per-record state."""

    def normalize(self, record: LogicalRecord) -> NormalizedLogRecord:
        header = record.header_fields
        event = record.header_event

        raw_message = header.get("message")
        if raw_message is None:
            # Formats with no dedicated message group (e.g. poqexec puts everything
            # in named groups, "unrecognized" has none at all) fall back to the raw line.
            raw_message = event.raw_text

        if record.format == "zeek_modbus_data_row":
            # zeek_modbus_data_row (parsers.py, US-27): a Modbus data row
            # has no free-text message field at all -- just structured
            # tab-separated columns -- so falling back to event.raw_text
            # (the default above) would keep showing the same literal tab
            # characters that were exactly what Gal's screenshot showed
            # rendering as jumbled, run-together Message/Source columns
            # before this fix. This is a lossless, mechanical recombination
            # of the very same fields _match_format() already captured
            # (uid/orig_h/orig_p/resp_h/resp_p/func/exception) into one
            # readable string -- not a guess or a fabrication of any new
            # information, the same way pfsense_filterlog's message is the
            # real CSV text verbatim, just reformatted here since the
            # source separator (a real tab character) doesn't display
            # cleanly in a table cell the way CSV commas do.
            raw_message = (
                f"{header.get('func')} "
                f"(uid={header.get('uid')}, "
                f"{header.get('orig_h')}:{header.get('orig_p')} -> "
                f"{header.get('resp_h')}:{header.get('resp_p')}, "
                f"exception={header.get('exception')})"
            )

        if record.format == "web_access_log_ncsa":
            # web_access_log_ncsa (parsers.py, US-33): this format has no
            # free-text message field either -- same situation as
            # zeek_modbus_data_row above. Unlike Zeek's tab-separated
            # columns, this format's raw line already reads cleanly (no
            # jumbled-column bug to fix), but a clean, readable
            # recombination of the real captured fields is more useful
            # in a Message column than the raw
            # `host - - [timestamp] "METHOD url proto" status size ...`
            # text, and matches this project's now-established pattern
            # for structured formats with no message group.
            raw_message = (
                f"{header.get('method')} {header.get('url')} "
                f"{header.get('protocol')} -> {header.get('status')} "
                f"({header.get('size')} bytes)"
            )

        if record.format == "squid_native_access_log":
            # squid_native_access_log (parsers.py, US-34): same situation
            # as web_access_log_ncsa/zeek_modbus_data_row -- no free-text
            # message field, so a clean, readable recombination of the
            # real captured fields is rebuilt here rather than falling
            # back to the raw line.
            raw_message = (
                f"{header.get('method')} {header.get('url')} -> "
                f"{header.get('cache_result')}/{header.get('status')} "
                f"({header.get('bytes')} bytes, {header.get('elapsed')}ms, "
                f"{header.get('hierarchy')}/{header.get('peer')})"
            )

        stack_trace = record.continuation_text

        message_redacted, msg_fields = _redact(raw_message)
        if stack_trace:
            stack_trace, trace_fields = _redact(stack_trace)
        else:
            trace_fields = []
        redacted_fields = sorted(set(msg_fields) | set(trace_fields))

        timestamp_text = header.get("timestamp")
        if record.format == "fortinet_kv_log":
            # fortinet_kv_log (parsers.py, US-28): `date` and `time` are
            # two separate named groups, not one -- the literal " time="
            # label sits between their real values in the raw line, so
            # they can't share a single regex capture span. Combined here
            # into the exact "YYYY-MM-DD HH:MM:SS" text the existing
            # skybox_bracket_component entry in _TIMESTAMP_FORMATS already
            # parses -- no new timestamp format needed, this is the same
            # real date/time values FortiOS put on the line, just rejoined.
            date_part = header.get("date")
            time_part = header.get("time")
            if date_part and time_part:
                timestamp_text = f"{date_part} {time_part}"
        timestamp = _parse_timestamp(timestamp_text)

        severity = _normalize_severity(header.get("level"))
        # US-11 (2026-08-23, per Gal's direct review of a real ranked-issues
        # sample: "not every error is FATAL. Link OK should be set with
        # severity = INFO"). Real bug, not just a labeling nitpick -- traced
        # by grepping the actual HPC.log rather than guessing: the exact
        # same "Link ok" / "Link in reset" / "Link error"(+broadcast-tree
        # variants) messages appear under TWO different `<state>` category
        # values in the real file -- state="bcast-error" (105 / 92 / 2,354+
        # variants real lines) and state="error" (2,152 / 2,252 / 1,648 real
        # lines). The v4.9.24-era fix below (state == "bcast-error") already
        # gets this right by checking message content instead of trusting
        # state alone -- but it's nested inside a block only reached "if
        # severity is Severity.UNKNOWN", and state="error" resolves via the
        # generic _normalize_severity() call directly above to ERROR
        # (an exact, case-insensitive dictionary match) BEFORE that guard is
        # ever checked -- so the identical message-content override that
        # correctly reclassifies "Link ok" under state="bcast-error" was
        # silently never applied to the same message under state="error".
        # Net effect: "Link ok" (a recovery/OK message, not an error)
        # inherited ERROR severity purely because of which of two
        # interchangeable category tokens the source system happened to
        # write for that occurrence -- confirmed via `_search_service`
        # queries against the real ingested HPC.log that both state values
        # produce the identical message set (see
        # claude/us-11-severity-scoring-review-notes.md for the concrete
        # example Gal reviewed).
        #
        # Fixed by running the same message-content check for BOTH state
        # values, unconditionally (not gated on severity already being
        # UNKNOWN), so it can correct an already-but-wrongly-resolved
        # severity instead of only filling in a blank. Scoped narrowly to
        # this one format and these two specific state values -- doesn't
        # touch any other format or any other hpc_cluster_numbered_event
        # state. The now-redundant duplicate of this same check that used
        # to live inside the state=="bcast-error" branch further below was
        # removed rather than left as unreachable dead code.
        if record.format == "hpc_cluster_numbered_event" and (header.get("level") or "").strip() in ("error", "bcast-error"):
            _link_message = (header.get("message") or "").strip()
            if _link_message == "Link ok":
                severity = Severity.INFO
            elif _link_message == "Link in reset":
                severity = Severity.WARN
            elif _link_message.startswith("Link error"):
                severity = Severity.WARN
        if severity is Severity.UNKNOWN and record.format == "hpc_cluster_numbered_event":
            # hpc_cluster_numbered_event (parsers.py): severity for this
            # format is genuinely split across two different positions --
            # `<state>` (the `level` group, tried above) is a real severity
            # word for some lines ("error") but just a category name for
            # others ("control", "bcast-error", "status", "fan.failed");
            # for those, a handful of lines instead carry the severity as a
            # single bare word in the message itself ("warning" / "critical"
            # / "normal", e.g. temperature readings). Deliberately narrow:
            # only a single whitespace-free token is tried, and only when
            # `<state>` didn't already resolve to something real, so
            # ordinary multi-word messages ("Link error", "not responding")
            # are left honestly UNKNOWN rather than guessed at. Scoped to
            # this one format name so it can't affect any other pattern.
            bare_message = (header.get("message") or "").strip()
            if bare_message and " " not in bare_message:
                severity = _normalize_severity(bare_message)
        if severity is Severity.UNKNOWN and record.format == "hpc_cluster_numbered_event":
            # US-49 (2026-08-23, per Gal: real HPC.log upload -- the full
            # LANL/loghub file, 433,490 lines, NOT the small pasted sample
            # the v4.9.24 fix above was originally built from). Screenshot
            # showed "Component State Change: ... is in the available
            # state" rows still UNKNOWN; Gal asked "is there any technical
            # way to solve it?" Ran the real file through this pipeline
            # first: 227,636 of 433,393 real hpc_cluster_numbered_event
            # records (52.5%) were still UNKNOWN. Broke that down by real
            # `<state>` value and real message content (not guessed) to
            # find genuinely safe, enum-like signals -- same "safely
            # inferable from the format alone" bar as pfsense_filterlog's
            # CSV action field and cisco_ios_syslog's digit codes, not
            # free-text sentiment reading.
            #
            # `<state>` values below are unambiguous by themselves --
            # confirmed against every real message under each one (listed
            # in the comment above each block) -- so no message-content
            # check is needed for these:
            state = (header.get("level") or "").strip()
            _HPC_STATE_SEVERITY = {
                # "Command has completed successfully" -- 1,741/1,741 real
                # lines, single fixed message, no exceptions.
                "success": Severity.INFO,
                # "Component State Change: ... is in the available/
                # unavailable state (HWID=N)" -- these two state values ARE
                # Gal's original screenshot rows. The state name itself
                # says which way the component moved (2,869 available /
                # 2,969 unavailable real lines, 100% of both buckets match
                # this one message template).
                "state_change.available": Severity.INFO,
                "state_change.unavailable": Severity.WARN,
                # NIFF network-interface up/down events -- state name
                # itself encodes the direction (23,121 / 1,127 real lines).
                "net.niff.up": Severity.INFO,
                "net.niff.down": Severity.WARN,
                # "Temperature (NNC) exceeds warning threshold" / "ambient=
                # NN threshold exceeded" -- the state name alone already
                # says the threshold was exceeded (969 real lines, 100%).
                "temphigh": Severity.WARN,
                # "psu failure\ ambient=NN" -- every one of 564 real lines
                # under this state literally starts with "psu failure".
                "psu": Severity.ERROR,
                # "An ServerFileSystem domain panic has occurred on X" --
                # 70 real lines, "panic" in both the state name and every
                # message.
                "fdmn.panic": Severity.FATAL,
                # "fanN has failed" -- only 2 real lines, but the state
                # name alone is unambiguous.
                "fan.failed": Severity.ERROR,
                # "ServerFileSystem ... is no longer served by node X" /
                # "There is no server for ServerFileSystem domain X" --
                # 8,151 / 5,126 real lines, both state names say the
                # filesystem lost its server.
                "clusterfilesystem.not_served": Severity.WARN,
                "clusterfilesystem.no_server": Severity.WARN,
                # "ServerFileSystem domain X is full" -- 2,561 real lines,
                # 100%.
                "fdmn.full": Severity.WARN,
                # "Command has been aborted" (plus a handful of "boot/wait
                # (command N)" lines describing which step was in
                # progress when the abort happened) -- 332 real lines; the
                # state name itself means the operation didn't complete.
                "abort": Severity.WARN,
                # "boot (command N)" / "wait (command N)" -- 27,818 real
                # lines, routine command-lifecycle chatter, same "always
                # informational" reasoning as yarn_system_time_sync_note.
                "start": Severity.INFO,
                # "Targeting domains:node-D[...] and nodes:node-[...]" --
                # 2,108 real lines, a command-targeting announcement, not
                # a failure.
                "new": Severity.INFO,
            }
            if state in _HPC_STATE_SEVERITY:
                severity = _HPC_STATE_SEVERITY[state]
            elif state == "status":
                # 67,348 real lines under this one state, and the message
                # is a small, closed set of exact values (confirmed: only
                # 6 distinct messages account for effectively all of
                # them) -- same "small real enum, not free text" reasoning
                # as pfsense_filterlog's action field.
                if bare_message in ("running", "active", "responding"):
                    severity = Severity.INFO
                elif bare_message in ("not responding", "blocked"):
                    severity = Severity.WARN
                elif bare_message == "configured out":
                    # Genuinely ambiguous on the data alone -- could be
                    # routine maintenance or a response to a failure.
                    # Asked Gal directly rather than guessing; he chose
                    # INFO (treat as a routine administrative action),
                    # same reasoning as pfsense's "pass" action -> INFO.
                    severity = Severity.INFO
                # Any other status message (not seen in the real file) is
                # deliberately left UNKNOWN rather than guessed at.
            # state == "bcast-error"'s "Link ..." message-content check used
            # to live here, but as of US-11 (2026-08-23) it's handled
            # unconditionally, earlier in this method, for both
            # state=="bcast-error" and state=="error" together -- see the
            # comment above `severity = _normalize_severity(...)` near the
            # top of this method for why it had to move (state=="error"
            # resolves via the generic exact-match check before this
            # UNKNOWN-gated block is ever reached, so the identical
            # message-content override silently never applied to it here).
            elif state == "control":
                # 531 real lines; only 4 distinct real messages, 2 of
                # which are unambiguous. "no recent update"/"update
                # received" are left honestly UNKNOWN -- neither clearly
                # indicates a problem.
                if bare_message == "power/control problem":
                    severity = Severity.WARN
                elif bare_message == "power/control ok":
                    severity = Severity.INFO
            # Deliberately LEFT UNKNOWN, per Gal's explicit choice: bare
            # sensor telemetry with no warning/error keyword at all --
            # "temperature" state's "ambient=NN" numeric readings (54,737
            # real lines) and "fan" state's "Fan speeds ( N N N **** N N
            # )" readings (21,774 real lines). There is genuinely no
            # severity signal in a bare number; asked Gal directly rather
            # than defaulting these to INFO, and he chose to leave them
            # UNKNOWN rather than have LogScan imply it knows something
            # about a raw sensor value it doesn't.
        if severity is Severity.UNKNOWN and record.format == "java_uncaught_exception":
            # java_uncaught_exception (parsers.py, US-24): this format has
            # no `level` group at all -- a raw "Exception in thread ..."
            # dump has no leveled-log prefix -- but unlike
            # hpc_cluster_numbered_event's genuinely ambiguous free-text
            # messages, "an uncaught exception crashed a thread" is
            # unconditionally an error condition every time. Scoped to
            # this one format name so it can't affect any other pattern.
            severity = Severity.ERROR
        if severity is Severity.UNKNOWN and record.format == "yarn_expired_token_detail":
            # yarn_expired_token_detail (parsers.py): "This token is
            # expired..." has no `level` group -- it's a bare detail line
            # that broke out of its parent YarnException record (see the
            # extensive comment in parsers.py for the full continuation-
            # heuristic root cause). It's unconditionally describing the
            # cause of a real failure every time it appears, same
            # "safely inferable from the format alone" reasoning as
            # java_uncaught_exception above. Scoped to this one format
            # name so it can't affect any other pattern.
            severity = Severity.ERROR
        if severity is Severity.UNKNOWN and record.format == "yarn_system_time_sync_note":
            # yarn_system_time_sync_note (parsers.py): "Note: System
            # times on machines may be out of sync..." is Hadoop/YARN's
            # own generic, always-identical troubleshooting hint text,
            # printed as a courtesy suggestion alongside the real error --
            # not itself an error condition. Scoped to this one format
            # name so it can't affect any other pattern.
            severity = Severity.INFO
        if severity is Severity.UNKNOWN and record.format == "pfsense_filterlog":
            # pfsense_filterlog (parsers.py, US-25): the message is
            # pfSense's own well-known CSV firewall-log encoding. Field
            # index 6 (0-based; the 7th comma-separated value) is always
            # the `action` value (pass/block/reject) regardless of
            # protocol -- a real, mechanically-extractable enum, not free
            # text, same "safely inferable from the format alone"
            # reasoning as java_uncaught_exception/
            # hpc_cluster_numbered_event's own enum-based fallbacks.
            # block/reject means the firewall actively stopped real
            # traffic -- worth a human's attention, so WARN; pass is the
            # routine, expected case, so INFO. Any other/unexpected
            # action value (or a malformed/short CSV, defensively) is
            # left honestly UNKNOWN rather than guessed at. Scoped to
            # this one format name so it can't affect any other pattern.
            csv_fields = (header.get("message") or "").split(",")
            action = csv_fields[6].strip().lower() if len(csv_fields) > 6 else ""
            if action in ("block", "reject"):
                severity = Severity.WARN
            elif action == "pass":
                severity = Severity.INFO
        if severity is Severity.UNKNOWN and record.format == "pfsense_dhcpd":
            # pfsense_dhcpd (2026-08-20, per Gal: "Please fix the unknow
            # severity"): re-examined after being deliberately left
            # UNKNOWN in US-25 -- the message LOOKS like free text, but
            # its first whitespace-delimited token is always the DHCP
            # message TYPE, a real, mechanically-extractable enum defined
            # by RFC 2131 (DHCPDISCOVER/OFFER/REQUEST/ACK/NAK/DECLINE/
            # RELEASE/INFORM), not arbitrary content -- same
            # "safely inferable from the format alone" reasoning as
            # pfsense_filterlog's action field above, not a violation of
            # this project's "don't guess from free text" convention.
            # Only DHCPREQUEST is evidenced in Gal's real sample data
            # (see test_dhcpd_line_is_recognized in
            # test_pfsense_log_format.py); the rest of the mapping below
            # is documented from the RFC but not yet evidenced against a
            # real captured line -- same "documented but not-yet-
            # evidenced" treatment as this file's Cisco severity-digit
            # and FortiOS "emergency"-alias fallbacks. A NAK/DECLINE means
            # the DHCP server actively refused/rejected a client's
            # request -- worth a human's attention, so WARN; the routine
            # discover/offer/request/ack/release/inform lifecycle
            # messages are the expected, healthy case, so INFO. Any other
            #/unrecognized first token (or an empty message, defensively)
            # is left honestly UNKNOWN rather than guessed at.
            dhcp_message_type = (header.get("message") or "").split(None, 1)[0].strip().upper() if (header.get("message") or "").strip() else ""
            if dhcp_message_type in ("DHCPNAK", "DHCPDECLINE"):
                severity = Severity.WARN
            elif dhcp_message_type in (
                "DHCPDISCOVER", "DHCPOFFER", "DHCPREQUEST", "DHCPACK",
                "DHCPRELEASE", "DHCPINFORM",
            ):
                severity = Severity.INFO
        if severity is Severity.UNKNOWN and record.format == "zeek_modbus_data_row":
            # zeek_modbus_data_row (parsers.py, US-27): this format has no
            # `level` group -- Modbus/Zeek has no concept of a severity
            # level at all -- but `exception` is a real, mechanically-
            # extractable enum (confirmed values in the complete real
            # modbus.1.log: "-", "ILLEGAL_FUNCTION", "ILLEGAL_DATA_VALUE",
            # "ILLEGAL_DATA_ADDRESS", "GATEWAY_PATH_UNAVAILABLE"), same
            # "safely inferable from the format alone" reasoning as
            # pfsense_filterlog's action field above. "-" (Zeek's own
            # unset-field marker) means no exception was returned -- the
            # request completed normally -- so INFO. ILLEGAL_FUNCTION/
            # ILLEGAL_DATA_VALUE/ILLEGAL_DATA_ADDRESS are real Modbus
            # protocol-level rejections of one specific request (the
            # device understood it was being talked to but rejected this
            # particular request) -- WARN. GATEWAY_PATH_UNAVAILABLE means
            # the target device/gateway couldn't be reached at all, a
            # broader connectivity failure rather than a single rejected
            # request -- judged more severe, so ERROR. Any other/
            # unexpected exception value (defensive) is left honestly
            # UNKNOWN rather than guessed at. Scoped to this one format
            # name so it can't affect any other pattern.
            exception = (header.get("exception") or "").strip()
            if exception == "-":
                severity = Severity.INFO
            elif exception in ("ILLEGAL_FUNCTION", "ILLEGAL_DATA_VALUE", "ILLEGAL_DATA_ADDRESS"):
                severity = Severity.WARN
            elif exception == "GATEWAY_PATH_UNAVAILABLE":
                severity = Severity.ERROR
        if severity is Severity.UNKNOWN and record.format == "web_access_log_ncsa":
            # web_access_log_ncsa (parsers.py, US-33): no `level` group
            # exists in this format -- Apache/Nginx access logs have no
            # concept of a log severity level at all -- but the real,
            # mechanically-extractable HTTP `status` code is a
            # standard, documented enum, same "safely inferable from the
            # format alone" reasoning as pfsense_filterlog's action
            # field / zeek_modbus_data_row's exception field. 5xx (server
            # actually failed to handle the request) -> ERROR; 4xx
            # (client-side failure -- e.g. 401 unauthorized, 404 not
            # found, both real values seen in Gal's and this project's
            # own real sample files) -> WARN; everything else (2xx
            # success, 3xx redirect) -> INFO. A missing/non-numeric
            # status (defensive -- shouldn't happen given the pattern's
            # own `\d+` requirement, but checked rather than assumed) is
            # left honestly UNKNOWN rather than guessed at. Scoped to
            # this one format name so it can't affect any other pattern.
            status_text = (header.get("status") or "").strip()
            if status_text.isdigit():
                status_code = int(status_text)
                if status_code >= 500:
                    severity = Severity.ERROR
                elif status_code >= 400:
                    severity = Severity.WARN
                else:
                    severity = Severity.INFO
        if severity is Severity.UNKNOWN and record.format == "squid_native_access_log":
            # squid_native_access_log (parsers.py, US-34): same "safely
            # inferable from the format alone" reasoning as
            # web_access_log_ncsa's own HTTP-status fallback just above,
            # extended with one Squid-specific case. Real, hand-verified
            # evidence from the complete uploaded access.log (1,643,520
            # lines): every real TCP_DENIED (access-control denial) line
            # already carries a real 4xx status (400/401/403/407), so the
            # ordinary status-code bucket below already classifies every
            # real denial correctly -- no separate cache_result-based
            # override rule needed. status="000" (evidenced 2,283 times,
            # always paired with bytes="0", hand-confirmed) means Squid
            # never received any real HTTP response at all -- a genuine
            # failed fetch, not a real HTTP status, so it can't go
            # through the normal numeric bucket -- mapped to WARN
            # explicitly. Scoped to this one format name so it can't
            # affect any other pattern.
            status_text = (header.get("status") or "").strip()
            if status_text.isdigit():
                status_code = int(status_text)
                if status_code == 0:
                    severity = Severity.WARN
                elif status_code >= 500:
                    severity = Severity.ERROR
                elif status_code >= 400:
                    severity = Severity.WARN
                else:
                    severity = Severity.INFO
        if severity is Severity.UNKNOWN and record.format == "palo_alto_csv_log":
            # palo_alto_csv_log (parsers.py, US-29): no `level` group --
            # PAN-OS's CSV log has no single generic severity field shared
            # across every Type. Two real, mechanically-extractable enums
            # exist instead, at two different comma-offsets within
            # `message` depending on Type, both hand-verified against the
            # real sample lines (see parsers.py's own comment for the
            # field-index derivation):
            #   - THREAT rows carry PAN-OS's own real `Severity` field at
            #     message offset 32 (critical/high/medium/low/
            #     informational -- only "critical" evidenced in Gal's one
            #     real THREAT sample; the other 4 are real, documented
            #     PAN-OS values, same "real, documented, not-yet-evidenced"
            #     precedent as fortinet_kv_log's EMERGENCY alias).
            #   - TRAFFIC/URL rows have no comparable Severity field at
            #     that position -- instead, message offset 24 is PAN-OS's
            #     real `Action` field (allow/deny/drop/reset-client/
            #     reset-server/reset-both/block-url/block -- "allow" and
            #     "block" evidenced in Gal's real TRAFFIC/URL sample
            #     lines respectively, "reset-both" evidenced in the real
            #     THREAT line's own Action field though THREAT uses its
            #     Severity field instead; the rest are real, documented
            #     PAN-OS action values, not yet evidenced). "allow" is the
            #     routine, expected case -> INFO; every other real action
            #     means the firewall actively intervened (blocked,
            #     dropped, or reset a connection) -> WARN. An
            #     unrecognized/malformed action value, or a message too
            #     short to have a field at the expected offset
            #     (defensive), is left honestly UNKNOWN rather than
            #     guessed at. Scoped to this one format name so it can't
            #     affect any other pattern.
            csv_fields = (header.get("message") or "").split(",")
            log_type = (header.get("type") or "").strip().upper()
            if log_type == "THREAT":
                pan_severity = csv_fields[32].strip().lower() if len(csv_fields) > 32 else ""
                if pan_severity == "critical":
                    severity = Severity.FATAL
                elif pan_severity == "high":
                    severity = Severity.ERROR
                elif pan_severity == "medium":
                    severity = Severity.WARN
                elif pan_severity in ("low", "informational"):
                    severity = Severity.INFO
            else:
                action = csv_fields[24].strip().lower() if len(csv_fields) > 24 else ""
                if action == "allow":
                    severity = Severity.INFO
                elif action in (
                    "deny", "drop", "reset-client", "reset-server",
                    "reset-both", "block-url", "block",
                ):
                    severity = Severity.WARN
        if severity is Severity.UNKNOWN and record.format in (
            "cisco_asa_syslog", "cisco_ios_syslog",
        ):
            # cisco_asa_syslog / cisco_ios_syslog (parsers.py, US-30/US-31):
            # both formats carry Cisco's own real `<severity>` digit right
            # on the line (`%ASA-<severity>-<mnemonic>` / a plain
            # `%<FACILITY>-<severity>-<MNEMONIC>` for IOS), captured as
            # `severity_digit` rather than `level` since it's a single
            # digit, not a word, and needs its own numeric-scale mapping
            # rather than the generic word-based `_SEVERITY_ALIASES` table.
            # This is the standard Cisco/syslog 0-7 severity scale
            # (RFC 5424), not a guess -- documented and identical across
            # both platforms: 0 Emergency/1 Alert/2 Critical (all -> FATAL,
            # the two most severe are not evidenced in Gal's real sample
            # lines but are real, documented values), 3 Error -> ERROR
            # (evidenced: ASA's real `%ASA-3-713906` VPN-negotiation-failure
            # line), 4 Warning -> WARN (evidenced: ASA's real
            # `%ASA-4-106023` deny line), 5 Notice -> INFO (evidenced:
            # IOS's real BGP/login lines), 6 Informational -> INFO
            # (evidenced: ASA's real `%ASA-6-302013` connection-build
            # line), 7 Debug -> DEBUG (not evidenced, real documented
            # value). A missing/non-digit value (defensive -- shouldn't
            # happen given both patterns' own `[0-7]` requirement) is left
            # honestly UNKNOWN rather than guessed at.
            digit_text = (header.get("severity_digit") or "").strip()
            if digit_text.isdigit():
                digit = int(digit_text)
                if digit <= 2:
                    severity = Severity.FATAL
                elif digit == 3:
                    severity = Severity.ERROR
                elif digit == 4:
                    severity = Severity.WARN
                elif digit in (5, 6):
                    severity = Severity.INFO
                elif digit == 7:
                    severity = Severity.DEBUG

        tags: List[str] = []
        if record.format == "unrecognized":
            tags.append("unrecognized")
        if record.format in ("macos_syslog_text", "macos_syslog_repeat_marker"):
            # US-48 (2026-08-21, per Gal: real Mac.log upload, "Is there any
            # technical way to solve it?" re: 342,000+ UNKNOWN-severity
            # rows). See _vendored_parsers.py's own comment at these two
            # formats for the full research + real-evidence writeup.
            # Severity legitimately stays Severity.UNKNOWN below (there's no
            # `level` field in header_fields for either format, so the
            # generic `_normalize_severity(header.get("level"))` call above
            # naturally falls through to UNKNOWN on its own -- no special-
            # case needed here) -- this is NOT a parsing gap, it's a format
            # that structurally never recorded a severity in the first
            # place, confirmed against both Apple's own `log(1)` docs and
            # Gal's direct confirmation he no longer has source access to
            # re-export a structured (severity-carrying) version. Tagged so
            # search_service.py can hide these from the default Log
            # Explorer view (same _HIDDEN_BY_DEFAULT_TAGS mechanism as
            # blank_line, US-46) without ever pretending a real severity
            # exists -- still fully visible via the tag filter.
            tags.append("no_native_severity")
        if not event.raw_text:
            # 2026-08-21 (per Gal, "blank message line" investigation / US-45
            # follow-up): a genuinely empty raw source line -- confirmed real
            # via Gal's own anomaly_labels.txt (a real 4-VM-instance anomaly
            # list with a truly blank line between its header sentence and
            # first UUID) -- still becomes its own accounted-for record here
            # (never silently dropped, per this project's established "every
            # line is accounted for" principle -- see test_squid_access_log_
            # format.py's test_leading_blank_line_stays_unrecognized for the
            # real evidence backing that principle), but is tagged so the UI
            # can hide it from the default view instead of showing a
            # confusing, information-free blank Message row. No format can
            # ever match an empty string (every LOG_FORMATS pattern requires
            # actual content), so this check isn't scoped to
            # format == "unrecognized" specifically -- it's simply never
            # true for any other format in practice.
            tags.append("blank_line")
        if record.is_multiline:
            tags.append("multiline")
        if timestamp is None and record.format == "kavremover_trace":
            # US-41 (2026-08-20): see _KAVREMOVER_FILENAME_DATE_RE's own
            # comment above -- derive the date from the source filename
            # rather than falling through to the generic ingestion-time
            # fallback below, per Gal's explicit confirmation. Defensive:
            # if the filename doesn't match the expected shape, or the
            # line's own HH:MM:SS.mmm doesn't parse, this silently falls
            # through to the generic fallback just below instead of
            # raising or guessing.
            date_match = _KAVREMOVER_FILENAME_DATE_RE.search(os.path.basename(event.file_path or ""))
            if date_match and timestamp_text:
                try:
                    date_part = datetime.strptime(date_match.group(1), "%Y%m%d").date()
                    time_part = datetime.strptime(timestamp_text, "%H:%M:%S.%f").time()
                except ValueError:
                    pass
                else:
                    timestamp = datetime.combine(date_part, time_part, tzinfo=timezone.utc)
                    tags.append("timestamp_from_filename")
        if timestamp is None:
            # US-06 AC2 requires a best-effort timestamp even when the line's own text
            # doesn't parse -- fall back to when the Watcher actually observed the line
            # (RawLineEvent.detected_at) rather than leaving timestamp empty. Still tagged
            # so downstream consumers can tell "parsed from the line" apart from "inferred".
            timestamp = datetime.fromtimestamp(event.detected_at, tz=timezone.utc)
            tags.append("timestamp_fallback")

        return NormalizedLogRecord(
            # Deterministic, NOT a random uuid4 (2026-08-12 fix -- see
            # _vendored_ingestion/__init__.py for the full disclosed
            # deviation writeup): a hash of (source path, byte offset,
            # line number) is the same every time the same file is
            # ingested again, which is what LogStore.insert()'s "INSERT
            # OR IGNORE ... WHERE id = ?" dedup has always depended on to
            # make re-ingestion safe (see that method's own docstring).
            # A random id defeated that on every single call -- re-adding
            # the same file twice never deduped, it just silently doubled
            # every record in the persistent database.
            id=hashlib.sha256(f"{event.file_path}:{event.byte_offset}:{event.line_number}".encode("utf-8")).hexdigest(),
            timestamp=timestamp,
            severity=severity,
            source=event.file_path,
            logger=header.get("logger") or header.get("module"),
            message=message_redacted,
            stack_trace=stack_trace,
            tags=tags,
            raw_line=event.raw_text,
            format=record.format,
            redacted_fields=redacted_fields,
            file_offset=event.byte_offset,
            line_number=event.line_number,
            ingested_at=event.detected_at,
        )
