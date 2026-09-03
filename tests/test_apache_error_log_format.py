"""Tests for the apache_error_log format (US-67, added 2026-08-30).

Gal: "please add US to add support in apache logs parsing of severities,"
alongside a Log Explorer screenshot showing severity UNKNOWN rows sourced
from `Apache.log`, and the real, complete file itself: Apache.log, 56,481
lines -- the public LogHub Apache dataset, a real Apache/2.0.49 (Fedora)
error_log capture.

This is NOT the same thing web_access_log_ncsa (US-33) already covers --
that's Apache's ACCESS log (one line per HTTP request). This is the
separate ERROR log:
    [Thu Jun 09 06:07:04 2005] [notice] LDAP: Built with OpenLDAP LDAP SDK
    [Thu Jun 09 07:11:21 2005] [error] [client 204.100.200.22] Directory index forbidden by rule: /var/www/html/

Real lines below are excerpted verbatim from the uploaded file, with the
real 1-based line number they came from cited in each fixture's own
comment, same "real bug/real data" convention as every other
format-support fix in this project.

Run with: python -m pytest tests/test_apache_error_log_format.py -v
"""

from logscan_desktop_app.ingest_pipeline import ingest_file

# Apache.log, line 1 -- a server-lifecycle notice with no [client ...].
_LINE_NOTICE_NO_CLIENT = "[Thu Jun 09 06:07:04 2005] [notice] LDAP: Built with OpenLDAP LDAP SDK\n"

# Apache.log, line 5 -- a real [error] line, also with no [client ...]
# (an internal Tomcat/mod_jk config error, not a per-request one).
_LINE_ERROR_NO_CLIENT = (
    "[Thu Jun 09 06:07:05 2005] [error] env.createBean2(): Factory error "
    "creating channel.jni:jni ( channel.jni, jni)\n"
)

# Apache.log, line 36 -- a real, request-triggered [error] with [client ...].
_LINE_ERROR_WITH_CLIENT = (
    "[Thu Jun 09 07:11:21 2005] [error] [client 204.100.200.22] "
    "Directory index forbidden by rule: /var/www/html/\n"
)

# Apache.log, line 9066 -- a real [warn] line.
_LINE_WARN = (
    "[Wed Sep 28 09:08:45 2005] [warn] child process 18801 still did not "
    "exit, sending a SIGTERM\n"
)

# Apache.log, line 2658 -- a real, disclosed corruption/truncation gap:
# a bare "script not found or unable to stat" with NO bracket/timestamp/
# level prefix at all (4,478 of these appear in the complete real file,
# always among otherwise well-formed "[error] [client ...] script not
# found or unable to stat: <path>" lines elsewhere in the same file --
# so the fuller, well-formed version of this exact message IS supported;
# these specific occurrences are just missing their own prefix in the
# source data). Deliberately NOT force-matched, same "don't guess"
# precedent as web_access_log_ncsa's "-" 408 edge case.
_LINE_BARE_CORRUPTED = "script not found or unable to stat\n"


def _ingest(tmp_path, name, content):
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return ingest_file(str(path))


def test_notice_line_with_no_client_is_matched_and_gets_info_severity(tmp_path):
    result = _ingest(tmp_path, "Apache.log", _LINE_NOTICE_NO_CLIENT)
    assert not result.error
    assert len(result.records) == 1
    assert result.records[0].format == "apache_error_log"
    assert result.records[0].severity.value == "INFO"
    assert result.records[0].message == "LDAP: Built with OpenLDAP LDAP SDK"


def test_error_line_with_no_client_gets_error_severity(tmp_path):
    result = _ingest(tmp_path, "Apache.log", _LINE_ERROR_NO_CLIENT)
    assert result.records[0].format == "apache_error_log"
    assert result.records[0].severity.value == "ERROR"
    assert result.records[0].message == (
        "env.createBean2(): Factory error creating channel.jni:jni "
        "( channel.jni, jni)"
    )


def test_warn_line_gets_warn_severity(tmp_path):
    result = _ingest(tmp_path, "Apache.log", _LINE_WARN)
    assert result.records[0].format == "apache_error_log"
    assert result.records[0].severity.value == "WARN"
    assert result.records[0].message == (
        "child process 18801 still did not exit, sending a SIGTERM"
    )


def test_client_ip_is_folded_back_into_the_message_not_dropped(tmp_path):
    # The [client <ip>] token is captured into its own regex group so
    # severity/timestamp extraction stay clean -- confirms it's folded
    # back into the visible message rather than silently lost.
    result = _ingest(tmp_path, "Apache.log", _LINE_ERROR_WITH_CLIENT)
    assert result.records[0].severity.value == "ERROR"
    assert result.records[0].message == (
        "[client 204.100.200.22] Directory index forbidden by rule: /var/www/html/"
    )


def test_timestamp_parses_to_the_correct_full_year_month_day(tmp_path):
    result = _ingest(tmp_path, "Apache.log", _LINE_NOTICE_NO_CLIENT)
    ts = result.records[0].timestamp
    assert ts is not None
    assert (ts.year, ts.month, ts.day, ts.hour, ts.minute, ts.second) == (
        2005, 6, 9, 6, 7, 4,
    )


def test_second_real_timestamp_in_a_different_month_also_parses_correctly(tmp_path):
    # Confirms the month-abbreviation table isn't hardcoded to just "Jun".
    result = _ingest(tmp_path, "Apache.log", _LINE_WARN)
    ts = result.records[0].timestamp
    assert ts is not None
    assert (ts.year, ts.month, ts.day, ts.hour, ts.minute, ts.second) == (
        2005, 9, 28, 9, 8, 45,
    )


def test_bare_corrupted_line_with_no_prefix_stays_honestly_unrecognized(tmp_path):
    # A real, disclosed gap in this exact uploaded file -- not force-matched.
    result = _ingest(tmp_path, "Apache.log", _LINE_BARE_CORRUPTED)
    assert result.records[0].format == "unrecognized"
    assert result.records[0].severity.value == "UNKNOWN"


def test_mixed_real_file_excerpt_severity_counts_tally_correctly(tmp_path):
    content = (
        _LINE_NOTICE_NO_CLIENT
        + _LINE_ERROR_NO_CLIENT
        + _LINE_ERROR_WITH_CLIENT
        + _LINE_WARN
        + _LINE_BARE_CORRUPTED
    )
    result = _ingest(tmp_path, "Apache.log", content)
    assert len(result.records) == 5
    assert result.severity_counts == {"INFO": 1, "ERROR": 2, "WARN": 1, "UNKNOWN": 1}


def test_documented_not_yet_evidenced_levels_still_map_correctly(tmp_path):
    # Apache's own documented LogLevel vocabulary (debug/info/crit/alert/
    # emerg, controllable per-module) also resolves correctly through the
    # existing, generic _SEVERITY_ALIASES table -- not observed in Gal's
    # real file (only notice/warn/error appear there), but a real,
    # documented Apache value nonetheless, same "documented but
    # not-yet-evidenced" precedent as this project's Cisco severity-digit
    # and FortiOS "emergency" handling. Synthetic lines, clearly labeled.
    content = (
        "[Thu Jun 09 06:07:04 2005] [debug] mod_foo: entering handler\n"
        "[Thu Jun 09 06:07:04 2005] [crit] child pid 123 exit signal Segmentation fault\n"
        "[Thu Jun 09 06:07:04 2005] [alert] getpwuid: couldn't determine user name\n"
        "[Thu Jun 09 06:07:04 2005] [emerg] child pid 456 exit signal Segmentation fault\n"
    )
    result = _ingest(tmp_path, "Apache.log", content)
    assert [r.severity.value for r in result.records] == ["DEBUG", "FATAL", "FATAL", "FATAL"]


# ==== End-to-end: an Apache error_log record must be findable via the UI ====

def test_apache_error_record_is_findable_via_severity_filter(qtbot, tmp_path):
    from logscan_desktop_app.main_window import MainWindow

    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]

    path = tmp_path / "Apache.log"
    path.write_text(
        _LINE_NOTICE_NO_CLIENT + _LINE_ERROR_WITH_CLIENT + _LINE_WARN,
        encoding="utf-8",
    )
    win._views["add-logs"].ingest_paths([str(path)])
    qtbot.waitUntil(lambda: win.search_service.count() == 3, timeout=15000)

    assert explorer.results_table.rowCount() == 3

    for sev, checkbox in explorer._severity_checks.items():
        checkbox.setChecked(sev == "ERROR")
    assert explorer.results_table.rowCount() == 1
