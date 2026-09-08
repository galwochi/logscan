"""Tests for dns_query_csv_row support (US-103, 2026-09-08), per Gal: real
`DNS_Logs_logs.csv`, `Server_Logs_logs.csv`, and `router_log_log.csv`
uploads plus a fresh logscan.log and a Log Explorer screenshot showing
rows at UNKNOWN/N-A severity with raw CSV text as the message, asking:
"Please open US to add support in dns_Logs_logs log format and the other
attached log files".

Confirmed directly (ingest_file() against all 3 real files before
writing anything): `router_log_log.csv` ALREADY matches
`network_connection_csv_row` (US-95) exactly -- 104/105 lines recognized,
only its header stays unrecognized -- no code change needed for that
file, so it has no test file of its own here (see
test_network_connection_csv_format.py, already covers this exact
format).

`DNS_Logs_logs.csv` is one of the two genuine new gaps: 100% unrecognized
(51/51 lines, including the header) before this fix. Real shape,
confirmed against the complete file (50 real data lines, 0 exceptions):
`Timestamp,DomainName,QueryType,ResponseIP`. `QueryType` is a real,
closed set in this sample: exactly A/AAAA/CNAME/MX, 0 other values --
left generic (not hardcoded) since a real DNS query log can legitimately
use other standard record types (NS/TXT/SOA/PTR/SRV/etc.), and this
file's own cross-format collision sweep (this test file run together
with every other CSV format's test file) found no collision risk from
leaving it open. No severity signal exists in this data -- DNS
resolution metadata, not an error/warning indicator -- so this format
stays honestly UNKNOWN throughout.

(`Server_Logs_logs.csv`, the other genuine new gap in this same US, is
covered by its own tests/test_server_log_csv_format.py.)

Real lines used below (verbatim, from the complete uploaded file):
  Timestamp,DomainName,QueryType,ResponseIP
  2023-11-10 11:32:16,example12.com,MX,203.0.113.207
  2023-11-05 01:07:27,example12.com,CNAME,203.0.113.202
  2023-11-06 12:57:20,example15.com,A,203.0.113.5

Run with: python -m pytest tests/test_dns_query_csv_format.py -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

_REAL_LOG_TEXT = (
    "Timestamp,DomainName,QueryType,ResponseIP\n"
    "2023-11-10 11:32:16,example12.com,MX,203.0.113.207\n"
    "2023-11-05 01:07:27,example12.com,CNAME,203.0.113.202\n"
    "2023-11-06 12:57:20,example15.com,A,203.0.113.5\n"
)


@pytest.fixture
def dns_query_log_file(tmp_path):
    path = tmp_path / "DNS_Logs_logs.csv"
    path.write_bytes(_REAL_LOG_TEXT.encode("utf-8"))
    return str(path)


def test_no_record_is_dropped(dns_query_log_file):
    result = ingest_file(dns_query_log_file)
    assert not result.error
    assert len(result.records) == 4  # header + 3 real data rows


def test_data_rows_recognized_header_is_not(dns_query_log_file):
    result = ingest_file(dns_query_log_file)
    data_records = [r for r in result.records if r.format == "dns_query_csv_row"]
    unrecognized = [r for r in result.records if r.format == "unrecognized"]
    assert len(data_records) == 3
    assert len(unrecognized) == 1
    assert unrecognized[0].message == "Timestamp,DomainName,QueryType,ResponseIP"


def test_message_is_a_readable_recombination(dns_query_log_file):
    result = ingest_file(dns_query_log_file)
    row = next(r for r in result.records if r.format == "dns_query_csv_row" and "CNAME" in r.message)
    assert row.message == "CNAME query for example12.com -> 203.0.113.202"


def test_severity_stays_honestly_unknown_not_guessed(dns_query_log_file):
    # No severity signal exists in this data at all -- confirming it
    # stays UNKNOWN, not silently defaulted to something misleading.
    result = ingest_file(dns_query_log_file)
    data_records = [r for r in result.records if r.format == "dns_query_csv_row"]
    assert len(data_records) == 3
    assert all(r.severity.value == "UNKNOWN" for r in data_records)


def test_all_four_real_query_types_are_recognized(tmp_path):
    path = tmp_path / "synthetic_query_types.csv"
    path.write_text(
        "Timestamp,DomainName,QueryType,ResponseIP\n"
        "2023-11-01 00:00:00,example1.com,A,203.0.113.1\n"
        "2023-11-01 00:00:01,example1.com,AAAA,203.0.113.2\n"
        "2023-11-01 00:00:02,example1.com,CNAME,203.0.113.3\n"
        "2023-11-01 00:00:03,example1.com,MX,203.0.113.4\n",
        encoding="utf-8",
    )
    result = ingest_file(str(path))
    data_records = [r for r in result.records if r.format == "dns_query_csv_row"]
    assert len(data_records) == 4


def test_a_query_type_outside_the_sample_set_is_still_recognized(tmp_path):
    # QueryType is deliberately left generic (not tightened to a closed
    # enum) -- a real DNS query log can legitimately log other standard
    # record types this sample never happened to include (e.g. TXT/NS).
    path = tmp_path / "synthetic_other_query_type.csv"
    path.write_text(
        "Timestamp,DomainName,QueryType,ResponseIP\n"
        "2023-11-01 00:00:00,example1.com,TXT,203.0.113.1\n",
        encoding="utf-8",
    )
    result = ingest_file(str(path))
    data_records = [r for r in result.records if r.format == "dns_query_csv_row"]
    assert len(data_records) == 1


def test_malformed_line_stays_unrecognized_not_guessed(tmp_path):
    path = tmp_path / "synthetic_malformed.txt"
    path.write_text("not a real dns query csv line at all\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"


def test_a_line_missing_its_timestamp_stays_unrecognized_not_guessed(tmp_path):
    path = tmp_path / "synthetic_no_timestamp.csv"
    path.write_text("example12.com,MX,203.0.113.207\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"


def test_a_non_ip_response_field_stays_unrecognized_not_guessed(tmp_path):
    # response_ip is tightened to [\d.]+ -- a row whose 4th field isn't
    # IP-shaped must not be force-matched.
    path = tmp_path / "synthetic_bad_response.csv"
    path.write_text(
        "Timestamp,DomainName,QueryType,ResponseIP\n"
        "2023-11-01 00:00:00,example1.com,A,not-an-ip\n",
        encoding="utf-8",
    )
    result = ingest_file(str(path))
    assert result.records[0].format == "unrecognized"
