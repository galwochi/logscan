"""Tests for cloud_based_services_csv_row support (US-102, 2026-09-07),
per Gal: real `CloudBased_Services_logs.csv` and `cloud_service_log.csv`
uploads plus a fresh logscan.log and a screenshot of Log Explorer showing
`Cloud-Based_Services_logs.csv` rows at N/A severity with raw CSV text as
the message, asking: "Please open US to add support in
cloud_based_services_logs logs formats".

Confirmed directly (ingest_file() against BOTH real files before writing
anything): `cloud_service_log.csv` ALREADY matches `network_connection_
csv_row` (US-95) exactly -- 98/99 lines recognized, only its header stays
unrecognized -- no code change needed for that file, so it has no test
file of its own here (see test_network_connection_csv_format.py, already
covers this exact format).

`CloudBased_Services_logs.csv` is the genuine new gap: 100% unrecognized
(52/52 lines, including the header) before this fix. Real shape,
confirmed against the complete file (51 real data lines, 1 genuinely
malformed/truncated trailing line): `Timestamp,ServiceName,User,
Operation`. `Operation` is a real, closed set in this sample: exactly
READ/WRITE/DELETE, 0 other values -- tightened to that closed enum (not
left open) after a real collision was caught during verification: with
`operation` left open, this format's permissive `service_name`/`user`
fields also matched `authentication_log_csv_row`'s (US-85) own
deliberately-malformed negative-test lines. No severity signal exists in
this data -- just a service/user/operation audit-log row, same shape as
`network_connection_csv_row` (US-95) -- so this format stays honestly
UNKNOWN throughout.

Real lines used below (verbatim, from the complete uploaded file):
  Timestamp,ServiceName,User,Operation
  2023-11-21 19:27:22,Service1,User5,DELETE
  2023-11-08 16:08:09,Service2,User9,WRITE
  2023-11-15 09:03:36,Service3,User9,READ

Run with: python -m pytest tests/test_cloud_based_services_csv_format.py -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

_REAL_LOG_TEXT = (
    "Timestamp,ServiceName,User,Operation\n"
    "2023-11-21 19:27:22,Service1,User5,DELETE\n"
    "2023-11-08 16:08:09,Service2,User9,WRITE\n"
    "2023-11-15 09:03:36,Service3,User9,READ\n"
)


@pytest.fixture
def cloud_based_services_log_file(tmp_path):
    path = tmp_path / "CloudBased_Services_logs.csv"
    path.write_bytes(_REAL_LOG_TEXT.encode("utf-8"))
    return str(path)


def test_no_record_is_dropped(cloud_based_services_log_file):
    result = ingest_file(cloud_based_services_log_file)
    assert not result.error
    assert len(result.records) == 4  # header + 3 real data rows


def test_data_rows_recognized_header_is_not(cloud_based_services_log_file):
    result = ingest_file(cloud_based_services_log_file)
    data_records = [r for r in result.records if r.format == "cloud_based_services_csv_row"]
    unrecognized = [r for r in result.records if r.format == "unrecognized"]
    assert len(data_records) == 3
    assert len(unrecognized) == 1
    assert unrecognized[0].message == "Timestamp,ServiceName,User,Operation"


def test_message_is_a_readable_recombination(cloud_based_services_log_file):
    result = ingest_file(cloud_based_services_log_file)
    row = next(r for r in result.records if r.format == "cloud_based_services_csv_row" and "User5" in r.message)
    assert row.message == "User5 DELETE on Service1"


def test_severity_stays_honestly_unknown_not_guessed(cloud_based_services_log_file):
    # No severity signal exists in this data at all -- confirming it
    # stays UNKNOWN, not silently defaulted to something misleading.
    result = ingest_file(cloud_based_services_log_file)
    data_records = [r for r in result.records if r.format == "cloud_based_services_csv_row"]
    assert len(data_records) == 3
    assert all(r.severity.value == "UNKNOWN" for r in data_records)


def test_read_write_delete_all_recognized(tmp_path):
    path = tmp_path / "synthetic_ops.csv"
    path.write_text(
        "Timestamp,ServiceName,User,Operation\n"
        "2023-11-01 00:00:00,Service1,User1,READ\n"
        "2023-11-01 00:00:01,Service1,User1,WRITE\n"
        "2023-11-01 00:00:02,Service1,User1,DELETE\n",
        encoding="utf-8",
    )
    result = ingest_file(str(path))
    data_records = [r for r in result.records if r.format == "cloud_based_services_csv_row"]
    assert len(data_records) == 3


def test_an_operation_outside_the_closed_set_stays_unrecognized_not_guessed(tmp_path):
    # Regression guard for the real collision this closed enum fixes: an
    # operation value outside READ/WRITE/DELETE (e.g. an authentication
    # log's own "Success"/"Failure" status) must NOT be swallowed by this
    # format.
    path = tmp_path / "synthetic_bad_operation.csv"
    path.write_text(
        "Timestamp,ServiceName,User,Operation\n"
        "2023-11-01 00:00:00,Service1,User1,UPDATE\n",
        encoding="utf-8",
    )
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"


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


def test_malformed_line_stays_unrecognized_not_guessed(tmp_path):
    path = tmp_path / "synthetic_malformed.txt"
    path.write_text("not a real cloud based services csv line at all\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"


def test_a_line_missing_its_timestamp_stays_unrecognized_not_guessed(tmp_path):
    # Mirrors the real uploaded file's own genuinely malformed trailing
    # line ("ervice3,User9,READ" -- missing its timestamp and the first
    # few characters of "Service3") -- confirms it stays unrecognized
    # rather than being force-matched.
    path = tmp_path / "synthetic_truncated.csv"
    path.write_text("ervice3,User9,READ\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"
