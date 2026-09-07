"""Tests for hdfs_log_key_sequence_labeled_row / hdfs_log_key_sequence_row
support (US-100, 2026-09-07), per Gal: real `robust_log_train.csv`
(12,000 real data lines) and `hdfs_train.txt` (4,854 real data lines)
uploads, among 8 files, asking to open a US for correct parsing support.

Both are real, public LogHub/DeepLog-style "HDFS log-key sequence"
training files: each row is a chunk of numeric event-TEMPLATE IDs (not
raw log text), e.g. `5 5 5 22 11 9 11 9 11 9 26 26 26 23 23 23 21 21 21`
-- no real timestamp, no free-text message, structurally the same shape
already covered by this project's own US-92 (AWSCTD).

`robust_log_train.csv` (`Sequence,label` header) has a real per-row
binary anomaly label (confirmed against the complete file: 6,000
label=0, 6,000 label=1, 0 other values). `hdfs_train.txt` has NO label
column at all (0 commas anywhere in the file) -- just bare sequences,
CRLF-terminated with a real trailing space before the line ending on
every line.

Severity for the labeled format was confirmed directly with Gal
(AskUserQuestion, 2026-09-07): "WARN (Recommended)" -- matching this
project's own US-92 (AWSCTD) precedent exactly (a dataset-flagged
anomaly is not necessarily a live incident, so WARN not ERROR/FATAL).
label=0 -> INFO. The unlabeled format has no signal at all and stays
honestly UNKNOWN, same discipline as US-92's own ambiguously-named
`awsctd_train.txt` case.

Real lines used below (verbatim, from the complete uploaded files):
  robust_log_train.csv: "5 5 5 22 11 9 11 9 11 9 26 26 26 23 23 23 21 21 21,0"
                         "22 5 5 5 26 26 26 11 9 11 9 11 9 4 3 4 2 2 2 23 23 23 21 21 21,0"
  hdfs_train.txt:        "5 5 5 22 11 9 11 9 11 9 26 26 26 23 23 23 21 21 21 " (trailing space + CRLF)

Run with: python -m pytest tests/test_hdfs_log_key_sequence_format.py -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

_REAL_LABELED_TEXT = (
    "Sequence,label\r\n"
    "5 5 5 22 11 9 11 9 11 9 26 26 26 23 23 23 21 21 21,0\r\n"
    "22 5 5 5 26 26 26 11 9 11 9 11 9 4 3 4 2 2 2 23 23 23 21 21 21,1\r\n"
)

# Two real lines, verbatim, with the real trailing-space-before-CRLF
# quirk confirmed present on every line of the real uploaded file.
_REAL_UNLABELED_TEXT = (
    "5 5 5 22 11 9 11 9 11 9 26 26 26 23 23 23 21 21 21 \r\n"
    "22 5 5 5 11 9 11 9 11 9 26 26 26 \r\n"
)


@pytest.fixture
def labeled_sequence_file(tmp_path):
    path = tmp_path / "robust_log_train.csv"
    path.write_bytes(_REAL_LABELED_TEXT.encode("utf-8"))
    return str(path)


@pytest.fixture
def unlabeled_sequence_file(tmp_path):
    path = tmp_path / "hdfs_train.txt"
    path.write_bytes(_REAL_UNLABELED_TEXT.encode("utf-8"))
    return str(path)


def test_labeled_no_record_is_dropped(labeled_sequence_file):
    result = ingest_file(labeled_sequence_file)
    assert not result.error
    assert len(result.records) == 3  # header + 2 real data rows


def test_labeled_data_rows_recognized_header_is_not(labeled_sequence_file):
    result = ingest_file(labeled_sequence_file)
    data_records = [r for r in result.records if r.format == "hdfs_log_key_sequence_labeled_row"]
    unrecognized = [r for r in result.records if r.format == "unrecognized"]
    assert len(data_records) == 2
    assert len(unrecognized) == 1
    assert unrecognized[0].message == "Sequence,label"


def test_labeled_message_shows_label_and_sequence(labeled_sequence_file):
    result = ingest_file(labeled_sequence_file)
    row = next(r for r in result.records if r.format == "hdfs_log_key_sequence_labeled_row" and "22 11 9 11 9 11 9 26 26 26 23" in r.message)
    assert row.message == "[label=0] 5 5 5 22 11 9 11 9 11 9 26 26 26 23 23 23 21 21 21"


def test_label_0_gets_info_severity(labeled_sequence_file):
    result = ingest_file(labeled_sequence_file)
    row = next(r for r in result.records if "[label=0]" in r.message)
    assert row.severity.value == "INFO"


def test_label_1_gets_warn_severity(labeled_sequence_file):
    result = ingest_file(labeled_sequence_file)
    row = next(r for r in result.records if "[label=1]" in r.message)
    assert row.severity.value == "WARN"


def test_labeled_rows_use_a_fallback_timestamp(labeled_sequence_file):
    # This format has no real timestamp field at all -- same US-92/US-77
    # fallback mechanism as every other timestamp-less format, confirmed
    # here so a future change to that mechanism can't silently break this
    # format without a test noticing.
    result = ingest_file(labeled_sequence_file)
    row = next(r for r in result.records if r.format == "hdfs_log_key_sequence_labeled_row")
    assert "timestamp_fallback" in row.tags


def test_unlabeled_no_record_is_dropped(unlabeled_sequence_file):
    result = ingest_file(unlabeled_sequence_file)
    assert not result.error
    assert len(result.records) == 2


def test_unlabeled_rows_recognized(unlabeled_sequence_file):
    result = ingest_file(unlabeled_sequence_file)
    data_records = [r for r in result.records if r.format == "hdfs_log_key_sequence_row"]
    assert len(data_records) == 2


def test_unlabeled_rows_stay_honestly_unknown_not_guessed(unlabeled_sequence_file):
    result = ingest_file(unlabeled_sequence_file)
    data_records = [r for r in result.records if r.format == "hdfs_log_key_sequence_row"]
    assert all(r.severity.value == "UNKNOWN" for r in data_records)


def test_unlabeled_message_shows_the_real_sequence(unlabeled_sequence_file):
    result = ingest_file(unlabeled_sequence_file)
    row = next(r for r in result.records if "22 5 5 5 11 9 11 9 11 9 26 26 26" in r.message)
    assert row.message.strip() == "22 5 5 5 11 9 11 9 11 9 26 26 26"


def test_unlabeled_rows_use_a_fallback_timestamp(unlabeled_sequence_file):
    result = ingest_file(unlabeled_sequence_file)
    row = next(r for r in result.records if r.format == "hdfs_log_key_sequence_row")
    assert "timestamp_fallback" in row.tags


def test_a_labeled_row_never_matches_the_unlabeled_format(labeled_sequence_file):
    # Structural disjointness check: a labeled row's trailing `,0`/`,1`
    # must never also match hdfs_log_key_sequence_row (which requires the
    # ENTIRE line to be digits/spaces only).
    result = ingest_file(labeled_sequence_file)
    assert not any(r.format == "hdfs_log_key_sequence_row" for r in result.records)


def test_an_unlabeled_row_never_matches_the_labeled_format(unlabeled_sequence_file):
    result = ingest_file(unlabeled_sequence_file)
    assert not any(r.format == "hdfs_log_key_sequence_labeled_row" for r in result.records)


def test_malformed_line_stays_unrecognized_not_guessed(tmp_path):
    path = tmp_path / "synthetic_hdfs_seq.txt"
    path.write_text("not a real key-sequence line at all\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"


def test_a_single_bare_number_line_stays_unrecognized_not_guessed(tmp_path):
    # Regression guard: a real HDFS log-key sequence line is always a whole
    # event-template trace (dozens of IDs), never a single bare integer. A
    # lone number on its own line must NOT be classified as this format --
    # confirmed via a real full-suite regression this exact case caused
    # against test_hadoop_yarn_container_killed_and_thread_dump_grouping.py's
    # own defensive test for its unrelated thread-dump-grouping logic.
    path = tmp_path / "standalone_number.log"
    path.write_text("42\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"


def test_a_label_other_than_0_or_1_stays_unrecognized_not_guessed(tmp_path):
    path = tmp_path / "synthetic_hdfs_seq_bad_label.csv"
    path.write_text("Sequence,label\n5 5 5,2\n", encoding="utf-8")
    result = ingest_file(str(path))
    data_records = [r for r in result.records if r.format == "hdfs_log_key_sequence_labeled_row"]
    unrecognized = [r for r in result.records if r.format == "unrecognized"]
    assert len(data_records) == 0
    assert len(unrecognized) == 2  # header + the bad-label row
