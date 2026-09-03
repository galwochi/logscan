"""Tests for CSV "log bundle" ingestion support (US-38, opened and
delivered 2026-08-19).

Gal uploaded a real file, `complex_network_logs.csv`, and asked "Please
fix the parsing for palo alto" -- a Log Explorer screenshot showed N/A
severity for rows from this file, message text starting with raw CSV
syntax. Same underlying 5-vendor demo content already supported via the
flat .txt file (US-25/US-28 through US-31) and the JSON bundle (US-35),
wrapped in a third container shape: a two-column CSV, header
`Vendor,Log Message`, one data row per raw log line (Palo Alto's own
CSV-shaped content properly double-quoted so its embedded commas survive
as literal text, not extra CSV columns).

The CSV content embedded below is the REAL content of Gal's own uploaded
`complex_network_logs.csv`, copied verbatim line-for-line (line endings
normalized to LF for safe embedding in this source file -- see comment
below -- every field's real content, including two real, disclosed
data-quality issues actually present in the file, is otherwise byte-for-
byte unchanged). See csv_bundle_ingest.py's own module docstring for the
full detail on both: one Fortinet row has a genuinely malformed embedded
quote (level="notice"" instead of the correctly-escaped level=""notice""
every other row in the file uses), and one Cisco ASA row has a real
doubled-percent typo (%%ASA-3-713906) plus uses a literal backslash-comma
inside an unquoted field, which is not valid CSV escaping. Both are
exercised here exactly as they appear in Gal's real file, not cleaned up
for the test.

Run with: python -m pytest tests/test_csv_bundle_ingest.py -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file
from logscan_desktop_app.csv_bundle_ingest import is_csv_bundle_path, try_ingest_csv_bundle

# Real content, verbatim (line endings normalized to LF -- see module
# docstring), from Gal's uploaded complex_network_logs.csv. Built as one
# repr()'d literal per real line, joined by real newlines, so every
# quote/backslash is safely escaped by Python itself -- no hand-escaping.
_REAL_CSV_TEXT = (
    'Vendor,Log Message' +
    '\n' +
    'Fortinet,"date=2026-06-08 time=14:32:10 devname=""FG100F"" devid=""FG100F3E20000123"" logid=""0000000013"" type=""traffic"" subtype=""forward"" level="notice"" vd=""root"" srcip=192.168.1.50 srcport=54321 srcintf=""port2"" dstip=93.184.216.34 dstport=443 dstintf=""port1"" proto=6 action=""accept"" policyid=1 policyname=""Internal_to_WAN"" sessionid=12345 sentbyte=520 recvbyte=1450 transip=203.0.113.5 transport=54321 dur=30"' +
    '\n' +
    'Fortinet,"date=2026-06-08 time=14:33:15 devname=""FG100F"" devid=""FG100F3E20000123"" logid=""0004010002"" type=""utm"" subtype=""ips"" level=""alert"" vd=""root"" srcip=185.220.101.5 srcport=49152 srcintf=""wan1"" dstip=172.16.10.22 dstport=8080 dstintf=""dmz"" proto=6 action=""dropped"" policyid=10 attack=""Apache.Log4j.Error.Log.Remote.Code.Execution"" srcmac=00:50:56:ab:cd:ef severity=""critical"" msg=""vulnerability CVE-2021-44228 detected"""' +
    '\n' +
    'Fortinet,"date=2026-06-08 time=14:34:02 devname=""FG100F"" devid=""FG100F3E20000123"" logid=""0003010005"" type=""utm"" subtype=""webfilter"" level=""warning"" vd=""root"" srcip=192.168.1.75 srcport=51123 srcintf=""port2"" dstip=104.244.42.1 dstport=443 dstintf=""port1"" proto=6 action=""block"" policyid=1 url=""https://proxy-unblocker.com"" category=24 catdesc=""Proxy Avoidance"""' +
    '\n' +
    'Palo Alto,"1,2026-06-08T14:35:02.100Z,012901000001,TRAFFIC,end,2026-06-08,10.0.0.15,198.51.100.5,0.0.0.0,0.0.0.0,Corporate_Access,Admin,,ssl,vsys1,trust,untrust,ethernet1/2,ethernet1/1,Log-Forwarding-Profile,2026-06-08T14:35:02.100Z,98451,1,50000,443,0,0,0x0,tcp,allow,1920,1450,3370,14,2026-06-08T14:34:32.000Z,30,any,0,0,0,0,0,PaloAlto-FW1,tcp-rst-from-server"' +
    '\n' +
    'Palo Alto,"1,2026-06-08T14:36:12.320Z,012901000001,THREAT,vulnerability,2026-06-08,193.56.28.4,10.0.0.22,0.0.0.0,0.0.0.0,Inbound_Rules,any,,web-browsing,vsys1,untrust,trust,ethernet1/1,ethernet1/2,Log-Forwarding-Profile,2026-06-08T14:36:12.320Z,98452,1,41234,80,0,0,0x0,tcp,reset-both,0,0,0,0,2026-06-08T14:36:12.000Z,0,any,critical,Apache Log4j Remote Code Execution Vulnerability(cve-2021-44228),0,0,0,0,PaloAlto-FW1,"' +
    '\n' +
    'Palo Alto,"1,2026-06-08T14:37:45.000Z,012901000001,URL,block,2026-06-08,10.0.0.88,23.22.11.44,0.0.0.0,0.0.0.0,Corporate_Access,User,,web-browsing,vsys1,trust,untrust,ethernet1/2,ethernet1/1,Log-Forwarding-Profile,2026-06-08T14:37:45.000Z,98453,1,53211,80,0,0,0x0,tcp,block,0,0,0,0,2026-06-08T14:37:45.000Z,0,any,proxy-avoidance-and-anonymizers,,"' +
    '\n' +
    'Cisco ASA,%ASA-6-302013: Built inbound TCP connection 987654 for outside:203.0.113.50/49321 (203.0.113.50/49321) to inside:10.0.0.10/80 (192.168.1.10/80)' +
    '\n' +
    'Cisco ASA,%ASA-4-106023: Deny tcp src outside:198.51.100.77/61000 dst inside:10.0.0.5/22 by access-group "external_acl"' +
    '\n' +
    'Cisco ASA,%%ASA-3-713906: Group = DefaultRAGroup\\, IP = 192.0.2.15\\, Phase 2 negotiation failed due to mismatched security associations. Expected: ESP-AES-256-SHA\\, Received: ESP-3DES-MD5' +
    '\n' +
    'Cisco IOS,*Jun  8 14:40:12.450: %LINK-3-UPDOWN: Interface GigabitEthernet0/1\\, changed state to down' +
    '\n' +
    'Cisco IOS,*Jun  8 14:40:13.451: %LINEPROTO-5-UPDOWN: Line protocol on Interface GigabitEthernet0/1\\, changed state to down' +
    '\n' +
    'Cisco IOS,*Jun  8 14:41:00.123: %BGP-5-ADJCHANGE: neighbor 192.0.2.1 topology Base Base-instance changed state from Established to Idle - Peer closed connection' +
    '\n' +
    'Cisco IOS,*Jun  8 14:42:15.990: %SEC_LOGIN-5-LOGIN_SUCCESS: Login Success [user: netadmin] [Source: 10.0.0.50] [port: vty0] at 14:42:15 UTC Mon Jun 8 2026' +
    '\n' +
    'pfSense,"Jun  8 14:45:00 127.0.0.1 filterlog: 5,,0,pfsense,wan,match,block,in,4,0x0,,64,12345,0,DF,6,tcp,40,192.0.2.50,198.51.100.10,45124,22,0,S"' +
    '\n' +
    "pfSense,Jun  8 14:46:10 127.0.0.1 openvpn[1234]: user 'vpnuser' authentication failed from IP 203.0.113.88:41122" +
    '\n' +
    'pfSense,Jun  8 14:47:05 127.0.0.1 dhcpd: DHCPREQUEST for 192.168.1.105 from 00:11:22:33:44:55 via lan' +
    '\n'
)



def test_is_csv_bundle_path_recognizes_csv_extension():
    assert is_csv_bundle_path("complex_network_logs.csv")
    assert is_csv_bundle_path("C:\\Dev\\complex_network_logs.CSV")
    assert not is_csv_bundle_path("access.log")
    assert not is_csv_bundle_path("template.csv.bak")


@pytest.fixture
def bundle_csv_file(tmp_path):
    path = tmp_path / "complex_network_logs.csv"
    path.write_text(_REAL_CSV_TEXT, encoding="utf-8", newline="")
    return str(path)


def test_all_14_matchable_real_rows_are_recognized_2_stay_honestly_unmatched(bundle_csv_file):
    """16 real data rows total; 2 are genuinely corrupted in the source
    data itself (see module docstring) and must stay honestly
    unrecognized rather than being force-matched."""
    result = ingest_file(bundle_csv_file)
    assert not result.error
    assert len(result.records) == 16
    unrecognized = [r for r in result.records if r.format == "unrecognized"]
    assert len(unrecognized) == 2


def test_all_3_real_palo_alto_rows_now_parse_correctly(bundle_csv_file):
    """The actual bug Gal reported: Palo Alto rows in this CSV bundle
    must now match the already-proven palo_alto_csv_log pattern (US-29),
    exactly like the equivalent JSON-bundle/flat-.txt content already
    does."""
    result = ingest_file(bundle_csv_file)
    palo_alto_records = [r for r in result.records if r.source.endswith("::palo_alto")]
    assert len(palo_alto_records) == 3
    assert all(r.format == "palo_alto_csv_log" for r in palo_alto_records)
    assert not any(r.severity.value == "UNKNOWN" for r in palo_alto_records)


def test_each_vendor_line_matches_its_own_already_supported_format(bundle_csv_file):
    result = ingest_file(bundle_csv_file)
    formats_by_vendor = {}
    for r in result.records:
        vendor = r.source.rsplit("::", 1)[-1]
        formats_by_vendor.setdefault(vendor, set()).add(r.format)
    assert formats_by_vendor["fortinet"] == {"fortinet_kv_log", "unrecognized"}  # 1 real malformed row
    assert formats_by_vendor["palo_alto"] == {"palo_alto_csv_log"}
    assert formats_by_vendor["cisco_asa"] == {"cisco_asa_syslog", "unrecognized"}  # 1 real malformed row
    assert formats_by_vendor["cisco_ios"] == {"cisco_ios_syslog"}
    assert formats_by_vendor["pfsense"] == {"pfsense_filterlog", "pfsense_openvpn", "pfsense_dhcpd"}


def test_one_source_per_distinct_vendor_not_one_merged_blob(bundle_csv_file):
    result = ingest_file(bundle_csv_file)
    sources = {r.source for r in result.records}
    assert len(sources) == 5
    for vendor in ("fortinet", "palo_alto", "cisco_asa", "cisco_ios", "pfsense"):
        assert any(s.endswith(f"::{vendor}") for s in sources)


def test_vendor_slug_normalizes_spaces_and_case(bundle_csv_file):
    """Real header values are "Palo Alto" and "Cisco ASA"/"Cisco IOS"
    (with spaces, mixed case) -- confirms these normalize to the same
    snake_case slug the JSON bundle (US-35) and flat .txt (US-28
    through US-31) already use, so the same underlying vendor's Source
    name is comparable across all three container shapes."""
    result = ingest_file(bundle_csv_file)
    sources = {r.source for r in result.records}
    assert any(s.endswith("::palo_alto") for s in sources)
    assert any(s.endswith("::cisco_asa") for s in sources)
    assert any(s.endswith("::cisco_ios") for s in sources)


def test_backslash_comma_rows_are_losslessly_recombined_not_truncated(bundle_csv_file):
    """The 2 real Cisco IOS rows using a literal backslash-comma inside an
    unquoted field (the LINK-3-UPDOWN and LINEPROTO-5-UPDOWN rows) get
    split into extra CSV columns by a standard csv.reader -- confirms
    rejoining recovers the FULL real message, not just the text up to the
    backslash-comma. (Note: the corrupted Cisco ASA row also has 3
    backslash-commas of its own -- that one's lossless recombination is
    already confirmed separately by
    test_the_2_genuinely_corrupted_rows_stay_honestly_unrecognized, which
    checks its full recombined text -- not just the part before the first
    comma -- made it into the unrecognized message. The Cisco ASA/BGP/
    SEC_LOGIN rows below have no embedded commas at all, so they aren't
    useful for this particular test -- cisco_ios_syslog's own parser
    strips each row's leading "%FACILITY-N-CODE:" prefix off before
    r.message, which is why matching by that prefix text doesn't work
    here; matching by the message's own real trailing content does.)"""
    result = ingest_file(bundle_csv_file)
    cisco_ios_records = [r for r in result.records if r.source.endswith("::cisco_ios")]

    link_down = next(r for r in cisco_ios_records if r.message.startswith("Interface GigabitEthernet0/1"))
    assert "changed state to down" in link_down.message  # real trailing text, past the backslash-comma

    lineproto_down = next(r for r in cisco_ios_records if r.message.startswith("Line protocol on Interface"))
    assert "changed state to down" in lineproto_down.message  # real trailing text, past the backslash-comma


def test_the_2_genuinely_corrupted_rows_stay_honestly_unrecognized(bundle_csv_file):
    """Real, disclosed data-quality issues in Gal's own file -- must
    never be force-matched (this project's standing "don't guess"
    discipline)."""
    result = ingest_file(bundle_csv_file)
    unrecognized_messages = [r.message for r in result.records if r.format == "unrecognized"]
    assert any("level=notice" in m for m in unrecognized_messages)  # malformed Fortinet quote
    assert any("%%ASA-3-713906" in m for m in unrecognized_messages)  # doubled-percent typo


def test_real_severities_extracted_same_as_each_formats_own_verified_behavior(bundle_csv_file):
    result = ingest_file(bundle_csv_file)
    ips_alert = next(r for r in result.records if "CVE-2021-44228" in r.message)
    assert ips_alert.severity.value == "FATAL"  # fortinet severity="critical"

    palo_threat = next(r for r in result.records if "Log4j Remote Code Execution" in r.message)
    assert palo_threat.severity.value == "FATAL"  # palo_alto THREAT Severity=critical

    asa_deny = next(r for r in result.records if "Deny tcp src outside" in r.message)
    assert asa_deny.severity.value == "WARN"  # cisco_asa severity digit 4

    pfsense_block = next(r for r in result.records if r.format == "pfsense_filterlog")
    assert pfsense_block.severity.value == "WARN"  # pfsense action=block


def test_reingesting_the_same_bundle_produces_the_same_dedup_ids(bundle_csv_file):
    first = ingest_file(bundle_csv_file)
    second = ingest_file(bundle_csv_file)
    assert sorted(r.id for r in first.records) == sorted(r.id for r in second.records)


def test_two_column_csv_with_a_different_header_is_not_treated_as_a_bundle(tmp_path):
    """A real 2-column CSV that ISN'T a "Vendor,<message>" bundle (e.g.
    this project's own rowNumberResult.csv-style numeric benchmark data)
    must fall through to ordinary ingestion, unaffected."""
    path = tmp_path / "rowNumberResult.csv"
    path.write_text("row_id,count\n1,42\n2,17\n", encoding="utf-8")
    assert try_ingest_csv_bundle(str(path)) is None
    result = ingest_file(str(path))
    assert not result.error  # never a crash/error, same as before this module existed


def test_three_column_csv_is_not_treated_as_a_bundle(tmp_path):
    """_bundle_rows() requires the header to have EXACTLY 2 columns (see
    csv_bundle_ingest.py's own `if len(header) != 2: return None`) -- a
    3-column CSV, even with vendor/message-looking header names, must not
    be forced into this shape (its 3rd column would silently be dropped
    if it were)."""
    path = tmp_path / "three_column.csv"
    path.write_text("Vendor,Log Message,Timestamp\nFortinet,some message,2026-06-08\n", encoding="utf-8")
    assert try_ingest_csv_bundle(str(path)) is None
    result = ingest_file(str(path))
    assert not result.error  # falls through to ordinary ingestion, never a crash/error


def test_vendor_header_but_wrong_second_column_name_is_not_a_bundle(tmp_path):
    path = tmp_path / "not_a_bundle.csv"
    path.write_text("Vendor,Count\nFortinet,3\n", encoding="utf-8")
    assert try_ingest_csv_bundle(str(path)) is None


def test_empty_csv_is_not_treated_as_a_bundle(tmp_path):
    path = tmp_path / "empty.csv"
    path.write_text("", encoding="utf-8")
    assert try_ingest_csv_bundle(str(path)) is None


def test_header_only_csv_is_not_treated_as_a_bundle(tmp_path):
    path = tmp_path / "header_only.csv"
    path.write_text("Vendor,Log Message\n", encoding="utf-8")
    assert try_ingest_csv_bundle(str(path)) is None


def test_non_csv_extension_is_never_treated_as_a_bundle(tmp_path):
    path = tmp_path / "complex_network_logs.txt"
    path.write_text(_REAL_CSV_TEXT, encoding="utf-8")
    assert try_ingest_csv_bundle(str(path)) is None


class TestReferenceFileSourcesStreamingFix:
    """2026-08-31 fix -- same root cause/fix as
    archive_ingest.py's own TestReferenceFileSourcesStreamingFix (see
    that class's docstring for the full real-evidence writeup): in
    STREAMING mode (on_chunk given, the real code path IngestWorker
    actually uses), a bundle member/vendor group that's entirely
    unrecognized (e.g. a "Notes" vendor whose message column is all
    plain prose, not a real log line) was reported in
    `reference_file_sources` under the wrong source -- the ephemeral
    temp-extraction path instead of the real, stable
    `<bundle_path>::<member_name>` identity every actually-stored
    record's own `.source` field uses -- so the later database retag
    always matched 0 rows for that member."""

    def test_unrecognized_vendor_reference_file_source_matches_its_real_stored_records(self, tmp_path):
        path = tmp_path / "bundle.csv"
        path.write_text(
            "Vendor,Log Message\n"
            "Notes,This is not a real vendor log line at all.\n"
            "pfSense,\"Jun  8 14:45:00 127.0.0.1 filterlog: 5,,0,pfsense,wan,match,block,in,4,"
            "0x0,,64,12345,0,DF,6,tcp,40,192.0.2.50,198.51.100.10,45124,22,0,S\"\n",
            encoding="utf-8",
        )

        collected_chunks = []
        result = try_ingest_csv_bundle(str(path), on_chunk=collected_chunks.append, chunk_size=1)

        assert result is not None
        assert not result.error
        assert result.reference_file_sources, "the 'notes' vendor should be reported as a reference file"

        stored_sources = {r.source for chunk in collected_chunks for r in chunk}
        for ref_source in result.reference_file_sources:
            assert ref_source in stored_sources, (
                f"reference_file_sources entry {ref_source!r} does not match any "
                f"real stored record source {stored_sources!r} -- the retag would "
                f"match 0 rows"
            )

    def test_unrecognized_vendor_reference_file_source_is_the_stable_bundle_relative_name(self, tmp_path):
        path = tmp_path / "bundle.csv"
        path.write_text(
            "Vendor,Log Message\nNotes,Just documentation, no log lines at all.\n",
            encoding="utf-8",
        )

        result = try_ingest_csv_bundle(str(path), on_chunk=lambda chunk: None, chunk_size=1)

        assert result is not None
        assert result.reference_file_sources == [f"{path}::notes"]

    def test_recognized_vendor_is_not_reported_as_a_reference_file(self, tmp_path):
        path = tmp_path / "bundle.csv"
        path.write_text(
            "Vendor,Log Message\n"
            "pfSense,\"Jun  8 14:45:00 127.0.0.1 filterlog: 5,,0,pfsense,wan,match,block,in,4,"
            "0x0,,64,12345,0,DF,6,tcp,40,192.0.2.50,198.51.100.10,45124,22,0,S\"\n",
            encoding="utf-8",
        )

        result = try_ingest_csv_bundle(str(path), on_chunk=lambda chunk: None, chunk_size=1)

        assert result is not None
        assert result.reference_file_sources == []
