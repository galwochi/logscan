"""
Vendored, byte-for-byte copy of the project's `parsers.py` (as read from the
project on 2026-08-10), for one purpose only: importing its `LOG_FORMATS`
table so the Parser Layer (US-06) tries the *exact same* ordered list of
(format_name, compiled_regex) tuples that US-02's file-catalog work already
validated against this project's real sample logs.

Do not hand-edit this file. If parsers.py changes upstream, re-vendor it
here rather than patching the two copies independently -- LOG_FORMATS drift
between "what US-02 catalogued" and "what US-06 parses with" is exactly the
kind of silent inconsistency this module exists to avoid.

Everything below this line is the unmodified original file.
"""
import json, csv, re
from pathlib import Path
from xml.etree import ElementTree as ET
from html.parser import HTMLParser

PROJECT_DIR = Path("/mnt/project")

# ---------- JSON ----------
def parse_json(path):
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data

def summarize_json(data, max_keys=10):
    if isinstance(data, dict):
        keys = list(data.keys())
        return {"type": "object", "num_keys": len(keys), "keys_sample": keys[:max_keys]}
    elif isinstance(data, list):
        return {"type": "array", "length": len(data), "first_item_type": type(data[0]).__name__ if data else None}
    else:
        return {"type": type(data).__name__, "value": data}


# ---------- XML ----------
def parse_xml(path):
    tree = ET.parse(path)
    return tree.getroot()

def summarize_xml(root, max_children=5):
    def walk(elem, depth=0):
        info = {
            "tag": elem.tag,
            "attribs": elem.attrib,
            "num_children": len(list(elem)),
        }
        return info
    top = walk(root)
    children_summary = [walk(c) for c in list(root)[:max_children]]
    top["sample_children"] = children_summary
    return top

# ---------- HTML ----------
def parse_html_text(path):
    """Strip tags to get readable text content, and pull out <a href> links separately."""
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        raw = f.read()

    class TextExtractor(HTMLParser):
        def __init__(self):
            super().__init__()
            self.text_parts = []
            self.links = []
        def handle_starttag(self, tag, attrs):
            if tag == "a":
                for k, v in attrs:
                    if k == "href":
                        self.links.append(v)
        def handle_data(self, data):
            d = data.strip()
            if d:
                self.text_parts.append(d)

    parser = TextExtractor()
    parser.feed(raw)
    return {"text": " ".join(parser.text_parts), "links": parser.links, "raw_length": len(raw)}

# ---------- .properties / .conf ----------
def parse_properties(path):
    """Handles Java-style .properties and netdata-style .conf (with [section] headers)."""
    kv = {}
    sections = {}
    current_section = None
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            m = re.match(r"^\[(.+)\]$", line)
            if m:
                current_section = m.group(1)
                sections[current_section] = {}
                continue
            if "=" in line:
                key, _, val = line.partition("=")
                key, val = key.strip(), val.strip()
                if current_section:
                    sections[current_section][key] = val
                else:
                    kv[key] = val
    return {"flat": kv, "sections": sections}

# ---------- .log ----------
# `logger` uses a greedy `.+` (not `[^\]]*`) -- fixed 2026-08-19 (US-39),
# same reasoning as the 2026-08-17 Zookeeper `context` group fix: a real
# Skybox line can have a NESTED-bracket logger/class name, e.g.
#   [org.apache.catalina.core.ContainerBase.[jboss.web].[localhost].[/skyboxview/management].[businessserviceinvoker]]
# `[^\]]*` stops at the FIRST `]` (inside "[jboss.web]"), leaving
# ".[localhost].[/skyboxview/management].[businessserviceinvoker]] ("
# where `\s+` was required next -- so the whole line failed to match at
# all and fell through to unrecognized/UNKNOWN severity. A real bug
# report (Gal's debug.log, a Kryo serialization ERROR logged through
# exactly this Tomcat/Catalina servlet-container logger name) is what
# surfaced this -- see tests/test_kryo_serialization_trace_grouping.py.
LOG_LINE_RE = re.compile(
    r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3})\s+"
    r"(?P<level>\w+)\s+"
    r"\[(?P<context>[^\]]*)\]\s+"
    r"\{(?P<thread>[^}]*)\}\s+"
    r"\[(?P<logger>.+)\]\s+"
    r"\((?P<sourceloc>[^)]*)\)\s+"
    r"(?P<message>.*)$"
)

def parse_log(path, max_lines=None):
    entries = []
    unparsed = 0
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for i, line in enumerate(f):
            if max_lines and i >= max_lines:
                break
            line = line.rstrip("\n")
            if not line:
                continue
            m = LOG_LINE_RE.match(line)
            if m:
                entries.append(m.groupdict())
            else:
                unparsed += 1
    return {"entries": entries, "unparsed_lines": unparsed}

# ---------- CSV ----------
def parse_csv(path):
    with open(path, "r", encoding="utf-8", errors="replace", newline="") as f:
        reader = csv.DictReader(f)
        rows = list(reader)
    return {"fieldnames": reader.fieldnames, "rows": rows, "num_rows": len(rows)}

# ---------- Dynamic directory scan (auto-picks up new files, incl. future .log files) ----------
def scan_directory(dir_path=PROJECT_DIR):
    """Auto-discover all files by extension so new files (e.g. future .log drops) are picked up automatically."""
    dir_path = Path(dir_path)
    by_ext = {}
    for f in sorted(dir_path.iterdir()):
        if f.is_file():
            ext = f.suffix.lower() or "(no ext)"
            by_ext.setdefault(ext, []).append(f.name)
    return by_ext

def scan_all_logs(dir_path=PROJECT_DIR):
    """Glob-based: parses every *.log file currently present, no hardcoded filenames."""
    dir_path = Path(dir_path)
    results = {}
    for f in sorted(dir_path.glob("*.log")):
        size = f.stat().st_size
        if size == 0:
            results[f.name] = {"status": "empty", "size": 0}
        else:
            r = parse_log(f)
            results[f.name] = {
                "status": "parsed",
                "size": size,
                "num_entries": len(r["entries"]),
                "unparsed_lines": r["unparsed_lines"],
                "levels": sorted(set(e["level"] for e in r["entries"])),
            }
    return results

# ---------- Multi-format log parser (extensible) ----------
LOG_FORMATS = [
    ("skybox_trace", LOG_LINE_RE),
    ("mm_dd_yyyy_colon", re.compile(
        r"^(?P<timestamp>\d{2}-\d{2}-\d{4} \d{2}:\d{2})\s*:\s*(?P<message>.*)$")),
    ("com_plus", re.compile(
        r"^COM\+\[(?P<timestamp>[\d:]+)\]:\s*(?P<message>.*)$")),
    ("poqexec", re.compile(
        r"^(?P<id>[0-9a-f]+):\s*(?P<code1>\S+),\s*(?P<code2>\S+),\s*(?P<code3>\S+),\s*(?P<code4>\S+),\s*(?P<message>.*)$")),
]

def parse_log_multi(path):
    """Tries each known format per line; unmatched lines are kept raw under 'format': 'unrecognized'."""
    entries = []
    format_counts = {}
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.rstrip("\r\n")
            if not line.strip():
                continue
            matched = False
            for fmt_name, pattern in LOG_FORMATS:
                m = pattern.match(line)
                if m:
                    entry = m.groupdict()
                    entry["format"] = fmt_name
                    entries.append(entry)
                    format_counts[fmt_name] = format_counts.get(fmt_name, 0) + 1
                    matched = True
                    break
            if not matched:
                entries.append({"format": "unrecognized", "raw": line})
                format_counts["unrecognized"] = format_counts.get("unrecognized", 0) + 1
    return {"entries": entries, "format_counts": format_counts, "total_lines": len(entries)}

def scan_all_logs_v2(dir_path=PROJECT_DIR):
    dir_path = Path(dir_path)
    results = {}
    for f in sorted(dir_path.glob("*.log")):
        size = f.stat().st_size
        if size == 0:
            results[f.name] = {"status": "empty", "size": 0}
            continue
        r = parse_log_multi(f)
        results[f.name] = {
            "status": "parsed",
            "size": size,
            "total_lines": r["total_lines"],
            "format_counts": r["format_counts"],
        }
    return results

LOG_FORMATS.extend([
    ("office_telemetry_tsv", re.compile(
        r"^(?P<timestamp>\d{2}/\d{2}/\d{4} \d{2}:\d{2}:\d{2}\.\d{3})\t(?P<process>[^\t]+)\t(?P<tid>[^\t]+)\t"
        r"(?P<area>[^\t]+)\t(?P<category>[^\t]+)\t(?P<eventid>[^\t]+)\t(?P<level>[^\t]+)\t(?P<message>.*)$")),
    ("lsp_log", re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z):\s+(?P<pid>\d+)\s+\[(?P<level>\w+)\]\s+(?P<message>.*)$")),
    ("zopener", re.compile(
        r"^\[(?P<pid>\d+):(?P<tid>\d+):(?P<timestamp>[\d-]+ [\d:.]+)\]\s*(?P<message>.*)$")),
])

LOG_FORMATS_ROUND3 = [
    # Skybox app logs — order matters: most specific first
    ("skybox_error_full", re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3})\s+(?P<level>[A-Z]+)\s+"
        r"\{(?P<context>[^}]*)\}\s+\[(?P<logger>[^\]]*)\]\s+\((?P<sourceloc>[^)]*)\)\s+"
        r"(?:<(?P<context2>[^>]*)>\s*)?(?P<message>.*)$")),
    ("skybox_level_module_event", re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3})\s+(?P<level>DEBUG|INFO|WARN|ERROR|TRACE)\s+"
        r"(?P<module>\w+)\s+(?P<event>\S+)\s*-\s*(?P<message>.*)$")),
    # Zookeeper server logs: "TIMESTAMP - LEVEL  [context] - message", where
    # context itself often contains nested brackets, e.g.
    # "WorkerSender[myid=1]:QuorumCnxManager@368" (a thread name that embeds
    # its own [..] pair) or "QuorumPeer[myid=1]/0:0:0:0:0:0:0:0:2181:...".
    # Gal, after uploading a real Zookeeper.log: "the zookeeper logs aren't
    # parsed correctly. Need to find a way to catch the warning and errors
    # lines in their logs" -- root cause was that NO existing LOG_FORMATS
    # pattern matched this shape (the closest, skybox_level_dash, requires
    # LEVEL right after the timestamp with no "- " in between, and has no
    # bracket-context group at all), so every Zookeeper line fell through to
    # format="unrecognized" with header_fields={}, which makes
    # normalizer.py's severity ALWAYS Severity.UNKNOWN regardless of whether
    # the raw line said WARN or ERROR. `context` uses a greedy `.+` (not
    # `[^\]]*`) specifically so it matches through to the LAST "]" on the
    # line -- i.e. the one immediately before " - message" -- rather than
    # stopping at the first "]", which would otherwise truncate at the
    # nested "[myid=1]" and leave ":QuorumCnxManager@368] - message"
    # dangling unmatched. Verified against all 74,380 real lines in Gal's
    # uploaded Zookeeper.log: 100% matched, with level counts (INFO 25256 /
    # WARN 48507 / ERROR 617) exactly matching a raw grep count of the same
    # file, and no context group ever ran away into the message (max
    # captured context length 78 chars across the whole file). Placed
    # before the generic skybox_level_dash/skybox_timestamp_context/
    # skybox_timestamp_msg patterns below so this more specific shape gets
    # first crack -- skybox_timestamp_msg in particular would otherwise
    # swallow every Zookeeper line whole as one big unstructured "message".
    ("zookeeper_dash_level_bracket_context", re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3})\s*-\s*"
        r"(?P<level>TRACE|DEBUG|INFO|WARN|ERROR|FATAL)\s*"
        r"\[(?P<context>.+)\]\s*-\s*(?P<message>.*)$")),
    # The classic log4j PatternLayout shape ("%d %p [%t] %c: %m%n"), which
    # Python's standard `logging` module's own default format also happens
    # to match closely: "TIMESTAMP[,fraction] LEVEL [thread] logger: message".
    # Two real examples that motivated this, both from Gal:
    #   - LogScan's own logscan.log (Python `logging`, no fractional
    #     seconds): "2026-08-17 20:32:45 INFO    [Dummy-212]
    #     logscan.logscan_desktop_app.ingest_worker: Ingest finished: ...".
    #     Gal spotted this while investigating the Zookeeper severity
    #     issue below -- he'd ingested LogScan's own diagnostic log as a
    #     data source, and its own WARNING lines showed severity=UNKNOWN too.
    #   - A real Hadoop YARN container log (log4j, WITH fractional
    #     seconds): "2015-10-17 15:40:45,929 WARN
    #     [ResponseProcessor for block ...] org.apache.hadoop.hdfs.DFSClient:
    #     DFSOutputStream ResponseProcessor exception ...".
    # Same root cause both times: no LOG_FORMATS pattern matched this
    # shape -- the comma-fraction-requiring skybox_*/zookeeper_* patterns
    # above don't match the no-fraction Python case, and none of them
    # tolerate "[thread] logger:" appearing directly after LEVEL either
    # way -- so every line fell straight through to "unrecognized".
    # `timestamp`'s `,\d{3}` fraction is optional (`(?:,\d{3})?`) to cover
    # both real-world variants; normalizer.py's _TIMESTAMP_FORMATS already
    # has entries for both "%Y-%m-%d %H:%M:%S,%f" and "%Y-%m-%d %H:%M:%S",
    # so no normalizer changes were needed. `level` intentionally includes
    # both the Python `logging` module's own names (WARNING/CRITICAL) and
    # the more common WARN/FATAL spellings log4j and others use, since
    # _SEVERITY_ALIASES (normalizer.py) already maps all of them
    # correctly. `logger` is intentionally `\S+` (no colon inside it)
    # rather than `.+`, so it can't accidentally swallow a message that
    # itself contains a colon. Verified against all 1,559 real lines in
    # logscan.log (100% matched, level counts INFO 1400 / WARNING 159,
    # exactly matching the file's real content) and 1,210 of 1,270 real
    # lines in the Hadoop container log (100% of actual HEADER lines --
    # level counts INFO 1206 / WARN 4 / ERROR 0, exactly matching a raw
    # grep count of the file; the remaining 60 lines are unprefixed
    # multi-line continuation text with no timestamp/level of their own,
    # e.g. "Container killed on request. Exit code is 137" -- correctly
    # left for parser_layer.py's continuation-line heuristic to fold into
    # the preceding record's stack_trace, not something a header regex
    # should ever match standalone).
    ("log4j_style_level_bracket_thread", re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:,\d{3})?)\s+"
        r"(?P<level>TRACE|DEBUG|INFO|WARNING|WARN|ERROR|CRITICAL|FATAL)\s+"
        r"\[(?P<thread>[^\]]+)\]\s+"
        r"(?P<logger>\S+):\s?(?P<message>.*)$")),
    # Spark's own default log4j.properties layout ("%d{yy/MM/dd HH:mm:ss} %p
    # %c{1}: %m%n") -- a close cousin of log4j_style_level_bracket_thread
    # above, but with TWO differences that keep it from matching that
    # pattern: (1) a 2-digit-year, slash-separated timestamp
    # ("15/09/01 18:14:40") instead of a 4-digit-year dashed one, and (2) NO
    # "[thread]" bracket between LEVEL and the logger name -- it goes
    # straight from LEVEL to "component.Class:". Found in a second real
    # Hadoop container log Gal uploaded right after the v4.9.23 fix
    # (container_1440487435730_0039_01_0000151.log, a Spark executor's
    # stdout/stderr running under YARN) while validating that fix against
    # more real data -- e.g.:
    #   "15/09/01 18:14:40 INFO executor.CoarseGrainedExecutorBackend:
    #    Registered signal handlers for [TERM, HUP, INT]"
    #   "15/09/01 18:19:50 ERROR executor.CoarseGrainedExecutorBackend:
    #    Driver 10.10.18.32:65488 disassociated! Shutting down."
    # Same root-cause class as every other fix in this ROUND3 block: no
    # existing LOG_FORMATS pattern matched this shape at all (confirmed by
    # ingesting the real file before this fix -- all 488/488 lines came
    # back format="unrecognized", severity=UNKNOWN), so it's placed here
    # rather than folded into log4j_style_level_bracket_thread itself,
    # since making `thread` optional there would risk that pattern
    # swallowing lines it shouldn't. `logger` is `\S+` (not `.+`) for the
    # same reason as log4j_style_level_bracket_thread: it must stop at the
    # first whitespace-delimited token so a message containing its own
    # colon later on (e.g. "Driver 10.10.18.32:65488 disassociated!") can
    # never get misread as part of the logger name. `level` omits the
    # rarer Python-`logging`-only spellings (WARNING/CRITICAL) since this
    # is a Java/log4j-only shape in practice, but keeps WARN/FATAL for
    # parity with every other pattern in this file. Verified against all
    # 488 real lines in the file: 483/488 matched (INFO 482 / ERROR 1,
    # exactly matching a raw grep count), with the other 5 being legitimate
    # non-log SLF4J banner lines at the very top of the file with no
    # timestamp of their own (e.g. "SLF4J: Class path contains multiple
    # SLF4J bindings.") -- correctly left as standalone "unrecognized"
    # records rather than forced into a match. normalizer.py's
    # _TIMESTAMP_FORMATS needed one new entry ("%y/%m/%d %H:%M:%S") since
    # no existing format covered a 2-digit slash-separated date.
    ("spark_log4j_slash_timestamp", re.compile(
        r"^(?P<timestamp>\d{2}/\d{2}/\d{2} \d{2}:\d{2}:\d{2})\s+"
        r"(?P<level>TRACE|DEBUG|INFO|WARN|ERROR|FATAL)\s+"
        r"(?P<logger>\S+):\s?(?P<message>.*)$")),
    # HPC cluster event log (Gal: "New issue with hpc.log", then pasted real
    # sample lines rather than a file upload, since uploading the actual
    # HPC.log failed on his end). Shape: a public-dataset-style
    # whitespace-separated event record with NO human-readable
    # date/severity keyword at all:
    #   "<record_id> <node> <component> <state> <unix_epoch> <flag> <message>"
    # e.g. real lines Gal pasted:
    #   "372285 Interconnect-1T01 switch_module control 1141674579 1 no recent update"
    #   "2567232 Interconnect-1T00 switch_module bcast-error 1074098602 1 Link error"
    #   "555 node-228 node status 1145894330 1 not responding"
    #   "2560339 gige4 gige temperature 1073219346 1 warning"
    # Every line fell straight through to format="unrecognized" (same root
    # cause as every other fix in this block: nothing matched), which is
    # doubly bad here compared to the other fixes -- not only did severity
    # come back UNKNOWN, the "timestamp" column had nothing to show either
    # and fell back to ingestion time, since `<unix_epoch>` (e.g.
    # "1141674579") isn't a date string any existing pattern -- or
    # normalizer.py's `_TIMESTAMP_FORMATS` strptime list -- could parse at
    # all. `_parse_timestamp()` in normalizer.py got a new bare-epoch
    # fallback specifically for this (see its own comment).
    #
    # Severity is genuinely split across TWO different positions in this
    # dataset depending on which `<component>` a line belongs to, and
    # that's a real, confirmed-from-real-data nuance, not a guess:
    #   - For `switch_module`/`node` lines, `<state>` itself is sometimes a
    #     real severity word ("error"), but far more often a bare category
    #     name ("control", "bcast-error", "status", "fan.failed") that
    #     ISN'T a severity at all -- e.g. state="bcast-error" covers BOTH
    #     "Link error" (bad) AND "Link ok" (a recovery message, not an
    #     error!), so state alone can't safely be trusted as severity for
    #     that category. `level` is still bound to `<state>` here because
    #     doing so costs nothing (`_normalize_severity` already correctly
    #     resolves a literal "error" to ERROR and safely falls back to
    #     UNKNOWN for every non-severity category word) and correctly
    #     upgrades the one case that IS real.
    #   - For `gige`/`temperature` lines, `<state>` is just "temperature"
    #     (not a severity), but `<message>` itself is a single bare
    #     severity word instead ("warning" / "critical" / "normal").
    #     normalizer.py's `Normalizer.normalize()` has a small, deliberately
    #     narrow fallback scoped to ONLY this format name: if `<state>`
    #     didn't resolve to a real severity AND the message is a single
    #     whitespace-free token, try normalizing THAT token too. This is
    #     intentionally conservative -- multi-word messages like "Link
    #     error"/"Link in reset"/"not responding"/"fan2 has failed" are
    #     left as UNKNOWN rather than guessed at, since inferring their
    #     real severity from free-text content would be a judgment call,
    #     not a fact extractable from the data itself; that's flagged to
    #     Gal as a separate, explicit open question rather than silently
    #     decided here. `_SEVERITY_ALIASES` also gained one new entry,
    #     `"NORMAL": Severity.INFO`, since "normal" (a real value seen in
    #     Gal's pasted lines) wasn't covered by anything existing.
    #
    # `module` (not `component`) is the group name for the 3rd field,
    # matching the same convention `skybox_level_module_event` above
    # already uses for an equivalent single-word-component field --
    # `NormalizedLogRecord.logger` already falls back to
    # `header.get("module")`, so this gives real Logger-column context
    # ("switch_module"/"gige"/"node") for free, no extra wiring needed.
    # `record_id`/`node` are captured for completeness/future use (visible
    # in the record's raw_line either way) but aren't wired to a display
    # field yet.
    #
    # Verified against all 96 real lines Gal pasted across two messages
    # (72 + 22, plus the 1 line visible in his first screenshot): 100%
    # matched. Deliberately NOT verified against the full HPC.log file --
    # Gal's upload attempt failed, so this is built from representative
    # samples rather than the complete file, unlike every other fix in
    # this file. Flagged to Gal as a real caveat: if the full file turns
    # out to contain a `<component>`/`<state>` combination not seen in the
    # samples (e.g. a state value that's itself a severity word other than
    # "error", or a bare single-word message using vocabulary beyond
    # warning/critical/normal), those cases won't be classified any
    # differently than they already safely are (UNKNOWN, never wrong) --
    # but Gal should re-test against the real file once he can upload it.
    ("hpc_cluster_numbered_event", re.compile(
        r"^(?P<record_id>\d+)\s+"
        r"(?P<node>\S+)\s+"
        r"(?P<module>\S+)\s+"
        r"(?P<level>\S+)\s+"
        r"(?P<timestamp>\d{9,10})\s+"
        r"(?P<flag>\S+)\s+"
        r"(?P<message>.*)$")),
    # Added 2026-08-18, AC per Gal: "same" (re. openstack_abnormal.log /
    # openstack_normal1.log -- two real files he uploaded showing the same
    # "wall of UNKNOWN severity" symptom as the HPC.log fix above, this
    # time for OpenStack's Nova service logs). Confirmed from the two
    # actual uploaded files (18,434 + 52,312 real lines), NOT a screenshot
    # guess -- every single line in both files matches this pattern (100%,
    # 0 unrecognized, including every traceback continuation line -- see
    # below).
    #
    # Real shape (this is the standard LogHub/OpenStack Nova log format --
    # every line, INCLUDING Python traceback continuation lines, repeats
    # its own full header, so no multi-line grouping is needed the way
    # log4j-style stack traces need it):
    #   nova-api.log.2017-05-14_21:27:04 2017-05-14 19:39:01.445 25746 INFO nova.osapi_compute.wsgi.server [req-5a2050e7-... - - -] 10.11.10.1 "GET /v2/.../servers/detail HTTP/1.1" status: 200 len: 1583 time: 0.1919448
    #   nova-compute.log.1.2017-05-16_13:55:31 2017-05-16 03:19:45.356 2931 ERROR oslo_service.periodic_task Traceback (most recent call last):
    #
    # `source_file` (1st field) is a synthetic per-line prefix LogHub
    # prepends when it concatenates a cluster's separate log files into
    # one dataset file -- literally the original filename + the timestamp
    # that file was rotated/closed at (e.g. "nova-api.log.2017-05-14_21:27:04").
    # Captured but not wired to a display field -- `source` is already the
    # real path of the file Gal uploaded, and this prefix is redundant
    # with it; kept as its own named group only so it doesn't leak into
    # `message`.
    #
    # `level` only ever showed INFO/WARNING in both real files, plus
    # ERROR/CRITICAL/DEBUG seen in similar public OpenStack log samples --
    # all four (and WARN/TRACE/AUDIT for the same family of Oslo-logging
    # deployments) are accepted since `_SEVERITY_ALIASES` in normalizer.py
    # already maps every one of them correctly (WARNING is already
    # aliased to Severity.WARN, CRITICAL to Severity.FATAL -- no
    # normalizer.py changes needed for severity).
    #
    # `message` uses `\s*` (not `\s+`) before it, unlike every other
    # format in this file -- found via a real edge case in
    # openstack_normal1.log: one traceback continuation line
    # ("... 2931 ERROR oslo_service.periodic_task", with NOTHING after
    # the logger token, not even a trailing space) has an empty message.
    # `\s+` would have rejected that exact line as a whole-format
    # mismatch; `\s*` correctly still matches it with message="".
    #
    # Timestamp "2017-05-14 19:39:01.445" (space-separated date/time,
    # PERIOD before milliseconds) is a new format for _TIMESTAMP_FORMATS
    # in normalizer.py -- close to skybox_* formats' comma-separated
    # "2020-06-09 08:53:41,884" but not matched by it (comma vs period),
    # so a new "%Y-%m-%d %H:%M:%S.%f" entry was added there.
    ("openstack_nova_service_log", re.compile(
        r"^(?P<source_file>\S+)\s+"
        r"(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d+)\s+"
        r"(?P<pid>\d+)\s+"
        r"(?P<level>INFO|WARNING|ERROR|CRITICAL|DEBUG|WARN|AUDIT|TRACE)\s+"
        r"(?P<logger>\S+)\s*"
        r"(?P<message>.*)$")),
    # Added 2026-08-18, AC per Gal (US-24, opened under the new "every
    # unsupported format gets a numbered story" policy): real raw JVM
    # uncaught-exception dumps at the top of Hadoop/Spark YARN container
    # stderr files (e.g. container_1485248649253_0180_01_0000012.log's
    # ApplicationMaster log), printed by Java's default
    # Thread.UncaughtExceptionHandler -- NOT through log4j's PatternLayout
    # at all, so unlike every other Hadoop/Spark fix in this file
    # (log4j_style_level_bracket_thread, spark_log4j_slash_timestamp)
    # there is no leveled-log timestamp prefix whatsoever on this line.
    # Real example:
    #   Exception in thread "ContainerLauncher-15" java.lang.Error: org.apache.spark.SparkException: Exception while starting container container_1485248649253_0180_01_000015 on host mesos-slave-16
    #
    # A real edge case in the data itself, not a regex quirk: YARN
    # interleaves stderr from multiple ContainerLauncher threads without
    # per-thread line buffering, so two threads' dumps sometimes land on
    # ONE physical line, e.g.:
    #   Exception in thread "ContainerLauncher-2" Exception in thread "ContainerLauncher-1" java.lang.Error: ...
    # The pattern only anchors on the FIRST `Exception in thread "..."`
    # prefix -- everything after it (including a second, embedded
    # "Exception in thread ..." from the interleaved thread) is captured
    # as `message` rather than being lost or mis-split; verified this is
    # the correct, safe behavior against the real file (100% of these
    # lines matched, message text fully preserved either way).
    #
    # Severity: there's no `level` token on the line itself, but "an
    # uncaught exception crashed a thread" is unambiguously an error
    # condition every time -- unlike hpc_cluster_numbered_event's
    # genuinely ambiguous free-text messages, this one fact IS safely
    # inferable from the format alone. See normalizer.py's format-scoped
    # `java_uncaught_exception` fallback (severity=ERROR whenever this
    # format matched and no `level` group exists to override it).
    #
    # Known remaining gap, NOT fixed here (flagged to Gal, not silently
    # swept under the rug): some of these exceptions' own detail messages
    # contain embedded raw newlines with no leading whitespace (e.g. a
    # `YarnException`'s multi-line "Unauthorized request... \nThis token
    # is expired...\nNote: System times..." text). `parser_layer.py`'s
    # continuation heuristic (vendored byte-for-byte from US-05/US-06,
    # stays untouched) only treats indented/`Caused by:`/`... N more`-
    # shaped lines as continuations, so those specific unindented
    # follow-on lines still surface as their own separate UNKNOWN-severity
    # records near the real Exception record, rather than being merged
    # into its stack trace. Nothing is lost or silently wrong -- the text
    # is still there, just fragmented -- but fixing this properly would
    # mean changing US-05/US-06's core multi-line grouping heuristic,
    # which is out of scope for this fix; a real, narrower follow-up item
    # if Gal wants it addressed.
    ("java_uncaught_exception", re.compile(
        r'^Exception in thread "(?P<thread>[^"]+)" (?P<message>.*)$')),
    # Added 2026-08-18, AC per Gal (US-24, closing the second half of this
    # story): this is the EXACT file from Gal's original bug-report
    # screenshot -- container_1485248649253_0187_02_000001.log -- finally
    # tracked down and uploaded after the java_uncaught_exception fix above
    # was shipped against a different (but related) application's files.
    # Verified against the real, complete 580-line file (0 unrecognized
    # after this fix).
    #
    # `log4j:ERROR ...` (and its siblings `log4j:WARN`/`log4j:FATAL`/
    # `log4j:INFO`/`log4j:DEBUG`) is NOT a normal user log line at all --
    # it's log4j's own internal self-diagnostic output (emitted by
    # org.apache.log4j.helpers.LogLog), printed directly to stderr with no
    # PatternLayout formatting whatsoever, for the specific case where
    # log4j fails to initialize itself (e.g. it can't open its own
    # configured log file). Because logging hasn't started yet when this
    # fires, there's no timestamp on the line -- same situation as
    # java_uncaught_exception just above, and handled the same way (no
    # `timestamp` group; normalizer.py's existing detected_at fallback +
    # "timestamp_fallback" tag applies).
    #
    # Real examples, both from the exact file (raw lines 1 and 26):
    #   log4j:ERROR setFile(null,true) call failed.
    #   log4j:ERROR Either File or DatePattern options are not set for appender [FILE].
    # The first is immediately followed by a full Java stack trace
    # (`java.io.FileNotFoundException: ...` then 24 tab-indented `at ...`
    # lines) -- already correctly folded into this record's stack_trace by
    # parser_layer.py's existing (untouched, vendored) continuation
    # heuristic: `java.io.FileNotFoundException: ...` matches the bare
    # exception-classname continuation pattern, and the `\tat ...` lines
    # match the indented/`at`-prefixed continuation patterns. No changes
    # needed there. The second `log4j:ERROR` line has no stack trace
    # following it and correctly stands alone as its own record.
    #
    # Severity: `level` is captured directly from the literal token after
    # "log4j:" (ERROR/WARN/FATAL/INFO/DEBUG) and every one of those is
    # already in normalizer.py's `_SEVERITY_ALIASES` -- no normalizer.py
    # changes needed for this fix, unlike java_uncaught_exception and
    # hpc_cluster_numbered_event before it.
    ("log4j_internal_diagnostic", re.compile(
        r"^log4j:(?P<level>ERROR|WARN|FATAL|INFO|DEBUG)\s+(?P<message>.*)$")),
    # Added 2026-08-18, AC per Gal ("another instance of messages with
    # unknown severity") -- container_1485248649253_0187_02_0000011.log,
    # the same YARN application family as java_uncaught_exception/
    # log4j_internal_diagnostic above. This is the exact "This token is
    # expired.../Note: System times..." gap that v4.9.26's
    # java_uncaught_exception writeup explicitly disclosed as NOT fixed at
    # the time ("a real, narrower follow-up item if Gal wants it
    # addressed") -- he now does, with fresh real data confirming it's
    # still live.
    #
    # Real shape (verified against the complete, real 580-line file: 3
    # occurrences of each line, grep-confirmed at raw lines 178/199/557 and
    # 179/200/558):
    #   Caused by: org.apache.hadoop.yarn.exceptions.YarnException: Unauthorized request to start container.
    #   This token is expired. current time is 1501163118927 found 1501162978221
    #   Note: System times on machines may be out of sync. Check system time and time zones.
    #   \tat sun.reflect.NativeConstructorAccessorImpl.newInstance0(Native Method)
    #   ...
    #
    # Root cause, same class as every fix in this block: these two lines
    # have no leading whitespace and don't match any of
    # parser_layer.py's continuation patterns (`^\s+`, `^\s*at\s+`,
    # `^\s*Caused by:`, `^\s*\.\.\.\s+\d+\s+more`,
    # `^[\w.$]+(?:Exception|Error)\b`, etc.), so they break out of the
    # preceding `Caused by: ... YarnException` record as their own
    # standalone "unrecognized"/UNKNOWN records instead of being folded
    # into its stack_trace.
    #
    # IMPORTANT, disclosed honestly: this fix does NOT re-attach these two
    # lines to the YarnException record they're really part of, or change
    # which record the following `\tat ...` stack-trace lines attach to
    # (still the "Note: ..." line, exactly as before) -- doing that would
    # require changing parser_layer.py's vendored continuation heuristic
    # itself, which stays out of scope per this project's established
    # convention (US-05/US-06 stay byte-for-byte vendored). What this DOES
    # fix is the actual visible symptom Gal reported: these two lines no
    # longer show a misleading severity=UNKNOWN. They become their own
    # correctly-classified records instead of unrecognized ones -- a
    # narrower, honest fix, not a full structural one.
    #
    # Two separate patterns, not one, because they need two different
    # severities and neither line has a `level` token on it at all (same
    # situation as java_uncaught_exception -- see normalizer.py's
    # format-scoped fallbacks for both):
    #   - yarn_expired_token_detail ("This token is expired..."): this is
    #     literally describing the cause of a real failure (an expired
    #     security token that just made a container fail to start) --
    #     unconditionally a real problem every time it appears, same
    #     "safely inferable from the format alone" reasoning as
    #     java_uncaught_exception. severity=ERROR.
    #   - yarn_system_time_sync_note ("Note: System times..."): this is
    #     Hadoop/YARN's own generic, always-identical troubleshooting hint
    #     text, printed as a courtesy suggestion alongside the error above
    #     -- not itself an error condition. severity=INFO.
    ("yarn_expired_token_detail", re.compile(
        r"^(?P<message>This token is expired\..*)$")),
    ("yarn_system_time_sync_note", re.compile(
        r"^(?P<message>Note: System times on machines may be out of sync\..*)$")),
    ("skybox_level_dash", re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3})\s+(?P<level>DEBUG|INFO|WARN|ERROR|TRACE)\s*-\s*(?P<message>.*)$")),
    ("skybox_timestamp_context", re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3})\s+\{(?P<context>[^}]*)\}\s+(?P<message>.*)$")),
    ("skybox_bracket_component", re.compile(
        r"^\[(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]\s*-\s*(?P<component>[\w-]+)\s*-\s*(?P<message>.*)$")),
    ("skybox_timestamp_msg", re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3})\s+(?P<message>.*)$")),
    ("unix_date_message", re.compile(
        r"^(?P<timestamp>\w{3}\s+\w{3}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2}\s+\w+\s+\d{4})\s+(?P<message>.*)$")),
    ("pycharm_bracket_iso", re.compile(
        r"^\[(?P<timestamp>[\d\-T:.]+)\]\s+\[(?P<level>\w+)\]\s+(?P<message>.*)$")),
    ("claude_tool_call", re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z)\s*\|\s*(?P<tool>\S+)\s*\|?\s*(?P<message>.*)$")),
    ("mcp_crash_jsonl", re.compile(
        r'^\{"ts":"(?P<timestamp>[^"]+)","event":"(?P<event>[^"]+)".*$')),
    # US-25 (2026-08-18): pfSense syslog support, per Gal ("please add USs
    # to add support in pfsense logs"). Real evidence: complex_network_logs.txt
    # (a multi-vendor sample file) contains 3 real pfSense lines, one of each
    # sub-type below --
    #   Jun  8 14:45:00 127.0.0.1 filterlog: 5,,0,pfsense,wan,match,block,in,4,0x0,,64,12345,0,DF,6,tcp,40,192.0.2.50,198.51.100.10,45124,22,0,S
    #   Jun  8 14:46:10 127.0.0.1 openvpn[1234]: user 'vpnuser' authentication failed from IP 203.0.113.88:41122
    #   Jun  8 14:47:05 127.0.0.1 dhcpd: DHCPREQUEST for 192.168.1.105 from 00:11:22:33:44:55 via lan
    # -- none matched by any existing pattern: unix_date_message (above)
    # requires a day-of-week + timezone + year that pfSense's BSD-syslog
    # (RFC 3164) output simply doesn't carry.
    #
    # CAVEAT, same class as HPC.log's original pasted-sample fix: built
    # from only these 3 real sample lines inside a file that reads as
    # curated multi-vendor test/demo data (clean round-numbered
    # timestamps, textbook example IPs/hostnames), not a raw production
    # pfSense syslog capture. Flagged to re-verify against a real,
    # complete pfSense log file once available -- especially for
    # filterlog action values other than "block" and less-common
    # openvpn/dhcpd message shapes not present in this small sample.
    #
    # No year in the timestamp at all (standard, expected BSD syslog
    # RFC 3164 behavior -- it was never designed to carry one). Every
    # existing _TIMESTAMP_FORMATS entry in normalizer.py requires a year,
    # so intentionally NOT adding a year-less strptime format here: that
    # would force some assumed year (e.g. via a %Y-less pattern combined
    # with a fabricated default), which would silently misrepresent the
    # record's real date -- worse than being honest about it. These
    # records fall through normalizer.py's existing, already-proven
    # "timestamp didn't parse -> use ingestion time, tag
    # timestamp_is_inferred" path instead (same UI treatment other
    # already-shipped formats get when their own timestamp can't be
    # trusted) -- format/severity are still correctly extracted either
    # way, only the exact calendar date is left honestly unresolved.
    #
    # Three separate patterns, not one, because their message shapes and
    # severity signals are completely different:
    ("pfsense_filterlog", re.compile(
        r"^(?P<timestamp>\w{3}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2})\s+(?P<host>\S+)\s+filterlog:\s+(?P<message>.*)$")),
    #   - pfsense_filterlog: the message is itself pfSense's own
    #     well-known CSV firewall-log encoding
    #     (rulenum,subrulenum,anchor,tracker,interface,reason,action,
    #     direction,...). `action` (comma field index 6, 0-based -- the
    #     7th field; verified by hand against the real sample line above,
    #     NOT the "5th field" originally guessed in US-25's story
    #     description before this real sample was indexed precisely) is
    #     always in that same position regardless of protocol
    #     (tcp/udp/icmp/etc. only changes what comes AFTER it) -- a real,
    #     mechanically-extractable enum, not free text, so it's safely
    #     inferable, same "safely inferable from the format alone"
    #     reasoning as java_uncaught_exception/hpc_cluster_numbered_event's
    #     own enum-based fallbacks. See normalizer.py's format-scoped
    #     fallback for the actual action->severity mapping.
    ("pfsense_openvpn", re.compile(
        r"^(?P<timestamp>\w{3}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2})\s+(?P<host>\S+)\s+openvpn(?:\[(?P<pid>\d+)\])?:\s+(?P<message>.*)$")),
    #   - pfsense_openvpn: message is free text (e.g. "user 'vpnuser'
    #     authentication failed from IP ..."). Per this project's
    #     established "don't guess severity from free-text content"
    #     convention (see hpc_cluster_numbered_event's multi-word-message
    #     caveat), deliberately left UNKNOWN -- not a silent guess, an
    #     honest "no real enum signal here" outcome, same treatment as
    #     dhcpd below.
    ("pfsense_dhcpd", re.compile(
        r"^(?P<timestamp>\w{3}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2})\s+(?P<host>\S+)\s+dhcpd:\s+(?P<message>.*)$")),
    #   - pfsense_dhcpd: message LOOKS like free text (e.g. "DHCPREQUEST
    #     for ... via lan"), but unlike openvpn above, its first
    #     whitespace-delimited token is always the DHCP message TYPE -- a
    #     real RFC 2131 enum, not arbitrary content. UPDATED 2026-08-20
    #     (per Gal: "Please fix the unknow severity"): no longer
    #     unconditionally UNKNOWN -- see normalizer.py's format-scoped
    #     fallback for the actual message-type->severity mapping
    #     (DHCPNAK/DHCPDECLINE -> WARN, the routine lifecycle messages ->
    #     INFO). Only DHCPREQUEST is evidenced against real sample data;
    #     the rest of the mapping is documented from the RFC, not yet
    #     evidenced -- flagged to re-verify once a real NAK/DECLINE line
    #     turns up.

    # US-27 (2026-08-18): Zeek/Bro Modbus (ICS/SCADA protocol) log support,
    # per Gal ("please add US to handle support for the attached modibus
    # logs" -- then, confirming scope: "scada logs are the modibus"). Real
    # evidence: modbus.1.log, a complete real Zeek modbus.log capture,
    # 75,427 lines -- 9 "#"-prefixed header/footer meta lines plus 75,418
    # real tab-separated data rows, ALL with exactly 8 tab-separated
    # fields, 0 blank lines, 0 malformed rows (grep-verified against the
    # complete file). Real header, verbatim:
    #   #separator \x09
    #   #set_separator	,
    #   #empty_field	(empty)
    #   #unset_field	-
    #   #path	modbus
    #   #open	2016-08-11-19-37-52
    #   #fields	ts	uid	id.orig_h	id.orig_p	id.resp_h	id.resp_p	func	exception
    #   #types	time	string	addr	port	addr	port	string	string
    # ...75,418 real tab-separated data rows, e.g.:
    #   1445499126.906705	CSRpKp3j1eo85TFtcc	192.168.2.44	58606	192.168.88.61	502	unknown-171	-
    # ...then a matching footer:
    #   #close	2016-08-11-19-40-07
    #
    # Gal's explicit scope decision for this US: NARROW -- exactly this
    # modbus.log shape, not a generic Zeek #fields/#types TSV parser (Zeek
    # emits many other self-describing log types -- conn.log, dns.log,
    # http.log, notice.log, etc. -- using the same header framework with
    # different columns; those are out of scope here and would need their
    # own future US if/when Gal has real samples of them).
    #
    # Two patterns, not one, because the header/footer meta lines and the
    # data rows are structurally unrelated (a directive keyword vs. a
    # fixed tab-separated column layout):
    ("zeek_modbus_meta_line", re.compile(
        r"^#(?P<directive>separator|set_separator|empty_field|unset_field|path|open|close|fields|types)"
        r"(?:[ \t]+(?P<message>.*))?$")),
    #   - zeek_modbus_meta_line: the 9 "#"-prefixed structural lines (Zeek's
    #     own self-describing TSV header/footer framing -- not log events
    #     at all). Deliberately scoped to exactly these 9 known Zeek
    #     directive keywords (not a bare "any # line") so this can't ever
    #     accidentally swallow an unrelated "#"-prefixed comment line in
    #     some other .log file. No real severity concept applies to
    #     structural metadata, so these are left honestly UNKNOWN --
    #     same treatment already given to other pure-banner/non-event
    #     lines elsewhere in this project (e.g. the YARN "===...===" env-
    #     dump banner sections from US-24).
    ("zeek_modbus_data_row", re.compile(
        r"^(?P<timestamp>\d{9,10}\.\d+)\t(?P<uid>[^\t]+)\t(?P<orig_h>[^\t]+)\t(?P<orig_p>\d+)\t"
        r"(?P<resp_h>[^\t]+)\t(?P<resp_p>\d+)\t(?P<func>[^\t]+)\t(?P<exception>[^\t]+)$")),
    #   - zeek_modbus_data_row: one real Modbus request/response observation
    #     per line. `ts` is a Zeek "time" value -- a Unix epoch with
    #     fractional seconds (e.g. "1445499126.906705") -- not covered by
    #     any existing _TIMESTAMP_FORMATS strptime pattern (those all
    #     require a human-readable date) nor by the existing bare-integer-
    #     epoch fallback (that only accepts a pure 9-10 digit string, no
    #     decimal point); see normalizer.py's new float-epoch fallback.
    #     No dedicated "message" group -- unlike every other format in this
    #     file, a Modbus data row has no free-text message field at all,
    #     just structured columns -- so normalizer.py builds a clean,
    #     readable message directly from these captured fields instead of
    #     falling back to the raw tab-separated line (whose literal tab
    #     characters were exactly what Gal's screenshot showed rendering
    #     as jumbled, run-together Message/Source columns before this fix).
    #     `exception` (real, mechanically-extractable enum -- confirmed
    #     values in the complete file: "-", "ILLEGAL_FUNCTION",
    #     "ILLEGAL_DATA_VALUE", "ILLEGAL_DATA_ADDRESS",
    #     "GATEWAY_PATH_UNAVAILABLE") drives a format-scoped severity
    #     fallback in normalizer.py, same "safely inferable from the
    #     format alone" reasoning as pfsense_filterlog's action field.

    # US-28 (2026-08-19): Fortinet FortiGate syslog (key=value pairs).
    # Real evidence: 3 real sample lines from complex_network_logs.txt /
    # complex_network_logs.json (Gal: "I think its of fortinet but not
    # fully sure" -- confirmed by the devname="FG100F" FortiGate device
    # field), covering three distinct FortiGate log subtypes:
    #   date=2026-06-08 time=14:32:10 devname="FG100F" devid="FG100F3E20000123" logid="0000000013" type="traffic" subtype="forward" level="notice" vd="root" srcip=192.168.1.50 ... action="accept" ...
    #   date=2026-06-08 time=14:33:15 devname="FG100F" devid="FG100F3E20000123" logid="0004010002" type="utm" subtype="ips" level="alert" vd="root" srcip=185.220.101.5 ... attack="Apache.Log4j.Error.Log.Remote.Code.Execution" ... severity="critical" msg="vulnerability CVE-2021-44228 detected"
    #   date=2026-06-08 time=14:34:02 devname="FG100F" devid="FG100F3E20000123" logid="0003010005" type="utm" subtype="webfilter" level="warning" vd="root" srcip=192.168.1.75 ... action="block" ...
    #
    # FortiOS's own documented log field order is fixed: date, time,
    # devname, devid, logid, type, subtype, level always come first, in
    # that order, before the fields that vary per log type/subtype
    # (traffic vs. utm-ips vs. utm-webfilter each carry different fields
    # after `level`) -- verified against all 3 real sample lines above,
    # all 3 match this exact fixed prefix. The pattern anchors on that
    # fixed prefix and captures everything after `level="..."` as one
    # `message` group (the real, verbatim key=value tail), same "message
    # is the format's own real structured text, shown as-is" approach
    # already used for pfsense_filterlog's CSV message.
    ("fortinet_kv_log", re.compile(
        r'^date=(?P<date>\d{4}-\d{2}-\d{2}) time=(?P<time>\d{2}:\d{2}:\d{2}) '
        r'devname="(?P<devname>[^"]*)" devid="(?P<devid>[^"]*)" logid="(?P<logid>[^"]*)" '
        r'type="(?P<type>[^"]*)" subtype="(?P<subtype>[^"]*)" level="(?P<level>[^"]*)" '
        r'(?P<message>.*)$')),
    #   - fortinet_kv_log: `level` is FortiOS's own documented log-severity
    #     field, using the standard syslog severity scale (emergency /
    #     alert / critical / error / warning / notice / information /
    #     debug). All 3 values evidenced in the real sample lines above
    #     (notice, alert, warning) already map correctly through the
    #     EXISTING, generic `_SEVERITY_ALIASES` table in normalizer.py --
    #     NOTICE->INFO, WARNING->WARN, ALERT->FATAL -- no new
    #     format-scoped severity fallback needed. The remaining 5
    #     documented FortiOS level values (emergency/critical/error/
    #     information/debug) are NOT yet evidenced in real data from Gal;
    #     of those, "information"/"critical"/"error"/"debug" already have
    #     matching aliases (INFORMATION/CRITICAL/ERROR/DEBUG), but
    #     "emergency" did not -- added as a new generic alias in
    #     normalizer.py (EMERGENCY->FATAL) since it's a real, documented
    #     FortiOS value, not a guess, even though not yet seen in a real
    #     sample line.
    #     Real evidence worth noting, not yet acted on: sample line 2
    #     (the UTM/IPS event) also carries a separate `severity="critical"`
    #     field -- FortiOS's own attack-severity signal, distinct from
    #     `level`. In this one real sample, both signals agree (level
    #     "alert" and severity "critical" both resolve to FATAL), so
    #     there's no real evidence yet of a case where they'd disagree --
    #     deliberately NOT building speculative override logic for that
    #     un-evidenced case. `date`/`time` are two separate named groups,
    #     not one -- the literal " time=" text sits between their real
    #     values, so they can't share one regex capture span; combined in
    #     normalizer.py into the exact "%Y-%m-%d %H:%M:%S" text the
    #     existing skybox_bracket_component timestamp format already
    #     parses -- no new _TIMESTAMP_FORMATS entry needed either.

    # US-29 (2026-08-19): Palo Alto Networks (PAN-OS) CSV syslog. Real
    # evidence: 3 real sample lines from complex_network_logs.txt /
    # complex_network_logs.json, one of each PAN-OS log Type present:
    #   1,2026-06-08T14:35:02.100Z,012901000001,TRAFFIC,end,2026-06-08,10.0.0.15,198.51.100.5,...,tcp,allow,...
    #   1,2026-06-08T14:36:12.320Z,012901000001,THREAT,vulnerability,2026-06-08,193.56.28.4,10.0.0.22,...,tcp,reset-both,...,critical,Apache Log4j Remote Code Execution Vulnerability(cve-2021-44228),...
    #   1,2026-06-08T14:37:45.000Z,012901000001,URL,block,2026-06-08,10.0.0.88,23.22.11.44,...,tcp,block,...,proxy-avoidance-and-anonymizers,,
    #
    # PAN-OS's own documented CSV log header is fixed for the first 5
    # fields regardless of Type (FUTURE_USE, Receive Time, Serial Number,
    # Type, Subtype), verified against all 3 real sample lines -- the
    # pattern anchors on that fixed prefix and captures everything from
    # field 5 onward as one `message` group (comma-joined, verbatim),
    # same "message is the format's own real structured text, shown
    # as-is" approach already used for pfsense_filterlog/fortinet_kv_log.
    ("palo_alto_csv_log", re.compile(
        r'^(?P<future_use>\d+),(?P<timestamp>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d+Z),'
        r'(?P<serial>\d+),(?P<type>TRAFFIC|THREAT|URL),(?P<subtype>[^,]*),(?P<message>.*)$')),
    #   - palo_alto_csv_log: scoped to exactly the 3 real Type values seen
    #     (TRAFFIC/THREAT/URL) -- PAN-OS has other log types (SYSTEM,
    #     CONFIG, HIP-MATCH, GLOBALPROTECT, etc.) not evidenced here, so
    #     deliberately not accepted by this pattern; a genuinely different
    #     line with an unhandled Type value stays honestly
    #     `format="unrecognized"` rather than being force-matched.
    #     `timestamp` uses the real `Receive Time` field (field 1) --
    #     confirmed identical to the `Generated Time` field appearing
    #     later in the same line in all 3 real samples, so either would
    #     have worked; Receive Time is used since it's always the second
    #     field regardless of Type. Already covered by the existing
    #     "%Y-%m-%dT%H:%M:%S.%fZ" _TIMESTAMP_FORMATS entry -- no new
    #     timestamp format needed.
    #
    #     Severity is a real open design question this story's own
    #     description flagged, resolved as follows using real,
    #     hand-verified field positions (same "verified by hand against
    #     the real sample line," not a guess, precedent as
    #     pfsense_filterlog's action-field index): within `message`
    #     (i.e. counting from field 5), field offset 32 (absolute field
    #     37) is THREAT's own real `Severity` field -- confirmed value
    #     "critical" in the one real THREAT sample line. For TRAFFIC/URL,
    #     which carry no comparable severity field at that same offset
    #     (TRAFFIC has "0" there, a repeat-count field; URL has its
    #     matched category name), field offset 24 (absolute field 29) is
    #     instead PAN-OS's real `Action` field -- confirmed value "allow"
    #     in the real TRAFFIC line and "block" in the real URL line, at
    #     the exact same position in both. See normalizer.py's
    #     format-scoped severity fallback for the actual mapping.
    #
    #     CAVEAT, same class as pfsense_filterlog's and every other
    #     format opened from this same curated demo file: these exact
    #     field offsets (24 and 32) are verified against only these 3
    #     sample lines, which use a simplified/shortened field layout --
    #     real production PAN-OS TRAFFIC/THREAT/URL logs typically carry
    #     many more fields (60-90+, varying further by PAN-OS version)
    #     than this demo data does, so these offsets are NOT guaranteed
    #     to line up the same way against a real production PAN-OS log
    #     export. Flagged to re-verify against a real, complete PAN-OS
    #     log file once available -- same caveat already carried by
    #     US-25/US-28's own demo-data-only verification.

    # US-30 (2026-08-19): Cisco ASA syslog (`%ASA-N-mnemonic` messages).
    # Real evidence: 3 real sample lines from complex_network_logs.txt,
    # covering connection-build/deny/VPN-negotiation-failure events:
    #   %ASA-6-302013: Built inbound TCP connection 987654 for outside:203.0.113.50/49321 (203.0.113.50/49321) to inside:10.0.0.10/80 (192.168.1.10/80)
    #   %ASA-4-106023: Deny tcp src outside:198.51.100.77/61000 dst inside:10.0.0.5/22 by access-group "external_acl"
    #   %ASA-3-713906: Group = DefaultRAGroup, IP = 192.0.2.15, Phase 2 negotiation failed due to mismatched security associations. Expected: ESP-AES-256-SHA, Received: ESP-3DES-MD5
    #
    # None of the 3 real sample lines carry a timestamp at all (real ASA
    # devices CAN be configured to prefix syslog output with a date/time,
    # but this demo data doesn't) -- these fall through to normalizer.py's
    # existing, already-proven "timestamp didn't parse -> use ingestion
    # time" path, same as pfsense_filterlog/Cisco IOS below.
    ("cisco_asa_syslog", re.compile(
        r'^%ASA-(?P<severity_digit>[0-7])-(?P<mnemonic>\d+):\s*(?P<message>.*)$')),
    #   - cisco_asa_syslog: `severity_digit` is Cisco's own real severity
    #     digit (0-7, the standard syslog scale) -- sits right on the
    #     line, mechanically extractable, no interpretation needed. See
    #     normalizer.py's shared cisco_asa_syslog/cisco_ios_syslog
    #     format-scoped fallback for the actual digit->Severity mapping
    #     and which of the 3 digit values above are evidenced.

    # US-31 (2026-08-19): Cisco IOS syslog (`*timestamp: %FACILITY-N-
    # MNEMONIC` messages). Real evidence: 4 real sample lines from
    # complex_network_logs.txt, covering interface/BGP/login events:
    #   *Jun  8 14:40:12.450: %LINK-3-UPDOWN: Interface GigabitEthernet0/1, changed state to down
    #   *Jun  8 14:40:13.451: %LINEPROTO-5-UPDOWN: Line protocol on Interface GigabitEthernet0/1, changed state to down
    #   *Jun  8 14:41:00.123: %BGP-5-ADJCHANGE: neighbor 192.0.2.1 topology Base Base-instance changed state from Established to Idle - Peer closed connection
    #   *Jun  8 14:42:15.990: %SEC_LOGIN-5-LOGIN_SUCCESS: Login Success [user: netadmin] [Source: 10.0.0.50] [port: vty0] at 14:42:15 UTC Mon Jun 8 2026
    ("cisco_ios_syslog", re.compile(
        r'^\*(?P<timestamp>\w{3}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2}\.\d+):\s+'
        r'%(?P<facility>[A-Z0-9_]+)-(?P<severity_digit>[0-7])-(?P<mnemonic>[A-Z0-9_]+):\s*(?P<message>.*)$')),
    #   - cisco_ios_syslog: same real severity-digit signal as
    #     cisco_asa_syslog above (`severity_digit`), plus a real IOS
    #     uptime-style timestamp (`*Jun  8 14:40:12.450`) -- year-less, so
    #     it does NOT parse against any existing _TIMESTAMP_FORMATS entry
    #     (fabricating a year would silently misrepresent the record's
    #     real date, same reasoning already established for pfSense/US-25)
    #     -- falls through to the existing "timestamp didn't parse -> use
    #     ingestion time, tag timestamp_fallback" path instead. Format and
    #     severity are still correctly extracted either way. `facility`
    #     (LINK/LINEPROTO/BGP/SEC_LOGIN, all 4 real values evidenced) is
    #     captured for completeness but not currently used by severity
    #     logic -- the digit alone is already a strong enough, documented
    #     signal on its own.
    #
    # CAVEAT shared by both US-30 and US-31, same class as every other
    # format opened from this curated demo file: built and verified from
    # only 3-4 real sample lines each, from a file that reads as curated
    # multi-vendor test/demo data rather than a raw production Cisco
    # device's real syslog export. Flagged to re-verify against real,
    # complete Cisco ASA/IOS log files once available.

    # web_access_log_ncsa (US-33, added 2026-08-19): Gal asked "do we
    # have support already in access rules logs?" after uploading a real
    # web server access log, `access.log.20170101` (815 lines, secrepo.com's
    # public honeypot/demo web server capture). Confirmed via a real run
    # through group_into_records(): 0/815 lines matched any existing
    # LOG_FORMATS pattern -- 100% format="unrecognized"/severity=UNKNOWN,
    # and the file even mis-tagged as "reference_file" (US-25's heuristic:
    # 100% unrecognized), hiding real traffic data behind a misleading
    # "not a log" label, same class of problem as every prior format gap.
    # Real evidence, not a guess: this is the industry-standard NCSA
    # Common/Combined Log Format used by both Apache and Nginx by default
    # -- confirmed a SECOND time against this project's own pre-existing
    # `access_log` doc (a different, older real capture, from a TWiki/
    # mailman server, 2004-03-07 through 2004-03-12), which is the same
    # format minus the trailing quoted referrer/useragent pair (plain
    # Common Log Format rather than Combined) -- the pattern below makes
    # that trailing pair optional so it matches both variants with one
    # regex, verified against all 815 real lines of Gal's file (100%,
    # status codes 200/304/404/301/206 all real, all correctly captured)
    # AND a spot-check sample of the project's own `access_log` doc.
    ("web_access_log_ncsa", re.compile(
        r'^(?P<host>\S+) \S+ \S+ \[(?P<timestamp>[^\]]+)\] '
        r'"(?P<method>\S+) (?P<url>\S+) (?P<protocol>[^"]+)" '
        r'(?P<status>\d+) (?P<size>\S+)'
        r'(?: "(?P<referrer>[^"]*)" "(?P<useragent>[^"]*)")?\s*$')),
    #   - Severity: no `level` field exists at all in this format -- the
    #     real, mechanically-extractable enum here is the HTTP `status`
    #     code, same "safely inferable from the format alone" reasoning
    #     as pfsense_filterlog's action field / zeek_modbus_data_row's
    #     exception field. Standard HTTP semantics, not a guess: 5xx
    #     (server-side failure) -> ERROR, 4xx (client-side failure, e.g.
    #     401/404 -- both real values seen in both real files) -> WARN,
    #     everything else (2xx success, 3xx redirect) -> INFO. See
    #     normalizer.py's format-scoped severity fallback for the actual
    #     mapping. Real evidence caveat: no 5xx status appears in either
    #     real sample file (Gal's 815 lines: only 200/206/301/304/404;
    #     this project's own access_log doc: only 200/302/304/401/408),
    #     so the ERROR branch is a documented HTTP-standard value, not
    #     yet evidenced in real LogScan data -- same "real, documented,
    #     not-yet-evidenced" precedent as fortinet_kv_log's EMERGENCY
    #     alias.
    #   - Timestamp: Apache/Nginx's own bracketed timestamp,
    #     `01/Jan/2017:02:16:51 -0800` -- a new `_TIMESTAMP_FORMATS`
    #     entry was needed (`"%d/%b/%Y:%H:%M:%S %z"`), nothing existing
    #     covered a month-abbreviation date combined with a `:`-joined
    #     time and a numeric UTC offset in one string.
    #   - Message: this format has no free-text message field at all,
    #     same situation as zeek_modbus_data_row -- normalizer.py
    #     rebuilds one clean, readable message from the real captured
    #     fields (method/url/protocol/status/size) rather than falling
    #     back to the raw line, which would work fine here too (unlike
    #     Zeek's tab-separated columns, this format's raw line already
    #     reads cleanly) but matches the project's now-established
    #     pattern for structured formats with no message group.
    #   - KNOWN, DISCLOSED GAP, not fixed here: one real line in this
    #     project's own `access_log` doc,
    #     `h194n2fls308o1033.telia.com - - [09/Mar/2004:13:49:05 -0800]
    #     "-" 408 -`, does NOT match -- Apache logs a literal `"-"` for
    #     the whole request field (instead of "METHOD URL PROTOCOL")
    #     when a client disconnects before sending a parseable request
    #     line, a real, well-known Apache edge case. Left honestly
    #     unrecognized rather than force-matched -- 1 line out of this
    #     project's own ~300-line real sample, not zero real-world
    #     support, same "don't guess" precedent as pfsense's malformed-
    #     CSV branch.

    # squid_native_access_log (US-34, 2026-08-19): Gal uploaded a real,
    # complete Squid proxy cache access log, access.log.gz (23MB
    # compressed, 1,643,520 real lines uncompressed) -- exactly the "real
    # file, verified against the complete content, never a guess from a
    # screenshot" evidence bar this story's own description required
    # before implementation could begin. Squid's own native access-log
    # shape, 10 whitespace-separated fields:
    #   <time> <elapsed> <client_ip> <cache_result>/<http_status> <bytes>
    #   <method> <url> <ident> <hierarchy_code>/<peer> <content_type>
    # e.g. two real lines from the uploaded file:
    #   1157689312.049   5006 10.105.21.199 TCP_MISS/200 19763 CONNECT login.yahoo.com:443 badeyek DIRECT/209.73.177.115 -
    #   1335542309     35 127.0.0.1 TCP_MISS/303 -1 GET http://gadm.geovocab.org/id/1_3214_geometry_1km - NONE/- text/html
    # Squid right-justifies several of these fields with padding spaces
    # when it writes them, so the real file has variable amounts of
    # whitespace between fields (not always exactly one space) -- this
    # pattern uses `\s+` throughout, not a fixed single space, to handle
    # that correctly.
    #
    # Verified against the COMPLETE real uploaded file: 1,643,518 of
    # 1,643,520 real lines (99.9999%) match this one pattern. The other 2
    # are real, disclosed, deliberately-NOT-force-matched edge cases, not
    # swept under the rug:
    #   1. Line 1 is a single blank line at the very start of the file.
    #   2. Line 82948 is two real Squid records concatenated onto ONE
    #      physical line with no newline between them -- a genuine
    #      multi-process log-writing race in the real capture (the file
    #      turns out to be two different real Squid deployments'
    #      captures concatenated together: a 2006 segment with real
    #      client IPs/usernames and fractional-second timestamps, and a
    #      2012 segment, all from client_ip 127.0.0.1, with bare-integer
    #      (no fractional part) timestamps -- the corrupted line sits
    #      exactly at that concatenation boundary). Left honestly
    #      unrecognized rather than force-matched, same "don't guess"
    #      precedent as web_access_log_ncsa's own disclosed gap above.
    ("squid_native_access_log", re.compile(
        r'^(?P<timestamp>\d{9,10}(?:\.\d+)?)\s+(?P<elapsed>\d+)\s+(?P<client_ip>\S+)\s+'
        r'(?P<cache_result>[A-Z_]+)/(?P<status>\d+)\s+(?P<bytes>-?\d+)\s+(?P<method>\S+)\s+'
        r'(?P<url>\S+)\s+(?P<ident>\S+)\s+(?P<hierarchy>[A-Z_]+)/(?P<peer>\S+)\s+'
        r'(?P<content_type>\S+)\s*$')),
    #   - Timestamp: the real file itself proved the fractional-seconds
    #     part Squid's own format documentation always shows is NOT
    #     always present in real data -- the 2012 segment's timestamps
    #     are bare integers (e.g. "1335542309", no ".049"-style suffix).
    #     The regex makes the fractional part optional (`(?:\.\d+)?`) to
    #     cover both real shapes with one pattern. No new
    #     `_TIMESTAMP_FORMATS`/normalizer.py code needed either way --
    #     `_parse_timestamp()`'s existing bare-integer-epoch fallback
    #     (added for hpc_cluster_numbered_event) and float-epoch fallback
    #     (added for zeek_modbus_data_row, US-27) already cover both
    #     shapes generically.
    #   - Severity: no `level` field exists -- same situation as
    #     web_access_log_ncsa (US-33) -- but the real, mechanically-
    #     extractable HTTP `status` code is available, same "safely
    #     inferable from the format alone" reasoning as that format's own
    #     fallback, extended with one Squid-specific case: `status="000"`
    #     (real, evidenced 2,283 times, always paired with `bytes="0"` --
    #     confirmed by hand against the complete file) means Squid never
    #     received any real HTTP response at all, a genuine failed
    #     fetch -- 0 isn't a real HTTP status so it can't fall into the
    #     normal numeric bucket, and it's worth a human's attention, so
    #     WARN. Every real `TCP_DENIED` (access-control denial) line in
    #     the complete file already carries a real 4xx status (400/401/
    #     403/407, hand-verified via a full cross-tab against every
    #     `TCP_DENIED` line) -- so the ordinary HTTP-status bucket alone
    #     already classifies every real denial correctly, with no
    #     separate cache_result-based override rule needed. See
    #     normalizer.py's format-scoped fallback for the exact mapping.
    #   - Message: this format has no free-text message field either,
    #     same situation as web_access_log_ncsa/zeek_modbus_data_row --
    #     normalizer.py rebuilds one clean, readable message from the
    #     real captured fields (method/url/cache_result/status/bytes/
    #     elapsed/hierarchy/peer) rather than falling back to the raw
    #     line.

    # US-41 (2026-08-20): Kaspersky "KAVRemover" uninstall/cleanup tool's
    # own trace log, per Gal: "Please open US to support parsing of this
    # one." Real evidence: a complete, real 55-line sample file
    # (kavremvr_20260804_020727_pid_12008.log), e.g.:
    #   12008:4e70 02:07:27.459 KAVRemover tool version 1.0.5639
    #   12008:2658 02:07:31.830 Searching for installed products...
    #   12008:5828 02:10:06.920 Remove finished successfully
    # A decimal process ID, colon, hex thread ID (4e70/2658/5828 all
    # appear in this one file -- multiple worker threads log to the same
    # file), a bare HH:MM:SS.mmm time-of-day (no date at all -- see
    # normalizer.py's _KAVREMOVER_FILENAME_DATE_RE for how the date is
    # derived from the source FILENAME instead, confirmed directly with
    # Gal), then a free-text message.
    #
    # Severity: deliberately left UNKNOWN, per Gal's own explicit answer
    # when asked directly. Some lines carry an `error = N` return-code
    # field, but N is 0 on both genuine success AND many routine
    # in-progress lines in this one sample file -- not a clean severity
    # marker by itself, and there's no real nonzero-error sample yet to
    # confirm a mapping against. Same "don't guess, wait for evidence"
    # treatment as pfsense_openvpn.
    ("kavremover_trace", re.compile(
        r"^(?P<pid>\d+):(?P<tid>[0-9a-f]+)\s+(?P<timestamp>\d{2}:\d{2}:\d{2}\.\d+)\s+(?P<message>.*)$")),
]
# Insert BEFORE the generic skybox_trace so the more specific error/app-log patterns get first crack
LOG_FORMATS[1:1] = LOG_FORMATS_ROUND3

# US-48 (2026-08-21, per Gal: real Mac.log upload, 342,000+ records showing
# severity UNKNOWN/N-A in Log Explorer, asking "is there any technical way
# to solve it?"). Researched first (see project conversation/docs): macOS's
# classic BSD-syslog TEXT export style (as opposed to `log show --style
# json`/`--style ndjson`) genuinely has no severity field at all -- Apple's
# own `log(1)` docs confirm the `syslog` export style is only defined to be
# compatible with legacy syslog(1) text output, with no level column, and
# Gal confirmed directly he no longer has access to the source Mac to
# re-export in a structured style that WOULD carry a real severity. So this
# is NOT a parsing gap to fix by finding the "real" severity -- there isn't
# one recorded anywhere in this file. Gal explicitly chose "declutter only"
# over guessing one from message text: recognize this shape as a real,
# known format (rather than dumping 100% of it into the generic
# "unrecognized" bucket, which would also mask unrelated, actually-broken
# formats elsewhere), so normalizer.py can tag it and Log Explorer can hide
# it from the default view -- while being honest that severity truly is
# unknown here, not silently wrong.
#
# Two real line shapes confirmed against Gal's actual uploaded Mac.log
# (117,283 lines total; verified with a standalone Python match-rate check
# before writing this regex, not guessed from the earlier screenshot, which
# truncated every message with "..." and couldn't be trusted for edge
# cases):
#
#   1. The ordinary header shape, matched by 102,768 of 116,735 non-blank
#      lines (88%):
#        "Jul  1 09:00:55 calvisitor-10-105-160-95 kernel[0]: <message>"
#        "Jul  1 09:00:55 authorMacBook-Pro configd[53]: setting hostname..."
#      `process` intentionally allows embedded spaces and dots -- real
#      values in this file include "App Store", "Google Chrome", "BezelSer-
#      vices 255.10", "QQ jietu plugin", "com.apple.WebKit.WebContent" -- so
#      it can't be `\S+`. The pid bracket is optional (`(?:\[\d+\])?`) even
#      though 100% of this file's lines happen to have one, since bare
#      "process: message" with no pid is the more general, well-known BSD
#      syslog convention and there's no reason to require what this one
#      file's shape doesn't strictly need. One further real wrinkle: 1,074
#      lines carry an extra parenthetical AFTER the pid, naming a child
#      process launchd is reporting on behalf of, e.g.:
#        "com.apple.xpc.launchd[1] (com.apple.CoreLocationAgent[31342]): ..."
#      `(?:\s*\([^)]*\))?` accounts for that -- it's optional and doesn't
#      require a nested pid inside the parens, since one real example had
#      none ("(com.apple.xpc.launchd.domain.pid.WebContent.31349)").
#
#   2. syslogd's own de-duplication marker (host and process are omitted
#      entirely on this line -- this is standard syslogd behavior, not a
#      malformed line), matched by 4,377 of those same lines (3.7%):
#        "Jul  1 09:00:56 --- last message repeated 1 time ---"
#      Given its own dedicated pattern rather than folded into the generic
#      shape above, since it has no process/pid/message fields at all --
#      forcing it through the generic pattern would either fail to match or
#      require every other group to go optional, weakening the main
#      pattern for no reason.
#
# The remaining ~9,590 non-blank, non-matching lines (8%) are ALL
# tab-indented multi-line continuation text (e.g. a WeChat NSAutoresizing-
# MaskLayoutConstraint dump) -- confirmed these need no new code at all:
# parser_layer.py's existing, format-agnostic `_looks_like_continuation`
# already folds any line starting with whitespace into whatever record is
# currently open (its very first pattern is bare `^\s+`), regardless of
# that open record's format, so they correctly attach as continuations of
# the real header line above them without any change here.
#
# Deliberately NOT added to _TIMESTAMP_FORMATS in normalizer.py: this
# format's own timestamp has no year ("Jul  1 09:00:55"), so there's no way
# to build a real, non-guessed datetime from it alone -- it already falls
# through normalizer.py's existing, pre-established `timestamp_fallback`
# path (ingestion time + the "Inferred timestamp" tag), same as any other
# line whose own timestamp text doesn't parse. That's an existing, working
# mechanism this fix intentionally leaves untouched -- out of scope for
# what Gal asked for here (severity decluttering only).
LOG_FORMATS.extend([
    ("macos_syslog_repeat_marker", re.compile(
        r"^(?P<timestamp>[A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2})\s+"
        r"---\s*last message repeated (?P<count>\d+) times?\s*---\s*$")),
    ("macos_syslog_text", re.compile(
        r"^(?P<timestamp>[A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2})\s+"
        r"(?P<host>\S+)\s+"
        r"(?P<process>[^:\[]+?)"
        r"(?:\[(?P<pid>\d+)\])?"
        r"(?:\s*\([^)]*\))?"
        r":\s?(?P<message>.*)$")),
])

# ---------- Content-based type sniffing (catches mislabeled files like banners.log) ----------
def sniff_actual_type(path):
    """Best-effort detection of a file's REAL structure, regardless of its extension."""
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        sample_lines = [f.readline() for _ in range(20)]
    sample_lines = [l for l in sample_lines if l.strip()]
    if not sample_lines:
        return "empty"

    # JSON?
    stripped = sample_lines[0].strip()
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            json.loads("".join(sample_lines)) if len(sample_lines) < 5 else json.loads(sample_lines[0])
            return "json_or_jsonl"
        except (json.JSONDecodeError, ValueError):
            pass

    # XML/HTML?
    if stripped.startswith("<?xml") or stripped.startswith("<"):
        return "xml_or_html"

    # CSV-like: consistent quote-aware field count across lines, not matching known log patterns
    try:
        field_counts = [len(next(csv.reader([l]))) for l in sample_lines]
        if len(set(field_counts)) == 1 and field_counts[0] >= 3:
            any_log_match = any(pattern.match(l.rstrip("\n")) for l in sample_lines for _, pattern in LOG_FORMATS)
            if not any_log_match:
                return "csv_mislabeled"
    except Exception:
        pass

    return "plaintext_or_log"

# ---------- YAML ----------
import yaml as _yaml

def parse_yaml(path):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return _yaml.safe_load(f)

# ---------- Apache access_log (Combined/Common Log Format) ----------
APACHE_ACCESS_RE = re.compile(
    r'^(?P<ip>\S+) \S+ \S+ \[(?P<timestamp>[^\]]+)\] '
    r'"(?P<method>\S+) (?P<url>\S+) (?P<protocol>[^"]+)" '
    r'(?P<status>\d+) (?P<size>\S+)'
    r'(?: "(?P<referrer>[^"]*)" "(?P<useragent>[^"]*)")?'
)

def parse_apache_access_log(path):
    entries, unparsed = [], 0
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            m = APACHE_ACCESS_RE.match(line)
            if m:
                entries.append(m.groupdict())
            else:
                unparsed += 1
    return {"entries": entries, "unparsed": unparsed}

# ---------- Apache error_log ----------
APACHE_ERROR_RE = re.compile(
    r'^\[(?P<timestamp>[^\]]+)\] \[(?P<level>[^\]]+)\](?: \[client (?P<client>[^\]]+)\])? (?P<message>.*)$'
)

def parse_apache_error_log(path):
    entries, unparsed = [], 0
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            m = APACHE_ERROR_RE.match(line)
            if m:
                entries.append(m.groupdict())
            else:
                unparsed += 1
    return {"entries": entries, "unparsed": unparsed}

# ---------- Logstash pipeline config (input{}/filter{}/output{} DSL — NOT .properties grammar) ----------
def parse_logstash_conf(path):
    """Lightweight structural parser: extracts top-level blocks (input/filter/output),
    nested plugin blocks, and key => value settings. Does not fully parse Ruby-like
    expressions inside grok patterns/codecs -- those are captured as raw value strings."""
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        text = f.read()

    top_blocks = re.findall(r'(\w+)\s*\{', text)
    kv_pairs = re.findall(r'(\S+)\s*=>\s*("[^"]*"|\[[^\]]*\]|\S+)', text)
    plugins = re.findall(r'\n?\s*(\w+)\s*\{', text)

    return {
        "top_level_block_types": sorted(set(b for b in top_blocks if b in ("input", "filter", "output"))),
        "all_block_names": top_blocks,
        "key_value_settings": kv_pairs,
    }

# ---------- Domain classifier (groups files by which unrelated dataset they belong to) ----------
DOMAIN_RULES = {
    "skybox_security": {
        "filename_hints": ["skybox", "sb_server", "sb_log4j", "sample_sb_common", "access_result",
                            "explainroute", "explaintree", "fa_query", "cm_stats", "changetracking",
                            "accessanalyzer", "vul_detection", "banners", "activity", "audit", "boot",
                            "config.log", "model.log", "slow_aa", "tasks.log", "service.log", "fips",
                            "create_logs", "netdata", "debug_cm", "debug_sb", "facade", "startdb",
                            "oomkill", "rua_ng", "lea.log", "stats.log", "spm_aa", "fr-analyzer",
                            "old_aa", "sns_viewtraffic", "collectiontaskdetails", "debug.log",
                            "debug_", "slow.log", "cm_id", "collection task"],
        "content_hints": ["com.skybox.view", "skyboxview", "AccessAnalyzer"],
    },
    "personal_machine": {
        "filename_hints": ["dtcinstall", "windowsupdate", "comsetup", "poqexec", "setuperr",
                            "zopener", "lsplog", "pycharm_wingman", "claude_tool_call", "mcp-crash",
                            "primary17", "filesystemloggingcache", "v01tmp"],
        "content_hints": ["c:\\users\\", "winword", "claude extensions", "office.experimentation"],
    },
    "es_logstash_training": {
        "filename_hints": ["accidentology", "template.json", "access_log", "error_log", "logstash",
                            "mysql.conf", "csv_to_es", "tcp_flags", "base.rb", "threadable.rb",
                            "startup.options", "log4j2.properties"],
        "content_hints": ["es-police-course", "vagrant", "movielens", "combinedapachelog"],
    },
}

def classify_file_domain(path, sample_bytes=4000):
    path = Path(path)
    name_lower = path.name.lower()
    for domain, rules in DOMAIN_RULES.items():
        if any(hint in name_lower for hint in rules["filename_hints"]):
            return domain
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            sample = f.read(sample_bytes).lower()
        for domain, rules in DOMAIN_RULES.items():
            if any(hint in sample for hint in rules["content_hints"]):
                return domain
    except Exception:
        pass
    return "unknown"

def classify_all_files(dir_path=PROJECT_DIR):
    dir_path = Path(dir_path)
    results = {}
    for f in sorted(dir_path.iterdir()):
        if f.is_file():
            results[f.name] = classify_file_domain(f)
    return results
