"""Tests for network_connection_csv_row support (US-95, 2026-09-06), per
Gal: real `virtualization_log.csv` and `switch_log_log.csv` uploads, asked
"please run a check on the attached log files and let me know if we are
parsing them correctly" -- both files were 100% `unrecognized` before this
fix, including the header row itself as its own bogus "record."

Real data: both files share the EXACT same column layout --
`Timestamp,Source IP,Destination IP,Source Port,Destination Port,Protocol,
Log Type` -- differing only in the final Log Type column's own value
("Virtualization" vs. "Switch Log"), confirmed against both complete
uploaded files (117 and 81 real data lines respectively), 0 exceptions in
either. One shared format handles both via a generic `log_type` capture.

No native severity signal exists in this data at all (Protocol/Log Type
are categories, not an error/warning indicator) -- severity stays
honestly UNKNOWN, not fabricated.

Real lines used below (verbatim, from the real uploaded files):
  2023-06-25 06:40:23,130.15.37.33,213.151.155.249,44986,38245,SSH,Virtualization
  2023-06-03 20:11:37,251.222.165.105,237.38.232.176,33373,19470,FTP,Switch Log

Run with: python -m pytest tests/test_network_connection_csv_format.py -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

_REAL_VIRTUALIZATION_LOG_TEXT = (
    "Timestamp,Source IP,Destination IP,Source Port,Destination Port,Protocol,Log Type\n"
    "2023-06-25 06:40:23,130.15.37.33,213.151.155.249,44986,38245,SSH,Virtualization\n"
    "2023-06-21 17:08:55,63.194.172.66,243.81.26.11,45041,30068,HTTP,Virtualization\n"
)

_REAL_SWITCH_LOG_TEXT = (
    "Timestamp,Source IP,Destination IP,Source Port,Destination Port,Protocol,Log Type\n"
    "2023-06-03 20:11:37,251.222.165.105,237.38.232.176,33373,19470,FTP,Switch Log\n"
)


@pytest.fixture
def virtualization_log_file(tmp_path):
    path = tmp_path / "virtualization_log.csv"
    path.write_bytes(_REAL_VIRTUALIZATION_LOG_TEXT.encode("utf-8"))
    return str(path)


@pytest.fixture
def switch_log_file(tmp_path):
    path = tmp_path / "switch_log_log.csv"
    path.write_bytes(_REAL_SWITCH_LOG_TEXT.encode("utf-8"))
    return str(path)


def test_no_record_is_dropped(virtualization_log_file):
    result = ingest_file(virtualization_log_file)
    assert not result.error
    assert len(result.records) == 3  # header + 2 real data rows


def test_data_rows_are_recognized_header_row_is_not(virtualization_log_file):
    result = ingest_file(virtualization_log_file)
    data_records = [r for r in result.records if r.format == "network_connection_csv_row"]
    header_records = [r for r in result.records if r.format == "unrecognized"]
    assert len(data_records) == 2
    assert len(header_records) == 1
    assert header_records[0].message.startswith("Timestamp,Source IP")


def test_message_is_a_readable_recombination_not_raw_csv(virtualization_log_file):
    result = ingest_file(virtualization_log_file)
    row = next(r for r in result.records if r.format == "network_connection_csv_row")
    assert row.message == "SSH 130.15.37.33:44986 -> 213.151.155.249:38245 (Virtualization)"
    assert row.severity.value == "UNKNOWN", (
        "no real severity signal exists in this data (Protocol/Log Type are "
        "categories, not an error indicator) -- must stay honest, not fabricated"
    )


def test_switch_log_shares_the_same_format_with_its_own_log_type_value(switch_log_file):
    result = ingest_file(switch_log_file)
    row = next(r for r in result.records if r.format == "network_connection_csv_row")
    assert row.message == "FTP 251.222.165.105:33373 -> 237.38.232.176:19470 (Switch Log)"


def test_malformed_line_stays_unrecognized_not_guessed(tmp_path):
    path = tmp_path / "synthetic_network_connection.csv"
    path.write_text("not a real network connection csv line at all\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"
