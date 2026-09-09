"""Tests for network_traffic_anomaly_csv_row support (US-106, 2026-09-09),
per Gal: real `network_data_one_month.csv` upload, among a 4-file batch
(also including `Network_Flow_Data_logs.csv`, already covered by US-104,
and `Network_Security_Appliances_Logs.csv`, covered separately by
US-105/test_network_appliance_event_csv_format.py) re-uploaded with a
fresh `logscan.log` and the request "open new US to add support in
network_logs format". This file was already flagged as a
deliberately-deferred follow-up candidate in US-104's own notes doc,
which specifically called out its real `SecurityEvent` column as "a
genuine severity signal worth mapping properly rather than guessing at".
The file was 100% `unrecognized` before this fix (0/201 lines matched,
including the header row itself as its own bogus "record") -- this is
also the exact file shown as `severity: N/A` / `unrecognized` in Gal's
own Log Explorer screenshot.

Real data (200 real data lines, 0 exceptions, confirmed against the
complete uploaded file): `Timestamp,SourceIP,DestinationIP,Protocol,
PacketSize,SecurityEvent`. `SecurityEvent` is a real, closed 2-value enum
confirmed against the complete file (Normal/Anomaly) -- this dataset's
own explicit anomaly classification, tightened to that exact set (not
left generic) since severity is derived directly from it, same
collision-safety correction `os_event_csv_row` (US-97) already required
for its own severity-driving field. `Protocol` (TCP/UDP in this sample)
is left generic (`[A-Za-z]+`), same "don't hardcode beyond real evidence"
precedent as `network_connection_csv_row`/`network_flow_csv_row`'s own
protocol fields. `PacketSize` is a plain traffic-volume counter, not
itself a severity signal.

Severity: Anomaly -> WARN (this dataset's own explicit flag, worth a
human's attention -- same precedent as US-105/network_security_csv_row's
DENY/BLOCK mapping), Normal -> INFO.

Real lines used below (verbatim, from the real uploaded file):
  2023-11-16 10:08:59,192.168.1.35,203.0.113.90,UDP,978,Normal
  2023-11-25 02:36:49,192.168.1.50,203.0.113.110,TCP,1095,Anomaly
  2023-11-06 06:48:34,192.168.1.10,203.0.113.60,UDP,326,Anomaly

Run with: python -m pytest tests/test_network_traffic_anomaly_csv_format.py -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

_REAL_TRAFFIC_ANOMALY_LOG_TEXT = (
    "Timestamp,SourceIP,DestinationIP,Protocol,PacketSize,SecurityEvent\n"
    "2023-11-16 10:08:59,192.168.1.35,203.0.113.90,UDP,978,Normal\n"
    "2023-11-25 02:36:49,192.168.1.50,203.0.113.110,TCP,1095,Anomaly\n"
    "2023-11-06 06:48:34,192.168.1.10,203.0.113.60,UDP,326,Anomaly\n"
)


@pytest.fixture
def traffic_anomaly_log_file(tmp_path):
    path = tmp_path / "network_data_one_month.csv"
    path.write_bytes(_REAL_TRAFFIC_ANOMALY_LOG_TEXT.encode("utf-8"))
    return str(path)


def test_no_record_is_dropped(traffic_anomaly_log_file):
    result = ingest_file(traffic_anomaly_log_file)
    assert not result.error
    assert len(result.records) == 4  # header + 3 real data rows


def test_data_rows_are_recognized_header_row_is_not(traffic_anomaly_log_file):
    result = ingest_file(traffic_anomaly_log_file)
    data_records = [r for r in result.records if r.format == "network_traffic_anomaly_csv_row"]
    header_records = [r for r in result.records if r.format == "unrecognized"]
    assert len(data_records) == 3
    assert len(header_records) == 1
    assert header_records[0].message.startswith("Timestamp,SourceIP")


def test_message_is_a_readable_recombination_not_raw_csv(traffic_anomaly_log_file):
    result = ingest_file(traffic_anomaly_log_file)
    row = next(r for r in result.records if "Normal" in r.message)
    assert row.message == "UDP 192.168.1.35 -> 203.0.113.90 (978B, Normal)"


def test_anomaly_rows_get_warn(traffic_anomaly_log_file):
    result = ingest_file(traffic_anomaly_log_file)
    anomaly_rows = [r for r in result.records if "Anomaly" in r.message]
    assert len(anomaly_rows) == 2
    assert all(r.severity.value == "WARN" for r in anomaly_rows)


def test_normal_rows_get_info(traffic_anomaly_log_file):
    result = ingest_file(traffic_anomaly_log_file)
    normal_row = next(r for r in result.records if "Normal" in r.message)
    assert normal_row.severity.value == "INFO"


def test_network_flow_csv_row_does_not_collide(tmp_path):
    """network_flow_csv_row (US-104) has 8 fields (2 trailing all-digit
    port fields plus 2 trailing all-digit byte-counter fields);
    network_traffic_anomaly_csv_row (US-106) has 6 fields. The two shapes
    must never both match the same line -- confirmed here with a real
    network_flow_csv_row line."""
    path = tmp_path / "Network_Flow_Data_logs.csv"
    path.write_text(
        "2023-11-11 23:53:20,192.168.1.244,203.0.113.1,30667,1977,TCP,131,459\n",
        encoding="utf-8",
    )
    result = ingest_file(str(path))
    assert result.records[0].format == "network_flow_csv_row"


def test_network_connection_csv_row_does_not_collide(tmp_path):
    """network_connection_csv_row (US-95) has 7 fields (source_port,
    dest_port, protocol, then a trailing free-text log_type field);
    network_traffic_anomaly_csv_row (US-106) has 6 fields ending in a
    closed Normal|Anomaly enum. The two shapes must never both match the
    same line -- confirmed here with a real network_connection_csv_row
    line."""
    path = tmp_path / "router_log_log.csv"
    path.write_text(
        "2023-06-25 06:40:23,130.15.37.33,213.151.155.249,44986,38245,SSH,Virtualization\n",
        encoding="utf-8",
    )
    result = ingest_file(str(path))
    assert result.records[0].format == "network_connection_csv_row"


def test_malformed_line_stays_unrecognized_not_guessed(tmp_path):
    path = tmp_path / "synthetic_traffic_anomaly.csv"
    path.write_text("not a real network traffic anomaly csv line at all\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"
