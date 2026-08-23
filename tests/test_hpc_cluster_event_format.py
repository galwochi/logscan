"""Tests for the v4.9.24 hpc_cluster_numbered_event fix.

Gal reported a new source, HPC.log, showing severity=UNKNOWN across the
board (right after confirming the Zookeeper/logscan.log dedup-on-reingest
fix). His upload of the actual file failed, so per this project's usual
"real bug caught via real data" convention he instead pasted real raw
lines directly -- two separate batches, both used verbatim below.

Shape: "<record_id> <node> <module> <state> <unix_epoch> <flag> <message>",
e.g.:

    372285 Interconnect-1T01 switch_module control 1141674579 1 no recent update
    2567232 Interconnect-1T00 switch_module bcast-error 1074098602 1 Link error
    443680 Interconnect-1N00 switch_module error 1144162586 1 link errors remain up: 4 down: 0
    555 node-228 node status 1145894330 1 not responding
    2560339 gige4 gige temperature 1073219346 1 warning

Root cause: no existing LOG_FORMATS pattern matched this shape at all --
confirmed by ingesting these exact lines before this fix: every one came
back format="unrecognized", severity=UNKNOWN, and (unlike every other
format fixed so far) the timestamp column had nothing to show either,
since the `<unix_epoch>` field ("1141674579") isn't a date string any
existing pattern -- or normalizer.py's strptime-based
`_TIMESTAMP_FORMATS` -- could parse.

Fix: one new `hpc_cluster_numbered_event` pattern, one new
normalizer.py `_parse_timestamp()` fallback for bare Unix epochs, one new
`_SEVERITY_ALIASES` entry ("NORMAL" -> INFO), and one new format-scoped
fallback in `Normalizer.normalize()` for the cases (seen in Gal's real
pasted lines) where severity lives in the bare single-word `message`
field instead of `<state>` -- see `_vendored_parsers.py`'s own comment
on the pattern for the full reasoning on why severity is genuinely split
across two positions in this dataset.

2026-08-23 addendum (US-49): the original fix above was built from only
~96 pasted sample lines (Gal's real HPC.log upload had failed at the
time) and deliberately left every multi-word `<state>`/`message`
combination (e.g. "Link error", "not responding", "fan2 has failed")
UNKNOWN rather than guess. Gal later uploaded the real, complete public
HPC.log (433,489 lines, the LANL/loghub dataset) -- with the real file in
hand, a full frequency analysis of every `<state>`/message value among
its 227,636 UNKNOWN records found a real, evidenced, small-closed-enum
mapping (`_HPC_STATE_SEVERITY` in normalizer.py) for most of what used to
be guessed at, plus two genuinely ambiguous, high-volume calls Gal made
explicitly himself (state="status"/message="configured out" -> INFO;
bare sensor telemetry with no keyword at all -> left UNKNOWN). The tests
below were updated to match: several of the multi-word messages that
used to assert UNKNOWN now resolve to a real severity; the ones that
genuinely still can't be inferred (e.g. "no recent update" under
state="control", which only maps "power/control problem"/"power/control
ok") remain UNKNOWN, on purpose, same as before.

Run with: python -m pytest tests/test_hpc_cluster_event_format.py -v
"""

from logscan_desktop_app.ingest_pipeline import ingest_file

# Real lines, verbatim, pasted by Gal (first batch).
_HPC_LOG_BATCH_1 = (
    "372285 Interconnect-1T01 switch_module control 1141674579 1 no recent update\n"
    "2567232 Interconnect-1T00 switch_module bcast-error 1074098602 1 Link error\n"
    "2582650 Interconnect-1T00 switch_module bcast-error 1074220136 1 Link in reset\n"
    "2582655 Interconnect-1T00 switch_module bcast-error 1074220138 1 Link ok\n"
)

# The one line visible in Gal's very first HPC.log screenshot (state IS a
# real severity word here: "error").
_HPC_LOG_ERROR_LINE = (
    "443680 Interconnect-1N00 switch_module error 1144162586 1 link errors remain up: 4 down: 0\n"
)

# Real lines, verbatim, pasted by Gal (second batch) -- different
# node/module ("node", "gige") and the bare-single-word-message severity
# case (temperature warning/critical/normal).
_HPC_LOG_BATCH_2 = (
    "555 node-228 node status 1145894330 1 not responding\n"
    "372552 gige2 gige fan.failed 1085962184 1 fan2 has failed\n"
    "2560339 gige4 gige temperature 1073219346 1 warning\n"
    "2560336 gige4 gige temperature 1073217844 1 critical\n"
    "2560330 gige7 gige temperature 1073217400 1 normal\n"
)


def _ingest(tmp_path, name, content):
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return ingest_file(str(path))


def test_hpc_log_lines_are_no_longer_tagged_unrecognized(tmp_path):
    result = _ingest(tmp_path, "HPC.log", _HPC_LOG_BATCH_1 + _HPC_LOG_ERROR_LINE + _HPC_LOG_BATCH_2)
    assert not result.error
    assert len(result.records) == 10
    assert all(r.format == "hpc_cluster_numbered_event" for r in result.records)


def test_hpc_log_epoch_timestamp_converts_to_the_correct_real_date(tmp_path):
    result = _ingest(tmp_path, "HPC.log", _HPC_LOG_BATCH_1)
    ts = result.records[0].timestamp
    assert ts is not None
    # 1141674579 -> 2006-03-06 19:49:39 UTC
    assert (ts.year, ts.month, ts.day, ts.hour, ts.minute, ts.second) == (2006, 3, 6, 19, 49, 39)
    assert "timestamp_fallback" not in result.records[0].tags


def test_hpc_log_literal_error_state_resolves_to_real_error_severity(tmp_path):
    result = _ingest(tmp_path, "HPC.log", _HPC_LOG_ERROR_LINE)
    assert result.records[0].severity.value == "ERROR"
    assert result.records[0].message == "link errors remain up: 4 down: 0"


def test_hpc_log_bare_word_temperature_messages_resolve_via_message_fallback(tmp_path):
    result = _ingest(tmp_path, "HPC.log", _HPC_LOG_BATCH_2)
    by_message = {r.message: r.severity.value for r in result.records}
    assert by_message["warning"] == "WARN"
    assert by_message["critical"] == "FATAL"
    assert by_message["normal"] == "INFO"


def test_hpc_log_multiword_messages_now_resolve_via_the_real_file_evidenced_mapping(tmp_path):
    # 2026-08-23 (US-49): bcast-error/status/fan.failed used to all be
    # left UNKNOWN (see the module docstring's addendum) -- a full-file
    # frequency analysis of the real HPC.log found these are each a
    # small, closed, evidenced enum, not a free-text guess: "bcast-error"
    # only ever pairs with "Link ok"/"Link in reset"/"Link error...", and
    # "fan.failed" only ever means the fan actually failed (real ERROR),
    # regardless of the exact message text attached.
    result = _ingest(tmp_path, "HPC.log", _HPC_LOG_BATCH_1 + _HPC_LOG_BATCH_2)
    by_message = {r.message: r.severity.value for r in result.records}
    assert by_message["Link error"] == "WARN"
    assert by_message["Link in reset"] == "WARN"
    assert by_message["Link ok"] == "INFO"
    assert by_message["not responding"] == "WARN"
    assert by_message["fan2 has failed"] == "ERROR"


def test_hpc_log_link_messages_resolve_the_same_way_under_state_error_as_under_state_bcast_error(tmp_path):
    # US-11 (2026-08-23), per Gal's direct review of a real ranked-issues
    # sample: "not every error is FATAL. Link OK should be set with
    # severity = INFO." Real bug, confirmed by grepping the actual
    # HPC.log: "Link ok" / "Link in reset" / "Link error"(+variants)
    # appear under BOTH state="bcast-error" (already correctly handled,
    # see test_hpc_log_multiword_messages_now_resolve_via_the_real_file_
    # evidenced_mapping above) AND state="error" -- the exact same real
    # message text, just recorded under a different category token. Only
    # the bcast-error variant was being reclassified by message content;
    # state="error" resolved straight to ERROR via the generic exact-word
    # match before the message-content check ever got a chance to run.
    # These lines are the real, verbatim shape from the real HPC.log
    # (LANL/loghub dataset), not synthesized.
    lines = (
        "2560338 Interconnect-1N01 switch_module error 1073217896 1 Link ok\n"
        "2567299 Interconnect-1T00 switch_module error 1074098602 1 Link error\n"
        "2567300 Interconnect-1T00 switch_module error 1074098602 1 Link in reset\n"
    )
    result = _ingest(tmp_path, "HPC.log", lines)
    by_message = {r.message: r.severity.value for r in result.records}
    assert by_message["Link ok"] == "INFO"
    assert by_message["Link error"] == "WARN"
    assert by_message["Link in reset"] == "WARN"


def test_hpc_log_other_state_error_messages_are_unaffected_by_the_link_ok_fix(tmp_path):
    # Regression guard: the fix above must not accidentally widen its net
    # to state="error" messages that are NOT one of the three exact "Link
    # ..." patterns -- these are real, unrelated error conditions from the
    # same real file and must stay ERROR.
    lines = (
        "443680 Interconnect-1N00 switch_module error 1144162586 1 link errors remain up: 4 down: 0\n"
        "1 Interconnect-1N00 switch_module error 1144162586 1 Linkerror event interval expired\n"
        "2 Interconnect-1N00 switch_module error 1144162586 1 link errors remain current\n"
    )
    result = _ingest(tmp_path, "HPC.log", lines)
    by_message = {r.message: r.severity.value for r in result.records}
    assert by_message["link errors remain up: 4 down: 0"] == "ERROR"
    assert by_message["Linkerror event interval expired"] == "ERROR"
    assert by_message["link errors remain current"] == "ERROR"


def test_hpc_log_no_recent_update_stays_honestly_unknown(tmp_path):
    # "no recent update" (state="control") is NOT one of the two mapped
    # control messages ("power/control problem"/"power/control ok",
    # per real-file evidence) -- it must stay UNKNOWN rather than be
    # guessed at, exactly like the original v4.9.24 fix's philosophy.
    result = _ingest(tmp_path, "HPC.log", _HPC_LOG_BATCH_1 + _HPC_LOG_BATCH_2)
    by_message = {r.message: r.severity.value for r in result.records}
    assert by_message["no recent update"] == "UNKNOWN"


def test_hpc_log_module_field_populates_the_logger_column(tmp_path):
    result = _ingest(tmp_path, "HPC.log", _HPC_LOG_BATCH_2)
    assert result.records[0].logger == "node"
    assert result.records[2].logger == "gige"


def test_hpc_log_severity_counts_tally_correctly(tmp_path):
    # 2026-08-23 (US-49): updated for the real-file-evidenced mapping --
    # traced by hand against all 10 lines: control/"no recent update"
    # stays UNKNOWN (1); bcast-error's 3 lines resolve WARN/WARN/INFO;
    # the literal state="error" line resolves ERROR (unchanged, alias
    # lookup, predates this fix); status/"not responding" resolves WARN;
    # fan.failed resolves ERROR; the 3 temperature lines (warning/
    # critical/normal) resolve WARN/FATAL/INFO exactly as before, via the
    # pre-existing bare-single-word fallback this fix does not touch.
    # WARN: Link error, Link in reset, not responding, warning (4)
    # INFO: Link ok, normal (2)
    # ERROR: literal error line, fan.failed (2)
    # FATAL: critical (1)
    # UNKNOWN: no recent update (1)
    result = _ingest(tmp_path, "HPC.log", _HPC_LOG_BATCH_1 + _HPC_LOG_ERROR_LINE + _HPC_LOG_BATCH_2)
    assert result.severity_counts == {"UNKNOWN": 1, "ERROR": 2, "WARN": 4, "FATAL": 1, "INFO": 2}


# ==== End-to-end: the real WARN/FATAL/ERROR records must be findable via the UI ====

def test_hpc_log_records_are_findable_via_severity_filter(qtbot, tmp_path):
    from logscan_desktop_app.main_window import MainWindow

    win = MainWindow()
    qtbot.addWidget(win)
    explorer = win._views["explorer"]

    path = tmp_path / "HPC.log"
    path.write_text(_HPC_LOG_BATCH_1 + _HPC_LOG_ERROR_LINE + _HPC_LOG_BATCH_2, encoding="utf-8")
    win._views["add-logs"].ingest_paths([str(path)])
    qtbot.waitUntil(lambda: win.search_service.count() == 10, timeout=15000)

    assert explorer.results_table.rowCount() == 10

    for sev, checkbox in explorer._severity_checks.items():
        checkbox.setChecked(sev == "ERROR")
    # 2026-08-23 (US-49): now 2, not 1 -- the literal state="error" line
    # PLUS "fan2 has failed" (state="fan.failed", now real-file-evidenced
    # ERROR, see test_hpc_log_multiword_messages_now_resolve_via_the_
    # real_file_evidenced_mapping above).
    assert explorer.results_table.rowCount() == 2
