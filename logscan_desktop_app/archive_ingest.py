"""Archived/compressed log file support (US-26), per Gal: "please add USs
with priority medium to add support in import and parsing archived files
such as: gz, rar, tgz etc."

Real, verified evidence of the gap this fixes: before this module existed,
dropping a real .gz file on Add Logs did NOT error -- it silently
"succeeded" with exactly 1 record, format="unrecognized",
severity=UNKNOWN, whose message was the raw gzip-compressed binary
decoded as UTF-8 with errors="replace" (the File Watcher opens every
source as text, never designed for binary input) -- the gzip magic bytes
literally showed up as garbled text. Worse than a clean failure: it
LOOKED like it worked.

Gal's two scope decisions (2026-08-19, asked directly since both were
genuine product/architecture calls, not just severity-inference judgment
calls):
  1. Full .rar support -- not just .gz/.zip/.tar(.gz). This is a real,
     disclosed external dependency: no pure-Python RAR decompressor
     exists at all (the format is proprietary), so this needs the
     third-party `rarfile` PyPI package PLUS an external `unrar`/`unar`/
     `bsdtar` binary actually installed and on PATH on the machine
     running LogScan. If neither is present, .rar files fail with a
     clear, disclosed error message -- never a crash, never a silent
     garbage result.
  2. One Source per file inside a multi-file archive (.zip/.tar can
     bundle many separate logs) -- e.g. dropping `logs.zip` containing
     `app.log` and `error.log` produces two distinct Sources in Log
     Explorer, `logs.zip/app.log` and `logs.zip/error.log`, not one
     merged blob.

Design note, IMPORTANT for correctness, not just style: each archive
member is extracted to a real temporary file on disk (so the untouched,
vendored FileWatcher/ParserLayer/Normalizer pipeline -- ingest_file()
below -- can read it exactly like any other real file, with zero changes
to any vendored module). But ingest_file() -> Normalizer stamps every
record's deterministic dedup id AND its `source` field from the REAL
file path it read, per normalizer.py's "id=hashlib.sha256(f'{file_path}:
{byte_offset}:{line_number}')" dedup scheme (added 2026-08-12, see that
module's own writeup). A temp extraction path is a NEW random path every
single time the same archive is re-ingested -- if left uncorrected, that
would silently defeat dedup entirely for every archive (worse than the
already-disclosed dedup-on-reingest gotcha, which at least dedups
correctly on repeat imports of the same real file -- this would double
every record on every reimport, with no `resync_source.py` escape hatch
even). So every record pulled from an archive member has its `id` and
`source` fields REWRITTEN here, after normalization, to a stable
identity derived from the archive's own real path + the member's real
internal name (e.g. `C:\\Users\\gal\\logs.zip/app.log`) instead of the
ephemeral temp path -- re-ingesting the same archive now dedups exactly
the same way re-ingesting any other real file already does.
"""

from __future__ import annotations

import gzip
import hashlib
import os
import shutil
import tarfile
import tempfile
import zipfile
from typing import Callable, List, Optional

from logscan_desktop_app._vendored_ingestion.normalizer import NormalizedLogRecord

# Compound extensions must be checked before their shorter suffix (a
# ".tar.gz" file must be handled by tarfile's transparent-gzip mode, NOT
# treated as a bare single-stream .gz -- tarfile knows how to seek/list
# multiple members inside the gzip stream, gzip.GzipFile does not).
_TAR_EXTENSIONS = (".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz", ".tar")
_ZIP_EXTENSIONS = (".zip",)
_GZ_EXTENSIONS = (".gz",)  # only reached if none of _TAR_EXTENSIONS matched first
_RAR_EXTENSIONS = (".rar",)
# US-32 (2026-08-19), per Gal's real maccdc2012_full_alert.7z upload + his
# own logscan.log showing the exact same "silently succeeds with 1 garbage
# record in 0.01s" signature US-26 already documented and fixed for
# .gz/.zip/.tar(.gz)/.rar -- .7z was simply never added to this list, so it
# fell straight through is_archive_path() as False and got opened by the
# same errors="replace" plain-text path every ordinary source uses.
_SEVENZIP_EXTENSIONS = (".7z",)

ARCHIVE_EXTENSIONS = _TAR_EXTENSIONS + _ZIP_EXTENSIONS + _GZ_EXTENSIONS + _RAR_EXTENSIONS + _SEVENZIP_EXTENSIONS


def is_archive_path(path: str) -> bool:
    """True for any extension this module knows how to open. Checked
    against the lowercased filename, longest/most-specific suffix first,
    so 'access.tar.gz' matches '.tar.gz' (a tar archive) and not '.gz'
    (which would wrongly try to read it as a single-stream gzip file)."""
    name = os.path.basename(path).lower()
    return any(name.endswith(ext) for ext in ARCHIVE_EXTENSIONS)


def _stable_member_id(archive_path: str, member_name: str, byte_offset: int, line_number: int) -> str:
    """Same hash scheme as normalizer.py's own dedup id, but keyed on the
    archive's real path + the member's real internal name instead of the
    ephemeral temp-extraction path -- see this module's docstring for why
    that correction is necessary, not cosmetic."""
    stable_source = f"{archive_path}/{member_name}"
    return hashlib.sha256(f"{stable_source}:{byte_offset}:{line_number}".encode("utf-8")).hexdigest()


def _rewrite_records_for_member(records: List[NormalizedLogRecord], archive_path: str, member_name: str) -> None:
    stable_source = f"{archive_path}/{member_name}"
    for record in records:
        record.id = _stable_member_id(archive_path, member_name, record.file_offset, record.line_number)
        record.source = stable_source


def _rewrite_reference_file_sources_for_member(
    reference_file_sources: List[str], archive_path: str, member_name: str
) -> List[str]:
    """2026-08-31 fix: the streaming path's `reference_file_sources` list
    is a SEPARATE value from `records` -- populated inside
    ingest_pipeline._ingest_file_streaming() from `first_source`, which is
    captured from the first record's `.source` field BEFORE
    member_on_chunk()'s per-chunk `_rewrite_records_for_member()` call
    ever runs (a plain string assignment, so mutating a later record's
    `.source` in place can never retroactively change it). It was never
    corrected the way `records`' own `.source` is, so it always held the
    ephemeral temp-extraction path (e.g. a random `/tmp/...` name) instead
    of the real, stable `<archive_path>/<member_name>` identity.

    Real-world effect (root-caused from Gal's own real logscan.log, US-25
    reference-file tagging on an archive-extracted member -- e.g.
    `README.md` inside a real .zip): SearchService.retag_source_as_
    reference_file(source) is later called with THIS list's entries, but
    every real database row for that member was stored under the stable
    `<archive_path>/<member_name>` source (via `_rewrite_records_for_member`
    on the records themselves) -- a source-name mismatch, so the retag
    query always matched 0 rows and the member was silently never tagged
    `reference_file`, staying shown as UNKNOWN severity forever even
    though it's a genuine 100%-unrecognized non-log file, same class of
    file US-25 already handles correctly for a plain (non-archived) file.

    Fix mirrors `_rewrite_records_for_member` exactly, just for this
    separate list: `reference_file_sources` only ever holds 0 or 1 entry
    per member (see ingest_pipeline.py's own `if total_count > 0 and
    unrecognized_count == total_count and first_source is not None`
    guard) representing "this one member's file was entirely
    unrecognized" -- so every entry present is rewritten to the same
    stable identity used for that member's real stored rows, not
    string-matched against the old ephemeral value (which was never
    exposed to a caller anyway)."""
    if not reference_file_sources:
        return []
    stable_source = f"{archive_path}/{member_name}"
    return [stable_source for _ in reference_file_sources]


def _iter_zip_members(path: str):
    with zipfile.ZipFile(path) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            with zf.open(info) as fh:
                yield info.filename, fh.read()


def _iter_tar_members(path: str):
    with tarfile.open(path, mode="r:*") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            fh = tf.extractfile(member)
            if fh is None:  # pragma: no cover -- defensive, e.g. a broken symlink entry
                continue
            yield member.name, fh.read()


def _iter_gz_member(path: str):
    # A bare .gz is a single compressed stream, not a multi-file archive
    # -- there's no member list at all. Derive a readable member name by
    # stripping the .gz suffix from the archive's own filename (the same
    # convention `gunzip` itself uses), falling back to the bare
    # filename if stripping leaves nothing.
    base = os.path.basename(path)
    member_name = base[: -len(".gz")] if base.lower().endswith(".gz") and len(base) > len(".gz") else base
    with gzip.open(path, "rb") as fh:
        yield member_name, fh.read()


def _iter_rar_members(path: str):
    try:
        import rarfile
    except ImportError as exc:
        raise ArchiveError(
            "This .rar file can't be read: the 'rarfile' Python package isn't installed. "
            "Run 'pip install rarfile' and make sure an unrar/unar/bsdtar tool is also "
            "installed and on PATH, then try again."
        ) from exc

    try:
        with rarfile.RarFile(path) as rf:
            for info in rf.infolist():
                if info.is_dir():
                    continue
                yield info.filename, rf.read(info)
    except rarfile.RarCannotExec as exc:
        # rarfile found the Python wrapper but no working external binary
        # (unrar/unar/bsdtar) on PATH -- exactly the disclosed real
        # constraint from this story's own scope discussion, surfaced as
        # a clear, actionable message instead of a stack trace.
        raise ArchiveError(
            "This .rar file can't be read: no working unrar/unar/bsdtar tool was found "
            "on this machine. RAR support needs one of those installed and on PATH -- "
            "install one and try again."
        ) from exc
    except rarfile.Error as exc:
        raise ArchiveError(f"This .rar file can't be read: {exc}") from exc


def _iter_7z_members(path: str):
    # US-32 (2026-08-19): py7zr, a pure-Python 7-Zip reader (no external
    # binary dependency, a simpler story than .rar's unrar/unar/bsdtar
    # requirement -- confirmed at implementation time, per this story's
    # own open question). Unlike zipfile/tarfile/rarfile, py7zr's public
    # API (this installed version) has no per-member in-memory `read()`
    # -- only `extractall()`/`extract()` to a real directory on disk. So
    # this extracts the WHOLE archive to its own throwaway staging
    # directory first, then walks it and reads each real extracted file's
    # bytes into memory (same (member_name, data) shape every other
    # _iter_*_members() generator yields), then discards the staging
    # directory -- functionally equivalent to the other formats' approach,
    # just with one extra real-disk hop py7zr's API requires.
    try:
        import py7zr
    except ImportError as exc:
        raise ArchiveError(
            "This .7z file can't be read: the 'py7zr' Python package isn't installed. "
            "Run 'pip install py7zr' and try again."
        ) from exc

    stage_dir = tempfile.mkdtemp(prefix="logscan_7z_stage_")
    try:
        try:
            with py7zr.SevenZipFile(path, mode="r") as archive:
                archive.extractall(path=stage_dir)
        except py7zr.exceptions.PasswordRequired as exc:
            raise ArchiveError(
                "This .7z file is password-protected -- LogScan can't read encrypted archives yet."
            ) from exc
        except py7zr.exceptions.Bad7zFile as exc:
            raise ArchiveError(f"This .7z file can't be read: {exc}") from exc
        except py7zr.exceptions.ArchiveError as exc:  # pragma: no cover -- defensive catch-all for the base class
            raise ArchiveError(f"This .7z file can't be read: {exc}") from exc

        members = []
        for root, _dirs, files in os.walk(stage_dir):
            for filename in files:
                full_path = os.path.join(root, filename)
                member_name = os.path.relpath(full_path, stage_dir).replace(os.sep, "/")
                with open(full_path, "rb") as fh:
                    members.append((member_name, fh.read()))
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)

    for member_name, data in members:
        yield member_name, data


class ArchiveError(Exception):
    """Raised for an archive-level failure (can't open/list it at all,
    or .rar's tooling is missing) -- always caught inside ingest_archive()
    and turned into an IngestResult.error, never left to crash the
    caller. A single BAD MEMBER inside an otherwise-openable archive is
    handled separately (see ingest_archive()'s per-member try/except) so
    one corrupt entry doesn't take down the whole archive's import."""


def _iter_members(path: str):
    name = os.path.basename(path).lower()
    if any(name.endswith(ext) for ext in _TAR_EXTENSIONS):
        return _iter_tar_members(path)
    if any(name.endswith(ext) for ext in _ZIP_EXTENSIONS):
        return _iter_zip_members(path)
    if any(name.endswith(ext) for ext in _RAR_EXTENSIONS):
        return _iter_rar_members(path)
    if any(name.endswith(ext) for ext in _SEVENZIP_EXTENSIONS):
        return _iter_7z_members(path)
    if any(name.endswith(ext) for ext in _GZ_EXTENSIONS):
        return _iter_gz_member(path)
    raise ArchiveError(f"Unrecognized archive extension: {path}")  # pragma: no cover -- guarded by is_archive_path()


def ingest_archive(
    path: str,
    on_progress: Optional[Callable[[str, int], None]] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
    on_chunk: Optional[Callable[[List[NormalizedLogRecord]], None]] = None,
    chunk_size: int = 20_000,
):
    """Extracts every real file inside the archive at `path` to a
    temporary location, runs each one through the exact same real
    ingest_file() pipeline as a normal drop/browse, and merges the
    results into one IngestResult -- with each record's id/source
    corrected to a stable, archive-relative identity (see module
    docstring). One Source per file inside the archive (Gal's decision,
    2026-08-19), never one merged blob per archive.

    Mirrors ingest_file()'s own contract: never raises. Archive-level
    failures (can't open/list it, .rar tooling missing) come back as
    IngestResult.error. A single bad/corrupt member inside an otherwise-
    good archive is skipped with a warning, not fatal to the rest.

    US-40 (2026-08-19): `on_chunk`/`chunk_size`, if given, thread straight
    through to each member's own ingest_file() call -- real evidence this
    matters: Gal confirmed customers routinely send zipped log bundles up
    to ~5GB ("customers sent several gig of zipped logs that can reach up
    to 5 gb"), so an archive is the actual real-world entry point the
    streaming fix needs to cover, not just a bare .log file. Each member's
    chunk is rewritten (id/source corrected to the stable archive-relative
    identity, exactly like the non-streaming path already does to
    `member_result.records` below) BEFORE being handed to the caller's
    `on_chunk` -- never after, so nothing downstream of `on_chunk` (e.g. a
    database write) ever sees the ephemeral temp-extraction identity.
    `all_records`/`all_warnings` are never populated in this mode (see
    ingest_file()'s own docstring for why) -- `total_count`/
    `severity_counts`/`reference_file_sources` are accumulated across
    every member instead, so the combined IngestResult this function
    returns still has an accurate summary even though no in-memory record
    list backs it.
    """
    # Imported here, not at module top, to avoid a circular import --
    # ingest_pipeline.ingest_file() itself dispatches into this module
    # for archive paths.
    from logscan_desktop_app.ingest_pipeline import IngestResult, ingest_file

    try:
        members = list(_iter_members(path))
    except ArchiveError as exc:
        return IngestResult(file_path=path, error=str(exc))
    except (zipfile.BadZipFile, tarfile.TarError, gzip.BadGzipFile, OSError) as exc:
        return IngestResult(file_path=path, error=f"This archive can't be read: {exc}")

    if not members:
        return IngestResult(file_path=path, error="Archive contains no files.")

    all_records: List[NormalizedLogRecord] = []
    all_warnings: List[str] = []
    total_count = 0
    severity_counts: dict = {}
    reference_file_sources: List[str] = []
    tmp_dir = tempfile.mkdtemp(prefix="logscan_archive_")
    try:
        for member_name, data in members:
            if should_cancel is not None and should_cancel():
                return IngestResult(
                    file_path=path,
                    warnings=all_warnings,
                    cancelled=True,
                    total_count=total_count,
                    reference_file_sources=reference_file_sources,
                    _severity_counts=severity_counts,
                )

            # Flatten to a random temp filename (preserving the real
            # extension so ingest_file()'s own is_archive_path() check --
            # relevant for a nested archive-inside-an-archive -- and any
            # future extension-based sniffing still see the right suffix);
            # the member's real internal path/name is preserved separately
            # in `member_name` for the id/source rewrite below, not lost.
            suffix = os.path.splitext(member_name)[1]
            fd, tmp_path = tempfile.mkstemp(suffix=suffix, dir=tmp_dir)
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(data)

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

    if total_count == 0 and all_warnings:
        # Every member failed -- surface the archive as a real ingest
        # error (same "empty file" vs. "0 records, fine" distinction
        # ingest_file() itself already makes) rather than a silent
        # success with nothing in it.
        return IngestResult(file_path=path, warnings=all_warnings, error=all_warnings[-1])

    return IngestResult(
        file_path=path,
        records=all_records,
        warnings=all_warnings,
        total_count=total_count,
        reference_file_sources=reference_file_sources,
        _severity_counts=severity_counts,
    )
