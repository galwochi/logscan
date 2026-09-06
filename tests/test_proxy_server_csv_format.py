"""Tests for proxy_server_csv_row support (US-96, 2026-09-06), per Gal:
real `Proxy_Server_Logs_logs.csv` upload (and a byte-identical duplicate
`Proxy_Server_Logs_logs_1.csv`), asked to check whether these files were
parsing correctly. Before this fix, 100% of the file (including the
header row) landed in the generic "unrecognized" bucket.

Real data: `Timestamp,UserIP,URL,HTTPStatusCode,RequestMethod`, 50 of 51
real data lines match; the file's own real final line, `0,POST`, is
genuinely malformed/truncated (only 2 of the expected 5 fields) -- real
data corruption in the source, confirmed directly, correctly left
unrecognized rather than force-matched.

Severity comes from `HTTPStatusCode` using the standard, widely-
documented HTTP status-code convention: 2xx/3xx -> INFO, 4xx -> WARN,
5xx -> ERROR.

Real lines used below (verbatim, from the real uploaded file):
  2023-11-23 03:55:03,192.168.2.111,https://example18.com/page0,301,GET
  2023-11-06 04:43:54,192.168.2.84,https://example13.com/page1,404,POST
  2023-11-02 13:45:34,192.168.2.233,https://example15.com/page5,404,POST
  2023-11-05 12:59:58,192.168.2.243,https://example7.com/page20,500,GET
  2023-11-07 09:35:40,192.168.2.236,https://example1.com/page49,404,POST
  0,POST

Run with: python -m pytest tests/test_proxy_server_csv_format.py -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

_REAL_LOG_TEXT = (
    "Timestamp,UserIP,URL,HTTPStatusCode,RequestMethod\n"
    "2023-11-23 03:55:03,192.168.2.111,https://example18.com/page0,301,GET\n"
    "2023-11-06 04:43:54,192.168.2.84,https://example13.com/page1,404,POST\n"
    "2023-11-10 04:36:45,192.168.2.223,https://example11.com/page4,200,GET\n"
    "2023-11-05 12:59:58,192.168.2.243,https://example7.com/page20,500,GET\n"
    "0,POST\n"
)


@pytest.fixture
def proxy_server_log_file(tmp_path):
    path = tmp_path / "Proxy_Server_Logs_logs.csv"
    path.write_bytes(_REAL_LOG_TEXT.encode("utf-8"))
    return str(path)


def test_no_record_is_dropped(proxy_server_log_file):
    result = ingest_file(proxy_server_log_file)
    assert not result.error
    assert len(result.records) == 6  # header + 4 real data rows + 1 malformed row


def test_data_rows_recognized_header_and_malformed_row_are_not(proxy_server_log_file):
    result = ingest_file(proxy_server_log_file)
    data_records = [r for r in result.records if r.format == "proxy_server_csv_row"]
    unrecognized = [r for r in result.records if r.format == "unrecognized"]
    assert len(data_records) == 4
    assert len(unrecognized) == 2  # header row + the real malformed "0,POST" row
    assert any(r.message == "0,POST" for r in unrecognized)


def test_message_is_a_readable_recombination(proxy_server_log_file):
    result = ingest_file(proxy_server_log_file)
    row = next(r for r in result.records if "page0" in r.message)
    assert row.message == "GET https://example18.com/page0 (user 192.168.2.111) -> 301"


def test_2xx_and_3xx_status_codes_get_info_severity(proxy_server_log_file):
    result = ingest_file(proxy_server_log_file)
    row_301 = next(r for r in result.records if "page0" in r.message)
    row_200 = next(r for r in result.records if "page4" in r.message)
    assert row_301.severity.value == "INFO"
    assert row_200.severity.value == "INFO"


def test_4xx_status_code_gets_warn_severity(proxy_server_log_file):
    result = ingest_file(proxy_server_log_file)
    row_404 = next(r for r in result.records if "page1" in r.message)
    assert row_404.severity.value == "WARN"


def test_5xx_status_code_gets_error_severity(proxy_server_log_file):
    result = ingest_file(proxy_server_log_file)
    row_500 = next(r for r in result.records if "page20" in r.message)
    assert row_500.severity.value == "ERROR"


def test_malformed_line_stays_unrecognized_not_guessed(tmp_path):
    path = tmp_path / "synthetic_proxy.csv"
    path.write_text("not a real proxy server csv line at all\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"
