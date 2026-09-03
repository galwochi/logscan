"""Tests for zeek_smtp_data_row / zeek_ssh_data_row / zeek_tunnel_data_row
/ zeek_signatures_data_row / zeek_ftp_data_row (US-75, added 2026-09-01).

Gal, after the app_stats.log/http.log fix (US-74): uploaded two batches
of real Zeek `.log.gz` files (smtp, signatures, tunnel, ssl, ssh in the
first; ssl, ssh, smtp, signatures, ftp, dns in the second -- ssl and dns
already supported) with no accompanying text at first; asked directly
whether to open a separate US for the rest, and Gal confirmed twice:
"yes please open US for every format that we don't support yet."

Real lines below are excerpted verbatim from those uploads (all five
real files carry NO #separator/#fields/#types header/footer at all --
pure tab-separated data rows from the first byte to the last, a real,
disclosed difference from every other Zeek format already supported
here -- see _vendored_parsers.py's own US-75 writeup for the full
field-count/content evidence backing each column layout below).

Run with: python -m pytest tests/test_zeek_smtp_ssh_tunnel_signatures_ftp_log_format.py -v
"""
from logscan_desktop_app.ingest_pipeline import ingest_file

# smtp.log -- three real rows: a 221 (2xx), a 250 (2xx), and a 502 (5xx).
_SMTP_LOG = (
    "1331902024.070000\tCtoBox4y93gvzs9sZb\t192.168.202.79\t44926\t192.168.229.251\t25\t1\tnmap.scanme.org\t-\t-\t-\t-\t-\t-\t-\t-\t-\t-\t-\t-\t221 2.0.0 Exchange.hec.net Service closing transmission channel\t192.168.229.251,192.168.202.79\t-\t(empty)\tF\n"
    "1331903966.750000\tCYzIJQ2jEjdAEfDB65\t192.168.202.110\t57127\t192.168.27.102\t25\t1\tmail.nessus.org\t-\t-\t-\t-\t-\t-\t-\t-\t-\t-\t-\t-\t250 ubuntu.localdomain\t192.168.27.102,192.168.202.110\t-\t(empty)\tF\n"
    "1331903996.920000\tCgS6Agpvy2YuahpJ2\t192.168.202.110\t57358\t192.168.27.102\t25\t1\t-\t-\t-\t-\t-\t-\t-\t-\t-\t-\t-\t-\t-\t502 5.5.2 Error: command not recognized\t192.168.27.102,192.168.202.110\t-\t(empty)\tF\n"
)

# ssh.log -- two real rows: a "failure" status, then an "undetermined" one.
_SSH_LOG = (
    "1331901011.840000\tCTHcOo3BARDOPDjYue\t192.168.202.68\t53633\t192.168.28.254\t22\tfailure\tINBOUND\tSSH-2.0-OpenSSH_5.0\tSSH-1.99-Cisco-1.25\t-\t-\t-\t-\t-\n"
    "1331901866.390000\tCzObM5KRfxDBicrK1\t192.168.202.79\t44642\t192.168.229.101\t22\tundetermined\tINBOUND\t-\tSSH-2.0-OpenSSH_5.8p1 Debian-7ubuntu1\t-\t-\t-\t-\t-\n"
)

# tunnel.log -- a real DISCOVER/CLOSE pair for the same real uid.
_TUNNEL_LOG = (
    "1331903907.840000\tCAZ2pG3tEWcozhPPzi\t192.168.202.110\t60807\t192.168.27.25\t3544\tTunnel::TEREDO\tTunnel::DISCOVER\n"
    "1331903967.840000\tCAZ2pG3tEWcozhPPzi\t192.168.202.110\t60807\t192.168.27.25\t3544\tTunnel::TEREDO\tTunnel::CLOSE\n"
)

# signatures.log -- the one real row Gal's upload contains.
_SIGNATURES_LOG = (
    "1331903612.500000\t192.168.28.100\t1138\t192.168.202.96\t443\t"
    "Signatures::Sensitive_Signature\twindows_reverse_shell\t"
    "192.168.28.100: ATTACK-RESPONSES Microsoft cmd.exe banner (reverse-shell originator)\t"
    "Microsoft Windows XP [Version 5.1.2600]\\x0d\\x0a(C) Copyright 1985-2001 Microsoft Corp.\\x0d\\x0a\\x0d\\x0aC:\\WINDOWS\\system32>\t-\t-\n"
)

# ftp.log -- three real rows: a 227 (2xx), a 550 (5xx), and a 421 (4xx).
_FTP_LOG = (
    "1331903558.160000\tCNFo204HUpVHDn1qt2\t192.168.203.45\t34433\t192.168.21.101\t21\tanonymous\tIEUser@\tPASV\t-\t-\t-\t227\tEntering Passive Mode (192,168,21,101,219,204).\tT\t192.168.203.45\t192.168.21.101\t56268\t-\n"
    "1331905499.210000\tCup8D83JUM166udWb\t192.168.202.102\t4379\t192.168.21.101\t21\tftp\tpassword@example.com\tDELE\tftp://192.168.21.101/.ftpduBnga4\t-\t-\t550\t/.ftpduBnga4: Operation not permitted\t-\t-\t-\t-\t-\n"
    "1331909486.050000\tCD7iIHLhcGHmUK6T9\t192.168.202.102\t4125\t192.168.22.152\t21\t<unknown>\t-\tPORT\t92040001,92040001,92040001,92040001,92040001,92040001,92040001,92040001,92040001,92040001,92040001,92060006,92080001,92120010,92150015,92000015,92040002,92050002,92060010,92000002,92050008,92120013,92020014,92030012,92000005,92050010,92070004,92140015,92110008,92040004,92050010,92030002,92030007,92080011,92150010,92100015,92070005,92140010,92100015,92070005,92140007,92150015,92140007,92080012,92030006,92040007,92000000,92020013,92070000,92040002,92000000,2\t-\t-\t421\tLogin time exceeded. Closing control connection.\t-\t-\t-\t-\t-\n"
)


def _ingest(tmp_path, name, content):
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return ingest_file(str(path))


# ---------- smtp.log ----------

def test_smtp_data_rows_match_their_own_format(tmp_path):
    result = _ingest(tmp_path, "smtp.log", _SMTP_LOG)
    data_rows = [r for r in result.records if r.format == "zeek_smtp_data_row"]
    assert len(data_rows) == 3


def test_smtp_2xx_reply_gets_info_severity(tmp_path):
    result = _ingest(tmp_path, "smtp.log", _SMTP_LOG)
    data_rows = [r for r in result.records if r.format == "zeek_smtp_data_row"]
    assert data_rows[0].severity.value == "INFO"  # 221
    assert data_rows[1].severity.value == "INFO"  # 250


def test_smtp_5xx_reply_gets_error_severity(tmp_path):
    result = _ingest(tmp_path, "smtp.log", _SMTP_LOG)
    data_rows = [r for r in result.records if r.format == "zeek_smtp_data_row"]
    assert data_rows[2].severity.value == "ERROR"  # 502


def test_smtp_message_shows_helo_and_reply(tmp_path):
    result = _ingest(tmp_path, "smtp.log", _SMTP_LOG)
    data_rows = [r for r in result.records if r.format == "zeek_smtp_data_row"]
    assert "nmap.scanme.org" in data_rows[0].message
    assert "221" in data_rows[0].message


# ---------- ssh.log ----------

def test_ssh_data_rows_match_their_own_format(tmp_path):
    result = _ingest(tmp_path, "ssh.log", _SSH_LOG)
    data_rows = [r for r in result.records if r.format == "zeek_ssh_data_row"]
    assert len(data_rows) == 2


def test_ssh_failure_status_gets_warn_severity(tmp_path):
    result = _ingest(tmp_path, "ssh.log", _SSH_LOG)
    data_rows = [r for r in result.records if r.format == "zeek_ssh_data_row"]
    assert data_rows[0].severity.value == "WARN"


def test_ssh_undetermined_status_gets_info_severity(tmp_path):
    result = _ingest(tmp_path, "ssh.log", _SSH_LOG)
    data_rows = [r for r in result.records if r.format == "zeek_ssh_data_row"]
    assert data_rows[1].severity.value == "INFO"


def test_ssh_message_shows_client_and_server_versions(tmp_path):
    result = _ingest(tmp_path, "ssh.log", _SSH_LOG)
    data_rows = [r for r in result.records if r.format == "zeek_ssh_data_row"]
    assert "SSH-2.0-OpenSSH_5.0" in data_rows[0].message


# ---------- tunnel.log ----------

def test_tunnel_data_rows_match_their_own_format_not_modbus(tmp_path):
    # The real collision this story fixes: before it, tunnel.log's
    # 8-field rows silently mis-matched zeek_modbus_data_row (also 8
    # fields, registered earlier, fully generic groups).
    result = _ingest(tmp_path, "tunnel.log", _TUNNEL_LOG)
    data_rows = [r for r in result.records if r.format == "zeek_tunnel_data_row"]
    assert len(data_rows) == 2
    assert not any(r.format == "zeek_modbus_data_row" for r in result.records)


def test_tunnel_discover_and_close_both_get_info_severity(tmp_path):
    result = _ingest(tmp_path, "tunnel.log", _TUNNEL_LOG)
    data_rows = [r for r in result.records if r.format == "zeek_tunnel_data_row"]
    assert data_rows[0].severity.value == "INFO"  # DISCOVER
    assert data_rows[1].severity.value == "INFO"  # CLOSE


def test_tunnel_message_shows_tunnel_type_and_action(tmp_path):
    result = _ingest(tmp_path, "tunnel.log", _TUNNEL_LOG)
    data_rows = [r for r in result.records if r.format == "zeek_tunnel_data_row"]
    assert "Tunnel::TEREDO" in data_rows[0].message
    assert "Tunnel::DISCOVER" in data_rows[0].message


# ---------- signatures.log ----------

def test_signatures_data_row_matches_its_own_format(tmp_path):
    result = _ingest(tmp_path, "signatures.log", _SIGNATURES_LOG)
    data_rows = [r for r in result.records if r.format == "zeek_signatures_data_row"]
    assert len(data_rows) == 1


def test_signatures_sensitive_signature_gets_warn_floor(tmp_path):
    result = _ingest(tmp_path, "signatures.log", _SIGNATURES_LOG)
    data_rows = [r for r in result.records if r.format == "zeek_signatures_data_row"]
    assert data_rows[0].severity.value == "WARN"


def test_signatures_multiple_sig_responders_gets_error_documented_not_yet_evidenced(tmp_path):
    content = _SIGNATURES_LOG.replace(
        "Signatures::Sensitive_Signature", "Signatures::Multiple_Sig_Responders"
    )
    result = _ingest(tmp_path, "signatures.log", content)
    data_rows = [r for r in result.records if r.format == "zeek_signatures_data_row"]
    assert data_rows[0].severity.value == "ERROR"


def test_signatures_message_shows_sig_id_and_event_msg(tmp_path):
    result = _ingest(tmp_path, "signatures.log", _SIGNATURES_LOG)
    data_rows = [r for r in result.records if r.format == "zeek_signatures_data_row"]
    assert "windows_reverse_shell" in data_rows[0].message
    assert "reverse-shell originator" in data_rows[0].message


# ---------- ftp.log ----------

def test_ftp_data_rows_match_their_own_format_not_ssl(tmp_path):
    # The real collision this story fixes: before it, ftp.log's 19-field
    # rows silently mis-matched zeek_ssl_data_row (also 19 fields,
    # registered earlier, fully generic groups).
    result = _ingest(tmp_path, "ftp.log", _FTP_LOG)
    data_rows = [r for r in result.records if r.format == "zeek_ftp_data_row"]
    assert len(data_rows) == 3
    assert not any(r.format == "zeek_ssl_data_row" for r in result.records)


def test_ftp_2xx_reply_gets_info_severity(tmp_path):
    result = _ingest(tmp_path, "ftp.log", _FTP_LOG)
    data_rows = [r for r in result.records if r.format == "zeek_ftp_data_row"]
    assert data_rows[0].severity.value == "INFO"  # 227


def test_ftp_5xx_reply_gets_error_severity(tmp_path):
    result = _ingest(tmp_path, "ftp.log", _FTP_LOG)
    data_rows = [r for r in result.records if r.format == "zeek_ftp_data_row"]
    assert data_rows[1].severity.value == "ERROR"  # 550


def test_ftp_4xx_reply_gets_warn_severity(tmp_path):
    result = _ingest(tmp_path, "ftp.log", _FTP_LOG)
    data_rows = [r for r in result.records if r.format == "zeek_ftp_data_row"]
    assert data_rows[2].severity.value == "WARN"  # 421


def test_ftp_message_shows_command_and_reply(tmp_path):
    result = _ingest(tmp_path, "ftp.log", _FTP_LOG)
    data_rows = [r for r in result.records if r.format == "zeek_ftp_data_row"]
    assert "PASV" in data_rows[0].message
    assert "227" in data_rows[0].message


# ---------- regression: existing modbus.log / ssl.log still parse correctly ----------

def test_modbus_log_still_parses_correctly_after_the_tunnel_collision_fix(tmp_path):
    modbus_log = (
        "#separator \\x09\n"
        "#set_separator\t,\n"
        "#empty_field\t(empty)\n"
        "#unset_field\t-\n"
        "#path\tmodbus\n"
        "#open\t2016-08-11-19-37-52\n"
        "#fields\tts\tuid\tid.orig_h\tid.orig_p\tid.resp_h\tid.resp_p\tfunc\texception\n"
        "#types\ttime\tstring\taddr\tport\taddr\tport\tstring\tstring\n"
        "1445499126.906705\tCSRpKp3j1eo85TFtcc\t192.168.2.44\t58606\t192.168.88.61\t502\tunknown-171\t-\n"
        "#close\t2016-08-11-19-40-07\n"
    )
    result = _ingest(tmp_path, "modbus.log", modbus_log)
    data_rows = [r for r in result.records if r.format == "zeek_modbus_data_row"]
    assert len(data_rows) == 1


def test_ssl_log_still_parses_correctly_after_the_ftp_collision_fix(tmp_path):
    ssl_log = (
        "#separator \\x09\n"
        "#set_separator\t,\n"
        "#empty_field\t(empty)\n"
        "#unset_field\t-\n"
        "#path\tssl\n"
        "#open\t2014-04-03-10-13-08\n"
        "#fields\tts\tuid\tid.orig_h\tid.orig_p\tid.resp_h\tid.resp_p\tversion\tcipher\tserver_name\tsession_id\tsubject\tissuer_subject\tnot_valid_before\tnot_valid_after\tlast_alert\tclient_subject\tclient_issuer_subject\tcert_hash\tvalidation_status\n"
        "#types\ttime\tstring\taddr\tport\taddr\tport\tstring\tstring\tstring\tstring\tstring\tstring\ttime\ttime\tstring\tstring\tstring\tstring\tstring\n"
        "1328740484.827867\tCfWjIr2GXsTKDs5DZe\t192.168.106.10\t1047\t64.20.38.90\t443\t-\t-\t-\t-\t-\t-\t-\t-\tclose_notify\t-\t-\t-\t-\n"
        "#close\t2014-04-03-10-13-08\n"
    )
    result = _ingest(tmp_path, "ssl.log", ssl_log)
    data_rows = [r for r in result.records if r.format == "zeek_ssl_data_row"]
    assert len(data_rows) == 1
    assert data_rows[0].severity.value == "INFO"
