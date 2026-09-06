# US-97 -- Operating System Logs CSV format support

## Report

Gal uploaded `Operating_System_Logs_logs.csv` among 7 files and asked to
check whether they were parsing correctly. `ingest_file()` showed 100%
of the file (including the header row) landing in the generic
`unrecognized` bucket.

## Investigation

Confirmed shape: `Timestamp,Hostname,Event,Details`. All 50 real data
lines match, 0 exceptions. `Event` is a real, literal word already in
the data (values seen: Error, Login, Logout, File Access).

## Fix

Added `os_event_csv_row` to `LOG_FORMATS` (`_vendored_parsers.py`),
registered LAST among the 4 new CSV formats added this session
(US-95/96/97/98), since it is structurally the most permissive of the
four (only 4 comma-separated fields, sharing the same leading
`timestamp,` prefix as the others).

**Correction made during verification (this was originally shipped
with a generic `[^,]+` capture for `event`, then tightened -- see the
full incident below).** The `event` field is now a CLOSED ENUM:
`Error|Login|Logout|File Access`, matching only the real values
observed in Gal's uploaded file -- the same discipline already used
elsewhere in this project (`authentication_log_csv_row`,
`pfsense_filterlog`) specifically to avoid a generic capture
over-matching lines that belong to other formats.

### The regression this caught, and why

The ORIGINAL version of this format used a fully generic `[^,]+`
capture for `event`, reasoned as "other real OS event exports could use
different words than this sample's Error/Login/Logout/File Access."
That reasoning was wrong in practice: the full regression suite (not my
own targeted tests -- those all passed) caught it swallowing two of
`authentication_log_csv_row`'s OWN pre-existing tests,
`test_malformed_status_value_stays_unrecognized_not_guessed` and
`test_malformed_auth_method_value_stays_unrecognized_not_guessed` in
`tests/test_authentication_log_csv_format.py`. Both tests feed a
synthetic line such as `2023-11-24 17:49:23,User1,Fingerprint,Success`
and assert it stays `unrecognized`, deliberately proving that an
unexpected/malformed value for THAT format isn't force-matched. My
format's permissive 4-field, `timestamp,` prefixed shape matched these
synthetic lines too, and because `os_event_csv_row` is real (registered
before `authentication_log_csv_row` never actually collides in real
Gal data), it silently stole them: `AssertionError: assert
'os_event_csv_row' == 'unrecognized'`.

The general lesson (now called out directly in the in-file comment):
any sufficiently generic CSV format sharing a common prefix with other
CSV formats will end up swallowing OTHER formats' own defensive
"malformed value" test fixtures, since those synthetic lines still
satisfy the generic shape. Closed enums are the fix, not just for
correctness against real data, but specifically to avoid this kind of
cross-format collision.

Fixed by tightening `event` to `Error|Login|Logout|File Access`.
Re-verified: `tests/test_authentication_log_csv_format.py` +
`tests/test_os_event_csv_format.py` +
`tests/test_network_connection_csv_format.py` +
`tests/test_proxy_server_csv_format.py` +
`tests/test_network_security_csv_format.py` +
`tests/test_macos_syslog_format.py` +
`tests/test_windows_cbs_log_format.py` together = **58 passed**. Also
re-ran ingestion directly against the real uploaded file:
`Counter({'os_event_csv_row': 50, 'unrecognized': 1})` -- the 1
unrecognized is the header row, exactly as expected.

`normalizer.py` keeps hostname/event visible in the Message column
(e.g. `"[Host9] [Error] Details for event 0"`) and maps severity
directly from the real `event` word: "error" anywhere in it
(case-insensitive) -> ERROR; everything else (Login/Logout/File
Access) -> INFO, the routine/expected case.

## Verification

New tests: `tests/test_os_event_csv_format.py` (6 tests) -- using real
verbatim lines covering all 4 real event values, confirming correct
message recombination and severity mapping for each.

Full regression suite: see US-98's own notes doc for the combined
final count covering US-94 through US-98 together (re-run after this
fix).

## Status

RESOLVED. Shipped in v4.9.143 (2026-09-06).

## Test steps (for Gal)

1. Re-import `Operating_System_Logs_logs.csv`.
2. In Log Explorer, filter to it as the source. Confirm rows show a
   readable message with hostname and event type visible.
3. Confirm "Error" event rows show Severity: ERROR, and Login/Logout/
   File Access rows show Severity: INFO.
4. If you ever import an OS event export using a different word for
   `Event` than Error/Login/Logout/File Access, expect those rows to
   stay `unrecognized` rather than being guessed at -- let me know if
   that happens and I'll add the new value as a real, evidenced case
   rather than opening the field back up to a generic capture (which is
   exactly what caused a real bug this round).
