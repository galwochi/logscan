# US-93 -- Windows CBS log format support (Windows_2k.log)

## Report

Gal, directly: "Please open US to add support in windows.log files."
This followed two Log Explorer screenshots of LogScan v4.9.140 showing
`Windows_2k.log` rows with Severity: **N/A** and the Timestamp column
displaying the app's own inferred/fallback value (italic orange styling,
matching the app's existing timestamp-fallback convention) instead of the
real date visible right in the Message column, plus the real, complete
`Windows_2k.log` file itself (2,000 lines).

## Investigation

Read the complete uploaded file directly (not just the screenshot
excerpt) and confirmed, with zero exceptions across all 2,000 lines:

```
2016-09-28 04:30:30, Info                  CBS    Loaded Servicing Stack v6.1.7601.23505 with Core: C:\Windows\winsxs\amd64_microsoft-windows-servicingstack_31bf3856ad364e35_6.1.7601.23505_none_681aa442f6fed7f0\cbscore.dll
2016-09-28 04:30:31, Info                  CSI    00000001@2016/9/27:20:30:31.455 WcpInitialize (wcp.dll version 0.0.0.6) called (stack @0x7fed806eb5d @0x7fef9fb9b6d @0x7fef9f8358f @0xff83e97c @0xff83d799 @0xff83db2f)
```

Shape: `<timestamp>, <level>    <component>    <message>` -- this is the
well-known public loghub "Windows_2k.log" dataset, a real Windows
CBS/component-based-servicing log.

- **Timestamp**: plain `YYYY-MM-DD HH:MM:SS`, no fraction, no timezone,
  present on all 2,000 lines. This is already one of `_parse_timestamp()`'s
  registered formats (`normalizer.py`'s `_TIMESTAMP_FORMATS[1]` /
  `_TIMESTAMP_FAST_PARSERS[1]`) -- no new timestamp format string needed.
- **Severity**: a real, native `level` field, literally the word `Info`
  on all 2,000 real lines in this sample (padded with variable trailing
  whitespace to line up in a fixed-width column). Unlike US-92's AWSCTD
  format (which had NO native severity signal anywhere and required
  confirming a filename-based design decision with Gal via
  AskUserQuestion before implementing), this format has a real severity
  word right there in every line -- no design decision needed, no
  guessing. The regex captures this as a generic `\w+` token rather than
  hardcoding "Info", since the same underlying Windows CBS log source can
  emit other levels (e.g. "Error", "Warning") in other captures -- a real
  `CBS.log` from Gal's own machine, already on file in this project from
  2026-08-09, confirms the same format/vendor.
- **Component**: a short all-caps token, `CBS` (1,973 of 2,000 lines) or
  `CSI` (27 of 2,000). Not treated as a fixed enum -- other component
  values exist in real Windows CBS logs in the wild.
- **Message**: free text. Some lines embed their own secondary,
  different-looking timestamp inside the message itself (CSI's
  `00000001@2016/9/27:20:30:31.455`) -- confirmed this is never
  confused with the record's real leading timestamp, since the regex's
  `timestamp` group only ever captures the leading
  `YYYY-MM-DD HH:MM:SS` before the first comma. Some lines also contain
  embedded commas in the message itself (e.g.
  `...6.1.1.2, ApplicableState: 0, CurrentState:0`) -- confirmed these
  are not mistaken for a field separator and truncated.

**Collision check**: verified the new format's detection regex cannot
misfire against any existing registered format, and no existing format's
real sample lines can accidentally match the new regex (checked every
format whose regex starts with a plain `YYYY-MM-DD HH:MM:SS` prefix --
all of them require either a millisecond suffix, a bracket-wrapped
timestamp, or a specific enum word immediately after the timestamp that
a CBS line's `Info`/`Error`/etc. would never match).

**Why Severity showed "N/A" specifically (not "UNKNOWN")**: traced the
exact mechanism. No format matched these lines before this fix, so every
line became its own `unrecognized` record with a genuinely empty
`header_fields` dict (no `timestamp` key at all). Because ALL lines in
the file failed to match anything, the whole file got tagged
`reference_file` (a deliberate all-or-nothing check -- a real log that's
mostly parsed correctly never trips this). The Explorer view's row
renderer then shows the literal string `"N/A"` specifically when a
record carries the `reference_file` tag (as opposed to plain `UNKNOWN`,
which is what an individual unmatched line shows otherwise) -- a
UI-only relabeling meaning "this isn't a severity we could find in a
file we couldn't parse at all," not a real severity value. The Timestamp
column's fallback value came from the same empty-`header_fields` path:
with no `timestamp` group captured, `_parse_timestamp(None)` returns
`None`, so the app fell back to ingestion time (when the line was
observed), tagged `timestamp_fallback` -- not the file's real embedded
date.

## Fix

1. `logscan_desktop_app/_vendored_ingestion/_vendored_parsers.py`:
   appended a new `windows_cbs_log_row` entry to `LOG_FORMATS`:
   ```python
   ("windows_cbs_log_row", re.compile(
       r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}), "
       r"(?P<level>\w+)\s+"
       r"(?P<component>\S+)\s+"
       r"(?P<message>.*)$")),
   ```
2. `logscan_desktop_app/_vendored_ingestion/normalizer.py`: added a
   `windows_cbs_log_row` branch (copying the existing
   `healthapp_step_log_row` precedent) so the component (CBS/CSI/etc.)
   stays visible/searchable in the Message column instead of being
   silently dropped: `raw_message = f"[{component}] {header.get('message')}"`.
3. No changes needed to `_TIMESTAMP_FORMATS`/`_TIMESTAMP_FAST_PARSERS` or
   `_SEVERITY_ALIASES` -- both already cover this format's exact
   timestamp shape (`%Y-%m-%d %H:%M:%S`) and severity word (`"INFO"` is
   already a registered alias key mapping to `Severity.INFO`). This is
   the simplest severity case of any format added in this project so
   far -- every other recent format (US-85/86/87/88/92) needed its own
   severity-mapping fallback block because it lacked a real native
   severity word.

## Verification

New tests: `tests/test_windows_cbs_log_format.py` (8 tests, using the
real verbatim uploaded lines) -- confirm: no record is dropped, all
rows recognized as `windows_cbs_log_row`, `Info` maps to `Severity.INFO`,
the component prefix is kept in the Message column, the real leading
timestamp is parsed correctly and is NOT confused with the CSI message's
own embedded sub-timestamp, a message with an embedded comma is not
truncated, the file no longer gets the all-unrecognized
`reference_file` tag, and a genuinely unrelated synthetic line still
correctly falls back to `unrecognized` (not force-matched).

Full regression suite: **1415 passed, 0 failed** (up from 1407 -- the
+8 are this US's new tests; every previously-passing test still passes
unchanged).

## Status

RESOLVED. Shipped in v4.9.141 (2026-09-06).

## Test steps (for Gal)

1. Re-import your `Windows_2k.log` file (Add Logs, or however you
   originally added it) -- if it was already imported before this
   update, you can re-submit the same file; already-imported unchanged
   content will still correctly dedupe, but the rows themselves will now
   show real values instead of the old placeholder ones. (If you'd
   rather see it cleanly, delete/re-add the source in Explorer's source
   list first, or import into a fresh test database.)
2. Open Log Explorer and filter/search for `Windows_2k.log` as the
   source. Confirm the Severity column now shows real values (Info) for
   every row, not N/A.
3. Confirm the Timestamp column now shows the real date/time from each
   line (starting around 2016-09-28 04:30:30) in normal (non-italic,
   non-orange) styling -- not the app's inferred/fallback style.
4. Open a CSI-component row's Message text and confirm it still shows
   the row's real message content prefixed with `[CSI]` (and `[CBS]` for
   CBS rows), including the full detail (stack addresses, package names,
   etc.) -- nothing should be truncated or dropped.
5. If you have a real Windows CBS.log from another machine with actual
   Error/Warning lines in it (not just Info), try importing it too --
   those rows should now show their real Error/Warning severity, not
   just Info, since severity is read directly from each line rather than
   assumed to always be "Info."
