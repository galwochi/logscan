# US-82 -- Honeypot NDJSON log format support (2026-09-03)

Gal uploaded a real file, `honeypot.json` (447MB, 994,692 lines) plus a
Log Explorer screenshot showing every row landing as UNKNOWN severity, an
inferred (fallback) timestamp, and the raw, unparsed JSON object dumped
straight into the Message column -- then asked directly: **"Please add US
to add support in parsing of honeypot logs lines."**

## What the file actually is

Confirmed directly against the complete real file before writing any code
(same "verified against the complete file, never a guess" bar as every
format in this project): a MongoDB extended-JSON NDJSON export -- one
JSON object per physical line -- from an hpfeeds-based honeypot network
(Honeynet-Project-style Glastopf/Amun/Dionaea/Snort sensors feeding one
shared collection). Every one of the 994,692 real lines shares the exact
same top-level key set:

```json
{
  "_id": {"$oid": "<24-hex>"},
  "ident": "<uuid>",
  "timestamp": {"$date": "2014-09-27T05:04:46.363+0000"},
  "normalized": true,
  "payload": "<a JSON-encoded string for 5 of 6 channels, or a raw hex string for the 6th>",
  "channel": "<one of exactly 6 real values>"
}
```

Confirmed mechanically clean across the complete file: 0 bad top-level
JSON lines, 0 malformed timestamps, 0 malformed `_id.$oid` values, 0 bad
embedded-JSON `payload` strings (excluding the one binary channel),
exactly 1 distinct top-level key-set across all 994,692 lines.

## Root cause

Same root cause class as US-35 (JSON bundle)/US-38 (CSV bundle): every
existing `LOG_FORMATS` pattern works line-by-line on a file's own raw text
lines, and this file's actual physical lines are JSON syntax, not bare log
lines -- so no pattern could ever match, regardless of the real event
content sitting inside each JSON object. `json_bundle_ingest.py`'s own
`try_ingest_json_bundle()` already correctly declines this file (a
`json.JSONDecodeError` -- "Extra data" -- on line 2, since NDJSON isn't
one parseable top-level document), so it falls through as designed.

## The 6 real channels (exact field breakdown, from the complete real file)

| Channel | Records | Payload shape |
|---|---|---|
| `glastopf.events` | 7,199 | Web-app honeypot. `pattern`/`request_url`/`request_raw`/`source` (`[ip, port]`); `filename` always null in this data. |
| `amun.events` | 371,317 | Malware/exploit honeypot. `initial` (366,765, no vulnName) or `exploit` (4,552, adds `vulnName`/`shellcodeName`/`downloadMethod`). |
| `snort.alerts` | 40,446 | IDS alerts, JSON-shaped. `source_port`/`destination_port` present only for TCP/UDP (30,963 of 40,446) -- absent for ICMP. |
| `dionaea.connections` | 575,180 | Connection log. `connection_type`: `reject` (437,210) / `connect` (114,355) / `accept` (23,513) / `listen` (102). |
| `dionaea.capture` | 543 | Malware binary capture metadata (`md5`/`sha512`/`url`/endpoints). |
| `mwbinary.dionaea.sensorunique` | 7 | The captured malware binary itself, as raw hex (NOT JSON -- the one exception). Hex length up to 114,688 chars (~57KB). |

Glastopf's real `pattern` distribution: `unknown` 5,782, `head` 836,
`tomcat_manager` 467, `login` 63, `robots` 15, `style_css` 10, `lfi` 6,
`phpinfo` 6, `phpmyadmin` 6, `rfi` 5, `comments` 1, `file_server` 1,
`sqli` 1.

Snort's real `priority` distribution: `"3"` 9,483, `"2"` 30,963 (`"1"`
never occurs in this real file, but is a real, documented value of the
same enum `snort_fast_alert`/`snort_alert_full_header` already handle).

Dionaea's `listen` connection_type is the ONLY value that always carries
an empty `remote_host`/`remote_port: 0` -- confirmed this is Dionaea's own
bind/startup activity, not attacker traffic; every other value always
carries a real remote endpoint.

## Design

New `logscan_desktop_app/honeypot_ingest.py`, mirroring
`json_bundle_ingest.py`'s/`csv_bundle_ingest.py`'s already-proven shape
(itself mirroring `archive_ingest.py`'s) rather than inventing a new
pattern, with one real difference: those two modules convert their
bundled content into synthetic text that already matches some OTHER,
pre-existing `LOG_FORMATS` pattern (a real vendor's own log-line syntax)
-- this file's content has no pre-existing line syntax to reuse (its
physical lines are JSON, and 5 of 6 channels' embedded payloads are JSON
too), so this module also **synthesizes its own fixed, deterministic
single-line-per-record text format**, one new `LOG_FORMATS` pattern per
real channel (`honeypot_glastopf_event`, `honeypot_amun_event`,
`honeypot_snort_alert`, `honeypot_dionaea_connection`,
`honeypot_dionaea_capture`, `honeypot_mwbinary_capture`).

- Detection is a real shape check: since `try_ingest_json_bundle()` always
  sees a `.json` file first and correctly declines this one, this module
  only reaches a `.json` file that isn't a bundle, then requires the first
  20 non-blank lines to EACH parse as a real honeypot record (a JSON
  object with a `timestamp.$date` string and a `channel` string) before
  treating the whole file as one. Any other NDJSON-shaped `.json` file
  fails this check and falls straight through, unaffected.
- One Source per real `channel` value (`<file>::<channel>`, e.g.
  `honeypot.json::glastopf.events`), same "one Source per member"
  convention as US-26/US-35/US-38.
- The 447MB file is streamed through ONCE, top to bottom, writing each
  record's synthetic line straight to a per-channel temp file as it goes
  -- never materializing all 994,692 records in memory at once (unlike
  the existing two bundle-ingest modules, which can afford to hold their
  much smaller real files' content in memory). Each per-channel temp file
  is then run through the exact same, untouched `ingest_file()` pipeline
  every other Source uses.
- Same dedup-id/Source rewrite correctness fix
  `archive_ingest.py`/`json_bundle_ingest.py`/`csv_bundle_ingest.py`
  already prove necessary for a temp-extraction path.
- Never drops a line, never crashes on a malformed one: a line that
  doesn't even parse as a real honeypot record goes into a dedicated
  `honeypot.json::_unparsed` member (falls through to the ordinary
  "unrecognized" bucket); an unrecognized `channel` value, or a known
  channel whose `payload` doesn't parse the way every real line does
  (both purely defensive -- 0 such cases in the real evidence), is kept
  under its own real-channel-named member instead of forcing a match it
  can't satisfy.

## New timestamp format

`$date` is always `%Y-%m-%dT%H:%M:%S.%f%z` shaped (e.g.
`2014-09-27T05:04:46.363+0000`) -- a real ISO8601 timestamp with
milliseconds and a numeric (non-colon) UTC offset, distinct from every
existing `_TIMESTAMP_FORMATS` entry (the closest, `lsp_log`/
`claude_tool_call`'s `%Y-%m-%dT%H:%M:%S.%fZ`, is always literal-Z/no
offset). Added as a new hand-parser (`_hp_iso_ms_offset`) so every
honeypot record gets a real, precisely-parsed timestamp -- never the
`timestamp_fallback` path -- confirmed directly: 0 of 994,692 real records
fell back.

One real, non-obvious wrinkle found while adding this: Python's
`datetime.strptime()` `%z` directive is documented to also accept a bare
`"Z"` as UTC -- meaning the new format STRING `"%Y-%m-%dT%H:%M:%S.%f%z"`
textually overlaps with the existing Z-suffixed format's string under raw
`strptime`, even though the two formats' own fast-path regexes (which
`_parse_timestamp()` always checks first in real usage) are genuinely
disjoint (one requires literal `Z`, the other requires a literal numeric
`[+-]HHMM` offset). `tests/test_parse_timestamp_format_cache.py`'s own
mutual-exclusivity test caught this immediately -- fixed by changing that
test to go through the real dispatch function
(`_try_timestamp_format()`) instead of calling `datetime.strptime()`
directly against every raw format string, which is what the real caching
optimization's correctness argument actually depends on.

## Severity mapping (per channel, mechanically-extractable signals only)

- **glastopf.events**: `pattern == "unknown"` or a benign decoy-asset probe
  (`head`/`login`/`robots`/`style_css`/`comments`/`file_server`) -> INFO;
  a recognized attack-tool signature (`lfi`/`rfi`/`sqli`/`phpmyadmin`/
  `tomcat_manager`) -> WARN.
- **amun.events**: `initial` connection -> INFO; a real `exploit` (always
  carries `vulnName`/`shellcodeName`) -> ERROR.
- **snort.alerts**: reuses `snort_fast_alert`/`snort_alert_full_header`'s
  own standard Priority convention verbatim -- 1->ERROR, 2->WARN,
  3->INFO.
- **dionaea.connections**: `listen` (Dionaea's own bind/startup activity,
  confirmed never carries a real remote endpoint) -> INFO; `reject`/
  `connect`/`accept` (real observed network contact on a honeypot where
  no legitimate traffic is expected) -> WARN.
- **dionaea.capture** / **mwbinary.dionaea.sensorunique**: always ERROR --
  every record in both channels unambiguously means a real malware binary
  was actually captured, no "nothing happened" variant of either event.

## Message construction

No format has a `message` capture group (none of the 6 real channels
carries a free-text message field) -- same situation as this project's
existing Zeek row-data formats. Each format's readable Message is rebuilt
in `normalizer.py` from the real fields its own regex captured, same
"rebuild a clean, readable message from the real captured fields"
convention as `zeek_conn_data_row`/`zeek_modbus_data_row`.
`mwbinary.dionaea.sensorunique`'s message deliberately never dumps the raw
hex payload -- just the real byte count plus a short preview -- matching
this project's established "don't parse raw binary content as text"
precedent (US-29, US-78).

## Verification

Full real 994,692-line file run through `try_ingest_honeypot_ndjson()`
directly (89.7s):

```
total_count: 994692
warnings: 0
error: (none)
format counts: {'honeypot_glastopf_event': 7199, 'honeypot_amun_event': 371317,
  'honeypot_snort_alert': 40446, 'honeypot_dionaea_connection': 575180,
  'honeypot_dionaea_capture': 543, 'honeypot_mwbinary_capture': 7}
severity counts: {'INFO': 383064, 'WARN': 606526, 'ERROR': 5102}
timestamp_fallback tagged records: 0
unrecognized records: 0
```

Every count matches this story's own independent per-channel field
analysis exactly (7,199 + 371,317 + 40,446 + 575,180 + 543 + 7 =
994,692). 0 unrecognized records, 0 fallback timestamps, 0 warnings --
100% real-line coverage, same evidence bar as every other format in this
project.

## Tests

30 new tests in `tests/test_honeypot_ingest.py` -- detection (an ordinary
`.json` document, a JSON-bundle-shaped file, unrelated NDJSON, malformed
JSON, an empty file, a non-`.json` extension, all correctly declined),
full real-shape ingestion (one Source per channel, correct format per
channel, real timestamps parsed not fallback, no raw JSON in Message,
stable dedup ids across re-ingest), every severity branch for all 6
channels (using real lines copied verbatim from Gal's own file, plus one
clearly-labeled synthetic Priority=1 Snort case since that value never
occurs in the real file), the mwbinary byte-count/preview summarization
(including a large synthetic 60,000-byte payload confirming it's never
dumped whole), malformed-line and unrecognized-channel defensive paths
(never dropped), streaming (`on_chunk`) parity with the non-streaming
path, cancellation, and the real `ingest_file()` dispatch wiring. 1
pre-existing test
(`test_parse_timestamp_format_cache.py::test_no_two_named_formats_match_the_same_real_example`)
updated per the timestamp-format wrinkle above.

`tests/test_honeypot_ingest.py`: **30 passed**. Full suite: **1263 passed,
0 regressions** (1233 baseline + 30 new -- see README.md's v4.9.127/US-82
section).

## Deliberately not done

- No attempt to split `dionaea.connections`' severity further by
  `connect`/`accept`/`reject` individually -- Dionaea's own design doesn't
  document one of those three as inherently less significant than the
  others; all three represent real observed network contact.
- No speculative handling for a 7th honeypot channel -- an unrecognized
  `channel` value is captured (never dropped) under its own generic
  Source, honestly UNKNOWN severity, exactly like any other unrecognized
  content in this project, rather than guessing at a format for something
  not actually evidenced.
- No change to `json_bundle_ingest.py`/`csv_bundle_ingest.py` themselves
  -- this is a new, sibling module, not a generalization of either
  existing one (their own container shapes are genuinely different: a
  single JSON document vs. NDJSON).

## Confirmed working in production

2026-09-03 (same day, after v4.9.127 deployment): Gal, direct: "hoenyport
working great you can close the US." Confirmed against his real
`honeypot.json` import on his own machine, not just this project's own
pre-deployment verification. **US-82 status: DONE, closed.**
