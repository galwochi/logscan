# US-96 -- Proxy Server Logs CSV format support

## Report

Gal uploaded `Proxy_Server_Logs_logs.csv` (and a byte-identical duplicate
`Proxy_Server_Logs_logs_1.csv`) among 7 files and asked to check whether
they were parsing correctly. `ingest_file()` showed 100% of the file
(including the header row) landing in the generic `unrecognized` bucket.

## Investigation

Confirmed shape: `Timestamp,UserIP,URL,HTTPStatusCode,RequestMethod`.
50 of 51 real data lines match with 0 exceptions. The file's own real
final line, `0,POST`, is genuinely malformed/truncated (only 2 of the
expected 5 fields) -- real data corruption in the source, confirmed
directly by inspecting the raw file, correctly left unrecognized rather
than force-matched.

`status_code` is a real, mechanically-extractable 3-digit HTTP status
code, not free text -- a real severity signal via the standard,
widely-documented HTTP status-code convention (RFC 7231 semantics; the
same one virtually every web server's own access-log tooling uses).

## Fix

Added `proxy_server_csv_row` to `LOG_FORMATS` (`_vendored_parsers.py`).
`normalizer.py` builds a readable message recombination (e.g.
`"GET https://example18.com/page0 (user 192.168.2.111) -> 301"`) and
maps severity from `status_code`: 2xx/3xx (success/redirect) -> INFO,
4xx (client error) -> WARN, 5xx (server error) -> ERROR. Any other/
unexpected leading digit is left honestly UNKNOWN.

## Verification

New tests: `tests/test_proxy_server_csv_format.py` (7 tests) -- using
real verbatim lines including the real malformed `0,POST` row, confirming
it correctly stays unrecognized (not force-matched, not crashing), plus
correct message recombination and all 3 severity tiers (2xx/3xx, 4xx,
5xx).

Full regression suite: see US-98's own notes doc for the combined count
covering US-94 through US-98 together.

## Status

RESOLVED. Shipped in v4.9.143 (2026-09-06).

## Test steps (for Gal)

1. Re-import `Proxy_Server_Logs_logs.csv` (or its duplicate -- note both
   files you uploaded are byte-identical, so you likely only need one).
2. In Log Explorer, filter to it as the source. Confirm rows show a
   readable message (method + URL + user IP + status code).
3. Confirm 200/301 rows show Severity: INFO, 404 rows show WARN, and 500
   rows show ERROR.
4. Confirm the file's real final line (`0,POST`, missing most of its
   fields) still shows as unrecognized rather than a garbled or crashed
   row -- that's a real data-quality issue in the source file, not
   something LogScan should paper over by guessing.
