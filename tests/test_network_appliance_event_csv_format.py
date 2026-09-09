"""Tests for network_appliance_event_csv_row support (US-105, 2026-09-09),
per Gal: real `Network_Security_Appliances_Logs.csv` upload (capital
"Logs", spaced headers -- a DIFFERENT, unrelated file from US-98's own
`Network_Security_Appliances_logs.csv`, which has a different column
layout entirely: `Timestamp,SourceIP,DestinationIP,Action`), among a
4-file batch (also including `Network_Flow_Data_logs.csv`, already
covered by US-104, and `network_data_one_month.csv`, covered separately
by US-106/test_network_traffic_anomaly_csv_format.py) re-uploaded with a
fresh `logscan.log` and the request "open new US to add support in
network_logs format". Both of these files were already flagged as
deliberately-deferred follow-up candidates in US-104's own notes doc. The
file was 100% `unrecognized` before this fix (0/101 lines matched,
including the header row itself as its own bogus "record").

Real data (100 real data lines, 0 exceptions, confirmed against the
complete uploaded file): `Timestamp,Source IP,Destination IP,Event Type,
Description`. Every single timestamp carries milliseconds (100/100 real
rows, `HH:MM:SS.mmm`) -- this is what keeps this format from ever
colliding with `network_security_csv_row` (US-98) or `os_event_csv_row`
(US-97), whose timestamp regexes require a literal comma immediately
after the whole-second value. `Event Type` is a real, closed 3-value enum
confirmed against the complete file (IDS Alert/Firewall Log/Access
Denied) -- tightened to that exact set rather than left generic, same
collision-safety correction `os_event_csv_row` (US-97) already required.
`Description` is the literal placeholder string "Sample log description"
on every row in this sample, but is still captured and shown (not
hardcoded away), since a real appliance export would presumably vary it.

Severity: IDS Alert and Access Denied (the appliance actively flagging or
stopping something) -> WARN, same "worth a human's attention" precedent
as `network_security_csv_row`'s (US-98) own DENY/BLOCK mapping. A plain
"Firewall Log" entry (this dataset never itself tells us allow vs. deny)
is treated as the routine case -> INFO.

Real lines used below (verbatim, from the real uploaded file):
  2023-10-07 17:57:59.279,192.168.100.10,10.0.173.77,IDS Alert,Sample log description
  2023-09-15 17:57:59.279,192.168.53.118,10.0.236.67,Firewall Log,Sample log description
  2023-09-22 17:57:59.279,192.168.84.48,10.0.59.73,Access Denied,Sample log description

Run with: python -m pytest tests/test_network_appliance_event_csv_format.py -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

_REAL_APPLIANCE_EVENT_LOG_TEXT = (
    "Timestamp,Source IP,Destination IP,Event Type,Description\n"
    "2023-10-07 17:57:59.279,192.168.100.10,10.0.173.77,IDS Alert,Sample log description\n"
    "2023-09-15 17:57:59.279,192.168.53.118,10.0.236.67,Firewall Log,Sample log description\n"
    "2023-09-22 17:57:59.279,192.168.84.48,10.0.59.73,Access Denied,Sample log description\n"
)


@pytest.fixture
def appliance_event_log_file(tmp_path):
    path = tmp_path / "Network_Security_Appliances_Logs.csv"
    path.write_bytes(_REAL_APPLIANCE_EVENT_LOG_TEXT.encode("utf-8"))
    return str(path)


def test_no_record_is_dropped(appliance_event_log_file):
    result = ingest_file(appliance_event_log_file)
    assert not result.error
    assert len(result.records) == 4  # header + 3 real data rows


def test_data_rows_are_recognized_header_row_is_not(appliance_event_log_file):
    result = ingest_file(appliance_event_log_file)
    data_records = [r for r in result.records if r.format == "network_appliance_event_csv_row"]
    header_records = [r for r in result.records if r.format == "unrecognized"]
    assert len(data_records) == 3
    assert len(header_records) == 1
    assert header_records[0].message.startswith("Timestamp,Source IP")


def test_message_is_a_readable_recombination_not_raw_csv(appliance_event_log_file):
    result = ingest_file(appliance_event_log_file)
    row = next(r for r in result.records if "IDS Alert" in r.message)
    assert row.message == "IDS Alert: 192.168.100.10 -> 10.0.173.77 (Sample log description)"


def test_ids_alert_and_access_denied_get_warn(appliance_event_log_file):
    result = ingest_file(appliance_event_log_file)
    ids_row = next(r for r in result.records if "IDS Alert" in r.message)
    denied_row = next(r for r in result.records if "Access Denied" in r.message)
    assert ids_row.severity.value == "WARN"
    assert denied_row.severity.value == "WARN"


def test_firewall_log_gets_info(appliance_event_log_file):
    result = ingest_file(appliance_event_log_file)
    fw_row = next(r for r in result.records if "Firewall Log" in r.message)
    assert fw_row.severity.value == "INFO"


def test_network_security_csv_row_does_not_collide(tmp_path):
    """network_security_csv_row (US-98) has a plain (no-milliseconds)
    timestamp and 4 fields; network_appliance_event_csv_row (US-105)
    requires milliseconds and has 5 fields. The two shapes must never
    both match the same line -- confirmed here with a real
    network_security_csv_row line (US-98's own format)."""
    path = tmp_path / "network_security_appliances_logs.csv"
    path.write_text(
        "2023-06-25 06:40:23,192.168.1.11,203.0.113.193,ALLOW\n",
        encoding="utf-8",
    )
    result = ingest_file(str(path))
    assert result.records[0].format == "network_security_csv_row"


def test_malformed_line_stays_unrecognized_not_guessed(tmp_path):
    path = tmp_path / "synthetic_appliance_event.csv"
    path.write_text("not a real network appliance event csv line at all\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"
