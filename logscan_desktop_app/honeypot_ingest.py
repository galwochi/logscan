"""Honeypot NDJSON log ingestion support (US-82, opened and delivered
2026-09-03).

Gal uploaded a real file, `honeypot.json` (447MB, 994,692 lines), plus a
Log Explorer screenshot showing every one of its rows landing as UNKNOWN
severity, an inferred (fallback) timestamp, and the raw, unparsed JSON
object dumped straight into the Message column -- then asked directly:
"Please add US to add support in parsing of honeypot logs lines."

--- What this file actually is ---

Confirmed directly against the complete real file before writing any code
(same "verified against the complete file, never a guess" bar as every
format in this project): it is a MongoDB extended-JSON NDJSON export --
ONE JSON object per physical line, not one big JSON document -- from an
hpfeeds-based honeypot network (Honeynet-Project-style Glastopf/Amun/
Dionaea/Snort sensors feeding one shared collection). Every single one of
the 994,692 real lines shares the exact same top-level key set:

    {
      "_id": {"$oid": "<24-hex>"},
      "ident": "<uuid>",
      "timestamp": {"$date": "<ISO8601, e.g. 2014-09-27T05:04:46.363+0000>"},
      "normalized": true,
      "payload": "<a JSON-encoded string for 5 of 6 channels, or a raw hex
                   string for the 6th -- see below>",
      "channel": "<one of exactly 6 real values>"
    }

Confirmed mechanically clean across the complete file: 0 bad top-level JSON
lines, 0 malformed timestamps, 0 malformed `_id.$oid` values, 0 bad
embedded-JSON `payload` strings (excluding the one binary channel), exactly
1 distinct top-level key-set across all 994,692 lines.

This is a THIRD JSON container shape this project has now met (after
US-35's "vendor name -> array of raw log-line strings" and this same
module's sibling `json_bundle_ingest.py`'s design) -- same root cause class
as that one and as `csv_bundle_ingest.py`'s: every existing `LOG_FORMATS`
pattern works line-by-line on a file's own raw text lines, and this file's
actual physical lines are JSON syntax, not bare log lines, so no pattern
could ever match regardless of the real event content sitting inside each
JSON object. `json_bundle_ingest.py`'s own `try_ingest_json_bundle()`
already tries `json.load()` on the whole file first and correctly returns
None for this file (a `json.JSONDecodeError` on line 2 -- "Extra data" --
since NDJSON is not one parseable top-level document), so it falls through
here exactly as designed.

--- The 6 real channels, and why each needs its own handling ---

Every channel's `payload` has its own fixed, distinct field shape (verified
field-by-field, presence/nullability included, against the complete real
file -- see claude/us-82-honeypot-log-format-notes.md for the full
breakdown table):

  - `glastopf.events` (7,199 records) -- a low-interaction WEB honeypot.
    `pattern`/`request_url`/`request_raw`/`source`(`[ip, port]`); `filename`
    always null in this real data. `pattern` is Glastopf's own vulnerability-
    profile classifier -- `unknown` (5,782, no profile matched) is by far
    the majority; a handful of real recognized attack-tool signatures
    (`lfi`/`rfi`/`sqli`/`phpmyadmin`/`tomcat_manager`) and Glastopf's own
    benign decoy-asset probes (`head`/`login`/`robots`/`style_css`/
    `comments`/`file_server`) make up the rest.
  - `amun.events` (371,317 records) -- a malware/exploit honeypot. Two real
    payload shapes sharing `attackerIP`/`attackerPort`/`victimIP`/
    `victimPort`/`connectionType`: a bare `initial` connection (366,765 --
    `connectionType` and the 4 endpoint fields only), or a real `exploit`
    (4,552 -- adds `vulnName`/`shellcodeName`/`downloadMethod`, plus an
    always-null `attackerID` in this real data).
  - `snort.alerts` (40,446 records) -- IDS alerts, JSON-shaped rather than
    Snort's own native text formats this project already supports
    (`snort_fast_alert`/`snort_alert_full_header`) -- reuses those formats'
    own already-established, standard Priority->severity convention (see
    normalizer.py) for consistency, not a re-derivation. `source_port`/
    `destination_port` are present only for TCP/UDP alerts (30,963 of
    40,446) -- absent entirely (not null) for ICMP, same "no port concept"
    situation `snort_fast_alert`'s own `endpoints` field handles.
  - `dionaea.connections` (575,180 records) -- a malware-capture honeypot's
    connection log. `connection_type` is a real 4-value enum: `reject`
    (437,210), `connect` (114,355), `accept` (23,513), `listen` (102) --
    confirmed directly that `listen` alone always carries an empty
    `remote_host`/`remote_port: 0` (Dionaea's own bind/startup activity,
    not attacker traffic), while the other 3 always carry a real remote
    endpoint (genuine observed network contact with an outside host).
  - `dionaea.capture` (543 records) -- malware BINARY capture metadata
    (`md5`/`sha512`/`url`/`saddr`/`sport`/`daddr`/`dport`) -- every record
    here means a real malware sample was actually captured.
  - `mwbinary.dionaea.sensorunique` (only 7 records) -- the captured malware
    binary ITSELF, as a raw hex-encoded string in `payload` (NOT JSON --
    the one channel whose payload isn't a JSON-encoded object). Hex length
    up to 114,688 chars (~57KB) -- deliberately NOT dumped whole into the
    Message column, matching this project's own established "don't parse
    raw binary content as text" precedent (US-29's binary-file detection,
    US-78's Zeus DGA skip-and-message decision) -- summarized instead (real
    byte count + a short hex preview), never fabricating fields that aren't
    actually present in this channel's payload.

--- Design ---

Deliberately mirroring `json_bundle_ingest.py`'s/`csv_bundle_ingest.py`'s
already-proven shape (itself mirroring `archive_ingest.py`'s) rather than
inventing a new pattern, with one real difference: those two modules
convert their bundled content into synthetic text that ALREADY matches
some other, pre-existing LOG_FORMATS pattern (a real vendor's own log-line
syntax, unchanged) -- this file's content has no pre-existing line syntax
to reuse (its physical lines are JSON, and 5 of 6 channels' *embedded*
payloads are JSON too, not some vendor's own text format), so this module
also SYNTHESIZES its own fixed, deterministic single-line-per-record text
format (one new key=value-style LOG_FORMATS pattern per real channel, see
`_vendored_parsers.py`'s "US-82" comment block) rather than passing
through some existing vendor syntax.

  - Detection is a real shape check, not just the `.json` extension --
    exactly the same "don't force a match" discipline every LOG_FORMATS
    pattern and every earlier bundle-ingest module in this project already
    follows. Since `try_ingest_json_bundle()` (dispatched first,
    US-35/US-38's own established call order) already claims and correctly
    rejects a real single-JSON-document `.json` file, this module only
    ever reaches a `.json` file that ISN'T a bundle -- then requires the
    first `_SNIFF_LINES` (20) non-blank physical lines to EACH parse as a
    real honeypot record (a JSON object with a `timestamp.$date` string and
    a `channel` string, at minimum) before treating the whole file as one.
    Any other NDJSON-shaped `.json` file (a different schema entirely)
    fails this check and falls straight through to ordinary single-file
    text ingestion, completely unaffected.
  - Each real `channel` value becomes its own Source
    (`<file>::<channel>`, e.g. `honeypot.json::glastopf.events`), same
    "one Source per member" convention as every earlier container-format
    fix in this project (US-26/US-35/US-38).
  - One synthetic text line is built per record (see the 6
    `_format_*()` functions below), streamed straight to a per-channel
    temp file as the original file is scanned ONCE top to bottom --
    deliberately NOT materializing all 994,692 records into memory at once
    (this file is 447MB; the existing two bundle-ingest modules can afford
    to hold their much smaller real files' content in memory, this one
    can't). Each per-channel temp file is then run through the exact same,
    untouched `ingest_file()` pipeline every other Source uses -- zero
    changes needed to FileWatcher/ParserLayer/Normalizer beyond the new
    LOG_FORMATS patterns/severity rules themselves, same "reuse the
    existing pipeline, don't build a parallel one" discipline as US-35/
    US-38.
  - Same dedup-id/Source rewrite correctness fix `archive_ingest.py`/
    `json_bundle_ingest.py`/`csv_bundle_ingest.py` already prove necessary
    for a temp-extraction path: every record's `id`/`source` is rewritten
    here to a stable identity derived from the honeypot file's own real
    path plus the real channel name -- never the ephemeral temp path.
  - Never drops a line, never crashes on a malformed one (same "captured as
    raw/unstructured, not dropped, not a crash" principle as
    parser_layer.py's own docstring): a physical line that doesn't even
    parse as a real honeypot record at all is passed through UNCHANGED into
    a dedicated `honeypot.json::_unparsed` member (falls through to the
    ordinary "unrecognized" LOG_FORMATS bucket, same honest UNKNOWN-severity
    fallback as any other unrecognized text); a line whose `channel` isn't
    one of the 6 known real values, or whose `payload` doesn't parse the
    way every real line in Gal's own complete file does (both purely
    defensive -- 0 such cases exist in the real evidence), is likewise
    passed through unchanged into its own real-channel-named member rather
    than forcing a synthetic format match it can't actually satisfy.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from typing import Callable, Dict, List, Optional, TextIO, Tuple

from logscan_desktop_app._vendored_ingestion.normalizer import NormalizedLogRecord

# Real, confirmed channel values from Gal's complete uploaded file (994,692
# lines, exactly these 6 distinct values, 0 others) -- see this module's
# own docstring and claude/us-82-honeypot-log-format-notes.md for the full
# per-channel field breakdown.
_KNOWN_CHANNELS = (
    "glastopf.events",
    "amun.events",
    "snort.alerts",
    "dionaea.connections",
    "dionaea.capture",
    "mwbinary.dionaea.sensorunique",
)

# How many leading non-blank lines the shape check reads before deciding
# this is (or isn't) a real honeypot NDJSON file -- same "sample the first
# N lines" discipline as _vendored_parsers.py's own sniff_actual_type().
_SNIFF_LINES = 20

# Progress/cancellation cadence during the initial single-pass scan that
# splits the file by channel -- same constant this project already uses
# for its other large-file streaming loops (ingest_pipeline.py).
_SCAN_PROGRESS_EVERY = 50_000

_UNPARSED_MEMBER = "_unparsed"


def is_honeypot_ndjson_path(path: str) -> bool:
    """Cheap extension-only pre-check, same convention as
    is_json_bundle_path()/is_csv_bundle_path(). The real shape check needs
    the file's actual content and happens in try_ingest_honeypot_ndjson(),
    which returns None -- not an error -- for any .json file that doesn't
    have this exact NDJSON-of-honeypot-records shape."""
    return os.path.basename(path).lower().endswith(".json")


def _parse_honeypot_line(text: str) -> Optional[Tuple[str, str, object]]:
    """Returns (channel, timestamp_iso_text, payload) if `text` (already
    stripped, non-empty) has the real honeypot NDJSON record shape -- a
    JSON object with at least a `timestamp: {"$date": "<iso text>"}` and a
    non-empty `channel` string, both confirmed present on all 994,692 real
    lines -- else None. `payload` is whatever JSON value the `payload` key
    held (a string for every real channel; absent entirely also tolerated,
    coming back as None rather than raising)."""
    try:
        obj = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(obj, dict):
        return None
    ts = obj.get("timestamp")
    if not isinstance(ts, dict):
        return None
    ts_text = ts.get("$date")
    if not isinstance(ts_text, str) or not ts_text:
        return None
    channel = obj.get("channel")
    if not isinstance(channel, str) or not channel:
        return None
    return channel, ts_text, obj.get("payload")


def _looks_like_honeypot_ndjson(path: str) -> bool:
    """Real shape check (not just the .json extension): the first
    _SNIFF_LINES non-blank lines must ALL parse as real honeypot records --
    same "don't force a match" discipline as json_bundle_ingest.py's
    _bundle_members()/csv_bundle_ingest.py's _bundle_rows(). An ordinary
    .json file (a single document already claimed by try_ingest_json_
    bundle(), or an unrelated NDJSON export) fails this check and falls
    through to ordinary single-file ingestion, completely unaffected."""
    checked = 0
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                text = line.strip()
                if not text:
                    continue
                if _parse_honeypot_line(text) is None:
                    return False
                checked += 1
                if checked >= _SNIFF_LINES:
                    break
    except (OSError, UnicodeDecodeError):
        return False
    return checked > 0


def _q(value) -> str:
    """Quoted-field text for the synthetic line this module builds: any
    embedded quote/newline is sanitized (this is LogScan's own DERIVED
    serialization, not the original evidentiary bytes -- the real, complete
    `payload` JSON text every record came from is never discarded, only
    reformatted into a readable Message the same way every other structured
    format in this codebase already does -- see zeek_conn_data_row's own
    "rebuild a clean, readable message from the real captured fields"
    comment in normalizer.py) so the fixed one-line-per-record shape every
    new LOG_FORMATS pattern below relies on can never accidentally break."""
    if value is None:
        value = ""
    return str(value).replace('"', "'").replace("\r", " ").replace("\n", " ")


def _d(value) -> str:
    """Dash-placeholder text for an unquoted token field -- same "-"
    convention this project's own Zeek TSV formats already use for a
    genuinely absent value (see _vendored_parsers.py's zeek_* patterns)."""
    if value is None or value == "":
        return "-"
    return str(value)


def _format_glastopf(ts_text: str, payload) -> str:
    p = json.loads(payload)
    source = p.get("source") or []
    src_ip = _d(source[0] if len(source) > 0 else None)
    src_port = _d(source[1] if len(source) > 1 else None)
    request_raw = p.get("request_raw") or ""
    request_line = request_raw.split("\r\n", 1)[0].split("\n", 1)[0]
    return (
        f"{ts_text} channel=glastopf.events pattern={_d(p.get('pattern'))} "
        f"src={src_ip} src_port={src_port} "
        f'request_url="{_q(p.get("request_url"))}" request_line="{_q(request_line)}"'
    )


def _format_amun(ts_text: str, payload) -> str:
    p = json.loads(payload)
    return (
        f"{ts_text} channel=amun.events conn_type={_d(p.get('connectionType'))} "
        f"attacker={_d(p.get('attackerIP'))}:{_d(p.get('attackerPort'))} "
        f"victim={_d(p.get('victimIP'))}:{_d(p.get('victimPort'))} "
        f'vuln="{_q(p.get("vulnName"))}" shellcode="{_q(p.get("shellcodeName"))}" '
        f'download="{_q(p.get("downloadMethod"))}"'
    )


def _format_snort(ts_text: str, payload) -> str:
    p = json.loads(payload)
    return (
        f"{ts_text} channel=snort.alerts priority={_d(p.get('priority'))} "
        f"proto={_d(p.get('proto'))} "
        f"src={_d(p.get('source_ip'))}:{_d(p.get('source_port'))} "
        f"dst={_d(p.get('destination_ip'))}:{_d(p.get('destination_port'))} "
        f'classification="{_q(p.get("classification"))}" signature="{_q(p.get("signature"))}" '
        f"sid={_d(p.get('header'))}"
    )


def _format_dionaea_connection(ts_text: str, payload) -> str:
    p = json.loads(payload)
    return (
        f"{ts_text} channel=dionaea.connections conn_type={_d(p.get('connection_type'))} "
        f"protocol={_d(p.get('connection_protocol'))} transport={_d(p.get('connection_transport'))} "
        f"local={_d(p.get('local_host'))}:{_d(p.get('local_port'))} "
        f"remote={_d(p.get('remote_host'))}:{_d(p.get('remote_port'))} "
        f'remote_hostname="{_q(p.get("remote_hostname"))}"'
    )


def _format_dionaea_capture(ts_text: str, payload) -> str:
    p = json.loads(payload)
    return (
        f"{ts_text} channel=dionaea.capture "
        f"src={_d(p.get('saddr'))}:{_d(p.get('sport'))} dst={_d(p.get('daddr'))}:{_d(p.get('dport'))} "
        f'md5={_d(p.get("md5"))} sha512={_d(p.get("sha512"))} url="{_q(p.get("url"))}"'
    )


def _format_mwbinary(ts_text: str, payload) -> str:
    # mwbinary.dionaea.sensorunique's `payload` is the raw hex-encoded
    # malware binary itself, NOT a JSON-encoded object -- the one channel
    # where that's true (see module docstring). Deliberately never dumped
    # whole into the synthetic line: real hex length runs up to 114,688
    # chars (~57KB) in Gal's own file, matching this project's established
    # "don't parse raw binary content as text" precedent (US-29, US-78).
    hex_text = payload.strip() if isinstance(payload, str) else ""
    byte_len = len(hex_text) // 2
    preview = hex_text[:40] if hex_text else "-"
    return f"{ts_text} channel=mwbinary.dionaea.sensorunique bytes={byte_len} preview={preview}"


_CHANNEL_FORMATTERS: Dict[str, Callable[[str, object], str]] = {
    "glastopf.events": _format_glastopf,
    "amun.events": _format_amun,
    "snort.alerts": _format_snort,
    "dionaea.connections": _format_dionaea_connection,
    "dionaea.capture": _format_dionaea_capture,
    "mwbinary.dionaea.sensorunique": _format_mwbinary,
}


def _stable_member_id(bundle_path: str, member_name: str, byte_offset: int, line_number: int) -> str:
    """Same hash scheme as archive_ingest.py's/json_bundle_ingest.py's/
    csv_bundle_ingest.py's own _stable_member_id(), keyed on the honeypot
    file's real path + the real channel name instead of the ephemeral
    temp-extraction path used to run it through ingest_file()."""
    stable_source = f"{bundle_path}::{member_name}"
    return hashlib.sha256(f"{stable_source}:{byte_offset}:{line_number}".encode("utf-8")).hexdigest()


def _rewrite_records_for_member(records: List[NormalizedLogRecord], bundle_path: str, member_name: str) -> None:
    stable_source = f"{bundle_path}::{member_name}"
    for record in records:
        record.id = _stable_member_id(bundle_path, member_name, record.file_offset, record.line_number)
        record.source = stable_source


def _rewrite_reference_file_sources_for_member(
    reference_file_sources: List[str], bundle_path: str, member_name: str
) -> List[str]:
    """Same fix as archive_ingest.py's/json_bundle_ingest.py's/
    csv_bundle_ingest.py's own _rewrite_reference_file_sources_for_member()
    -- see archive_ingest.py's docstring for the full real-evidence
    writeup."""
    if not reference_file_sources:
        return []
    stable_source = f"{bundle_path}::{member_name}"
    return [stable_source for _ in reference_file_sources]


def try_ingest_honeypot_ndjson(
    path: str,
    on_progress: Optional[Callable[[str, int], None]] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
    on_chunk: Optional[Callable[[List[NormalizedLogRecord]], None]] = None,
    chunk_size: int = 20_000,
):
    """Returns a real IngestResult if `path` is a honeypot NDJSON export, or
    None if it isn't (wrong extension, or the wrong shape) -- so
    ingest_file() can fall straight through to its ordinary single-file
    text ingestion for every other kind of .json content, exactly the
    "don't force a match" discipline every LOG_FORMATS pattern and every
    earlier bundle-ingest module in this project already follows.

    `on_chunk`/`chunk_size`, if given, thread straight through to each
    channel member's own ingest_file() call, with each chunk rewritten
    (id/source corrected to the stable bundle-relative identity) before
    being handed to the caller -- same design as archive_ingest.py's/
    json_bundle_ingest.py's/csv_bundle_ingest.py's own US-40 update."""
    # Imported here, not at module top, to avoid a circular import --
    # ingest_file() itself dispatches into this module for .json paths.
    from logscan_desktop_app.ingest_pipeline import IngestResult, ingest_file

    if not is_honeypot_ndjson_path(path):
        return None
    if not _looks_like_honeypot_ndjson(path):
        return None

    tmp_dir = tempfile.mkdtemp(prefix="logscan_honeypot_ndjson_")
    member_order: List[str] = []
    member_paths: Dict[str, str] = {}
    member_handles: Dict[str, TextIO] = {}

    def _handle_for(member_name: str) -> TextIO:
        handle = member_handles.get(member_name)
        if handle is None:
            member_order.append(member_name)
            fd, member_tmp_path = tempfile.mkstemp(suffix=".txt", dir=tmp_dir)
            member_paths[member_name] = member_tmp_path
            handle = os.fdopen(fd, "w", encoding="utf-8")
            member_handles[member_name] = handle
        return handle

    try:
        lines_seen = 0
        cancelled = False
        with open(path, "r", encoding="utf-8") as f:
            for raw_line in f:
                text = raw_line.strip()
                if not text:
                    continue
                lines_seen += 1
                if lines_seen % _SCAN_PROGRESS_EVERY == 0:
                    if on_progress is not None:
                        on_progress("reading", lines_seen)
                    if should_cancel is not None and should_cancel():
                        cancelled = True
                        break

                parsed = _parse_honeypot_line(text)
                if parsed is None:
                    # Doesn't even have the real honeypot record shape --
                    # never dropped, never crashes: captured verbatim as
                    # its own standalone "unrecognized" record once run
                    # through the ordinary pipeline below, same as any
                    # other malformed line in this codebase. Purely
                    # defensive -- 0 such lines in Gal's real 994,692-line
                    # file.
                    _handle_for(_UNPARSED_MEMBER).write(text + "\n")
                    continue

                channel, ts_text, payload = parsed
                formatter = _CHANNEL_FORMATTERS.get(channel)
                synthetic_line: Optional[str] = None
                if formatter is not None:
                    try:
                        synthetic_line = formatter(ts_text, payload)
                    except (json.JSONDecodeError, ValueError, TypeError, AttributeError, IndexError, KeyError):
                        synthetic_line = None
                if synthetic_line is None:
                    # Either a channel value outside the 6 real, evidenced
                    # ones, or a known channel whose embedded `payload`
                    # didn't parse the way every real line in Gal's
                    # complete file does -- both purely defensive (0 such
                    # cases in the real evidence). Never force a synthetic
                    # format match it can't actually satisfy: the original
                    # JSON line is kept, grouped under its own real channel
                    # Source, and falls through to the honest "unrecognized"
                    # bucket for that channel instead of being dropped.
                    _handle_for(channel).write(text + "\n")
                    continue

                _handle_for(channel).write(synthetic_line + "\n")
    finally:
        for handle in member_handles.values():
            handle.close()

    if cancelled:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return IngestResult(file_path=path, cancelled=True, total_count=0)

    all_records: List[NormalizedLogRecord] = []
    all_warnings: List[str] = []
    total_count = 0
    severity_counts: dict = {}
    reference_file_sources: List[str] = []
    try:
        for member_name in member_order:
            if should_cancel is not None and should_cancel():
                return IngestResult(
                    file_path=path,
                    warnings=all_warnings,
                    cancelled=True,
                    total_count=total_count,
                    reference_file_sources=reference_file_sources,
                    _severity_counts=severity_counts,
                )

            member_tmp_path = member_paths[member_name]
            member_on_chunk = None
            if on_chunk is not None:

                def member_on_chunk(chunk, _member_name=member_name):
                    _rewrite_records_for_member(chunk, path, _member_name)
                    on_chunk(chunk)

            member_result = ingest_file(
                member_tmp_path,
                on_progress=on_progress,
                should_cancel=should_cancel,
                on_chunk=member_on_chunk,
                chunk_size=chunk_size,
            )

            if member_result.cancelled:
                return IngestResult(
                    file_path=path,
                    warnings=all_warnings,
                    cancelled=True,
                    total_count=total_count + member_result.total_count,
                    reference_file_sources=reference_file_sources,
                    _severity_counts=severity_counts,
                )
            if member_result.error:
                all_warnings.append(f"{member_name}: {member_result.error}")
                continue

            if on_chunk is None:
                _rewrite_records_for_member(member_result.records, path, member_name)
                all_records.extend(member_result.records)
            else:
                reference_file_sources.extend(
                    _rewrite_reference_file_sources_for_member(
                        member_result.reference_file_sources, path, member_name
                    )
                )
            total_count += member_result.total_count
            for sev, n in member_result.severity_counts.items():
                severity_counts[sev] = severity_counts.get(sev, 0) + n
            all_warnings.extend(f"{member_name}: {w}" for w in member_result.warnings)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    return IngestResult(
        file_path=path,
        records=all_records,
        warnings=all_warnings,
        total_count=total_count,
        reference_file_sources=reference_file_sources,
        _severity_counts=severity_counts,
    )
