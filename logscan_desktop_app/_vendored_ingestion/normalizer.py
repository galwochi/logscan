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
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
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

# US-81 (2026-09-02, real evidence: Gal's own screenshot of Log Explorer's
# default "latest" view showing 18 straight rows of `logscan.log` itself --
# LogScan's own operational diagnostic log, which Gal has separately added
# as a watched Source specifically so it can be used to debug the app (the
# exact same file `app_logging.py`'s own module docstring describes: "next
# time something looks stuck, the fix is 'open the logs folder, attach
# logscan.log'"). Confirmed directly against a real logscan.log upload
# captured mid-bulk-import: every one of that file's own lines carries a
# genuinely-parsed (never fallback) timestamp that is, by construction,
# always the current wall-clock second -- so while the app is actively
# running, it is unconditionally the single most-recent real timestamp
# anywhere in the whole database, permanently outranking real imported
# content (2017-dated access logs, 2012-dated Snort alerts, etc.) in any
# "most recent" ranking, the same flooding shape US-77 already fixed for
# fabricated fallback timestamps -- just via a genuinely real one this
# time, so US-77's own is_timestamp_fallback exclusion doesn't catch it.
#
# Detected purely from the record's own source path, matched against
# app_logging.py's own documented, well-known log location (`default_log_
# dir()`: "~/.logscan/logs/logscan.log", rotated as logscan.log.1 .. .5) --
# never guessed from content shape, so an unrelated file a user happens to
# also name "logscan.log" somewhere else entirely is never misclassified.
_OWN_LOG_BASENAME_RE = re.compile(r"^logscan\.log(\.\d+)?$")


def _is_own_log_source(file_path: str) -> bool:
    """True if `file_path` is LogScan's own rotated operational log file
    (see _OWN_LOG_BASENAME_RE's own comment above for the full story).
    Matched on THREE conditions together, not the filename alone: the
    basename (logscan.log / logscan.log.1 .. .5), its immediate parent
    directory named "logs", AND that directory's own parent named
    ".logscan" -- the exact three-level shape app_logging.py's own
    default_log_dir() always creates. A coincidentally-same-named file
    living somewhere else entirely (e.g. a totally unrelated "logs"
    folder elsewhere that happens to also contain a "logscan.log") stays
    excluded unless it ALSO sits under a ".logscan/logs" pair specifically.
    Forward-slash and backslash paths both handled (ingest normalizes to
    forward slashes, but this stays defensive rather than assuming that)."""
    if not file_path:
        return False
    normalized = file_path.replace("\\", "/")
    parts = normalized.rstrip("/").split("/")
    if len(parts) < 3:
        return False
    basename, parent, grandparent = parts[-1], parts[-2], parts[-3]
    if not _OWN_LOG_BASENAME_RE.match(basename):
        return False
    return parent == "logs" and grandparent == ".logscan"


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
    "%y%m%d %H%M%S",              # hdfs_datanode_namenode_log (US-61): 081109 203518 (no separators within each half)
    "%a %b %d %H:%M:%S %Y",       # apache_error_log (US-67): Thu Jun 09 06:07:04 2005 -- no timezone token, unlike unix_date_message
    "%Y-%m-%dT%H:%M:%S.%f%z",     # honeypot_* formats (US-82): 2014-09-27T05:04:46.363+0000 -- ISO8601 with millis + a numeric (non-colon) UTC offset, unlike lsp_log/pycharm_bracket_iso above (those are always Z/no-offset)
    "%Y%m%d-%H:%M:%S:%f",         # healthapp_step_log_row (US-88): 20171223-22:15:29:606 -- date and time glued directly to a single "-" with no space; H/M/S not always zero-padded in the real file (e.g. "0:0:0"), which %H/%M/%S already tolerate. Deliberately only added for the WELL-FORMED 8-digit-date case -- parsers.py's own healthapp_step_log_row regex captures a genuinely truncated 6-digit-date variant into a separate `malformed_timestamp` group (not `timestamp`) specifically so it never reaches this format string, since %Y%m%d would otherwise happily (mis)parse a 6-digit run into a plausible-looking but fabricated date.
]


# 2026-08-27 (US-65 -- Gal, live py-spy dump against his real, actively-
# running HDFS.log import, 5M+ records in): even with the 2026-08-25
# "last winning format" cache above (which cut the strptime loop from up
# to 12 calls per line down to 1), the dump still caught the ingest
# thread "(active+gil)" deep inside that ONE remaining strptime() call:
#     normalize (locale.py:403)
#     _parse_localename (locale.py:483)
#     getlocale (locale.py:597)
#     _getlang (_strptime.py:31)
#     _strptime (_strptime.py:529)
#     _strptime_datetime_datetime (_strptime.py:815)
#     _parse_timestamp (normalizer.py:257)
# `datetime.strptime()` calls `_getlang()` -> `locale.getlocale()` at the
# top of EVERY invocation, win or lose, purely to decide whether its
# internal locale-derived format-regex cache needs rebuilding. That's
# real, measurable CPU time (string normalization against a large locale
# alias table) that has nothing to do with which of the 12 shapes this
# app actually supports -- the previous fix reduced HOW MANY strptime()
# calls happen per line, but did nothing about the fixed tax on the one
# call that's still needed once a format is known.
#
# Fix: stop calling datetime.strptime() at all for any of the 12 known
# shapes. Each format below gets its own compiled regex (same shape the
# format string implies) plus a small hand-rolled function that builds
# the datetime directly from the matched digit groups -- no locale
# lookup anywhere in that path. `_try_timestamp_format()` below tries the
# hand-parser first; only if it structurally can't handle a specific
# value (an unrecognized month/weekday name, or a timezone abbreviation
# other than the one real, evidenced value "UTC"/"GMT") does it fall back
# to the real, fully-correct datetime.strptime() for that one line --
# same "make the common case fast, never sacrifice correctness for
# speed" principle as the epoch fast path and the format-index cache
# above. Benchmarked (200,000 calls on a real "2026-02-16 15:12:01"-
# shaped timestamp, warm cache both ways): 1.618s for the old warm-
# cache-but-still-strptime path vs. 0.601s for the hand-parse path -- a
# ~2.7x reduction in CPU time per timestamp for every line of every
# file, on top of whatever the 2026-08-25 fix already saved for files
# whose shape isn't first in the list. Smaller than the epoch fast
# path's ~97x (that fix eliminated up to 11 *failed* strptime calls per
# line; this one eliminates the *one remaining successful* call's fixed
# locale-check tax, which is a smaller fraction of the total), but still
# a real, direct win on every single line of every file this app
# ingests, not just Zeek/HPC's epoch-shaped ones.
#
# Correctness: every hand-parser below either (a) returns the exact same
# datetime strptime would have for that input, or (b) returns None,
# signalling "this shape needs the real strptime() to be sure" -- it
# never returns a wrong answer. Verified via a byte-for-byte parity check
# against every one of this module's 12 real named-format examples plus
# a battery of unrecognized-token edge cases (see
# tests/test_parse_timestamp_locale_bypass_fastpath.py).
_MONTH_ABBR = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

# Only these two zone-name spellings are backed by real evidence anywhere
# in this codebase's own examples (unix_date_message's one real value is
# "UTC" -- see test_parse_timestamp_format_cache.py's
# test_no_two_named_formats_match_the_same_real_example). Any other %Z
# value (EST, PST, CET, ...) falls back to real strptime rather than
# guessing an offset -- same "don't guess" discipline this codebase
# applies to severity mapping.
_UTC_ZONE_NAMES = {"utc", "gmt"}


def _pivot_year(two_digit_year: int) -> int:
    """Same 2-digit-year century pivot glibc/strptime's %y uses: 00-68 ->
    2000-2068, 69-99 -> 1969-1999. Already relied on implicitly by every
    %y-based format this module supports (spark_log4j_slash_timestamp's
    "15/09/01" -> 2015, hdfs_datanode_namenode_log's "081109" -> 2008) --
    made explicit here since the hand-parsers below can no longer let
    strptime apply this pivot for them."""
    return 2000 + two_digit_year if two_digit_year <= 68 else 1900 + two_digit_year


def _frac_to_microsecond(frac_digits: str) -> int:
    """strptime's %f treats 1-6 digits as microseconds left-justified and
    zero-padded on the right (e.g. "884" -> 884000, not 884) -- replicated
    here since the hand-parsers below no longer go through %f at all."""
    return int(frac_digits.ljust(6, "0")[:6])


def _hp_ymd_hms_comma_frac(m):  # 0: %Y-%m-%d %H:%M:%S,%f
    y, mo, d, h, mi, s, f = m.groups()
    try:
        return datetime(int(y), int(mo), int(d), int(h), int(mi), int(s), _frac_to_microsecond(f), tzinfo=timezone.utc)
    except ValueError:
        return None


def _hp_ymd_hms(m):  # 1: %Y-%m-%d %H:%M:%S
    y, mo, d, h, mi, s = m.groups()
    try:
        return datetime(int(y), int(mo), int(d), int(h), int(mi), int(s), tzinfo=timezone.utc)
    except ValueError:
        return None


def _hp_mdy_hm(m):  # 2: %m-%d-%Y %H:%M
    mo, d, y, h, mi = m.groups()
    try:
        return datetime(int(y), int(mo), int(d), int(h), int(mi), tzinfo=timezone.utc)
    except ValueError:
        return None


def _hp_mdy_hms_frac(m):  # 3: %m/%d/%Y %H:%M:%S.%f
    mo, d, y, h, mi, s, f = m.groups()
    try:
        return datetime(int(y), int(mo), int(d), int(h), int(mi), int(s), _frac_to_microsecond(f), tzinfo=timezone.utc)
    except ValueError:
        return None


def _hp_iso_z(m):  # 4: %Y-%m-%dT%H:%M:%S.%fZ
    y, mo, d, h, mi, s, f = m.groups()
    try:
        return datetime(int(y), int(mo), int(d), int(h), int(mi), int(s), _frac_to_microsecond(f), tzinfo=timezone.utc)
    except ValueError:
        return None


def _hp_iso_no_z(m):  # 5: %Y-%m-%dT%H:%M:%S.%f
    y, mo, d, h, mi, s, f = m.groups()
    try:
        return datetime(int(y), int(mo), int(d), int(h), int(mi), int(s), _frac_to_microsecond(f), tzinfo=timezone.utc)
    except ValueError:
        return None


def _hp_unix_date_message(m):  # 6: %a %b %d %H:%M:%S %Z %Y
    mon_tok, d, h, mi, s, tz_tok, y = m.groups()
    month = _MONTH_ABBR.get(mon_tok.strip().lower())
    if month is None or tz_tok.strip().lower() not in _UTC_ZONE_NAMES:
        # Unrecognized month abbreviation or a real-but-unevidenced
        # timezone name (EST/PST/etc.) -- not a wrong answer, just not
        # one this fast path special-cases. Real strptime handles it.
        return None
    try:
        return datetime(int(y), month, int(d), int(h), int(mi), int(s), tzinfo=timezone.utc)
    except ValueError:
        return None


def _hp_dmy_hms_frac(m):  # 7: %d-%m-%Y %H:%M:%S.%f
    d, mo, y, h, mi, s, f = m.groups()
    try:
        return datetime(int(y), int(mo), int(d), int(h), int(mi), int(s), _frac_to_microsecond(f), tzinfo=timezone.utc)
    except ValueError:
        return None


def _hp_yy_mdy_slash(m):  # 8: %y/%m/%d %H:%M:%S
    yy, mo, d, h, mi, s = m.groups()
    try:
        return datetime(_pivot_year(int(yy)), int(mo), int(d), int(h), int(mi), int(s), tzinfo=timezone.utc)
    except ValueError:
        return None


def _hp_ymd_hms_period_frac(m):  # 9: %Y-%m-%d %H:%M:%S.%f
    y, mo, d, h, mi, s, f = m.groups()
    try:
        return datetime(int(y), int(mo), int(d), int(h), int(mi), int(s), _frac_to_microsecond(f), tzinfo=timezone.utc)
    except ValueError:
        return None


def _hp_ncsa(m):  # 10: %d/%b/%Y:%H:%M:%S %z
    d, mon_tok, y, h, mi, s, tz_tok = m.groups()
    month = _MONTH_ABBR.get(mon_tok.strip().lower())
    if month is None:
        return None
    try:
        sign = 1 if tz_tok[0] == "+" else -1
        tz = timezone(sign * timedelta(hours=int(tz_tok[1:3]), minutes=int(tz_tok[3:5])))
        return datetime(int(y), month, int(d), int(h), int(mi), int(s), tzinfo=tz)
    except ValueError:
        return None


def _hp_hdfs(m):  # 11: %y%m%d %H%M%S
    yy, mo, d, h, mi, s = m.groups()
    try:
        return datetime(_pivot_year(int(yy)), int(mo), int(d), int(h), int(mi), int(s), tzinfo=timezone.utc)
    except ValueError:
        return None


def _hp_apache_error_log(m):  # 12: %a %b %d %H:%M:%S %Y
    mon_tok, d, h, mi, s, y = m.groups()
    month = _MONTH_ABBR.get(mon_tok.strip().lower())
    if month is None:
        # Unrecognized month abbreviation -- not a wrong answer, just not
        # something this fast path special-cases. Real strptime handles it.
        return None
    try:
        return datetime(int(y), month, int(d), int(h), int(mi), int(s), tzinfo=timezone.utc)
    except ValueError:
        return None


def _hp_iso_ms_offset(m):  # 13: %Y-%m-%dT%H:%M:%S.%f%z
    # honeypot_* formats (US-82): 2014-09-27T05:04:46.363+0000. Unlike
    # _hp_iso_z/_hp_iso_no_z above (always Z or no offset at all), this
    # shape always carries a real numeric UTC offset with no colon --
    # confirmed "+0000" on every one of Gal's real 994,692 honeypot.json
    # records (this data's own honeypot sensors all reported UTC), but the
    # sign/hours/minutes are parsed generically here rather than hardcoded
    # to +0000, since the format itself doesn't guarantee that.
    y, mo, d, h, mi, s, f, tz_sign, tz_h, tz_m = m.groups()
    try:
        sign = 1 if tz_sign == "+" else -1
        tz = timezone(sign * timedelta(hours=int(tz_h), minutes=int(tz_m)))
        return datetime(int(y), int(mo), int(d), int(h), int(mi), int(s), _frac_to_microsecond(f), tzinfo=tz)
    except ValueError:
        return None


def _hp_healthapp(m):  # 14: %Y%m%d-%H:%M:%S:%f
    # healthapp_step_log_row (US-88): 20171223-22:15:29:606 -- date and
    # time glued directly together with a single "-", H/M/S not always
    # zero-padded in the real file (e.g. "0:0:0"). Only reached for the
    # well-formed 8-digit-date case -- parsers.py's own regex keeps the
    # genuinely truncated 6-digit-date variant out of the `timestamp`
    # group entirely (see that format's own comment), so this hand-parser
    # never needs to guard against a short/ambiguous year here.
    y, mo, d, h, mi, s, f = m.groups()
    try:
        return datetime(int(y), int(mo), int(d), int(h), int(mi), int(s), _frac_to_microsecond(f), tzinfo=timezone.utc)
    except ValueError:
        return None


# One (compiled regex, hand-parser) pair per _TIMESTAMP_FORMATS entry
# above, same order/index -- `\s+` in place of each format's literal
# space so embedded multi-space runs (e.g. a ctime-style single-digit day
# padded with an extra space, "Feb  5") are tolerated exactly as
# strptime's own generated regex would tolerate them.
_TIMESTAMP_FAST_PARSERS = [
    (re.compile(r"^(\d{4})-(\d{2})-(\d{2})\s+(\d{2}):(\d{2}):(\d{2}),(\d{1,6})$"), _hp_ymd_hms_comma_frac),
    (re.compile(r"^(\d{4})-(\d{2})-(\d{2})\s+(\d{2}):(\d{2}):(\d{2})$"), _hp_ymd_hms),
    (re.compile(r"^(\d{2})-(\d{2})-(\d{4})\s+(\d{2}):(\d{2})$"), _hp_mdy_hm),
    (re.compile(r"^(\d{2})/(\d{2})/(\d{4})\s+(\d{2}):(\d{2}):(\d{2})\.(\d{1,6})$"), _hp_mdy_hms_frac),
    (re.compile(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})\.(\d{1,6})Z$"), _hp_iso_z),
    (re.compile(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})\.(\d{1,6})$"), _hp_iso_no_z),
    (re.compile(r"^\w{3}\s+(\w{3})\s+(\d{1,2})\s+(\d{2}):(\d{2}):(\d{2})\s+(\w+)\s+(\d{4})$"), _hp_unix_date_message),
    (re.compile(r"^(\d{2})-(\d{2})-(\d{4})\s+(\d{2}):(\d{2}):(\d{2})\.(\d{1,6})$"), _hp_dmy_hms_frac),
    (re.compile(r"^(\d{2})/(\d{2})/(\d{2})\s+(\d{2}):(\d{2}):(\d{2})$"), _hp_yy_mdy_slash),
    (re.compile(r"^(\d{4})-(\d{2})-(\d{2})\s+(\d{2}):(\d{2}):(\d{2})\.(\d{1,6})$"), _hp_ymd_hms_period_frac),
    (re.compile(r"^(\d{2})/(\w{3})/(\d{4}):(\d{2}):(\d{2}):(\d{2})\s+([+-]\d{4})$"), _hp_ncsa),
    (re.compile(r"^(\d{2})(\d{2})(\d{2})\s+(\d{2})(\d{2})(\d{2})$"), _hp_hdfs),
    (re.compile(r"^\w{3}\s+(\w{3})\s+(\d{1,2})\s+(\d{2}):(\d{2}):(\d{2})\s+(\d{4})$"), _hp_apache_error_log),
    (re.compile(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})\.(\d{1,6})([+-])(\d{2})(\d{2})$"), _hp_iso_ms_offset),
    (re.compile(r"^(\d{4})(\d{2})(\d{2})-(\d{1,2}):(\d{1,2}):(\d{1,2}):(\d{1,6})$"), _hp_healthapp),
]


def _try_timestamp_format(text: str, index: int) -> Optional[datetime]:
    """Try _TIMESTAMP_FORMATS[index] against `text`. Returns None if this
    format's shape doesn't match at all (the caller should try the next
    format), otherwise a real, correctly-timezoned datetime. Hand-parses
    when possible (no locale lookup); falls back to real
    datetime.strptime() only for a value the hand-parser explicitly
    declined (unrecognized month/weekday/zone name) or that turns out to
    be calendar-invalid -- correctness never depends on which path is
    taken, only speed does."""
    regex, hand_parse = _TIMESTAMP_FAST_PARSERS[index]
    m = regex.match(text)
    if not m:
        return None
    dt = hand_parse(m)
    if dt is not None:
        return dt
    try:
        dt = datetime.strptime(text, _TIMESTAMP_FORMATS[index])
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


_EPOCH_FRAC_RE = re.compile(r"^(\d{9,10})\.\d+$")

# 2026-08-25 (US-40 part 5 -- Gal, live py-spy dump against a real
# concurrent multi-file import): the epoch fast path above (2026-08-24,
# part 3) only helps Zeek/HPC's epoch-shaped timestamps. A real dump
# taken while auth.log.gz was importing alongside two other files caught
# the SAME "(active+gil)" pattern this module's docstring already
# documents, but one frame lower this time:
#     getlocale (locale.py:594)
#     _getlang (_strptime.py:31)
#     _strptime (_strptime.py:529)
#     _strptime_datetime_datetime (_strptime.py:815)
#     _parse_timestamp (normalizer.py:201)
# -- i.e. inside the named-format strptime loop below, for a shape that
# was never epoch-like to begin with. `datetime.strptime()` pays a real,
# non-trivial `locale.getlocale()` tax on EVERY call, win or lose -- so
# even once a format is found, a file whose real timestamp shape sits
# late in `_TIMESTAMP_FORMATS` (or isn't the first one tried) pays that
# tax repeatedly, once per failed attempt, for every single line.
#
# Fix, same "make the common repeated case fast, change nothing about
# which answer wins" principle as the epoch fast path: remember which
# format index won LAST time on this thread, and try that one first
# before falling through to the full list in original order. Within one
# ingest worker thread, essentially every line comes from the same
# source file and therefore the same timestamp shape, so after the
# first line pays the full-list tax, every subsequent line on that
# thread gets a single strptime() call instead of up to eleven.
#
# Deliberately thread-local (`threading.local`), not a plain module-
# level variable: this app can and does run multiple ingest workers
# concurrently (confirmed live -- Gal had 2-3 imports of different
# files, therefore different timestamp shapes, running at once). A
# shared global "last winning format" would thrash between threads'
# different formats on every call -- likely worse than no cache at all
# -- and would also be a bare, unsynchronized read/write race across
# threads. `threading.local()` gives each ingest worker thread its own
# independent slot with no cross-thread interference and no locking
# needed.
#
# Correctness: trying the cached format first cannot change WHICH format
# ultimately wins, because a format either matches a given string or
# doesn't -- that's independent of the order formats are tried in. The
# only way reordering could change the answer is if two different
# formats could both successfully parse the exact same string (in which
# case the original list order silently picked the winner); verified
# empirically (see this fix's test file) that none of the 11 named
# formats' real-world example timestamps are matched by any other format
# in the list, so no such ambiguity exists among the shapes this parser
# actually supports. On a cache miss (or a stale cache pointing at a
# format that no longer matches), the code falls through to the exact
# same ordered full-list loop as before -- correctness never depends on
# the cache being right, only speed does.
_last_format_index = threading.local()


def _parse_timestamp(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    text = raw.strip()

    # EPOCH FAST PATH (added 2026-08-24, US-40 part 3 -- Gal: "still looking
    # slow" on his live 2.72GB Zeek conn.log import, after the part-2 fixes
    # (v4.9.68) were already confirmed working via his own logs). Gal ran
    # py-spy dump --pid <PID> against his live process at my request and
    # caught the ingest thread "(active+gil)" *twice*, both times deep in
    # this exact function:
    #     _strptime_datetime_datetime (_strptime.py:815)
    #     _parse_timestamp (normalizer.py:136)
    #     normalize (normalizer.py:475)
    # zeek_conn_data_row's `timestamp` field (_vendored_parsers.py) is a
    # Unix epoch with fractional seconds, e.g. "1445499126.906705" -- the
    # exact same shape zeek_modbus_data_row uses. Before this fix, EVERY
    # line of a Zeek-format file had to fail all 11 _TIMESTAMP_FORMATS
    # strptime() attempts below (each one raising and catching a
    # ValueError) before finally succeeding on the epoch-with-fraction
    # regex fallback that used to sit at the very bottom of this function.
    # hpc_cluster_numbered_event's bare-epoch format ("1141674579", no
    # decimal point) paid the same 11-strptime-failures-first tax.
    #
    # Benchmarked (/tmp/bench_ts.py, 200,000 calls on a real conn.log
    # timestamp): 27.590s for the old fail-through-all-11-formats-first
    # order vs. 0.285s for checking the epoch shapes first -- a ~97x
    # reduction in CPU time per timestamp for every Zeek/HPC line. That
    # CPU time was spent holding the GIL doing exception-driven control
    # flow, which is exactly what starves the search/UI threads of GIL
    # time during ingest -- the mechanism behind the "same search,
    # sometimes 0.2s sometimes 4.5s" oscillation Gal reported. (It also
    # explains why it looked worse than raw GIL contention alone would
    # predict: Gal's build runs under his IDE's debugger, and debugpy's
    # exception-monitoring hooks (_pydevd_sys_monitoring.py, visible in
    # his py-spy dumps) add their own per-raised-exception overhead on
    # top of each of those 11 failed strptime() calls.)
    #
    # This reordering is safe, not just fast: every one of the 11
    # _TIMESTAMP_FORMATS patterns below requires at least one separator
    # character (-, /, :, T, comma, or space) that a string of only
    # digits and a single '.' can never contain, so a string that matches
    # "bare epoch" or "epoch.fraction" here could never have matched any
    # of those 11 formats anyway -- checking it first changes nothing
    # about which format wins, only how fast the common case gets there.
    # Verified with a correctness-parity check across all 11 named formats
    # plus both epoch shapes plus empty/None/garbage input: 0 mismatches
    # between the old ordering and this one.
    if text.isdigit():
        if 9 <= len(text) <= 10:
            try:
                return datetime.fromtimestamp(int(text), tz=timezone.utc)
            except (OSError, OverflowError, ValueError):
                pass
        # An all-digit string that isn't 9-10 digits long isn't a
        # timestamp any format below can produce either (they all need a
        # separator) -- falling through to the strptime loop for it would
        # just fail all 11 anyway, so return None immediately instead.
        return None
    m2 = _EPOCH_FRAC_RE.match(text)
    if m2:
        try:
            return datetime.fromtimestamp(int(m2.group(1)), tz=timezone.utc)
        except (OSError, OverflowError, ValueError):
            pass

    # skybox_bracket_component wraps its timestamp in brackets that the regex already stripped,
    # but pycharm_bracket_iso's fractional seconds can run to 7 digits (.NET ticks-ish), which
    # strptime's %f (max 6 digits) rejects -- truncate to 6 before trying.
    m = re.match(r"^(.*\.\d{6})\d+(Z?)$", text)
    if m:
        text = m.group(1) + m.group(2)
    cached_index = getattr(_last_format_index, "value", None)
    if cached_index is not None:
        dt = _try_timestamp_format(text, cached_index)
        if dt is not None:
            return dt
        # cache miss (or stale) -- fall through to the full list below

    for i in range(len(_TIMESTAMP_FORMATS)):
        if i == cached_index:
            continue  # already tried above
        dt = _try_timestamp_format(text, i)
        if dt is not None:
            _last_format_index.value = i
            return dt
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

        if record.format == "zeek_conn_data_row":
            # zeek_conn_data_row (parsers.py, US-49): a Zeek/Bro conn.log
            # data row has no free-text message field at all -- just
            # structured tab-separated columns -- same situation as
            # zeek_modbus_data_row above, and for the same reason: the
            # raw line's literal tab characters would otherwise render as
            # jumbled, run-together text in a Message column. This is a
            # lossless, mechanical recombination of the very same fields
            # _match_format() already captured.
            raw_message = (
                f"{header.get('proto')} {header.get('service') or '-'} "
                f"{header.get('orig_h')}:{header.get('orig_p')} -> "
                f"{header.get('resp_h')}:{header.get('resp_p')} "
                f"state={header.get('conn_state')} "
                f"duration={header.get('duration')}s "
                f"bytes={header.get('orig_bytes')}/{header.get('resp_bytes')} "
                f"pkts={header.get('orig_pkts')}/{header.get('resp_pkts')}"
            )

        if record.format == "zeek_dns_data_row":
            # zeek_dns_data_row (parsers.py, US-63): no free-text message
            # field -- same "no message field" situation as
            # zeek_conn_data_row/zeek_modbus_data_row above.
            raw_message = (
                f"DNS {header.get('query')} ({header.get('qtype_name')}) -> "
                f"{header.get('rcode_name')} "
                f"(answers={header.get('answers') or '-'})"
            )

        if record.format == "zeek_http_data_row":
            # zeek_http_data_row (parsers.py, US-63): same situation as
            # zeek_dns_data_row above.
            raw_message = (
                f"{header.get('method')} {header.get('host')}{header.get('uri')} -> "
                f"{header.get('status_code')} {header.get('status_msg')} "
                f"({header.get('response_body_len')} bytes)"
            )

        if record.format == "zeek_files_data_row":
            # zeek_files_data_row (parsers.py, US-63): same situation as
            # zeek_dns_data_row above.
            raw_message = (
                f"{header.get('mime_type')} file "
                f"({header.get('seen_bytes')}/{header.get('total_bytes')} bytes) "
                f"source={header.get('source')} md5={header.get('md5')}"
            )

        if record.format == "zeek_notice_data_row":
            # zeek_notice_data_row (parsers.py, US-63): unlike the other
            # four new Zeek formats, notice.log DOES have a real
            # free-text field (`msg`) -- Zeek's own human-readable
            # description of the notice. Used directly (prefixed with the
            # real `note` type, e.g. "TeamCymruMalwareHashRegistry::Match")
            # rather than falling back to the raw tab-separated line,
            # same jumbled-tabs reasoning as every other Zeek format here.
            raw_message = f"{header.get('note')}: {header.get('msg')}"

        if record.format == "zeek_weird_data_row":
            # zeek_weird_data_row (parsers.py, US-63): same "no message
            # field" situation as zeek_dns_data_row above. `addl` is
            # Zeek's own optional extra-detail field for this anomaly --
            # appended only when it's not the real "-" unset marker.
            addl = (header.get("addl") or "").strip()
            raw_message = header.get("name") or ""
            if addl and addl != "-":
                raw_message = f"{raw_message} ({addl})"

        if record.format == "zeek_loaded_scripts_data_row":
            # zeek_loaded_scripts_data_row (parsers.py, 2026-08-31): no
            # message field -- just a bare, sometimes-indented file path
            # -- same "no message field" situation as every other Zeek
            # data-row format above. Falling back to event.raw_text (the
            # default) would show the real leading spaces verbatim,
            # which is harmless but not as readable as a clean sentence.
            # The real indentation Zeek captured (2 spaces per real
            # `@load` dependency level, confirmed against the complete
            # real file) is surfaced as a `depth` number rather than
            # dropped, so the real dependency-chain information Zeek
            # recorded isn't lost.
            depth = len(header.get("indent") or "") // 2
            script_path = header.get("script_path") or ""
            raw_message = f"Loaded script: {script_path}"
            if depth:
                raw_message = f"{raw_message} (depth={depth})"

        if record.format == "zeek_dhcp_data_row":
            # zeek_dhcp_data_row (parsers.py, US-68): no free-text message
            # field -- same situation as zeek_dns_data_row above.
            raw_message = (
                f"DHCP {header.get('mac')} -> {header.get('assigned_ip')} "
                f"(lease={header.get('lease_time')}s)"
            )

        if record.format == "zeek_packet_filter_data_row":
            # zeek_packet_filter_data_row (parsers.py, US-68): no
            # free-text message field -- same situation as
            # zeek_dns_data_row above.
            raw_message = (
                f"{header.get('node')}: filter \"{header.get('filter')}\" "
                f"init={header.get('init')} success={header.get('success')}"
            )

        if record.format == "zeek_ssl_data_row":
            # zeek_ssl_data_row (parsers.py, US-68): no free-text message
            # field -- same situation as zeek_dns_data_row above.
            raw_message = (
                f"TLS {header.get('orig_h')}:{header.get('orig_p')} -> "
                f"{header.get('resp_h')}:{header.get('resp_p')} "
                f"version={header.get('version')} cipher={header.get('cipher')} "
                f"last_alert={header.get('last_alert')}"
            )

        if record.format == "zeek_app_stats_data_row":
            # zeek_app_stats_data_row (parsers.py, US-74): no free-text
            # message field -- same situation as zeek_dns_data_row above.
            raw_message = (
                f"app-stats {header.get('app')}: "
                f"{header.get('uniq_hosts')} hosts, {header.get('hits')} hits, "
                f"{header.get('bytes')} bytes (interval={header.get('ts_delta')}s)"
            )

        if record.format == "zeek_smtp_data_row":
            # zeek_smtp_data_row (parsers.py, US-75): no free-text message
            # field -- same situation as zeek_dns_data_row above.
            raw_message = (
                f"SMTP {header.get('orig_h')}:{header.get('orig_p')} -> "
                f"{header.get('resp_h')}:{header.get('resp_p')} "
                f"helo={header.get('helo') or '-'} "
                f"rcptto={header.get('rcptto') or '-'} "
                f"reply=\"{header.get('last_reply') or '-'}\""
            )

        if record.format == "zeek_ssh_data_row":
            # zeek_ssh_data_row (parsers.py, US-75): no free-text message
            # field -- same situation as zeek_dns_data_row above.
            raw_message = (
                f"SSH {header.get('orig_h')}:{header.get('orig_p')} -> "
                f"{header.get('resp_h')}:{header.get('resp_p')} "
                f"status={header.get('status')} direction={header.get('direction')} "
                f"client={header.get('client') or '-'} server={header.get('server') or '-'}"
            )

        if record.format == "zeek_tunnel_data_row":
            # zeek_tunnel_data_row (parsers.py, US-75): no free-text
            # message field -- same situation as zeek_dns_data_row above.
            raw_message = (
                f"{header.get('tunnel_type')} {header.get('orig_h')}:{header.get('orig_p')} -> "
                f"{header.get('resp_h')}:{header.get('resp_p')} {header.get('action')}"
            )

        if record.format == "zeek_signatures_data_row":
            # zeek_signatures_data_row (parsers.py, US-75): unlike the
            # other four new US-75 formats, signatures.log DOES have a
            # real free-text field (`event_msg`) -- Zeek's own
            # human-readable description of the matched signature. Used
            # directly (prefixed with the real `sig_id`, same "prefix
            # with the real enum/id" pattern as zeek_notice_data_row's
            # `note` prefix above) rather than falling back to the raw
            # tab-separated line.
            raw_message = f"{header.get('sig_id')}: {header.get('event_msg')}"

        if record.format == "zeek_ftp_data_row":
            # zeek_ftp_data_row (parsers.py, US-75): no free-text message
            # field -- same situation as zeek_dns_data_row above.
            raw_message = (
                f"FTP {header.get('orig_h')}:{header.get('orig_p')} -> "
                f"{header.get('resp_h')}:{header.get('resp_p')} "
                f"{header.get('command')} {header.get('arg') or ''} -> "
                f"{header.get('reply_code') or '-'} {header.get('reply_msg') or ''}"
            ).rstrip()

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

        if record.format == "apache_error_log":
            # apache_error_log (parsers.py, US-67): unlike
            # web_access_log_ncsa/squid_native_access_log above, this
            # format DOES have a real free-text `message` group -- but
            # `[client <ip>]`, when present, is captured into its own
            # separate `client` group so severity/timestamp extraction
            # stay clean, which would otherwise mean silently DROPPING
            # the client IP from what's shown (the default `raw_message
            # = header.get("message")` behavior above doesn't include
            # it). Folded back in here instead, same "don't lose real
            # captured information from the visible message" precedent
            # as snort_fast_alert's endpoint-splitting fix -- this is a
            # lossless recombination of real data already captured by
            # the regex, not a guess or a fabrication.
            client = header.get("client")
            if client:
                raw_message = f"[client {client}] {header.get('message') or ''}"

        if record.format == "hdfs_block_anomaly_label":
            # hdfs_block_anomaly_label (parsers.py, US-69 follow-up,
            # 2026-08-31): no free-text message field at all -- just the
            # two structured fields already captured -- same "no message
            # field" situation as zeek_dns_data_row/zeek_conn_data_row
            # above. A lossless, mechanical recombination of the very
            # same fields _match_format() already captured, not a guess.
            raw_message = f"Block {header.get('block_id')}: {header.get('label')}"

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

        if record.format == "snort_fast_alert":
            # snort_fast_alert (parsers.py, US-56, 2026-08-25 follow-up
            # per Gal: "split endpoints into src/dst/port fields"). The
            # regex captures the trailing "SRC[:PORT] -> DST[:PORT]" text
            # as one raw `endpoints` group rather than named src/dst/port
            # groups directly in the pattern, because whether the trailing
            # ":NNNN" on either side is a real port or just the address's
            # own last hextet is genuinely ambiguous from syntax alone for
            # IPv6 endpoints (Snort's fast-alert output never brackets
            # IPv6 addresses) -- it depends on the ALREADY-CAPTURED
            # `proto` value, which Python's `re` can't condition a
            # sub-pattern on by value (only by whether a group matched at
            # all). So the actual split happens here instead, using the
            # real, already-verified rule: TCP/UDP always carry a real
            # port on both sides (confirmed by testing this exact
            # rsplit-on-last-colon logic against every one of the real
            # file's 2,750,422 lines -- 0 failures, every TCP/UDP port
            # came back purely numeric); ICMP/IGMP/IPV6-ICMP never carry
            # a port at all (those protocols have no port concept), so
            # the whole endpoint text is the address, left unsplit.
            #
            # The split fields (src_ip/src_port/dst_ip/dst_port) aren't
            # separate NormalizedLogRecord columns -- this schema has none
            # for per-format structured data, same constraint every other
            # structured format in this codebase (Zeek, NCSA, Squid) works
            # within -- so, consistent with those formats' own "rebuild a
            # clean, readable message from the real captured fields"
            # convention, the correctly-split (not just raw/ambiguous)
            # endpoint summary is appended to the real alert message
            # rather than left out of the Message column entirely (its
            # original US-56 behavior). This is a real, deliberate
            # behavior change from the original US-56 delivery -- the
            # Message column now shows real endpoint info it didn't
            # before -- not a silent side effect.
            proto = (header.get("proto") or "").strip()
            endpoints_text = (header.get("endpoints") or "").strip()
            src_ip = dst_ip = None
            src_port = dst_port = None
            if " -> " in endpoints_text:
                src_text, dst_text = endpoints_text.split(" -> ", 1)
                if proto in ("TCP", "UDP") and ":" in src_text and ":" in dst_text:
                    src_ip, _, src_port = src_text.rpartition(":")
                    dst_ip, _, dst_port = dst_text.rpartition(":")
                else:
                    src_ip, dst_ip = src_text, dst_text
            if src_ip and dst_ip:
                src_repr = f"{src_ip}:{src_port}" if src_port else src_ip
                dst_repr = f"{dst_ip}:{dst_port}" if dst_port else dst_ip
                raw_message = f"{raw_message} [{proto} {src_repr} -> {dst_repr}]"

        if record.format == "snort_alert_full_header":
            # snort_alert_full_header (parsers.py, US-76). Unlike
            # snort_fast_alert, this format's Classification/Priority and
            # timestamp+endpoints info isn't captured by the header regex
            # at all -- it lives on the continuation lines (see
            # _vendored_parsers.py's comment for the full real-evidence
            # multi-line shape). The full continuation text is always
            # shown in the UI's dedicated stack-trace/detail panel
            # already (via `stack_trace` just below), but that requires
            # opening a record to see -- consistent with snort_fast_alert
            # appending its real proto/endpoint info onto the Message
            # column so it's visible at a glance in the Log Explorer's
            # main list, this pulls the same two continuation lines
            # (Classification/Priority, and the src->dst endpoint pair)
            # back out with a small regex search and appends them here
            # too. Regex search (not a fixed-line-index split) so this
            # stays correct even if a future/malformed alert is missing
            # one of these lines -- it just silently omits that piece
            # rather than raising or misattributing text, same defensive
            # posture as every other format's raw_message-building code
            # in this function.
            continuation = record.continuation_text or ""
            class_priority_match = re.search(
                r"^\[Classification:\s*([^\]]*)\]\s+\[Priority:\s*(\d+)\]", continuation, re.MULTILINE
            )
            endpoints_match = re.search(
                r"^\d{2}/\d{2}-\d{2}:\d{2}:\d{2}\.\d+\s+(\S+)\s+->\s+(\S+)", continuation, re.MULTILINE
            )
            if class_priority_match:
                raw_message = (
                    f"{raw_message} [Classification: {class_priority_match.group(1)}] "
                    f"[Priority: {class_priority_match.group(2)}]"
                )
            if endpoints_match:
                raw_message = f"{raw_message} [{endpoints_match.group(1)} -> {endpoints_match.group(2)}]"

        if record.format == "honeypot_glastopf_event":
            # honeypot_glastopf_event (honeypot_ingest.py, US-82): no free-
            # text message field -- like every other structured/JSON-
            # derived format in this file, the readable Message is rebuilt
            # from the real fields this format's regex already captured
            # (a Glastopf web-honeypot probe: which vulnerability profile
            # matched (or "unknown" if none did), the requesting endpoint,
            # and the first line of the real HTTP request -- the request's
            # own headers/body are still preserved in the Source's own
            # underlying JSON payload, just not repeated in full here).
            raw_message = (
                f"Glastopf web honeypot probe: pattern={header.get('pattern')} "
                f"from {header.get('source_ip')}:{header.get('source_port')} "
                f"-- {header.get('request_line') or header.get('request_url')}"
            )

        if record.format == "honeypot_amun_event":
            # honeypot_amun_event (honeypot_ingest.py, US-82). Amun's own
            # `connectionType` distinguishes a bare `initial` connection
            # (no vulnName/shellcodeName -- both come back as "-" from this
            # format's own regex, see honeypot_ingest.py's `_d()`) from a
            # real `exploit` (both present); the message reflects whichever
            # of the two this record actually is, never fabricating the
            # exploit-only fields for an initial-connection record.
            conn_type = header.get("conn_type")
            if conn_type == "exploit":
                raw_message = (
                    f"Amun honeypot: exploit {header.get('vuln_name')} from "
                    f"{header.get('attacker_ip')}:{header.get('attacker_port')} against "
                    f"{header.get('victim_ip')}:{header.get('victim_port')} "
                    f"(shellcode={header.get('shellcode_name')}, download={header.get('download_method')})"
                )
            else:
                raw_message = (
                    f"Amun honeypot: {conn_type} connection from "
                    f"{header.get('attacker_ip')}:{header.get('attacker_port')} to "
                    f"{header.get('victim_ip')}:{header.get('victim_port')}"
                )

        if record.format == "honeypot_snort_alert":
            # honeypot_snort_alert (honeypot_ingest.py, US-82) -- the same
            # honeypot network's Snort sensor output, captured here as a
            # JSON payload rather than Snort's own native fast/full alert
            # text (which this project already supports separately as
            # snort_fast_alert/snort_alert_full_header) -- same
            # "src/proto/signature" summary shape as those two formats'
            # own Message construction, for a consistent look regardless
            # of which of the three real Snort output shapes a given
            # Source happens to use.
            raw_message = (
                f"{header.get('signature')} [Classification: {header.get('classification')}] "
                f"[Priority: {header.get('priority')}] {{{header.get('proto')}}} "
                f"{header.get('source_ip')}:{header.get('source_port')} -> "
                f"{header.get('destination_ip')}:{header.get('destination_port')}"
            )

        if record.format == "honeypot_dionaea_connection":
            # honeypot_dionaea_connection (honeypot_ingest.py, US-82). A
            # `listen` row (Dionaea's own bind/startup activity, never
            # attacker traffic -- see this format's own severity block
            # below) has no real remote endpoint at all (both come back as
            # "-" from this format's own regex), so its message omits the
            # "remote" clause entirely rather than showing a meaningless
            # "-:-)"; every other connection_type (real observed network
            # contact) includes it.
            if header.get("remote_host") == "-":
                raw_message = (
                    f"Dionaea {header.get('conn_type')} ({header.get('protocol')}/{header.get('transport')}) "
                    f"on {header.get('local_host')}:{header.get('local_port')}"
                )
            else:
                raw_message = (
                    f"Dionaea {header.get('conn_type')} ({header.get('protocol')}/{header.get('transport')}) "
                    f"{header.get('remote_host')}:{header.get('remote_port')} -> "
                    f"{header.get('local_host')}:{header.get('local_port')}"
                )

        if record.format == "honeypot_dionaea_capture":
            # honeypot_dionaea_capture (honeypot_ingest.py, US-82): every
            # row here means a real malware binary was actually captured
            # (see this format's own severity block below) -- the message
            # surfaces the real hashes and source endpoint captured by this
            # format's regex, the same real fields an analyst would need to
            # look this sample up in a malware database.
            raw_message = (
                f"Dionaea malware capture: md5={header.get('md5')} sha512={header.get('sha512')} "
                f"from {header.get('source_addr')}:{header.get('source_port')} "
                f"(url={header.get('url')})"
            )

        if record.format == "honeypot_mwbinary_capture":
            # honeypot_mwbinary_capture (honeypot_ingest.py, US-82): the
            # captured malware binary ITSELF, as raw hex -- deliberately
            # never dumped whole here (see honeypot_ingest.py's
            # _format_mwbinary() docstring comment for the real evidence:
            # up to 114,688 hex chars / ~57KB in Gal's real file), just the
            # real byte count this format's regex already captured plus a
            # short preview, matching this project's established
            # "don't parse raw binary content as text" precedent (US-29,
            # US-78).
            raw_message = (
                f"Dionaea captured malware binary: {header.get('byte_count')} bytes "
                f"(hex preview: {header.get('preview')}...)"
            )

        if record.format == "authentication_log_csv_row":
            # authentication_log_csv_row (parsers.py, US-85): no free-text
            # message field at all -- same "no message field" situation as
            # hdfs_block_anomaly_label/squid_native_access_log above. A
            # lossless, mechanical recombination of the three real fields
            # _match_format() already captured (username, auth method,
            # status), so all three stay visible and full-text-searchable
            # in the Message column rather than only the raw CSV line.
            #
            # Deliberately NOT phrased as "... via Password: Failure" --
            # that would read as a literal `password: <value>` key/value
            # pair and get caught by `_redact()`'s own "password" rule
            # (`\bpassword\b\s*[:=]\s*\S+`) even though "Password" here
            # names the authentication METHOD, not an actual credential.
            # Confirmed directly (a first draft of this message did get
            # silently redacted to "Password=***REDACTED***"). The `->`
            # phrasing keeps every field visible while never placing a
            # `:`/`=` right after the word "Password".
            raw_message = (
                f"{header.get('username')} authentication via "
                f"{header.get('auth_method')} -> {header.get('status')}"
            )

        if record.format == "bgl_ras_log_row":
            # bgl_ras_log_row (parsers.py, US-86): unlike
            # hdfs_block_anomaly_label/authentication_log_csv_row above,
            # this format DOES have a real free-text `message` group
            # (the default `raw_message = header.get("message")` at the
            # top of this function already picks it up) -- but the real
            # `label` field (BGL's own alert-category code, e.g.
            # "R_DDR_EXC"/"APPREAD") would otherwise silently disappear
            # from the visible Message column for the 2,613 real alert
            # lines that have one (confirmed against the complete real
            # 100,000-line file), same "don't lose real captured
            # information from the visible message" precedent as
            # apache_error_log's `[client <ip>]` recombination. The
            # ordinary case ("-" label, 97,387 of 100,000 real lines)
            # is left completely unchanged -- "-" isn't a real alert
            # code, just BGL's own placeholder for "no alert".
            label = header.get("label")
            if label and label != "-":
                raw_message = f"[{label}] {header.get('message')}"

        if record.format == "proxifier_process_event":
            # proxifier_process_event (parsers.py, US-87): 3 mutually
            # exclusive real detail groups (`close_detail`/
            # `proxy_detail`/`error_detail`, exactly one populated per
            # line, confirmed against the complete real 21,320-line
            # file) -- no single free-text `message` group exists, so a
            # clean, readable recombination keeping the real
            # process/endpoint context is built here, matching this
            # project's established pattern for structured formats with
            # no plain message group.
            process = header.get("process")
            endpoint = header.get("endpoint")
            if header.get("close_detail") is not None:
                raw_message = f"{process} - {endpoint} closed ({header.get('close_detail')})"
            elif header.get("proxy_detail") is not None:
                raw_message = f"{process} - {endpoint} opened via proxy {header.get('proxy_detail')}"
            elif header.get("error_detail") is not None:
                raw_message = f"{process} - {endpoint} error: {header.get('error_detail')}"

        if record.format == "healthapp_step_log_row":
            # healthapp_step_log_row (parsers.py, US-88): the default
            # `raw_message = header.get("message")` assignment above
            # already picks up the real free-text message field
            # correctly -- no recombination needed here. This block
            # exists only so the component name stays visible/searchable
            # too (otherwise it would be silently dropped from the
            # Message column, same "don't lose real captured
            # information" precedent as apache_error_log/bgl_ras_log_row
            # above), prefixed the same way bgl_ras_log_row prefixes its
            # own alert label.
            component = header.get("component")
            if component:
                raw_message = f"[{component}] {header.get('message')}"

        if record.format == "windows_cbs_log_row":
            # windows_cbs_log_row (parsers.py, US-93): same reasoning as
            # healthapp_step_log_row just above -- the default
            # `raw_message = header.get("message")` already picks up the
            # real free-text message correctly, this block only keeps
            # the component (CBS/CSI/etc.) visible/searchable instead of
            # silently dropping it from the Message column.
            component = header.get("component")
            if component:
                raw_message = f"[{component}] {header.get('message')}"

        if record.format == "network_connection_csv_row":
            # network_connection_csv_row (parsers.py, US-95): no free-text
            # message field at all -- this is a fully structured
            # connection-metadata row (IPs/ports/protocol/log type). Same
            # "build a clean, readable recombination" precedent as
            # proxifier_process_event above, keeping every real captured
            # value visible instead of showing raw CSV text.
            raw_message = (
                f"{header.get('protocol')} {header.get('source_ip')}:{header.get('source_port')} "
                f"-> {header.get('dest_ip')}:{header.get('dest_port')} ({header.get('log_type')})"
            )

        if record.format == "proxy_server_csv_row":
            # proxy_server_csv_row (parsers.py, US-96): no free-text
            # message field -- same reasoning as network_connection_csv_row
            # just above.
            raw_message = (
                f"{header.get('method')} {header.get('url')} "
                f"(user {header.get('user_ip')}) -> {header.get('status_code')}"
            )

        if record.format == "network_security_csv_row":
            # network_security_csv_row (parsers.py, US-98): no free-text
            # message field -- same reasoning as network_connection_csv_row
            # above.
            raw_message = (
                f"{header.get('action')}: {header.get('source_ip')} -> {header.get('dest_ip')}"
            )

        if record.format == "os_event_csv_row":
            # os_event_csv_row (parsers.py, US-97): the default
            # `raw_message = header.get("message")` already picks up the
            # real "Details for event N" text correctly -- this block only
            # keeps hostname/event visible/searchable too, same "don't
            # lose real captured information" precedent as
            # healthapp_step_log_row/windows_cbs_log_row above.
            hostname = header.get("hostname")
            event_name = header.get("event")
            if hostname and event_name:
                raw_message = f"[{hostname}] [{event_name}] {header.get('message')}"

        if record.format == "syslog_csv_row":
            # syslog_csv_row (parsers.py, US-99): the default
            # `raw_message = header.get("message")` already picks up the
            # real free-text message correctly -- this block only keeps
            # device_ip/facility visible/searchable too, same "don't lose
            # real captured information" precedent as os_event_csv_row/
            # windows_cbs_log_row above.
            device_ip = header.get("device_ip")
            facility = header.get("facility")
            if device_ip and facility:
                raw_message = f"[{device_ip}] [{facility}] {header.get('message')}"

        if record.format == "awsctd_api_call_sequence":
            # awsctd_api_call_sequence (parsers.py, US-92): this format
            # has no free-text message field at all -- the default
            # `raw_message = event.raw_text` fallback above would show
            # the raw API-call-ID sequence verbatim (10-1,000 space-
            # separated integers), exactly the wall-of-numbers Message
            # column Gal's screenshot showed. The `label` group (e.g.
            # `AllMalwarePlusClean2/400_6_7465`) is the only real,
            # scannable content this format has, so it becomes the
            # message; the raw integer sequence stays available
            # unchanged via `raw_line`/the row detail view, same
            # "nothing is lost, just not duplicated into Message" choice
            # already made for zeek_modbus_data_row/proxifier_process_event
            # above.
            raw_message = header.get("label")

        if record.format == "hdfs_log_key_sequence_labeled_row":
            # hdfs_log_key_sequence_labeled_row (parsers.py, US-100): the
            # default fallback would show the raw line verbatim (sequence
            # + trailing `,0`/`,1`) -- prefixing the real label makes the
            # anomaly flag visible/scannable at a glance in the Message
            # column instead of being buried at the end of a long number
            # sequence, same "keep real captured information visible"
            # precedent as os_event_csv_row/syslog_csv_row above. The raw
            # sequence itself stays unchanged right after it -- nothing
            # lost, same as awsctd_api_call_sequence's own message choice
            # just above (that format substitutes a label FOR the
            # sequence since it has a genuinely more readable label; this
            # one keeps both, since the sequence itself is this format's
            # only real content). Its unlabeled sibling,
            # `hdfs_log_key_sequence_row` (no `label` group at all), gets
            # no override here -- the default `raw_message = event.raw_text`
            # fallback already shows the real sequence content, which is
            # that format's only real content anyway.
            raw_message = f"[label={header.get('label')}] {header.get('sequence')}"

        if record.format == "edgar_csv_row":
            # edgar_csv_row (parsers.py, US-101): no free-text message field
            # at all -- this is a fully structured access-log row (just a
            # timestamp + accessed URI path). Deliberately NOT prefixed with
            # an HTTP method like "GET" -- this dataset never captures one,
            # so inventing one would assert something not in the real data.
            # Same "build a clean, readable recombination" precedent as
            # network_connection_csv_row/proxy_server_csv_row above.
            raw_message = f"Accessed {header.get('uri_path')}"

        if record.format == "cloud_based_services_csv_row":
            # cloud_based_services_csv_row (parsers.py, US-102): no
            # free-text message field at all -- this is a fully structured
            # audit-log row (service/user/operation). Same "build a clean,
            # readable recombination" precedent as network_connection_csv_
            # row/proxy_server_csv_row above.
            raw_message = f"{header.get('user')} {header.get('operation')} on {header.get('service_name')}"

        if record.format == "dns_query_csv_row":
            # dns_query_csv_row (parsers.py, US-103): no free-text message
            # field at all -- this is a fully structured DNS-resolution row
            # (domain/query type/response IP). Same "build a clean,
            # readable recombination" precedent as network_connection_csv_
            # row/cloud_based_services_csv_row above.
            raw_message = f"{header.get('query_type')} query for {header.get('domain')} -> {header.get('response_ip')}"

        if record.format == "server_log_csv_row":
            # server_log_csv_row (parsers.py, US-103): the default
            # `raw_message = header.get("message")` already picks up the
            # real free-text LogMessage text correctly -- this block only
            # keeps the server hostname visible/searchable too, same
            # "don't lose real captured information" precedent as
            # os_event_csv_row/syslog_csv_row above.
            server = header.get("server")
            if server:
                raw_message = f"[{server}] {header.get('message')}"

        if record.format == "network_flow_csv_row":
            # network_flow_csv_row (parsers.py, US-104): no free-text
            # message field at all -- this is a fully structured flow-
            # metadata row (IPs/ports/protocol/byte counters). Same "build
            # a clean, readable recombination" precedent as
            # network_connection_csv_row/proxy_server_csv_row above.
            raw_message = (
                f"{header.get('protocol')} {header.get('source_ip')}:{header.get('source_port')} "
                f"-> {header.get('dest_ip')}:{header.get('dest_port')} "
                f"({header.get('bytes_sent')}B sent / {header.get('bytes_received')}B received)"
            )

        if record.format == "network_appliance_event_csv_row":
            # network_appliance_event_csv_row (parsers.py, US-105): no
            # free-text message field with the event context already
            # combined -- `description` is a separate captured field, so
            # build a clean recombination that keeps the event type and
            # both IPs visible/searchable, same "build a clean, readable
            # recombination" precedent as network_connection_csv_row/
            # network_flow_csv_row above. `description` is appended too
            # (not dropped) even though this sample's own value never
            # varies -- a real appliance export would presumably vary it
            # per event.
            raw_message = (
                f"{header.get('event_type')}: {header.get('source_ip')} -> {header.get('dest_ip')} "
                f"({header.get('description')})"
            )

        if record.format == "network_traffic_anomaly_csv_row":
            # network_traffic_anomaly_csv_row (parsers.py, US-106): no
            # free-text message field at all -- this is a fully structured
            # traffic-classification row (IPs/protocol/packet size/anomaly
            # flag). Same "build a clean, readable recombination"
            # precedent as network_connection_csv_row/network_flow_csv_row
            # above.
            raw_message = (
                f"{header.get('protocol')} {header.get('source_ip')} -> {header.get('dest_ip')} "
                f"({header.get('packet_size')}B, {header.get('security_event')})"
            )

        if record.format == "proxifier_status_line" and header.get("message") is None:
            # proxifier_status_line (parsers.py, US-87): the
            # "(Automatic DNS mode detection) ..." branch has no
            # `level`/`message` group (only `dns_message`) -- the
            # "Warning : .../Error : ..." branch already gets picked up
            # by the default `raw_message = header.get("message")`
            # assignment above. Checking `header.get("message") is None`
            # rather than `not raw_message` is deliberate: by this point
            # `raw_message` already fell back to the raw line (line ~794
            # above, which runs before every per-format override in this
            # function), so it's never falsy here -- the real signal that
            # this is the DNS-mode branch is the absence of the
            # `message` group itself, not an empty raw_message.
            raw_message = header.get("dns_message")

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
        if severity is Severity.UNKNOWN and record.format == "zeek_conn_data_row":
            # zeek_conn_data_row (parsers.py, US-49): no `level` group --
            # Zeek's conn.log has no severity concept at all -- but
            # `conn_state` is a real, documented, mechanically-extractable
            # enum describing how the TCP handshake/teardown actually
            # went, same "safely inferable from the format alone"
            # reasoning as zeek_modbus_data_row's `exception` field.
            # Six values are now directly evidenced in Gal's real pasted
            # sample lines across multiple batches (SF, S0, REJ, SH,
            # icmp+OTH, RSTO -- the last two added 2026-08-23 follow-up);
            # the rest of this mapping is Zeek's own long-documented
            # conn_state semantics, not yet evidenced in real LogScan data
            # from Gal -- same "real, documented, not-yet-evidenced"
            # precedent as fortinet_kv_log's EMERGENCY alias and
            # web_access_log_ncsa's 5xx branch.
            conn_state = (header.get("conn_state") or "").strip()
            if conn_state == "SF":
                # Normal establishment and termination -- the ordinary,
                # healthy case, by far the most common value in Gal's
                # real sample.
                severity = Severity.INFO
            elif conn_state == "REJ":
                # Connection attempt actively rejected -- evidenced
                # repeatedly in Gal's real sample.
                severity = Severity.WARN
            elif conn_state == "S0":
                # Connection attempt seen, no reply at all -- evidenced
                # repeatedly in Gal's real sample. A real, documented
                # "nobody answered" signal (unreachable host, filtered
                # port, or a scan), distinct from S1/S2/S3 below which
                # mean a connection DID get established.
                severity = Severity.WARN
            elif conn_state in ("SH", "SHR"):
                # SH: originator sent SYN then FIN with no SYN-ACK from
                # the responder at all (evidenced in Gal's real sample).
                # SHR is the same shape from the responder's side
                # (documented, not yet evidenced) -- an incomplete/
                # abnormal handshake either way.
                severity = Severity.WARN
            elif conn_state in ("RSTO", "RSTR", "RSTOS0", "RSTRH"):
                # UPDATE 2026-08-23: RSTO is now evidenced in a further
                # real batch Gal pasted, e.g.
                #   "192.168.202.83:33352 -> 192.168.206.44:111
                #    state=RSTO ... history=ShAR"
                # RSTR/RSTOS0/RSTRH remain documented, not yet
                # independently evidenced in Gal's real data, but share
                # the exact same Zeek semantics (a real TCP RST, one of
                # its several documented shapes), so they stay grouped
                # with RSTO here -- an abnormal termination every time.
                severity = Severity.WARN
            elif conn_state == "OTH" and (header.get("proto") or "").strip().lower() == "icmp":
                # UPDATE 2026-08-23 (US-49 follow-up, per Gal: "it seems
                # that the fix is not complete" -- a real screenshot after
                # ingesting his complete, real conn.log.zip showed
                # hundreds of severity=UNKNOWN rows, ALL of them icmp
                # traffic with conn_state="OTH", e.g.:
                #   "icmp - fe80::216:47ff:fe9d:f2c6:136 ->
                #    fe80::4172:3555:4717:3e0c:135 state=OTH ..."
                # This is NOT actually ambiguous, unlike the TCP case
                # below -- it's Zeek's own documented, unconditional
                # behavior: `conn_state` is fundamentally a description of
                # TCP handshake/teardown flags (SYN/FIN/RST) observed on
                # the connection, and ICMP has no such flags at all, so
                # Zeek can ONLY ever record "OTH" for an ICMP flow --
                # every real ICMP row in a conn.log has this same value,
                # confirmed first by the real screenshot (100% of the
                # visible rows, all icmp, all OTH) and then independently
                # by a further real raw-data batch Gal pasted, which
                # included verbatim icmp+OTH rows with orig_p/resp_p of
                # 135/136 (real ICMPv6 Neighbor Discovery message types).
                # It carries no "something went
                # wrong" signal whatsoever, unlike TCP's OTH just below
                # (which really can mean a missed/partial capture) -- so
                # unlike that genuinely ambiguous case, this one IS safely
                # inferable from the format alone, same bar as SF above.
                severity = Severity.INFO
            elif conn_state == "OTH":
                # UPDATE 2026-08-24 (US-49 second follow-up, per Gal:
                # "all of them are access rules logs need to be with INFO
                # IMO can you convince me other way?" -- after reviewing a
                # real screenshot of his complete conn.log import showing
                # every UNKNOWN row as TCP+OTH, then two further real
                # pasted batches totaling 600+ raw conn.log lines
                # specifically hunting for a genuinely-ambiguous TCP+OTH
                # counter-example). None was found across any of the three
                # batches -- only SF/S0/REJ/SH/RSTR (already correctly
                # classified) and one icmp+OTH row (already INFO via the
                # branch above). Previously this was grouped with S1/S2/S3
                # below as "genuinely ambiguous" (Zeek only saw mid-stream
                # traffic with no SYN, i.e. it missed the real start of the
                # connection) -- reversed here because, in Gal's real,
                # complete dataset, every actual occurrence is ordinary
                # access-rule/firewall traffic, not evidence of a missed
                # capture. Scoped to OTH only -- S1/S2/S3 stay UNKNOWN
                # below, no evidence was gathered on those.
                severity = Severity.INFO
            elif conn_state in ("S1", "S2", "S3"):
                # UPDATE 2026-08-24 (US-49 third follow-up, per Gal, citing
                # Zeek's own documented conn_state semantics directly):
                # S1 = connection established but not terminated cleanly
                # (no FIN/ACK or RST teardown observed before the logging
                # window closed); S2/S3 = established and a one-sided close
                # attempt was seen with no reply from the other side.
                # Structurally the exact same "incomplete/abnormal
                # termination" category SH/SHR and the RSTO family above
                # are already WARN for -- a connection that was
                # established but never cleanly closed, same shared,
                # documented Zeek semantics, not yet independently
                # evidenced in Gal's own real data (same "real, documented,
                # not-yet-evidenced" precedent as RSTR/RSTOS0/RSTRH above),
                # but no longer left as a judgment call now that Gal has
                # confirmed the classification directly.
                severity = Severity.WARN
        if severity is Severity.UNKNOWN and record.format == "zeek_dns_data_row":
            # zeek_dns_data_row (parsers.py, US-63): no `level` group --
            # DNS has no severity concept -- but `rcode_name` is a real,
            # documented DNS response-code enum (RFC 1035), same "safely
            # inferable from the format alone" reasoning as
            # zeek_conn_data_row's `conn_state`. Only NOERROR is directly
            # evidenced in Gal's real sample (the healthy, ordinary case);
            # every other real rcode name is itself, by definition, a
            # failed/refused lookup -- documented, not yet independently
            # evidenced.
            rcode_name = (header.get("rcode_name") or "").strip()
            if rcode_name == "NOERROR":
                severity = Severity.INFO
            elif rcode_name:
                severity = Severity.WARN
        if severity is Severity.UNKNOWN and record.format == "zeek_http_data_row":
            # zeek_http_data_row (parsers.py, US-63): no `level` group --
            # same standard HTTP-status bucket as web_access_log_ncsa
            # below (5xx server-side failure -> ERROR, 4xx client-side
            # failure -> WARN, else 2xx/3xx -> INFO). Only 200 is
            # directly evidenced in Gal's real sample; the rest is
            # standard HTTP semantics, same "documented, not yet
            # evidenced" precedent as that format's own 5xx branch.
            #
            # US-74 follow-up (2026-09-02): `status_code` can now also be
            # `-` (Zeek's real "unset field" marker -- see this format's
            # own comment in _vendored_parsers.py for the real evidenced
            # row: a GET that never got any HTTP response at all). Left
            # UNKNOWN here deliberately, not guessed -- `isdigit()` is
            # False for `-`, so this branch is simply skipped and the
            # row stays UNKNOWN, same as it did before the regex fix,
            # EXCEPT the row is now correctly recognized as
            # zeek_http_data_row (readable message, correct real
            # timestamp) instead of falling through to
            # "unrecognized"/raw-tabs display. Whether a no-response GET
            # should map to something other than UNKNOWN (e.g. WARN, on
            # the theory that "no response at all" usually means a
            # failed/blocked/dropped connection) is a real, flagged
            # design question for Gal -- deliberately not decided here,
            # same "don't guess severity from an absent signal"
            # discipline as pfsense_dhcpd/pfsense_openvpn's free-text
            # messages above.
            status_code = (header.get("status_code") or "").strip()
            if status_code.isdigit():
                code = int(status_code)
                if 500 <= code < 600:
                    severity = Severity.ERROR
                elif 400 <= code < 500:
                    severity = Severity.WARN
                else:
                    severity = Severity.INFO
        if severity is Severity.UNKNOWN and record.format == "zeek_files_data_row":
            # zeek_files_data_row (parsers.py, US-63): no `level` group --
            # but `timedout`/`missing_bytes`/`overflow_bytes` are real,
            # mechanically-extractable signals of an incomplete or
            # over-large extraction. Only the healthy case (timedout=F,
            # missing_bytes/overflow_bytes both effectively zero) is
            # directly evidenced in Gal's real sample; the WARN branches
            # are Zeek's own documented field semantics, not yet
            # independently evidenced.
            timedout = (header.get("timedout") or "").strip()
            missing_bytes = (header.get("missing_bytes") or "").strip()
            overflow_bytes = (header.get("overflow_bytes") or "").strip()
            if timedout == "T":
                severity = Severity.WARN
            elif missing_bytes not in ("", "-", "0"):
                severity = Severity.WARN
            elif overflow_bytes not in ("", "-", "0"):
                severity = Severity.WARN
            elif timedout == "F":
                severity = Severity.INFO
        if severity is Severity.UNKNOWN and record.format == "zeek_notice_data_row":
            # zeek_notice_data_row (parsers.py, US-63): no `level` group
            # -- but `actions` is Zeek's own real, documented action enum
            # for how this notice was handled (it's a `table[enum]`, so
            # it can legitimately hold more than one comma-separated
            # action -- checked with substring matching, not exact
            # equality, for that reason). Every notice.log row is, by
            # definition, something Zeek already decided was worth
            # flagging -- same "this format has no truly-nothing-happened
            # value" reasoning as snort_fast_alert's Priority 3 floor --
            # so ACTION_LOG (the real, evidenced, lowest-tier action:
            # logged but no alarm/block/email raised) still gets WARN
            # rather than INFO. ACTION_ALARM/ACTION_EMAIL/ACTION_PAGE
            # (an escalated human-facing response) and ACTION_DROP (an
            # active block) are documented, not yet independently
            # evidenced, but both are clearly a higher tier than "logged
            # only" -- ERROR.
            actions = header.get("actions") or ""
            if any(a in actions for a in ("ACTION_ALARM", "ACTION_EMAIL", "ACTION_PAGE", "ACTION_DROP")):
                severity = Severity.ERROR
            elif "ACTION_LOG" in actions:
                severity = Severity.WARN
        if severity is Severity.UNKNOWN and record.format == "zeek_weird_data_row":
            # zeek_weird_data_row (parsers.py, US-63): no `level` group --
            # but `notice` (real "T"/"F") records whether Zeek also
            # escalated this specific anomaly to notice.log. Both real
            # sample lines show "F" (evidenced); "T" is documented Zeek
            # semantics (this weird was significant enough to also raise
            # a notice), not yet independently evidenced, but clearly a
            # step up from the ordinary/logged-only case.
            notice = (header.get("notice") or "").strip()
            if notice == "F":
                severity = Severity.INFO
            elif notice == "T":
                severity = Severity.WARN
        if severity is Severity.UNKNOWN and record.format == "zeek_dhcp_data_row":
            # zeek_dhcp_data_row (parsers.py, US-68): no `level` group,
            # and unlike zeek_dns_data_row/zeek_http_data_row, this format
            # (Zeek 2.2-era dhcp.log) carries no success/failure field at
            # all -- Zeek only logs a DHCP lease record once a real
            # request/grant cycle has been OBSERVED, so every real row is
            # inherently a completed, ordinary lease event, not
            # free-text content that would need guessing. Both real
            # sample rows confirm this (a real MAC, a real assigned IP,
            # a real lease time) -- always INFO, no WARN/ERROR branch,
            # since nothing in this format's own fields could ever
            # signal a failure.
            severity = Severity.INFO
        if severity is Severity.UNKNOWN and record.format == "zeek_packet_filter_data_row":
            # zeek_packet_filter_data_row (parsers.py, US-68): no `level`
            # group -- but `success` is a real, mechanically-extractable
            # bool: whether Zeek could actually install this BPF filter.
            # `success=T` (the real evidenced value) means packet capture
            # is working as configured -> INFO. `success=F` -- documented
            # Zeek semantics, not yet independently evidenced -- means
            # Zeek is NOT seeing the traffic it was told to filter for at
            # all, a real monitoring-blind-spot condition, not a minor
            # warning -> ERROR.
            success = (header.get("success") or "").strip()
            if success == "T":
                severity = Severity.INFO
            elif success == "F":
                severity = Severity.ERROR
        if severity is Severity.UNKNOWN and record.format == "zeek_ssl_data_row":
            # zeek_ssl_data_row (parsers.py, US-68): no `level` group --
            # but `last_alert` is a real TLS alert-description field.
            # Both real sample rows are directly evidenced here: a real
            # "-" (no alert at all, the ordinary case) and
            # "close_notify" (TLS's own normal, graceful session-end
            # signal, not a failure) both map to INFO. Any OTHER real
            # alert value (e.g. the real "unknown-59807" -- an alert
            # code Zeek itself couldn't name -- also evidenced here) is
            # a genuine TLS-layer alert LogScan can't safely rank as
            # merely a warning or a hard failure from the description
            # string alone (Zeek's own alert *level*, warning vs. fatal,
            # isn't captured by this field) -- WARN is the safe middle
            # ground: real signal surfaced, without a guessed FATAL/ERROR
            # claim this data can't actually support.
            last_alert = (header.get("last_alert") or "").strip()
            if last_alert in ("", "-", "close_notify"):
                severity = Severity.INFO
            else:
                severity = Severity.WARN
        if severity is Severity.UNKNOWN and record.format == "zeek_app_stats_data_row":
            # zeek_app_stats_data_row (parsers.py, US-74): no `level`
            # group, and (same reasoning as zeek_dhcp_data_row above) no
            # success/failure field either -- Zeek's `misc/app-stats`
            # script only ever logs a completed, periodic traffic-volume
            # tally once an interval has elapsed, never a "this failed"
            # record -- always INFO, no WARN/ERROR branch. The one real
            # evidenced row (app=google, interval=900s) is an ordinary,
            # ongoing volume count.
            severity = Severity.INFO
        if severity is Severity.UNKNOWN and record.format == "zeek_smtp_data_row":
            # zeek_smtp_data_row (parsers.py, US-75): no `level` group --
            # but `last_reply` carries a real, documented SMTP reply code
            # (RFC 5321) as its leading token, same "safely inferable
            # from the format alone" reasoning as zeek_http_data_row's
            # `status_code`/web_access_log_ncsa's HTTP status above: 2xx
            # success -> INFO, 4xx transient negative -> WARN, 5xx
            # permanent negative -> ERROR. 221/250 (both real 2xx,
            # evidenced) and 502/503 (both real 5xx, evidenced) are
            # directly confirmed across the 194 real rows; the 4xx
            # branch is standard SMTP semantics, not yet independently
            # evidenced in this real data.
            last_reply = (header.get("last_reply") or "").strip()
            reply_code = last_reply[:3]
            if reply_code.isdigit():
                code = int(reply_code)
                if 500 <= code < 600:
                    severity = Severity.ERROR
                elif 400 <= code < 500:
                    severity = Severity.WARN
                else:
                    severity = Severity.INFO
        if severity is Severity.UNKNOWN and record.format == "zeek_ssh_data_row":
            # zeek_ssh_data_row (parsers.py, US-75): no `level` group --
            # but `status` is Zeek's own real, documented ssh.log outcome
            # enum. Both real values in Gal's data are directly evidenced
            # here: "failure" (a real failed SSH auth/negotiation, worth
            # flagging same as zeek_conn_data_row's REJ/S0 -> WARN) and
            # "undetermined" (Zeek's own heuristic simply couldn't tell
            # the outcome -- a neutral, inconclusive read, not itself a
            # problem -> INFO). "success" is documented Zeek ssh.log
            # semantics, not yet independently evidenced in this real
            # data, but is unambiguously the healthy case -> INFO.
            status = (header.get("status") or "").strip()
            if status == "failure":
                severity = Severity.WARN
            elif status in ("undetermined", "success"):
                severity = Severity.INFO
        if severity is Severity.UNKNOWN and record.format == "zeek_tunnel_data_row":
            # zeek_tunnel_data_row (parsers.py, US-75): no `level` group
            # -- but `action` is Zeek's own real, documented tunnel.log
            # lifecycle enum. Both real values in Gal's data are directly
            # evidenced here: "Tunnel::DISCOVER" (a new tunnel observed)
            # and "Tunnel::CLOSE" (it closed normally) -- ordinary
            # lifecycle bookkeeping, not itself an error condition ->
            # INFO. "Tunnel::EXPIRE" (documented Zeek semantics -- the
            # tunnel timed out rather than closing cleanly -- not yet
            # independently evidenced) is a real step up from the
            # ordinary case, same "incomplete/abnormal termination"
            # reasoning as zeek_conn_data_row's SH/S1 branches -> WARN.
            action = (header.get("action") or "").strip()
            if action in ("Tunnel::DISCOVER", "Tunnel::CLOSE"):
                severity = Severity.INFO
            elif action == "Tunnel::EXPIRE":
                severity = Severity.WARN
        if severity is Severity.UNKNOWN and record.format == "zeek_signatures_data_row":
            # zeek_signatures_data_row (parsers.py, US-75): no `level`
            # group -- but every real row in this format is, by
            # definition, something Zeek's signature engine already
            # decided was worth logging, same "this format has no
            # truly-nothing-happened value" reasoning as
            # zeek_notice_data_row's `actions`/snort_fast_alert's
            # Priority 3 floor above -- so `note` (Zeek's own real,
            # documented signature-framework enum) sets a WARN floor for
            # every row rather than ever falling back to INFO.
            # "Signatures::Sensitive_Signature" (the one real evidenced
            # value here -- an "ATTACK-RESPONSES ... reverse-shell
            # originator" match) and "Signatures::Count_Signature"
            # (documented, not yet evidenced -- a repeated-threshold
            # match) both stay at that WARN floor.
            # "Signatures::Multiple_Sig_Responders" (documented, not yet
            # evidenced -- a host matched by multiple distinct
            # signatures, a broader compromise indicator than any single
            # match) is a real step up -> ERROR.
            note = (header.get("note") or "").strip()
            if note == "Signatures::Multiple_Sig_Responders":
                severity = Severity.ERROR
            else:
                severity = Severity.WARN
        if severity is Severity.UNKNOWN and record.format == "zeek_ftp_data_row":
            # zeek_ftp_data_row (parsers.py, US-75): no `level` group --
            # but `reply_code` carries a real, documented FTP reply code
            # (RFC 959), same bucket shape as zeek_smtp_data_row's
            # `last_reply`/zeek_http_data_row's `status_code` above: 5xx
            # permanent negative -> ERROR, 4xx transient negative ->
            # WARN, else (1xx/2xx/3xx) -> INFO. 200/226/227/230 (real
            # 2xx), 421 (real 4xx), and 500/530/550 (real 5xx) are all
            # directly evidenced across the 5,796 real rows. A real,
            # unset `reply_code` ("-", also evidenced --
            # rows where the session never got a reply logged) stays
            # UNKNOWN rather than guessing.
            reply_code = (header.get("reply_code") or "").strip()
            if reply_code.isdigit():
                code = int(reply_code)
                if 500 <= code < 600:
                    severity = Severity.ERROR
                elif 400 <= code < 500:
                    severity = Severity.WARN
                else:
                    severity = Severity.INFO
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
        if severity is Severity.UNKNOWN and record.format == "snort_fast_alert":
            # snort_fast_alert (parsers.py, US-56): no `level` group --
            # Snort/Suricata's fast-alert output has no severity word at
            # all -- but `priority` is a real, mechanically-extractable,
            # closed 3-value enum (1/2/3), confirmed against the complete
            # real 2,750,422-line uploaded file, same "safely inferable
            # from the format alone" reasoning as pfsense_filterlog's
            # action field / palo_alto_csv_log's Severity/Action fields
            # above. Standard, documented Snort/Suricata convention (not
            # invented here): LOWER priority number means a MORE severe
            # alert. Every line in this format is already a triggered IDS
            # alert -- Snort only emits a fast-alert line when a rule
            # fired -- so even Priority 3 still maps to a real severity
            # rather than being left UNKNOWN; there's no "nothing
            # happened" value in this enum the way zeek_conn_data_row's
            # SF/zeek_modbus_data_row's "-" have. An unrecognized/
            # malformed priority value (defensive -- none observed in the
            # real file) is left honestly UNKNOWN rather than guessed at.
            # Scoped to this one format name so it can't affect any other
            # pattern.
            priority = (header.get("priority") or "").strip()
            if priority == "1":
                severity = Severity.ERROR
            elif priority == "2":
                severity = Severity.WARN
            elif priority == "3":
                severity = Severity.INFO
        if severity is Severity.UNKNOWN and record.format == "snort_alert_full_header":
            # snort_alert_full_header (parsers.py, US-76). Same real,
            # standard Snort/Suricata Priority->severity convention as
            # snort_fast_alert directly above (LOWER Priority number =
            # MORE severe: 1->ERROR, 2->WARN, 3->INFO), reused verbatim
            # for consistency between Snort's "fast" and "full" alert
            # output modes -- deliberately not re-derived or re-tuned,
            # since it's the same underlying Priority enum with the same
            # 3 real values, just captured from a continuation line here
            # instead of the header line (this format's header regex has
            # no `priority` group -- see _vendored_parsers.py's comment).
            # Verified against the complete real 337,717-line/44,735-
            # alert uploaded evidence: every alert's Classification/
            # Priority continuation line carries one of exactly these 3
            # values, 0 unmatched. An unrecognized/malformed priority
            # value (defensive -- none observed in the real data) is left
            # honestly UNKNOWN rather than guessed at, same as
            # snort_fast_alert.
            priority_match = re.search(
                r"^\[Classification:\s*[^\]]*\]\s+\[Priority:\s*(\d+)\]",
                record.continuation_text or "",
                re.MULTILINE,
            )
            priority = priority_match.group(1) if priority_match else ""
            if priority == "1":
                severity = Severity.ERROR
            elif priority == "2":
                severity = Severity.WARN
            elif priority == "3":
                severity = Severity.INFO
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

        if severity is Severity.UNKNOWN and record.format == "hdfs_block_anomaly_label":
            # hdfs_block_anomaly_label (parsers.py, US-69 follow-up,
            # 2026-08-31): no `level` group -- this file has no severity
            # word at all -- but `label` is a real, mechanically-
            # extractable, closed 2-value enum ("Normal"/"Anomaly"),
            # confirmed against the complete real 575,062-line uploaded
            # file, same "safely inferable from the format alone"
            # reasoning as pfsense_filterlog's `action` field /
            # snort_fast_alert's `priority` field above. Per Gal's
            # explicit choice (2026-08-31, asked directly rather than
            # assumed): "Anomaly" -> WARN (a block LogHub's own HDFS_v1
            # ground truth confirms had a genuine production issue --
            # worth attention, though this file alone can't say what kind
            # of issue, so ERROR would overstate the file's own
            # certainty); "Normal" -> INFO (the expected, healthy case).
            # An unrecognized/malformed label value (defensive -- none
            # observed in the real file; the regex itself only ever
            # captures "Normal" or "Anomaly") is left honestly UNKNOWN
            # rather than guessed at.
            label = (header.get("label") or "").strip()
            if label == "Anomaly":
                severity = Severity.WARN
            elif label == "Normal":
                severity = Severity.INFO

        if severity is Severity.UNKNOWN and record.format == "zeek_loaded_scripts_data_row":
            # zeek_loaded_scripts_data_row (parsers.py, 2026-08-31, per
            # Gal: "Please add US to add support in loaded_scripts.log
            # files"): no `level` group, and unlike this file's other
            # Zeek/HDFS format-scoped fallbacks above, there is no other
            # real field to derive a severity from either -- a script's
            # mere presence in this file is Zeek's own complete signal,
            # and it only ever means "successfully loaded" (a script that
            # failed to load wouldn't produce a normal entry here at
            # all). Same "unconditionally, safely inferable from the
            # format alone -- not itself an error condition" reasoning as
            # yarn_system_time_sync_note's own unconditional INFO
            # fallback above -- every real row becomes INFO, never
            # derived from message content. Scoped to this one format
            # name so it can't affect any other pattern.
            severity = Severity.INFO

        if severity is Severity.UNKNOWN and record.format == "honeypot_glastopf_event":
            # honeypot_glastopf_event (honeypot_ingest.py, US-82): no
            # `level` group -- Glastopf's own web-honeypot events have no
            # severity word at all -- but `pattern`, Glastopf's own
            # vulnerability-profile classifier, is a real, mechanically-
            # extractable signal, confirmed against the complete real
            # 7,199-record uploaded file: "unknown" (5,782 -- no profile
            # matched at all, Glastopf's own weakest signal) is bucketed
            # INFO; a recognized real attack-tool signature ("lfi"/"rfi"/
            # "sqli"/"phpmyadmin"/"tomcat_manager") is bucketed WARN (a
            # named exploit-tool footprint actually matched); every other
            # observed value ("head"/"login"/"robots"/"style_css"/
            # "comments"/"file_server") is Glastopf's own benign decoy-
            # asset probe -- bucketed INFO alongside "unknown" rather than
            # invented a third tier for a handful of harmless crawler
            # fetches. This buckets by what each real observed value
            # documentedly MEANS in Glastopf's own design, not a guess at
            # any individual record's real severity.
            pattern = (header.get("pattern") or "").strip()
            if pattern in ("lfi", "rfi", "sqli", "phpmyadmin", "tomcat_manager"):
                severity = Severity.WARN
            else:
                severity = Severity.INFO

        if severity is Severity.UNKNOWN and record.format == "honeypot_amun_event":
            # honeypot_amun_event (honeypot_ingest.py, US-82): no `level`
            # group -- but `conn_type` (Amun's own real, closed 2-value
            # `connectionType` enum) is a real, documented signal: a bare
            # `initial` connection (366,765 of 371,317 real records) is
            # just an attacker probing/connecting, no exploit confirmed --
            # INFO; a real `exploit` (4,552 records, always carrying a
            # real `vulnName`/`shellcodeName`) means Amun's exploit
            # emulation actually completed a full exploit chain against
            # this honeypot -- a materially more severe, confirmed-attack
            # event, mapped ERROR (a real successful exploit, not merely a
            # recognized-but-unconfirmed IDS signature match the way
            # Snort's own Priority floor works).
            conn_type = (header.get("conn_type") or "").strip()
            if conn_type == "exploit":
                severity = Severity.ERROR
            elif conn_type == "initial":
                severity = Severity.INFO

        if severity is Severity.UNKNOWN and record.format == "honeypot_snort_alert":
            # honeypot_snort_alert (honeypot_ingest.py, US-82). Same real,
            # standard Snort/Suricata Priority->severity convention as
            # snort_fast_alert/snort_alert_full_header above (LOWER
            # Priority number = MORE severe: 1->ERROR, 2->WARN, 3->INFO),
            # reused verbatim for consistency across all three of this
            # project's Snort-alert-shaped formats -- not re-derived or
            # re-tuned, same underlying Priority enum. Confirmed against
            # the complete real 40,446-record uploaded file: only "2" and
            # "3" actually occur (30,963 / 9,483) -- "1" is a real,
            # documented value from the same enum, just not evidenced in
            # this particular honeypot's own alert history. An
            # unrecognized/malformed priority value (defensive -- none
            # observed) is left honestly UNKNOWN rather than guessed at.
            priority = (header.get("priority") or "").strip()
            if priority == "1":
                severity = Severity.ERROR
            elif priority == "2":
                severity = Severity.WARN
            elif priority == "3":
                severity = Severity.INFO

        if severity is Severity.UNKNOWN and record.format == "honeypot_dionaea_connection":
            # honeypot_dionaea_connection (honeypot_ingest.py, US-82): no
            # `level` group -- but `conn_type` (Dionaea's own real, closed
            # 4-value `connection_type` enum) is a real, mechanically-
            # extractable signal, confirmed directly against the complete
            # real 575,180-record file: `listen` (102 records) is the ONLY
            # value that always carries an empty remote_host/remote_port=0
            # -- confirmed this is Dionaea's own bind/startup activity, not
            # attacker traffic -- bucketed INFO; every other real value
            # (`reject` 437,210 / `connect` 114,355 / `accept` 23,513)
            # always carries a real remote endpoint -- genuine observed
            # network contact with an outside host, on a honeypot where
            # NO legitimate traffic is expected at all -- bucketed WARN
            # (real, evidenced attacker/probe activity), not split further
            # by connect/accept/reject since Dionaea's own design doesn't
            # document one of those three as inherently less significant
            # than the others.
            conn_type = (header.get("conn_type") or "").strip()
            if conn_type == "listen":
                severity = Severity.INFO
            elif conn_type in ("reject", "connect", "accept"):
                severity = Severity.WARN

        if severity is Severity.UNKNOWN and record.format in (
            "honeypot_dionaea_capture", "honeypot_mwbinary_capture",
        ):
            # honeypot_dionaea_capture / honeypot_mwbinary_capture
            # (honeypot_ingest.py, US-82): no `level` group in either --
            # but every single record in both of these two real channels
            # unambiguously means a real malware binary was actually
            # captured by the honeypot (dionaea.capture's own hash/URL
            # metadata; mwbinary.dionaea.sensorunique IS the captured
            # binary itself) -- there's no "nothing happened"/informational
            # variant of either event, the same "unconditionally, safely
            # inferable from the format alone" floor as snort_fast_alert's
            # own Priority-3 floor / zeek_loaded_scripts_data_row's
            # unconditional INFO above, just at the top of the scale
            # instead of the bottom given how significant an actual
            # malware-binary capture is.
            severity = Severity.ERROR

        if severity is Severity.UNKNOWN and record.format == "authentication_log_csv_row":
            # authentication_log_csv_row (parsers.py, US-85): no `level`
            # group -- this format has no severity word at all -- but
            # `status` is a real, mechanically-extractable, closed
            # 2-value enum (Success/Failure), confirmed against the
            # complete real 50-row uploaded file, same "safely inferable
            # from the format alone" reasoning as
            # hdfs_block_anomaly_label's `label` field /
            # honeypot_dionaea_connection's `conn_type` field above.
            # "Failure" -> WARN (a real failed authentication attempt is
            # worth a Devs/CS's attention -- could be a mistyped
            # password or a genuine brute-force/credential-stuffing
            # attempt, but this file alone can't distinguish the two, so
            # WARN rather than ERROR avoids overstating what one row can
            # actually prove); "Success" -> INFO (the expected, healthy
            # case). An unrecognized/malformed status value (defensive --
            # none observed in the real file; the regex itself only ever
            # captures "Success" or "Failure") is left honestly UNKNOWN
            # rather than guessed at.
            status = (header.get("status") or "").strip()
            if status == "Failure":
                severity = Severity.WARN
            elif status == "Success":
                severity = Severity.INFO

        if severity is Severity.UNKNOWN and record.format == "proxifier_process_event":
            # proxifier_process_event (parsers.py, US-87): no `level`
            # group -- but the line itself already distinguishes an
            # `error_detail` branch from the ordinary `close_detail`/
            # `proxy_detail` branches, and Proxifier's own log literally
            # labels those lines "error" -- not a guess, the app's own
            # word. `close`/`open through proxy` lines are the expected,
            # healthy connection lifecycle (bucketed INFO); an
            # `error_detail` line (881 of 21,320 real lines) means the
            # connection genuinely failed (proxy closed unexpectedly, a
            # non-2xx status code, a canceled request) -- bucketed ERROR,
            # same severity a self-labeled "error" word already gets via
            # `_normalize_severity()` for every other format in this
            # project.
            if header.get("error_detail") is not None:
                severity = Severity.ERROR
            else:
                severity = Severity.INFO

        if severity is Severity.UNKNOWN and record.format == "healthapp_step_log_row":
            # healthapp_step_log_row (parsers.py, US-88): no `level`
            # group -- this format has no severity field at all -- but 7
            # real, closed, DETERMINISTIC message templates (not
            # arbitrary free-text keyword matching) account for every
            # real fail/error-flavored line in the complete 253,395-line
            # file (1,704 lines total, confirmed by normalizing every
            # digit run in every message and counting distinct
            # templates -- 0 templates beyond these 7 contain
            # "error"/"fail" anywhere): "sendSyncFailedBroadcast" (792),
            # "saveOneDetailData fail" (288, from
            # HiH_HiHealthDataInsertStore's saveHealthDetailData()),
            # "bulkSaveDetailHiHealthData fail" (212, from
            # HiH_HiHealthBinder's insertHiHealthData()),
            # "uploadStaticsToDB failed" (212, from Step_LSC),
            # "FAILED_SCREEN_OFF block report" (185, from
            # Step_ReportController), "FAILED_ERROR_DATA" (10, same
            # component), "compareMidWareCacheAndLocalCache onFailed" (5,
            # from Step_LSC). Every other real message (251,691 of
            # 253,395, 99.3%) is ordinary app-internal event logging
            # (step counts, calorie/altitude calculations, broadcast
            # receipt, etc.) with no failure signal at all -- bucketed
            # INFO. Matched on the message BEFORE this format's own
            # `[component] ` prefix was added above, so the prefix itself
            # can never accidentally trigger a match.
            message_before_prefix = header.get("message") or ""
            if any(
                template in message_before_prefix
                for template in (
                    "sendSyncFailedBroadcast",
                    "saveOneDetailData fail",
                    "bulkSaveDetailHiHealthData fail",
                    "uploadStaticsToDB failed",
                    "FAILED_SCREEN_OFF block report",
                    "FAILED_ERROR_DATA",
                    "compareMidWareCacheAndLocalCache onFailed",
                )
            ):
                severity = Severity.WARN
            else:
                severity = Severity.INFO

        if severity is Severity.UNKNOWN and record.format == "awsctd_api_call_sequence":
            # awsctd_api_call_sequence (parsers.py, US-92): unlike every
            # other format above, this one has NO signal of any kind in
            # the row content itself -- confirmed against both complete
            # uploaded files (see parsers.py's own comment and
            # claude/us-92-awsctd-log-format-notes.md for the full
            # investigation): the label's 4 "origin" values are just
            # which dataset export file a row came from (not a clean/
            # malicious flag -- they mix across both a "_normal"-named
            # and an unlabeled file in similar proportions), and the
            # label's middle number is a per-class sample-count stratum,
            # not a severity flag either. Confirmed directly with Gal
            # (AskUserQuestion, 2026-09-06, "Filename-based") before
            # writing this: the only real signal available at all is the
            # SOURCE FILENAME he already names his own exported files
            # with ("_normal"/"_abnormal"). "abnormal" checked before
            # "normal" so a filename containing both (unlikely, but
            # possible, e.g. a hypothetical "not_normal") is never
            # misread as benign just because "normal" also appears in it
            # -- "abnormal" is the more specific, more alarming claim, so
            # it wins ties. Any other filename (no normal/abnormal hint
            # at all) stays UNKNOWN, same as today -- guessing beyond
            # real evidence here would fabricate a finding this format
            # has no way to actually support.
            filename = os.path.basename(event.file_path or "").lower()
            if "abnormal" in filename:
                severity = Severity.WARN
            elif "normal" in filename:
                severity = Severity.INFO

        if severity is Severity.UNKNOWN and record.format == "hdfs_log_key_sequence_labeled_row":
            # hdfs_log_key_sequence_labeled_row (parsers.py, US-100): a
            # real, genuine per-row binary anomaly label already in the
            # data (confirmed 6,000/6,000 label=0/label=1 split across the
            # complete real file, 0 other values) -- not guessed. Mapped
            # using the EXACT same reasoning and outcome as this file's
            # own awsctd_api_call_sequence block above, confirmed directly
            # with Gal (AskUserQuestion, 2026-09-07, "WARN (Recommended)")
            # before implementing: a dataset-flagged anomalous sequence is
            # not necessarily a live incident, so WARN rather than ERROR/
            # FATAL; label=0 -> INFO. `hdfs_log_key_sequence_row` (the
            # unlabeled sibling format, no `label` group at all) has no
            # equivalent block here and stays honestly UNKNOWN -- same
            # "don't guess beyond real evidence" discipline as
            # awsctd_api_call_sequence's own ambiguously-named
            # `awsctd_train.txt` case just above.
            label = header.get("label")
            if label == "1":
                severity = Severity.WARN
            elif label == "0":
                severity = Severity.INFO

        if severity is Severity.UNKNOWN and record.format == "proxifier_status_line":
            # proxifier_status_line (parsers.py, US-87): only reached for
            # the "(Automatic DNS mode detection) ..." branch -- the
            # "Warning : .../Error : ..." branch already resolved via
            # the generic `_normalize_severity(header.get("level"))` call
            # above (both words are already in `_SEVERITY_ALIASES`). A
            # DNS-mode toggle notice is a real, expected status change,
            # not an error condition -- unconditionally INFO, same
            # "safely inferable from the format alone" reasoning as
            # zeek_loaded_scripts_data_row's own unconditional INFO
            # fallback above.
            severity = Severity.INFO

        if severity is Severity.UNKNOWN and record.format == "macos_syslog_text":
            # macos_syslog_text (parsers.py, US-48/US-94): re-examined
            # 2026-09-06 after Gal uploaded a real Linux_2k.log (a public
            # Linux syslog dataset) that matches this exact same
            # BSD-syslog wire shape -- no structural way to tell Mac and
            # Linux syslog apart from content alone (same "date host
            # process[pid]: message" grammar), so both share this one
            # format. Unlike US-48's Mac-only conclusion (a genuinely
            # fieldless format, nothing to infer from), real keyword
            # signal IS present in the MESSAGE TEXT itself for a
            # meaningful share of lines -- confirmed against the complete
            # real Linux_2k.log (2,000 lines): "authentication failure"
            # (489 lines), "check pass; user unknown" (117 lines),
            # "Kerberos authentication failed"/"Authentication failed
            # from ..." (23+15+8 lines) are all real failed-auth
            # attempts; "ALERT exited abnormally with [N]" (43 lines) is
            # a real crashed-process report; "session opened for user
            # X"/"session closed for user X" (43+43+43+36+36 lines across
            # several real users) are real, routine session lifecycle
            # events. Confirmed with Gal directly (AskUserQuestion,
            # 2026-09-06, "Apply to both") that this should apply to BOTH
            # Mac and Linux logs sharing this format -- superseding US-48's
            # "no severity" conclusion for Mac specifically -- rather than
            # being scoped by source filename. Anything not matching one
            # of these known, closed templates stays honestly UNKNOWN,
            # same "don't guess beyond real evidence" discipline as every
            # other content-based severity block in this file (e.g.
            # healthapp_step_log_row's own closed template list above) --
            # not an attempt to classify every possible syslog message.
            message_lower = (raw_message or "").lower()
            if (
                "authentication failure" in message_lower
                or "authentication failed" in message_lower
                or "check pass; user unknown" in message_lower
            ):
                severity = Severity.WARN
            elif "alert" in message_lower and "abnormally" in message_lower:
                severity = Severity.ERROR
            elif "session opened" in message_lower or "session closed" in message_lower:
                severity = Severity.INFO

        if severity is Severity.UNKNOWN and record.format == "proxy_server_csv_row":
            # proxy_server_csv_row (parsers.py, US-96): `status_code` is a
            # real, mechanically-extractable 3-digit HTTP status code, not
            # free text -- mapped using the standard, widely-documented
            # HTTP status-code convention (RFC 7231 semantics; the same
            # one virtually every web server's own access-log tooling
            # uses): 2xx/3xx (success/redirect) -> INFO, 4xx (client
            # error) -> WARN, 5xx (server error) -> ERROR. Any other/
            # unexpected leading digit is left honestly UNKNOWN rather
            # than guessed at, same "safely inferable from the format
            # alone" reasoning as pfsense_filterlog's own action-based
            # mapping just above.
            status_code = header.get("status_code") or ""
            if status_code[:1] == "5":
                severity = Severity.ERROR
            elif status_code[:1] == "4":
                severity = Severity.WARN
            elif status_code[:1] in ("1", "2", "3"):
                severity = Severity.INFO

        if severity is Severity.UNKNOWN and record.format == "network_security_csv_row":
            # network_security_csv_row (parsers.py, US-98): `action` is a
            # real, mechanically-extractable enum (ALLOW/DENY in this
            # sample), not free text -- mapped using the EXACT same
            # reasoning and outcome as this file's own pfsense_filterlog
            # block above (block/reject -> WARN, pass -> INFO): a
            # firewall/appliance actively denying traffic is worth a
            # human's attention, routine allowed traffic is not. Any
            # other/unexpected action value is left honestly UNKNOWN
            # rather than guessed at.
            action = (header.get("action") or "").strip().upper()
            if action in ("DENY", "BLOCK", "REJECT", "DROP"):
                severity = Severity.WARN
            elif action in ("ALLOW", "PASS", "ACCEPT"):
                severity = Severity.INFO

        if severity is Severity.UNKNOWN and record.format == "network_appliance_event_csv_row":
            # network_appliance_event_csv_row (parsers.py, US-105):
            # `event_type` is a real, closed 3-value enum already in the
            # data (IDS Alert/Firewall Log/Access Denied), not guessed.
            # IDS Alert and Access Denied both represent the appliance
            # actively flagging or stopping something -- same "worth a
            # human's attention" reasoning as network_security_csv_row's
            # own DENY/BLOCK mapping just above -- so WARN. A plain
            # "Firewall Log" entry is this dataset's routine category (it
            # never itself distinguishes allow vs. deny -- see this
            # format's own comment in parsers.py), so INFO, the same
            # routine-case treatment as ALLOW/PASS above.
            event_type = (header.get("event_type") or "").strip()
            if event_type in ("IDS Alert", "Access Denied"):
                severity = Severity.WARN
            elif event_type == "Firewall Log":
                severity = Severity.INFO

        if severity is Severity.UNKNOWN and record.format == "network_traffic_anomaly_csv_row":
            # network_traffic_anomaly_csv_row (parsers.py, US-106):
            # `security_event` is a real, closed 2-value enum already in
            # the data (Normal/Anomaly) -- this dataset's own explicit
            # anomaly classification, not inferred from anything else.
            # Anomaly -> WARN (same "flagged traffic is worth a human's
            # attention" reasoning as network_appliance_event_csv_row/
            # network_security_csv_row above), Normal -> INFO.
            security_event = (header.get("security_event") or "").strip()
            if security_event == "Anomaly":
                severity = Severity.WARN
            elif security_event == "Normal":
                severity = Severity.INFO

        if severity is Severity.UNKNOWN and record.format == "os_event_csv_row":
            # os_event_csv_row (parsers.py, US-97): `event` is a real,
            # literal word already in the data (Error/Login/Logout/File
            # Access in this sample) -- not guessed. "error" anywhere in
            # it (case-insensitive, so a future "System Error"/"Disk
            # Error" style value still counts) -> ERROR; everything else
            # is the routine, expected case, so INFO.
            event_lower = (header.get("event") or "").lower()
            if "error" in event_lower:
                severity = Severity.ERROR
            else:
                severity = Severity.INFO

        if severity is Severity.UNKNOWN and record.format == "syslog_csv_row":
            # syslog_csv_row (parsers.py, US-99): `severity_word` is one of
            # the 8 real, standard RFC 5424 syslog severity level names,
            # already present verbatim in the data -- not guessed. Mapped
            # using that RFC's own well-documented meaning: Emergency/
            # Alert/Critical (the 3 most severe "system unusable"/"take
            # action immediately"/"critical condition" levels) -> FATAL;
            # Error -> ERROR; Warning -> WARN; Notice/Informational (both
            # routine, non-error conditions) -> INFO; Debug -> DEBUG. Any
            # other/unexpected value is left honestly UNKNOWN rather than
            # guessed at, same discipline as every other closed-enum
            # severity mapping in this file.
            severity_word = (header.get("severity_word") or "").strip().lower()
            if severity_word in ("emergency", "alert", "critical"):
                severity = Severity.FATAL
            elif severity_word == "error":
                severity = Severity.ERROR
            elif severity_word == "warning":
                severity = Severity.WARN
            elif severity_word in ("notice", "informational"):
                severity = Severity.INFO
            elif severity_word == "debug":
                severity = Severity.DEBUG

        tags: List[str] = []
        if _is_own_log_source(event.file_path or ""):
            # US-81: unconditional on record.format -- LogScan's own log
            # is parsed by whichever real format its line shape happens
            # to match (typically a generic timestamped-line format), not
            # a dedicated one, so this can't be scoped to a specific
            # `record.format` the way most other tags here are. See
            # _is_own_log_source()'s own comment (top of this file) for
            # the full root cause/evidence.
            tags.append("own_log")
        if record.format == "unrecognized":
            tags.append("unrecognized")
        if record.format in ("macos_syslog_text", "macos_syslog_repeat_marker") and severity is Severity.UNKNOWN:
            # US-48 (2026-08-21, per Gal: real Mac.log upload, "Is there any
            # technical way to solve it?" re: 342,000+ UNKNOWN-severity
            # rows). See _vendored_parsers.py's own comment at these two
            # formats for the full research + real-evidence writeup.
            # This is NOT a parsing gap, it's a format that structurally
            # never recorded a severity field in the first place,
            # confirmed against both Apple's own `log(1)` docs and Gal's
            # direct confirmation he no longer has source access to
            # re-export a structured (severity-carrying) version. Tagged so
            # search_service.py can hide these from the default Log
            # Explorer view (same _HIDDEN_BY_DEFAULT_TAGS mechanism as
            # blank_line, US-46) without ever pretending a real severity
            # exists -- still fully visible via the tag filter.
            #
            # US-94 (2026-09-06) added this file's own condition:
            # `and severity is Severity.UNKNOWN` -- previously
            # unconditional on `record.format` alone. Now that
            # macos_syslog_text can get a real, keyword-inferred severity
            # (see this file's own severity block above), a record that
            # WAS successfully classified (e.g. a real "authentication
            # failure" line, now WARN) must not still be tagged/hidden as
            # if it had no severity at all -- only a record that's STILL
            # genuinely UNKNOWN after that inference (no known keyword
            # matched) gets this tag, same honest-hiding intent as before,
            # just scoped correctly now that this format isn't
            # unconditionally severity-less anymore.
            tags.append("no_native_severity")
        if record.format == "zeek_modbus_meta_line":
            # zeek_modbus_meta_line (parsers.py, US-27/US-68): matches
            # every Zeek log type's own 9 `#`-prefixed structural header/
            # footer lines (`#separator`/`#set_separator`/`#empty_field`/
            # `#unset_field`/`#path`/`#open`/`#fields`/`#types`/`#close`),
            # regardless of which real log type they belong to -- pure
            # file-format metadata, never a real log event, so there was
            # never a genuine severity to assign here in the first place
            # (confirmed real, per US-68: Gal's own real small Zeek bundle
            # ingested through the actual pipeline shows exactly 9 of
            # these per file, always UNKNOWN, for every one of conn.log/
            # dhcp.log/dns.log/files.log/http.log/packet_filter.log/
            # ssl.log/weird.log alike). Tagged so search_service.py can
            # hide these from the default Log Explorer view, same
            # _HIDDEN_BY_DEFAULT_TAGS mechanism US-48 already built for
            # macOS syslog's severity-less export -- still fully visible
            # via the Tag filter, just no longer dominating every Zeek
            # source's default "unknown" view with pure structural noise.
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
        if getattr(event, "truncated", False):
            # 2026-09-04 (see watcher.py's MAX_RAW_LINE_CHARS for the full
            # incident writeup -- a real 44.5MB single "line" froze the UI).
            # `getattr(..., False)` rather than `event.truncated` directly:
            # RawLineEvent's own default already covers every real caller,
            # but this stays defensive against any test double/stand-in
            # event object elsewhere in this project's test suite that
            # doesn't define the attribute at all, the same defensive style
            # already used for event.raw_text/event.file_path just above and
            # below. Deliberately NOT added to search_service.py's
            # _HIDDEN_BY_DEFAULT_TAGS -- unlike blank_line/no_native_
            # severity (content that's legitimately uninteresting by
            # default), a truncated line is exactly the kind of anomaly Gal
            # would want to notice, not one more reason to hide it.
            tags.append("line_truncated")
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
