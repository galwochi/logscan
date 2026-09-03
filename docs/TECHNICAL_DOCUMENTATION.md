# LogScan Technical Documentation

Internal/technical reference for LogScan's architecture, data model, and
extension points. For how to use the app, see `USER_GUIDE.md`.

## Architecture overview

LogScan is a single-process PySide6 (Qt for Python) desktop application,
fully offline (no networking imports anywhere in the shipped app — verified
by an AST-based scan before every delivered build). Data flows through six
components:

```
File Watcher/Tailer -> Parser Layer -> Normalization/Tagging/Redaction
    -> Storage & Index (SQLite + FTS5) -> Detection Engine -> UI views
                                                            -> OS Notification
```

1. **File Watcher/Tailer** (`_vendored_ingestion/watcher.py`) — detects new
   files dropped via Add Logs and, for archives (`.zip`/`.tar(.gz)`/`.gz`/
   `.rar`/`.7z`) and bundles (CSV/JSON "log bundles"), extracts/unwraps each
   inner file into its own Source before handing it to the parser layer.
2. **Parser Layer** (`_vendored_ingestion/_vendored_parsers.py`) — a
   `LOG_FORMATS` list of `(format_name, compiled_regex)` pairs, tried in
   order per line; the first match wins. An unmatched line is kept as a raw,
   fully-searchable record tagged `format="unrecognized"`, never dropped.
3. **Normalization/Tagging/Redaction** (`_vendored_ingestion/normalizer.py`)
   — converts each raw regex match into a `NormalizedLogRecord` (schema
   below): parses the format-specific timestamp text into a real
   timezone-aware `datetime`, derives a severity, redacts sensitive values
   (card numbers, tokens, etc.), and assigns tags (e.g. reference-file,
   macOS-declutter).
4. **Storage & Index** (`_vendored_storage/`) — SQLite with an FTS5
   full-text index over `message`/`raw_line`, plus a `log_records` table
   indexed on `timestamp`/`severity`/`source`. Large imports stream/chunk
   records into storage (20,000-record chunks) rather than holding an
   entire file's parsed records in memory at once.
5. **Detection Engine** (`_vendored_detection/`, `_vendored_ranking/`) —
   clusters matching error/warning records into "issues"
   (`_vendored_detection/clustering.py`) and scores/ranks them
   (`_vendored_ranking/scoring.py`) via a documented, deterministic,
   pure-function formula weighing severity, occurrence count, recency, and
   novelty (first-seen-recently). Also evaluates user-defined alert rules
   against new records as they're ingested.
6. **UI views** (`views/`) — five PySide6 views (Add Logs, Log Explorer,
   Overview Dashboard, Issues, Alert Center) sharing one `SearchService`
   facade over the storage layer. All real DB writes/long-running reads run
   on background `QThread`s (never the UI thread), so the app never
   freezes waiting on disk or lock contention.

## Data model: NormalizedLogRecord

Every ingested log line becomes one record with this schema
(`_vendored_ingestion/normalizer.py`):

| Field | Type | Meaning |
|---|---|---|
| `id` | str | Deterministic hash of source path + byte offset + line number — the same file re-imported never creates duplicate rows. |
| `timestamp` | datetime or None | Parsed, timezone-aware. `None` falls back to ingestion time (tagged "Inferred timestamp") when the format has no parseable date (e.g. a bare time-of-day with no year). |
| `severity` | enum | `INFO` / `WARN` / `ERROR` / `FATAL` / `UNKNOWN`. |
| `source` | str | The file (or `archive/inner_file`, or `file::bundle_key` for JSON bundles) this record came from. |
| `logger` | str or None | Logger/component name, when the format has one. |
| `message` | str | The human-readable message text (reconstructed for formats with no free-text field, e.g. access logs). |
| `stack_trace` | str or None | Multi-line continuation text folded into the record above it (e.g. a Java stack trace). |
| `tags` | list[str] | e.g. `reference_file` (a non-log data file, not a parsing failure), redaction markers. |
| `raw_line` | str | The original, unmodified line as read from the file. |
| `format` | str | Which `LOG_FORMATS` pattern matched (or `"unrecognized"`). |
| `redacted_fields` | list[str] | Which sensitive-value categories were redacted in this record, if any. |
| `file_offset`, `line_number` | int | Position within the source file. |
| `ingested_at` | float | Unix timestamp of when this record was actually imported. |

## Query language reference

Log Explorer's search box (`_vendored_query/`) supports:

- Free text: `timeout` (matches against `message`/`raw_line` via FTS5)
- Field filters: `severity:ERROR`, `source:app.log`, `logger:MyClass`
- Boolean operators: `AND`, `OR`, `NOT` (`NOT` binds tightest); adjacent
  bare terms are implicitly ANDed
- Parenthesized grouping: `(severity:ERROR OR severity:FATAL) AND
  source:app.log`
- IN-list shorthand: `severity:(ERROR,FATAL)` — equivalent to
  `severity:ERROR OR severity:FATAL`
- Quoted values for anything containing spaces or commas:
  `source:"payment service"`

An unsupported symbol (e.g. bare `+` or `|`, not part of `AND`/`OR`/`NOT`)
raises a `QueryError` naming the exact problem rather than silently
compiling to an unmatchable literal term.

## Supported log formats reference

48 formats as of this writing, each a `(name, compiled_regex)` entry in
`_vendored_ingestion/_vendored_parsers.py`'s `LOG_FORMATS` list, grouped
below by category. Every format was added against real, evidenced sample
log content (never guessed from a format's public spec alone) — see the
corresponding `claude/us-*-notes.md` project doc for each format's full
root-cause/evidence writeup.

**Application / Java / log4j-style (Skybox, generic log4j):**
`skybox_trace`, `skybox_error_full`, `skybox_level_module_event`,
`skybox_level_dash`, `skybox_timestamp_context`, `skybox_bracket_component`,
`skybox_timestamp_msg` — Skybox application/error log's several real
header shapes (multi-line stack traces, `LEVEL module: event`, `LEVEL -
message`, timestamp+context/component variants).

**Big-data / cluster (Hadoop, Spark, Zookeeper, OpenStack, HPC):**
`zookeeper_dash_level_bracket_context` (Apache ZooKeeper `LEVEL
[context]` lines), `log4j_style_level_bracket_thread` (generic log4j
`LEVEL [thread] logger - message`, also matches most Hadoop/YARN
container logs), `spark_log4j_slash_timestamp` (Apache Spark's `/`-style
log4j timestamp variant), `hpc_cluster_numbered_event` (HPC cluster
numbered/sequenced event lines), `openstack_nova_service_log` (OpenStack
Nova service log lines), `java_uncaught_exception` (raw `Exception in
thread ...` dumps), `log4j_internal_diagnostic` (log4j's own internal
self-diagnostic error lines), `yarn_expired_token_detail` /
`yarn_system_time_sync_note` (Hadoop YARN token-expiry / system-time-sync
notes), `hdfs_datanode_namenode_log` (HDFS DataNode/NameNode log lines,
`yymmdd HHMMSS PID LEVEL component: message`).

**Network/security vendor devices:**
`pfsense_filterlog` (pfSense firewall filter CSV log), `pfsense_openvpn`,
`pfsense_dhcpd` (pfSense OpenVPN / DHCP daemon logs), `fortinet_kv_log`
(FortiGate syslog, key=value pairs), `palo_alto_csv_log` (PAN-OS
TRAFFIC/THREAT/URL CSV log), `cisco_asa_syslog`, `cisco_ios_syslog` (Cisco
ASA / IOS syslog).

**Web/proxy access logs:**
`web_access_log_ncsa` (Apache/Nginx NCSA Common/Combined access log),
`squid_native_access_log` (Squid proxy cache's native 10-field access log,
not NCSA-format).

**Zeek/Bro network capture logs:**
`zeek_modbus_meta_line` / `zeek_modbus_data_row` (Modbus ICS/SCADA
capture), `zeek_conn_data_row` (`conn.log` connection records),
`zeek_dns_data_row`, `zeek_http_data_row`, `zeek_files_data_row`,
`zeek_notice_data_row` (security notices), `zeek_weird_data_row` (protocol
anomalies).

**IDS:**
`snort_fast_alert` — Snort/Suricata's classic one-line-per-alert "fast
alert" output format.

**macOS:**
`macos_syslog_text` (classic BSD-syslog text export, no severity field —
declutter-only, see that format's own notes), `macos_syslog_repeat_marker`
(syslogd's own "last message repeated N times" de-duplication line).

**Dev tools:**
`pycharm_bracket_iso` (PyCharm IDE log), `claude_tool_call` (Claude Code
tool-call log), `mcp_crash_jsonl` (MCP server crash log, JSONL),
`lsp_log` (Language Server Protocol log), `unix_date_message` (generic
Unix `date`-style timestamp + message).

**Windows system/installer:**
`mm_dd_yyyy_colon` (generic `MM-DD-YYYY HH:MM: message`), `com_plus`
(Windows COM+ event log, `COM+[timestamp]: message`), `poqexec` (Windows
post-OOBE installer log), `office_telemetry_tsv` (Office/Windows
telemetry TSV export), `zopener` (a Windows system component log,
`[pid:tid:timestamp] message` shape).

**Security tools:**
`kavremover_trace` (Kaspersky KAVRemover uninstall-tool trace log, date
derived from the filename since the log itself carries no date).

## Extending LogScan: adding a new log format

This project's standing rule: **every new format is added against real,
complete sample content, never guessed from a spec or a screenshot.** The
process:

1. Get a real, complete sample file (or several representative pasted
   lines) — a single screenshot's visible text is not sufficient evidence.
2. Write a compiled regex matching the line's real shape, and verify the
   match rate against the *complete* file with a standalone script before
   writing any product code — disclose any real lines that don't match
   (don't force-match edge cases just to hit 100%).
3. Add the `(format_name, pattern)` entry to `LOG_FORMATS` in
   `_vendored_ingestion/_vendored_parsers.py`, ordered so more specific
   patterns are tried before more general ones that could also match.
4. If the format needs a new timestamp shape, add it to
   `_TIMESTAMP_FORMATS` in `normalizer.py`.
5. If the format has no severity field of its own, add a format-scoped
   fallback rule in `normalizer.py` (e.g. deriving severity from an HTTP
   status code, an action field, or similar) — only when there's a real,
   evidenced, safely-inferable signal; otherwise leave it honestly
   UNKNOWN rather than guess.
6. Write tests using the real sample content verbatim (never synthetic
   made-up lines) in a new `tests/test_<format>_format.py`.
7. Run the full suite (`QT_QPA_PLATFORM=offscreen python -m pytest tests/
   -q`) and update README.md's changelog with the new version's writeup.

## Testing

Run the full suite with:

```
QT_QPA_PLATFORM=offscreen python -m pytest tests/ -q
```

(`QT_QPA_PLATFORM=offscreen` is required in any headless/CI environment —
Qt needs a display otherwise.) The suite is organized as one test file per
log format (built from real sample content, never synthetic), plus test
files per module (storage, search, detection, ranking, alerting, every UI
view). No `fixtures/` directory of separate sample files is used by
convention — each test embeds its own real, verbatim excerpted content
inline with a comment citing which real upload/paste it came from, so a
test's evidence is visible right next to the assertion it backs.

## Build & packaging

- Version is tracked in `logscan_desktop_app/__init__.py`
  (`__version__`/`__build_date__`), shown in the window title and status
  bar so a screenshot always identifies its exact build.
- A delivered build is a zip of the repo excluding `.git`/`__pycache__`/
  `.pytest_cache`/`.mypy_cache`/scratch directories, verified via a fresh
  extraction (checking the version string, scanning for accidental
  networking imports via `ast`, and running the full test suite) before
  being considered ready to ship.
- The Windows installer/executable is built via GitHub Actions CI (see
  `docs/GITHUB_SETUP_WALKTHROUGH.md` for repo setup) — a real `.exe`, not
  just a zip of Python source.
