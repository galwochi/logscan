"""Tests for hdfs_block_anomaly_label severity support (US-69 follow-up,
2026-08-31), per Gal: "we need to find a way to add severity value thats
isn't unknown or n/a" for `anomaly_label.csv`.

Real data: Gal uploaded the real, complete public HDFS_v1
`anomaly_label.csv` (575,062 lines: 1 real `BlockId,Label` header + 575,061
data lines -- 16,838 real "Anomaly" rows + 558,223 real "Normal" rows,
CRLF line endings throughout, confirmed via grep against the complete
real file). Every single data line matches
`^blk_-?\\d+,(Normal|Anomaly)\\r?$` -- 0 malformed lines in the real file.

Real lines used below (verbatim, from the real uploaded file):
  Line 1: BlockId,Label                              (header, stays unrecognized)
  Line 2: blk_-1608999687919862906,Normal
  Line 3: blk_7503483334202473044,Normal
  Line 4: blk_-3544583377289625738,Anomaly
  A later real line: blk_-8531310335568756456,Anomaly

Per Gal's explicit choice (2026-08-31, asked directly rather than
assumed): "Anomaly" -> WARN (a block LogHub's own HDFS_v1 ground truth
confirms had a genuine production issue -- worth attention, though this
file alone can't say what kind of issue, so ERROR would overstate the
file's own certainty); "Normal" -> INFO (the expected, healthy case).

Run with: python -m pytest tests/ -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

# Real header + real sample data lines, verbatim, WITH the real file's own
# CRLF line endings (confirmed via `file`/`cat -A` against the complete
# real uploaded file -- not reconstructed as bare `\n`, since a
# Windows-line-ending edge case is exactly the kind of thing that can
# silently break a regex's `$` anchor if not tested for real).
_REAL_LOG_TEXT = (
    "BlockId,Label\r\n"
    "blk_-1608999687919862906,Normal\r\n"
    "blk_7503483334202473044,Normal\r\n"
    "blk_-3544583377289625738,Anomaly\r\n"
    "blk_-8531310335568756456,Anomaly\r\n"
)


@pytest.fixture
def anomaly_label_csv_file(tmp_path):
    path = tmp_path / "anomaly_label.csv"
    path.write_bytes(_REAL_LOG_TEXT.encode("utf-8"))
    return str(path)


def test_no_record_is_dropped(anomaly_label_csv_file):
    result = ingest_file(anomaly_label_csv_file)
    assert not result.error
    # 5 real lines (1 header + 4 data rows).
    assert len(result.records) == 5


def test_header_row_stays_unrecognized(anomaly_label_csv_file):
    # The CSV header itself (`BlockId,Label`) is not a block/label data
    # row -- it should never match hdfs_block_anomaly_label.
    result = ingest_file(anomaly_label_csv_file)
    header_record = result.records[0]
    assert header_record.format == "unrecognized"
    assert header_record.raw_line == "BlockId,Label"


def test_data_rows_are_recognized(anomaly_label_csv_file):
    result = ingest_file(anomaly_label_csv_file)
    data_records = [r for r in result.records if r.format == "hdfs_block_anomaly_label"]
    assert len(data_records) == 4


def test_normal_label_gets_severity_info(anomaly_label_csv_file):
    # Real line 2 -- the expected, healthy case.
    result = ingest_file(anomaly_label_csv_file)
    row = next(
        r for r in result.records
        if r.format == "hdfs_block_anomaly_label"
        and "blk_-1608999687919862906" in r.message
    )
    assert row.severity.value == "INFO"


def test_anomaly_label_gets_severity_warn(anomaly_label_csv_file):
    # Real line 4 -- per Gal's explicit choice, a real ground-truth
    # anomaly is worth attention (WARN), not overstated as ERROR.
    result = ingest_file(anomaly_label_csv_file)
    row = next(
        r for r in result.records
        if r.format == "hdfs_block_anomaly_label"
        and "blk_-3544583377289625738" in r.message
    )
    assert row.severity.value == "WARN"


def test_second_real_anomaly_row_also_gets_warn(anomaly_label_csv_file):
    # A second, independently-sampled real Anomaly line from later in the
    # complete real file -- confirms the mapping isn't a one-off match on
    # the first Anomaly row alone.
    result = ingest_file(anomaly_label_csv_file)
    row = next(
        r for r in result.records
        if r.format == "hdfs_block_anomaly_label"
        and "blk_-8531310335568756456" in r.message
    )
    assert row.severity.value == "WARN"


def test_message_is_readable_not_raw_csv(anomaly_label_csv_file):
    # normalizer.py reconstructs a clean message from the real captured
    # block_id/label fields rather than showing the raw
    # "blk_...,Anomaly" CSV text verbatim.
    result = ingest_file(anomaly_label_csv_file)
    row = next(
        r for r in result.records
        if r.format == "hdfs_block_anomaly_label"
        and "blk_-3544583377289625738" in r.message
    )
    assert row.message == "Block blk_-3544583377289625738: Anomaly"


def test_no_timestamp_falls_back_honestly(anomaly_label_csv_file):
    # anomaly_label.csv has no timestamp column at all (confirmed against
    # the complete real file, not just the header) -- falls through to
    # the existing timestamp_fallback mechanism honestly, same as every
    # other timestamp-less format in this project, nothing fabricated.
    result = ingest_file(anomaly_label_csv_file)
    row = next(r for r in result.records if r.format == "hdfs_block_anomaly_label")
    assert "timestamp_fallback" in row.tags


def test_file_is_no_longer_100_percent_reference_file_tagged(anomaly_label_csv_file):
    # Before this format existed, every line in anomaly_label.csv was
    # unrecognized, so the whole file got tagged reference_file
    # (Severity "N/A") by US-25's all-unrecognized-lines mechanism. Now
    # that real block/label data rows match a real format with a real
    # severity, that all-or-nothing condition no longer holds -- only the
    # single header line stays unrecognized, which alone isn't enough to
    # trigger the whole-file retag.
    result = ingest_file(anomaly_label_csv_file)
    assert not any("reference_file" in r.tags for r in result.records)


def test_positive_block_id_also_matches(anomaly_label_csv_file):
    # Real line 3 -- confirms the format isn't accidentally scoped to
    # only negative block IDs (real file has both signs, since Java's
    # `long` block IDs can be negative).
    result = ingest_file(anomaly_label_csv_file)
    row = next(
        r for r in result.records
        if r.format == "hdfs_block_anomaly_label"
        and "blk_7503483334202473044" in r.message
    )
    assert row.severity.value == "INFO"


def test_malformed_label_value_stays_unrecognized_not_guessed(tmp_path):
    # Defensive completeness check -- NOT from Gal's real data (every one
    # of the complete real file's 575,061 data lines matches
    # `^blk_-?\d+,(Normal|Anomaly)$`, 0 exceptions). A third/unexpected
    # label value should never be force-matched or guessed at.
    path = tmp_path / "synthetic_anomaly_label.csv"
    path.write_text("blk_123,Suspicious\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"
    assert result.records[0].severity.value == "UNKNOWN"


def test_malformed_block_id_does_not_crash(tmp_path):
    # Defensive completeness check -- a non-numeric/missing block id
    # shouldn't crash ingestion, just fall through to unrecognized.
    path = tmp_path / "synthetic_anomaly_label.csv"
    path.write_text("not_a_block_id,Normal\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"
