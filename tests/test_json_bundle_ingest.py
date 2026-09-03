"""Tests for JSON "log bundle" ingestion support (US-35, opened and
delivered 2026-08-19).

Gal uploaded a real file, `complex_network_logs.json`: a single JSON
document whose top-level keys are vendor names (fortinet, palo_alto,
cisco_asa, cisco_ios, pfsense), each mapping to a JSON array of raw
log-line strings. A Log Explorer screenshot showed every row from this
file as Severity "N/A", Message starting with the literal `{` -- the
whole file was being read as one big unrecognized text blob, since
every existing LOG_FORMATS pattern (and the ingestion pipeline
generally) works line-by-line on a file's own raw text lines, and this
file's actual physical lines are JSON syntax, not log lines.

Asked directly (build JSON-bundle support as a new capability, vs. just
use the already-working flat .txt version of the same content) -- Gal's
answer: build it.

The JSON content embedded below is the REAL content of Gal's own
uploaded `complex_network_logs.json`, copied verbatim (not
re-synthesized) -- every individual line inside it was already verified
elsewhere in this project as real evidence for its own format
(fortinet_kv_log/US-28, palo_alto_csv_log/US-29, cisco_asa_syslog/US-30,
cisco_ios_syslog/US-31, pfsense_filterlog/pfsense_openvpn/pfsense_dhcpd/
US-25) -- this file just re-packages that same real per-vendor content
into the JSON-bundle container shape US-35 adds support for.

Run with: python -m pytest tests/ -v
"""

import json
import os

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file
from logscan_desktop_app.json_bundle_ingest import is_json_bundle_path, try_ingest_json_bundle

# Real content, verbatim, from Gal's uploaded complex_network_logs.json.
_REAL_BUNDLE = {
    "fortinet": [
        'date=2026-06-08 time=14:32:10 devname="FG100F" devid="FG100F3E20000123" '
        'logid="0000000013" type="traffic" subtype="forward" level="notice" vd="root" '
        'srcip=192.168.1.50 srcport=54321 srcintf="port2" dstip=93.184.216.34 dstport=443 '
        'dstintf="port1" proto=6 action="accept" policyid=1 policyname="Internal_to_WAN" '
        'sessionid=12345 sentbyte=520 recvbyte=1450 transip=203.0.113.5 transport=54321 dur=30',
        'date=2026-06-08 time=14:33:15 devname="FG100F" devid="FG100F3E20000123" '
        'logid="0004010002" type="utm" subtype="ips" level="alert" vd="root" '
        'srcip=185.220.101.5 srcport=49152 srcintf="wan1" dstip=172.16.10.22 dstport=8080 '
        'dstintf="dmz" proto=6 action="dropped" policyid=10 '
        'attack="Apache.Log4j.Error.Log.Remote.Code.Execution" srcmac=00:50:56:ab:cd:ef '
        'severity="critical" msg="vulnerability CVE-2021-44228 detected"',
        'date=2026-06-08 time=14:34:02 devname="FG100F" devid="FG100F3E20000123" '
        'logid="0003010005" type="utm" subtype="webfilter" level="warning" vd="root" '
        'srcip=192.168.1.75 srcport=51123 srcintf="port2" dstip=104.244.42.1 dstport=443 '
        'dstintf="port1" proto=6 action="block" policyid=1 url="https://proxy-unblocker.com" '
        'category=24 catdesc="Proxy Avoidance"',
    ],
    "palo_alto": [
        "1,2026-06-08T14:35:02.100Z,012901000001,TRAFFIC,end,2026-06-08,10.0.0.15,198.51.100.5,"
        "0.0.0.0,0.0.0.0,Corporate_Access,Admin,,ssl,vsys1,trust,untrust,ethernet1/2,ethernet1/1,"
        "Log-Forwarding-Profile,2026-06-08T14:35:02.100Z,98451,1,50000,443,0,0,0x0,tcp,allow,"
        "1920,1450,3370,14,2026-06-08T14:34:32.000Z,30,any,0,0,0,0,0,PaloAlto-FW1,"
        "tcp-rst-from-server",
        "1,2026-06-08T14:36:12.320Z,012901000001,THREAT,vulnerability,2026-06-08,193.56.28.4,"
        "10.0.0.22,0.0.0.0,0.0.0.0,Inbound_Rules,any,,web-browsing,vsys1,untrust,trust,"
        "ethernet1/1,ethernet1/2,Log-Forwarding-Profile,2026-06-08T14:36:12.320Z,98452,1,41234,"
        "80,0,0,0x0,tcp,reset-both,0,0,0,0,2026-06-08T14:36:12.000Z,0,any,critical,Apache Log4j "
        "Remote Code Execution Vulnerability(cve-2021-44228),0,0,0,0,PaloAlto-FW1,",
        "1,2026-06-08T14:37:45.000Z,012901000001,URL,block,2026-06-08,10.0.0.88,23.22.11.44,"
        "0.0.0.0,0.0.0.0,Corporate_Access,User,,web-browsing,vsys1,trust,untrust,ethernet1/2,"
        "ethernet1/1,Log-Forwarding-Profile,2026-06-08T14:37:45.000Z,98453,1,53211,80,0,0,0x0,"
        "tcp,block,0,0,0,0,2026-06-08T14:37:45.000Z,0,any,proxy-avoidance-and-anonymizers,,",
    ],
    "cisco_asa": [
        "%ASA-6-302013: Built inbound TCP connection 987654 for outside:203.0.113.50/49321 "
        "(203.0.113.50/49321) to inside:10.0.0.10/80 (192.168.1.10/80)",
        '%ASA-4-106023: Deny tcp src outside:198.51.100.77/61000 dst inside:10.0.0.5/22 by '
        'access-group "external_acl"',
        "%ASA-3-713906: Group = DefaultRAGroup, IP = 192.0.2.15, Phase 2 negotiation failed due "
        "to mismatched security associations. Expected: ESP-AES-256-SHA, Received: ESP-3DES-MD5",
    ],
    "cisco_ios": [
        "*Jun  8 14:40:12.450: %LINK-3-UPDOWN: Interface GigabitEthernet0/1, changed state to down",
        "*Jun  8 14:40:13.451: %LINEPROTO-5-UPDOWN: Line protocol on Interface GigabitEthernet0/1, "
        "changed state to down",
        "*Jun  8 14:41:00.123: %BGP-5-ADJCHANGE: neighbor 192.0.2.1 topology Base Base-instance "
        "changed state from Established to Idle - Peer closed connection",
        "*Jun  8 14:42:15.990: %SEC_LOGIN-5-LOGIN_SUCCESS: Login Success [user: netadmin] "
        "[Source: 10.0.0.50] [port: vty0] at 14:42:15 UTC Mon Jun 8 2026",
    ],
    "pfsense": [
        "Jun  8 14:45:00 127.0.0.1 filterlog: 5,,0,pfsense,wan,match,block,in,4,0x0,,64,12345,0,"
        "DF,6,tcp,40,192.0.2.50,198.51.100.10,45124,22,0,S",
        "Jun  8 14:46:10 127.0.0.1 openvpn[1234]: user 'vpnuser' authentication failed from IP "
        "203.0.113.88:41122",
        "Jun  8 14:47:05 127.0.0.1 dhcpd: DHCPREQUEST for 192.168.1.105 from 00:11:22:33:44:55 "
        "via lan",
    ],
}


@pytest.fixture
def bundle_json_file(tmp_path):
    path = tmp_path / "complex_network_logs.json"
    path.write_text(json.dumps(_REAL_BUNDLE, indent=4), encoding="utf-8")
    return str(path)


def test_is_json_bundle_path_recognizes_json_extension():
    assert is_json_bundle_path("complex_network_logs.json")
    assert is_json_bundle_path("C:\\Dev\\complex_network_logs.JSON")
    assert not is_json_bundle_path("access.log")
    assert not is_json_bundle_path("template.json.bak")


def test_all_16_real_lines_across_5_vendors_are_recognized(bundle_json_file):
    result = ingest_file(bundle_json_file)
    assert not result.error
    assert len(result.records) == 16  # 3+3+3+4+3, matching _REAL_BUNDLE exactly
    assert not any(r.format == "unrecognized" for r in result.records)


def test_each_vendor_line_matches_its_own_already_supported_format(bundle_json_file):
    result = ingest_file(bundle_json_file)
    formats_by_vendor = {}
    for r in result.records:
        vendor = r.source.rsplit("::", 1)[-1]
        formats_by_vendor.setdefault(vendor, set()).add(r.format)
    assert formats_by_vendor["fortinet"] == {"fortinet_kv_log"}
    assert formats_by_vendor["palo_alto"] == {"palo_alto_csv_log"}
    assert formats_by_vendor["cisco_asa"] == {"cisco_asa_syslog"}
    assert formats_by_vendor["cisco_ios"] == {"cisco_ios_syslog"}
    assert formats_by_vendor["pfsense"] == {"pfsense_filterlog", "pfsense_openvpn", "pfsense_dhcpd"}


def test_one_source_per_top_level_key_not_one_merged_blob(bundle_json_file):
    result = ingest_file(bundle_json_file)
    sources = {r.source for r in result.records}
    assert len(sources) == 5
    for vendor in ("fortinet", "palo_alto", "cisco_asa", "cisco_ios", "pfsense"):
        assert any(s.endswith(f"::{vendor}") for s in sources)


def test_real_severities_extracted_same_as_each_formats_own_verified_behavior(bundle_json_file):
    """Cross-checks against each format's own already-verified severity
    rules (US-25/28/29/30/31), confirming the JSON-bundle wrapper doesn't
    change per-line parsing/severity in any way."""
    result = ingest_file(bundle_json_file)
    by_message_fragment = {r.message: r for r in result.records}

    ips_alert = next(r for r in result.records if "CVE-2021-44228" in r.message)
    assert ips_alert.severity.value == "FATAL"  # fortinet severity="critical"

    palo_threat = next(r for r in result.records if "Log4j Remote Code Execution" in r.message)
    assert palo_threat.severity.value == "FATAL"  # palo_alto THREAT Severity=critical

    asa_deny = next(r for r in result.records if "Deny tcp src outside" in r.message)
    assert asa_deny.severity.value == "WARN"  # cisco_asa severity digit 4

    ios_link_down = next(r for r in result.records if r.format == "cisco_ios_syslog" and "GigabitEthernet0/1, changed state to down" in r.message and "protocol" not in r.message)
    assert ios_link_down.severity.value == "ERROR"  # cisco_ios severity digit 3

    pfsense_block = next(r for r in result.records if r.format == "pfsense_filterlog")
    assert pfsense_block.severity.value == "WARN"  # pfsense action=block


def test_reingesting_the_same_bundle_produces_the_same_dedup_ids(bundle_json_file):
    first = ingest_file(bundle_json_file)
    second = ingest_file(bundle_json_file)
    assert sorted(r.id for r in first.records) == sorted(r.id for r in second.records)


def test_file_no_longer_shows_the_raw_json_syntax_as_the_message(bundle_json_file):
    """Before this fix, every record's message started with the raw `{`
    JSON syntax (per Gal's screenshot) -- confirms that's gone."""
    result = ingest_file(bundle_json_file)
    assert not any(r.message.strip().startswith("{") for r in result.records)


def test_plain_json_object_that_is_not_a_bundle_is_untouched(tmp_path):
    """A real .json file that ISN'T this specific vendor-name -> array-of-
    strings shape must fall through to ordinary ingestion, unaffected by
    this feature -- e.g. this project's own template.json-style content."""
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"hello": "world", "count": 3}), encoding="utf-8")
    assert try_ingest_json_bundle(str(path)) is None
    result = ingest_file(str(path))
    assert not result.error  # never a crash/error, same as before this module existed


def test_flat_json_array_is_not_treated_as_a_bundle(tmp_path):
    path = tmp_path / "data.json"
    path.write_text(json.dumps([1, 2, 3]), encoding="utf-8")
    assert try_ingest_json_bundle(str(path)) is None


def test_array_with_non_string_items_is_not_treated_as_a_bundle(tmp_path):
    """A value array must be ALL strings to count as one bundle member --
    a mixed-type array (e.g. numeric IDs) isn't real log-line content and
    must not be silently mis-flattened into text."""
    path = tmp_path / "mixed.json"
    path.write_text(json.dumps({"data": [1, "two", 3]}), encoding="utf-8")
    assert try_ingest_json_bundle(str(path)) is None


def test_empty_object_is_not_treated_as_a_bundle(tmp_path):
    path = tmp_path / "empty.json"
    path.write_text(json.dumps({}), encoding="utf-8")
    assert try_ingest_json_bundle(str(path)) is None


def test_malformed_json_gives_no_bundle_result_not_a_crash(tmp_path):
    path = tmp_path / "broken.json"
    path.write_text('{"fortinet": ["unterminated', encoding="utf-8")
    assert try_ingest_json_bundle(str(path)) is None
    result = ingest_file(str(path))
    assert not result.error  # falls through to ordinary text ingestion, no crash


def test_non_json_extension_is_never_treated_as_a_bundle(tmp_path):
    path = tmp_path / "complex_network_logs.txt"
    path.write_text(json.dumps(_REAL_BUNDLE), encoding="utf-8")
    assert try_ingest_json_bundle(str(path)) is None


class TestReferenceFileSourcesStreamingFix:
    """2026-08-31 fix -- same root cause/fix as
    archive_ingest.py's own TestReferenceFileSourcesStreamingFix (see
    that class's docstring for the full real-evidence writeup): in
    STREAMING mode (on_chunk given, the real code path IngestWorker
    actually uses), a bundle member that's entirely unrecognized (e.g. a
    "vendor" key whose lines are all plain prose, not real log lines) was
    reported in `reference_file_sources` under the wrong source -- the
    ephemeral temp-extraction path instead of the real, stable
    `<bundle_path>::<member_name>` identity every actually-stored
    record's own `.source` field uses -- so the later database retag
    always matched 0 rows for that member."""

    def test_unrecognized_member_reference_file_source_matches_its_real_stored_records(self, tmp_path):
        path = tmp_path / "bundle.json"
        path.write_text(
            json.dumps(
                {
                    "notes": [
                        "This bundle key is not a real vendor log at all.",
                        "Just plain prose lines, no timestamps or severities.",
                    ],
                    "pfsense": [_REAL_BUNDLE["pfsense"][0]],
                }
            ),
            encoding="utf-8",
        )

        collected_chunks = []
        result = try_ingest_json_bundle(str(path), on_chunk=collected_chunks.append, chunk_size=1)

        assert result is not None
        assert not result.error
        assert result.reference_file_sources, "the 'notes' member should be reported as a reference file"

        stored_sources = {r.source for chunk in collected_chunks for r in chunk}
        for ref_source in result.reference_file_sources:
            assert ref_source in stored_sources, (
                f"reference_file_sources entry {ref_source!r} does not match any "
                f"real stored record source {stored_sources!r} -- the retag would "
                f"match 0 rows"
            )

    def test_unrecognized_member_reference_file_source_is_the_stable_bundle_relative_name(self, tmp_path):
        path = tmp_path / "bundle.json"
        path.write_text(
            json.dumps({"notes": ["Just documentation, no log lines at all."]}),
            encoding="utf-8",
        )

        result = try_ingest_json_bundle(str(path), on_chunk=lambda chunk: None, chunk_size=1)

        assert result is not None
        assert result.reference_file_sources == [f"{path}::notes"]

    def test_recognized_member_is_not_reported_as_a_reference_file(self, tmp_path):
        path = tmp_path / "bundle.json"
        path.write_text(
            json.dumps({"pfsense": [_REAL_BUNDLE["pfsense"][0]]}),
            encoding="utf-8",
        )

        result = try_ingest_json_bundle(str(path), on_chunk=lambda chunk: None, chunk_size=1)

        assert result is not None
        assert result.reference_file_sources == []
