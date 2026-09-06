# US-94 -- Linux/Mac BSD syslog: severity inferred from real message keywords

## Report

Gal uploaded 7 files (`Linux_2k.log` plus 6 CSV log files) and asked
"Please run a check on the attached log files and let me know if we are
parsing them correctly." Checking `Linux_2k.log` via `ingest_file()`
showed all 2,000 lines matching the existing `macos_syslog_text` format
(the same BSD-syslog shape used for a real Mac.log, US-48) but with
Severity: UNKNOWN on every single row and the format labeled
`macos_syslog_text` for clearly Linux content.

## Investigation

Confirmed `Linux_2k.log` (a public loghub Linux syslog dataset) is
structurally identical to macOS's classic BSD-syslog text export --
`MMM DD HH:MM:SS host process[pid]: message`, no year, no severity
column -- there is genuinely no way to tell the two apart from content
alone. US-48 had already decided (with Gal's explicit choice) that this
format's severity should stay honestly UNKNOWN rather than guess from
message text, for the Mac case specifically. Re-examining with real
Linux content revealed real, closed message templates that DO carry
implicit severity signal, unlike Mac.log's own content:

- `authentication failure; ...` (489 of 2,000 lines) -- a failed SSH auth
  attempt.
- `check pass; user unknown` (117 lines) -- a failed login attempt.
- `Kerberos authentication failed` (23 lines), `Authentication failed
  from <IP> (<IP>): ...` (15+8 lines) -- more failed-auth variants.
- `ALERT exited abnormally with [N]` (43 lines) -- a real crashed-process
  report from logrotate.
- `session opened for user X by (uid=N)` / `session closed for user X`
  (43+43+43+36+36 lines across several real users) -- routine session
  lifecycle events, not errors.

Flagged this to Gal directly before implementing: since this format is
shared between Mac and Linux content with no structural way to
distinguish them, adding keyword-based severity here would necessarily
apply to BOTH -- superseding US-48's Mac-specific "always UNKNOWN"
decision. Confirmed via AskUserQuestion: "Apply to both" (the
recommended option).

## Fix

`normalizer.py` gets a new severity block, scoped to
`record.format == "macos_syslog_text"`:

- `authentication failure` / `authentication failed` / `check pass; user
  unknown` (case-insensitive) anywhere in the message -> WARN.
- `alert` AND `abnormally` (case-insensitive) both present -> ERROR.
- `session opened` / `session closed` (case-insensitive) -> INFO.
- Anything else stays honestly UNKNOWN -- not every possible syslog
  message is classified, only these known, evidenced templates.

The existing `no_native_severity` tag (used to hide these rows from Log
Explorer's default view, US-48) is now scoped to
`and severity is Severity.UNKNOWN` instead of being unconditional on
`record.format` alone -- a record that DID get a real, keyword-inferred
severity must not still be tagged/hidden as if it had none.
`macos_syslog_repeat_marker` (the "--- last message repeated N times
---" lines, which have no message content to infer from) is unaffected
and keeps its existing UNKNOWN + tagged behavior.

## Verification

New tests: `tests/test_macos_syslog_format.py`
(`test_linux_auth_failure_and_check_pass_get_warn_severity`,
`test_linux_session_opened_and_closed_get_info_severity`,
`test_linux_alert_exited_abnormally_gets_error_severity`,
`test_unmatched_linux_lines_still_stay_unknown_and_tagged`) -- using real
verbatim `Linux_2k.log` lines. All 9 pre-existing tests in this file
(covering the real Mac.log excerpts) still pass unchanged, confirming
none of Gal's real Mac.log excerpt lines happen to match any of the new
keyword templates.

Full regression suite: run alongside US-95 through US-98 (see that
delivery's own notes for the combined count).

## Status

RESOLVED. Shipped in v4.9.143 (2026-09-06).

## Test steps (for Gal)

1. Re-import `Linux_2k.log`. In Log Explorer, filter to it as the
   source.
2. Confirm lines containing "authentication failure" or "check pass;
   user unknown" now show Severity: WARN.
3. Confirm "session opened"/"session closed" lines show Severity: INFO.
4. Confirm the "ALERT exited abnormally with [1]" line shows Severity:
   ERROR.
5. Confirm other lines (e.g. kernel init messages) still honestly show
   UNKNOWN -- not every line should now have a severity, only the ones
   with a real, recognizable keyword.
6. If you still have your real Mac.log, re-check a few of its
   authentication/session-related lines (if any) -- they'll now also get
   real severities under this same logic, since it applies to both logs
   sharing this format.
