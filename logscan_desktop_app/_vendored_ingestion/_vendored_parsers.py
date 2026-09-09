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
    # HDFS V2 (log4j default ConversionPattern, no [thread] bracket) --
    # US-69 follow-up, 2026-08-31. Gal asked to "support severity in
    # HDFS datanode_mesos files"; after one round covering a single
    # no-timestamp-at-all line (see hdfs_datanode_namenode_log above),
    # he pasted two much larger real excerpts labeled "HDFS V2 sample"
    # and "another sample from the same log file", e.g.:
    #   2015-12-03 14:37:47,618 INFO org.apache.hadoop.hdfs.server.
    #   datanode.DataNode: registered UNIX signal handlers for
    #   [TERM, HUP, INT]
    #   2016-10-06 19:12:21,009 INFO org.apache.hadoop.hdfs.server.
    #   datanode.fsdataset.impl.FsDatasetAsyncDiskService: Deleted
    #   BP-108841162-10.10.34.11-1440074360971 blk_1075164904_1424080
    #   file /opt/hdfs/data/.../blk_1075164904
    # Same underlying DataNode/logger family as hdfs_datanode_namenode_
    # log above (some of it literally the same FsDatasetAsyncDiskService
    # logger), but with a real "YYYY-MM-DD HH:MM:SS,mmm LEVEL logger:
    # message" shape -- log4j's default ConversionPattern with no
    # "[thread]" bracket between LEVEL and logger, i.e. the exact same
    # "no thread bracket" situation spark_log4j_slash_timestamp
    # documents just above (kept as its own format for the same reason:
    # making log4j_style_level_bracket_thread's own thread bracket
    # optional would risk that pattern swallowing lines it shouldn't).
    # Verified against the real code before writing this: every one of
    # these lines previously fell through to format="unrecognized"/
    # UNKNOWN (confirmed by running Gal's real excerpt through
    # ingest_file() directly), AND confirmed that adding this shape
    # directly onto hdfs_datanode_namenode_log's own regex instead (as a
    # further optional-timestamp branch there) never actually matched --
    # skybox_timestamp_msg's generic "TIMESTAMP message" catch-all,
    # which is earlier in this list, claims lines with this timestamp
    # shape first. Placed here (right after the two other "no thread
    # bracket, ISO-ish timestamp, LEVEL logger: message" formats) so it
    # gets first crack ahead of that catch-all, same placement reasoning
    # zookeeper_dash_level_bracket_context's own comment documents
    # above. Severity comes purely from the real `level` token via the
    # generic _SEVERITY_ALIASES table -- no format-specific severity
    # code needed, same as hdfs_datanode_namenode_log.
    #
    # The real "HDFS V2 sample" excerpt also included a classic Hadoop
    # daemon startup banner (a "STARTUP_MSG:" header line followed by a
    # "/****.../STARTUP_MSG:   host = .../****.../" multi-line block) --
    # see parser_layer.py's _CONTINUATION_PATTERNS for the matching fix
    # that keeps that whole block as ONE record instead of fragmenting
    # it into several bogus unrecognized ones (same bug class as the
    # Kryo/Container-killed/Thread-dump continuation fixes already in
    # this project).
    #
    # Honest disclosure: based on real pasted excerpts, not a complete
    # uploaded file -- same "representative sample" caveat as every
    # other format in this file added the same way. Worth re-checking
    # against a real, complete HDFS V2/datanode_mesos file if Gal can
    # share one, especially for a level other than INFO or a logger name
    # shape not seen in either sample so far.
    ("hdfs_v2_log4j_style_no_thread", re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3})\s+"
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

    # US-49 (2026-08-23): Zeek/Bro conn.log (the connection/flow log --
    # one line per observed network connection), per Gal: "again there is
    # a log format that we parse as unknown to all of its log lines" ->
    # "the file is huge conn.log" -> (after being asked what it looked
    # like) "it seems like access rules logs". This is exactly the
    # follow-up the zeek_modbus_data_row writeup above (US-27) explicitly
    # predicted: "Zeek emits many other self-describing log types --
    # conn.log, dns.log, http.log, notice.log, etc. -- using the same
    # header framework with different columns; those are out of scope
    # here and would need their own future US if/when Gal has real
    # samples of them." Gal now has real samples.
    #
    # Real evidence: Gal pasted two batches of real data rows directly
    # (no file upload this time, since the source file is "huge" -- his
    # words -- so a small representative sample was requested and given
    # instead, same "build from real evidence, not a guess" bar as every
    # other format in this file), together ~150 real lines, all with
    # EXACTLY 20 tab-separated fields, 0 exceptions. He did not paste the
    # "#"-prefixed header block (his export appears to already have it
    # stripped, or never had one), only data rows -- e.g.:
    #   1331901000.000000	CCUIP21wTjqkj8ZqX5	192.168.202.79	50463	192.168.229.251	80	tcp	-	-	-	-	SH	-	0	Fa	1	52	1	52	(empty)
    #   1331901000.000000	CHEt7z3AzG4gyCNgci	192.168.202.79	50465	192.168.229.251	80	tcp	http	0.010000	166	214	SF	-	0	ShADfFa	4	382	3	382	(empty)
    #   1332001395.670000	CqwaCeANx5aZsElIa	192.168.202.79	38838	192.168.229.251	58739	tcp	-	0.010000	0	0	REJ	-	0	Sr	1	44	1	40	(empty)
    #   1332001395.680000	C2j75z4ck0VwDefKQ5	192.168.202.79	38838	192.168.229.254	4473	tcp	-	-	-	-	S0	-	0	S	1	44	0	0	(empty)
    #
    # If a "#"-prefixed header block IS present in Gal's real full file,
    # it's already handled -- zeek_modbus_meta_line's regex only checks
    # the directive keyword (separator/fields/types/etc.), not the
    # `#path` VALUE, so it matches conn.log's header/footer lines exactly
    # as well as modbus.log's, with no changes needed there.
    #
    # Root cause of the "all of its log lines" unknown-format symptom:
    # zeek_modbus_data_row (immediately above) requires EXACTLY 8
    # tab-separated fields ending the line -- conn.log's real data rows
    # have 20, so the 8th group's `[^\t]+$` can never reach end-of-line
    # (there are 12 more real tabs still to come) and the match always
    # fails. Every real connection row was falling straight through to
    # format="unrecognized"/severity=UNKNOWN.
    #
    # Field layout (20 tab-separated columns, verified identical across
    # every one of Gal's real pasted lines):
    #   ts uid id.orig_h id.orig_p id.resp_h id.resp_p proto service
    #   duration orig_bytes resp_bytes conn_state local_orig missed_bytes
    #   history orig_pkts orig_ip_bytes resp_pkts resp_ip_bytes tunnel_parents
    # This is Zeek/Bro's OLDER conn.log schema (no separate `local_resp`
    # column, which later Zeek/Bro versions added after `local_orig`) --
    # consistent with the real epoch timestamps seen (~1331901000 /
    # ~1332001395, both March 2012), an era predating that schema change.
    # Not a guess: the exact 20-field count and field meanings are Zeek's
    # own long-documented, stable conn.log schema for this era, and every
    # real line Gal pasted has exactly 20 tab-separated fields in exactly
    # this order -- verified by hand against multiple real lines, same
    # bar as zeek_modbus_data_row's own field-position verification.
    ("zeek_conn_data_row", re.compile(
        r"^(?P<timestamp>\d{9,10}\.\d+)\t(?P<uid>[^\t]+)\t(?P<orig_h>[^\t]+)\t(?P<orig_p>\d+)\t"
        r"(?P<resp_h>[^\t]+)\t(?P<resp_p>\d+)\t(?P<proto>[^\t]+)\t(?P<service>[^\t]+)\t"
        r"(?P<duration>[^\t]+)\t(?P<orig_bytes>[^\t]+)\t(?P<resp_bytes>[^\t]+)\t(?P<conn_state>[^\t]+)\t"
        r"(?P<local_orig>[^\t]+)\t(?P<missed_bytes>[^\t]+)\t(?P<history>[^\t]+)\t(?P<orig_pkts>[^\t]+)\t"
        r"(?P<orig_ip_bytes>[^\t]+)\t(?P<resp_pkts>[^\t]+)\t(?P<resp_ip_bytes>[^\t]+)\t(?P<tunnel_parents>[^\t]+)$")),
    #   - zeek_conn_data_row: one real observed connection per line, same
    #     "no free-text message field at all" situation as
    #     zeek_modbus_data_row -- normalizer.py rebuilds one clean,
    #     readable message from the real captured fields rather than
    #     falling back to the raw tab-separated line (same jumbled-tabs
    #     problem that fix disclosed). `ts` reuses the exact same
    #     float-epoch _parse_timestamp() fallback zeek_modbus_data_row
    #     already added -- no normalizer.py timestamp changes needed.
    #   - Severity: `conn_state` is Zeek's own documented, fixed,
    #     mechanically-extractable enum describing how the connection's
    #     TCP handshake/teardown actually went -- same "safely inferable
    #     from the format alone" reasoning as zeek_modbus_data_row's
    #     `exception` field / pfsense_filterlog's `action` field. Four
    #     values are directly evidenced in Gal's real pasted lines: `SF`
    #     (normal establishment and termination -- by far the most common
    #     in his sample), `S0` (connection attempt seen, no reply at all
    #     -- a real, documented "nobody answered" signal), `REJ`
    #     (connection attempt actively rejected), and `SH` (originator
    #     sent SYN then FIN with no SYN-ACK from the responder at all --
    #     an incomplete/abnormal handshake). See normalizer.py's
    #     format-scoped fallback for the actual conn_state->Severity
    #     mapping and which values are evidenced vs. documented-only.
    #   - `service`/`duration`/`orig_bytes`/`resp_bytes`/`local_orig`
    #     legitimately show Zeek's own "-" (unset) marker on many real
    #     lines (e.g. `service` is "-" whenever Zeek couldn't identify an
    #     application protocol) -- this is real, correct Zeek output, not
    #     a parsing gap, so these groups accept "-" like any other value
    #     rather than requiring something more specific.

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

# US-56 (2026-08-25, per Gal: real maccdc2012_fast_alert.7z upload, a Log
# Explorer screenshot showing UNKNOWN-severity rows with ATTACK-RESPONSES-
# style message text -- "Please open US to add support to this kind of
# logs lines", confirmed via follow-up "the new US is about pcap logs
# files and messages" that this is about the alert content, not real
# binary pcap capture data). Extracted the complete real uploaded 7z
# archive (py7zr) and verified this regex against every one of its
# 2,750,422 real lines (17 member files, one genuinely empty) with a
# standalone Python match-rate check before writing anything into this
# codebase -- 2,750,422/2,750,422 matched, 0 unrecognized, same
# "verified against the complete file, never a guess from a screenshot"
# bar as every other format in this project.
#
# This is Snort/Suricata's classic "fast alert" IDS output style, one
# alert per physical line, no continuation lines observed anywhere in
# the real data:
#   03/16-07:30:00.000000  [**] [1:2009358:5] ET SCAN Nmap Scripting
#   Engine User-Agent Detected (Nmap Scripting Engine) [**]
#   [Classification: Web Application Attack] [Priority: 1] {TCP}
#   192.168.202.79:50465 -> 192.168.229.251:80
#
# Real, mechanically-extractable severity signal already on every line
# (not guessed from the free-text message): Snort/Suricata's own
# `Priority` field, a small closed enum with exactly 3 real values
# across the complete file -- 1 (1,603,621 lines), 2 (526,617 lines),
# 3 (620,184 lines) -- same "safely inferable from the format alone"
# reasoning as pfsense_filterlog's action field / Cisco's severity
# digit / zeek_modbus_data_row's exception field. Standard, documented
# Snort/Suricata convention (not this project's own invention): LOWER
# Priority number means a MORE severe alert (1 = high, 2 = medium, 3 =
# low) -- mapped in normalizer.py to ERROR/WARN/INFO respectively. Every
# line in this format is already a triggered IDS alert (Snort only
# writes a fast-alert line when a rule fired), so even Priority 3 still
# maps to a real, non-UNKNOWN severity rather than being left unknown --
# unlike e.g. zeek_conn_data_row, there's no "nothing happened" value in
# this enum to map to anything lower.
#
# Real protocol distribution across the complete file, captured for
# completeness though not used for severity: TCP 1,890,702 / ICMP
# 771,783 / UDP 85,654 / IPV6-ICMP 2,282 / IGMP 1 -- note IPV6-ICMP is a
# genuinely distinct `{PROTO}` value from plain ICMP in the real data,
# not folded together. ICMP/IPV6-ICMP/IGMP lines have no port numbers on
# either endpoint (those protocols have no concept of a port), so the
# trailing `SRC[:PORT] -> DST[:PORT]` text is captured as one raw
# `endpoints` group rather than further split into separate src/dst/port
# fields -- deliberately, since some real UDP lines in this file carry
# IPv6 link-local addresses with embedded colons
# (`fe80::4c3a:e571:4cfc:b70c:55060 -> ff02::c:1900`), which would make
# a "split on the last colon for the port" rule ambiguous/wrong for
# those lines. Splitting endpoints into real structured src/dst/port
# fields is left as a possible future refinement, not required for
# this story's severity-fix goal.
#
# No year anywhere in the timestamp (`MM/DD-HH:MM:SS.ffffff`) -- same
# gap already handled for pfSense/Cisco IOS's own year-less BSD-style
# timestamps (US-25, US-31). Deliberately NOT added to
# _TIMESTAMP_FORMATS: fabricating a year would misrepresent the real
# date, so this format's timestamp text simply fails every existing
# _TIMESTAMP_FORMATS entry (verified none of them accidentally match
# this shape) and falls through to the existing, pre-established
# `timestamp_fallback` path (ingestion time + the "Inferred timestamp"
# tag) -- an existing, working mechanism, not something new built here.
LOG_FORMATS.extend([
    ("snort_fast_alert", re.compile(
        r"^(?P<timestamp>\d{2}/\d{2}-\d{2}:\d{2}:\d{2}\.\d+)\s+"
        r"\[\*\*\]\s+"
        r"\[(?P<gid>\d+):(?P<sid>\d+):(?P<rev>\d+)\]\s+"
        r"(?P<message>.+?)\s+"
        r"\[\*\*\]\s+"
        r"\[Classification:\s*(?P<classification>[^\]]*)\]\s+"
        r"\[Priority:\s*(?P<priority>\d+)\]\s+"
        r"\{(?P<proto>[A-Za-z0-9_-]+)\}\s+"
        r"(?P<endpoints>.+)$")),
])

# Added 2026-09-02 (US-76, opened earlier after a Log Explorer screenshot
# showed UNKNOWN-severity rows from an "alert.full" file, blocked pending
# a real sample -- same evidence bar as every format in this project, and
# the notes doc explicitly said "needs the actual raw alert.full file").
# Gal then uploaded 3 real files -- alert.full.maccdc2012_00013.pcap
# (9,065,321 bytes), _00002.pcap, and _00003.pcap -- captioned "alerts
# logs example". Despite the ".pcap" extension (and Gal's own follow-up
# "its pcap files"), directly inspecting all 3 with `file` and by reading
# their content confirms they are genuinely plain ASCII text, not binary
# packet captures -- e.g. `file` reports "ASCII text" and the first bytes
# are literally `[**] [1:399:6] ICMP Destination Unreachable...`, not a
# pcap magic number (0xa1b2c3d4/0xd4c3b2a1). This is the SAME false-alarm
# pattern already hit once before on this exact MACCDC2012 dataset during
# US-56 (see that story's own real-evidence comment above: Gal's
# follow-up "the new US is about pcap logs files and messages" confirmed
# THAT story was about alert content too, not binary captures) -- these
# tools most likely got their ".pcap" suffix because they were produced
# by running Snort/Suricata against a same-named .pcap capture file and
# the alert-output filename just kept that original stem, not because
# the content itself is a capture.
#
# This is Snort/Suricata's classic multi-line "full" alert mode (as
# opposed to snort_fast_alert's one-line "fast" mode above) -- one alert
# is a HEADER line followed by several fixed-shape DETAIL lines, blank-
# line separated from the next alert, e.g. (real, verbatim):
#   [**] [1:399:6] ICMP Destination Unreachable Host Unreachable [**]
#   [Classification: Misc activity] [Priority: 3]
#   03/16-16:26:48.330000 192.168.202.1 -> 192.168.202.76
#   ICMP TTL:255 TOS:0x0 ID:45501 IpLen:20 DgmLen:56
#   Type:3  Code:1  DESTINATION UNREACHABLE: HOST UNREACHABLE
#   ** ORIGINAL DATAGRAM DUMP:
#   192.168.202.76:33014 -> 10.10.99.156:5060
#   UDP TTL:127 TOS:0x0 ID:28139 IpLen:20 DgmLen:663 DF
#   Len: 635  Csum: 41528
#   ** END OF DUMP
#   <blank line -- ends the alert>
#
# Only the FIRST line (`[**] [gid:sid:rev] message [**]`) is registered
# here as a LOG_FORMATS pattern -- exactly the same "header line matches,
# everything else folds in as continuation" design already used for every
# other multi-line format in this codebase (see parser_layer.py). The
# remaining detail lines (Classification/Priority, timestamp+addresses,
# protocol header, TCP flags/ICMP type-code/TCP options, the optional
# "ORIGINAL DATAGRAM DUMP" nested section, and any trailing "[Xref =>
# ...]" reference lines -- which can appear concatenated multiple-per-
# physical-line with no separator) are matched by a new, narrowly-scoped
# set of continuation patterns in parser_layer.py, gated on
# `self._open_record.format == "snort_alert_full_header"` -- deliberately
# NOT the unconditional skybox_trace-style "treat any line as
# continuation" override, since that would swallow the blank line that
# has to close each alert block. See parser_layer.py's own comment for
# the full pattern list and why each shape is needed.
#
# Verified against the complete concatenated content of all 3 real
# uploaded files (337,717 total real lines, 44,735 real alert blocks):
# this header regex matches all 44,735 header lines with 0 failures, and
# the combined set of header + continuation patterns achieves 100% line-
# shape coverage -- 0 unmatched lines out of 337,717 -- the same "verified
# against the complete file, never a guess" bar as every format in this
# project. (Confirmed via a standalone match-rate script before writing
# any of this, same discipline as snort_fast_alert/US-56.)
#
# Real, mechanically-extractable severity signal (same field, same
# convention as snort_fast_alert/US-56, reused verbatim rather than
# re-invented): the `Priority` field on the Classification/Priority
# continuation line, LOWER number = MORE severe. Mapped in normalizer.py
# to ERROR/WARN/INFO for Priority 1/2/3 respectively -- see that file's
# `snort_fast_alert` severity block, this format's block sits right next
# to it and reuses the exact same mapping for consistency between Snort's
# two alert output modes.
#
# No year anywhere in the timestamp (`MM/DD-HH:MM:SS.ffffff`, same shape
# as snort_fast_alert's) -- same gap, same fix: deliberately NOT added to
# _TIMESTAMP_FORMATS (fabricating a year would misrepresent the real
# date), so it falls through to the existing, pre-established
# `timestamp_fallback` path (ingestion time + "Inferred timestamp" tag).
LOG_FORMATS.extend([
    ("snort_alert_full_header", re.compile(
        r"^\[\*\*\]\s+"
        r"\[(?P<gid>\d+):(?P<sid>\d+):(?P<rev>\d+)\]\s+"
        r"(?P<message>.+?)\s+"
        r"\[\*\*\]\s*$")),
])

# Added 2026-08-26 (US-61, opened after Gal asked "Please add US to add
# support in hdfs.log parsing," then confirmed still open when he later
# asked "does hdfs.log was fixed already" -- answer at that point was no,
# this fix was blocked on a real sample of his actual HDFS.log, per this
# story's notes doc). Gal then pasted two large, real excerpts of actual
# HDFS.log lines (not a screenshot, not a guess) -- first one labeled
# afterward as "hdfs example", second one arriving separately with more
# message-shape variety. Both samples are the standard LogHub/loghub
# public HDFS_v1 dataset shape: Apache Hadoop HDFS DataNode/NameNode
# (FSNamesystem) log output with block-replication activity.
#
# Real lines (verbatim, across both pasted samples):
#   081109 203518 143 INFO dfs.DataNode$DataXceiver: Receiving block blk_-1608999687919862906 src: /10.250.19.102:54106 dest: /10.250.19.102:50010
#   081109 203518 35 INFO dfs.FSNamesystem: BLOCK* NameSystem.allocateBlock: /mnt/hadoop/mapred/system/job_200811092030_0001/job.jar. blk_-1608999687919862906
#   081109 203519 143 INFO dfs.DataNode$PacketResponder: PacketResponder 1 for block blk_-1608999687919862906 terminating
#   081111 082109 26 INFO dfs.FSNamesystem: BLOCK* NameSystem.addStoredBlock: blockMap updated: 10.250.10.6:50010 is added to blk_-1608999687919862906 size 91178
#   081111 082109 24259 INFO dfs.DataNode$DataTransfer: 10.250.10.6:50010:Transmitted block blk_-1608999687919862906 to /10.250.10.6:50010
#
# Shape: "<YYMMDD> <HHMMSS> <PID> <LEVEL> <component>: <message>" --
#   - timestamp has NO separators in either half (6-digit date, 6-digit
#     time, single space between): "081109 203518" = 2008-11-09 20:35:18.
#     No existing _TIMESTAMP_FORMATS entry covers this exact
#     no-separator-within-each-half shape (spark_log4j_slash_timestamp's
#     "%y/%m/%d %H:%M:%S" is the closest existing 2-digit-year format, but
#     it needs slashes/colons) -- a new "%y%m%d %H%M%S" entry was added
#     to normalizer.py's _TIMESTAMP_FORMATS. Same 2-digit-year century-
#     pivot behavior already relied on for spark_log4j_slash_timestamp
#     applies here (Python's strptime %y: 00-68 -> 2000-2068), which
#     correctly resolves "08" -> 2008 for this dataset.
#   - `pid` is a bare digit token of varying length (143, 35, 26, 24259
#     all seen for real) -- likely an internal thread/task number rather
#     than a real OS PID, but captured under that name for consistency
#     with openstack_nova_service_log's own `pid` group. Not wired to a
#     display field yet, same as that format's `pid`/`source_file`.
#   - `logger` is a single whitespace-free token ending in a literal
#     colon, e.g. "dfs.DataNode$DataXceiver", "dfs.FSNamesystem",
#     "dfs.DataNode$PacketResponder", "dfs.DataNode$DataTransfer",
#     "dfs.DataNode" -- the "$" is a literal character inside a Java
#     inner-class name here, not a regex metacharacter; `\S+` treats it
#     as an ordinary character so no escaping is needed.
#   - `level`: only "INFO" was directly observed across both real
#     samples -- no WARN/ERROR/FATAL/DEBUG line seen yet. Same call as
#     openstack_nova_service_log above: the full standard Hadoop/log4j
#     severity vocabulary (INFO/WARN/WARNING/ERROR/FATAL/DEBUG) is
#     accepted anyway, since (a) it's the literal, documented vocabulary
#     this exact log family's own log4j configuration can emit -- not a
#     free-text guess -- and (b) `_SEVERITY_ALIASES` in normalizer.py
#     already correctly maps every one of those tokens, so accepting them
#     costs nothing and avoids a second story/fix the day Gal's HDFS.log
#     happens to contain its first WARN or ERROR line.
#   - `message` uses `\s*` (not `\s+`) before it, matching the
#     openstack_nova_service_log precedent's reasoning -- no empty-message
#     line has been observed in either real sample, but this format's
#     component-only lines are structurally close enough to that format's
#     traceback-continuation edge case that the more permissive separator
#     costs nothing and avoids the same class of whole-line mismatch if
#     one ever turns up.
#
# Verified against both real pasted samples (first sample: block-receive/
# allocate/packet-responder lines; second sample: additional
# received/served/transfer/replicate-ask message shapes) -- 100% matched,
# all INFO. Deliberately NOT verified against a complete uploaded
# HDFS.log file -- same disclosed caveat class as hpc_cluster_numbered_event
# above: built from representative real samples, not a full-file upload,
# so re-test against the real file is worthwhile once Gal can upload one,
# particularly if it contains a level other than INFO or a component name
# not seen in either sample.
LOG_FORMATS.extend([
    ("hdfs_datanode_namenode_log", re.compile(
        # timestamp+pid made optional-as-a-unit 2026-08-31 (US-69
        # follow-up): Gal asked to "support severity in HDFS
        # datanode_mesos files" and pasted one real line --
        #   INFO org.apache.hadoop.hdfs.server.datanode.fsdataset.impl.
        #   FsDatasetAsyncDiskService: Scheduling blk_1074178951_438127
        #   file /opt/hdfs/data/.../blk_1074178951 for deletion
        # -- a genuine HDFS DataNode logger/message (fsdataset block-
        # deletion scheduling), but with NO leading "YYMMDD HHMMSS PID"
        # prefix at all (very likely stripped -- or never attached -- by
        # however this Mesos-orchestrated deployment captures container
        # stdout, unlike the plain YARN/on-host deployment US-61's
        # original two samples came from). Verified against the real
        # code before changing it: this line previously fell all the way
        # through to "unrecognized"/UNKNOWN (confirmed by actually
        # running it through ingest_file()), exactly matching Gal's
        # report. Rather than add a whole second near-duplicate format,
        # the timestamp+pid prefix is now wrapped as one optional group
        # (both present or both absent, never just one) -- every
        # existing YARN/on-host line (with the prefix) still matches
        # identically to before, and this Mesos-style line (without it)
        # now matches too. Severity still comes purely from the real
        # `level` token via the generic _SEVERITY_ALIASES table (no
        # format-specific severity code exists for this format, by
        # design -- see this format's own original comment above) --
        # this Mesos sample gets INFO automatically, no new code needed
        # there. `timestamp`/`pid` are None when the prefix is absent,
        # which normalizer.py already handles safely (falls through to
        # the existing timestamp_fallback mechanism, same as any other
        # no-timestamp format).
        #
        # 2026-08-31, later the same day: Gal then pasted two much
        # larger real excerpts ("HDFS V2 sample" / "another sample from
        # the same log file") using a THIRD, different timestamp shape
        # ("YYYY-MM-DD HH:MM:SS,mmm", no PID) on the same underlying
        # DataNode/logger family -- see the separate
        # "hdfs_v2_log4j_style_no_thread" format below for that one.
        # It was deliberately NOT folded into this regex as a further
        # optional-timestamp alternative: doing so would have this
        # pattern collide with (i.e. steal matches from) the earlier,
        # more specific skybox_timestamp_msg-family catch-alls a few
        # hundred lines up (confirmed directly -- adding that
        # alternative here never even got exercised for a real file,
        # since skybox_timestamp_msg's own generic "TIMESTAMP message"
        # shape already claims every one of those lines first, being
        # earlier in this list). Same reasoning `spark_log4j_slash_
        # timestamp_format`'s own comment already gives for why IT is a
        # separate format from log4j_style_level_bracket_thread rather
        # than an optional-thread-bracket addition to that one: keeping
        # each timestamp shape its own pattern, placed early enough in
        # this list to get first crack ahead of the generic catch-alls,
        # is the established, lower-risk way to add a shape here.
        #
        # Honest disclosure: based on exactly ONE real pasted line --
        # same "representative sample, not a full file" caveat this
        # format's original comment already carries, and same as this
        # project's other single-line-evidence deliveries (e.g.
        # hpc_cluster_numbered_event). Worth re-checking against a real
        # HDFS datanode_mesos file if Gal can share one, especially for
        # a level other than INFO or a logger name shape not seen here.
        r"^(?:(?P<timestamp>\d{6} \d{6})\s+(?P<pid>\d+)\s+)?"
        r"(?P<level>INFO|WARN|WARNING|ERROR|FATAL|DEBUG)\s+"
        r"(?P<logger>\S+):\s*(?P<message>.*)$")),
])

# US-63 (2026-08-27): Zeek/Bro dns.log/http.log/files.log/notice.log/
# weird.log support -- the exact follow-up US-27's own writeup (see
# zeek_modbus_data_row above) predicted: "conn.log, dns.log, http.log,
# notice.log, etc. -- using the same header framework with different
# columns; those are out of scope here and would need their own future
# US if/when Gal has real samples of them." Found this time not from a
# direct format request but while sourcing real US-60 (Hadoop) evidence:
# Gal pointed at a device folder expecting Hadoop files
# (C:\Users\galwo\OneDrive\Documents\Log_examples) which turned out to
# hold 2,000+ real Zeek capture bundles instead (likely a malware-
# sandbox dataset -- one real bundle's notice.log shows a genuine
# TeamCymruMalwareHashRegistry::Match hit). Gal: "yes please open USs."
#
# Real evidence: one full real bundle's dns.log/http.log/files.log/
# notice.log/weird.log read directly via the device bridge (not
# guessed from filenames) -- every file is standard Zeek TSV output,
# self-describing via #fields/#types header comments (already handled
# by zeek_modbus_meta_line above -- that pattern only checks the
# directive keyword, not the #path value, so it already matches every
# Zeek log type's header/footer lines with no changes needed here).
# Each new pattern below requires the EXACT real tab-count from that
# bundle's #fields line, hand-verified against the real data row(s) --
# same "exact field count, anchored to end-of-line" discipline as
# zeek_modbus_data_row/zeek_conn_data_row above, which is what makes
# these safe to add side by side: a conn.log row (20 fields) can never
# satisfy a dns.log pattern (23 fields) or vice versa.
LOG_FORMATS.extend([
    # dns.log -- 23 tab-separated fields. Real line:
    #   1338422967.018647	C05DzHkyLOXv22Cgl	192.168.88.10	1029	4.2.2.3	53	udp	52623	myfecm.com	1	C_INTERNET	1	A	0	NOERROR	F	F	T	T	0	188.121.46.128	3572.000000	F
    # orig_p/resp_p kept as \d+ (a DNS query always rides a real
    # connection with real ports, same as conn.log/modbus.log).
    ("zeek_dns_data_row", re.compile(
        r"^(?P<timestamp>\d{9,10}\.\d+)\t(?P<uid>[^\t]+)\t(?P<orig_h>[^\t]+)\t(?P<orig_p>\d+)\t"
        r"(?P<resp_h>[^\t]+)\t(?P<resp_p>\d+)\t(?P<proto>[^\t]+)\t(?P<trans_id>[^\t]+)\t"
        r"(?P<query>[^\t]+)\t(?P<qclass>[^\t]+)\t(?P<qclass_name>[^\t]+)\t(?P<qtype>[^\t]+)\t"
        r"(?P<qtype_name>[^\t]+)\t(?P<rcode>[^\t]+)\t(?P<rcode_name>[^\t]+)\t(?P<AA>[^\t]+)\t"
        r"(?P<TC>[^\t]+)\t(?P<RD>[^\t]+)\t(?P<RA>[^\t]+)\t(?P<Z>[^\t]+)\t(?P<answers>[^\t]+)\t"
        r"(?P<TTLs>[^\t]+)\t(?P<rejected>[^\t]+)$")),

    # http.log -- 27 tab-separated fields. Real line:
    #   1338422967.177343	CrQHma1CbrFKWHqpdd	192.168.88.10	1030	188.121.46.128	80	1	GET	myfecm.com	/	-	Mozilla/4.0 (compatible; MSIE 6.0; Windows NT 5.1; SV1)	0	4910	200	OK	-	-	-	(empty)	-	-	-	-	-	FmrItE3tE6uWAdmZV	text/html
    # `user_agent` legitimately contains spaces/parens/semicolons (real
    # data above) -- fine, `[^\t]+` only excludes the real tab
    # delimiter, never a space.
    #
    # US-74 follow-up (2026-09-02): `status_code` was `\d+`-only until
    # now, per Gal's real, complete http1.log (uploaded after the
    # original US-74 investigation couldn't reproduce his exact UNKNOWN
    # rows from two OTHER real samples that happened to have no unset
    # status codes at all). This file's 60 real data rows are ALL still
    # exactly 27 tab-separated fields (grep-verified: `awk -F'\t' '{print
    # NF}'` -> 27 for every row) -- but row 68 has a real, legitimate
    # Zeek "unset field" marker (`-`) for `status_code` itself:
    #   1338520833.776728	CYg8Lw3lMDCRlKVToc	192.168.81.10	1052	200.90.144.24	80	1	GET	mijijub.ru	/newm001.exe	-	-	0	0	-	-	-	-	-	(empty)	-	-	-	-	-	-	-
    # (a GET that never got any HTTP response at all -- Zeek has no
    # status code to record, so it uses its own documented "unset"
    # marker, exactly the same `-` convention already handled elsewhere
    # in this format, e.g. `referrer`/`filename`/`username`). Requiring
    # `\d+` meant this ONE field failing to match failed the ENTIRE
    # line's `$`-anchored match -- not just an UNKNOWN severity, but the
    # whole row falling through to `format="unrecognized"` and rendering
    # as a raw, un-reconstructed tab-separated string in Log Explorer
    # (exactly Gal's screenshot: a message column showing raw epoch/uid/
    # IP/number fields instead of a readable "GET host/uri -> ..."
    # sentence). Widened to `\d+|-` so a real unset status code is
    # recognized as this format like every other real value, instead of
    # silently rejecting the whole row over one field. Severity handling
    # for this specific value is a separate, disclosed design decision --
    # see normalizer.py's own status_code comment.
    ("zeek_http_data_row", re.compile(
        r"^(?P<timestamp>\d{9,10}\.\d+)\t(?P<uid>[^\t]+)\t(?P<orig_h>[^\t]+)\t(?P<orig_p>\d+)\t"
        r"(?P<resp_h>[^\t]+)\t(?P<resp_p>\d+)\t(?P<trans_depth>[^\t]+)\t(?P<method>[^\t]+)\t"
        r"(?P<host>[^\t]+)\t(?P<uri>[^\t]+)\t(?P<referrer>[^\t]+)\t(?P<user_agent>[^\t]+)\t"
        r"(?P<request_body_len>[^\t]+)\t(?P<response_body_len>[^\t]+)\t(?P<status_code>\d+|-)\t"
        r"(?P<status_msg>[^\t]+)\t(?P<info_code>[^\t]+)\t(?P<info_msg>[^\t]+)\t(?P<filename>[^\t]+)\t"
        r"(?P<tags>[^\t]+)\t(?P<username>[^\t]+)\t(?P<password>[^\t]+)\t(?P<proxied>[^\t]+)\t"
        r"(?P<orig_fuids>[^\t]+)\t(?P<orig_mime_types>[^\t]+)\t(?P<resp_fuids>[^\t]+)\t"
        r"(?P<resp_mime_types>[^\t]+)$")),

    # files.log -- 23 tab-separated fields, no orig_p/resp_p (this is a
    # file-extraction record, not a per-connection one). Real line:
    #   1338422967.355200	FmrItE3tE6uWAdmZV	188.121.46.128	192.168.88.10	CrQHma1CbrFKWHqpdd	HTTP	0	SHA1,MD5	text/html	-	0.000026	-	F	4910	-	0	0	F	-	884191fbc72240fed11860b7d617824e	faa7c496d19abe7fdb0e46deeac899353a6d29f8	-	-
    ("zeek_files_data_row", re.compile(
        r"^(?P<timestamp>\d{9,10}\.\d+)\t(?P<fuid>[^\t]+)\t(?P<tx_hosts>[^\t]+)\t"
        r"(?P<rx_hosts>[^\t]+)\t(?P<conn_uids>[^\t]+)\t(?P<source>[^\t]+)\t(?P<depth>[^\t]+)\t"
        r"(?P<analyzers>[^\t]+)\t(?P<mime_type>[^\t]+)\t(?P<filename>[^\t]+)\t(?P<duration>[^\t]+)\t"
        r"(?P<local_orig>[^\t]+)\t(?P<is_orig>[^\t]+)\t(?P<seen_bytes>[^\t]+)\t(?P<total_bytes>[^\t]+)\t"
        r"(?P<missing_bytes>[^\t]+)\t(?P<overflow_bytes>[^\t]+)\t(?P<timedout>[^\t]+)\t"
        r"(?P<parent_fuid>[^\t]+)\t(?P<md5>[^\t]+)\t(?P<sha1>[^\t]+)\t(?P<sha256>[^\t]+)\t"
        r"(?P<extracted>[^\t]+)$")),

    # notice.log -- 26 tab-separated fields. Real line:
    #   1338423006.549918	C2cBNO2DuqzRxvfac6	192.168.88.10	1068	195.210.47.109	80	FEdFLYNt00bHPa9sb	application/x-dosexec	http://navozmi.ipq.co/f/1100.exe?ts=405b7ca&affid=5630	tcp	TeamCymruMalwareHashRegistry::Match	Malware Hash Registry Detection rate: 33%  Last seen: 2012-06-01 16:00:56	https://www.virustotal.com/en/search/?query=85bc2cc86e7c49ef4b35dbc7e118715cb82cde2f	192.168.88.10	195.210.47.109	80	-	bro	Notice::ACTION_LOG	3600.000000	F	-	-	-	-	-
    # orig_p/resp_p kept as `[^\t]+` (not `\d+`) -- unlike conn/dns/http,
    # Zeek notices can be host-level rather than connection-scoped, so a
    # real "-" here is plausible even though not directly evidenced yet
    # (same defensive-not-yet-evidenced posture as zeek_weird_data_row
    # below, where a real "-" for these exact fields IS evidenced).
    ("zeek_notice_data_row", re.compile(
        r"^(?P<timestamp>\d{9,10}\.\d+)\t(?P<uid>[^\t]+)\t(?P<orig_h>[^\t]+)\t(?P<orig_p>[^\t]+)\t"
        r"(?P<resp_h>[^\t]+)\t(?P<resp_p>[^\t]+)\t(?P<fuid>[^\t]+)\t(?P<file_mime_type>[^\t]+)\t"
        r"(?P<file_desc>[^\t]+)\t(?P<proto>[^\t]+)\t(?P<note>[^\t]+)\t(?P<msg>[^\t]+)\t(?P<sub>[^\t]+)\t"
        r"(?P<src>[^\t]+)\t(?P<dst>[^\t]+)\t(?P<p>[^\t]+)\t(?P<n>[^\t]+)\t(?P<peer_descr>[^\t]+)\t"
        r"(?P<actions>[^\t]+)\t(?P<suppress_for>[^\t]+)\t(?P<dropped>[^\t]+)\t"
        r"(?P<country_code>[^\t]+)\t(?P<region>[^\t]+)\t(?P<city>[^\t]+)\t(?P<latitude>[^\t]+)\t"
        r"(?P<longitude>[^\t]+)$")),

    # weird.log -- 10 tab-separated fields. Real lines (the first shows a
    # protocol-level weird with NO associated connection at all -- every
    # field from uid through resp_p is a real "-", not a gap in this
    # pattern):
    #   1338422969.278841	-	-	-	-	-	unknown_protocol_2	-	F	bro
    #   1338422999.902100	CIurJU2LW3Zb0eriM6	192.168.88.10	1047	66.85.130.234	53	DNS_Conn_count_too_large	-	F	bro
    # uid/orig_h/orig_p/resp_h/resp_p all kept as `[^\t]+` (not `\d+` for
    # the port fields) specifically because that real "-" case is
    # directly evidenced above, unlike every other Zeek format in this
    # file where ports are always real numbers.
    #
    # `notice` (US-68, 2026-08-30) is deliberately anchored to `[TF]`
    # rather than the looser `[^\t]+` every other field here uses --
    # found via a real collision, not guessed: dhcp.log (added below,
    # same US) also has exactly 10 real tab-separated fields, so a fully
    # generic 10-field pattern would non-deterministically match either
    # format depending on LOG_FORMATS list order. Zeek's own `bool` type
    # (this field's real `#types` entry) is always the literal single
    # character `T` or `F` -- dhcp.log's own 9th field (`lease_time`) is
    # a float like `4.294967e+09`, which can never satisfy `[TF]` --
    # so this one anchor safely disambiguates both directions at once
    # (see zeek_dhcp_data_row's own `mac` anchor below for the other
    # half of the same fix).
    ("zeek_weird_data_row", re.compile(
        r"^(?P<timestamp>\d{9,10}\.\d+)\t(?P<uid>[^\t]+)\t(?P<orig_h>[^\t]+)\t(?P<orig_p>[^\t]+)\t"
        r"(?P<resp_h>[^\t]+)\t(?P<resp_p>[^\t]+)\t(?P<name>[^\t]+)\t(?P<addl>[^\t]+)\t"
        r"(?P<notice>[TF])\t(?P<peer>[^\t]+)$")),
])

# US-68 (2026-08-30): three more real Zeek/Bro log types found while
# checking whether the US-63/US-27 Zeek work generalizes. Per Gal:
# "Please open another US to check the parsing of several logs format
# all severities are parsed as unknown, need to check if we can parse
# them more precisely" -- alongside a Log Explorer screenshot (v4.9.101)
# showing UNKNOWN-severity, visibly-garbled rows from weird.log/
# packet_filter.log/notice.log, then a real, complete small Zeek/Bro
# capture bundle (conn.log/dhcp.log/dns.log/dns.log.gz/files.log/
# http.log/loaded_scripts.log/packet_filter.log/ssl.log/weird.log) as
# "example for logs that parsed as unknown."
#
# Running that real bundle through the actual `ingest_file()` pipeline
# BEFORE this fix (not guessed) found three distinct things, not one:
#
# 1. dhcp.log's real data rows were a genuine, real BUG, not just an
#    unsupported format: dhcp.log has exactly 10 real tab-separated
#    fields, the same count as weird.log, and neither pattern anchored
#    anything beyond generic `[^\t]+` groups -- so dhcp.log's 2 real
#    rows were silently mis-matching `zeek_weird_data_row` (US-63),
#    misreading dhcp's own `lease_time`/`trans_id` fields as weird.log's
#    `notice`/`peer` fields and producing a wrong, fabricated severity.
#    Fixed at the root by anchoring both formats' one truly-distinct
#    field (weird.log's `notice` bool above; dhcp.log's `mac` field
#    below) so they can never both match the same real line.
# 2. packet_filter.log (5 fields) and ssl.log (19 fields) are genuinely
#    new, previously-unsupported Zeek log types -- exactly the two of
#    the four US-63 explicitly deferred ("app_stats.log,
#    loaded_scripts.log, packet_filter.log, and dhcp.log ... worth a
#    separate scoping pass") that this real bundle actually contains
#    real data for. Added as their own named formats below, same
#    "exact field count, anchored to end-of-line" discipline as every
#    other Zeek format in this file.
# 3. NOT a parsing bug at all, but the real, dominant source of the
#    screenshot's visible clutter: `zeek_modbus_meta_line` (US-27)
#    already correctly matches every Zeek log type's own 9 `#`-prefixed
#    header/footer lines (it checks only the directive keyword, not the
#    `#path` value) -- but those 9 lines-per-file were never tagged as
#    severity-less structural metadata, so they show up as 9 real
#    UNKNOWN-severity rows for every single Zeek source, regardless of
#    format support. This is exactly what the screenshot's rows 7-9/
#    12-13/20-23 actually are (e.g. the real `#fields`/`#types` lines'
#    own tab-separated VALUES, correctly captured and shown verbatim as
#    Message) -- not garbled data, just structural noise with nowhere
#    to hide. Fixed in normalizer.py by tagging these `no_native_severity`,
#    the exact same declutter mechanism US-48 already built for
#    Mac.log's syslog export -- still fully visible via the Tag filter,
#    just no longer cluttering the default "unknown" view for every
#    Zeek source.
#
# `loaded_scripts.log` (the 4th US-63-deferred format) was NOT added
# here -- confirmed from the real uploaded file that it has no
# per-line timestamp or severity concept at all (`#fields name` /
# `#types string` -- just a list of loaded script file paths, one
# Zeek startup dump, not an event log) -- same "not actually a log"
# reasoning as US-25's `abnormal_label.txt`/`anomaly_labels.txt`
# reference-file precedent, not a format gap to fix.
LOG_FORMATS.extend([
    # dhcp.log -- 10 tab-separated fields. Real lines:
    #   1328740458.622614	C8cJvbNHFBg3SEIcl	192.168.106.10	68	192.168.106.1	67	00:20:18:eb:ca:6a	192.168.106.10	4.294967e+09	1213906196
    #   1328740461.302807	C8cJvbNHFBg3SEIcl	192.168.106.10	68	192.168.106.1	67	00:20:18:eb:ca:6a	192.168.106.10	4.294967e+09	1979372197
    # `mac` anchored to a real MAC-address shape (or the real Zeek
    # unset marker `-`) -- see zeek_weird_data_row's own comment above
    # for the collision this resolves. `assigned_ip` deliberately kept
    # as `[^\t]+` (not a strict IP-address anchor) since Zeek can
    # legitimately log a real `-` here too (lease request without a
    # grant), not yet evidenced but not worth over-anchoring against.
    ("zeek_dhcp_data_row", re.compile(
        r"^(?P<timestamp>\d{9,10}\.\d+)\t(?P<uid>[^\t]+)\t(?P<orig_h>[^\t]+)\t(?P<orig_p>\d+)\t"
        r"(?P<resp_h>[^\t]+)\t(?P<resp_p>\d+)\t"
        r"(?P<mac>([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}|-)\t(?P<assigned_ip>[^\t]+)\t"
        r"(?P<lease_time>[^\t]+)\t(?P<trans_id>[^\t]+)$")),

    # packet_filter.log -- 5 tab-separated fields. Real line:
    #   1396537988.197159	bro	ip or not ip	T	T
    # `init`/`success` anchored to `[TF]` (Zeek's real `bool` type,
    # same reasoning as zeek_weird_data_row's `notice` field above) --
    # both are directly evidenced as `T` in this real sample.
    ("zeek_packet_filter_data_row", re.compile(
        r"^(?P<timestamp>\d{9,10}\.\d+)\t(?P<node>[^\t]+)\t(?P<filter>[^\t]+)\t"
        r"(?P<init>[TF])\t(?P<success>[TF])$")),

    # ssl.log -- 19 tab-separated fields. Real lines:
    #   1328740484.827867	CfWjIr2GXsTKDs5DZe	192.168.106.10	1047	64.20.38.90	443	-	-	-	-	-	-	-	-	close_notify	-	-	-	-
    #   1328740484.827867	CfWjIr2GXsTKDs5DZe	192.168.106.10	1047	64.20.38.90	443	-	-	-	-	-	-	-	-	unknown-59807	-	-	-	-
    # `not_valid_before`/`not_valid_after` are Zeek `time` fields (a raw
    # epoch, same as `ts`) when a real certificate is present -- kept as
    # `[^\t]+` since both real sample lines show the real Zeek unset
    # marker `-` for these (no certificate exchanged in either real
    # session captured here).
    ("zeek_ssl_data_row", re.compile(
        r"^(?P<timestamp>\d{9,10}\.\d+)\t(?P<uid>[^\t]+)\t(?P<orig_h>[^\t]+)\t(?P<orig_p>\d+)\t"
        r"(?P<resp_h>[^\t]+)\t(?P<resp_p>\d+)\t(?P<version>[^\t]+)\t(?P<cipher>[^\t]+)\t"
        r"(?P<server_name>[^\t]+)\t(?P<session_id>[^\t]+)\t(?P<subject>[^\t]+)\t"
        r"(?P<issuer_subject>[^\t]+)\t(?P<not_valid_before>[^\t]+)\t(?P<not_valid_after>[^\t]+)\t"
        r"(?P<last_alert>[^\t]+)\t(?P<client_subject>[^\t]+)\t(?P<client_issuer_subject>[^\t]+)\t"
        r"(?P<cert_hash>[^\t]+)\t(?P<validation_status>[^\t]+)$")),
])
#   - Timestamp: same Unix-epoch-with-fraction shape as
#     zeek_conn_data_row/zeek_modbus_data_row (e.g. "1338422967.018647")
#     -- already covered by normalizer.py's existing float-epoch
#     fallback, no changes needed there for parsing.
#   - Message: none of these five formats have a free-text message field
#     usable as-is (notice.log's own `msg` field comes closest -- see
#     normalizer.py, which uses it directly rather than reconstructing
#     from scratch) -- normalizer.py builds a clean, readable message
#     from the real captured fields for each, same "no free-text
#     message field" situation as zeek_conn_data_row/
#     zeek_modbus_data_row above.
#   - Severity: none of these formats have a `level` group (Zeek has no
#     severity concept). Each uses its own real, mechanically-
#     extractable field instead -- see normalizer.py's format-scoped
#     fallbacks for dns.log's `rcode_name`, http.log's `status_code`
#     (same 5xx/4xx/else bucket as web_access_log_ncsa), files.log's
#     `timedout`/`missing_bytes`/`overflow_bytes`, notice.log's
#     `actions`, and weird.log's `notice` boolean.
#   - Honestly disclosed: only one real data row was directly observed
#     for dns.log/http.log/files.log/notice.log (rcode_name=NOERROR,
#     status_code=200, timedout=F, actions=Notice::ACTION_LOG) and two
#     for weird.log (notice=F both times) -- the rest of each severity
#     mapping below is Zeek's own long-documented field semantics, not
#     yet independently evidenced in Gal's real data, same "real,
#     documented, not-yet-evidenced" precedent as zeek_conn_data_row's
#     RSTR/SHR branches and fortinet_kv_log's EMERGENCY alias.

# US-67 (2026-08-30): Apache HTTP Server's own error_log format, per Gal:
# "please add US to add support in apache logs parsing of severities" --
# uploaded alongside a Log Explorer screenshot showing severity UNKNOWN
# rows sourced from `Apache.log`, and the real, complete file itself
# (Apache.log, 56,481 lines -- the public LogHub Apache dataset, a real
# Apache/2.0.49 (Fedora) error_log capture).
#
# Real evidence: this is NOT the same thing `web_access_log_ncsa`
# (US-33) already supports -- that format covers Apache's ACCESS log
# (one line per HTTP request, NCSA Common/Combined shape). This is
# Apache's separate ERROR log, an entirely different envelope:
#   [Thu Jun 09 06:07:04 2005] [notice] LDAP: Built with OpenLDAP LDAP SDK
#   [Thu Jun 09 06:07:05 2005] [error] env.createBean2(): Factory error creating channel.jni:jni ( channel.jni, jni)
#   [Mon Feb 27 05:41:01 2006] [error] [client 212.34.140.103] File does not exist: /var/www/html/blog
# `[client <ip>]` is present on request-triggered errors, absent on
# server-lifecycle ones (LDAP/mod_jk/worker startup notices) -- both
# real shapes are in the uploaded file, so it's captured as optional.
#
# Worth noting for anyone reading this file top-to-bottom: a
# `parse_apache_error_log()`/`APACHE_ERROR_RE` pair already exists
# further down (this file's "Apache error_log" section, near
# `parse_apache_access_log`/`APACHE_ACCESS_RE`) -- but neither was ever
# wired into `LOG_FORMATS`/`_match_format()`, so the real ingestion
# pipeline never actually used them. That's very likely *why* this gap
# went unnoticed until now: the parsing logic looked like it already
# existed. Left both of those standalone functions untouched (same
# "don't touch what isn't being fixed" discipline this codebase already
# follows for its other never-wired-in utility functions -- `parse_json`,
# `scan_directory`, `classify_file_domain`, etc.) -- this new
# `LOG_FORMATS` entry is what actually makes Apache error_log lines
# parse correctly; the dead functions are cosmetically similar but
# functionally irrelevant.
#
# Severity: the real `level` token (error/warn/notice, all three
# directly evidenced -- 38,081 / 168 / 13,755 real lines respectively)
# already maps correctly through the *existing*, generic
# `_SEVERITY_ALIASES` table with zero new code needed -- NOTICE -> INFO,
# WARN -> WARN, ERROR -> ERROR. Apache's fuller documented level
# vocabulary (debug/info/crit/alert/emerg, controllable per-module via
# `LogLevel`) also already maps correctly through that same table
# (DEBUG/INFO already present; CRIT/ALERT/EMERG all alias to FATAL) --
# a real, documented Apache value, not yet evidenced in this one real
# file, same "documented but not-yet-evidenced" precedent as this
# codebase's Cisco severity-digit and FortiOS "emergency" handling.
#
# Timestamp: `Thu Jun 09 06:07:04 2005` needed one new
# `_TIMESTAMP_FORMATS` entry in normalizer.py (`"%a %b %d %H:%M:%S %Y"`)
# -- close to, but distinct from, the existing `unix_date_message` shape
# (which requires an extra timezone-name token between the time and the
# year that Apache's own error_log timestamp never carries).
#
# Message: `[client <ip>]`, when present, is folded back into the
# displayed message in normalizer.py (see the `apache_error_log`
# format-scoped block in `normalize()`) rather than silently dropped --
# same "don't lose real captured information from the visible message"
# precedent as `snort_fast_alert`'s endpoint-splitting fix.
#
# Verified against the complete real uploaded file: 52,004 of 56,481
# real non-blank lines (92.1%) match this one pattern. The remaining
# 7.9% (4,478 lines) are a real, disclosed, deliberately NOT-force-
# matched gap, same "don't guess" precedent as `web_access_log_ncsa`'s
# "-" 408 edge case and `squid_native_access_log`'s 2 corrupted lines:
# bare standalone lines reading literally `script not found or unable
# to stat` with NO bracket/timestamp/level prefix at all -- genuine
# truncation/corruption already present in this real capture (confirmed
# directly: every one of these bare lines sits among otherwise
# well-formed `[error] [client ...] script not found or unable to stat:
# <path>` lines elsewhere in the same file, so the fuller, well-formed
# version of this exact message IS supported -- these specific
# occurrences are just missing their own prefix in the source data).
# These lines still safely become their own standalone `unrecognized`
# record each (nothing crashes, nothing is dropped), left honestly
# UNKNOWN rather than force-matched.
LOG_FORMATS.extend([
    ("apache_error_log", re.compile(
        r"^\[(?P<timestamp>\w{3}\s+\w{3}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2}\s+\d{4})\]\s+"
        r"\[(?P<level>[^\]]+)\](?:\s+\[client\s+(?P<client>[^\]]+)\])?\s+(?P<message>.*)$")),
])

# hdfs_block_anomaly_label -- US-69 follow-up (2026-08-31). Gal reported
# `anomaly_label.csv`/`Event_occurrence_matrix.csv` showing UNKNOWN/N/A
# severity (investigated first, confirmed NOT a bug -- see
# `claude/backlog-user-stories-v1.md`'s 2026-08-31 entry: both are
# non-log reference files from the public HDFS_v1 dataset, correctly
# tagged `reference_file` by US-25's existing mechanism), then asked
# directly: "we need to find a way to add severity value thats isn't
# unknown or n/a." Per Gal's explicit choice (derive it from the file's
# own real data, not a manual override), re-examined `anomaly_label.csv`
# with fresh eyes: its real content is a genuine 2-column enum, not free
# text -- `BlockId,Label`, where `Label` is one of exactly two real,
# closed values. Confirmed against the COMPLETE real uploaded file
# (575,062 data lines): every single line matches
# `^blk_-?\d+,(Normal|Anomaly)$` (0 malformed lines), only "Normal" and
# "Anomaly" ever appear in the Label column -- a real, mechanically-
# extractable enum, same "safely inferable from the format alone"
# reasoning as pfsense_filterlog's `action` field / pfsense_dhcpd's
# message-type token / zeek_modbus_data_row's `exception` field, not a
# violation of this project's "don't guess severity from free-text
# content" convention.
#
# Severity, per Gal's explicit choice: "Anomaly" (a block LogHub's own
# HDFS_v1 ground truth confirms had a genuine production issue) -> WARN;
# "Normal" -> INFO. See normalizer.py's format-scoped fallback for the
# mapping itself.
#
# No timestamp exists anywhere in this file (confirmed against the
# complete real file, not just the header) -- same honest "don't
# fabricate a date" reasoning already established for pfSense/Cisco IOS's
# year-less BSD-syslog timestamps: falls through to normalizer.py's
# existing "timestamp didn't parse -> use ingestion time" path, tagged
# `timestamp_fallback`, rather than inventing one.
#
# This intentionally does NOT cover `Event_occurrence_matrix.csv` --
# real evidence for its actual column shape hasn't been provided yet
# (this codebase only knows its real row count/byte size from Gal's own
# `logscan.log`, not its columns), so nothing is guessed here. It also
# does NOT go through `csv_bundle_ingest.py` (US-38) -- that module's
# bundle detector requires a `vendor`/`message`-shaped 2-column header,
# and `BlockId,Label` doesn't match it, so this file was already falling
# through to ordinary per-line ingestion before this fix, same as it
# does now. Only the CSV header row (`BlockId,Label` itself, 1 line out
# of 575,062) still doesn't match this pattern and remains its own
# standalone `unrecognized` record -- harmless, and no longer enough on
# its own to trigger the whole-file `reference_file` retag, since every
# other line in the file now matches a real, named format.
LOG_FORMATS.extend([
    ("hdfs_block_anomaly_label", re.compile(
        r"^(?P<block_id>blk_-?\d+),(?P<label>Normal|Anomaly)\s*$")),
])

# zeek_loaded_scripts_data_row -- 2026-08-31, per Gal: "Please add US to
# add support in loaded_scripts.log files" -- Log Explorer screenshot
# showing real loaded_scripts.log rows (script paths under
# /usr/local/Cellar/bro/2.2/share/bro/...) all stuck at UNKNOWN severity.
#
# Real evidence: Gal's own real loaded_scripts.log (a real Bro 2.2
# loaded_scripts capture, 259 total lines). This is a Zeek/Bro
# self-describing TSV log, same header/footer framework as
# modbus.log/conn.log/etc. (US-27/US-49/US-63/US-68) -- 8 real
# "#"-prefixed meta lines already correctly match zeek_modbus_meta_line
# regardless of the specific `#path` value (confirmed directly: `#path
# loaded_scripts`, `#fields name`, `#types string` all match it exactly
# like every other Zeek log type's header) -- header/footer were never
# the gap. Confirmed against the COMPLETE real file (250 real data
# rows, 0 exceptions):
#   - every single data row ends in `.bro` (0 non-`.bro` lines)
#   - every data row starts with either `/` directly, or 2/4/6/8/10
#     literal leading space characters (confirmed via cat -A: real
#     spaces, not tabs) then `/` -- Zeek's own indentation convention
#     for showing this script's position in the `@load` dependency
#     chain (e.g. a plugin `.bro` loaded by `__load__.bro` loaded by
#     `init-bare.bro` sits 2 levels deep)
#   - 0 tabs, 0 blank lines anywhere in the 250 data rows
# Real sample rows (verbatim, from Gal's screenshot and the uploaded
# file alike):
#   /usr/local/Cellar/bro/2.2/share/bro/site/local.bro
#   /usr/local/Cellar/bro/2.2/share/bro/base/init-default.bro
#   /usr/local/Cellar/bro/2.2/share/bro/base/init-bare.bro
#     /usr/local/Cellar/bro/2.2/share/bro/base/bif/plugins/Bro_ARP.events.bif.bro
#
# Root cause of the UNKNOWN-severity symptom: `loaded_scripts.log` has
# only ONE real column (`#fields name`, `#types string`) -- a bare
# indented file path, no tab-separated columns at all -- so none of the
# existing tab-delimited Zeek data-row patterns (zeek_modbus_data_row/
# zeek_conn_data_row/etc., all of which require literal `\t` characters)
# could ever match it; every real data row was falling straight through
# to format="unrecognized"/severity=UNKNOWN (confirmed directly against
# the real pipeline before this fix).
#
# Scoped specifically to an (optionally indented) absolute path ending
# in `.bro` -- not a bare "any indented line" catch-all -- so this can
# never accidentally swallow an unrelated indented line in some other
# log file. Only `.bro` is evidenced here (this is a real Bro 2.2
# capture, predating the Bro->Zeek rename); newer Zeek versions'
# `.zeek`-suffixed scripts are NOT covered -- same "don't guess past
# what's evidenced" precedent as apache_error_log's not-yet-evidenced
# debug/crit/alert/emerg levels -- flag to extend if/when Gal has a
# real newer-Zeek sample.
LOG_FORMATS.extend([
    ("zeek_loaded_scripts_data_row", re.compile(
        r"^(?P<indent> *)(?P<script_path>/\S+\.bro)\s*$")),
])
#   - Message: no free-text message field (just the one bare path
#     column) -- same "no message field" situation as every other Zeek
#     data-row format above -- normalizer.py builds a clean "Loaded
#     script: <path>" message (optionally noting the real `@load` depth
#     from the captured indentation) rather than showing the raw line
#     with its literal leading spaces.
#   - Severity: Zeek has no severity concept for this log type at all
#     (no `level` group, and unlike zeek_modbus_data_row's `exception`
#     field or hdfs_block_anomaly_label's `label` field, there is no
#     other real field to derive one from either -- a script's mere
#     presence in this file IS the entire signal, and it only ever
#     means "successfully loaded"). Same "unconditionally, safely
#     inferable from the format alone -- not itself an error condition"
#     reasoning as yarn_system_time_sync_note's own unconditional INFO
#     fallback in normalizer.py: every real row here becomes INFO,
#     never derived from message content.

# US-74 (2026-09-01), per Gal: "Please open new US to add support for
# logs format parsing of severities of app_stats.log and http.log" --
# a Log Explorer screenshot showing UNKNOWN/N-A/trace/error severity
# rows all sourced from app_stats.log/http.log. http.log turned out to
# already be fully supported (zeek_http_data_row, US-63) -- confirmed
# against two independent real samples with real, varied status codes
# (200/301/404/500/302), both matching exactly. app_stats.log had no
# parser at all.
#
# Real evidence: Gal's own real app_stats.log/app_stats1.log (identical
# content) -- a genuine Zeek/Bro 2.2 `misc/app-stats` script capture:
#   #separator \x09
#   #set_separator	,
#   #empty_field	(empty)
#   #unset_field	-
#   #path	app_stats
#   #open	2014-04-03-09-49-33
#   #fields	ts	ts_delta	app	uniq_hosts	hits	bytes
#   #types	time	interval	string	count	count	count
#   1329589719.828719	900.000000	google	1	1	11330
#   #close	2014-04-03-09-49-33
# Standard Zeek header/footer -- already matched by the existing
# generic `zeek_modbus_meta_line` pattern regardless of `#path` value,
# same as every other Zeek log type here -- only the one real data row
# needed a new pattern. Independently cross-confirmed via Gal's real
# loaded_scripts.log from the same capture, which lists
# `policy/misc/app-stats/main.bro` plus exactly six real plugin
# scripts (facebook.bro/gmail.bro/google.bro/netflix.bro/pandora.bro/
# youtube.bro) -- Zeek's own app-stats script only ever populates the
# `app` column from a small closed set of per-service plugins exactly
# like these, so the one real evidenced value ("google") is consistent
# with, not a coincidence against, the rest of this real capture.
LOG_FORMATS.extend([
    ("zeek_app_stats_data_row", re.compile(
        r"^(?P<timestamp>\d{9,10}\.\d+)\t(?P<ts_delta>[\d.]+)\t(?P<app>[^\t]+)\t"
        r"(?P<uniq_hosts>\d+)\t(?P<hits>\d+)\t(?P<bytes>\d+)$")),
])
#   - Message: no free-text message field -- same "no message field"
#     situation as every other Zeek data-row format above.
#   - Severity: no `level` group, and (same reasoning as
#     zeek_dhcp_data_row/zeek_loaded_scripts_data_row) no success/
#     failure field either -- this script only ever logs a completed,
#     periodic traffic-volume tally once an interval has elapsed, never
#     a "this failed" record -- always INFO, no WARN/ERROR branch.

# US-75 (2026-09-01), per Gal: after the app_stats.log/http.log fix
# above, uploaded two batches of real Zeek `.log.gz` files (smtp,
# signatures, tunnel, ssl, ssh in the first; ssl, ssh, smtp,
# signatures, ftp, dns in the second -- ssl and dns already supported,
# US-68/US-63) with no accompanying text at first; asked directly
# whether to open a separate US for the rest, and Gal confirmed twice:
# "yes please open US for every format that we don't support yet."
#
# Real evidence: all five real files below were decompressed and read
# in full. Unlike every other Zeek format in this file, NONE of these
# five carry the usual `#separator`/`#fields`/`#types`/`#open`/`#close`
# header-and-footer lines at all -- confirmed against each COMPLETE
# real decompressed file, not just a sample: pure tab-separated data
# rows from the first byte to the last (a real, disclosed difference
# from Gal's other Zeek uploads, not a parsing gap -- these five happen
# to come from a capture/export step that stripped the meta lines
# before Gal received them). That means field NAMES can't be read from
# a real `#fields` line the way every other Zeek format here was
# confirmed -- each is instead matched by real, direct field COUNT
# (verified via `awk -F'\t' '{print NF}' | sort -u` against the
# complete real file, one single count each, 0 outliers) plus Zeek's
# own long-documented, versioned column order for that log type
# (2012-2014-era Bro, same generation as app_stats.log/loaded_scripts.log
# above), cross-checked field-by-field against real values in Gal's
# data (status/reply codes, IPs, protocol tokens) that only make sense
# in that documented order -- not a blind guess.
#
#   - smtp.log -- 25 tab-separated fields, 194 real rows, 1 field count
#     throughout. Real line:
#       1331902024.070000	CtoBox4y93gvzs9sZb	192.168.202.79	44926	192.168.229.251	25	1	nmap.scanme.org	-	-	-	-	-	-	-	-	-	-	-	-	221 2.0.0 Exchange.hec.net Service closing transmission channel	192.168.229.251,192.168.202.79	-	(empty)	F
#     Columns: ts, uid, id.orig_h, id.orig_p, id.resp_h, id.resp_p,
#     trans_depth, helo, mailfrom, rcptto, date, from, to, reply_to,
#     msg_id, in_reply_to, subject, x_originating_ip, first_received,
#     second_received, last_reply, path, user_agent, fuids, tls --
#     confirmed by field-by-field content match: field 21 is a real
#     SMTP server reply line ("221 2.0.0 ..."), field 22 is the real
#     comma-joined path IP list, field 24 is the real Zeek empty-SET
#     marker "(empty)" (fuids, a set[string] -- distinct from the
#     unset scalar marker "-" used everywhere else in this same row),
#     field 25 is a real Zeek bool "F" (tls). trans_depth=1, helo, and
#     the real 221/250/252/502/503 reply codes are directly evidenced
#     across the 194 real rows; the rest of the column list is Zeek's
#     own documented smtp.log schema for this era, not independently
#     evidenced beyond that.
#   - ssh.log -- 15 tab-separated fields, 7,143 real rows, 1 field
#     count throughout. Real line:
#       1331901011.840000	CTHcOo3BARDOPDjYue	192.168.202.68	53633	192.168.28.254	22	failure	INBOUND	SSH-2.0-OpenSSH_5.0	SSH-1.99-Cisco-1.25	-	-	-	-	-
#     Columns: ts, uid, id.orig_h, id.orig_p, id.resp_h, id.resp_p,
#     status, direction, client, server, remote_location.country_code,
#     remote_location.region, remote_location.city,
#     remote_location.latitude, remote_location.longitude -- this is
#     the pre-2.3 Bro ssh.log shape (before `resp_size` existed), 5
#     trailing GeoIP columns unpopulated (no GeoIP DB loaded, and every
#     real address here is private 192.168.x.x anyway, consistent with
#     an unresolvable lookup rather than a parsing gap). `status`
#     ("failure"/"undetermined", both real, evidenced) and `direction`
#     ("INBOUND", evidenced) are Zeek's own documented ssh.log enums.
#   - tunnel.log -- 8 tab-separated fields, 280 real rows, 1 field
#     count throughout. Real line:
#       1331903907.840000	CAZ2pG3tEWcozhPPzi	192.168.202.110	60807	192.168.27.25	3544	Tunnel::TEREDO	Tunnel::DISCOVER
#     Columns: ts, uid, id.orig_h, id.orig_p, id.resp_h, id.resp_p,
#     tunnel_type, action -- Zeek's full, short, undisputed tunnel.log
#     schema. `Tunnel::TEREDO` and `Tunnel::DISCOVER`/`Tunnel::CLOSE`
#     (both real, evidenced, always paired by real `uid` across this
#     real file) are Zeek's own documented enums.
#   - signatures.log -- 11 tab-separated fields, 1 real row. Real line:
#       1331903612.500000	192.168.28.100	1138	192.168.202.96	443	Signatures::Sensitive_Signature	windows_reverse_shell	192.168.28.100: ATTACK-RESPONSES Microsoft cmd.exe banner (reverse-shell originator)	Microsoft Windows XP [Version 5.1.2600]\x0d\x0a(C) Copyright 1985-2001 Microsoft Corp.\x0d\x0a\x0d\x0aC:\WINDOWS\system32>	-	-
#     Columns: ts, src_addr, src_port, dst_addr, dst_port, note,
#     sig_id, event_msg, sub_msg, sig_count, host_count -- Zeek's own
#     documented signature-framework log schema; confirmed field-by-
#     field: field 2/4 are real IPs (src_addr/dst_addr, not a `uid` --
#     signatures.log has no `uid` column, unlike every connection-level
#     Zeek log above), field 6 is the real
#     `Signatures::Sensitive_Signature` enum, field 8 is a real,
#     readable event description, field 9 a real sub-message with
#     Zeek's own literal `\x0d\x0a`-escaped-byte convention (not actual
#     embedded newlines -- confirmed this doesn't break row splitting:
#     this is the one and only real row in the file). sig_count/
#     host_count are the real Zeek "-" unset marker here (only
#     populated for `Signatures::Count_Signature`-type threshold
#     matches, not evidenced in this one real row).
#   - ftp.log -- 19 tab-separated fields, 5,796 real rows, 1 field
#     count throughout (including the rows whose real `arg` field
#     contains raw non-ASCII bytes from an actual FTP bounce-scan PORT
#     payload -- confirmed these don't shift the real per-row field
#     count away from 19 anywhere in the complete file). Real line:
#       1331905066.670000	CX2CaPOLTnneF2vB3	192.168.24.100	1053	192.168.202.92	21	ftp	password	RETR	ftp://192.168.202.92/./svchost.exe	application/x-dosexec	6656	226	Transfer complete.	-	-	-	-	FyhsRF3Pe3mNtgF8kh
#     Columns: ts, uid, id.orig_h, id.orig_p, id.resp_h, id.resp_p,
#     user, password, command, arg, mime_type, file_size, reply_code,
#     reply_msg, data_channel.passive, data_channel.orig_h,
#     data_channel.resp_h, data_channel.resp_p, fuid -- Zeek's own
#     documented ftp.log schema; confirmed field-by-field: field 9 is a
#     real FTP command token (RETR/PORT/PASV/DELE/STOR, all evidenced),
#     field 13 a real 3-digit FTP reply code (200/226/227/230/530/550,
#     all evidenced), field 14 the matching real human-readable reply
#     text, field 15 a real Zeek bool (T/F, data_channel.passive).
LOG_FORMATS.extend([
    ("zeek_smtp_data_row", re.compile(
        r"^(?P<timestamp>\d{9,10}\.\d+)\t(?P<uid>[^\t]+)\t(?P<orig_h>[^\t]+)\t(?P<orig_p>\d+)\t"
        r"(?P<resp_h>[^\t]+)\t(?P<resp_p>\d+)\t(?P<trans_depth>\d+)\t(?P<helo>[^\t]*)\t"
        r"(?P<mailfrom>[^\t]*)\t(?P<rcptto>[^\t]*)\t(?P<date>[^\t]*)\t(?P<from_>[^\t]*)\t"
        r"(?P<to>[^\t]*)\t(?P<reply_to>[^\t]*)\t(?P<msg_id>[^\t]*)\t(?P<in_reply_to>[^\t]*)\t"
        r"(?P<subject>[^\t]*)\t(?P<x_originating_ip>[^\t]*)\t(?P<first_received>[^\t]*)\t"
        r"(?P<second_received>[^\t]*)\t(?P<last_reply>[^\t]*)\t(?P<path>[^\t]*)\t"
        r"(?P<user_agent>[^\t]*)\t(?P<fuids>[^\t]*)\t(?P<tls>[TF])$")),

    ("zeek_ssh_data_row", re.compile(
        r"^(?P<timestamp>\d{9,10}\.\d+)\t(?P<uid>[^\t]+)\t(?P<orig_h>[^\t]+)\t(?P<orig_p>\d+)\t"
        r"(?P<resp_h>[^\t]+)\t(?P<resp_p>\d+)\t(?P<status>[^\t]+)\t(?P<direction>[^\t]+)\t"
        r"(?P<client>[^\t]*)\t(?P<server>[^\t]*)\t(?P<geo_country>[^\t]*)\t"
        r"(?P<geo_region>[^\t]*)\t(?P<geo_city>[^\t]*)\t(?P<geo_lat>[^\t]*)\t"
        r"(?P<geo_long>[^\t]*)$")),

    ("zeek_tunnel_data_row", re.compile(
        r"^(?P<timestamp>\d{9,10}\.\d+)\t(?P<uid>[^\t]+)\t(?P<orig_h>[^\t]+)\t(?P<orig_p>\d+)\t"
        r"(?P<resp_h>[^\t]+)\t(?P<resp_p>\d+)\t(?P<tunnel_type>Tunnel::[^\t]+)\t"
        r"(?P<action>Tunnel::[^\t]+)$")),

    ("zeek_signatures_data_row", re.compile(
        r"^(?P<timestamp>\d{9,10}\.\d+)\t(?P<src_addr>[^\t]+)\t(?P<src_port>\d+)\t"
        r"(?P<dst_addr>[^\t]+)\t(?P<dst_port>\d+)\t(?P<note>[^\t]+)\t(?P<sig_id>[^\t]+)\t"
        r"(?P<event_msg>[^\t]*)\t(?P<sub_msg>[^\t]*)\t(?P<sig_count>[^\t]*)\t"
        r"(?P<host_count>[^\t]*)$")),

    ("zeek_ftp_data_row", re.compile(
        r"^(?P<timestamp>\d{9,10}\.\d+)\t(?P<uid>[^\t]+)\t(?P<orig_h>[^\t]+)\t(?P<orig_p>\d+)\t"
        r"(?P<resp_h>[^\t]+)\t(?P<resp_p>\d+)\t(?P<user>[^\t]*)\t(?P<password>[^\t]*)\t"
        r"(?P<command>[A-Z]{3,4})\t(?P<arg>[^\t]*)\t(?P<mime_type>[^\t]*)\t(?P<file_size>[^\t]*)\t"
        r"(?P<reply_code>\d{3}|-)\t(?P<reply_msg>[^\t]*)\t(?P<passive>[TF-])\t"
        r"(?P<data_orig_h>[^\t]*)\t(?P<data_resp_h>[^\t]*)\t(?P<data_resp_p>[^\t]*)\t"
        r"(?P<fuid>[^\t]*)$")),
])
#   - Message: none of these five formats have a usable free-text
#     message field on their own -- same "no message field" situation
#     as every other Zeek data-row format above -- normalizer.py builds
#     a clean, readable message from the real captured fields for each.
#   - Severity: none have a `level` group (Zeek has no severity concept
#     here either) -- see normalizer.py's format-scoped fallbacks for
#     smtp.log's `last_reply` reply-code bucket, ssh.log's `status`,
#     tunnel.log's `action`, signatures.log's `note` (every row here is
#     already a matched signature by definition, same "no
#     truly-nothing-happened value" floor as notice.log/
#     snort_fast_alert), and ftp.log's `reply_code` bucket (same
#     2xx/3xx-vs-4xx-vs-5xx shape as http.log/smtp.log above).
#   - Honestly disclosed: field names for all five come from Zeek's own
#     documented, versioned schema (matching the app_stats.log/
#     loaded_scripts.log capture's own era), not a live `#fields`
#     header this specific export happened to omit -- cross-checked
#     field-by-field against real content wherever a column's real
#     values could only make sense in one place (status/reply codes,
#     real command tokens, a real bool, a real enum), not blindly
#     assumed from field count alone.
#
# Two of these five (found via a real collision, not guessed, same
# discipline as US-68's weird.log/dhcp.log fix above): tunnel.log is
# exactly 8 tab-separated fields, the same real count as the existing
# zeek_modbus_data_row (US-27) -- and ftp.log is exactly 19, the same
# real count as the existing zeek_ssl_data_row (US-68). Both of those
# earlier patterns use fully generic `[^\t]+` groups for every field
# after the connection 4-tuple, so a real tunnel.log/ftp.log row also
# satisfies them -- and since `_match_format()` (parser_layer.py) is a
# strict first-match-wins scan over `LOG_FORMATS` in list order, and
# zeek_modbus_data_row/zeek_ssl_data_row were both registered earlier
# in this file (US-27/US-68 predate this one), every real tunnel.log/
# ftp.log row was being silently mis-matched as one of those two
# instead, confirmed directly against Gal's complete real files (0
# rows reaching zeek_tunnel_data_row/zeek_ftp_data_row, 100% intercepted
# by zeek_modbus_data_row/zeek_ssl_data_row respectively) before this
# fix. zeek_tunnel_data_row/zeek_ftp_data_row above are ALREADY
# correctly anchored to real, distinguishing content (tunnel.log's
# `Tunnel::`-prefixed enums; ftp.log's `[A-Z]{3,4}` command verb) --
# but tightening the newer, later-registered pattern alone can never
# fix a first-match-wins collision against an earlier, looser one, so
# this reorders `zeek_tunnel_data_row`/`zeek_ftp_data_row` to the very
# front of `LOG_FORMATS`, deliberately WITHOUT touching
# zeek_modbus_data_row/zeek_ssl_data_row's own already-shipped,
# real-data-tested patterns at all (same "don't touch what isn't being
# fixed" discipline as apache_error_log's dead-function precedent).
# Verified safe in both directions against Gal's complete real files:
# every real tunnel.log/ftp.log row now reaches its own new format
# (0 still intercepted by modbus/ssl), and every real modbus.log/ssl.log
# row still correctly reaches its own original format (0 newly
# intercepted by tunnel/ftp) -- their own real, distinguishing field
# shapes (modbus's `func`/`exception` tokens never start with
# "Tunnel::"; ssl.log's real `command`-position column, `server_name`,
# is always an IP address, a domain, or "-", never a bare 3-4 letter
# uppercase FTP verb) make the two truly disjoint, not just narrowly
# non-colliding on today's sample.
_us75_reordered = {"zeek_tunnel_data_row", "zeek_ftp_data_row"}
_us75_moved = [(n, p) for n, p in LOG_FORMATS if n in _us75_reordered]
_us75_rest = [(n, p) for n, p in LOG_FORMATS if n not in _us75_reordered]
_us75_modbus_idx = next(i for i, (n, _) in enumerate(_us75_rest) if n == "zeek_modbus_data_row")
LOG_FORMATS[:] = _us75_rest[:_us75_modbus_idx] + _us75_moved + _us75_rest[_us75_modbus_idx:]
del _us75_reordered, _us75_moved, _us75_rest, _us75_modbus_idx

# Added 2026-09-03 (US-82, per Gal: real honeypot.json upload -- 447MB,
# 994,692 lines, a MongoDB extended-JSON NDJSON export from an
# hpfeeds-based honeypot network -- plus a screenshot showing every row
# landing as UNKNOWN severity with the raw JSON dumped into Message; then
# directly: "Please add US to add support in parsing of honeypot logs
# lines"). See honeypot_ingest.py's own module docstring for the full
# real-evidence writeup (per-channel field breakdown, presence/
# nullability, why this needed a NEW ingestion module rather than just new
# LOG_FORMATS patterns).
#
# These 6 patterns do NOT match honeypot.json's own raw physical lines
# (those are JSON objects, `{"_id": ...`) -- they match the fixed,
# deterministic single-line-per-record text honeypot_ingest.py itself
# synthesizes from each record's real JSON content (one real `channel`
# value's worth of records at a time, run through this same LOG_FORMATS/
# ParserLayer/Normalizer pipeline exactly like every other Source). Every
# field captured here is copied verbatim from the real JSON payload (never
# fabricated); nothing in this module's design guesses at content that
# wasn't actually present in Gal's real file.
#
# Severity/Message: no `level` group in any of the 6 (none of these 6
# real channels carries a severity word at all -- same situation as this
# codebase's other structured/JSON-derived formats) -- see normalizer.py's
# own per-format severity blocks (search for "US-82") for each channel's
# real, mechanically-extractable severity signal and the reasoning behind
# it, and normalizer.py's own per-format message-building blocks for how
# each format's Message column is assembled from these captured fields.
LOG_FORMATS.extend([
    ("honeypot_glastopf_event", re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d+[+-]\d{4})\s+"
        r"channel=glastopf\.events\s+"
        r"pattern=(?P<pattern>\S+)\s+"
        r"src=(?P<source_ip>\S+)\s+"
        r"src_port=(?P<source_port>\S+)\s+"
        r"request_url=\"(?P<request_url>[^\"]*)\"\s+"
        r"request_line=\"(?P<request_line>[^\"]*)\"$")),

    ("honeypot_amun_event", re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d+[+-]\d{4})\s+"
        r"channel=amun\.events\s+"
        r"conn_type=(?P<conn_type>\S+)\s+"
        r"attacker=(?P<attacker_ip>\S+):(?P<attacker_port>\S+)\s+"
        r"victim=(?P<victim_ip>\S+):(?P<victim_port>\S+)\s+"
        r"vuln=\"(?P<vuln_name>[^\"]*)\"\s+"
        r"shellcode=\"(?P<shellcode_name>[^\"]*)\"\s+"
        r"download=\"(?P<download_method>[^\"]*)\"$")),

    ("honeypot_snort_alert", re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d+[+-]\d{4})\s+"
        r"channel=snort\.alerts\s+"
        r"priority=(?P<priority>\S+)\s+"
        r"proto=(?P<proto>\S+)\s+"
        r"src=(?P<source_ip>\S+):(?P<source_port>\S+)\s+"
        r"dst=(?P<destination_ip>\S+):(?P<destination_port>\S+)\s+"
        r"classification=\"(?P<classification>[^\"]*)\"\s+"
        r"signature=\"(?P<signature>[^\"]*)\"\s+"
        r"sid=(?P<sid>\S+)$")),

    ("honeypot_dionaea_connection", re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d+[+-]\d{4})\s+"
        r"channel=dionaea\.connections\s+"
        r"conn_type=(?P<conn_type>\S+)\s+"
        r"protocol=(?P<protocol>\S+)\s+"
        r"transport=(?P<transport>\S+)\s+"
        r"local=(?P<local_host>\S+):(?P<local_port>\S+)\s+"
        r"remote=(?P<remote_host>\S+):(?P<remote_port>\S+)\s+"
        r"remote_hostname=\"(?P<remote_hostname>[^\"]*)\"$")),

    ("honeypot_dionaea_capture", re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d+[+-]\d{4})\s+"
        r"channel=dionaea\.capture\s+"
        r"src=(?P<source_addr>\S+):(?P<source_port>\S+)\s+"
        r"dst=(?P<dest_addr>\S+):(?P<dest_port>\S+)\s+"
        r"md5=(?P<md5>\S+)\s+"
        r"sha512=(?P<sha512>\S+)\s+"
        r"url=\"(?P<url>[^\"]*)\"$")),

    ("honeypot_mwbinary_capture", re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d+[+-]\d{4})\s+"
        r"channel=mwbinary\.dionaea\.sensorunique\s+"
        r"bytes=(?P<byte_count>\d+)\s+"
        r"preview=(?P<preview>\S+)$")),
])

# authentication_log_csv_row -- US-85 (2026-09-04). Gal uploaded
# `Authentication_Logs_logs.csv` alongside 9 other CSV files and 2 real
# Log Explorer screenshots of v4.9.133 showing every one of its rows
# landing with Severity: N/A, then directly: "Please open US to add
# support for parsing authentication logs."
#
# Real evidence, confirmed against the COMPLETE real uploaded file (50
# data rows, 1 header row -- not a sample): every single data row matches
#   ^<timestamp>,<username>,(Password|SSH Key|Two-Factor),(Success|Failure)$
# with 0 exceptions (only the literal header line, `Timestamp,Username,
# AuthenticationMethod,Status`, fails to match -- expected, it's the
# header, not a data row). `AuthenticationMethod` is a real, closed
# 3-value enum (Password/SSH Key/Two-Factor -- no 4th value anywhere in
# the file); `Status` is a real, closed 2-value enum (Success/Failure --
# no 3rd value anywhere). `Username` is a plain `UserN` token (User1
# through User10 observed, 10 distinct values), never containing a comma,
# so `[^,]+` safely captures it without needing quoted-CSV handling.
# Timestamp is plain `YYYY-MM-DD HH:MM:SS` (e.g. `2023-11-24 17:49:23`),
# already one of the formats `_parse_timestamp()`/`_TIMESTAMP_FORMATS`
# parses -- no new timestamp format needed.
#
# Same "structured CSV row, not a `Vendor,<message>` bundle" shape as
# US-69's `hdfs_block_anomaly_label` (`BlockId,Label`) above: this file's
# header has 4 columns, not the 2-column `vendor`/`message` shape
# `csv_bundle_ingest.py`'s `_bundle_rows()` requires, so it already falls
# straight through to ordinary per-line ingestion (confirmed: no changes
# needed to `csv_bundle_ingest.py` or `ingest_pipeline.py`'s dispatch
# order for this fix) -- this regex is what gives that per-line path a
# real pattern to match instead of leaving every row as `unrecognized`.
# The literal CSV header row (1 line out of 51) still doesn't match and
# remains its own standalone `unrecognized` record, same as
# `hdfs_block_anomaly_label`'s own header-row handling.
#
# No free-text message field exists in this format at all -- see
# normalizer.py's format-scoped fallback (search for "US-85") for how the
# Message column is rebuilt from these captured fields, and for the real
# Success/Failure -> severity mapping and its reasoning.
LOG_FORMATS.extend([
    ("authentication_log_csv_row", re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),"
        r"(?P<username>[^,]+),"
        r"(?P<auth_method>Password|SSH Key|Two-Factor),"
        r"(?P<status>Success|Failure)\s*$")),
])

# bgl_ras_log_row -- US-86 (2026-09-04). Gal uploaded `bgl2_100k.txt`
# (alongside 3 other files -- see below) and a Log Explorer screenshot of
# v4.9.133 showing every one of its rows landing at Severity: UNKNOWN,
# then directly: "Please open new US to add support in parsing of bgl
# log files."
#
# `bgl2_100k.txt` is a real 100,000-line excerpt from the public BGL
# (IBM BlueGene/L supercomputer RAS log) dataset, same LogHub family as
# this project's already-supported HDFS/Hadoop-YARN formats. Confirmed
# against the COMPLETE real file (100,000 lines, not a sample): every
# single line matches, 0 exceptions --
#   <label> <epoch_ts> <date> <node> <full_ts> <node_repeat> <type> <component> <level> <content>
# e.g. (a normal line, "-" label):
#   - 1117838570 2005.06.03 R02-M1-N0-C:J12-U11 2005-06-03-15.42.50.363779 R02-M1-N0-C:J12-U11 RAS KERNEL INFO instruction cache parity error corrected
# and (a real alert line, non-"-" label):
#   R_DDR_EXC 1117840321 2005.06.03 R16-M1-N2-C:J17-U01 2005-06-03-16.12.01.215908 R16-M1-N2-C:J17-U01 RAS KERNEL INFO ddr: excessive soft failures, consider replacing the card
#
# `label` is "-" for the ordinary case (97,387 of 100,000 real lines) or
# one of 5 real alert codes for the rest (2,613 lines: APPREAD 2,040 /
# KERNDTLB 477 / KERNRTSP 91 / R_DDR_EXC 4 / KERNMC 1) -- captured
# generically (`\S+`), not enumerated, since the full public BGL dataset
# is documented to have more alert codes than this 100k-line excerpt
# happens to contain and this format should recognize any of them, not
# just the 5 observed here.
#
# `level` -- the field this format actually needed severity support for
# -- is a real, pre-existing severity WORD (not an enum needing a
# mapping decision the way US-69's/US-85's closed enums did): confirmed
# against the complete real file, only "INFO" (93,738 lines) and "FATAL"
# (6,262 lines) appear, both already handled by normalizer.py's existing
# `_SEVERITY_ALIASES` table with zero new mapping code needed. Captured
# generically as `[A-Z]+` (not just `INFO|FATAL`) since the public BGL
# dataset's documented Level values also include WARNING/ERROR/SEVERE/
# FAILURE -- all already in `_SEVERITY_ALIASES` too -- so a larger real
# BGL export than this 100k-line excerpt is handled correctly without
# needing a second fix later; an unrecognized level word would fall
# through to the existing, honest UNKNOWN default, never guessed at.
#
# Timestamp: `<epoch_ts>` (e.g. `1117838570`) is a plain bare Unix epoch
# in seconds -- already one of `_parse_timestamp()`'s existing fast-path
# shapes (same one `hpc_cluster_numbered_event` already uses), so it's
# used directly as the `timestamp` group rather than the line's OTHER,
# more precise but non-standard timestamp representation
# (`2005-06-03-15.42.50.363779`, dash/dot-separated with microseconds) --
# no new `_TIMESTAMP_FORMATS` entry needed, and the epoch value alone is
# real, complete, second-precision UTC data, not an approximation.
#
# See normalizer.py's own comment (search for "US-86") for how the
# Message column recombines the real `label` field back in for the 2,613
# real alert lines (so the alert code stays visible/searchable, same
# "don't lose real captured information from the visible message"
# precedent as apache_error_log's `[client <ip>]` recombination), while
# the 97,387 ordinary "-"-label lines just show their own real `content`
# text unchanged.
#
# `bgl2_100k.txt` was uploaded alongside 3 other files
# (`robust_log_valid.csv`, `robust_log_train.csv`, `hdfs_train.txt`) --
# all 3 are ML anomaly-detection training data (comma/space-separated
# numeric event-ID sequences plus a binary label column), not real event
# logs, and Gal's own request was scoped to BGL specifically ("add
# support in parsing of bgl log files") -- deliberately out of scope
# here, same "stay scoped to what's explicitly asked" discipline as
# US-78's Zeus DGA domain list / US-69's HDFS anomaly_label.csv.
LOG_FORMATS.extend([
    ("bgl_ras_log_row", re.compile(
        r"^(?P<label>\S+) "
        r"(?P<timestamp>\d{9,10}) "
        r"(?P<date>\d{4}\.\d{2}\.\d{2}) "
        r"(?P<node>\S+) "
        r"(?P<full_timestamp>\d{4}-\d{2}-\d{2}-\d{2}\.\d{2}\.\d{2}\.\d+) "
        r"(?P<node_repeat>\S+) "
        r"(?P<type>\S+) "
        r"(?P<component>\S+) "
        r"(?P<level>[A-Z]+) "
        r"(?P<message>.+)$")),
])

# proxifier_process_event / proxifier_status_line -- US-87 (2026-09-04).
# Gal uploaded `Proxifier.tar.gz` (containing the real `Proxifier.log`)
# plus a fresh `logscan.log`, saying "same goes for proxifier logs"
# (i.e. the same "Please open US" treatment just given to BGL/
# authentication logs above).
#
# `Proxifier.log` is a real 21,329-line Proxifier (Windows proxy-client)
# log, same LogHub family as this project's other now-supported formats.
# Confirmed against the COMPLETE real file, 0 exceptions across all
# 21,329 lines, split across exactly two real line shapes:
#
# 1. Per-connection lines (21,320 of 21,329) --
#    `[<MM.DD HH:MM:SS>] <process>[ *<pid>] - <host>:<port>[ (IPv6)] <action>`
#    where `<action>` is one of three real, mutually-exclusive shapes:
#      - `close, <N> bytes sent, <N> bytes received, lifetime <time>` (10,212 lines)
#      - `open through proxy <proxy_host>:<proxy_port> <protocol>` (10,227 lines)
#      - `error : <error text>` (881 lines -- e.g. "Could not connect
#        through proxy ... - Proxy closed the connection unexpectedly.",
#        "... status code 403", "A connection request was canceled
#        before the completion.")
#    `process` can carry an optional ` *<pid>` suffix (e.g. `chrome.exe
#    *64`, confirmed real -- not every process line has one). `(IPv6)`
#    is a real, optional annotation between the endpoint and `error :`
#    (confirmed on 3 real TeamViewer_Service.exe lines), never present
#    on close/open lines in this file.
#
# 2. Standalone status lines (9 of 21,329), no process/endpoint at all --
#      - `Warning : <text>` (2 lines, same real message text at two
#        different timestamps -- "Connections do not originate from the
#        applications. A third party network filter (e.g. antivirus) is
#        detected.")
#      - `Error : <text>` (1 line -- "Cannot send replay. WriteFile
#        failed with error 109")
#      - `(Automatic DNS mode detection) <text>` (6 lines -- DNS-mode
#        toggle notices, e.g. "Local DNS service is unavailable. Name
#        Resolution through proxy is enabled.")
#
# Two formats, not one, mirroring this project's established practice of
# a distinct LOG_FORMATS entry per genuinely different real line shape
# (e.g. Zeek's per-log-type formats, honeypot_ingest.py's per-channel
# formats) rather than forcing a single regex to cover both. Order
# matters here specifically: `proxifier_process_event` is listed FIRST
# because it's the more specific shape (requires the real `process -
# endpoint` structure); `proxifier_status_line` is deliberately scoped to
# only its two known real prefixes (`Warning|Error :` / `(Automatic DNS
# mode detection)`), never a bare catch-all, so it can never
# accidentally swallow an unrelated bracket-timestamp log format that
# doesn't happen to match the more specific pattern first -- same "don't
# force a match" discipline as every other format in this file.
#
# Severity: neither shape has a `level` group feeding the generic path
# directly except `proxifier_status_line`'s own literal "Warning"/"Error"
# words (which already resolve via the existing `_SEVERITY_ALIASES`
# table with zero new mapping code). See normalizer.py's own comment
# (search for "US-87") for `proxifier_process_event`'s severity
# (ERROR when `error_detail` is real, INFO otherwise -- the process
# itself already used the word "error" to describe these lines, so this
# isn't a guess) and for how each format's Message column is
# reconstructed from its own captured detail group(s).
LOG_FORMATS.extend([
    ("proxifier_process_event", re.compile(
        r"^\[(?P<timestamp>\d{2}\.\d{2} \d{2}:\d{2}:\d{2})\] "
        r"(?P<process>\S+)(?: \*(?P<pid>\d+))? - (?P<endpoint>\S+)(?: \(IPv6\))? "
        r"(?:close, (?P<close_detail>.+)"
        r"|open through proxy (?P<proxy_detail>.+)"
        r"|error : (?P<error_detail>.+))$")),

    ("proxifier_status_line", re.compile(
        r"^\[(?P<timestamp>\d{2}\.\d{2} \d{2}:\d{2}:\d{2})\] "
        r"(?:(?P<level>Warning|Error) : (?P<message>.+)"
        r"|(?P<dns_message>\(Automatic DNS mode detection\) .+))$")),
])

# healthapp_step_log_row -- US-88 (2026-09-04). Gal uploaded
# `HealthApp.tar.gz` (containing the real `HealthApp.log`) plus a fresh
# logscan.log, plus 2 Log Explorer screenshots of v4.9.133 showing every
# HealthApp row landing at Severity: UNKNOWN, then directly: "and new US
# for health app logs" (the same "open a US" treatment already given to
# BGL/authentication/Proxifier logs above).
#
# `HealthApp.log` is a real 253,395-line excerpt from the public
# HealthApp (Huawei step-counter Android app) dataset, same LogHub family
# as this project's other now-supported formats. Real shape:
#   <timestamp>|<component>|<pid>|<message>
# e.g.:
#   20171223-22:15:29:606|Step_LSC|30002312|onStandStepChanged 3579
#
# Confirmed against the COMPLETE real file: 253,394 of 253,395 lines
# match (0 exceptions among genuine data -- see below for the 1 real
# exception). `component` is one of 35 real distinct values (Step_LSC,
# Step_SPUtils, Step_ExtSDM, HiH_HiSyncControl, etc. -- captured
# generically, not enumerated, since a larger real export than this
# 253k-line excerpt could have more). `pid` is a plain digit run (always
# "30002312" in this excerpt, captured generically since it's real
# per-process data, not assumed constant). `message` is free text with no
# consistent internal structure across components -- captured as-is.
#
# Timestamp has a real, disclosed data-quality split, confirmed against
# the complete file: 195,480 lines have the well-formed 8-digit-date
# shape (`YYYYMMDD-H:M:S:ms`, H/M/S not always zero-padded -- e.g.
# `20171223-22:15:29:606`); 57,914 lines have a genuinely TRUNCATED
# 6-digit date (e.g. `201811-0:0:0:190` -- confirmed this is real
# upstream data corruption in the public dataset itself, not an artifact
# of this project's parsing: Python's own `datetime.strptime()` will
# happily (mis)parse "201811" as a valid Y/m/d if given the chance, which
# would silently fabricate a specific, wrong date with no real
# evidentiary basis -- so this format's regex deliberately captures the
# well-formed case into `timestamp` and the truncated case into a
# DIFFERENT group, `malformed_timestamp`, that `_parse_timestamp()` never
# sees, so those 57,914 rows honestly fall back to timestamp_fallback
# instead of getting a fabricated date). The 1 real exception (out of
# 253,395) is a single line with 121 leading NUL bytes before its real
# content -- genuine file corruption in the uploaded file itself
# (confirmed by inspecting the raw bytes directly), correctly left
# unrecognized rather than force-matched, same discipline as this
# project's other genuinely-corrupted-row precedents (US-38's CSV bundle
# backslash-comma rows, US-78's Fortinet malformed-quote row).
#
# Severity: no native severity field exists in this format at all -- but
# unlike zeek_loaded_scripts_data_row/macos_syslog_text (genuinely no
# severity signal whatsoever), 7 real, closed, deterministic message
# TEMPLATES (not arbitrary free-text keyword matching) account for every
# real fail/error-flavored line in the complete file (1,704 of 253,395,
# confirmed by normalizing all digit runs and counting distinct
# templates -- 0 other templates contain "error"/"fail" anywhere):
# "sendSyncFailedBroadcast" (792), "saveOneDetailData fail ..." (288),
# "bulkSaveDetailHiHealthData fail errorCode = ..." (212),
# "uploadStaticsToDB failed message=true" (212), "FAILED_SCREEN_OFF block
# report" (185), "FAILED_ERROR_DATA" (10), "compareMidWareCacheAndLocalCache
# onFailed" (5). See normalizer.py's own comment (search for "US-88") for
# how these 7 real templates map to WARN while every other real message
# (99.3% of the file) stays INFO.
LOG_FORMATS.extend([
    ("healthapp_step_log_row", re.compile(
        r"^(?:(?P<timestamp>\d{8}-\d{1,2}:\d{1,2}:\d{1,2}:\d+)"
        r"|(?P<malformed_timestamp>\d{1,7}-\d{1,2}:\d{1,2}:\d{1,2}:\d+))\|"
        r"(?P<component>[^|]*)\|"
        r"(?P<pid>\d+)\|"
        r"(?P<message>.*)$")),
])

# awsctd_api_call_sequence -- US-92 (2026-09-06). Gal uploaded
# `awsctd_test_normal.tar.gz` (90,321 lines) and `awsctd_train.txt` (913
# lines) plus a screenshot of an already-added `awsctd_test_abnormal`
# file showing every row at Severity: UNKNOWN with the raw, unsplit line
# as its message, then directly: "Please open US to add support in
# awsctd logs format with correct severity values."
#
# AWSCTD (public malware-behavior dataset, Windows API/syscall traces
# per sample) shape, confirmed against BOTH complete uploaded files
# (91,234 combined lines, 100% match, 0 exceptions):
#   <origin>/<id1>_<id2>_<id3>,<space-separated integers>
# e.g.:
#   AllMalwarePlusClean2/400_6_7465,101 101 15 17 40 17 23 23 17 13 23 ...
#
# No timestamp, no severity field, no free-text message at all -- just a
# label and a run of API-call ID integers (10 to 1,000 of them per real
# line). `<origin>` (one of exactly 4 values seen: AllMalwarePlusClean(2)/
# MalwarePlusClean(2)) is NOT a per-row clean/malicious flag -- confirmed
# it's just which of the 4 original dataset export files a row came
# from: both uploaded files mix all 4 origin values in similar
# proportions, including the file Gal named "_normal". The middle
# `<id2>` (6, 2, etc.) is a per-class sample-count stratum (only 11
# distinct values across awsctd_train.txt: 010/020/040/060/080/100/200/
# 400/600/800/1000, each with a similar row share) -- also not a
# severity signal. See claude/us-92-awsctd-log-format-notes.md for the
# full investigation. Severity is derived from the SOURCE FILENAME
# instead (see normalizer.py, search "US-92") -- the only signal
# available at all, confirmed with Gal directly via AskUserQuestion
# before implementing (he already names his own exported files
# "_normal"/"_abnormal").
LOG_FORMATS.extend([
    ("awsctd_api_call_sequence", re.compile(
        r"^(?P<label>\w+/\w+(?:_\w+)*),(?P<sequence>\d+(?: \d+)*)$")),
])

# windows_cbs_log_row -- US-93 (2026-09-06). Gal uploaded `Windows_2k.log`
# (public loghub Windows CBS/component-based-servicing dataset, 2,000
# lines) plus screenshots showing every row at Severity: N/A with an
# inferred/fallback timestamp instead of the real one embedded in each
# line, then directly: "Please open US to add support in windows.log
# files."
#
# Confirmed against the complete uploaded file (2,000 lines, 100% match,
# 0 exceptions):
#   <timestamp>, <level>    <component>    <message>
# e.g.:
#   2016-09-28 04:30:30, Info                  CBS    Loaded Servicing
#   Stack v6.1.7601.23505 with Core: C:\Windows\winsxs\...
#
# <timestamp> is always plain `YYYY-MM-DD HH:MM:SS` (no fraction, no
# timezone) -- already one of `_parse_timestamp()`'s registered
# `_TIMESTAMP_FORMATS`, no new timestamp format needed. <level> is
# always the literal word `Info` in this 2,000-line sample (padded with
# variable trailing whitespace to line up in a fixed-width column) --
# but the field is a genuine severity slot, not a fixed enum: the
# regex captures any `\w+` token here rather than hardcoding "Info",
# since the same underlying Windows CBS log source can in principle
# also emit "Error"/"Warning" lines in other captures (a real CBS.log
# from Gal's own machine, already on file in this project from
# 2026-08-09, is the same shape and format vendor). <component> is a
# short all-caps token (CBS 1,973 times, CSI 27 times in this sample;
# not treated as a fixed enum either -- other real CBS logs can contain
# further component values). <message> is free text, sometimes
# containing its own embedded secondary timestamp-looking tokens (e.g.
# CSI's `00000001@2016/9/27:20:30:31.455`) which are NOT the record's
# real timestamp and must not be confused with the leading
# `<timestamp>, ` group. See claude/us-93-windows-cbs-log-format-notes.md
# for the full investigation, including the collision check confirming
# this can't misfire against any other registered format.
LOG_FORMATS.extend([
    ("windows_cbs_log_row", re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}), "
        r"(?P<level>\w+)\s+"
        r"(?P<component>\S+)\s+"
        r"(?P<message>.*)$")),
])

# US-95 through US-98 (2026-09-06). Gal uploaded 5 structured, columnar CSV
# security/network log files (Virtualization, Switch Log, Proxy Server x2
# -- byte-identical duplicates, Operating System, Network Security
# Appliances) and asked "please run a check on the attached log files and
# let me know if we are parsing them correctly." `ingest_file()` on every
# one showed 100% of lines (including the header row itself) landing in
# the generic `unrecognized` bucket, all tagged `reference_file` -- this
# app's existing CSV-bundle support (`csv_bundle_ingest.py`, US-38) only
# ever activates for a specific 2-column "Vendor,Log Message" shape and
# deliberately does not force-match any other CSV shape, so these 5 were
# confirmed as genuinely new gaps, not a bug in that existing support.
# Gal chose "all 5, one at a time" when asked how to proceed.
#
# All 4 new formats below share the same leading `timestamp,` field
# (`%Y-%m-%d %H:%M:%S`, already a registered `_TIMESTAMP_FORMATS` entry --
# no new timestamp format needed for any of them) and no embedded commas
# or quoting anywhere in any of the 4 real files' real values (URLs,
# hostnames, IPs, event names) -- confirmed directly against each
# complete uploaded file, so plain regex field-splitting (this project's
# established approach for every prior simple CSV-shaped format, e.g.
# authentication_log_csv_row/pfsense_filterlog) is sufficient; no need
# for real CSV quote/escape-aware parsing.
#
# Registration ORDER matters here and is deliberate: the two most
# specific shapes (network_connection_csv_row: 7 fields; proxy_server_
# csv_row: 5 fields, one of them a URL) are registered first, then
# network_security_csv_row (4 fields, both middle fields IP-shaped), with
# os_event_csv_row (4 fields, but its middle two fields are genuinely
# unconstrained `[^,]+`/`.*` so it could otherwise swallow ANY other
# 3-or-more-comma-field line with this same timestamp prefix) registered
# LAST of the four. Confirmed directly with a standalone match-order
# check against all 4 complete uploaded files before writing this: with
# os_event_csv_row registered before network_security_csv_row, real
# Network_Security_Appliances_logs.csv rows (`timestamp,ip,ip,ALLOW`)
# were incorrectly swallowed by os_event_csv_row's permissive shape
# instead of correctly matching network_security_csv_row -- reordering to
# most-specific-first fixed it, with 0 cross-contamination in either
# direction across all 4 real files once reordered this way.
LOG_FORMATS.extend([
    # US-95: virtualization_log.csv (117 real data lines) and
    # switch_log_log.csv (81 real data lines) share this EXACT column
    # layout, differing only in the final `Log Type` column's own value
    # ("Virtualization" vs. "Switch Log") -- confirmed against both
    # complete files, 0 exceptions in either. One shared format handles
    # both (and generalizes to any other real "X Log" value sharing this
    # layout) rather than two near-duplicate entries, by capturing
    # `log_type` generically instead of hardcoding either value. No real
    # severity signal exists anywhere in this data (Protocol/Log Type are
    # categories, not an error/warning indicator) -- stays honestly
    # UNKNOWN, not fabricated.
    ("network_connection_csv_row", re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),"
        r"(?P<source_ip>[\d.]+),"
        r"(?P<dest_ip>[\d.]+),"
        r"(?P<source_port>\d+),"
        r"(?P<dest_port>\d+),"
        r"(?P<protocol>[A-Za-z]+),"
        r"(?P<log_type>[^,]+)$")),
    # US-96: Proxy_Server_Logs_logs.csv (50 real data lines match; the
    # file's real final line, `0,POST`, is a genuinely malformed/truncated
    # row -- only 2 of the expected 5 fields -- confirmed real data
    # corruption in the source, not something to force-match; it
    # correctly falls through to `unrecognized` instead, same as this
    # project's established handling of any other genuinely malformed
    # line). Severity is derived from `status_code` using the standard,
    # widely-documented HTTP status-code convention (RFC 7231 semantics,
    # the same one virtually every web server's own access-log tooling
    # uses): 2xx/3xx (success/redirect) -> INFO, 4xx (client error) ->
    # WARN, 5xx (server error) -> ERROR -- see normalizer.py's own
    # severity block for the exact mapping.
    ("proxy_server_csv_row", re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),"
        r"(?P<user_ip>[\d.]+),"
        r"(?P<url>[^,]+),"
        r"(?P<status_code>\d{3}),"
        r"(?P<method>[A-Z]+)$")),
    # US-98: Network_Security_Appliances_logs.csv (50 real data lines, 0
    # exceptions). `action` is captured generically (not hardcoded to
    # ALLOW/DENY) since only 2 values appear in this sample but other
    # real appliance exports could use different action words. Severity
    # mapping (deny-like -> WARN, allow-like -> INFO) mirrors this
    # project's own existing pfsense_filterlog precedent exactly (block/
    # reject -> WARN, pass -> INFO, normalizer.py) -- same reasoning, a
    # firewall actively stopping traffic is worth a human's attention,
    # routine allowed traffic is not.
    ("network_security_csv_row", re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),"
        r"(?P<source_ip>[\d.]+),"
        r"(?P<dest_ip>[\d.]+),"
        r"(?P<action>\w+)$")),
    # US-97: Operating_System_Logs_logs.csv (50 real data lines, 0
    # exceptions). Deliberately registered LAST of these 4 (see this
    # block's own opening comment for why). `event` was originally
    # written as a generic `[^,]+` capture (reasoning: other real OS
    # event exports could use different words than this one sample's
    # Error/Login/Logout/File Access) -- but the FULL regression suite
    # caught a real collision this introduced: a fully generic `event`
    # capture also matches OTHER, unrelated formats' own defensive
    # "malformed/unexpected enum value" test lines that happen to share
    # this same 4-comma-field/timestamp-prefix shape (e.g.
    # authentication_log_csv_row's own synthetic
    # `timestamp,User1,Fingerprint,Success`-shaped lines, deliberately
    # testing that an unexpected auth_method value stays unrecognized --
    # `os_event_csv_row`'s generic shape was incorrectly swallowing those
    # instead). Fixed by tightening `event` to the actual closed set of
    # real values confirmed against the complete uploaded file --
    # consistent with how this codebase already handles this exact same
    # ambiguity everywhere else (authentication_log_csv_row's own
    # Password/SSH Key/Two-Factor and Success/Failure enums, pfsense's
    # action enum, etc.): a real OS event log using a genuinely different
    # event word (e.g. "Reboot") would fall through to `unrecognized`
    # rather than being force-matched -- the same safe, conservative
    # "don't guess beyond real evidence" precedent used throughout this
    # file, not a regression from the original reasoning, just a
    # correction once real evidence (the regression suite) showed the
    # generic version was unsafe. Severity comes directly from this real,
    # literal word already in the data (`event` containing "error",
    # case-insensitive) -- everything else (Login/Logout/File Access) is
    # the routine, expected case, so INFO.
    ("os_event_csv_row", re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),"
        r"(?P<hostname>[^,]+),"
        r"(?P<event>Error|Login|Logout|File Access),"
        r"(?P<message>.*)$")),
])

# US-99 (2026-09-07). Gal uploaded 8 files, several of which were already
# covered by US-89/US-95/US-96 (Throughput.csv is expected to stay
# unrecognized -- no severity/format signal exists in plain numeric data,
# per US-89's own conclusion; virtualization_log.csv/switch_log_log_1.csv/
# Proxy_Server_Logs_logs_1.csv all correctly matched network_connection_
# csv_row/proxy_server_csv_row in this exact codebase -- confirmed directly
# by re-running ingest_file() against every one of Gal's real uploaded
# files before writing anything here, not assumed from the format names
# alone) and asked "Please open US to add support in correct parsing for
# the attached files." `Syslog_Data_logs.csv` (50 real data lines, 0
# exceptions) was the one genuinely new gap among the CSV files --
# confirmed 100% landing in `unrecognized` even against this file's own
# current `LOG_FORMATS` table.
#
# Shape: `Timestamp,DeviceIP,Facility,Severity,Message` --
# `2023-11-21 15:47:41,192.168.0.250,Local1,Emergency,Syslog message 0`.
# `Facility` values in the real file are all `LocalN` (N=0-4) -- the
# standard syslog "local use" facility names (RFC 5424 section 6.2.1) --
# captured generically (`\w+`) rather than hardcoded to just those 5,
# since a real syslog export can legitimately use any of the OTHER
# standard facility names too (kern/user/mail/daemon/auth/cron/etc.) and
# this field isn't used for severity derivation anyway, so there's no
# collision risk in leaving it generic (unlike `os_event_csv_row`'s
# `event` field, US-97, which WAS tightened after a real collision --
# see that format's own comment above). `Severity`, by contrast, IS
# tightened to the closed set of the 8 real, standard RFC 5424 severity
# level NAMES (Emergency/Alert/Critical/Error/Warning/Notice/
# Informational/Debug) -- not a guess: this is the complete, universally-
# documented syslog severity vocabulary this exact field is drawn from,
# the same "well-documented standard convention" precedent as US-96's
# HTTP status codes, and tightening it avoids exactly the kind of
# cross-format collision risk `os_event_csv_row`'s comment already warns
# about for an unconstrained enum-shaped capture. `Message` is genuine
# free text (`Syslog message N` in this sample, but the field itself is
# real, not synthetic-only) -- captured as `.*` (last field), same
# convention as `os_event_csv_row`'s own trailing message field.
#
# Registered here, after the US-95/96/97/98 block: its 5-comma-field
# shape doesn't collide with any of those 4 (which are 4-, 5-, or
# 7-field but none share BOTH this field count AND a closed-enum 4th
# field) -- confirmed with a standalone cross-format match-order check
# against all 5 new formats (this one plus the 4 from US-95/96/97/98)
# before writing this, 0 cross-contamination in either direction.
LOG_FORMATS.extend([
    ("syslog_csv_row", re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),"
        r"(?P<device_ip>[\d.]+),"
        r"(?P<facility>\w+),"
        r"(?P<severity_word>Emergency|Alert|Critical|Error|Warning|Notice|Informational|Debug),"
        r"(?P<message>.*)$")),
])

# US-100 (2026-09-07). Same upload as US-99 above also included
# `robust_log_train.csv` (12,000 real data lines) and `hdfs_train.txt`
# (4,854 real data lines) -- confirmed real, public LogHub/DeepLog-style
# "HDFS log-key sequence" training files: each row is a chunk of numeric
# event-TEMPLATE IDs (not raw log text), e.g.
# `5 5 5 22 11 9 11 9 11 9 26 26 26 23 23 23 21 21 21`. Fundamentally the
# same "no real timestamp, no free-text message, no native severity" shape
# already covered by this project's own US-92 (AWSCTD API-call-sequence
# format) -- confirmed both real files land 100% in `unrecognized` against
# this file's current `LOG_FORMATS` table before writing anything here.
#
# `robust_log_train.csv` (`Sequence,label` header) carries a real, genuine
# per-row binary anomaly label (confirmed against the complete file: 6,000
# label=0 rows, 6,000 label=1 rows, 0 other values, exactly 1 comma per
# data row) -- a stronger, per-ROW real signal than US-92's own file-level
# "_normal"/"_abnormal" filename heuristic. `hdfs_train.txt` has NO label
# column at all (confirmed: 0 commas anywhere in the file) -- just bare
# sequences, one per line, CRLF-terminated with a real trailing space
# before the line ending on every one of its 4,854 lines (confirmed
# directly; `(?: )?` below tolerates it the same way US-89's bare-CR fix
# already established this project tolerates real, disclosed line-ending
# quirks rather than treating them as corruption).
#
# Severity, confirmed directly with Gal (AskUserQuestion, since there's no
# established precedent for a per-row dataset label the way US-92 already
# had for its own file-level heuristic): "WARN (Recommended)" -- matching
# US-92's own AWSCTD precedent exactly (a dataset-flagged anomaly is not
# necessarily a live incident, so WARN rather than ERROR/FATAL). label=0
# -> INFO. `hdfs_train.txt`'s rows (no label at all) stay honestly
# UNKNOWN -- same "don't guess beyond real evidence" discipline as US-92's
# own ambiguously-named `awsctd_train.txt` case.
#
# Two separate LOG_FORMATS entries (not one with an optional label group)
# since the two real files' shapes are structurally disjoint -- a labeled
# row always ends in a literal `,0`/`,1` a bare sequence line never has,
# and a bare sequence line's own trailing-space-then-EOL never matches the
# labeled shape's required comma -- confirmed with a standalone
# cross-format check against both complete real files: 0 cross-
# contamination, registration order between the two doesn't matter.
LOG_FORMATS.extend([
    ("hdfs_log_key_sequence_labeled_row", re.compile(
        r"^(?P<sequence>\d+(?: \d+)*),(?P<label>0|1)$")),
    # Requires >= 2 space-separated numbers (`(?: \d+)+`, not `*`) -- a real
    # HDFS log-key sequence line is always a whole event-template trace
    # (dozens of IDs), never a single bare integer. A lone number on its own
    # line is inherently ambiguous with countless other single-number log
    # lines elsewhere in real-world logs -- confirmed by a real regression
    # caught in the full suite: this format, at `*`, falsely swallowed a
    # standalone "42" line that
    # `test_hadoop_yarn_container_killed_and_thread_dump_grouping.py`'s own
    # `test_an_unrelated_bare_number_line_does_not_falsely_continue_as_a_
    # thread_dump` relies on staying `unrecognized`. Tightened to `+` to
    # require at least 2 numbers -- real sequence lines always have far more
    # than 2, so this loses no real coverage.
    ("hdfs_log_key_sequence_row", re.compile(
        r"^(?P<sequence>\d+(?: \d+)+) ?$")),
])

# US-101 (2026-09-07): EDGAR full-text-search access-log format. Gal pasted
# ~100+ real, verbatim data lines directly in his request plus a screenshot
# of `log20250628.csv` (unzipped from a real 621,270,582-byte
# `log20250628.zip`) ingesting as fully UNKNOWN-severity, and asked: "Please
# open US to add parsing support in Edgar csv files." Confirmed public SEC
# EDGAR full-text-search access-log dataset shape from the real pasted
# sample: header row is `time,"uri_path"` -- asymmetric quoting even in the
# HEADER itself (`time` bare, `"uri_path"` quoted) -- and every real DATA
# row double-quotes BOTH fields:
#   "2025-06-28T23:59:58.999-0400","/Archives/edgar/data/1174637/0001174637-04-000018.txt"
# Timestamp is ISO8601 with a millisecond fraction and a non-colon-separated
# numeric UTC offset (`.fff-ZZZZ`) -- confirmed this exactly matches the
# EXISTING `_TIMESTAMP_FORMATS` entry already in normalizer.py
# (`"%Y-%m-%dT%H:%M:%S.%f%z"`, originally added for US-82 honeypot formats:
# `2014-09-27T05:04:46.363+0000`) -- no new timestamp format string needed.
# `uri_path` is captured as `[^"]*` (not assuming no embedded commas/
# specific path shape) so it safely captures up to its own closing quote
# regardless of path content -- confirmed against the complete real pasted
# sample, 0 exceptions, and the anchored `^"..."$` shape means this can
# never accidentally match any of this project's OTHER quoted-field formats
# (`network_connection_csv_row`, `proxy_server_csv_row`, etc. all start
# unquoted, or with a different literal field before any quote) -- confirmed
# via a standalone grep of every other `^"` -anchored pattern already in
# this file, 0 collisions either direction.
#
# No severity signal exists in this data at all -- just a timestamp and an
# accessed URI path, same shape as `network_connection_csv_row` (US-95) --
# so this format stays honestly UNKNOWN throughout, same "don't guess beyond
# real evidence" discipline as every UNKNOWN-severity CSV format already
# shipped.
LOG_FORMATS.extend([
    ("edgar_csv_row", re.compile(
        r'^"(?P<timestamp>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}[+-]\d{4})",'
        r'"(?P<uri_path>[^"]*)"$')),
])

# US-102 (2026-09-07, per Gal: real `CloudBased_Services_logs.csv` and
# `cloud_service_log.csv` uploads plus a fresh logscan.log and a screenshot
# of Log Explorer showing `Cloud-Based_Services_logs.csv` rows at N/A
# severity with raw CSV text as the message, asking: "Please open US to
# add support in cloud_based_services_logs logs formats"). Confirmed
# directly (ingest_file() against BOTH real files before writing anything):
# `cloud_service_log.csv` ALREADY matches `network_connection_csv_row`
# (US-95) exactly -- 98/99 lines recognized, only its header stays
# unrecognized, same as expected -- no code change needed for that file.
# `CloudBased_Services_logs.csv` is the genuine new gap: 100% unrecognized
# (52/52 lines, including the header) before this fix.
#
# Real shape, confirmed against the complete file (51 real data lines, 1
# genuinely malformed/truncated trailing line -- "ervice3,User9,READ",
# missing its timestamp and the first few characters of "Service3" --
# left honestly unrecognized rather than force-matched, same "don't
# rescue a truly malformed line" discipline as every other format here):
# `Timestamp,ServiceName,User,Operation`, e.g. `2023-11-21 19:27:22,
# Service1,User5,DELETE`. `Operation` is a real, closed set in this
# sample: exactly READ/WRITE/DELETE, 0 other values.
#
# `operation` is DELIBERATELY tightened to that closed set (not left open
# as `\w+`) -- a real collision was caught while cross-checking this
# format's own test file against every other CSV format's test file: with
# `operation` left open, this format's own permissive `service_name`/
# `user` (`[^,]+`, `[^,]+`) fields happily also matched
# `authentication_log_csv_row`'s (US-85) own deliberately-malformed
# negative-test lines (`...,Fingerprint,Success` -- an auth_method/status
# combination NOT in that format's own closed enum, meant to stay
# unrecognized) once `operation`'s `\w+` swallowed the single-word
# "Success"/"Failure" values. Tightening `operation` to READ|WRITE|DELETE
# closes that gap -- this format's own real data never has anything else,
# and this is the exact same "closed enum where a genuine collision risk
# exists" precedent as `authentication_log_csv_row`'s own `auth_method`/
# `status` fields, `os_event_csv_row`'s `event` field, and `network_
# security_csv_row`'s `action` field -- vs. `syslog_csv_row`'s `facility`
# field (US-99), which stayed open because no such collision risk was
# ever found for it.
#
# Registered LAST (appended after every other CSV format in this file) --
# `service_name`/`user` stay generically `[^,]+` (no collision found for
# those specifically), and `LOG_FORMATS` is matched in list order, first
# match wins, so every more specific, earlier-registered format still
# gets first shot at its own real lines. Confirmed directly: this
# format's own test file run together with EVERY other CSV format's test
# file in this project (see this format's own tests/test_cloud_based_
# services_csv_format.py for the full sweep), 0 cross-contamination in
# either direction after the `operation` tightening above.
LOG_FORMATS.extend([
    ("cloud_based_services_csv_row", re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),"
        r"(?P<service_name>[^,]+),"
        r"(?P<user>[^,]+),"
        r"(?P<operation>READ|WRITE|DELETE)$")),
])

# US-103 (2026-09-08). Gal uploaded 3 files (`DNS_Logs_logs.csv`,
# `Server_Logs_logs.csv`, `router_log_log.csv`) plus a fresh logscan.log
# and a Log Explorer screenshot showing rows landing at UNKNOWN/N-A
# severity with raw CSV text as the message, asking: "Please open US to
# add support in dns_Logs_logs log format and the other attached log
# files". Confirmed directly (ingest_file() against all 3 real files
# before writing anything, same discipline as every other CSV-format US
# in this file): `router_log_log.csv` ALREADY matches
# `network_connection_csv_row` (US-95) exactly -- 104/105 lines
# recognized, only its header stays unrecognized as expected (its
# `Timestamp,Source IP,Destination IP,Source Port,Destination Port,
# Protocol,Log Type` header is byte-identical to the shape US-95/US-102
# already generalized over, this time with `Log Type` = "Router Log") --
# no code change needed for that file, same "already fixed, just needed
# a build with the fix" outcome as US-102's own `cloud_service_log.csv`
# finding. `DNS_Logs_logs.csv` and `Server_Logs_logs.csv` are the two
# genuine new gaps: both 100% unrecognized (51/51 lines each, including
# the header) before this fix.
#
# `DNS_Logs_logs.csv` shape, confirmed against the complete file (50 real
# data lines, 0 exceptions -- no malformed rows, no comma-containing
# domain names, every ResponseIP field genuinely dotted-quad-shaped):
# `Timestamp,DomainName,QueryType,ResponseIP`, e.g. `2023-11-10 11:32:16,
# example12.com,MX,203.0.113.207`. `QueryType` is a real, closed set in
# this sample -- exactly A/AAAA/CNAME/MX (the 4 most common real DNS
# resource-record types), 0 other values -- left generic (`[^,]+`)
# rather than hardcoded to just those 4, since a real DNS query log can
# legitimately include other standard record types this sample simply
# never happened to log (NS/TXT/SOA/PTR/SRV/CAA/etc.), and a cross-format
# collision sweep (this format's own new test file run together with
# EVERY other CSV format's test file in this project -- see this
# format's own tests/test_dns_query_csv_format.py) found no collision
# risk from leaving it open, unlike `os_event_csv_row`'s/
# `cloud_based_services_csv_row`'s own `event`/`operation` fields, which
# DID need tightening after a real collision was found. No real severity
# signal exists anywhere in this data -- DomainName/QueryType/ResponseIP
# are DNS resolution metadata, not an error/warning indicator -- same
# "stays honestly UNKNOWN" precedent as `network_connection_csv_row`/
# `cloud_based_services_csv_row` above.
#
# `Server_Logs_logs.csv` shape, confirmed against the complete file (50
# real data lines, 0 exceptions): `Timestamp,Server,LogMessage`, e.g.
# `2023-11-25 03:12:26,Server2,Log message 0`. `Server` is a real, small,
# closed set in this sample (`Server1`-`Server5`) -- and, unlike
# `dns_query_csv_row`'s `query_type` above, `server` COULD NOT be left
# generic: this format only has 2 fields after the timestamp (server,
# then a fully free-text message captured as `.*`), and a real collision
# sweep (this format's own new test file run together with EVERY other
# CSV format's test file in this project) caught that exact shape
# swallowing OTHER, unrelated formats' own deliberately-malformed
# negative-test lines -- `authentication_log_csv_row`'s (US-85) own
# `...,User1,Fingerprint,Success` line (meant to stay unrecognized: an
# auth_method/status combination outside ITS closed enum) and
# `syslog_csv_row`'s (US-99) own `...,10.0.0.1,Local0,Weird,some message`
# line (meant to stay unrecognized: an invalid severity word) -- because
# a fully open `server` field plus a fully open trailing `.*` message
# genuinely can't be distinguished from ANY other 3-plus-field timestamped
# CSV line; the excess commas just get absorbed into the greedy message
# capture. Unlike `os_event_csv_row`'s `event`/`cloud_based_services_csv_
# row`'s `operation` (both closed to specific WORD values with a
# meaningful vocabulary), this format's real evidence gives a closed set
# of literal Server1-Server5 VALUES with a shared `Server` prefix, so
# `server` is tightened to `Server\d+` -- the same "tighten to the real,
# evidenced closed set once a genuine collision is found" precedent, just
# expressed as a prefix pattern instead of an explicit word-alternation
# since these are systematic names, not independent vocabulary words. A
# real production export using a different hostname convention (e.g.
# `web-prod-07`) would need its own future evidence-based extension, not
# a guess now -- confirmed this tightening alone resolves both real
# collisions above with 0 new ones introduced (full sweep re-run clean).
# `LogMessage` is this format's one genuine free-text field -- captured
# last (`.*`) as `message`, so the default `raw_message =
# header.get("message")` fallback already picks it up correctly with no
# override needed for the text itself (only the `[Server] ` prefix below
# is added, same "keep real captured information visible" precedent as
# `os_event_csv_row`/`syslog_csv_row` above). This sample's own
# `LogMessage` values are all synthetic placeholder text (`Log message
# N`, 50 distinct values, 1 per row, no error/warning/info keyword
# anywhere) -- genuinely no severity signal exists in THIS data, so
# severity stays honestly UNKNOWN here too; a real production export
# using this same shape with actual message text containing real
# severity words would be a separate, future evidence-based fix, not
# something to guess at now.
#
# Registered LAST (appended after every other CSV format in this file,
# same convention as `cloud_based_services_csv_row` above) -- confirmed
# directly: both new formats' own test files run together with EVERY
# other CSV format's test file in this project, 0 cross-contamination in
# either direction after the `server` tightening above.
LOG_FORMATS.extend([
    ("dns_query_csv_row", re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),"
        r"(?P<domain>[^,]+),"
        r"(?P<query_type>[^,]+),"
        r"(?P<response_ip>[\d.]+)$")),
    ("server_log_csv_row", re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),"
        r"(?P<server>Server\d+),"
        r"(?P<message>.*)$")),
])

# US-104 (2026-09-08). Gal uploaded `Network_Flow_Data_logs.csv` (2
# byte-identical copies) among a batch that also included
# `network_data_one_month.csv` and a `Network_Security_Appliances_Logs.csv`
# (note the capital "Logs" and spaced headers -- a DIFFERENT, unrelated
# file from US-98's own `Network_Security_Appliances_logs.csv`), asking to
# open a US for `Network_Flow_Data_logs.csv` support specifically.
# Confirmed directly (every real line of all 3 files run against this
# codebase's full current `LOG_FORMATS` table before writing anything,
# same discipline as every other CSV-format US in this project): all 3
# were 100% unrecognized (0/51, 0/201, 0/101 lines matched respectively,
# including each header row) -- three separate genuine gaps, not one. This
# US closes the one Gal explicitly asked for; the other two are noted in
# this US's own notes doc as separate, evidence-based follow-ups (not
# guessed at or half-implemented here) since they weren't the file named
# in the request and each has its own distinct shape/severity story.
#
# `Network_Flow_Data_logs.csv` shape, confirmed against the complete file
# (50 real data lines, 0 exceptions): `Timestamp,SourceIP,DestinationIP,
# SourcePort,DestinationPort,Protocol,BytesSent,BytesReceived`, e.g.
# `2023-11-11 23:53:20,192.168.1.244,203.0.113.1,30667,1977,TCP,131,459`.
# `Protocol` is a real, evidenced closed set in this sample (TCP/UDP/ICMP)
# but left generic (`[A-Za-z]+`), same "don't hardcode beyond real
# evidence" precedent as `network_connection_csv_row`'s (US-95) own
# `protocol` field -- a real flow export could legitimately log other
# protocols (GRE/ESP/etc.) this sample never happened to capture.
# `BytesSent`/`BytesReceived` are traffic-volume counters, not an error/
# warning indicator -- no real severity signal exists anywhere in this
# data, so severity stays honestly UNKNOWN, same precedent as
# `network_connection_csv_row` (US-95) and `edgar_csv_row` (US-101) above.
#
# This format's own 8-comma-field shape (2 trailing all-digit fields after
# `protocol`) cannot collide with `network_connection_csv_row`'s 7-field
# shape (1 trailing free-text `log_type` field, `[^,]+` -- which cannot
# itself contain a comma, so it can never absorb 2 trailing numeric
# fields) -- confirmed by construction (different, non-overlapping field
# counts) and re-confirmed by the same full cross-format collision sweep
# described below. Registered LAST (appended after every other CSV format
# in this file, same convention as `dns_query_csv_row`/`server_log_csv_row`
# above).
LOG_FORMATS.extend([
    ("network_flow_csv_row", re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),"
        r"(?P<source_ip>[\d.]+),"
        r"(?P<dest_ip>[\d.]+),"
        r"(?P<source_port>\d+),"
        r"(?P<dest_port>\d+),"
        r"(?P<protocol>[A-Za-z]+),"
        r"(?P<bytes_sent>\d+),"
        r"(?P<bytes_received>\d+)$")),
])

# US-105/US-106 (2026-09-09). Gal re-uploaded the same 4-file batch US-104
# had already flagged 2 of these files from as deliberately-deferred
# follow-up candidates (see that US's own notes doc), plus a fresh
# `logscan.log`, and asked to open a US for "network_logs format" support.
# `Network_Flow_Data_logs.csv` in this batch is already fully covered by
# `network_flow_csv_row` just above (US-104, shipped v4.9.154) -- reran
# `ingest_file()` against the complete file before writing anything here
# and confirmed 50/51 lines still recognized (only the header stays
# unrecognized, as expected), 0 regression. The other 2 files were
# confirmed genuinely still 100% unrecognized against this codebase's
# CURRENT (pre-this-change) LOG_FORMATS table, exactly as US-104 found:
#
#   - `Network_Security_Appliances_Logs.csv` (capital "Logs", spaced
#     headers -- a DIFFERENT file from US-98's own lowercase
#     `Network_Security_Appliances_logs.csv`, which has a different
#     column layout entirely and is unaffected by this change): 100
#     real data lines, 0 exceptions, confirmed against the COMPLETE file.
#     Shape: `Timestamp,Source IP,Destination IP,Event Type,Description`,
#     e.g. `2023-10-07 17:57:59.279,192.168.100.10,10.0.173.77,IDS
#     Alert,Sample log description`. Two things distinguish this from
#     every other network_* CSV format already in this file: (1) its
#     timestamp always carries milliseconds (100/100 real rows, format
#     `HH:MM:SS.mmm`) -- no existing format's timestamp regex accepts
#     the literal "." right after seconds, so this can never collide
#     with `network_security_csv_row` (US-98) or `os_event_csv_row`
#     (US-97) even though its field count is close to theirs; (2)
#     `Event Type` is a real, closed 3-value enum confirmed against the
#     complete file (IDS Alert/Firewall Log/Access Denied) -- tightened
#     to that exact closed set rather than left generic, same
#     collision-safety correction `os_event_csv_row` (US-97) already
#     required after its own generic `event` capture was found to
#     over-match in the full regression suite. `Description` is the
#     same literal placeholder string ("Sample log description") on
#     every single row in this sample -- kept as a captured, displayed
#     field anyway (not hardcoded away) since a real appliance export
#     would presumably vary it per event, and this format shouldn't
#     silently drop a field just because this sample's own value never
#     varies.
#
#   - `network_data_one_month.csv`: 200 real data lines, 0 exceptions,
#     confirmed against the COMPLETE file. Shape: `Timestamp,SourceIP,
#     DestinationIP,Protocol,PacketSize,SecurityEvent`, e.g.
#     `2023-11-16 10:08:59,192.168.1.35,203.0.113.90,UDP,978,Normal`.
#     `SecurityEvent` is a real, closed 2-value enum confirmed against
#     the complete file (Normal/Anomaly) -- this dataset's own explicit
#     anomaly classification, and unlike `network_flow_csv_row`'s
#     byte-counter fields (US-104) or `network_connection_csv_row`'s
#     log_type (US-95), a genuine, mechanically-extractable severity
#     signal. Tightened to the exact closed set for the same
#     collision-safety reason as `Event Type` above (`os_event_csv_row`
#     precedent) rather than left generic, since this is exactly the
#     field severity gets derived from. `Protocol` (TCP/UDP in this
#     sample) is left generic (`[A-Za-z]+`), same "don't hardcode beyond
#     real evidence" precedent as `network_connection_csv_row`/
#     `network_flow_csv_row`'s own protocol fields -- a real export
#     could legitimately also log ICMP or other protocols this sample
#     never happened to capture. `PacketSize` is a plain traffic-volume
#     counter, not itself a severity signal.
#
# Neither new format's field count (5 and 6 respectively) collides with
# any existing `network_*`/`os_event_csv_row` format's own field count
# (4: network_security_csv_row/os_event_csv_row; 7: network_connection_
# csv_row; 8: network_flow_csv_row) -- confirmed by construction (unique,
# non-overlapping field counts across every format sharing this
# timestamp+IP+IP shape) and re-confirmed by the full cross-format
# collision sweep described in this US's own notes doc. Both registered
# LAST, appended after every other CSV format in this file, same
# convention as `network_flow_csv_row`'s (US-104) own placement.
LOG_FORMATS.extend([
    # US-105: Network_Security_Appliances_Logs.csv (capital "Logs",
    # spaced headers). Severity mirrors this project's own established
    # "flagged/blocked traffic -> WARN, routine -> INFO" precedent
    # (pfsense_filterlog, network_security_csv_row/US-98): IDS Alert and
    # Access Denied both represent an appliance actively flagging or
    # stopping something -> WARN; a plain "Firewall Log" category entry
    # (this dataset never tells us whether it was itself an allow or a
    # deny -- just the category) is treated as the routine case -> INFO.
    # See normalizer.py's own severity block for the exact mapping.
    ("network_appliance_event_csv_row", re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}),"
        r"(?P<source_ip>[\d.]+),"
        r"(?P<dest_ip>[\d.]+),"
        r"(?P<event_type>IDS Alert|Firewall Log|Access Denied),"
        r"(?P<description>.*)$")),
    # US-106: network_data_one_month.csv. Severity comes directly from
    # this dataset's own explicit anomaly classification: Anomaly -> WARN
    # (mirrors the same "flagged -> WARN" precedent as US-105 just above
    # and network_security_csv_row/US-98), Normal -> INFO.
    ("network_traffic_anomaly_csv_row", re.compile(
        r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),"
        r"(?P<source_ip>[\d.]+),"
        r"(?P<dest_ip>[\d.]+),"
        r"(?P<protocol>[A-Za-z]+),"
        r"(?P<packet_size>\d+),"
        r"(?P<security_event>Normal|Anomaly)$")),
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
