"""Tests for Zeek/Bro loaded_scripts.log severity support, opened
2026-08-31 per Gal ("Please add US to add support in loaded_scripts.log
files") -- Log Explorer screenshot showing real loaded_scripts.log rows
(script paths under /usr/local/Cellar/bro/2.2/share/bro/...) all stuck
at UNKNOWN severity.

Real data: Gal uploaded loaded_scripts.log, a COMPLETE real Bro 2.2
loaded_scripts capture, 259 total lines -- 9 real "#"-prefixed
header/footer meta lines (Zeek's own self-describing TSV framing,
already handled by zeek_modbus_meta_line since US-27/US-68 -- it
matches any of the 9 known directive keywords regardless of the
`#path` value) plus 250 real data rows, each a single bare (optionally
2/4/6/8/10-space-indented) absolute path ending in `.bro`. Verified via
grep against the full file: 0 blank lines, 0 non-`.bro` data rows, 0
tabs in any data row, 0 odd-numbered indentation depths.

Real lines used below (verbatim, from the uploaded file):
  Lines 1-8: the real header block.
  Line 9:  /usr/local/Cellar/bro/2.2/share/bro/base/init-bare.bro           (depth 0)
  Line 10:   /usr/local/Cellar/bro/2.2/share/bro/base/bif/const.bif.bro     (depth 1)
  Line 16:   /usr/local/Cellar/bro/2.2/share/bro/base/bif/plugins/__load__.bro (depth 1)
  Line 17:     /usr/local/Cellar/bro/2.2/share/bro/base/bif/plugins/Bro_ARP.events.bif.bro (depth 2)
  Line 259: the real "#close" footer line.

Run with: python -m pytest tests/ -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

_REAL_HEADER = """\
#separator \\x09
#set_separator\t,
#empty_field\t(empty)
#unset_field\t-
#path\tloaded_scripts
#open\t2014-04-03-10-13-08
#fields\tname
#types\tstring
"""

_REAL_DATA_ROWS = (
    "/usr/local/Cellar/bro/2.2/share/bro/base/init-bare.bro\n"
    "  /usr/local/Cellar/bro/2.2/share/bro/base/bif/const.bif.bro\n"
    "  /usr/local/Cellar/bro/2.2/share/bro/base/bif/plugins/__load__.bro\n"
    "    /usr/local/Cellar/bro/2.2/share/bro/base/bif/plugins/Bro_ARP.events.bif.bro\n"
    "/usr/local/Cellar/bro/2.2/share/bro/base/init-default.bro\n"
    "/usr/local/Cellar/bro/2.2/share/bro/site/local.bro\n"
    "  /usr/local/Cellar/bro/2.2/share/bro/policy/misc/loaded-scripts.bro\n"
)

_REAL_FOOTER = "#close\t2014-04-03-10-13-08\n"

_REAL_LOG_TEXT = _REAL_HEADER + _REAL_DATA_ROWS + _REAL_FOOTER


@pytest.fixture
def loaded_scripts_log_file(tmp_path):
    path = tmp_path / "loaded_scripts.log"
    path.write_text(_REAL_LOG_TEXT, encoding="utf-8")
    return str(path)


def test_no_record_is_dropped(loaded_scripts_log_file):
    result = ingest_file(loaded_scripts_log_file)
    assert not result.error
    assert len(result.records) == len(_REAL_LOG_TEXT.splitlines())


def test_header_and_footer_meta_lines_are_recognized(loaded_scripts_log_file):
    # Already handled since US-27/US-68 -- zeek_modbus_meta_line matches
    # any of the 9 known directive keywords regardless of `#path`'s
    # value, so loaded_scripts.log's header/footer were never the gap.
    result = ingest_file(loaded_scripts_log_file)
    meta_records = [r for r in result.records if r.format == "zeek_modbus_meta_line"]
    assert len(meta_records) == 9


def test_meta_lines_stay_honestly_unknown(loaded_scripts_log_file):
    result = ingest_file(loaded_scripts_log_file)
    meta_records = [r for r in result.records if r.format == "zeek_modbus_meta_line"]
    assert all(r.severity.value == "UNKNOWN" for r in meta_records)


def test_data_rows_are_recognized(loaded_scripts_log_file):
    result = ingest_file(loaded_scripts_log_file)
    data_records = [r for r in result.records if r.format == "zeek_loaded_scripts_data_row"]
    assert len(data_records) == 7


def test_data_rows_get_info_severity_not_unknown(loaded_scripts_log_file):
    # This is the actual bug Gal's screenshot showed -- every real
    # script-load row stuck at UNKNOWN.
    result = ingest_file(loaded_scripts_log_file)
    data_records = [r for r in result.records if r.format == "zeek_loaded_scripts_data_row"]
    assert data_records  # sanity: didn't accidentally match zero rows
    assert all(r.severity.value == "INFO" for r in data_records)


def test_top_level_script_message_has_no_depth_suffix(loaded_scripts_log_file):
    # Real line 9 -- no leading indentation (depth 0), so the message
    # shouldn't claim a depth that doesn't exist.
    result = ingest_file(loaded_scripts_log_file)
    row = next(
        r for r in result.records
        if r.format == "zeek_loaded_scripts_data_row" and "init-bare.bro" in r.message
    )
    assert row.message == (
        "Loaded script: /usr/local/Cellar/bro/2.2/share/bro/base/init-bare.bro"
    )
    assert "depth" not in row.message


def test_nested_script_message_is_readable_not_raw_indentation(loaded_scripts_log_file):
    # Real line 10 -- 2 leading spaces in the raw file. Before this fix,
    # a line like this would fall through to unrecognized with the raw
    # leading whitespace still attached to the message; after the fix,
    # the real depth Zeek encoded via indentation is surfaced cleanly
    # instead of being shown (or silently dropped).
    result = ingest_file(loaded_scripts_log_file)
    row = next(
        r for r in result.records
        if r.format == "zeek_loaded_scripts_data_row" and "const.bif.bro" in r.message
    )
    assert row.message == (
        "Loaded script: /usr/local/Cellar/bro/2.2/share/bro/base/bif/const.bif.bro (depth=1)"
    )


def test_deeper_nested_script_gets_correct_depth(loaded_scripts_log_file):
    # Real line 17 -- 4 leading spaces (depth 2), one level deeper than
    # the __load__.bro that pulled it in.
    result = ingest_file(loaded_scripts_log_file)
    row = next(
        r for r in result.records
        if r.format == "zeek_loaded_scripts_data_row" and "Bro_ARP" in r.message
    )
    assert row.message.endswith("(depth=2)")
    assert row.severity.value == "INFO"


def test_no_timestamp_falls_back_honestly(loaded_scripts_log_file):
    # loaded_scripts.log has no timestamp column at all (confirmed
    # against the complete real file) -- same honest "don't fabricate a
    # date" treatment as hdfs_block_anomaly_label, tagged
    # timestamp_fallback rather than guessed at.
    result = ingest_file(loaded_scripts_log_file)
    row = next(r for r in result.records if r.format == "zeek_loaded_scripts_data_row")
    assert "timestamp_fallback" in row.tags


def test_dot_zeek_extension_not_yet_supported(tmp_path):
    # Defensive/documentation check -- NOT from Gal's real data (his
    # real file is a Bro 2.2 capture, every real row ends in `.bro`).
    # Newer Zeek's `.zeek`-suffixed scripts are explicitly out of scope
    # until a real sample exists, per this project's "don't guess past
    # what's evidenced" convention -- confirms this stays honestly
    # unrecognized rather than silently (and wrongly) matched.
    path = tmp_path / "synthetic_loaded_scripts.log"
    path.write_text("/usr/local/zeek/share/zeek/base/init-bare.zeek\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"


def test_malformed_row_with_no_bro_suffix_does_not_crash(tmp_path):
    # Defensive completeness check -- a stray non-path line in an
    # otherwise-real loaded_scripts.log shouldn't crash ingestion, just
    # fall through to unrecognized like any other unmatched line.
    path = tmp_path / "synthetic_loaded_scripts.log"
    path.write_text("not a script path at all\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"
