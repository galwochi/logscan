"""Tests for proxifier_process_event / proxifier_status_line support
(US-87, 2026-09-04), per Gal: real `Proxifier.tar.gz` upload (containing
the real `Proxifier.log`) plus a fresh logscan.log, saying "same goes for
proxifier logs" (i.e. the same "open a US" treatment already given to
BGL/authentication logs in this session).

Real data: Gal's complete uploaded `Proxifier.log` is 21,329 real lines.
Every single line matches one of exactly two real shapes, 0 exceptions,
confirmed mechanically against the whole file (not a sample):
  - proxifier_process_event (21,320 lines): "[<MM.DD HH:MM:SS>] <process>
    [ *<pid>] - <host>:<port>[ (IPv6)] <close, .../open through proxy
    .../error : ...>" -- close (10,212) / open (10,227) / error (881).
  - proxifier_status_line (9 lines): "Warning : ..." (1) / "Error : ..."
    (1) / "(Automatic DNS mode detection) ..." (7).

Real lines used below (verbatim, from the real uploaded file):
  [10.30 16:49:06] chrome.exe - proxy.cse.cuhk.edu.hk:5070 close, 1228 bytes (1.19 KB) sent, 0 bytes received, lifetime <1 sec
  [10.30 16:49:06] chrome.exe - proxy.cse.cuhk.edu.hk:5070 open through proxy proxy.cse.cuhk.edu.hk:5070 HTTPS
  [10.30 16:51:56] svchost.exe *64 - proxy.cse.cuhk.edu.hk:5070 open through proxy proxy.cse.cuhk.edu.hk:5070 HTTPS
  [10.30 17:16:10] QQ.exe - tcpconn4.tencent.com:80 error : Could not connect through proxy proxy.cse.cuhk.edu.hk:5070 - Proxy closed the connection unexpectedly.
  [07.26 17:18:18] TeamViewer_Service.exe - ping3.teamviewer.com:443 (IPv6) error : Could not connect through proxy proxy.cse.cuhk.edu.hk:5070 - Proxy server cannot establish a connection with the target, status code 503
  [10.30 17:52:25] Warning : Connections do not originate from the applications. A third party network filter (e.g. antivirus) is detected.
  [07.27 03:31:13] Error : Cannot send replay. WriteFile failed with error 109
  [07.26 17:23:53] (Automatic DNS mode detection) Local DNS service is unavailable. Name Resolution through proxy is enabled.

No year appears anywhere on any Proxifier.log line (only "MM.DD
HH:MM:SS") -- same honest "don't fabricate a date" treatment already
established for pfSense/Cisco IOS's year-less BSD-syslog timestamps:
falls through to the existing timestamp_fallback mechanism.

Run with: python -m pytest tests/ -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

_REAL_LOG_TEXT = (
    "[10.30 16:49:06] chrome.exe - proxy.cse.cuhk.edu.hk:5070 close, "
    "1228 bytes (1.19 KB) sent, 0 bytes received, lifetime <1 sec\n"
    "[10.30 16:49:06] chrome.exe - proxy.cse.cuhk.edu.hk:5070 open through "
    "proxy proxy.cse.cuhk.edu.hk:5070 HTTPS\n"
    "[10.30 16:51:56] svchost.exe *64 - proxy.cse.cuhk.edu.hk:5070 open "
    "through proxy proxy.cse.cuhk.edu.hk:5070 HTTPS\n"
    "[10.30 17:16:10] QQ.exe - tcpconn4.tencent.com:80 error : Could not "
    "connect through proxy proxy.cse.cuhk.edu.hk:5070 - Proxy closed the "
    "connection unexpectedly.\n"
    "[07.26 17:18:18] TeamViewer_Service.exe - ping3.teamviewer.com:443 "
    "(IPv6) error : Could not connect through proxy proxy.cse.cuhk.edu.hk:5070 "
    "- Proxy server cannot establish a connection with the target, status code 503\n"
    "[10.30 17:52:25] Warning : Connections do not originate from the "
    "applications. A third party network filter (e.g. antivirus) is detected.\n"
    "[07.27 03:31:13] Error : Cannot send replay. WriteFile failed with error 109\n"
    "[07.26 17:23:53] (Automatic DNS mode detection) Local DNS service is "
    "unavailable. Name Resolution through proxy is enabled.\n"
)


@pytest.fixture
def proxifier_log_file(tmp_path):
    path = tmp_path / "Proxifier.log"
    path.write_bytes(_REAL_LOG_TEXT.encode("utf-8"))
    return str(path)


def test_no_record_is_dropped(proxifier_log_file):
    result = ingest_file(proxifier_log_file)
    assert not result.error
    assert len(result.records) == 8


def test_close_line_gets_info_severity(proxifier_log_file):
    result = ingest_file(proxifier_log_file)
    row = next(
        r for r in result.records
        if r.format == "proxifier_process_event" and "closed" in r.message
    )
    assert row.severity.value == "INFO"
    assert row.message == (
        "chrome.exe - proxy.cse.cuhk.edu.hk:5070 closed "
        "(1228 bytes (1.19 KB) sent, 0 bytes received, lifetime <1 sec)"
    )


def test_open_line_gets_info_severity(proxifier_log_file):
    result = ingest_file(proxifier_log_file)
    row = next(
        r for r in result.records
        if r.format == "proxifier_process_event" and "opened via proxy" in r.message
        and "chrome.exe" in r.message
    )
    assert row.severity.value == "INFO"


def test_process_with_pid_suffix_is_recognized(proxifier_log_file):
    # Real "svchost.exe *64" line -- confirms the optional " *<pid>"
    # suffix doesn't break the match.
    result = ingest_file(proxifier_log_file)
    row = next(
        r for r in result.records
        if r.format == "proxifier_process_event" and "svchost.exe" in r.message
    )
    assert row.severity.value == "INFO"


def test_error_line_gets_error_severity(proxifier_log_file):
    # Real QQ.exe line -- the app's own "error" word.
    result = ingest_file(proxifier_log_file)
    row = next(
        r for r in result.records
        if r.format == "proxifier_process_event" and "QQ.exe" in r.message
    )
    assert row.severity.value == "ERROR"
    assert "Proxy closed the connection unexpectedly" in row.message


def test_ipv6_annotation_error_line_is_recognized(proxifier_log_file):
    # Real TeamViewer_Service.exe line -- confirms the optional " (IPv6)"
    # annotation before "error :" doesn't break the match.
    result = ingest_file(proxifier_log_file)
    row = next(
        r for r in result.records
        if r.format == "proxifier_process_event" and "TeamViewer_Service.exe" in r.message
    )
    assert row.severity.value == "ERROR"
    assert "status code 503" in row.message


def test_warning_status_line_gets_warn_severity(proxifier_log_file):
    result = ingest_file(proxifier_log_file)
    row = next(
        r for r in result.records
        if r.format == "proxifier_status_line" and "network filter" in r.message
    )
    assert row.severity.value == "WARN"
    assert row.message == (
        "Connections do not originate from the applications. "
        "A third party network filter (e.g. antivirus) is detected."
    )


def test_error_status_line_gets_error_severity(proxifier_log_file):
    result = ingest_file(proxifier_log_file)
    row = next(
        r for r in result.records
        if r.format == "proxifier_status_line" and "WriteFile failed" in r.message
    )
    assert row.severity.value == "ERROR"


def test_dns_mode_status_line_gets_info_severity(proxifier_log_file):
    # No level word at all -- format-scoped fallback via the default
    # raw_message-is-empty override.
    result = ingest_file(proxifier_log_file)
    row = next(
        r for r in result.records
        if r.format == "proxifier_status_line" and "Local DNS service" in r.message
    )
    assert row.severity.value == "INFO"
    assert row.message == (
        "(Automatic DNS mode detection) Local DNS service is unavailable. "
        "Name Resolution through proxy is enabled."
    )


def test_no_year_falls_back_honestly(proxifier_log_file):
    # Proxifier.log has no year anywhere -- same honest treatment as
    # pfSense/Cisco IOS's year-less timestamps, nothing fabricated.
    result = ingest_file(proxifier_log_file)
    row = next(r for r in result.records if r.format == "proxifier_process_event")
    assert "timestamp_fallback" in row.tags


def test_file_is_no_longer_100_percent_reference_file_tagged(proxifier_log_file):
    result = ingest_file(proxifier_log_file)
    assert not any("reference_file" in r.tags for r in result.records)


def test_malformed_line_stays_unrecognized_not_guessed(tmp_path):
    # Defensive completeness check -- NOT from Gal's real data (every one
    # of the complete real 21,329-line file matches one of the two real
    # shapes, 0 exceptions).
    path = tmp_path / "synthetic_proxifier.log"
    path.write_text("[10.30 16:49:06] not a real proxifier line at all\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"
