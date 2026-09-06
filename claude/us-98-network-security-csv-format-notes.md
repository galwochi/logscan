# US-98 -- Network Security Appliance Logs CSV format support

## Report

Gal uploaded `Network_Security_Appliances_logs_1.csv` among 7 files and
asked to check whether they were parsing correctly. `ingest_file()`
showed 100% of the file (including the header row) landing in the
generic `unrecognized` bucket.

## Investigation

Confirmed shape: `Timestamp,SourceIP,DestinationIP,Action`. All 50 real
data lines match, 0 exceptions. `Action` is a real, mechanically
extractable enum (values seen: ALLOW, DENY) -- a genuine severity
signal, not free text, and directly analogous to a format this project
already supports: `pfsense_filterlog`'s own `action` field (block/
reject -> WARN, pass -> INFO). This format mirrors that exact
precedent rather than inventing new severity-mapping logic.

## Fix

Added `network_security_csv_row` to `LOG_FORMATS`
(`_vendored_parsers.py`), registered before the more generic
`os_event_csv_row` (US-97) -- see that format's notes doc, and the
in-file comment in `_vendored_parsers.py`, for the full
collision-avoidance reasoning that applies to all 4 of this session's
new CSV formats together.

`normalizer.py` builds a readable message recombination (e.g.
`"ALLOW: 192.168.1.11 -> 203.0.113.193"`) since this format has no
free-text message field of its own, and maps severity from `action`:
DENY/BLOCK/REJECT/DROP -> WARN, ALLOW/PASS/ACCEPT -> INFO. Any other/
unexpected action value is left honestly UNKNOWN rather than guessed.

## Verification

New tests: `tests/test_network_security_csv_format.py` (6 tests) --
using real verbatim lines, confirming: no record dropped, header row
correctly stays unrecognized while data rows are recognized, the
message recombination is correct, ALLOW rows get INFO, DENY rows get
WARN, and a genuinely unrelated line still falls back to unrecognized.

### Combined final regression suite (US-94 through US-98)

Targeted run covering all 5 new/changed format areas plus their
neighbors (`test_authentication_log_csv_format.py`,
`test_os_event_csv_format.py`, `test_network_connection_csv_format.py`,
`test_proxy_server_csv_format.py`, `test_network_security_csv_format.py`,
`test_macos_syslog_format.py`, `test_windows_cbs_log_format.py`): **58
passed**, confirming the `os_event_csv_row` enum-tightening fix (see
US-97's notes) resolved the only real regression found this session,
with no other side effects.

Full project regression suite (`QT_QPA_PLATFORM=offscreen python -m
pytest -q`, all ~1442 tests): run in background after the
`os_event_csv_row` fix to get a final, confirmed clean count before
deployment -- see this doc's own delivery message to Gal for the exact
final pass count, since it completed after this note was drafted.

## Status

RESOLVED. Shipped in v4.9.143 (2026-09-06).

## Test steps (for Gal)

1. Re-import `Network_Security_Appliances_logs.csv` (or the `_1` copy
   you uploaded -- check first whether it's identical to any other copy
   you already have, the same way `Proxy_Server_Logs_logs.csv` and its
   `_1` duplicate were byte-identical this round).
2. In Log Explorer, filter to it as the source. Confirm rows show a
   readable message (action + source IP -> destination IP) instead of
   raw CSV text, and the format no longer shows as `unrecognized`.
3. Confirm ALLOW rows show Severity: INFO and DENY rows show Severity:
   WARN.
4. If you ever import a network security export using an action value
   other than ALLOW/DENY (e.g. a different vendor's own terms), expect
   those specific rows to show UNKNOWN severity rather than a guess --
   let me know the real value and I'll extend the mapping with
   evidence, the same way DENY/ALLOW were added from your real file.

## Summary across US-94 through US-98 (all shipped together in v4.9.143)

| US | Format | Source file(s) | What changed |
|----|--------|-----------------|--------------|
| US-94 | `macos_syslog_text` (shared Mac/Linux) | `Linux_2k.log` (+ real Mac.log) | Severity inferred from real auth/session/alert keywords |
| US-95 | `network_connection_csv_row` | `virtualization_log.csv`, `switch_log_log.csv` | New format, no severity signal (honestly UNKNOWN) |
| US-96 | `proxy_server_csv_row` | `Proxy_Server_Logs_logs.csv` | New format, severity from HTTP status code |
| US-97 | `os_event_csv_row` | `Operating_System_Logs_logs.csv` | New format, severity from event enum (closed-enum fix mid-session) |
| US-98 | `network_security_csv_row` | `Network_Security_Appliances_logs.csv` | New format, severity from action enum |
