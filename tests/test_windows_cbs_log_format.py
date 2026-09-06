"""Tests for windows_cbs_log_row support (US-93, 2026-09-06), per Gal:
real `Windows_2k.log` upload plus 2 Log Explorer screenshots of v4.9.140
showing every row landing at Severity: N/A with an inferred/fallback
timestamp instead of the real one embedded in each line, then directly:
"Please open US to add support in windows.log files."

Real data: Gal's complete uploaded `Windows_2k.log` is 2,000 real lines
from the public loghub Windows_2k dataset (a Windows CBS/component-based-
servicing log). All 2,000 of 2,000 lines match
`<timestamp>, <level>    <component>    <message>` -- 0 exceptions.

<level> is literally "Info" in all 2,000 real lines (this specific
capture never emits Error/Warning), but the regex captures any word here
(not a hardcoded "Info") since the same underlying Windows CBS log source
can emit other levels in other captures -- confirmed via a second, real
CBS.log from Gal's own machine (already on file in this project from
2026-08-09), same shape, same format. <component> is CBS (1,973 of 2,000
lines) or CSI (27 of 2,000) in this sample; not treated as a fixed enum
either.

Real lines used below (verbatim, from the real uploaded file):
  2016-09-28 04:30:30, Info                  CBS    Loaded Servicing Stack v6.1.7601.23505 with Core: C:\\Windows\\winsxs\\amd64_microsoft-windows-servicingstack_31bf3856ad364e35_6.1.7601.23505_none_681aa442f6fed7f0\\cbscore.dll
  2016-09-28 04:30:31, Info                  CSI    00000001@2016/9/27:20:30:31.455 WcpInitialize (wcp.dll version 0.0.0.6) called (stack @0x7fed806eb5d @0x7fef9fb9b6d @0x7fef9f8358f @0xff83e97c @0xff83d799 @0xff83db2f)
  2016-09-29 02:04:40, Info                  CBS    Read out cached package applicability for package: Package_for_KB2928120~31bf3856ad364e35~amd64~~6.1.1.2, ApplicableState: 0, CurrentState:0

Run with: python -m pytest tests/ -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

_REAL_LOG_TEXT = (
    "2016-09-28 04:30:30, Info                  CBS    Loaded Servicing Stack "
    "v6.1.7601.23505 with Core: C:\\Windows\\winsxs\\amd64_microsoft-windows-"
    "servicingstack_31bf3856ad364e35_6.1.7601.23505_none_681aa442f6fed7f0\\cbscore.dll\n"
    "2016-09-28 04:30:31, Info                  CSI    00000001@2016/9/27:20:30:31.455 "
    "WcpInitialize (wcp.dll version 0.0.0.6) called (stack @0x7fed806eb5d "
    "@0x7fef9fb9b6d @0x7fef9f8358f @0xff83e97c @0xff83d799 @0xff83db2f)\n"
    "2016-09-29 02:04:40, Info                  CBS    Read out cached package "
    "applicability for package: Package_for_KB2928120~31bf3856ad364e35~amd64~~6.1.1.2, "
    "ApplicableState: 0, CurrentState:0\n"
)


@pytest.fixture
def windows_cbs_log_file(tmp_path):
    path = tmp_path / "Windows_2k.log"
    path.write_bytes(_REAL_LOG_TEXT.encode("utf-8"))
    return str(path)


def test_no_record_is_dropped(windows_cbs_log_file):
    result = ingest_file(windows_cbs_log_file)
    assert not result.error
    assert len(result.records) == 3


def test_all_rows_are_recognized(windows_cbs_log_file):
    result = ingest_file(windows_cbs_log_file)
    data_records = [r for r in result.records if r.format == "windows_cbs_log_row"]
    assert len(data_records) == 3


def test_info_level_maps_to_info_severity(windows_cbs_log_file):
    result = ingest_file(windows_cbs_log_file)
    row = next(
        r for r in result.records
        if r.format == "windows_cbs_log_row" and "Loaded Servicing Stack" in r.message
    )
    assert row.severity.value == "INFO"


def test_message_keeps_component_prefix_not_dropped(windows_cbs_log_file):
    result = ingest_file(windows_cbs_log_file)
    row = next(
        r for r in result.records
        if r.format == "windows_cbs_log_row" and "Loaded Servicing Stack" in r.message
    )
    assert row.message == (
        "[CBS] Loaded Servicing Stack v6.1.7601.23505 with Core: "
        "C:\\Windows\\winsxs\\amd64_microsoft-windows-servicingstack_"
        "31bf3856ad364e35_6.1.7601.23505_none_681aa442f6fed7f0\\cbscore.dll"
    )


def test_real_timestamp_is_parsed_not_the_embedded_csi_sub_timestamp(windows_cbs_log_file):
    # The CSI line's MESSAGE contains its own embedded, different-looking
    # timestamp ("2016/9/27:20:30:31.455") -- this must never be picked up
    # in place of the record's real leading timestamp
    # ("2016-09-28 04:30:31").
    result = ingest_file(windows_cbs_log_file)
    row = next(
        r for r in result.records
        if r.format == "windows_cbs_log_row" and "WcpInitialize" in r.message
    )
    assert "timestamp_fallback" not in row.tags
    assert row.timestamp is not None
    assert row.timestamp.year == 2016
    assert row.timestamp.month == 9
    assert row.timestamp.day == 28
    assert row.timestamp.hour == 4
    assert row.timestamp.minute == 30
    assert row.timestamp.second == 31


def test_message_with_embedded_comma_is_not_split_or_truncated(windows_cbs_log_file):
    # Real line whose message itself contains a comma
    # ("...6.1.1.2, ApplicableState: 0, CurrentState:0") -- must not be
    # mistaken for a field separator and truncated.
    result = ingest_file(windows_cbs_log_file)
    row = next(
        r for r in result.records
        if r.format == "windows_cbs_log_row" and "KB2928120" in r.message
    )
    assert row.message.endswith("ApplicableState: 0, CurrentState:0")


def test_file_is_no_longer_100_percent_reference_file_tagged(windows_cbs_log_file):
    result = ingest_file(windows_cbs_log_file)
    assert not any("reference_file" in r.tags for r in result.records)


def test_malformed_line_stays_unrecognized_not_guessed(tmp_path):
    path = tmp_path / "synthetic_windows_cbs.log"
    path.write_text("not a real windows cbs line at all\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"
