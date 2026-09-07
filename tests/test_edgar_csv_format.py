"""Tests for edgar_csv_row support (US-101, 2026-09-07), per Gal: he pasted
~100+ real, verbatim EDGAR full-text-search access-log data lines directly
in his request, plus a screenshot of `log20250628.csv` (unzipped from a
real 621,270,582-byte `log20250628.zip`) ingesting as fully UNKNOWN
severity with raw quoted CSV text as the message, asking: "Please open US
to add parsing support in Edgar csv files."

Real, public SEC EDGAR full-text-search access-log dataset shape, confirmed
directly from Gal's own pasted sample: header row is `time,"uri_path"` --
asymmetric quoting even in the HEADER itself (`time` bare, `"uri_path"`
quoted) -- and every real DATA row double-quotes BOTH fields. Timestamp is
ISO8601 with a millisecond fraction and a non-colon-separated numeric UTC
offset (`.fff-ZZZZ`) -- this exactly matches the EXISTING
`_TIMESTAMP_FORMATS` entry already in normalizer.py
(`"%Y-%m-%dT%H:%M:%S.%f%z"`, originally added for US-82 honeypot formats),
so no new timestamp format string was needed.

No severity signal exists in this data at all -- just a timestamp and an
accessed URI path -- same shape as `network_connection_csv_row` (US-95), so
this format stays honestly UNKNOWN throughout.

Real lines used below (verbatim, from Gal's own pasted sample):
  time,"uri_path"
  "2025-06-28T23:59:58.999-0400","/Archives/edgar/data/1174637/0001174637-04-000018.txt"
  "2025-06-28T23:59:58.976-0400","/Archives/edgar/data/1750/000175000025000123/"
  "2025-06-28T23:59:58.912-0400","/cgi-bin/browse-edgar?action=getcompany&CIK=0000320193&type=10-K"

Run with: python -m pytest tests/test_edgar_csv_format.py -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

_REAL_LOG_TEXT = (
    'time,"uri_path"\n'
    '"2025-06-28T23:59:58.999-0400","/Archives/edgar/data/1174637/0001174637-04-000018.txt"\n'
    '"2025-06-28T23:59:58.976-0400","/Archives/edgar/data/1750/000175000025000123/"\n'
    '"2025-06-28T23:59:58.912-0400","/cgi-bin/browse-edgar?action=getcompany&CIK=0000320193&type=10-K"\n'
    '"2025-06-28T23:59:58.845-0400","/Archives/edgar/data/1800/0001800-96-000001.txt"\n'
)


@pytest.fixture
def edgar_csv_log_file(tmp_path):
    path = tmp_path / "log20250628.csv"
    path.write_bytes(_REAL_LOG_TEXT.encode("utf-8"))
    return str(path)


def test_no_record_is_dropped(edgar_csv_log_file):
    result = ingest_file(edgar_csv_log_file)
    assert not result.error
    assert len(result.records) == 5  # header + 4 real data rows


def test_data_rows_recognized_header_is_not(edgar_csv_log_file):
    result = ingest_file(edgar_csv_log_file)
    data_records = [r for r in result.records if r.format == "edgar_csv_row"]
    unrecognized = [r for r in result.records if r.format == "unrecognized"]
    assert len(data_records) == 4
    assert len(unrecognized) == 1
    assert unrecognized[0].message == 'time,"uri_path"'


def test_message_is_a_readable_recombination(edgar_csv_log_file):
    result = ingest_file(edgar_csv_log_file)
    row = next(r for r in result.records if "1174637" in r.message)
    assert row.message == (
        "Accessed /Archives/edgar/data/1174637/0001174637-04-000018.txt"
    )


def test_message_does_not_invent_an_http_method(edgar_csv_log_file):
    # This dataset never captures an HTTP method -- the message must not
    # assert one (e.g. "GET ...") that isn't real captured data.
    result = ingest_file(edgar_csv_log_file)
    data_records = [r for r in result.records if r.format == "edgar_csv_row"]
    assert all("GET" not in r.message and "POST" not in r.message for r in data_records)


def test_timestamp_is_parsed_correctly(edgar_csv_log_file):
    result = ingest_file(edgar_csv_log_file)
    row = next(r for r in result.records if "1174637" in r.message)
    assert "timestamp_fallback" not in row.tags
    assert row.timestamp.year == 2025
    assert row.timestamp.month == 6
    assert row.timestamp.day == 28
    assert row.timestamp.hour == 23
    assert row.timestamp.minute == 59
    assert row.timestamp.second == 58


def test_query_string_uri_path_is_preserved(edgar_csv_log_file):
    result = ingest_file(edgar_csv_log_file)
    row = next(r for r in result.records if "CIK=0000320193" in r.message)
    assert row.message == (
        "Accessed /cgi-bin/browse-edgar?action=getcompany&CIK=0000320193&type=10-K"
    )


def test_directory_style_uri_path_is_preserved(edgar_csv_log_file):
    result = ingest_file(edgar_csv_log_file)
    row = next(r for r in result.records if "000175000025000123" in r.message)
    assert row.message == "Accessed /Archives/edgar/data/1750/000175000025000123/"


def test_severity_stays_honestly_unknown_not_guessed(edgar_csv_log_file):
    # No severity signal exists in this data at all -- confirming it stays
    # UNKNOWN, not silently defaulted to something misleading like INFO.
    result = ingest_file(edgar_csv_log_file)
    data_records = [r for r in result.records if r.format == "edgar_csv_row"]
    assert len(data_records) == 4
    assert all(r.severity.value == "UNKNOWN" for r in data_records)


def test_a_line_with_an_unquoted_timestamp_stays_unrecognized_not_guessed(tmp_path):
    # Defensive: the header's own asymmetric quoting (`time` bare) must
    # never accidentally match the data-row shape (both fields quoted).
    path = tmp_path / "synthetic_edgar_bad.csv"
    path.write_text(
        '2025-06-28T23:59:58.999-0400,"/Archives/edgar/data/1/1.txt"\n',
        encoding="utf-8",
    )
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"


def test_malformed_line_stays_unrecognized_not_guessed(tmp_path):
    path = tmp_path / "synthetic_edgar_malformed.txt"
    path.write_text("not a real edgar csv line at all\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"
