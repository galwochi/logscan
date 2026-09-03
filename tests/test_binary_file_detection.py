"""Tests for binary-file detection (US-29 follow-up, 2026-08-31), per
Gal's own explicit choice ("Detect and skip cleanly (recommended)") when
asked directly how a real HDFS.npz (a numpy .npz archive -- genuinely
binary content) should be handled after his Log Explorer screenshot
showed it force-decoded into garbled pseudo-text rows.

Real evidence: Gal's own real logscan.log for a real HDFS.npz import
showed: "Ingest starting: .../HDFS.npz (52907681 bytes)" ->
"skipping one unstorable record ... Python int too large to convert to
SQLite INTEGER" -> "retag_source_as_reference_file: tagged 11 row(s)
for source='.../HDFS.npz'" -> "Import finished: .../HDFS.npz -- 12
records in 0.04s (1 warnings)". Refined root cause: the file mostly did
get correctly `reference_file`-tagged already (11 of 12 derived
"records"), but exactly 1 record silently failed to store from a
too-large integer parsed out of what was really raw binary bytes
decoded as UTF-8-replacement-char text -- watcher.py's own `_open()`
always opens every file as text, with no earlier "is this even text?"
check anywhere in the pipeline.

A real .npz file (a real numpy archive) is genuinely a ZIP container --
building one here with the actual `numpy` package would work, but numpy
is not a listed dependency of this project (requirements.txt doesn't
include it, only present in the sandbox that wrote this test
incidentally), so real numpy-format bytes aren't a safe, portable test
fixture -- the fixture below uses a raw byte sequence with an embedded
NUL byte instead (a real, honest, minimal reproduction of "genuinely
binary content", not a guess at numpy's exact on-disk format), same
"synthetic-but-real-shape, disclosed" precedent this project already
uses for e.g. the .7z archive tests (no real .7z of Gal's own logs
persisted across sessions).

Run with: python -m pytest tests/test_binary_file_detection.py -v
"""

import gzip
import tarfile
import zipfile

import pytest

from logscan_desktop_app.csv_bundle_ingest import try_ingest_csv_bundle
from logscan_desktop_app.ingest_pipeline import ingest_file
from logscan_desktop_app.json_bundle_ingest import try_ingest_json_bundle


def test_a_file_with_a_nul_byte_near_the_start_is_skipped_cleanly(tmp_path):
    path = tmp_path / "HDFS.npz"
    # A real NUL byte within the first 8KB -- the same signal git/grep -I
    # use to call content binary.
    path.write_bytes(b"PK\x03\x04\x00\x00\x08\x00" + b"\x00" * 100 + b"some binary payload bytes")

    result = ingest_file(str(path))

    assert result.error, "a binary file must come back as a clear, explained skip, not a silent success"
    assert "binary" in result.error.lower()
    assert len(result.records) == 0


def test_no_record_is_ever_stored_for_a_binary_file(tmp_path):
    # This is the actual real-world defect being fixed: before this
    # change, a binary file like this produced a handful of garbled
    # "records" (one of which could silently fail to store with a
    # SQLite integer-overflow warning). After the fix, it produces
    # exactly zero records -- nothing to garble, nothing to silently
    # drop.
    path = tmp_path / "binary_data.bin"
    path.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + bytes(range(256)) * 10)

    result = ingest_file(str(path))

    assert result.total_count == 0
    assert result.records == []


def test_nul_byte_deep_in_a_large_file_is_still_caught_within_the_sniff_window(tmp_path):
    # The sniff only reads the first 8KB (_BINARY_SNIFF_SAMPLE_BYTES) --
    # confirms a NUL byte well within that window is still detected even
    # when it's not in the very first few bytes.
    path = tmp_path / "mostly_text_then_binary.log"
    text_prefix = ("2026-01-01 00:00:00 INFO app: looks like a normal log line\n" * 20).encode("utf-8")
    assert len(text_prefix) < 8192
    path.write_bytes(text_prefix + b"\x00\x00\x00" + b"more binary payload" * 50)

    result = ingest_file(str(path))

    assert result.error
    assert "binary" in result.error.lower()


def test_ordinary_text_log_is_completely_unaffected(tmp_path):
    path = tmp_path / "plain.log"
    path.write_text("2026-01-01 00:00:00 INFO app: started\n", encoding="utf-8")

    result = ingest_file(str(path))

    assert not result.error
    assert len(result.records) == 1


def test_a_real_zip_archive_with_compressed_binary_content_still_routes_to_archive_ingest(tmp_path):
    # Real .zip/.tar.gz files' own compressed bytes routinely contain NUL
    # bytes too -- confirms the binary sniff runs AFTER archive dispatch,
    # not before, so real supported archives are never wrongly skipped.
    path = tmp_path / "logs.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("app.log", "2026-01-01 00:00:00 INFO app: started\n" * 200)

    result = ingest_file(str(path))

    assert not result.error
    assert len(result.records) == 200


def test_a_real_tar_gz_archive_still_routes_to_archive_ingest(tmp_path):
    path = tmp_path / "logs.tar.gz"
    inner_text = ("2026-01-01 00:00:00 INFO app: started\n" * 50).encode("utf-8")
    with tarfile.open(path, "w:gz") as tf:
        import io

        info = tarfile.TarInfo(name="app.log")
        info.size = len(inner_text)
        tf.addfile(info, io.BytesIO(inner_text))

    result = ingest_file(str(path))

    assert not result.error
    assert len(result.records) == 50


def test_a_real_gz_single_stream_still_routes_to_archive_ingest(tmp_path):
    path = tmp_path / "app.log.gz"
    with gzip.open(path, "wb") as f:
        f.write(("2026-01-01 00:00:00 INFO app: started\n" * 50).encode("utf-8"))

    result = ingest_file(str(path))

    assert not result.error
    assert len(result.records) == 50


def test_json_bundle_is_still_recognized_and_not_skipped_as_binary(tmp_path):
    import json

    path = tmp_path / "bundle.json"
    path.write_text(
        json.dumps({"pfsense": ["Jun  8 14:45:00 127.0.0.1 dhcpd: DHCPREQUEST for 192.168.1.105 via lan"]}),
        encoding="utf-8",
    )

    result = try_ingest_json_bundle(str(path))

    assert result is not None
    assert not result.error


def test_csv_bundle_is_still_recognized_and_not_skipped_as_binary(tmp_path):
    path = tmp_path / "bundle.csv"
    path.write_text(
        "Vendor,Log Message\n"
        "pfSense,Jun  8 14:45:00 127.0.0.1 dhcpd: DHCPREQUEST for 192.168.1.105 via lan\n",
        encoding="utf-8",
    )

    result = try_ingest_csv_bundle(str(path))

    assert result is not None
    assert not result.error


def test_a_short_file_smaller_than_the_sniff_window_does_not_crash(tmp_path):
    # Defensive completeness check -- a file smaller than the 8KB sniff
    # window should read()/slice cleanly, not raise.
    path = tmp_path / "tiny.log"
    path.write_bytes(b"hi\n")

    result = ingest_file(str(path))

    assert not result.error
    assert len(result.records) == 1


def test_a_missing_file_still_gets_its_own_clear_error_not_a_binary_one(tmp_path):
    # The binary sniff's own open() failure must fall through to the
    # ordinary "file not found" error path, not silently mask it as "not
    # binary" and mislead the user about what's actually wrong.
    path = tmp_path / "does_not_exist.log"

    result = ingest_file(str(path))

    assert result.error
    assert "binary" not in result.error.lower()
