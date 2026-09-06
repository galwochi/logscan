# US-92 -- AWSCTD (malware API-call-sequence) log format support (RESOLVED, v4.9.139)

## Origin

Gal uploaded `awsctd_test_normal.tar.gz` (containing `awsctd_test_normal`,
90,321 lines) and `awsctd_train.txt` (913 lines), plus a screenshot of Log
Explorer showing every row from a file he'd already added named
`awsctd_test_abnormal` (not uploaded this session) at **Severity:
UNKNOWN**, message showing the raw, unparsed line verbatim (e.g.
`AllMalware/010_5_1739,7 10 10 9 3 3 9 10 10`) -- confirming these files
currently fall through to the generic `unrecognized` fallback format
(whole line -> `message`, no native severity, an import-time fallback
timestamp). Then, directly: **"Please open US to add support in awsctd
logs format with correct severity values."**

## Real evidence (both uploaded files, complete, not sampled)

**Shape**, identical in both files, 100% of 91,234 combined lines: exactly
one comma per line, splitting into `<label>,<sequence>` --

```
AllMalwarePlusClean2/400_6_7465,101 101 15 17 40 17 23 23 17 13 23 ...
```

- `<label>` is always `<origin>/<id1>_<id2>_<id3>`, where `<origin>` is
  one of exactly 4 values across both files: `AllMalwarePlusClean`,
  `AllMalwarePlusClean2`, `MalwarePlusClean`, `MalwarePlusClean2`.
- `<sequence>` is a pure space-separated run of integers (10 to 1,000 of
  them per line, confirmed no non-numeric tokens anywhere in either
  file) -- these are Windows API/syscall IDs, the standard shape of the
  public AWSCTD (malware behavior trace) dataset.
- **No timestamp field, no severity field, no free-text message at all**
  -- fundamentally unlike every log format this project has added before
  (HDFS, HealthApp, BGL, etc. all have at least a real timestamp and/or
  recognizable fail/error message templates a severity can be derived
  from). This is raw ML training/eval data, not an application or system
  log in the traditional sense.

**The 4 `<origin>` values are NOT a per-row clean/malicious label.** Each
one is the name of one of the 4 original AWSCTD dataset export files
(`AllMalwarePlusClean(2).csv`/`MalwarePlusClean(2).csv`), each of which
mixes both benign and malicious samples together -- confirmed by
checking: both the "test_normal" file (which Gal's own filename implies
is all-benign) and `awsctd_train.txt` contain rows from all 4 `<origin>`
values in similar proportions, so `<origin>` can't be a clean/malicious
flag or it would perfectly correlate with the file Gal chose to name
"_normal".

**The middle `<id2>` number (e.g. `_6_`, `_2_`) is a per-class sample-
count stratum, not a severity/class flag either.** Only 11 distinct
values appear across `awsctd_train.txt` (010, 020, 040, 060, 080, 100,
200, 400, 600, 800, 1000), each with roughly the same number of rows
(65-104 out of 913) -- consistent with a stratified-sampling scheme
(e.g. "up to N examples per malware family, N chosen from this fixed
list based on how many that family originally had"), not a boolean or
severity signal.

**Conclusion: there is no reliable clean/malicious (or any other
severity) signal inside the row content itself**, in either uploaded
file. The only signal available at all is the one Gal is already using
himself: the **source filename** he chooses when adding a file --
`awsctd_test_normal` vs. `awsctd_test_abnormal` (per his screenshot).

## Design decision -- confirmed with Gal before implementing

Asked directly (AskUserQuestion) rather than guessing: given there's no
severity signal in the row content, use the source filename Gal already
names his own exported files with ("_normal"/"_abnormal")? Gal confirmed:
**"Filename-based."**

## Implementation (shipped, v4.9.139)

1. New `LOG_FORMATS` entry `awsctd_api_call_sequence`
   (`_vendored_parsers.py`) recognizing the
   `<origin>/<id1>_<id2>_<id3>,<space-separated integers>` shape
   structurally (comma-split into exactly 2 fields, second field is
   100% whitespace-separated integers) rather than any keyword/template
   matching, since there's no natural-language content to match against.
2. `normalizer.py`: `message` becomes the label path (e.g.
   `AllMalwarePlusClean2/400_6_7465`) instead of the default raw-line
   fallback, so Log Explorer's message column shows something
   meaningfully searchable/scannable instead of a wall of numbers; the
   raw call-ID sequence stays available unchanged via `raw_line`/the row
   detail view, same "nothing lost, just not duplicated" precedent as
   `zeek_modbus_data_row`/`proxifier_process_event`.
3. `timestamp`: no group captured for this format at all -- continues to
   use the existing fallback-timestamp mechanism (`is_timestamp_fallback`,
   US-77) automatically, same as every other timestamp-less format
   already shipped.
4. `severity`: derived from `os.path.basename(event.file_path).lower()`
   -- `"abnormal"` anywhere in it -> `WARN` (flagged as malicious
   activity, not necessarily an active incident, so `ERROR`/`FATAL` felt
   like overclaiming); `"normal"` (and not `"abnormal"`) -> `INFO`;
   anything else -> stays `UNKNOWN`, unchanged from today, since guessing
   beyond real evidence would violate this project's "never fabricate"
   discipline (US-06). `"abnormal"` checked first so a hypothetical
   filename containing both substrings resolves to the more specific,
   more alarming claim rather than being silently read as benign.

## Verification

Manually confirmed end-to-end against the COMPLETE real uploaded
`awsctd_test_normal` file (90,321 lines, renamed to match Gal's own
`awsctd_test_normal` convention): 100% recognized as
`awsctd_api_call_sequence`, 0 exceptions, every row `INFO` severity,
every row `timestamp_fallback`-tagged, message showing the real label
(e.g. `AllMalwarePlusClean2/400_6_7465`). Also confirmed against the
complete real `awsctd_train.txt` (913 lines, ambiguous filename, no
normal/abnormal hint) -- 100% recognized, every row honestly `UNKNOWN`
severity, not guessed. Also confirmed a copy of the same real content
renamed to `awsctd_test_abnormal` (matching Gal's screenshot's filename,
mechanism-only test since no real abnormal-named file content was
uploaded this session) correctly gets `WARN` on every row.

New `tests/test_awsctd_log_format.py` (10 tests): no record dropped, all
rows recognized, message is the label not the raw sequence (raw_line
still carries the full sequence unchanged), no native timestamp falls
back honestly, normal-named file -> INFO, abnormal-named file -> WARN,
ambiguously-named file -> UNKNOWN (not guessed), a hypothetical
both-substrings filename resolves to WARN (abnormal wins), a malformed
line stays unrecognized rather than force-matched, and a full-length
(162-integer) real-shaped line is recognized (not just the short
excerpts used elsewhere in the file).

Full regression suite (combined with the same session's US-84-followup
severity-index query-plan fix, both delivered in the same v4.9.139
build): 1404 passed, 0 failed.

## Status

**RESOLVED. Shipped in v4.9.139 (2026-09-06).**

## Test steps (for Gal)

1. Re-add (or add for the first time) your `awsctd_test_normal` file in
   v4.9.139. In Log Explorer, confirm every row now shows **INFO**
   severity (not UNKNOWN), and the Message column shows the real label
   (e.g. `AllMalwarePlusClean2/400_6_7465`) instead of the raw number
   sequence -- expand a row to confirm the full API-call sequence is
   still there in the raw line/detail view, just not repeated into the
   Message column.
2. Add your `awsctd_test_abnormal` file. Confirm every row now shows
   **WARN** severity instead of UNKNOWN.
3. If you have any AWSCTD file whose name doesn't say normal/abnormal
   (e.g. `awsctd_train.txt`), confirm it still shows **UNKNOWN**
   severity -- that's honest, not a bug: this format genuinely has no
   way to tell from a file like that alone.
4. Confirm the timestamp column shows an inferred/fallback time (not a
   fabricated real date) for every AWSCTD row, in all 3 files above --
   this format has no real timestamp in the data at all, so a fallback
   is the correct, honest behavior, same as it was before this fix.
