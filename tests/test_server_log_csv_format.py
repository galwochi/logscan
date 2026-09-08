"""Tests for server_log_csv_row support (US-103, 2026-09-08), per Gal:
real `DNS_Logs_logs.csv`, `Server_Logs_logs.csv`, and `router_log_log.csv`
uploads plus a fresh logscan.log and a Log Explorer screenshot showing
rows at UNKNOWN/N-A severity with raw CSV text as the message, asking:
"Please open US to add support in dns_Logs_logs log format and the other
attached log files".

(`router_log_log.csv` already matched `network_connection_csv_row`
(US-95) with no code change needed, and `DNS_Logs_logs.csv` -- the other
genuine new gap in this same US -- is covered by its own
tests/test_dns_query_csv_format.py; see that file's docstring for the
full investigation writeup.)

`Server_Logs_logs.csv` is this US's second genuine new gap: 100%
unrecognized (51/51 lines, including the header) before this fix. Real
shape, confirmed against the complete file (50 real data lines, 0
exceptions): `Timestamp,Server,LogMessage`. `Server` is a real, small,
closed set in this sample (`Server1`-`Server5`) -- and, unlike most other
CSV formats' generic fields, it had to be TIGHTENED to `Server` followed
by digits after a real collision was caught during this format's own cross-format
collision sweep: with `server` left fully generic (`[^,]+`), this
format's own trailing free-text `message` (`.*`) swallowed OTHER,
unrelated formats' deliberately-malformed negative-test lines --
`authentication_log_csv_row`'s (US-85) own `...,User1,Fingerprint,
Success` line and `syslog_csv_row`'s (US-99) own `...,10.0.0.1,Local0,
Weird,some message` line, both meant to stay unrecognized. See this
format's own comment in `_vendored_parsers.py` for the full writeup.
This sample's `LogMessage` values are all synthetic placeholder text
(`Log message N`, 50 distinct values, no error/warning/info keyword
anywhere) -- genuinely no severity signal exists in this data, so
severity stays honestly UNKNOWN.

Real lines used below (verbatim, from the complete uploaded file):
  Timestamp,Server,LogMessage
  2023-11-25 03:12:26,Server2,Log message 0
  2023-11-15 00:29:33,Server4,Log message 1
  2023-11-29 19:08:17,Server2,Log message 2

Run with: python -m pytest tests/test_server_log_csv_format.py -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

_REAL_LOG_TEXT = (
    "Timestamp,Server,LogMessage\n"
    "2023-11-25 03:12:26,Server2,Log message 0\n"
    "2023-11-15 00:29:33,Server4,Log message 1\n"
    "2023-11-29 19:08:17,Server2,Log message 2\n"
)


@pytest.fixture
def server_log_file(tmp_path):
    path = tmp_path / "Server_Logs_logs.csv"
    path.write_bytes(_REAL_LOG_TEXT.encode("utf-8"))
    return str(path)


def test_no_record_is_dropped(server_log_file):
    result = ingest_file(server_log_file)
    assert not result.error
    assert len(result.records) == 4  # header + 3 real data rows


def test_data_rows_recognized_header_is_not(server_log_file):
    result = ingest_file(server_log_file)
    data_records = [r for r in result.records if r.format == "server_log_csv_row"]
    unrecognized = [r for r in result.records if r.format == "unrecognized"]
    assert len(data_records) == 3
    assert len(unrecognized) == 1
    assert unrecognized[0].message == "Timestamp,Server,LogMessage"


def test_message_is_a_readable_recombination_with_server_prefix(server_log_file):
    result = ingest_file(server_log_file)
    row = next(r for r in result.records if r.format == "server_log_csv_row" and "message 1" in r.message)
    assert row.message == "[Server4] Log message 1"


def test_severity_stays_honestly_unknown_not_guessed(server_log_file):
    # No severity signal exists in this data at all (LogMessage is
    # synthetic placeholder text with no severity keyword) -- confirming
    # it stays UNKNOWN, not silently defaulted to something misleading.
    result = ingest_file(server_log_file)
    data_records = [r for r in result.records if r.format == "server_log_csv_row"]
    assert len(data_records) == 3
    assert all(r.severity.value == "UNKNOWN" for r in data_records)


def test_a_hostname_outside_the_closed_set_stays_unrecognized_not_guessed(tmp_path):
    # Regression guard for the real collision this closed pattern fixes
    # (see this format's own comment in _vendored_parsers.py): `server`
    # is tightened to `Server\d+`, the real evidenced closed set, so a
    # hostname of a different shape (e.g. a real production export using
    # a different naming convention) must NOT be force-matched -- that
    # would need its own future evidence-based extension, not a guess now.
    path = tmp_path / "synthetic_other_server.csv"
    path.write_text(
        "Timestamp,Server,LogMessage\n"
        "2023-11-01 00:00:00,web-prod-07,Connection accepted\n",
        encoding="utf-8",
    )
    result = ingest_file(str(path))
    data_records = [r for r in result.records if r.format == "server_log_csv_row"]
    assert len(data_records) == 0


def test_does_not_swallow_an_authentication_log_negative_test_line(tmp_path):
    # The exact real collision caught while verifying this format:
    # authentication_log_csv_row's own deliberately-malformed line (an
    # auth_method/status combination outside ITS closed enum) must stay
    # unrecognized overall, not get claimed by this format instead.
    path = tmp_path / "synthetic_auth_like.csv"
    path.write_text("2023-11-24 17:49:23,User1,Fingerprint,Success\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"


def test_does_not_swallow_a_syslog_negative_test_line(tmp_path):
    # The other real collision caught while verifying this format:
    # syslog_csv_row's own deliberately-malformed line (an invalid
    # severity word) must stay unrecognized overall, not get claimed by
    # this format instead.
    path = tmp_path / "synthetic_syslog_like.csv"
    path.write_text(
        "2023-11-21 15:47:41,10.0.0.1,Local0,Weird,some message\n",
        encoding="utf-8",
    )
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"


def test_a_message_containing_a_real_severity_word_is_still_captured_verbatim(tmp_path):
    # This format's LogMessage field is genuine free text -- if a real
    # export uses this shape with actual error/warning text (unlike this
    # sample's synthetic placeholders), that text must still come through
    # correctly in the Message column, even though severity itself stays
    # UNKNOWN (no severity-derivation rule exists for this format -- see
    # this file's own module docstring for why that's a deliberate,
    # evidence-based choice, not an oversight).
    path = tmp_path / "synthetic_real_looking_message.csv"
    path.write_text(
        "Timestamp,Server,LogMessage\n"
        "2023-11-01 00:00:00,Server1,Disk usage critical on /var\n",
        encoding="utf-8",
    )
    result = ingest_file(str(path))
    row = next(r for r in result.records if r.format == "server_log_csv_row")
    assert row.message == "[Server1] Disk usage critical on /var"
    assert row.severity.value == "UNKNOWN"


def test_malformed_line_stays_unrecognized_not_guessed(tmp_path):
    path = tmp_path / "synthetic_malformed.txt"
    path.write_text("not a real server log csv line at all\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"


def test_a_line_missing_its_timestamp_stays_unrecognized_not_guessed(tmp_path):
    path = tmp_path / "synthetic_no_timestamp.csv"
    path.write_text("Server2,Log message 0\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"
