"""Tests for zeek_app_stats_data_row (US-74, added 2026-09-01).

Gal: "Please open new US to add support for logs format parsing of
severities of app_stats.log and http.log" -- a Log Explorer screenshot
(v4.9.115) showing UNKNOWN/N-A/trace/error severity rows sourced from
app_stats.log/http.log. http.log turned out to already be fully
supported (zeek_http_data_row, US-63) -- app_stats.log had no parser at
all. Real line below is excerpted verbatim from Gal's own real
app_stats.log/app_stats1.log upload (identical content, a genuine Zeek/
Bro 2.2 `misc/app-stats` script capture).

Run with: python -m pytest tests/test_zeek_app_stats_log_format.py -v
"""
from logscan_desktop_app.ingest_pipeline import ingest_file

# app_stats.log's real #fields/#types header, plus its one real data row.
_APP_STATS_LOG = (
    "#separator \\x09\n"
    "#set_separator\t,\n"
    "#empty_field\t(empty)\n"
    "#unset_field\t-\n"
    "#path\tapp_stats\n"
    "#open\t2014-04-03-09-49-33\n"
    "#fields\tts\tts_delta\tapp\tuniq_hosts\thits\tbytes\n"
    "#types\ttime\tinterval\tstring\tcount\tcount\tcount\n"
    "1329589719.828719\t900.000000\tgoogle\t1\t1\t11330\n"
    "#close\t2014-04-03-09-49-33\n"
)


def _ingest(tmp_path, name, content):
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return ingest_file(str(path))


def test_app_stats_data_row_matches_its_own_format(tmp_path):
    result = _ingest(tmp_path, "app_stats.log", _APP_STATS_LOG)
    data_rows = [r for r in result.records if r.format == "zeek_app_stats_data_row"]
    assert len(data_rows) == 1


def test_app_stats_always_gets_info_severity(tmp_path):
    result = _ingest(tmp_path, "app_stats.log", _APP_STATS_LOG)
    data_rows = [r for r in result.records if r.format == "zeek_app_stats_data_row"]
    assert data_rows[0].severity.value == "INFO"


def test_app_stats_message_shows_app_and_counts(tmp_path):
    result = _ingest(tmp_path, "app_stats.log", _APP_STATS_LOG)
    data_rows = [r for r in result.records if r.format == "zeek_app_stats_data_row"]
    msg = data_rows[0].message
    assert "google" in msg
    assert "11330" in msg


def test_app_stats_meta_lines_still_match_generic_meta_line_pattern(tmp_path):
    # app_stats.log uses the same #separator/#fields/... header/footer
    # framework as every other Zeek log type here -- already handled by
    # the existing generic zeek_modbus_meta_line pattern (US-27),
    # regardless of #path value. Confirms this fix didn't need to touch
    # that.
    result = _ingest(tmp_path, "app_stats.log", _APP_STATS_LOG)
    meta_rows = [r for r in result.records if r.format == "zeek_modbus_meta_line"]
    assert len(meta_rows) == 9
