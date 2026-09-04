"""Tests for bgl_ras_log_row support (US-86, 2026-09-04), per Gal: real
`bgl2_100k.txt` upload (alongside 3 other files -- robust_log_valid.csv,
robust_log_train.csv, hdfs_train.txt -- all 3 ML anomaly-detection
training data, not real logs, deliberately out of scope here) plus a Log
Explorer screenshot of v4.9.133 showing every BGL row landing at
Severity: UNKNOWN, then directly: "Please open new US to add support in
parsing of bgl log files."

Real data: Gal's complete uploaded file is 100,000 real lines from the
public BGL (IBM BlueGene/L RAS log) dataset. Every single line matches
  <label> <epoch_ts> <date> <node> <full_ts> <node_repeat> <type> <component> <level> <message>
-- 0 exceptions, confirmed mechanically against the whole file (not a
sample). `label` is "-" for 97,387 lines (the ordinary case) or one of 5
real alert codes for the rest (APPREAD 2,040 / KERNDTLB 477 / KERNRTSP 91
/ R_DDR_EXC 4 / KERNMC 1). `level` is "INFO" (93,738 lines) or "FATAL"
(6,262 lines) -- both already in normalizer.py's existing
`_SEVERITY_ALIASES` table, so no new severity-mapping code was needed.

Real lines used below (verbatim, from the real uploaded file):
  - 1117838570 2005.06.03 R02-M1-N0-C:J12-U11 2005-06-03-15.42.50.363779 R02-M1-N0-C:J12-U11 RAS KERNEL INFO instruction cache parity error corrected
  R_DDR_EXC 1117840321 2005.06.03 R16-M1-N2-C:J17-U01 2005-06-03-16.12.01.215908 R16-M1-N2-C:J17-U01 RAS KERNEL INFO ddr: excessive soft failures, consider replacing the card
  APPREAD 1117869872 2005.06.04 R23-M1-N8-I:J18-U11 2005-06-04-00.24.32.398284 R23-M1-N8-I:J18-U11 RAS APP FATAL ciod: failed to read message prefix on control stream (CioStream socket to 172.16.96.116:33399
  KERNDTLB 1117955293 2005.06.05 R20-M0-N2-C:J10-U11 2005-06-05-00.08.13.410695 R20-M0-N2-C:J10-U11 RAS KERNEL FATAL data TLB error interrupt

Run with: python -m pytest tests/ -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

_REAL_LOG_TEXT = (
    "- 1117838570 2005.06.03 R02-M1-N0-C:J12-U11 2005-06-03-15.42.50.363779 "
    "R02-M1-N0-C:J12-U11 RAS KERNEL INFO instruction cache parity error corrected\n"
    "R_DDR_EXC 1117840321 2005.06.03 R16-M1-N2-C:J17-U01 2005-06-03-16.12.01.215908 "
    "R16-M1-N2-C:J17-U01 RAS KERNEL INFO ddr: excessive soft failures, consider replacing the card\n"
    "APPREAD 1117869872 2005.06.04 R23-M1-N8-I:J18-U11 2005-06-04-00.24.32.398284 "
    "R23-M1-N8-I:J18-U11 RAS APP FATAL ciod: failed to read message prefix on control stream (CioStream socket to 172.16.96.116:33399\n"
    "KERNDTLB 1117955293 2005.06.05 R20-M0-N2-C:J10-U11 2005-06-05-00.08.13.410695 "
    "R20-M0-N2-C:J10-U11 RAS KERNEL FATAL data TLB error interrupt\n"
)


@pytest.fixture
def bgl_log_file(tmp_path):
    path = tmp_path / "bgl2_100k.txt"
    path.write_bytes(_REAL_LOG_TEXT.encode("utf-8"))
    return str(path)


def test_no_record_is_dropped(bgl_log_file):
    result = ingest_file(bgl_log_file)
    assert not result.error
    assert len(result.records) == 4


def test_all_rows_are_recognized(bgl_log_file):
    result = ingest_file(bgl_log_file)
    data_records = [r for r in result.records if r.format == "bgl_ras_log_row"]
    assert len(data_records) == 4


def test_ordinary_dash_label_line_gets_info_and_plain_message(bgl_log_file):
    result = ingest_file(bgl_log_file)
    row = next(
        r for r in result.records
        if r.format == "bgl_ras_log_row" and "instruction cache parity error" in r.message
    )
    assert row.severity.value == "INFO"
    # No alert label ("-") -- message is the plain real content, not
    # prefixed with anything.
    assert row.message == "instruction cache parity error corrected"


def test_real_alert_label_is_recombined_into_message(bgl_log_file):
    # R_DDR_EXC is a real alert code -- must stay visible/searchable in
    # the Message column, not silently dropped.
    result = ingest_file(bgl_log_file)
    row = next(
        r for r in result.records
        if r.format == "bgl_ras_log_row" and "excessive soft failures" in r.message
    )
    assert row.message == (
        "[R_DDR_EXC] ddr: excessive soft failures, consider replacing the card"
    )
    assert row.severity.value == "INFO"


def test_fatal_level_is_recognized(bgl_log_file):
    # Real APPREAD line -- FATAL level, already in _SEVERITY_ALIASES.
    result = ingest_file(bgl_log_file)
    row = next(
        r for r in result.records
        if r.format == "bgl_ras_log_row" and "APPREAD" in r.message
    )
    assert row.severity.value == "FATAL"
    assert row.message.startswith("[APPREAD] ciod: failed to read message prefix")


def test_second_real_fatal_alert_line(bgl_log_file):
    # Real KERNDTLB line -- confirms FATAL isn't a one-off match on the
    # first FATAL row alone.
    result = ingest_file(bgl_log_file)
    row = next(
        r for r in result.records
        if r.format == "bgl_ras_log_row" and "data TLB error interrupt" in r.message
    )
    assert row.severity.value == "FATAL"
    assert row.message == "[KERNDTLB] data TLB error interrupt"


def test_epoch_timestamp_is_parsed_not_fallback(bgl_log_file):
    # The bare Unix-epoch timestamp field is parsed via the existing
    # epoch fast path -- not falling back to ingestion time.
    result = ingest_file(bgl_log_file)
    row = next(
        r for r in result.records
        if r.format == "bgl_ras_log_row" and "instruction cache parity error" in r.message
    )
    assert "timestamp_fallback" not in row.tags
    assert row.timestamp is not None
    assert row.timestamp.year == 2005
    assert row.timestamp.month == 6
    assert row.timestamp.day == 3


def test_file_is_no_longer_100_percent_reference_file_tagged(bgl_log_file):
    # Before this format existed, every line in this file was
    # unrecognized, so the whole file got tagged reference_file
    # (Severity "N/A") by US-25's all-unrecognized-lines mechanism.
    result = ingest_file(bgl_log_file)
    assert not any("reference_file" in r.tags for r in result.records)


def test_content_with_parentheses_and_colon_is_not_truncated(bgl_log_file):
    # The real APPREAD content contains ":" and "(" characters
    # (CioStream socket address) -- confirms the greedy `(?P<message>.+)$`
    # capture isn't cut short by them.
    result = ingest_file(bgl_log_file)
    row = next(
        r for r in result.records
        if r.format == "bgl_ras_log_row" and "APPREAD" in r.message
    )
    assert "172.16.96.116:33399" in row.message


def test_malformed_level_value_stays_unrecognized_not_guessed(tmp_path):
    # Defensive completeness check -- NOT from Gal's real data (every one
    # of the complete real 100,000-line file's lines has an uppercase
    # `level` word). A lowercase/malformed level token should never be
    # force-matched.
    path = tmp_path / "synthetic_bgl.txt"
    path.write_text(
        "- 1117838570 2005.06.03 R02-M1-N0-C:J12-U11 2005-06-03-15.42.50.363779 "
        "R02-M1-N0-C:J12-U11 RAS KERNEL info lowercase level not matched\n",
        encoding="utf-8",
    )
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"
