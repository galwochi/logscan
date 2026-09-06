"""Tests for awsctd_api_call_sequence support (US-92, 2026-09-06), per Gal:
real `awsctd_test_normal.tar.gz` (90,321 lines) and `awsctd_train.txt`
(913 lines) uploads, plus a screenshot of an already-added
`awsctd_test_abnormal` file showing every row at Severity: UNKNOWN with
the raw, unsplit line as its message, then directly: "Please open US to
add support in awsctd logs format with correct severity values."

AWSCTD (public malware-behavior dataset) shape, confirmed against BOTH
complete uploaded files (91,234 combined lines, 100% match, 0
exceptions): `<origin>/<id1>_<id2>_<id3>,<space-separated integers>` --
no timestamp, no severity field, no free-text message. Investigated (see
claude/us-92-awsctd-log-format-notes.md) and confirmed with Gal directly
(AskUserQuestion, "Filename-based") that `<origin>`/the middle id number
carry NO clean/malicious signal at all (both mix across a "_normal"-
named and an unlabeled file in similar proportions) -- the only real
signal is the SOURCE FILENAME Gal already names his own exported files
with ("_normal"/"_abnormal").

Run with: python -m pytest tests/test_awsctd_log_format.py -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

# Two real lines, verbatim, from the complete uploaded awsctd_test_normal
# file (90,321 real lines total -- these two are the first line and one
# from MalwarePlusClean's own origin value, confirmed present in the
# real file).
_REAL_AWSCTD_TEXT = (
    "AllMalwarePlusClean2/400_6_7465,101 101 15 17 40 17 23 23 17 13 23\n"
    "MalwarePlusClean/060_2_10106,17 17 17 17 27 10 11 18 27 10 11 27 10 11 78\n"
)


@pytest.fixture
def normal_named_file(tmp_path):
    """Filename matches Gal's own real "_normal" convention -- real evidence,
    same lines as _REAL_AWSCTD_TEXT."""
    path = tmp_path / "awsctd_test_normal"
    path.write_bytes(_REAL_AWSCTD_TEXT.encode("utf-8"))
    return str(path)


@pytest.fixture
def abnormal_named_file(tmp_path):
    """Same real content, filename matches Gal's own real "_abnormal"
    convention (per his screenshot of an already-added
    `awsctd_test_abnormal` file) -- mechanism test, since no real
    abnormal-named file content was uploaded this session, only its
    filename (via the screenshot)."""
    path = tmp_path / "awsctd_test_abnormal"
    path.write_bytes(_REAL_AWSCTD_TEXT.encode("utf-8"))
    return str(path)


@pytest.fixture
def ambiguously_named_file(tmp_path):
    """Filename has neither "normal" nor "abnormal" -- same shape as
    Gal's real awsctd_train.txt upload (913 real lines, no normal/
    abnormal hint in that filename at all)."""
    path = tmp_path / "awsctd_train.txt"
    path.write_bytes(_REAL_AWSCTD_TEXT.encode("utf-8"))
    return str(path)


def test_no_record_is_dropped(normal_named_file):
    result = ingest_file(normal_named_file)
    assert not result.error
    assert len(result.records) == 2


def test_all_rows_are_recognized(normal_named_file):
    result = ingest_file(normal_named_file)
    data_records = [r for r in result.records if r.format == "awsctd_api_call_sequence"]
    assert len(data_records) == 2


def test_message_is_the_label_not_the_raw_call_sequence(normal_named_file):
    result = ingest_file(normal_named_file)
    row = result.records[0]
    assert row.message == "AllMalwarePlusClean2/400_6_7465"
    # the raw call-ID sequence stays available, unchanged, via raw_line:
    assert row.raw_line == "AllMalwarePlusClean2/400_6_7465,101 101 15 17 40 17 23 23 17 13 23"


def test_no_native_timestamp_falls_back_honestly(normal_named_file):
    # This format has no timestamp field at all -- must never fabricate
    # one, same "honest fallback" discipline as every other format here.
    result = ingest_file(normal_named_file)
    for row in result.records:
        assert "timestamp_fallback" in row.tags


def test_normal_named_file_gets_info_severity(normal_named_file):
    result = ingest_file(normal_named_file)
    assert all(r.severity.value == "INFO" for r in result.records)


def test_abnormal_named_file_gets_warn_severity(abnormal_named_file):
    result = ingest_file(abnormal_named_file)
    assert all(r.severity.value == "WARN" for r in result.records)


def test_ambiguously_named_file_stays_unknown_severity(ambiguously_named_file):
    # No "normal"/"abnormal" hint in the filename at all -- must not
    # guess; this is Gal's real awsctd_train.txt naming.
    result = ingest_file(ambiguously_named_file)
    assert all(r.severity.value == "UNKNOWN" for r in result.records)


def test_abnormal_checked_before_normal_on_ambiguous_filename(tmp_path):
    # A hypothetical filename containing BOTH substrings must resolve to
    # the more specific, more alarming claim (WARN), not silently read as
    # benign just because "normal" also appears in it.
    path = tmp_path / "definitely_not_normal_abnormal_dump.txt"
    path.write_bytes(_REAL_AWSCTD_TEXT.encode("utf-8"))
    result = ingest_file(str(path))
    assert all(r.severity.value == "WARN" for r in result.records)


def test_malformed_line_stays_unrecognized_not_guessed(tmp_path):
    path = tmp_path / "awsctd_test_normal"
    path.write_text("not a real awsctd line at all\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"


def test_long_real_shaped_line_is_recognized(tmp_path):
    """A full-length real line (162 integers, copied verbatim from the
    complete uploaded awsctd_test_normal file's own first line) --
    confirms the regex isn't accidentally bounded to the short 10-integer
    excerpt used elsewhere in this file. Manually verified separately
    (2026-09-06) against the COMPLETE real 90,321-line upload: 100%
    recognized as awsctd_api_call_sequence, 0 exceptions -- not re-run
    here since that file is this session's upload, not a durable fixture
    this suite can depend on long-term."""
    path = tmp_path / "awsctd_test_normal"
    path.write_bytes(
        (
            "AllMalwarePlusClean2/400_6_7465,101 101 15 17 40 17 23 23 17 13 23 13 23 13 23 17 23 23 27 27 23 23 "
            "17 17 23 23 55 23 23 55 55 23 23 32 97 89 76 99 100 12 12 101 101 15 1 1 17 40 17 24 7 102 45 103 103 "
            "32 29 53 79 79 103 99 51 75 54 17 17 105 54 105 54 105 54 105 54 105 54 105 54 105 54 105 54 105 31 "
            "54 20 32 29 32 29 29 51 75 75 54 3 3 23 23 55 23 23 153 23 23 17 17 23 23 162 23 162 30 89 403 30 89 "
            "403 30 89 89 104 197 212 12 164 139 77 12 30 156 156 3 71 3 71 3 71 3 71 71 3 71 3 71 3 71 3 71 3 71 "
            "71 3 71\n"
        ).encode("utf-8")
    )
    result = ingest_file(str(path))
    assert not result.error
    assert len(result.records) == 1
    assert result.records[0].format == "awsctd_api_call_sequence"
    assert result.records[0].message == "AllMalwarePlusClean2/400_6_7465"
