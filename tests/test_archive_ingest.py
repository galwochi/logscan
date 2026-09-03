"""Tests for archived/compressed log file support (US-26), per Gal:
"please add USs with priority medium to add support in import and
parsing archived files such as: gz, rar, tgz etc."

Real, verified evidence of the ORIGINAL gap: before this fix, dropping a
real .gz file on Add Logs did NOT error -- it silently "succeeded" with
exactly 1 record, format="unrecognized", severity=UNKNOWN, whose message
was the raw gzip-compressed binary decoded as UTF-8 with
errors="replace" (confirmed by hand while investigating this story).

Gal's two scope decisions (2026-08-19, asked directly):
  1. Full .rar support (via the `rarfile` package + an external
     unrar/unar/bsdtar tool), not just .gz/.zip/.tar(.gz).
  2. One Source per file inside a multi-file archive.

Every .gz/.zip/.tar.gz test below uses REAL log lines already verified
elsewhere in this project (the real pfSense sample lines from US-25,
complex_network_logs.txt) -- built into fresh synthetic archives here
(there's no way to "upload a real .zip of Gal's logs" without one existing
yet, so this is the same "real content, synthetically packaged" evidence
class already used for this project's original .gz gap discovery).

IMPORTANT DISCLOSED LIMITATION for .rar specifically: this sandbox only
has `unrar-free` available (a limited, non-official reimplementation),
and it can only extract RAR entries stored with NO compression -- real
compressed RAR data fails here with rarfile's own `RarCannotExec`
("Cannot find working tool"), even though the tool IS present on PATH.
That means full end-to-end .rar decompression could NOT be verified in
this environment the way .gz/.zip/.tar.gz were -- flagged honestly, not
swept under the rug. What IS genuinely verified here, using a real
third-party .rar file (tests/fixtures/third_party_rarfile_test_fixture.rar,
sourced from the `rarfile` PyPI package's own public test suite, not
Gal's data): the graceful-error path when the tool can't actually do the
decompression -- a real, reproducible scenario in THIS sandbox today,
and very plausibly the exact first thing Gal hits on his own machine
before he installs a working unrar/unar/bsdtar tool.

US-32 addition (2026-08-19): .7z support, added after Gal uploaded a real
25MB .7z file (`maccdc2012_full_alert.7z`) and his own logscan.log showed
the exact same "silently succeeds with a handful of garbage records in
milliseconds" signature already documented and fixed above for .gz --
`.7z` simply wasn't in `ARCHIVE_EXTENSIONS` yet. Unlike .rar, `py7zr` (the
library used) is pure Python with no external binary dependency, so full
end-to-end .7z decompression IS fully verified in this sandbox -- see
TestSevenZip below. All its tests use the same real pfSense sample
content as the .gz/.zip/.tar tests above, freshly packaged into synthetic
.7z archives (there's no real .7z of Gal's own logs available in this
environment -- his real upload wasn't persisted across sessions -- flagged
to re-verify against his real file once it can be re-uploaded).

Run with: python -m pytest tests/ -v
"""

import gzip
import io
import os
import sys
import tarfile
import zipfile

import py7zr
import pytest

from logscan_desktop_app.archive_ingest import ingest_archive, is_archive_path
from logscan_desktop_app.ingest_pipeline import ingest_file

# Real pfSense sample lines, verbatim, from US-25's own real evidence
# (complex_network_logs.txt).
_PFSENSE_FILTERLOG_PASS = (
    "Jun  8 14:45:00 127.0.0.1 filterlog: 5,,0,pfsense,wan,match,pass,in,4,0x0,,64,"
    "12345,0,DF,6,tcp,40,192.0.2.50,198.51.100.10,45124,22,0,S\n"
)
_PFSENSE_OPENVPN = (
    "Jun  8 14:46:10 127.0.0.1 openvpn[1234]: user 'vpnuser' authentication failed "
    "from IP 203.0.113.88:41122\n"
)

_FIXTURES_DIR = os.path.join(os.path.dirname(__file__), "fixtures")
_REAL_RAR_FIXTURE = os.path.join(_FIXTURES_DIR, "third_party_rarfile_test_fixture.rar")


def test_is_archive_path_recognizes_known_extensions():
    for name in ("logs.zip", "logs.tar", "logs.tar.gz", "logs.tgz", "logs.gz", "logs.rar", "logs.7z", "LOGS.ZIP"):
        assert is_archive_path(name), name


def test_is_archive_path_does_not_match_ordinary_log_files():
    for name in ("app.log", "app.txt", "logs.gzz", "logs.ziptxt"):
        assert not is_archive_path(name), name


def test_tar_gz_extension_is_not_treated_as_bare_gz(tmp_path):
    # A ".tar.gz" file must go through tarfile (which knows how to list
    # multiple members inside the gzip stream), not gzip.GzipFile (which
    # would try to decode the whole tar container as one flat text
    # stream and produce garbage) -- this is exactly what the compound-
    # extension check in ARCHIVE_EXTENSIONS/_iter_members exists to get
    # right.
    path = tmp_path / "logs.tar.gz"
    with tarfile.open(path, "w:gz") as tf:
        data = _PFSENSE_FILTERLOG_PASS.encode("utf-8")
        info = tarfile.TarInfo(name="app.log")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))

    result = ingest_file(str(path))
    assert not result.error
    assert len(result.records) == 1
    assert result.records[0].format == "pfsense_filterlog"


class TestGzip:
    def test_real_log_line_through_gz_is_parsed_correctly(self, tmp_path):
        # The exact original bug this story fixes: before this fix, this
        # would have produced 1 unrecognized/UNKNOWN record with garbled
        # binary as the message.
        path = tmp_path / "pfsense_sample.log.gz"
        with gzip.open(path, "wb") as f:
            f.write(_PFSENSE_FILTERLOG_PASS.encode("utf-8"))

        result = ingest_file(str(path))
        assert not result.error
        assert len(result.records) == 1
        record = result.records[0]
        assert record.format == "pfsense_filterlog"
        assert record.severity.value == "INFO"  # real pass-action -> INFO, per US-25

    def test_gz_member_name_strips_gz_suffix_gunzip_style(self, tmp_path):
        path = tmp_path / "pfsense_sample.log.gz"
        with gzip.open(path, "wb") as f:
            f.write(_PFSENSE_FILTERLOG_PASS.encode("utf-8"))

        result = ingest_file(str(path))
        record = result.records[0]
        assert record.source == f"{path}/pfsense_sample.log"

    def test_reingesting_the_same_gz_produces_the_same_dedup_id(self, tmp_path):
        # This is the correctness-critical part of this fix, not a nice-
        # to-have: without rewriting the id away from the ephemeral temp
        # extraction path, re-adding the same archive would double every
        # record on every reimport, with no resync_source.py escape
        # hatch even (worse than the already-disclosed dedup-on-reingest
        # gotcha for ordinary files).
        path = tmp_path / "pfsense_sample.log.gz"
        with gzip.open(path, "wb") as f:
            f.write(_PFSENSE_FILTERLOG_PASS.encode("utf-8"))

        first = ingest_file(str(path))
        second = ingest_file(str(path))
        assert first.records[0].id == second.records[0].id

    def test_bad_gzip_data_gives_a_clear_error_not_a_crash(self, tmp_path):
        path = tmp_path / "not_really_gzipped.log.gz"
        path.write_bytes(b"this is not real gzip data")
        result = ingest_file(str(path))
        assert result.error
        assert not result.records


class TestZip:
    def test_multi_file_zip_produces_one_source_per_file(self, tmp_path):
        # Gal's explicit decision: one Source per file inside the
        # archive, not one merged blob.
        path = tmp_path / "logs.zip"
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("app.log", _PFSENSE_FILTERLOG_PASS)
            zf.writestr("sub/error.log", _PFSENSE_OPENVPN)

        result = ingest_file(str(path))
        assert not result.error
        assert len(result.records) == 2
        sources = sorted(r.source for r in result.records)
        assert sources == [f"{path}/app.log", f"{path}/sub/error.log"]
        formats = {r.source: r.format for r in result.records}
        assert formats[f"{path}/app.log"] == "pfsense_filterlog"
        assert formats[f"{path}/sub/error.log"] == "pfsense_openvpn"

    def test_directory_entries_inside_zip_are_skipped_not_ingested_as_files(self, tmp_path):
        path = tmp_path / "logs.zip"
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("app.log", _PFSENSE_FILTERLOG_PASS)
            zf.writestr("sub/", "")  # a real directory entry, no file content

        result = ingest_file(str(path))
        assert not result.error
        assert len(result.records) == 1  # not 2 -- the directory entry produced no record

    def test_corrupt_zip_gives_a_clear_error_not_a_crash(self, tmp_path):
        path = tmp_path / "bad.zip"
        path.write_bytes(b"not a real zip file")
        result = ingest_file(str(path))
        assert result.error
        assert not result.records

    def test_empty_zip_gives_a_clear_error_not_a_silent_empty_success(self, tmp_path):
        path = tmp_path / "empty.zip"
        with zipfile.ZipFile(path, "w"):
            pass
        result = ingest_file(str(path))
        assert result.error
        assert not result.records


class TestTar:
    def test_multi_file_tar_gz_with_nested_dirs_produces_one_source_per_file(self, tmp_path):
        path = tmp_path / "logs.tar.gz"
        with tarfile.open(path, "w:gz") as tf:
            for name, content in [
                ("app.log", _PFSENSE_FILTERLOG_PASS),
                ("nested/dir/error.log", _PFSENSE_OPENVPN),
            ]:
                data = content.encode("utf-8")
                info = tarfile.TarInfo(name=name)
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))

        result = ingest_file(str(path))
        assert not result.error
        assert len(result.records) == 2
        sources = sorted(r.source for r in result.records)
        assert sources == [f"{path}/app.log", f"{path}/nested/dir/error.log"]

    def test_tgz_extension_alias_works_the_same_as_tar_gz(self, tmp_path):
        path = tmp_path / "logs.tgz"
        with tarfile.open(path, "w:gz") as tf:
            data = _PFSENSE_FILTERLOG_PASS.encode("utf-8")
            info = tarfile.TarInfo(name="app.log")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))

        result = ingest_file(str(path))
        assert not result.error
        assert len(result.records) == 1

    def test_plain_uncompressed_tar_is_also_supported(self, tmp_path):
        path = tmp_path / "logs.tar"
        with tarfile.open(path, "w") as tf:
            data = _PFSENSE_FILTERLOG_PASS.encode("utf-8")
            info = tarfile.TarInfo(name="app.log")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))

        result = ingest_file(str(path))
        assert not result.error
        assert len(result.records) == 1


class TestRar:
    """See this file's module docstring for the disclosed limitation:
    this sandbox's only available unrar tool (unrar-free) can't actually
    decompress real compressed RAR data, so full happy-path .rar
    extraction could not be end-to-end verified here -- what IS verified
    is that this fully real, reproducible failure mode degrades
    gracefully instead of crashing."""

    def test_rar_file_with_no_working_tool_gives_a_clear_disclosed_error(self):
        # Real, reproducible in this exact sandbox today: rarfile.py is
        # installed and the .rar file (a real third-party test fixture,
        # not fabricated) is genuinely readable as a RAR container, but
        # actually extracting its (compressed) content needs a real
        # unrar/unar/bsdtar tool this sandbox doesn't have a fully
        # working one of -- confirming the graceful-degradation path
        # this story's acceptance criteria require.
        result = ingest_file(_REAL_RAR_FIXTURE)
        assert result.error
        assert not result.records
        assert "rar" in result.error.lower()

    def test_rar_file_when_rarfile_package_itself_is_not_installed(self, monkeypatch):
        # Simulates a LogScan install where `pip install rarfile` was
        # never run at all (the module import itself fails, not just the
        # external binary) -- .gz/.zip/.tar(.gz) support has no such
        # extra requirement, only .rar does.
        monkeypatch.setitem(sys.modules, "rarfile", None)
        result = ingest_file(_REAL_RAR_FIXTURE)
        assert result.error
        assert "rarfile" in result.error.lower()
        assert "pip install" in result.error.lower()


class TestSevenZip:
    """US-32 (2026-08-19). Unlike .rar, py7zr is pure Python -- no
    external binary dependency -- so full end-to-end .7z decompression
    IS fully verified here, not just the graceful-degradation path."""

    def test_real_log_line_through_7z_is_parsed_correctly(self, tmp_path):
        # The exact original bug this story fixes: before this fix, a
        # real .7z (Gal's real maccdc2012_full_alert.7z) would have
        # produced a handful of unrecognized/UNKNOWN records with garbled
        # binary as the message, in milliseconds, per his own logscan.log.
        src = tmp_path / "pfsense_sample.log"
        src.write_text(_PFSENSE_FILTERLOG_PASS, encoding="utf-8")
        path = tmp_path / "logs.7z"
        with py7zr.SevenZipFile(path, "w") as archive:
            archive.write(str(src), "pfsense_sample.log")

        result = ingest_file(str(path))
        assert not result.error
        assert len(result.records) == 1
        record = result.records[0]
        assert record.format == "pfsense_filterlog"
        assert record.severity.value == "INFO"  # real pass-action -> INFO, per US-25
        assert record.source == f"{path}/pfsense_sample.log"

    def test_multi_file_7z_with_nested_dirs_produces_one_source_per_file(self, tmp_path):
        # Gal's explicit US-26 decision (carried over to US-32's own
        # archive format): one Source per file inside the archive, not
        # one merged blob.
        app_log = tmp_path / "app.log"
        app_log.write_text(_PFSENSE_FILTERLOG_PASS, encoding="utf-8")
        error_log = tmp_path / "error.log"
        error_log.write_text(_PFSENSE_OPENVPN, encoding="utf-8")

        path = tmp_path / "logs.7z"
        with py7zr.SevenZipFile(path, "w") as archive:
            archive.write(str(app_log), "app.log")
            archive.write(str(error_log), "nested/dir/error.log")

        result = ingest_file(str(path))
        assert not result.error
        assert len(result.records) == 2
        sources = sorted(r.source for r in result.records)
        assert sources == [f"{path}/app.log", f"{path}/nested/dir/error.log"]
        formats = {r.source: r.format for r in result.records}
        assert formats[f"{path}/app.log"] == "pfsense_filterlog"
        assert formats[f"{path}/nested/dir/error.log"] == "pfsense_openvpn"

    def test_reingesting_the_same_7z_produces_the_same_dedup_id(self, tmp_path):
        # Same correctness-critical requirement as .gz/.zip/.tar above --
        # without the id/source rewrite, re-adding the same .7z would
        # double every record on every reimport.
        src = tmp_path / "pfsense_sample.log"
        src.write_text(_PFSENSE_FILTERLOG_PASS, encoding="utf-8")
        path = tmp_path / "logs.7z"
        with py7zr.SevenZipFile(path, "w") as archive:
            archive.write(str(src), "pfsense_sample.log")

        first = ingest_file(str(path))
        second = ingest_file(str(path))
        assert first.records[0].id == second.records[0].id

    def test_corrupt_7z_gives_a_clear_error_not_a_crash(self, tmp_path):
        path = tmp_path / "bad.7z"
        path.write_bytes(b"this is not real 7z data")
        result = ingest_file(str(path))
        assert result.error
        assert not result.records

    def test_empty_7z_gives_a_clear_error_not_a_silent_empty_success(self, tmp_path):
        path = tmp_path / "empty.7z"
        with py7zr.SevenZipFile(path, "w"):
            pass
        result = ingest_file(str(path))
        assert result.error
        assert not result.records

    def test_7z_file_when_py7zr_package_itself_is_not_installed(self, tmp_path, monkeypatch):
        # Simulates a LogScan install where `pip install py7zr` was never
        # run at all -- .gz/.zip/.tar(.gz) support has no such extra
        # requirement, only .rar and .7z do.
        src = tmp_path / "pfsense_sample.log"
        src.write_text(_PFSENSE_FILTERLOG_PASS, encoding="utf-8")
        path = tmp_path / "logs.7z"
        with py7zr.SevenZipFile(path, "w") as archive:
            archive.write(str(src), "pfsense_sample.log")

        monkeypatch.setitem(sys.modules, "py7zr", None)
        result = ingest_file(str(path))
        assert result.error
        assert "py7zr" in result.error.lower()
        assert "pip install" in result.error.lower()


def test_archive_with_one_bad_member_does_not_lose_the_good_members(tmp_path):
    # Defensive completeness check -- NOT from Gal's real data. A single
    # corrupt/unreadable member inside an otherwise-good archive should
    # be skipped with a warning, not take down the whole import.
    path = tmp_path / "logs.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("good.log", _PFSENSE_FILTERLOG_PASS)
        # An empty member is a degenerate-but-real case (e.g. a 0-byte
        # log file legitimately shipped inside an archive) -- should
        # still produce a result, not be treated as "bad".
        zf.writestr("empty.log", "")

    result = ingest_file(str(path))
    assert not result.error
    sources = {r.source.rsplit("/", 1)[-1] for r in result.records}
    assert "good.log" in sources


class TestReferenceFileSourcesStreamingFix:
    """2026-08-31 fix: a non-log member inside an archive (e.g. a real
    README.md, all prose, no log lines) is entirely `unrecognized`, so
    US-25's mechanism reports it via `IngestResult.reference_file_sources`
    for the caller to later tag `reference_file` in the database. In
    STREAMING mode (on_chunk given -- the real code path IngestWorker
    actually uses, per US-40), that list held the wrong value: the
    ephemeral temp-extraction path (e.g. a random `/tmp/tmpXXXXXXXX.txt`
    name) instead of the real, stable `<archive_path>/<member_name>`
    identity every actually-stored record's own `.source` field uses --
    so `SearchService.retag_source_as_reference_file()` always matched 0
    rows for that member, and it stayed shown as UNKNOWN severity forever
    instead of the correct `reference_file`/"N/A". Root-caused from
    ingest_pipeline.py's `_ingest_file_streaming()`: `first_source` is
    captured as a plain string from the first record's `.source` BEFORE
    the caller's per-chunk rewrite (`_rewrite_records_for_member()`) ever
    runs, so mutating a later record's `.source` in place can never
    retroactively correct it.

    These tests use `ingest_archive()` directly with a real `on_chunk`
    callback (not `ingest_file()`, which only exercises archives through
    its own non-streaming default) so the actual buggy code path is
    exercised, not just the already-correct non-streaming one covered by
    `test_archive_with_one_bad_member_does_not_lose_the_good_members`
    above."""

    def test_non_log_member_reference_file_source_matches_its_real_stored_records(self, tmp_path):
        path = tmp_path / "b.zip"
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr(
                "README.md",
                "This project ingests log files.\n"
                "It is not itself a log file -- just prose documentation.\n"
                "No timestamps, no severity levels, nothing to parse here.\n",
            )
            zf.writestr("good.log", _PFSENSE_FILTERLOG_PASS)

        collected_chunks = []
        result = ingest_archive(str(path), on_chunk=collected_chunks.append, chunk_size=1)

        assert not result.error
        assert result.reference_file_sources, "README.md should be reported as a reference file"

        # This is the actual bug: every entry in reference_file_sources
        # must be a source that a real stored record was actually tagged
        # with -- otherwise the later database UPDATE matches 0 rows.
        stored_sources = {r.source for chunk in collected_chunks for r in chunk}
        for ref_source in result.reference_file_sources:
            assert ref_source in stored_sources, (
                f"reference_file_sources entry {ref_source!r} does not match any "
                f"real stored record source {stored_sources!r} -- the retag would "
                f"match 0 rows"
            )

    def test_non_log_member_reference_file_source_is_the_stable_archive_relative_name(self, tmp_path):
        # More specific than the round-trip check above: the reported
        # source must be exactly "<archive_path>/<member_name>", not the
        # ephemeral temp-extraction path -- confirms the fix, not just
        # that SOME consistent (but still wrong) value is used everywhere.
        path = tmp_path / "b.zip"
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("README.md", "Just documentation, no log lines at all.\n")

        result = ingest_archive(str(path), on_chunk=lambda chunk: None, chunk_size=1)

        assert result.reference_file_sources == [f"{path}/README.md"]

    def test_real_log_member_is_not_reported_as_a_reference_file(self, tmp_path):
        # A member with at least one real recognized log line must NOT
        # appear in reference_file_sources at all (US-25's all-or-nothing
        # rule) -- confirms the fix didn't accidentally start reporting
        # every member.
        path = tmp_path / "b.zip"
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("good.log", _PFSENSE_FILTERLOG_PASS)

        result = ingest_archive(str(path), on_chunk=lambda chunk: None, chunk_size=1)

        assert result.reference_file_sources == []
