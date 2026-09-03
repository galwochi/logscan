"""JSON "log bundle" ingestion support (US-35, opened and delivered
2026-08-19).

Gal uploaded a real file, `complex_network_logs.json`, structurally
different from every format this project had supported until now: a
single JSON document whose top-level keys are vendor names (`fortinet`,
`palo_alto`, `cisco_asa`, `cisco_ios`, `pfsense`), each mapping to a JSON
array of raw log-line strings, e.g.:

    {
      "fortinet": ["date=2026-06-08 time=14:32:10 ...", ...],
      "cisco_asa": ["%ASA-6-302013: Built inbound TCP connection ...", ...],
      ...
    }

Every individual line, once extracted from its JSON string value,
already matches a fully-supported LogScan format (`fortinet_kv_log`,
`palo_alto_csv_log`, `cisco_asa_syslog`, `cisco_ios_syslog`, and
pfSense's three sub-formats -- all confirmed by hand against this exact
uploaded file's content). The gap was never a missing `LOG_FORMATS`
regex: every existing pattern (and the ingestion pipeline generally)
works line-by-line on a file's own raw text lines, and this file's
actual physical lines are JSON syntax (`{`, `    "fortinet": [`, a
quoted-and-escaped log line, `],`, ...) -- not bare log lines -- so no
pattern could ever match, regardless of the real log content sitting
inside the quoted strings. Screenshot evidence: every row from this file
showed Severity "N/A" with Message starting `{`.

Asked directly (build JSON-bundle support as a new capability, vs. just
use the already-working flat `.txt` version of the same content) --
Gal's answer: build it.

Design, deliberately mirroring `archive_ingest.py`'s already-proven
shape (a container holding several real log "files", one Source per
member, real dedup-id/source rewrite so re-ingesting doesn't double
records) rather than inventing a new pattern:

- Detection is a real shape check, not just the `.json` extension --
  the parsed top-level JSON value must be a non-empty object whose
  EVERY value is a non-empty list of strings. Any other `.json` shape
  (a single structured record, a flat list, numbers/objects mixed into
  an array, etc.) is deliberately NOT force-matched -- `try_ingest_json_
  bundle()` returns None and `ingest_file()` falls through to its
  ordinary single-file text ingestion exactly as before this module
  existed, so no other `.json` file's behavior changes. Same "don't
  guess, don't force a match" discipline every `LOG_FORMATS` pattern in
  this project already follows.
- Each top-level key becomes its own Source (`<file>::<key>`, e.g.
  `complex_network_logs.json::fortinet`) -- Gal's existing "one Source
  per member" decision from US-26, extended to this container shape
  too, rather than merging every vendor's lines into one blob.
- Each key's array of strings is joined with real newlines into one
  synthetic text file, written to a real temp file, and run through the
  exact same, untouched `ingest_file()` pipeline every other source
  uses -- zero changes needed to FileWatcher/ParserLayer/Normalizer, and
  every existing `LOG_FORMATS` pattern (fortinet_kv_log,
  palo_alto_csv_log, cisco_asa_syslog, cisco_ios_syslog, pfsense_*)
  applies automatically with no format-specific code here at all.
- Same dedup-id/source rewrite correctness fix `archive_ingest.py`
  already proved necessary for its own temp-extraction paths: a
  freshly-written temp file gets a brand new random path every
  re-ingest, which would silently defeat `normalizer.py`'s
  `file_path:byte_offset:line_number`-keyed dedup id for every re-import
  of the same bundle. Every member's records have their `id`/`source`
  rewritten here to a stable identity derived from the JSON file's own
  real path plus the member's real key name, exactly mirroring
  `archive_ingest.py`'s `_stable_member_id()`/`_rewrite_records_for_
  member()`.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from typing import Callable, List, Optional

from logscan_desktop_app._vendored_ingestion.normalizer import NormalizedLogRecord


def is_json_bundle_path(path: str) -> bool:
    """Cheap extension-only pre-check, mirroring archive_ingest.py's
    is_archive_path(). The real shape check (a non-empty JSON object
    whose every value is a non-empty list of strings) needs the file's
    actual content and happens in try_ingest_json_bundle(), which
    returns None -- not an error -- when a real .json file doesn't have
    this exact shape, so ordinary .json files are never affected."""
    return os.path.basename(path).lower().endswith(".json")


def _bundle_members(data) -> Optional[List]:
    """Returns a list of (key, [lines]) pairs if `data` is a JSON object
    whose every value is a non-empty list of strings -- the real shape
    of Gal's uploaded complex_network_logs.json (vendor name -> list of
    raw log lines). Returns None for anything else, so the caller can
    fall through to ordinary single-file ingestion instead of forcing a
    match on JSON documents that don't look like this (a single
    structured record, a flat array, mixed/non-string array items,
    etc.)."""
    if not isinstance(data, dict) or not data:
        return None
    members: List = []
    for key, value in data.items():
        if not isinstance(value, list) or not value:
            return None
        if not all(isinstance(item, str) for item in value):
            return None
        members.append((key, value))
    return members


def _stable_member_id(bundle_path: str, member_name: str, byte_offset: int, line_number: int) -> str:
    """Same hash scheme as normalizer.py's own dedup id and
    archive_ingest.py's _stable_member_id(), keyed on the JSON bundle's
    real path + the member's real key name instead of the ephemeral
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
    """2026-08-31 fix -- same root cause and fix as
    archive_ingest.py's own `_rewrite_reference_file_sources_for_member()`
    (see that function's docstring for the full real-evidence writeup):
    the streaming path's `reference_file_sources` list is populated from
    `first_source`, a plain string captured BEFORE `member_on_chunk()`'s
    per-chunk `_rewrite_records_for_member()` call ever runs, so it was
    never corrected to the stable `<bundle_path>::<member_name>` identity
    the way `records`' own `.source` field is -- causing
    SearchService.retag_source_as_reference_file() to match 0 rows for a
    JSON-bundle member that's entirely non-log content. Mirrors that same
    fix here: at most 0 or 1 entry per member, every one rewritten to the
    real stable identity."""
    if not reference_file_sources:
        return []
    stable_source = f"{bundle_path}::{member_name}"
    return [stable_source for _ in reference_file_sources]


def try_ingest_json_bundle(
    path: str,
    on_progress: Optional[Callable[[str, int], None]] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
    on_chunk: Optional[Callable[[List[NormalizedLogRecord]], None]] = None,
    chunk_size: int = 20_000,
):
    """Returns a real IngestResult if `path` is a JSON log bundle, or
    None if it isn't (wrong extension, unparseable JSON, or the wrong
    shape) -- so ingest_file() can fall straight through to its ordinary
    single-file text ingestion for every other kind of content, exactly
    the "don't force a match" discipline every LOG_FORMATS pattern in
    this project already follows. Never raises for a real, openable
    non-bundle .json file -- only genuinely unreadable paths propagate
    an OSError (same as ingest_file()'s own contract for a missing
    file), and even that isn't expected to happen here since
    is_json_bundle_path()/ingest_file() only reach this after a real
    path has already been offered for ingestion.

    US-40 (2026-08-19): `on_chunk`/`chunk_size`, if given, thread straight
    through to each member's own ingest_file() call, with each chunk
    rewritten (id/source corrected to the stable bundle-relative identity)
    before being handed to the caller -- same design as
    archive_ingest.ingest_archive()'s own US-40 update, see that
    function's docstring for the full reasoning."""
    # Imported here, not at module top, to avoid a circular import --
    # ingest_pipeline.ingest_file() itself dispatches into this module
    # for .json paths, same pattern archive_ingest.py already uses.
    from logscan_desktop_app.ingest_pipeline import IngestResult, ingest_file

    if not is_json_bundle_path(path):
        return None

    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        # Not readable as UTF-8 JSON at all -- not this module's
        # business either way; let ingest_file()'s ordinary path handle
        # (and honestly report) whatever this file actually is.
        return None

    members = _bundle_members(data)
    if members is None:
        return None

    all_records: List[NormalizedLogRecord] = []
    all_warnings: List[str] = []
    total_count = 0
    severity_counts: dict = {}
    reference_file_sources: List[str] = []
    tmp_dir = tempfile.mkdtemp(prefix="logscan_json_bundle_")
    try:
        for member_name, lines in members:
            if should_cancel is not None and should_cancel():
                return IngestResult(
                    file_path=path,
                    warnings=all_warnings,
                    cancelled=True,
                    total_count=total_count,
                    reference_file_sources=reference_file_sources,
                    _severity_counts=severity_counts,
                )

            # Real newline-joined text, one line per array item -- exactly
            # what each string would have looked like as its own line in
            # a flat .txt export of this same vendor's log content.
            text = "\n".join(lines) + "\n"
            fd, tmp_path = tempfile.mkstemp(suffix=".txt", dir=tmp_dir)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(text)

                member_on_chunk = None
                if on_chunk is not None:

                    def member_on_chunk(chunk, _member_name=member_name):
                        _rewrite_records_for_member(chunk, path, _member_name)
                        on_chunk(chunk)

                member_result = ingest_file(
                    tmp_path,
                    on_progress=on_progress,
                    should_cancel=should_cancel,
                    on_chunk=member_on_chunk,
                    chunk_size=chunk_size,
                )
            finally:
                try:
                    os.remove(tmp_path)
                except OSError:  # pragma: no cover -- best-effort cleanup
                    pass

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
