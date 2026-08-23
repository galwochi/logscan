"""Tests for Zeek/Bro Modbus (ICS/SCADA) log support (US-27), opened
2026-08-18 per Gal ("please add US to handle support for the attached
modibus logs" -- then, confirming scope: "scada logs are the modibus").

Real data: Gal uploaded modbus.1.log, a COMPLETE real Zeek modbus.log
capture, 75,427 lines total -- 9 "#"-prefixed header/footer meta lines
(Zeek's own self-describing TSV framing) plus 75,418 real tab-separated
data rows. Verified via grep against the full file: 0 blank lines, 0
malformed rows, every data row has exactly 8 tab-separated fields.

Scope, per Gal's explicit decision: NARROW -- exactly this modbus.log
shape, not a generic Zeek #fields/#types TSV parser. Zeek emits many
other self-describing log types (conn.log, dns.log, http.log, etc.)
using the same header framework with different columns -- out of scope
here.

Real lines used below (verbatim, with their real raw line numbers in the
uploaded file, for citation -- NOT reconstructed/typed by hand):
  Lines 1-8: the real header block.
  Line 9:    exception="-"                        (no exception -> INFO)
  Line 29:   exception="GATEWAY_PATH_UNAVAILABLE"  (-> ERROR)
  Line 71:   exception="ILLEGAL_FUNCTION"          (-> WARN)
  Line 87:   func="READ_INPUT_REGISTERS" (no "_EXCEPTION" suffix), exception="-"
  Line 3307: exception="ILLEGAL_DATA_VALUE"        (-> WARN)
  Line 3466: exception="ILLEGAL_DATA_ADDRESS"      (-> WARN)
  75427:     the real "#close" footer line.

Run with: python -m pytest tests/ -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

_REAL_HEADER = """\
#separator \\x09
#set_separator\t,
#empty_field\t(empty)
#unset_field\t-
#path\tmodbus
#open\t2016-08-11-19-37-52
#fields\tts\tuid\tid.orig_h\tid.orig_p\tid.resp_h\tid.resp_p\tfunc\texception
#types\ttime\tstring\taddr\tport\taddr\tport\tstring\tstring
"""

_REAL_DATA_ROWS = """\
1445499126.906705\tCSRpKp3j1eo85TFtcc\t192.168.2.44\t58606\t192.168.88.61\t502\tunknown-171\t-
1445500577.121529\tCKlqKX21XrD4cMxVQc\t192.168.2.133\t39994\t192.168.88.95\t502\tREAD_DISCRETE_INPUTS_EXCEPTION\tGATEWAY_PATH_UNAVAILABLE
1445501256.923525\tC3CQKc1kyKEJ0Ejx6a\t192.168.2.166\t1934\t192.168.88.50\t502\tREAD_WRITE_MULTIPLE_REGISTERS_EXCEPTION\tILLEGAL_FUNCTION
1445501705.789386\tCLTC4E3nR3AB57nRIa\t192.168.2.166\t1980\t192.168.88.60\t502\tREAD_INPUT_REGISTERS\t-
1445501819.717172\tCcsOLDLg7u1tekl8d\t192.168.2.166\t1981\t192.168.88.60\t502\tREAD_INPUT_REGISTERS_EXCEPTION\tILLEGAL_DATA_VALUE
1445501819.983751\tCcsOLDLg7u1tekl8d\t192.168.2.166\t1981\t192.168.88.60\t502\tREAD_INPUT_REGISTERS_EXCEPTION\tILLEGAL_DATA_ADDRESS
"""

_REAL_FOOTER = "#close\t2016-08-11-19-40-07\n"

_REAL_LOG_TEXT = _REAL_HEADER + _REAL_DATA_ROWS + _REAL_FOOTER


@pytest.fixture
def modbus_log_file(tmp_path):
    path = tmp_path / "modbus.1.log"
    path.write_text(_REAL_LOG_TEXT, encoding="utf-8")
    return str(path)


def test_no_record_is_dropped(modbus_log_file):
    result = ingest_file(modbus_log_file)
    assert not result.error
    assert len(result.records) == len(_REAL_LOG_TEXT.splitlines())


def test_header_and_footer_meta_lines_are_recognized(modbus_log_file):
    result = ingest_file(modbus_log_file)
    meta_records = [r for r in result.records if r.format == "zeek_modbus_meta_line"]
    # 8 real header lines + 1 real footer line = 9 meta lines, matching
    # the complete real file's own 9-meta-line count exactly.
    assert len(meta_records) == 9
    directives = [r.raw_line.split()[0].split("\t")[0] for r in meta_records]
    assert directives == [
        "#separator", "#set_separator", "#empty_field", "#unset_field",
        "#path", "#open", "#fields", "#types", "#close",
    ]


def test_meta_lines_have_no_guessed_severity(modbus_log_file):
    # Structural framing, not log events -- no real severity concept
    # applies, so these are honestly UNKNOWN, not guessed at.
    result = ingest_file(modbus_log_file)
    meta_records = [r for r in result.records if r.format == "zeek_modbus_meta_line"]
    assert all(r.severity.value == "UNKNOWN" for r in meta_records)


def test_data_rows_are_recognized_with_real_timestamps(modbus_log_file):
    result = ingest_file(modbus_log_file)
    data_records = [r for r in result.records if r.format == "zeek_modbus_data_row"]
    assert len(data_records) == 6
    # Real raw line 9's epoch 1445499126.906705 -> 2015-10-22 07:32:06 UTC.
    first = data_records[0]
    assert first.timestamp is not None
    assert first.timestamp.year == 2015
    assert first.timestamp.month == 10
    assert first.timestamp.day == 22
    assert "timestamp_fallback" not in first.tags


def test_data_row_message_is_readable_not_raw_tabs(modbus_log_file):
    # This is the actual bug Gal's screenshot showed: before this fix,
    # the raw tab-separated line (with literal tab characters) was the
    # entire Message column, rendering as jumbled/run-together text.
    result = ingest_file(modbus_log_file)
    first = next(r for r in result.records if r.format == "zeek_modbus_data_row")
    assert "\t" not in first.message
    assert first.message == (
        "unknown-171 (uid=CSRpKp3j1eo85TFtcc, "
        "192.168.2.44:58606 -> 192.168.88.61:502, exception=-)"
    )


def test_exception_dash_gets_severity_info(modbus_log_file):
    # Real raw line 9 -- exception="-" (Zeek's unset-field marker) means
    # no exception was returned, the request completed normally.
    result = ingest_file(modbus_log_file)
    row = next(
        r for r in result.records
        if r.format == "zeek_modbus_data_row" and r.message.startswith("unknown-171")
    )
    assert row.severity.value == "INFO"


def test_gateway_path_unavailable_gets_severity_error(modbus_log_file):
    # Real raw line 29 -- the target device/gateway was entirely
    # unreachable, judged more severe than a single rejected request.
    result = ingest_file(modbus_log_file)
    row = next(r for r in result.records if "GATEWAY_PATH_UNAVAILABLE" in r.message)
    assert row.severity.value == "ERROR"


def test_illegal_function_gets_severity_warn(modbus_log_file):
    # Real raw line 71.
    result = ingest_file(modbus_log_file)
    row = next(
        r for r in result.records
        if r.format == "zeek_modbus_data_row" and r.message.endswith("exception=ILLEGAL_FUNCTION)")
    )
    assert row.severity.value == "WARN"


def test_illegal_data_value_gets_severity_warn(modbus_log_file):
    # Real raw line 3307.
    result = ingest_file(modbus_log_file)
    row = next(
        r for r in result.records
        if r.format == "zeek_modbus_data_row" and r.message.endswith("exception=ILLEGAL_DATA_VALUE)")
    )
    assert row.severity.value == "WARN"


def test_illegal_data_address_gets_severity_warn(modbus_log_file):
    # Real raw line 3466.
    result = ingest_file(modbus_log_file)
    row = next(
        r for r in result.records
        if r.format == "zeek_modbus_data_row" and r.message.endswith("exception=ILLEGAL_DATA_ADDRESS)")
    )
    assert row.severity.value == "WARN"


def test_non_exception_func_name_still_recognized(modbus_log_file):
    # Real raw line 87 -- func="READ_INPUT_REGISTERS" has no "_EXCEPTION"
    # suffix at all (unlike most sample rows), confirming the pattern
    # doesn't depend on that suffix being present.
    result = ingest_file(modbus_log_file)
    row = next(
        r for r in result.records
        if r.format == "zeek_modbus_data_row" and r.message.startswith("READ_INPUT_REGISTERS ")
    )
    assert row.severity.value == "INFO"


def test_malformed_short_row_does_not_crash(tmp_path):
    # Defensive completeness check -- NOT from Gal's real data (every
    # real data row in the complete uploaded file has exactly 8
    # tab-separated fields). A short/malformed row should just fall
    # through to unrecognized, never raise.
    path = tmp_path / "synthetic_modbus.log"
    path.write_text("1445499126.906705\tCSRpKp3j1eo85TFtcc\t192.168.2.44\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"
