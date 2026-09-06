"""Tests for the 2026-08-21 fix (US-48): recognizing macOS's classic
BSD-syslog TEXT export format ("Jul  1 09:00:55 host process[pid]:
message"), so records shaped like this get a real, named format instead of
falling into the generic "unrecognized" bucket -- and so they can be
tagged and hidden from Log Explorer's default view (same mechanism as the
blank_line fix, US-46), instead of cluttering it with 342,000+ honestly
UNKNOWN-severity rows.

Real bug report: Gal uploaded a real Mac.log (117,283 lines) and asked,
after being shown research confirming this export style structurally has
no severity field at all (Apple's own `log(1)` docs; Gal also confirmed he
no longer has access to the source Mac to re-export a structured version
that WOULD carry real severity): "Its bit bother me. We have too many log
lines that we classifying as unknown. Is there any technical way to solve
it?" -- Gal explicitly chose "declutter only" (no keyword-guessed severity)
when given the options.

All excerpts below are copied verbatim from Gal's real uploaded Mac.log,
confirmed by directly running the new regex against the full file first
(a standalone script, not embedded here) before writing a single line of
production code: 102,768 of 116,735 non-blank lines matched the ordinary
header shape, 4,377 matched the repeat-marker shape, and the remaining
9,590 are tab-indented continuation text that parser_layer.py's existing,
format-agnostic `_looks_like_continuation` (its very first pattern is bare
`^\\s+`) already folds into whatever record is open -- confirmed by the
multiline test below, not assumed.
"""

from logscan_desktop_app._vendored_ingestion.parser_layer import group_into_records
from logscan_desktop_app._vendored_ingestion.normalizer import Normalizer
from logscan_desktop_app._vendored_ingestion.watcher import RawLineEvent
from logscan_desktop_app.search_service import _HIDDEN_BY_DEFAULT_TAGS

# Real content, copied verbatim from the start of Gal's uploaded Mac.log --
# ordinary kernel[0] lines, a symptomsd line, and a host-name change
# (configd) -- covers the plain "process[pid]: message" shape with no
# other wrinkles.
_REAL_PLAIN_HEADER_EXCERPT = """\
Jul  1 09:00:55 calvisitor-10-105-160-95 kernel[0]: AppleThunderboltNHIType2::prePCIWake - power up complete - took 2 us
Jul  1 09:00:55 calvisitor-10-105-160-95 kernel[0]: AirPort: Link Down on awdl0. Reason 1 (Unspecified).
Jul  1 09:00:55 calvisitor-10-105-160-95 symptomsd[215]: -[NetworkAnalyticsEngine _writeJournalRecord:fromCellFingerprint:key:atLOI:ofKind:lqm:isFaulty:] Hashing of the primary key failed. Dropping the journal record.
Jul  1 09:00:55 authorMacBook-Pro configd[53]: setting hostname to "authorMacBook-Pro.local"
"""

# Real content, copied verbatim: three real process names that each embed
# a literal space -- would NOT match a `\\S+` process-name capture, which
# is exactly why the new format's `process` group is deliberately not
# `\\S+`.
_REAL_MULTIWORD_PROCESS_NAME_EXCERPT = """\
Jul  6 08:50:45 calvisitor-10-105-163-253 App Store[36675]: Unknown class FRToolbar in Interface Builder file at path /System/Library/PrivateFrameworks/StoreUI.framework/Resources/Base.lproj/FRStoreViewController.nib.
Jul  1 10:20:00 calvisitor-10-105-160-95 BezelServices 255.10[94]: ASSERTION FAILED: dvcAddrRef != ((void *)0) -[DriverServices getDeviceAddress:] line: 2789
Jul  1 13:49:46 calvisitor-10-105-160-95 QQ jietu plugin[10020]: <INFO> RQD: create user info for daily using
"""

# Real content, copied verbatim: launchd reporting on behalf of a child
# process carries an extra "(child[pid])" segment after its own pid,
# before the colon -- a real wrinkle the plain pattern alone wouldn't
# cover.
_REAL_XPC_LAUNCHD_PARENTHETICAL_EXCERPT = """\
Jul  1 10:13:44 calvisitor-10-105-160-95 com.apple.xpc.launchd[1] (com.apple.CoreLocationAgent[31342]): Endpoint has been activated through legacy launch(3) APIs. Please switch to XPC or bootstrap_check_in(): com.apple.CoreLocation.agent
"""

# Real content, copied verbatim: syslogd's own de-duplication marker line
# -- host and process are both entirely absent, by design (this is
# standard syslogd behavior, not a malformed/truncated line).
_REAL_REPEAT_MARKER_EXCERPT = """\
Jul  1 09:01:00 authorMacBook-Pro kernel[0]: AppleCamIn::handleWakeEvent_gated
Jul  1 09:01:00 --- last message repeated 1 time ---
Jul  1 09:01:00 authorMacBook-Pro kernel[0]: AirPort: Link Up on en0
"""

# Real content, copied verbatim (tabs preserved) from Gal's uploaded
# Mac.log: a WeChat Auto Layout constraint-conflict dump. This is real
# CRLF-terminated source text; the file's lines start with a literal tab
# character, which is why they fall to parser_layer.py's existing generic
# continuation rule (`^\\s+`) rather than needing any Mac.log-specific
# continuation handling.
_REAL_MULTILINE_CONSTRAINT_DUMP_EXCERPT = (
    "Jul  1 10:14:10 calvisitor-10-105-160-95 WeChat[24144]: Unable to simultaneously satisfy constraints:\n"
    "\t(\n"
    "\t    \"<NSAutoresizingMaskLayoutConstraint:0x7f9d64c107d0 h=-&- v=-&- V:[NSScrollView:0x7f9d77a377c0]-(11)-|   (Names: '|':NSView:0x7f9d5deb2520 )>\",\n"
    "\t    \"<NSAutoresizingMaskLayoutConstraint:0x7f9d64c10820 h=-&- v=-&- V:|-(45)-[NSScrollView:0x7f9d77a377c0]   (Names: '|':NSView:0x7f9d5deb2520 )>\"\n"
    "\t)\n"
    "\t\n"
    "\tWill attempt to recover by breaking constraint \n"
    "\t<NSAutoresizingMaskLayoutConstraint:0x7f9d64c10820 h=-&- v=-&- V:|-(45)-[NSScrollView:0x7f9d77a377c0]   (Names: '|':NSView:0x7f9d5deb2520 )>\n"
    "\t\n"
    "\tSet the NSUserDefault NSConstraintBasedLayoutVisualizeMutuallyExclusiveConstraints to YES to have -[NSWindow visualizeConstraints:] automatically called when this happens.  And/or, break on objc_exception_throw to catch this in the debugger.\n"
    "Jul  1 10:14:14 calvisitor-10-105-160-95 SpotlightNetHelper[352]: tcp_connection_destination_handle_tls_close_notify 18 closing socket due to TLS CLOSE_NOTIFY alert\n"
)


# US-94 (2026-09-06): real content, copied verbatim from Gal's uploaded
# Linux_2k.log (a public Linux syslog dataset) -- shares this exact same
# BSD-syslog wire shape (no structural way to tell Mac and Linux syslog
# apart from content alone), so it's recognized by this same
# macos_syslog_text format. Gal asked to check whether these files were
# parsing correctly, then (via AskUserQuestion) chose to have severity
# inferred from real keywords in the message text, applying to both Mac
# and Linux logs sharing this format -- superseding this file's own
# earlier US-48 "always UNKNOWN" conclusion for Mac specifically.
_REAL_LINUX_AUTH_FAILURE_EXCERPT = """\
Jan 04 15:16:01 combo sshd(pam_unix)[19939]: authentication failure; logname= uid=0 euid=0 tty=NODEVssh ruser= rhost=218.188.2.4
Jan 05 12:12:34 combo sshd(pam_unix)[23397]: check pass; user unknown
Jan 05 04:06:18 combo su(pam_unix)[21416]: session opened for user cyrus by (uid=0)
Jan 05 04:06:19 combo su(pam_unix)[21416]: session closed for user cyrus
Jan 05 04:06:20 combo logrotate: ALERT exited abnormally with [1]
"""


def _events_from_text(text):
    events = []
    for i, line in enumerate(text.splitlines(), start=1):
        events.append(
            RawLineEvent(
                source_id="src1",
                file_path="Mac.log",
                line_number=i,
                byte_offset=0,
                raw_text=line,
                detected_at=0.0,
            )
        )
    return events


def test_plain_header_lines_get_the_new_format_not_unrecognized():
    events = _events_from_text(_REAL_PLAIN_HEADER_EXCERPT)
    records = list(group_into_records(events))
    assert len(records) == 4
    assert all(r.format == "macos_syslog_text" for r in records)
    assert all(r.format != "unrecognized" for r in records)


def test_plain_header_fields_are_captured_correctly():
    events = _events_from_text(_REAL_PLAIN_HEADER_EXCERPT)
    records = list(group_into_records(events))
    kernel_record = records[0]
    assert kernel_record.header_fields["host"] == "calvisitor-10-105-160-95"
    assert kernel_record.header_fields["process"] == "kernel"
    assert kernel_record.header_fields["pid"] == "0"
    assert kernel_record.header_fields["message"] == (
        "AppleThunderboltNHIType2::prePCIWake - power up complete - took 2 us"
    )
    configd_record = records[3]
    assert configd_record.header_fields["host"] == "authorMacBook-Pro"
    assert configd_record.header_fields["process"] == "configd"
    assert configd_record.header_fields["pid"] == "53"


def test_multiword_process_names_are_captured_whole_not_truncated():
    """App Store, BezelServices 255.10, and QQ jietu plugin all embed a
    literal space in the real process name -- a `\\S+`-shaped process
    group would have wrongly truncated each of these at the first space."""
    events = _events_from_text(_REAL_MULTIWORD_PROCESS_NAME_EXCERPT)
    records = list(group_into_records(events))
    assert len(records) == 3
    assert all(r.format == "macos_syslog_text" for r in records)
    processes = [r.header_fields["process"] for r in records]
    assert processes == ["App Store", "BezelServices 255.10", "QQ jietu plugin"]


def test_xpc_launchd_parenthetical_child_process_still_matches():
    events = _events_from_text(_REAL_XPC_LAUNCHD_PARENTHETICAL_EXCERPT)
    records = list(group_into_records(events))
    assert len(records) == 1
    record = records[0]
    assert record.format == "macos_syslog_text"
    assert record.header_fields["process"] == "com.apple.xpc.launchd"
    assert record.header_fields["pid"] == "1"
    assert record.header_fields["message"].startswith("Endpoint has been activated")


def test_repeat_marker_line_gets_its_own_recognized_format():
    events = _events_from_text(_REAL_REPEAT_MARKER_EXCERPT)
    records = list(group_into_records(events))
    assert len(records) == 3
    assert records[0].format == "macos_syslog_text"
    assert records[1].format == "macos_syslog_repeat_marker"
    assert records[1].header_fields["count"] == "1"
    assert records[2].format == "macos_syslog_text"


def test_severity_stays_unknown_but_gets_the_no_native_severity_tag():
    events = _events_from_text(_REAL_PLAIN_HEADER_EXCERPT + _REAL_REPEAT_MARKER_EXCERPT)
    normalizer = Normalizer()
    normalized = [normalizer.normalize(r) for r in group_into_records(events)]

    macos_records = [r for r in normalized if r.format in ("macos_syslog_text", "macos_syslog_repeat_marker")]
    assert len(macos_records) == 7  # 4 from the plain excerpt + 3 from the repeat-marker excerpt
    for r in macos_records:
        assert r.severity.value == "UNKNOWN"
        assert "no_native_severity" in r.tags


def test_no_native_severity_tag_is_in_the_hidden_by_default_set():
    """The actual end-to-end point of this whole fix: search_service.py's
    default (no-tag-selected) Log Explorer view must hide these rows,
    same mechanism as blank_line (US-46)."""
    assert "no_native_severity" in _HIDDEN_BY_DEFAULT_TAGS


def test_constraint_dump_folds_into_one_multiline_record_under_wechat():
    """The real evidence that no Mac.log-specific continuation handling
    was needed: parser_layer.py's existing, format-agnostic `^\\s+`
    continuation rule already folds these tab-indented lines into the
    WeChat header record above them."""
    events = _events_from_text(_REAL_MULTILINE_CONSTRAINT_DUMP_EXCERPT)
    records = list(group_into_records(events))

    wechat_records = [r for r in records if "Unable to simultaneously satisfy constraints" in r.header_event.raw_text]
    assert len(wechat_records) == 1
    wechat_record = wechat_records[0]
    assert wechat_record.format == "macos_syslog_text"
    assert wechat_record.is_multiline
    assert "NSAutoresizingMaskLayoutConstraint" in wechat_record.continuation_text
    assert "Will attempt to recover by breaking constraint" in wechat_record.continuation_text
    assert "NSConstraintBasedLayoutVisualizeMutuallyExclusiveConstraints" in wechat_record.continuation_text

    # The real header line right after the dump (SpotlightNetHelper) must
    # be its own separate record, not swallowed into the WeChat dump.
    spotlight_records = [r for r in records if "SpotlightNetHelper" in r.header_event.raw_text]
    assert len(spotlight_records) == 1
    assert spotlight_records[0] is not wechat_record


def test_linux_auth_failure_and_check_pass_get_warn_severity():
    events = _events_from_text(_REAL_LINUX_AUTH_FAILURE_EXCERPT)
    normalizer = Normalizer()
    normalized = [normalizer.normalize(r) for r in group_into_records(events)]
    assert normalized[0].severity.value == "WARN"  # "authentication failure; ..."
    assert normalized[1].severity.value == "WARN"  # "check pass; user unknown"
    assert "no_native_severity" not in normalized[0].tags
    assert "no_native_severity" not in normalized[1].tags


def test_linux_session_opened_and_closed_get_info_severity():
    events = _events_from_text(_REAL_LINUX_AUTH_FAILURE_EXCERPT)
    normalizer = Normalizer()
    normalized = [normalizer.normalize(r) for r in group_into_records(events)]
    assert normalized[2].severity.value == "INFO"  # "session opened for user cyrus ..."
    assert normalized[3].severity.value == "INFO"  # "session closed for user cyrus"


def test_linux_alert_exited_abnormally_gets_error_severity():
    events = _events_from_text(_REAL_LINUX_AUTH_FAILURE_EXCERPT)
    normalizer = Normalizer()
    normalized = [normalizer.normalize(r) for r in group_into_records(events)]
    assert normalized[4].severity.value == "ERROR"  # "ALERT exited abnormally with [1]"
    assert "no_native_severity" not in normalized[4].tags


def test_unmatched_linux_lines_still_stay_unknown_and_tagged():
    """Not every real line matches a known keyword template -- e.g. a
    kernel init message -- and those must still behave exactly as before
    this fix: honestly UNKNOWN, tagged no_native_severity, same as any
    Mac.log line that doesn't match either."""
    events = _events_from_text("Jan 07 14:41:59 combo kernel: Initializing Cryptographic API\n")
    normalizer = Normalizer()
    normalized = [normalizer.normalize(r) for r in group_into_records(events)]
    assert normalized[0].severity.value == "UNKNOWN"
    assert "no_native_severity" in normalized[0].tags


def test_no_bogus_standalone_records_for_the_constraint_dump_lines():
    """Before this excerpt was even a real concern (it was already
    correctly folding via the pre-existing generic continuation rule --
    this test just locks that in as a regression guard now that Mac.log
    lines are recognized instead of falling to "unrecognized"): none of
    the individual constraint-dump lines should appear as their own
    header_event."""
    events = _events_from_text(_REAL_MULTILINE_CONSTRAINT_DUMP_EXCERPT)
    records = list(group_into_records(events))
    header_texts = [r.header_event.raw_text for r in records]
    assert not any(t.strip().startswith("<NSAutoresizingMaskLayoutConstraint") for t in header_texts)
    assert "\tWill attempt to recover by breaking constraint " not in header_texts
