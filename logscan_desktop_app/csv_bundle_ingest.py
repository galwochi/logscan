"""CSV "log bundle" ingestion support (US-38, opened and delivered
2026-08-19).

Gal uploaded a real file, `complex_network_logs.csv`, and asked: "Please
fix the parsing for palo alto" -- with a Log Explorer screenshot showing
N/A severity rows from this file, message text starting with the raw CSV
content itself. This is the SAME underlying 5-vendor demo content
already supported via the flat `.txt` file (US-25/US-28 through US-31)
and the JSON bundle shape (US-35, `complex_network_logs.json`) -- just
wrapped in a THIRD container shape LogScan didn't know how to unwrap yet:
a two-column CSV, header `Vendor,Log Message`, one data row per log line:

    Vendor,Log Message
    Fortinet,"date=2026-06-08 time=14:32:10 devname=""FG100F"" ..."
    Palo Alto,"1,2026-06-08T14:35:02.100Z,012901000001,TRAFFIC,end,..."
    Cisco ASA,%ASA-6-302013: Built inbound TCP connection 987654 ...
    pfSense,"Jun  8 14:45:00 127.0.0.1 filterlog: 5,,0,pfsense,..."

Same root cause class as US-35's JSON bundle: every existing
`LOG_FORMATS` pattern works line-by-line on a file's own raw text lines,
and this file's actual physical lines are CSV syntax (a quoted/escaped
cell, not a bare log line) -- so no pattern could ever match the embedded
vendor content, regardless of it already being fully supported once
unwrapped. Confirmed directly: before this fix, `ingest_file()` on this
exact file produces exactly 17 raw-text records (one per physical line,
including the header row itself as its own bogus "record") -- matching
the screenshot's N/A-severity, garbled-message rows exactly.

Design, deliberately mirroring `json_bundle_ingest.py`'s already-proven
shape (itself mirroring `archive_ingest.py`'s) rather than inventing a
new pattern:

- Detection is a real shape check, not just the `.csv` extension -- the
  file must parse as valid CSV with a header row of EXACTLY two columns,
  the first named "vendor" (case-insensitive) and the second containing
  "message"/"log message"/"raw"/"line" (case-insensitive substring
  match, so minor real-world header wording differences still count).
  Any other `.csv` shape (e.g. `rowNumberResult.csv`'s numeric benchmark
  columns) is deliberately NOT force-matched -- `try_ingest_csv_bundle()`
  returns None and `ingest_file()` falls through to its ordinary
  single-file text ingestion exactly as before this module existed, so
  no other `.csv` file's behavior changes.
- Each distinct Vendor value becomes its own Source
  (`<file>::<slug>`, e.g. `complex_network_logs.csv::palo_alto` -- the
  vendor name lowercased and spaces replaced with underscores, so the
  same underlying vendor gets a comparably-named Source whether ingested
  via the flat .txt, the JSON bundle, or this CSV bundle), preserving
  Gal's existing "one Source per member" decision from US-26/US-35
  rather than merging every vendor's lines into one blob.
- Each vendor's collected message lines are joined with real newlines
  into one synthetic text file, written to a real temp file, and run
  through the exact same, untouched `ingest_file()` pipeline every other
  source uses -- zero changes needed to FileWatcher/ParserLayer/
  Normalizer, and every already-shipped LOG_FORMATS pattern
  (fortinet_kv_log, palo_alto_csv_log, cisco_asa_syslog,
  cisco_ios_syslog, pfsense_*) applies automatically, no format-specific
  code needed here at all -- this is exactly what fixes Palo Alto's
  parsing (and, as a side effect of fixing the real container-shape gap,
  the other 4 already-supported vendors in the same file too).
- Real dedup-id/source rewrite, same as `archive_ingest.py`/
  `json_bundle_ingest.py`: a freshly-written temp file gets a brand new
  random path every re-ingest, which would silently defeat
  `normalizer.py`'s dedup id for every re-import of the same bundle --
  every record's `id`/`source` is rewritten here to a stable identity
  derived from the CSV's own real path plus the vendor's slug.

Real, disclosed data-quality edge case handled, not force-matched:
Gal's own uploaded file has several Cisco ASA/IOS rows whose raw message
uses a literal backslash-comma (`\\,`) to "escape" a comma -- not valid
CSV escaping (real CSV escaping needs the WHOLE field wrapped in
quotes), so Python's own `csv` module splits these rows into MORE than
two columns at each such comma. Recombining every column after the first
with the same comma separator exactly reconstructs the original raw text
(splitting on "," then rejoining with "," is a lossless no-op on that
substring), so this is a safe recovery, not a guess -- confirmed against
the real file: every one of these rows reconstructs to its real original
message text, byte for byte.

Two further real, disclosed edge cases, deliberately left UNMATCHED
rather than force-matched (same "don't guess, don't force a match"
discipline every LOG_FORMATS pattern in this project already follows):
one Fortinet row has a genuinely malformed embedded quote in the source
data itself (`level="notice""` instead of the correctly-escaped
`level=""notice""` every other Fortinet row uses), and one Cisco ASA row
has a literal typo (`%%ASA-3-713906` -- doubled `%`, not the single `%`
`cisco_asa_syslog` requires). Both are real corruption in Gal's own
sample file, not a gap in this module or in the vendor patterns
themselves -- verified by hand against the file's real bytes.
"""

from __future__ import annotations

import csv
import hashlib
import os
import shutil
import tempfile
from typing import Callable, List, Optional, Tuple

from logscan_desktop_app._vendored_ingestion.normalizer import NormalizedLogRecord

# Case-insensitive header-name signals that this is a "Vendor,<message>"
# bundle -- not just any two-column CSV. See module docstring for why
# this is a real shape check, not merely the .csv extension.
_VENDOR_HEADER_NAMES = {"vendor"}
_MESSAGE_HEADER_HINTS = ("message", "log message", "raw", "line", "content")


def is_csv_bundle_path(path: str) -> bool:
    """Cheap extension-only pre-check, mirroring json_bundle_ingest.py's
    is_json_bundle_path()/archive_ingest.py's is_archive_path(). The real
    shape check (a valid two-column "Vendor,<message>" CSV) needs the
    file's actual content and happens in try_ingest_csv_bundle(), which
    returns None -- not an error -- when a real .csv file doesn't have
    this exact shape, so ordinary .csv files are never affected."""
    return os.path.basename(path).lower().endswith(".csv")


def _bundle_rows(path: str) -> Optional[List[Tuple[str, str]]]:
    """Returns a list of (vendor, message) pairs if `path` parses as a
    real "Vendor,<message-like column>" CSV bundle, else None -- so the
    caller can fall through to ordinary single-file ingestion instead of
    forcing a match on CSV files that don't look like this."""
    try:
        with open(path, "r", newline="", encoding="utf-8") as f:
            rows = list(csv.reader(f))
    except (OSError, UnicodeDecodeError, csv.Error):
        return None

    if len(rows) < 2:  # header only, or genuinely empty -- nothing to bundle
        return None
    header = rows[0]
    if len(header) != 2:
        return None
    vendor_col = header[0].strip().lower()
    message_col = header[1].strip().lower()
    if vendor_col not in _VENDOR_HEADER_NAMES:
        return None
    if not any(hint in message_col for hint in _MESSAGE_HEADER_HINTS):
        return None

    pairs: List[Tuple[str, str]] = []
    for row in rows[1:]:
        if len(row) < 2:
            continue  # blank/malformed row with no real message -- skip, don't force
        vendor = row[0].strip()
        if not vendor:
            continue
        # See module docstring's "Real, disclosed data-quality edge case"
        # section -- more than 2 columns means the source data used an
        # invalid backslash-comma "escape" inside an unquoted field;
        # rejoining with "," losslessly recovers the original text.
        message = row[1] if len(row) == 2 else ",".join(row[1:])
        pairs.append((vendor, message))
    return pairs


def _group_by_vendor(pairs: List[Tuple[str, str]]) -> List[Tuple[str, List[str]]]:
    """Groups (vendor, message) pairs by a normalized vendor slug
    (lowercased, spaces -> underscores -- e.g. "Palo Alto" ->
    "palo_alto"), preserving each vendor's first-appearance order and
    each vendor's own row order. Normalizing the slug means the same
    underlying vendor gets a comparably-named Source whether ingested via
    this CSV bundle, the JSON bundle (US-35), or the flat .txt file
    (US-25/US-28 through US-31)."""
    order: List[str] = []
    grouped: dict = {}
    for vendor, message in pairs:
        slug = vendor.strip().lower().replace(" ", "_")
        if slug not in grouped:
            grouped[slug] = []
            order.append(slug)
        grouped[slug].append(message)
    return [(slug, grouped[slug]) for slug in order]


def _stable_member_id(bundle_path: str, member_name: str, byte_offset: int, line_number: int) -> str:
    """Same hash scheme as json_bundle_ingest.py's/archive_ingest.py's own
    _stable_member_id(), keyed on the CSV bundle's real path + the
    vendor's slug instead of the ephemeral temp-extraction path used to
    run it through ingest_file()."""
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
    archive_ingest.py's/json_bundle_ingest.py's own
    `_rewrite_reference_file_sources_for_member()` (see archive_ingest.py's
    docstring for the full real-evidence writeup): the streaming path's
    `reference_file_sources` list is populated from `first_source`, a
    plain string captured BEFORE `member_on_chunk()`'s per-chunk
    `_rewrite_records_for_member()` call ever runs, so it was never
    corrected to the stable `<bundle_path>::<member_name>` identity the
    way `records`' own `.source` field is -- causing
    SearchService.retag_source_as_reference_file() to match 0 rows for a
    CSV-bundle member that's entirely non-log content. Mirrors that same
    fix here: at most 0 or 1 entry per member, every one rewritten to the
    real stable identity."""
    if not reference_file_sources:
        return []
    stable_source = f"{bundle_path}::{member_name}"
    return [stable_source for _ in reference_file_sources]


def try_ingest_csv_bundle(
    path: str,
    on_progress: Optional[Callable[[str, int], None]] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
    on_chunk: Optional[Callable[[List[NormalizedLogRecord]], None]] = None,
    chunk_size: int = 20_000,
):
    """Returns a real IngestResult if `path` is a CSV log bundle, or None
    if it isn't (wrong extension, unparseable CSV, or the wrong shape) --
    so ingest_file() can fall straight through to its ordinary
    single-file text ingestion for every other kind of .csv content,
    exactly the "don't force a match" discipline every LOG_FORMATS
    pattern in this project already follows.

    US-40 (2026-08-19): `on_chunk`/`chunk_size`, if given, thread straight
    through to each member's own ingest_file() call, with each chunk
    rewritten (id/source corrected to the stable bundle-relative identity)
    before being handed to the caller -- same design as
    archive_ingest.ingest_archive()'s own US-40 update, see that
    function's docstring for the full reasoning."""
    # Imported here, not at module top, to avoid a circular import --
    # ingest_file() itself dispatches into this module for .csv paths.
    from logscan_desktop_app.ingest_pipeline import IngestResult, ingest_file

    if not is_csv_bundle_path(path):
        return None

    pairs = _bundle_rows(path)
    if not pairs:
        return None

    members = _group_by_vendor(pairs)

    all_records: List[NormalizedLogRecord] = []
    all_warnings: List[str] = []
    total_count = 0
    severity_counts: dict = {}
    reference_file_sources: List[str] = []
    tmp_dir = tempfile.mkdtemp(prefix="logscan_csv_bundle_")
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
