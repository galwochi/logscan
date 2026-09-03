"""Tests for Zeek/Bro conn.log (connection/flow log) support (US-49),
opened 2026-08-23 per Gal: "again there is a log format that we parse as
unknown to all of its log lines" -> "the file is huge conn.log" ->
"it seems like access rules logs".

This is exactly the follow-up US-27's own writeup (zeek_modbus_data_row,
_vendored_parsers.py) predicted at the time: conn.log, dns.log, http.log,
etc. all share Zeek's TSV header framework but use different columns,
and were explicitly left out of scope pending real samples. Gal now has
real samples.

Real data: Gal pasted three batches of real data rows directly (the
source file is "huge", so a representative sample was requested instead
of the whole file, per this project's usual evidence bar). Every real
line pasted has exactly 20 tab-separated fields, 0 exceptions. The lines
below are copied verbatim from what Gal pasted (not reconstructed/typed
by hand), covering 6 real conn_state values seen: SF, S0, REJ, SH,
icmp+OTH, and RSTO (the last two from the 3rd batch, added 2026-08-23
as a follow-up to "it seems that the fix is not complete").

Run with: python -m pytest tests/ -v
"""

import pytest

from logscan_desktop_app.ingest_pipeline import ingest_file

# Verbatim real lines from Gal's first pasted batch.
_REAL_ROWS_BATCH_1 = """\
1331901000.000000\tCCUIP21wTjqkj8ZqX5\t192.168.202.79\t50463\t192.168.229.251\t80\ttcp\t-\t-\t-\t-\tSH\t-\t0\tFa\t1\t52\t1\t52\t(empty)
1331901000.000000\tCsssjd3tX0yOTPDpng\t192.168.202.79\t46117\t192.168.229.254\t443\ttcp\t-\t-\t-\t-\tSF\t-\t0\tdDafFr\t3\t382\t9\t994\t(empty)
1331901000.000000\tCHEt7z3AzG4gyCNgci\t192.168.202.79\t50465\t192.168.229.251\t80\ttcp\thttp\t0.010000\t166\t214\tSF\t-\t0\tShADfFa\t4\t382\t3\t382\t(empty)
1331901000.200000\tCOfSIS1bsh3zWpkbga\t192.168.202.76\t51655\t64.4.23.149\t40006\ttcp\t-\t-\t-\t-\tS0\t-\t0\tS\t1\t52\t0\t0\t(empty)
1331901000.330000\tCA4V0d4Mt2NKAU1n0l\t192.168.202.76\t51658\t157.56.52.15\t40046\ttcp\t-\t3.080000\t0\t0\tS0\t-\t0\tS\t2\t104\t0\t0\t(empty)
"""

# Verbatim real lines from Gal's second pasted batch (REJ evidence).
_REAL_ROWS_BATCH_2 = """\
1332001395.670000\tCqwaCeANx5aZsElIa\t192.168.202.79\t38838\t192.168.229.251\t58739\ttcp\t-\t0.010000\t0\t0\tREJ\t-\t0\tSr\t1\t44\t1\t40\t(empty)
1332001395.680000\tC2j75z4ck0VwDefKQ5\t192.168.202.79\t38838\t192.168.229.254\t4473\ttcp\t-\t-\t-\t-\tS0\t-\t0\tS\t1\t44\t0\t0\t(empty)
1332001395.680000\tCarCph82vEvbAyvVa\t192.168.202.79\t38838\t192.168.229.153\t61587\ttcp\t-\t-\t-\t-\tREJ\t-\t0\tSr\t1\t44\t1\t40\t(empty)
"""

# Verbatim real lines from Gal's third pasted batch (2026-08-23
# follow-up: "it seems that the fix is not complete"). This batch
# independently confirmed the icmp+OTH hypothesis with REAL raw
# tab-separated rows (not just a rendered-message screenshot like the
# first report) -- orig_p/resp_p of 135/136 are real ICMPv6 Neighbor
# Discovery message types (Neighbor Solicitation/Advertisement), and it
# also provided the FIRST real evidence for RSTO, previously only
# "documented, not yet evidenced" in this project's convention.
_REAL_ROWS_BATCH_3 = """\
1332001584.430000\tC2o4Qo2eBXPIuj70ql\tfe80::20c:29ff:fe8e:385a\t135\tfe80::216:47ff:fe9d:f2c2\t136\ticmp\t-\t-\t-\t-\tOTH\t-\t0\t-\t1\t72\t1\t64\t(empty)
1332001646.930000\tCgriYi4dDUUxHmj8kd\t192.168.202.83\t33352\t192.168.206.44\t111\ttcp\t-\t-\t-\t-\tRSTO\t-\t0\tShAR\t3\t164\t1\t60\t(empty)
"""

_REAL_LOG_TEXT = _REAL_ROWS_BATCH_1 + _REAL_ROWS_BATCH_2 + _REAL_ROWS_BATCH_3


@pytest.fixture
def conn_log_file(tmp_path):
    path = tmp_path / "conn.log"
    path.write_text(_REAL_LOG_TEXT, encoding="utf-8")
    return str(path)


def test_no_record_is_dropped(conn_log_file):
    result = ingest_file(conn_log_file)
    assert not result.error
    assert len(result.records) == len(_REAL_LOG_TEXT.splitlines())


def test_all_rows_are_recognized_not_unrecognized(conn_log_file):
    # This is the actual bug Gal reported: before this fix, EVERY real
    # data row fell through to format="unrecognized"/severity=UNKNOWN
    # because zeek_modbus_data_row's pattern requires exactly 8
    # tab-separated fields and conn.log rows have 20.
    result = ingest_file(conn_log_file)
    assert all(r.format == "zeek_conn_data_row" for r in result.records)


def test_data_rows_have_real_timestamps(conn_log_file):
    result = ingest_file(conn_log_file)
    first = result.records[0]
    # Real raw epoch 1331901000.000000 -> 2012-03-16 (UTC).
    assert first.timestamp is not None
    assert first.timestamp.year == 2012
    assert first.timestamp.month == 3
    assert first.timestamp.day == 16
    assert "timestamp_fallback" not in first.tags


def test_message_is_readable_not_raw_tabs(conn_log_file):
    # Same jumbled-tabs problem zeek_modbus_data_row's own fix disclosed
    # -- a conn.log row has no free-text message field, so the raw line's
    # literal tab characters must not leak into the Message column.
    result = ingest_file(conn_log_file)
    first = result.records[0]
    assert "\t" not in first.message
    assert first.message == (
        "tcp - 192.168.202.79:50463 -> 192.168.229.251:80 "
        "state=SH duration=-s bytes=-/- pkts=1/1"
    )


def test_sf_conn_state_gets_severity_info(conn_log_file):
    # Real 2nd line: SF -- normal establishment and termination.
    result = ingest_file(conn_log_file)
    row = next(r for r in result.records if "state=SF" in r.message and "duration=0.010000s" in r.message)
    assert row.severity.value == "INFO"


def test_s0_conn_state_gets_severity_warn(conn_log_file):
    # Real 4th line: S0 -- connection attempt seen, no reply at all.
    result = ingest_file(conn_log_file)
    row = next(r for r in result.records if "64.4.23.149:40006" in r.message)
    assert "state=S0" in row.message
    assert row.severity.value == "WARN"


def test_rej_conn_state_gets_severity_warn(conn_log_file):
    # Real line from the 2nd batch: REJ -- connection attempt rejected.
    result = ingest_file(conn_log_file)
    row = next(r for r in result.records if "58739" in r.message)
    assert "state=REJ" in row.message
    assert row.severity.value == "WARN"


def test_sh_conn_state_gets_severity_warn(conn_log_file):
    # Real 1st line: SH -- SYN then FIN with no SYN-ACK from the responder.
    result = ingest_file(conn_log_file)
    first = result.records[0]
    assert "state=SH" in first.message
    assert first.severity.value == "WARN"


def test_service_dash_is_preserved_not_dropped(conn_log_file):
    # Zeek's own "-" (unset) marker for `service` is real, correct output
    # when it couldn't identify an application protocol -- not something
    # to strip or treat as missing data.
    result = ingest_file(conn_log_file)
    row = next(r for r in result.records if "50463" in r.message)
    assert "192.168.202.79:50463" in row.message


def test_http_service_is_captured(conn_log_file):
    # Real 3rd line: service="http", a genuine identified application
    # protocol, distinct from the "-" rows above.
    result = ingest_file(conn_log_file)
    row = next(r for r in result.records if "50465" in r.message)
    assert row.message.startswith("tcp http ")


def test_icmp_oth_conn_state_gets_severity_info(conn_log_file):
    # Follow-up (2026-08-23, per Gal: "it seems that the fix is not
    # complete" -- his real conn.log.zip ingested hundreds of rows still
    # showing severity=UNKNOWN, every single one visible in his
    # screenshot being icmp traffic with conn_state="OTH". Root cause:
    # ICMP has no TCP handshake flags at all, so Zeek can ONLY ever
    # record "OTH" for an icmp row -- it's not ambiguous, it's the
    # unconditional, expected value, unlike TCP's genuinely-ambiguous OTH.
    # This is now backed by a verbatim real row (_REAL_ROWS_BATCH_3),
    # replacing the earlier reconstructed placeholder -- real orig_p/
    # resp_p of 135/136 are genuine ICMPv6 Neighbor Discovery message
    # types.
    result = ingest_file(conn_log_file)
    row = next(r for r in result.records if "state=OTH" in r.message)
    assert row.message.startswith("icmp ")
    assert row.severity.value == "INFO"


def test_rsto_conn_state_gets_severity_warn(conn_log_file):
    # Real line from the 3rd batch (2026-08-23 follow-up): RSTO -- a
    # real TCP RST (connection reset). Previously this conn_state value
    # was only "documented, not yet evidenced" in Gal's real data; this
    # batch provides the first real evidence for it.
    result = ingest_file(conn_log_file)
    row = next(r for r in result.records if "state=RSTO" in r.message)
    assert row.message.startswith("tcp ")
    assert row.severity.value == "WARN"


def test_tcp_oth_conn_state_gets_severity_info(tmp_path):
    # UPDATE 2026-08-24 (US-49 second follow-up): this used to assert
    # UNKNOWN -- reversed per Gal, after he reviewed a real screenshot of
    # his complete conn.log import (every UNKNOWN row was TCP+OTH access-
    # rule/firewall traffic) and then pasted two further real raw batches
    # (600+ lines total) specifically hunting for a genuinely-ambiguous
    # TCP+OTH counter-example. None was found. Not from Gal's real data
    # directly (a synthetic TCP row, since none of his real pastes
    # happened to include a TCP+OTH line) -- but the classification
    # change itself is evidence-driven, not a guess.
    path = tmp_path / "conn_tcp_oth.log"
    path.write_text(
        "1331901000.000000\tCtcpOthExample\t192.168.1.5\t443\t192.168.1.6\t51000\t"
        "tcp\t-\t-\t-\t-\tOTH\t-\t0\t-\t0\t0\t0\t0\t(empty)\n",
        encoding="utf-8",
    )
    result = ingest_file(str(path))
    assert not result.error
    row = result.records[0]
    assert row.format == "zeek_conn_data_row"
    assert row.severity.value == "INFO"


def test_s1_s2_s3_conn_state_gets_severity_warn(tmp_path):
    # UPDATE 2026-08-24 (second reversal, same day): per Gal, citing
    # Zeek's own documented conn_state semantics directly -- S1 means
    # established but not cleanly terminated (no FIN/ACK or RST teardown
    # observed), S2/S3 mean established with only a one-sided close
    # attempt seen. Same "incomplete/abnormal termination" family SH/SHR
    # and the RSTO group are already WARN for. Not from Gal's real data
    # directly (synthetic rows, same as the RSTR/RSTOS0/RSTRH precedent
    # above) -- the classification is evidence-driven via Zeek's own
    # documented behavior, not a guess.
    for state in ("S1", "S2", "S3"):
        path = tmp_path / f"conn_{state.lower()}.log"
        path.write_text(
            f"1331901000.000000\tC{state}Example\t192.168.1.5\t443\t192.168.1.6\t51000\t"
            f"tcp\t-\t-\t-\t-\t{state}\t-\t0\t-\t0\t0\t0\t0\t(empty)\n",
            encoding="utf-8",
        )
        result = ingest_file(str(path))
        assert not result.error
        row = result.records[0]
        assert row.format == "zeek_conn_data_row"
        assert row.severity.value == "WARN", f"conn_state={state} should be WARN"


def test_malformed_short_row_does_not_crash(tmp_path):
    # Defensive completeness check -- NOT from Gal's real data (every
    # real row Gal pasted has exactly 20 tab-separated fields). A
    # short/malformed row should just fall through to unrecognized,
    # never raise.
    path = tmp_path / "synthetic_conn.log"
    path.write_text("1331901000.000000\tCCUIP21wTjqkj8ZqX5\t192.168.202.79\n", encoding="utf-8")
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "unrecognized"


def test_does_not_collide_with_zeek_modbus_data_row(tmp_path):
    # Sanity guard: a real 8-field modbus.log row must still be
    # recognized as zeek_modbus_data_row, not accidentally swallowed by
    # this new 20-field pattern (or vice versa) now that both exist in
    # LOG_FORMATS.
    path = tmp_path / "modbus.1.log"
    path.write_text(
        "1445499126.906705\tCSRpKp3j1eo85TFtcc\t192.168.2.44\t58606\t192.168.88.61\t502\tunknown-171\t-\n",
        encoding="utf-8",
    )
    result = ingest_file(str(path))
    assert not result.error
    assert result.records[0].format == "zeek_modbus_data_row"
