"""Tests for network_flow_csv_row support (US-104, 2026-09-08), per Gal:
real `Network_Flow_Data_logs.csv` upload (2 byte-identical copies, among a
batch that also included `network_data_one_month.csv` and a
`Network_Security_Appliances_Logs.csv` -- note the capital "Logs" and
spaced headers, a DIFFERENT, unrelated file from US-98's own
`Network_Security_Appliances_logs.csv`), asking to open a US for
`Network_Flow_Data_logs.csv` support specifically. The file was 100%
`unrecognized` before this fix (0/51 lines matched, including the header
row itself as its own bogus "record").

Real data (50 real data lines, 0 exceptions): `Timestamp,SourceIP,
DestinationIP,SourcePort,DestinationPort,Protocol,BytesSent,BytesReceived`.
`Protocol` is a real, evidenced closed set in this sample (TCP/UDP/ICMP)
but left generic, same "don't hardcode beyond real evidence" precedent as
`network_connection_csv_row` (US-95). No real severity signal exists in
this data (BytesSent/BytesReceived are traffic-volume counters, not an
error/warning indicator) -- severity stays honestly UNKNOWN, not
fabricated.

Real lines used below (verbatim, from the real uploaded file):
  2023-11-11 23:53:20,192.168.1.244,203.0.113.1,30667,1977,TCP,131,459
  2023-11-13 13:03:29,192.168.1.236,203.0.113.101,56047,3996,ICMP,801,682
  2023-11-28 04:48:44,192.168.1.52,203.0.113.166,18611,3980,UDP,842,514

Run with: python -m pytest tests/test_network_flow_csv_format.py -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

_REAL_NETWORK_FLOW_LOG_TEXT = (
    "Timestamp,SourceIP,DestinationIP,SourcePort,DestinationPort,Protocol,BytesSent,BytesReceived\n"
    "2023-11-11 23:53:20,192.168.1.244,203.0.113.1,30667,1977,TCP,131,459\n"
    "2023-11-13 13:03:29,192.168.1.236,203.0.113.101,56047,3996,ICMP,801,682\n"
    "2023-11-28 04:48:44,192.168.1.52,203.0.113.166,18611,3980,UDP,842,514\n"
)


@pytest.fixture
def network_flow_log_file(tmp_path):
    path = tmp_path / "Network_Flow_Data_logs.csv"
    path.write_bytes(_REAL_NETWORK_FLOW_LOG_TEXT.encode("utf-8"))
    return str(path)


def test_no_record_is_dropped(network_flow_log_file):
    result = ingest_file(network_flow_log_file)
    assert not result.error
    assert len(result.records) == 4  # header + 3 real data rows


def test_data_rows_are_recognized_header_row_is_not(network_flow_log_file):
    result = ingest_file(network_flow_log_file)
    data_records = [r for r in result.records if r.format == "network_flow_csv_row"]
    header_records = [r for r in result.records if r.format == "unrecognized"]
    assert len(data_records) == 3
    assert len(header_records) == 1
    assert header_records[0].message.startswith("Timestamp,SourceIP")


def test_message_is_a_readable_recombination_not_raw_csv(network_flow_log_file):
    result = ingest_file(network_flow_log_file)
    row = next(r for r in result.records if r.format == "network_flow_csv_row")
    assert row.message == "TCP 192.168.1.244:30667 -> 203.0.113.1:1977 (131B sent / 459B received)"
    assert row.severity.value == "UNKNOWN", (
        "no real severity signal exists in this data (BytesSent/BytesReceived "
        "are traffic-volume counters, not an error indicator) -- must stay "
        "honest, not fabricated"
    )


def test_icmp_and_udp_rows_use_the_same_format(network_flow_log_file):
    result = ingest_file(network_flow_log_file)
    rows = [r for r in result.records if r.format == "network_flow_csv_row"]
    icmp_row = next(r for r in rows if "ICMP" in r.message)
    udp_row = next(r for r in rows if "UDP" in r.message)
    assert icmp_row.message == "ICMP 192.168.1.236:56047 -> 203.0.113.101:3996 (801B sent / 682B received)"
    assert udp_row.message == "UDP 192.168.1.52:18611 -> 203.0.113.166:3980 (842B sent / 514B received)"


def test_network_connection_csv_row_does_not_collide(tmp_path):
    """network_connection_csv_row (US-95) has 1 trailing free-text field;
    network_flow_csv_row (US-104) has 2 trailing all-digit fields. The two
    shapes have different field counts and must never both match the same
    line -- confirmed here with a real network_connection_csv_row line."""
    path = tmp_path / "router_log_log.csv"
    path.write_text(
        "2023-06-25 06:40:23,130.15.37.33,213.151.155.249,44986,38245,SSH,Virtualization\n",
        encoding="utf-8",
    )
    result = ingest_file(str(path))
    assert result.records[0].format == "network_connection_csv_row"


def test_malformed_line_stays_unrecognized_not_guessed(tmp_path):
    path = tmp_path / "synthetic_network_flow.csv"
    path.write_text("not a real network flow csv line at all\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"
