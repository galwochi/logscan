"""Tests for Snort/Suricata IDS "full alert" multi-line log support (US-76).

Opened after a Log Explorer screenshot showed UNKNOWN-severity rows from an
"alert.full" file, blocked pending a real sample. Gal then uploaded 3 real
files -- alert.full.maccdc2012_00013.pcap (9,065,321 bytes), _00002.pcap,
and _00003.pcap -- captioned "alerts logs example". Despite the ".pcap"
extension (and Gal's own follow-up "its pcap files"), directly inspecting
all 3 with `file` and by reading their content confirms they are genuinely
plain ASCII text, not binary packet captures -- their first bytes are
literally `[**] [1:399:6] ICMP Destination Unreachable...`, not a pcap
magic number. This is the SAME false-alarm pattern already hit once
before on this exact MACCDC2012 dataset during US-56 (that story's own
comment records Gal's matching follow-up, "the new US is about pcap logs
files and messages", confirming it was about alert content too).

Real data: concatenated all 3 real uploaded files (337,717 total real
lines) and ran a standalone Python match-rate script against the combined
header + continuation-line pattern set BEFORE writing any implementation
code or any test in this file -- 337,717/337,717 lines accounted for
(44,735 real header lines matched by this format's regex, every one of
their continuation lines matched by parser_layer.py's new scoped
continuation pattern list), 0 unmatched. See _vendored_parsers.py's own
comment above the "snort_alert_full_header" LOG_FORMATS entry, and
parser_layer.py's comment above `_SNORT_ALERT_FULL_CONTINUATION_PATTERNS`,
for the full evidence writeup.

Real alert blocks used below (verbatim, copied directly out of the
uploaded files via `sed`/`grep` -- NOT reconstructed/typed by hand):
  alert.full.maccdc2012_00013.pcap  Priority: 1, TCP, single Xref
  alert.full.maccdc2012_00013.pcap  Priority: 2, UDP, 4 concatenated Xrefs
  alert.full.maccdc2012_00013.pcap  Priority: 3, ICMP, ORIGINAL DATAGRAM DUMP (UDP nested)
  alert.full.maccdc2012_00013.pcap  Priority: 3, TCP, TCP Options + Xref
  alert.full.maccdc2012_00013.pcap  Priority: 3, ICMP Timestamp Reply (Orig/Rtime/Ttime line)

Run with: QT_QPA_PLATFORM=offscreen python -m pytest tests/test_snort_alert_full_log_format.py -v
"""

from __future__ import annotations

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

# Priority 1, TCP, single Xref (alert.full.maccdc2012_00013.pcap)
_PRIORITY_1_TCP = """[**] [1:2006380:12] ET POLICY Outgoing Basic Auth Base64 HTTP Password detected unencrypted [**]
[Classification: Potential Corporate Privacy Violation] [Priority: 1]
03/16-16:26:54.739999 192.168.202.76:54231 -> 192.168.229.156:80
TCP TTL:63 TOS:0x0 ID:64892 IpLen:20 DgmLen:625 DF
***A**** Seq: 0x9C5CC82  Ack: 0xD2A9F1BD  Win: 0x1B80  TcpLen: 20
[Xref => http://doc.emergingthreats.net/bin/view/Main/2006380]"""

# Priority 2, UDP, 4 Xref lines concatenated onto ONE physical line with no
# separator -- real evidence this shape must be handled, not assumed rare.
_PRIORITY_2_UDP_MULTI_XREF = """[**] [1:2016303:4] ET INFO UPnP Discovery Search Response vulnerable UPnP device 2 [**]
[Classification: Information Leak] [Priority: 2]
03/16-16:27:13.690000 192.168.1.254:1900 -> 239.255.255.250:1900
UDP TTL:4 TOS:0x0 ID:9814 IpLen:20 DgmLen:313
Len: 285
[Xref => http://cve.mitre.org/cgi-bin/cvename.cgi?name=2012-5959][Xref => http://cve.mitre.org/cgi-bin/cvename.cgi?name=2012-5958][Xref => http://upnp.org/specs/arch/UPnP-arch-DeviceArchitecture-v1.1.pdf][Xref => http://community.rapid7.com/community/infosec/blog/2013/01/29/security-flaws-in-universal-plug-and-play-unplug-dont-play]"""

# Priority 3, ICMP, with a nested "ORIGINAL DATAGRAM DUMP" section (its own
# nested src->dst line, its own nested protocol-header line, no timestamp
# prefix on the nested address line unlike the top-level one).
_PRIORITY_3_ICMP_WITH_DUMP = """[**] [1:399:6] ICMP Destination Unreachable Host Unreachable [**]
[Classification: Misc activity] [Priority: 3]
03/16-16:26:48.330000 192.168.202.1 -> 192.168.202.76
ICMP TTL:255 TOS:0x0 ID:45501 IpLen:20 DgmLen:56
Type:3  Code:1  DESTINATION UNREACHABLE: HOST UNREACHABLE
** ORIGINAL DATAGRAM DUMP:
192.168.202.76:33014 -> 10.10.99.156:5060
UDP TTL:127 TOS:0x0 ID:28139 IpLen:20 DgmLen:663 DF
Len: 635  Csum: 41528
** END OF DUMP"""

# Priority 3, TCP, with a "TCP Options (N) => ..." continuation line.
_PRIORITY_3_TCP_OPTIONS = """[**] [1:2001581:13] ET SCAN Behavioral Unusual Port 135 traffic, Potential Scan or Infection [**]
[Classification: Misc activity] [Priority: 3]
03/16-16:26:56.520000 192.168.202.79:57464 -> 192.168.24.71:135
TCP TTL:64 TOS:0x0 ID:43148 IpLen:20 DgmLen:60 DF
******S* Seq: 0x162BEF77  Ack: 0x0  Win: 0x3908  TcpLen: 40
TCP Options (5) => MSS: 1460 SackOK TS: 4343803 0 NOP WS: 4
[Xref => http://doc.emergingthreats.net/2001581]"""

# Priority 3, ICMP Timestamp Reply -- the rare "Orig: N Rtime: N  Ttime: N"
# continuation shape (34 real occurrences across the complete evidence).
_PRIORITY_3_ICMP_TIMESTAMP_REPLY = """[**] [1:451:5] ICMP Timestamp Reply [**]
[Classification: Misc activity] [Priority: 3]
03/17-07:28:00.850000 192.168.202.1 -> 192.168.202.138
ICMP TTL:255 TOS:0x0 ID:24058 IpLen:20 DgmLen:40
Type:14  Code:0  ID: 36214  Seq: 0  TIMESTAMP REPLY:
Orig: 0 Rtime: 3271928195  Ttime: 3271928195"""

_ALL_BLOCKS = [
    _PRIORITY_1_TCP,
    _PRIORITY_2_UDP_MULTI_XREF,
    _PRIORITY_3_ICMP_WITH_DUMP,
    _PRIORITY_3_TCP_OPTIONS,
    _PRIORITY_3_ICMP_TIMESTAMP_REPLY,
]

# Real alert.full files separate consecutive alert blocks with exactly one
# blank line, per the complete uploaded evidence.
_REAL_LOG_TEXT = "\n\n".join(_ALL_BLOCKS) + "\n"


@pytest.fixture
def snort_full_log_file(tmp_path):
    path = tmp_path / "alert.full.maccdc2012_00013.pcap"
    path.write_text(_REAL_LOG_TEXT, encoding="utf-8")
    return str(path)


def _record_for(result, needle):
    return next(r for r in result.records if needle in r.message)


def test_no_line_is_dropped(snort_full_log_file):
    # Every physical line must be accounted for -- either as a header
    # line, one of its record's own continuation lines, or a standalone
    # blank-line record -- never silently dropped. A multiline format
    # folds many physical lines into ONE record, so the right check is
    # "every physical line appears somewhere across all records' raw_line
    # + stack_trace text", not "one record per physical line" (that
    # simpler check only holds for single-line formats like
    # snort_fast_alert).
    result = ingest_file(snort_full_log_file)
    assert not result.error
    accounted_lines = 0
    for r in result.records:
        accounted_lines += 1  # the header/standalone line itself
        if r.stack_trace:
            accounted_lines += len(r.stack_trace.splitlines())
    assert accounted_lines == len(_REAL_LOG_TEXT.splitlines())


def test_every_alert_header_recognized_as_snort_alert_full_header(snort_full_log_file):
    result = ingest_file(snort_full_log_file)
    header_records = [r for r in result.records if r.format == "snort_alert_full_header"]
    assert len(header_records) == len(_ALL_BLOCKS)


def test_blank_lines_between_alerts_stay_their_own_blank_line_record_not_merged(snort_full_log_file):
    # The blank line separating two alert blocks must NOT get folded into
    # either alert's continuation text -- otherwise two real, distinct
    # alerts would merge into one multiline record. 5 blocks separated by
    # exactly one blank line each = 4 separator blank lines.
    result = ingest_file(snort_full_log_file)
    blank_records = [r for r in result.records if "blank_line" in r.tags]
    assert len(blank_records) == len(_ALL_BLOCKS) - 1


def test_each_alert_is_one_multiline_record_not_fragmented(snort_full_log_file):
    # Every continuation line (Classification/Priority, timestamp+addr,
    # protocol header, flags/TCP-Options/dump/Xref lines) must fold into
    # its header's own record -- none of it should become a standalone
    # "unrecognized" record of its own.
    result = ingest_file(snort_full_log_file)
    non_blank_unrecognized = [
        r for r in result.records if r.format == "unrecognized" and "blank_line" not in r.tags
    ]
    assert non_blank_unrecognized == []


def test_priority_1_gets_severity_error(snort_full_log_file):
    result = ingest_file(snort_full_log_file)
    row = _record_for(result, "Outgoing Basic Auth Base64 HTTP Password")
    assert row.severity.value == "ERROR"


def test_priority_2_gets_severity_warn(snort_full_log_file):
    result = ingest_file(snort_full_log_file)
    row = _record_for(result, "UPnP Discovery Search Response")
    assert row.severity.value == "WARN"


def test_priority_3_gets_severity_info(snort_full_log_file):
    result = ingest_file(snort_full_log_file)
    row = _record_for(result, "ICMP Destination Unreachable Host Unreachable")
    assert row.severity.value == "INFO"


def test_multiple_concatenated_xref_lines_on_one_physical_line_do_not_break_parsing(snort_full_log_file):
    # Real evidence: some real alert blocks carry 4+ "[Xref => url]"
    # references concatenated onto a single physical line with no
    # separator between them -- must still fold in as one continuation
    # line, not fragment the record or get treated as a new header.
    result = ingest_file(snort_full_log_file)
    row = _record_for(result, "UPnP Discovery Search Response")
    assert row.stack_trace is not None
    assert row.stack_trace.count("Xref =>") == 4
    assert row.severity.value == "WARN"


def test_nested_datagram_dump_section_folds_into_the_same_record(snort_full_log_file):
    # The "** ORIGINAL DATAGRAM DUMP:" / "** END OF DUMP" section, and its
    # own nested (timestamp-less) src->dst address line, must fold into
    # the outer alert's stack_trace -- not be treated as a new alert or a
    # standalone unrecognized fragment.
    result = ingest_file(snort_full_log_file)
    row = _record_for(result, "ICMP Destination Unreachable Host Unreachable")
    assert row.stack_trace is not None
    assert "ORIGINAL DATAGRAM DUMP" in row.stack_trace
    assert "END OF DUMP" in row.stack_trace
    assert "10.10.99.156:5060" in row.stack_trace


def test_tcp_options_line_folds_into_the_same_record(snort_full_log_file):
    result = ingest_file(snort_full_log_file)
    row = _record_for(result, "Behavioral Unusual Port 135")
    assert row.stack_trace is not None
    assert "TCP Options (5)" in row.stack_trace
    assert row.severity.value == "INFO"


def test_icmp_timestamp_reply_orig_rtime_ttime_line_folds_into_the_same_record(snort_full_log_file):
    # The rarest confirmed real continuation shape (34 occurrences across
    # the complete uploaded evidence) -- still must not be dropped or
    # fragmented into its own record.
    result = ingest_file(snort_full_log_file)
    row = _record_for(result, "ICMP Timestamp Reply")
    assert row.stack_trace is not None
    assert "Orig: 0 Rtime: 3271928195  Ttime: 3271928195" in row.stack_trace
    assert row.severity.value == "INFO"


def test_timestamp_has_no_year_and_falls_back_to_ingestion_time(snort_full_log_file):
    # Same year-less MM/DD-HH:MM:SS.ffffff gap as snort_fast_alert (US-56)
    # -- deliberately not added to _TIMESTAMP_FORMATS (fabricating a year
    # would misrepresent the real date), so this falls through to the
    # existing timestamp_fallback mechanism.
    result = ingest_file(snort_full_log_file)
    row = _record_for(result, "Outgoing Basic Auth Base64 HTTP Password")
    assert "timestamp_fallback" in row.tags
    assert row.timestamp is not None


def test_message_includes_real_alert_text_plus_classification_priority_and_endpoints(snort_full_log_file):
    # The Classification/Priority and timestamp+endpoint continuation
    # lines are appended onto the Message column (same "make the real
    # captured fields visible at a glance" convention as snort_fast_alert)
    # so the info is visible without opening the detail/stack-trace panel.
    result = ingest_file(snort_full_log_file)
    row = _record_for(result, "Outgoing Basic Auth Base64 HTTP Password")
    assert row.message == (
        "ET POLICY Outgoing Basic Auth Base64 HTTP Password detected "
        "unencrypted [Classification: Potential Corporate Privacy "
        "Violation] [Priority: 1] "
        "[192.168.202.76:54231 -> 192.168.229.156:80]"
    )


def test_unrecognized_priority_value_stays_honestly_unknown():
    # Defensive: no malformed/out-of-range Priority value was observed
    # anywhere in the real 337,717-line evidence, but the fallback logic
    # should not guess if one ever appeared.
    block = (
        "[**] [1:1:1] some rule fired [**]\n"
        "[Classification: Misc activity] [Priority: 9] \n"
        "03/16-07:30:00.000000 10.0.0.1:1 -> 10.0.0.2:2\n"
        "TCP TTL:64 TOS:0x0 ID:1 IpLen:20 DgmLen:40\n"
    )
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "alert.full.synthetic.pcap"
        path.write_text(block, encoding="utf-8")
        result = ingest_file(str(path))

    assert not result.error
    header_row = next(r for r in result.records if r.format == "snort_alert_full_header")
    assert header_row.severity.value == "UNKNOWN"
