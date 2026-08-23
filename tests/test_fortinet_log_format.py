"""Tests for Fortinet FortiGate syslog log support (US-28, opened
2026-08-19 after Gal uploaded complex_network_logs.json -- the same
multi-vendor sample content as complex_network_logs.txt (US-25's pfSense
source), repackaged as a JSON bundle -- with: "I think its of fortinet
but not fully sure").

Real data, not a guess: the first section of both complex_network_logs.txt
and complex_network_logs.json is FortiGate's own key=value syslog format,
confirmed by the real devname="FG100F" FortiGate device field. This US is
scoped to Fortinet only -- the other formats in the same file (Palo Alto,
Cisco ASA, Cisco IOS) are separate stories (US-29/US-30/US-31).

The 3 real Fortinet lines, one of each subtype, share one fixed
date/time/devname/devid/logid/type/subtype/level prefix (FortiOS's own
documented field order) before the fields that vary by log type:
    date=2026-06-08 time=14:32:10 devname="FG100F" devid="FG100F3E20000123" logid="0000000013" type="traffic" subtype="forward" level="notice" vd="root" srcip=192.168.1.50 ... action="accept" ...
    date=2026-06-08 time=14:33:15 devname="FG100F" devid="FG100F3E20000123" logid="0004010002" type="utm" subtype="ips" level="alert" vd="root" srcip=185.220.101.5 ... attack="Apache.Log4j.Error.Log.Remote.Code.Execution" ... severity="critical" msg="vulnerability CVE-2021-44228 detected"
    date=2026-06-08 time=14:34:02 devname="FG100F" devid="FG100F3E20000123" logid="0003010005" type="utm" subtype="webfilter" level="warning" vd="root" srcip=192.168.1.75 ... action="block" ...

CAVEAT, same class as US-25/pfSense's: only 3 real sample lines from a
file that reads as curated multi-vendor demo data, not a raw production
FortiGate syslog capture -- flagged to re-verify against a real, complete
FortiGate log file once available.

Run with: python -m pytest tests/ -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

# Real content, verbatim, from Gal's complex_network_logs.txt/.json uploads --
# the full "=== Fortinet Log Samples ===" section exactly as it appears.
_REAL_LOG_TEXT = """\
=== Fortinet Log Samples ===
date=2026-06-08 time=14:32:10 devname="FG100F" devid="FG100F3E20000123" logid="0000000013" type="traffic" subtype="forward" level="notice" vd="root" srcip=192.168.1.50 srcport=54321 srcintf="port2" dstip=93.184.216.34 dstport=443 dstintf="port1" proto=6 action="accept" policyid=1 policyname="Internal_to_WAN" sessionid=12345 sentbyte=520 recvbyte=1450 transip=203.0.113.5 transport=54321 dur=30
date=2026-06-08 time=14:33:15 devname="FG100F" devid="FG100F3E20000123" logid="0004010002" type="utm" subtype="ips" level="alert" vd="root" srcip=185.220.101.5 srcport=49152 srcintf="wan1" dstip=172.16.10.22 dstport=8080 dstintf="dmz" proto=6 action="dropped" policyid=10 attack="Apache.Log4j.Error.Log.Remote.Code.Execution" srcmac=00:50:56:ab:cd:ef severity="critical" msg="vulnerability CVE-2021-44228 detected"
date=2026-06-08 time=14:34:02 devname="FG100F" devid="FG100F3E20000123" logid="0003010005" type="utm" subtype="webfilter" level="warning" vd="root" srcip=192.168.1.75 srcport=51123 srcintf="port2" dstip=104.244.42.1 dstport=443 dstintf="port1" proto=6 action="block" policyid=1 url="https://proxy-unblocker.com" category=24 catdesc="Proxy Avoidance"

=== Palo Alto Log Samples ===
1,2026-06-08T14:35:02.100Z,012901000001,TRAFFIC,end,2026-06-08,10.0.0.15,198.51.100.5,0.0.0.0,0.0.0.0,Corporate_Access,Admin,,ssl,vsys1,trust,untrust,ethernet1/2
"""


@pytest.fixture
def fortinet_log_file(tmp_path):
    path = tmp_path / "complex_network_logs.txt"
    path.write_text(_REAL_LOG_TEXT, encoding="utf-8")
    return str(path)


def test_traffic_forward_line_is_recognized(fortinet_log_file):
    result = ingest_file(fortinet_log_file)
    assert not result.error
    records = [r for r in result.records if r.format == "fortinet_kv_log"]
    assert len(records) == 3
    traffic = records[0]
    assert traffic.message == (
        'vd="root" srcip=192.168.1.50 srcport=54321 srcintf="port2" '
        'dstip=93.184.216.34 dstport=443 dstintf="port1" proto=6 '
        'action="accept" policyid=1 policyname="Internal_to_WAN" '
        "sessionid=12345 sentbyte=520 recvbyte=1450 transip=203.0.113.5 "
        "transport=54321 dur=30"
    )


def test_traffic_forward_notice_level_maps_to_info(fortinet_log_file):
    """Real value: level="notice" on the routine accepted-traffic line."""
    result = ingest_file(fortinet_log_file)
    records = [r for r in result.records if r.format == "fortinet_kv_log"]
    assert records[0].severity.value == "INFO"


def test_utm_ips_alert_level_maps_to_fatal(fortinet_log_file):
    """Real value: level="alert" on the UTM/IPS CVE-2021-44228 detection
    line -- FortiOS's own documented severity scale, ALERT already
    aliased to FATAL in the existing generic _SEVERITY_ALIASES table."""
    result = ingest_file(fortinet_log_file)
    records = [r for r in result.records if r.format == "fortinet_kv_log"]
    assert records[1].severity.value == "FATAL"


def test_utm_webfilter_warning_level_maps_to_warn(fortinet_log_file):
    """Real value: level="warning" on the webfilter block line."""
    result = ingest_file(fortinet_log_file)
    records = [r for r in result.records if r.format == "fortinet_kv_log"]
    assert records[2].severity.value == "WARN"


def test_real_timestamp_is_extracted_not_ingestion_time(fortinet_log_file):
    """Unlike pfSense's year-less BSD syslog envelope, FortiGate's date=/
    time= fields carry a full real date -- no timestamp_fallback tag
    expected."""
    result = ingest_file(fortinet_log_file)
    records = [r for r in result.records if r.format == "fortinet_kv_log"]
    assert records[0].timestamp is not None
    assert records[0].timestamp.year == 2026
    assert records[0].timestamp.month == 6
    assert records[0].timestamp.day == 8
    assert records[0].timestamp.hour == 14
    assert records[0].timestamp.minute == 32
    assert records[0].timestamp.second == 10
    assert "timestamp_fallback" not in records[0].tags


def test_utm_ips_message_preserves_real_attack_and_cve_text(fortinet_log_file):
    result = ingest_file(fortinet_log_file)
    records = [r for r in result.records if r.format == "fortinet_kv_log"]
    assert 'attack="Apache.Log4j.Error.Log.Remote.Code.Execution"' in records[1].message
    assert 'msg="vulnerability CVE-2021-44228 detected"' in records[1].message


def test_other_vendor_sections_remain_unaffected(fortinet_log_file):
    """Scoped to Fortinet only -- the Palo Alto line included in this
    fixture (for realism, same file layout Gal actually uploaded) must
    NOT be misrecognized as fortinet_kv_log or any other new format."""
    result = ingest_file(fortinet_log_file)
    palo_alto_line = [
        r for r in result.records
        if r.raw_line.startswith("1,2026-06-08T14:35:02.100Z")
    ]
    assert len(palo_alto_line) == 1
    assert palo_alto_line[0].format != "fortinet_kv_log"


def test_emergency_level_alias_maps_to_fatal():
    """EMERGENCY is a real, documented FortiOS level value not yet
    evidenced in one of Gal's real sample lines -- defensively verified
    here (clearly labeled as not-yet-real-world-evidenced), same pattern
    already used for pfsense_filterlog's pass/reject/malformed-CSV
    defensive tests."""
    from logscan_desktop_app._vendored_ingestion.normalizer import (
        Severity,
        _normalize_severity,
    )

    assert _normalize_severity("emergency") == Severity.FATAL
    assert _normalize_severity("EMERGENCY") == Severity.FATAL
