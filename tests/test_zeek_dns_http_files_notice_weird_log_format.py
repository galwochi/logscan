"""Tests for Zeek/Bro dns.log/http.log/files.log/notice.log/weird.log
support (US-63), opened 2026-08-27.

This is exactly the follow-up US-27's own writeup (zeek_modbus_data_row,
_vendored_parsers.py) predicted at the time it added Zeek support:
"Zeek emits many other self-describing log types -- conn.log, dns.log,
http.log, notice.log, etc. -- using the same header framework with
different columns; those are out of scope here and would need their
own future US if/when Gal has real samples of them."

Found this time not from a direct format request but while sourcing
real US-60 (Hadoop/YARN) evidence: Gal pointed at a device folder
(C:\\Users\\galwo\\OneDrive\\Documents\\Log_examples) expecting Hadoop
files, which turned out to hold 2,000+ real Zeek capture bundles
instead (likely a malware-sandbox dataset -- one real bundle's
notice.log shows a genuine TeamCymruMalwareHashRegistry::Match hit).
Gal: "yes please open USs."

Real data below is copied verbatim from one full real bundle, read
directly via the device bridge (not typed/guessed): dns.log, http.log,
files.log, and notice.log each contributed exactly one real data row
(the bundle only had one connection matching each of those data flows
in the excerpt pulled); weird.log contributed two. Everywhere a
severity branch isn't directly evidenced by that real data, the test
is explicitly labeled synthetic/disclosed, same precedent as
test_zeek_conn_log_format.py's S1/S2/S3 and RSTR/RSTOS0/RSTRH tests.

Run with: python -m pytest tests/test_zeek_dns_http_files_notice_weird_log_format.py -v
"""

from logscan_desktop_app.ingest_pipeline import ingest_file


def _ingest(tmp_path, name, content):
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return ingest_file(str(path))


# ==================================================================
# dns.log
# ==================================================================

# Real line, verbatim, from Gal's device-bridge-read Zeek bundle
# (00065098d5b9f76f15b7eafadc0fd262_20120531/dns.log).
_REAL_DNS_ROW = (
    "1338422967.018647\tC05DzHkyLOXv22Cgl\t192.168.88.10\t1029\t4.2.2.3\t53\t"
    "udp\t52623\tmyfecm.com\t1\tC_INTERNET\t1\tA\t0\tNOERROR\tF\tF\tT\tT\t0\t"
    "188.121.46.128\t3572.000000\tF\n"
)


def test_dns_row_is_recognized(tmp_path):
    result = _ingest(tmp_path, "dns.log", _REAL_DNS_ROW)
    assert not result.error
    assert len(result.records) == 1
    assert result.records[0].format == "zeek_dns_data_row"


def test_dns_row_has_real_timestamp(tmp_path):
    result = _ingest(tmp_path, "dns.log", _REAL_DNS_ROW)
    ts = result.records[0].timestamp
    # Real raw epoch 1338422967.018647 -> 2012-05-31 (UTC).
    assert ts is not None
    assert ts.year == 2012
    assert ts.month == 5
    assert ts.day == 31
    assert "timestamp_fallback" not in result.records[0].tags


def test_dns_row_message_is_readable_not_raw_tabs(tmp_path):
    result = _ingest(tmp_path, "dns.log", _REAL_DNS_ROW)
    msg = result.records[0].message
    assert "\t" not in msg
    assert msg == "DNS myfecm.com (A) -> NOERROR (answers=188.121.46.128)"


def test_dns_noerror_gets_severity_info(tmp_path):
    # Real, evidenced: rcode_name=NOERROR is the healthy, ordinary case.
    result = _ingest(tmp_path, "dns.log", _REAL_DNS_ROW)
    assert result.records[0].severity.value == "INFO"


def test_dns_nxdomain_gets_severity_warn(tmp_path):
    # Synthetic, disclosed: NXDOMAIN is not in Gal's real pasted sample,
    # but is RFC 1035's own documented "lookup failed" response code --
    # same "real, documented, not-yet-evidenced" precedent as
    # zeek_conn_data_row's RSTR/RSTOS0/RSTRH branches.
    row = _REAL_DNS_ROW.replace("\tNOERROR\t", "\tNXDOMAIN\t")
    result = _ingest(tmp_path, "dns.log", row)
    assert result.records[0].format == "zeek_dns_data_row"
    assert result.records[0].severity.value == "WARN"


# ==================================================================
# http.log
# ==================================================================

# Real line, verbatim, from the same bundle's http.log.
_REAL_HTTP_ROW = (
    "1338422967.177343\tCrQHma1CbrFKWHqpdd\t192.168.88.10\t1030\t"
    "188.121.46.128\t80\t1\tGET\tmyfecm.com\t/\t-\t"
    "Mozilla/4.0 (compatible; MSIE 6.0; Windows NT 5.1; SV1)\t0\t4910\t200\tOK\t"
    "-\t-\t-\t(empty)\t-\t-\t-\t-\t-\tFmrItE3tE6uWAdmZV\ttext/html\n"
)


def test_http_row_is_recognized(tmp_path):
    result = _ingest(tmp_path, "http.log", _REAL_HTTP_ROW)
    assert not result.error
    assert len(result.records) == 1
    assert result.records[0].format == "zeek_http_data_row"


def test_http_row_message_is_readable_not_raw_tabs(tmp_path):
    result = _ingest(tmp_path, "http.log", _REAL_HTTP_ROW)
    msg = result.records[0].message
    assert "\t" not in msg
    assert msg == "GET myfecm.com/ -> 200 OK (4910 bytes)"


def test_http_200_gets_severity_info(tmp_path):
    # Real, evidenced.
    result = _ingest(tmp_path, "http.log", _REAL_HTTP_ROW)
    assert result.records[0].severity.value == "INFO"


def test_http_404_gets_severity_warn(tmp_path):
    # Synthetic, disclosed: standard HTTP semantics, same bucket as
    # web_access_log_ncsa's own 4xx branch.
    row = _REAL_HTTP_ROW.replace("\t200\tOK\t", "\t404\tNot Found\t")
    result = _ingest(tmp_path, "http.log", row)
    assert result.records[0].format == "zeek_http_data_row"
    assert result.records[0].severity.value == "WARN"


def test_http_500_gets_severity_error(tmp_path):
    # Synthetic, disclosed: same reasoning as the 404 case above.
    row = _REAL_HTTP_ROW.replace("\t200\tOK\t", "\t500\tInternal Server Error\t")
    result = _ingest(tmp_path, "http.log", row)
    assert result.records[0].format == "zeek_http_data_row"
    assert result.records[0].severity.value == "ERROR"


# US-74 follow-up (2026-09-02): real row 68 from Gal's own http1.log --
# a GET that never got any HTTP response at all, so Zeek recorded its own
# real "unset field" marker (`-`) for status_code instead of a real HTTP
# status. Before this fix, `status_code` was `\d+`-only in
# _vendored_parsers.py, so this ONE field failing to match failed the
# WHOLE line's regex -- not just an UNKNOWN severity, but the entire row
# falling through to format="unrecognized" and rendering as a raw,
# un-reconstructed tab-separated string in Log Explorer, exactly what
# Gal's screenshot showed. Verbatim from the real file (60/60 real data
# rows there are still exactly 27 tab-separated fields; this is the only
# one with a non-numeric status_code).
_REAL_HTTP_ROW_NO_RESPONSE = (
    "1338520833.776728\tCYg8Lw3lMDCRlKVToc\t192.168.81.10\t1052\t"
    "200.90.144.24\t80\t1\tGET\tmijijub.ru\t/newm001.exe\t-\t-\t0\t0\t-\t-\t"
    "-\t-\t-\t(empty)\t-\t-\t-\t-\t-\t-\t-\n"
)


def test_http_row_with_unset_status_code_is_still_recognized_not_raw_tabs(tmp_path):
    result = _ingest(tmp_path, "http.log", _REAL_HTTP_ROW_NO_RESPONSE)
    assert not result.error
    assert len(result.records) == 1
    assert result.records[0].format == "zeek_http_data_row", (
        "a real, legitimate `-` status_code must not fail the whole row's "
        "format match -- it must still be recognized as zeek_http_data_row, "
        "not fall through to 'unrecognized'"
    )
    assert "\t" not in result.records[0].message


def test_http_row_with_unset_status_code_stays_unknown_not_guessed(tmp_path):
    # Deliberately UNKNOWN, not guessed -- see normalizer.py's own comment.
    result = _ingest(tmp_path, "http.log", _REAL_HTTP_ROW_NO_RESPONSE)
    assert result.records[0].severity.value == "UNKNOWN"


# ==================================================================
# files.log
# ==================================================================

# Real line, verbatim, from the same bundle's files.log.
_REAL_FILES_ROW = (
    "1338422967.355200\tFmrItE3tE6uWAdmZV\t188.121.46.128\t192.168.88.10\t"
    "CrQHma1CbrFKWHqpdd\tHTTP\t0\tSHA1,MD5\ttext/html\t-\t0.000026\t-\tF\t"
    "4910\t-\t0\t0\tF\t-\t884191fbc72240fed11860b7d617824e\t"
    "faa7c496d19abe7fdb0e46deeac899353a6d29f8\t-\t-\n"
)


def test_files_row_is_recognized(tmp_path):
    result = _ingest(tmp_path, "files.log", _REAL_FILES_ROW)
    assert not result.error
    assert len(result.records) == 1
    assert result.records[0].format == "zeek_files_data_row"


def test_files_row_message_is_readable_not_raw_tabs(tmp_path):
    result = _ingest(tmp_path, "files.log", _REAL_FILES_ROW)
    msg = result.records[0].message
    assert "\t" not in msg
    assert msg == (
        "text/html file (4910/- bytes) source=HTTP "
        "md5=884191fbc72240fed11860b7d617824e"
    )


def test_files_clean_transfer_gets_severity_info(tmp_path):
    # Real, evidenced: timedout=F, missing_bytes/overflow_bytes both 0/-.
    result = _ingest(tmp_path, "files.log", _REAL_FILES_ROW)
    assert result.records[0].severity.value == "INFO"


def test_files_timedout_gets_severity_warn(tmp_path):
    # Synthetic, disclosed: Zeek's own documented "extraction didn't
    # finish" signal.
    row = _REAL_FILES_ROW.replace("\t0\t0\tF\t-\t", "\t0\t0\tT\t-\t")
    result = _ingest(tmp_path, "files.log", row)
    assert result.records[0].format == "zeek_files_data_row"
    assert result.records[0].severity.value == "WARN"


def test_files_missing_bytes_gets_severity_warn(tmp_path):
    # Synthetic, disclosed: a real positive missing_bytes count means
    # part of the file was never seen (packet loss, truncated capture).
    row = _REAL_FILES_ROW.replace("\t-\t0\t0\tF\t-\t", "\t-\t512\t0\tF\t-\t")
    result = _ingest(tmp_path, "files.log", row)
    assert result.records[0].format == "zeek_files_data_row"
    assert result.records[0].severity.value == "WARN"


# ==================================================================
# notice.log
# ==================================================================

# Real line, verbatim, from the same bundle's notice.log -- a genuine
# malware-hash-registry hit.
_REAL_NOTICE_ROW = (
    "1338423006.549918\tC2cBNO2DuqzRxvfac6\t192.168.88.10\t1068\t"
    "195.210.47.109\t80\tFEdFLYNt00bHPa9sb\tapplication/x-dosexec\t"
    "http://navozmi.ipq.co/f/1100.exe?ts=405b7ca&affid=5630\ttcp\t"
    "TeamCymruMalwareHashRegistry::Match\t"
    "Malware Hash Registry Detection rate: 33%  Last seen: 2012-06-01 16:00:56\t"
    "https://www.virustotal.com/en/search/?query=85bc2cc86e7c49ef4b35dbc7e118715cb82cde2f\t"
    "192.168.88.10\t195.210.47.109\t80\t-\tbro\tNotice::ACTION_LOG\t"
    "3600.000000\tF\t-\t-\t-\t-\t-\n"
)


def test_notice_row_is_recognized(tmp_path):
    result = _ingest(tmp_path, "notice.log", _REAL_NOTICE_ROW)
    assert not result.error
    assert len(result.records) == 1
    assert result.records[0].format == "zeek_notice_data_row"


def test_notice_row_message_uses_the_real_msg_field(tmp_path):
    result = _ingest(tmp_path, "notice.log", _REAL_NOTICE_ROW)
    msg = result.records[0].message
    assert "\t" not in msg
    assert msg == (
        "TeamCymruMalwareHashRegistry::Match: Malware Hash Registry "
        "Detection rate: 33%  Last seen: 2012-06-01 16:00:56"
    )


def test_notice_action_log_gets_severity_warn(tmp_path):
    # Real, evidenced: every notice.log row is already something Zeek
    # flagged as notable -- ACTION_LOG (logged, no alarm/block/email) is
    # the lowest tier, still WARN not INFO.
    result = _ingest(tmp_path, "notice.log", _REAL_NOTICE_ROW)
    assert result.records[0].severity.value == "WARN"


def test_notice_action_alarm_gets_severity_error(tmp_path):
    # Synthetic, disclosed: Zeek's own documented escalated-action enum.
    row = _REAL_NOTICE_ROW.replace("Notice::ACTION_LOG", "Notice::ACTION_ALARM")
    result = _ingest(tmp_path, "notice.log", row)
    assert result.records[0].format == "zeek_notice_data_row"
    assert result.records[0].severity.value == "ERROR"


def test_notice_action_drop_gets_severity_error(tmp_path):
    # Synthetic, disclosed: an active block is a higher tier than
    # "logged only".
    row = _REAL_NOTICE_ROW.replace("Notice::ACTION_LOG", "Notice::ACTION_DROP")
    result = _ingest(tmp_path, "notice.log", row)
    assert result.records[0].format == "zeek_notice_data_row"
    assert result.records[0].severity.value == "ERROR"


# ==================================================================
# weird.log
# ==================================================================

# Real lines, verbatim, from the same bundle's weird.log -- the first
# has NO associated connection at all (every field from uid through
# resp_p is a real "-", not a gap in the pattern).
_REAL_WEIRD_ROW_NO_CONN = "1338422969.278841\t-\t-\t-\t-\t-\tunknown_protocol_2\t-\tF\tbro\n"
_REAL_WEIRD_ROW_WITH_CONN = (
    "1338422999.902100\tCIurJU2LW3Zb0eriM6\t192.168.88.10\t1047\t"
    "66.85.130.234\t53\tDNS_Conn_count_too_large\t-\tF\tbro\n"
)


def test_weird_row_with_no_connection_is_recognized(tmp_path):
    # The real "-" for uid/orig_h/orig_p/resp_h/resp_p must not break
    # matching -- this is exactly why those fields are `[^\t]+`, not
    # `\d+`, unlike every other Zeek format in this project.
    result = _ingest(tmp_path, "weird.log", _REAL_WEIRD_ROW_NO_CONN)
    assert not result.error
    assert len(result.records) == 1
    row = result.records[0]
    assert row.format == "zeek_weird_data_row"
    assert row.message == "unknown_protocol_2"


def test_weird_row_with_connection_is_recognized(tmp_path):
    result = _ingest(tmp_path, "weird.log", _REAL_WEIRD_ROW_WITH_CONN)
    assert not result.error
    row = result.records[0]
    assert row.format == "zeek_weird_data_row"
    assert row.message == "DNS_Conn_count_too_large"


def test_weird_notice_false_gets_severity_info(tmp_path):
    # Real, evidenced: both real lines show notice=F.
    result = _ingest(tmp_path, "weird.log", _REAL_WEIRD_ROW_NO_CONN + _REAL_WEIRD_ROW_WITH_CONN)
    assert all(r.severity.value == "INFO" for r in result.records)


def test_weird_notice_true_gets_severity_warn(tmp_path):
    # Synthetic, disclosed: Zeek's own documented "this weird was also
    # escalated to notice.log" signal -- not evidenced in either real
    # line pulled (both show F).
    row = _REAL_WEIRD_ROW_WITH_CONN.replace("\tF\tbro", "\tT\tbro")
    result = _ingest(tmp_path, "weird.log", row)
    assert result.records[0].format == "zeek_weird_data_row"
    assert result.records[0].severity.value == "WARN"


# ==================================================================
# Cross-format guards
# ==================================================================

def test_meta_lines_are_still_handled_by_the_shared_zeek_pattern(tmp_path):
    # US-27's zeek_modbus_meta_line already matches any Zeek "#"-prefixed
    # directive line regardless of #path value -- confirming that still
    # holds for these new log types, no changes needed there.
    content = (
        "#separator \\x09\n"
        "#path\tdns\n"
        "#fields\tts\tuid\n"
        "#types\ttime\tstring\n"
    ) + _REAL_DNS_ROW + "#close\t2012-05-31-10-00-00\n"
    result = _ingest(tmp_path, "dns.log", content)
    assert not result.error
    meta_records = [r for r in result.records if r.format == "zeek_modbus_meta_line"]
    assert len(meta_records) == 5  # separator, path, fields, types (before) + close (after)
    data_records = [r for r in result.records if r.format == "zeek_dns_data_row"]
    assert len(data_records) == 1


def test_does_not_collide_with_existing_zeek_conn_or_modbus_rows(tmp_path):
    # Sanity guard: real conn.log (20 fields) and modbus.log (8 fields)
    # rows must still be recognized as their own formats, not swallowed
    # by any of these five new patterns (23/27/23/26/10 fields), now
    # that all seven Zeek data-row patterns coexist in LOG_FORMATS.
    conn_row = (
        "1331901000.000000\tCCUIP21wTjqkj8ZqX5\t192.168.202.79\t50463\t"
        "192.168.229.251\t80\ttcp\t-\t-\t-\t-\tSH\t-\t0\tFa\t1\t52\t1\t52\t(empty)\n"
    )
    modbus_row = "1445499126.906705\tCSRpKp3j1eo85TFtcc\t192.168.2.44\t58606\t192.168.88.61\t502\tunknown-171\t-\n"
    result = _ingest(tmp_path, "mixed.log", conn_row + modbus_row)
    assert not result.error
    formats = [r.format for r in result.records]
    assert formats == ["zeek_conn_data_row", "zeek_modbus_data_row"]
