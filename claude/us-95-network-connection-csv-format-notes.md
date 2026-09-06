# US-95 -- Virtualization/Switch Log CSV format support

## Report

Gal uploaded `virtualization_log.csv` and `switch_log_log.csv` among 7
files and asked to check whether they were parsing correctly. Both
files' `ingest_file()` results showed 100% of the file (including the
header row itself) landing in the generic `unrecognized` bucket, tagged
`reference_file`.

## Investigation

Both files share the EXACT same column layout --
`Timestamp,Source IP,Destination IP,Source Port,Destination Port,
Protocol,Log Type` -- confirmed against both complete uploaded files
(117 and 81 real data lines respectively), 0 exceptions in either,
differing only in the final `Log Type` column's own value
("Virtualization" vs. "Switch Log"). Checked LogScan's existing
CSV-bundle support (`csv_bundle_ingest.py`, US-38) -- it only activates
for a specific 2-column "Vendor,Log Message" shape and deliberately
doesn't force-match anything else, so this was confirmed as a genuinely
new gap, not a bug in existing support.

No real severity signal exists anywhere in this data -- Protocol
(SSH/HTTP/MySQL/SMTP/FTP) and Log Type are categories, not an
error/warning indicator.

## Fix

Added `network_connection_csv_row` to `LOG_FORMATS`
(`_vendored_parsers.py`) -- one shared format handles both files (and
generalizes to any other real "X Log" value sharing this layout) via a
generic `log_type` capture rather than two near-duplicate entries.
`normalizer.py` builds a readable message recombination (e.g.
`"SSH 130.15.37.33:44986 -> 213.151.155.249:38245 (Virtualization)"`)
since this format has no free-text message field of its own. Severity
stays honestly UNKNOWN -- not fabricated from categories that aren't
actually a severity signal.

Registration order note: this format (and US-96/US-98 below) is
registered BEFORE the more generic `os_event_csv_row` (US-97) -- see
that format's own comment in `_vendored_parsers.py` for the full
collision-avoidance reasoning, confirmed with a standalone cross-format
match-order check across all 4 new formats before writing any of them.

## Verification

New tests: `tests/test_network_connection_csv_format.py` (6 tests) --
using real verbatim lines from both files, confirming: no record
dropped, header row correctly stays unrecognized while data rows are
recognized, the message recombination is correct, both files share the
format correctly, and a genuinely unrelated line still falls back to
unrecognized.

Full regression suite: 1416 passed before this delivery (v4.9.142); see
US-98's own notes doc for the combined post-delivery count covering all
of US-95 through US-98 plus US-94.

## Status

RESOLVED. Shipped in v4.9.143 (2026-09-06).

## Test steps (for Gal)

1. Re-import `virtualization_log.csv` and/or `switch_log_log.csv`.
2. In Log Explorer, filter to one as the source. Confirm rows now show
   a readable message (protocol + source/dest IP:port + log type) instead
   of raw CSV text, and the format no longer shows as `unrecognized`.
3. Confirm Severity honestly shows UNKNOWN for these rows -- this data
   genuinely has no severity signal, so this is correct, not a bug.
