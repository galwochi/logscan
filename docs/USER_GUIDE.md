# LogScan User Guide

LogScan is a desktop application that ingests log files from many different
systems and vendors, normalizes them into one searchable timeline, and helps
you find the errors, anomalies, and patterns that matter without having to
grep through raw files by hand. This guide covers how to use the app day to
day. For how it's built internally, see `TECHNICAL_DOCUMENTATION.md`.

## Getting started

LogScan is a standalone Windows desktop app (built with PySide6/Qt) — no
server, no account, no internet connection required. Everything runs and is
stored locally on your machine.

1. Install/run the app (see the installer produced by the project's GitHub
   Actions CI build, or run `run_app.py` directly from a checked-out copy).
2. The app opens to a five-item sidebar: **Overview Dashboard**, **Log
   Explorer**, **Issues**, **Alert Center**, and **Add Logs**.
3. Start by adding some logs (below) — every other view is empty until you
   do.

The window title bar and status bar always show the running build's version
number and build date, so a screenshot or bug report always makes clear
which build produced it.

## Adding logs

Open **Add Logs** and either drag files/folders onto the drop zone or use
the Browse button. LogScan accepts:

- Plain text log files of any of the supported formats (see below) — an
  unrecognized format is not rejected, it's still imported with severity
  shown as UNKNOWN, so nothing is silently dropped.
- Archives: `.zip`, `.tar`, `.tar.gz`/`.tgz`, `.gz`, `.rar`, `.7z` — every
  file inside is extracted and imported as its own source
  (`archive_name.zip/inner_file.log`).
- CSV or JSON "log bundles" — a single CSV/JSON file whose rows/keys each
  contain raw log lines from one or more vendors (e.g. a support bundle
  someone exported) are automatically detected and unwrapped, with each
  vendor's lines routed through the normal parsing pipeline.

Each file is parsed and stored, and the Add Logs screen lists the outcome
per file: record count, how many of those records are ERROR/FATAL, and any
parse warnings. A file whose exact size and modified-time already match a
prior successful import is skipped ("already imported — unchanged since
last import") rather than re-parsed from scratch — drop it again after
appending new lines and only the new content's cost is paid.

Large files (multi-gigabyte, common for busy production systems) are
streamed and stored in chunks rather than held in memory all at once, so
importing a several-GB file does not require several GB of RAM. You can
cancel an in-progress import at any time — records already stored are kept,
not rolled back, and the rest of the import queue keeps going automatically.

## Log Explorer

Log Explorer is the full-text search and filter view over every record
you've imported.

**Query syntax:**
- Bare words search the message text: `timeout`
- Field filters: `severity:ERROR`, `source:app.log`
- Boolean operators: `AND`, `OR`, `NOT` (adjacent terms are implicitly
  ANDed) — `severity:ERROR OR severity:FATAL`, `NOT source:debug.log`
- Parentheses for grouping: `(severity:ERROR OR severity:FATAL) AND
  source:app.log`
- IN-list shorthand for one field: `severity:(ERROR,FATAL)` is equivalent
  to `severity:ERROR OR severity:FATAL`
- Quote a value that contains spaces or commas: `source:"payment service"`

An invalid query (an unsupported symbol like `+` or `|`, a malformed
field filter) always returns a clear error explaining what's wrong,
rather than silently matching zero records.

**Filters, alongside the query box:**
- Severity checkboxes (INFO/WARN/ERROR/FATAL/UNKNOWN)
- Time range (presets, or a custom since/until pair)
- Source picker — restrict to one or more specific imported files
- A results-count line always shows how many matched, even when the
  match count exceeds what's displayed on screen (e.g. "Showing 2,000 of
  14,558 matching records")

**Time histogram:** the bar chart above the results table shows record
volume over the current time window. Click-and-drag across it to zoom into
that exact range; click a single bar to jump straight to just that bar's
time window; double-click to reset the zoom back out.

**Record detail:** click any row to expand a detail panel showing the full
message, stack trace (collapsible), and 25 lines of raw log context before
and after that line, so you can see what was happening around it without
leaving the app. A quick-link opens the original source file directly.

## Overview Dashboard

A single-glance summary of everything imported so far:

- **Volume Over Time** and **Error Rate Trend** (ERROR/FATAL volume) —
  same click/drag-to-navigate behavior as Log Explorer's histogram:
  click or drag a bar to jump to Log Explorer, already filtered to that
  time window (and to ERROR/FATAL severity, for the error-rate chart).
- **Top Issues** — the highest-ranked clustered issues (see Issues below);
  click one to jump to the Issues view.
- **Top Sources** — the files/sources contributing the most records;
  click one to jump to Log Explorer filtered to just that source.
- **Active Alerts** — currently-triggered alert rules; click to jump to
  Alert Center.

## Issues

LogScan automatically clusters similar error/warning records together into
"issues" (the same underlying failure appearing many times becomes one
issue, not hundreds of separate rows) and ranks them by a documented,
deterministic scoring formula that weighs severity, how often an issue
occurs, how recently it was last seen, and whether it's new (first seen
in roughly the last 24 hours). The highest-priority issues surface at the
top, so you can triage what actually matters first instead of scrolling
through a firehose of individual log lines.

## Alert Center

Define threshold-based alert rules (e.g. "more than N ERROR records
matching X in the last hour") under **Alert Rules**, and LogScan evaluates
them continuously in the background as new logs are ingested. Triggered
alerts appear in the Alert Center list with a severity badge, an alert ID,
and Acknowledge/Resolve actions; a filter box lets you narrow the list by
status or name. Acknowledging/resolving an alert runs off the UI thread, so
it never blocks the app even while a large import is in progress.

## Supported log formats

LogScan recognizes dozens of specific vendor and application log formats
out of the box — every format below gets a real severity level and, where
the format has one, a structured field breakdown, not just raw text. An
unrecognized line is still imported and searchable; it's just shown with
severity UNKNOWN rather than a guessed value LogScan can't actually back up.
See `TECHNICAL_DOCUMENTATION.md`'s "Supported log formats reference" for
the complete list grouped by category (currently 48 formats), including
network/security devices (Cisco ASA/IOS, Palo Alto, Fortinet, pfSense),
web/proxy access logs (Apache/Nginx NCSA, Squid), Zeek/Bro network capture
logs (conn/dns/http/files/notice/weird/Modbus), big-data/cluster logs
(Hadoop/YARN, HDFS, Spark, Zookeeper, HPC cluster), Snort/Suricata IDS
alerts, and OS/application logs (macOS syslog, Java/log4j, PyCharm/LSP,
Kaspersky KAVRemover, and more).

If you import a file in a format LogScan doesn't recognize yet, every
record still gets stored and is fully searchable — it just shows as
severity UNKNOWN until support for that specific format is added. Send a
real sample of the file (not just a screenshot) and a new format can
usually be added quickly.

## Tips & troubleshooting

- **"Already imported — unchanged since last import, skipped"**: this is
  expected and correct for a file you've dropped in before with no changes
  — it means LogScan is avoiding redundant work, not that anything failed.
- **A file shows an ERROR badge with real error counts**: this means the
  file's content genuinely contains ERROR/FATAL-severity log lines — it
  does not mean the import itself failed. Check the record counts next to
  it; a normal import shows "N records" with no failure message.
- **Very large imports (multi-GB)**: expect this to take a while (minutes
  to hours depending on file size and disk speed) — progress and record
  counts update as it goes, and you can safely close the app or cancel
  mid-import without losing already-stored records.
- **Closing the app during an import**: LogScan waits for any in-progress
  background import to finish (or cancel) before closing, so you won't
  lose data by closing at the wrong moment.
