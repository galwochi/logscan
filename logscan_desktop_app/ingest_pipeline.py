"""Wires the vendored US-05 File Watcher + US-06 Parser Layer/Normalizer
together into a single call: ingest_file(path) -> IngestResult.

AC per Gal (2026-08-11): "need to view for uploading and drag and drop log
files to the log scanner" -- confirmed with Gal that dropped/browsed files
should run through the *real* ingestion + parsing pipeline already built in
US-05/US-06, not a UI mock. This module is that bridge: AddLogsView calls
ingest_file() for each dropped/selected path and pushes the result into the
shared IngestedStore, which ExplorerView reads from.

Performance/cancellation (added 2026-08-12, AC per Gal: "50MB file still
working after 3 min" / "add ... option for canceling"): a real 50MB file
(~480K lines) takes ~20-25s to read+parse+normalize on this reference
machine, and much longer than that was being spent again re-rendering it
into the Explorer table (see explorer_view.py's fix). Neither watcher.py
nor parser_layer.py/normalizer.py were touched -- they're vendored
byte-for-byte from US-05/US-06 and stay that way. Instead this module
wraps them with a progress callback and a cooperative cancellation check
so a caller (AddLogsWorker, in ingest_worker.py) can run ingest_file() on a
background thread and let the user abort a slow one without killing the
app.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from logscan_desktop_app._vendored_ingestion.normalizer import NormalizedLogRecord, Normalizer
from logscan_desktop_app._vendored_ingestion.parser_layer import ParserLayer, group_into_records
from logscan_desktop_app._vendored_ingestion.watcher import FileWatcher, FileWatcherError
from logscan_desktop_app.sample_data import ContextLine

# How often (in lines/records) to check for cancellation and report
# progress -- frequent enough that Cancel feels immediate (well under a
# second even on the biggest files we've tested), infrequent enough that
# the progress-callback overhead itself never becomes the bottleneck.
_PROGRESS_EVERY = 2000

# US-40 (2026-08-19): default chunk size for the streaming ingest path (see
# `on_chunk` on ingest_file() below). Confirmed with Gal directly (real
# evidence: his own conn.log -- 2.7GB, 22,694,356 records, 4144.41s to
# parse alone, plus a real precedent in this project's own history of a
# 1,033,150-record single-commit store taking 396.6s -- see this module's
# streaming section further down for the full writeup). Measured via
# tracemalloc against real RawLineEvent/NormalizedLogRecord instances:
# ~200 bytes/event, ~502 bytes/record, so 20,000 records is ~10MB of peak
# memory per chunk -- Gal's own choice between 5,000/20,000/50,000 when
# asked directly, balancing memory headroom against total commit count
# (~1,135 commits for a conn.log-sized file at this size, vs. ~4,539 at
# 5,000 or ~454 at 50,000).
_CHUNK_SIZE = 20_000


class IngestCancelled(Exception):
    """Raised internally to unwind mid-read/mid-normalize when the caller's
    should_cancel() returns True. Always caught inside ingest_file() --
    never escapes it, so callers never need to handle this directly."""


# US-29 follow-up (2026-08-31): binary-file detection, per Gal's own
# explicit choice ("Detect and skip cleanly (recommended)") when asked
# directly how a real HDFS.npz (a numpy .npz archive -- genuinely binary
# content) should be handled after his Log Explorer screenshot showed it
# force-decoded into garbled pseudo-text rows.
#
# Root cause (confirmed against Gal's own real logscan.log before writing
# this): watcher.py's _open() always opens every file as
# `encoding="utf-8", errors="replace"` regardless of content -- there was
# no earlier point in the pipeline that ever asked "is this even text?"
# The real evidence refined the original guess (a wholesale "npz parsing
# is broken" assumption) into something more precise: HDFS.npz mostly DID
# get correctly `reference_file`-tagged already (11 of 12 derived
# "records" -- US-25's all-unrecognized-lines mechanism worked as
# designed on the garbled text it was handed), but exactly 1 of those 12
# derived "records" failed to store with `Python int too large to
# convert to SQLite INTEGER` (some run of raw binary bytes, decoded as
# UTF-8 replacement-char text, happened to get parsed as a numeric token
# larger than SQLite's 64-bit INTEGER range) and was silently dropped --
# a real, if minor, data-loss edge case on top of the more visible
# "garbled text in Log Explorer" symptom.
#
# Fix: detect binary content BEFORE it ever reaches the line-by-line
# text watcher, and skip the file cleanly with a clear explanation
# instead of force-decoding it into a handful of nonsense "log lines" (of
# which one can silently fail to store). Detection uses the same real,
# mechanical signal `git`/`grep -I` use to distinguish binary from text
# content: a NUL byte (0x00) is not valid inside any real UTF-8-decodable
# text line this app's own LOG_FORMATS patterns are built to handle, and
# genuine text log files essentially never contain one, so its presence
# in the first 8KB is a reliable, non-guessed binary signal -- not an
# extension allowlist (which would only ever catch the one extension
# already evidenced, `.npz`, and stay blind to every other binary format
# nobody's hit yet).
_BINARY_SNIFF_SAMPLE_BYTES = 8192


def _looks_like_binary_content(path: str) -> bool:
    """True if `path`'s first _BINARY_SNIFF_SAMPLE_BYTES bytes contain a
    NUL byte. Read failures (permission denied, file vanished between the
    caller's own checks and this one, etc.) return False rather than
    raising -- this is purely an early, best-effort skip; a genuine read
    problem still gets its own clear error message from the normal
    open()/FileWatcher path immediately after this check, unchanged.

    Caught broadly (`Exception`, not just `OSError`) -- confirmed
    necessary, not just defensive-for-its-own-sake, by a real regression
    this introduced in test_ingest_file_survives_a_transient_readline_
    oserror: that test's own `builtins.open` monkeypatch (simulating a
    real flaky-disk readline() failure for watcher.py, this function's
    own docstring's "genuine read problem" case) wraps the real file in
    an object that raises `TypeError` (not `OSError`) when used as a
    context manager, since it was built to intercept only the read
    calls it was actually testing, not this earlier peek this function
    adds. Whatever the exact failure shape any open()/read() can raise
    for a given path, this function's entire contract is "never let an
    early, best-effort peek break or change what happens next" -- the
    real, authoritative error for a genuinely unreadable file still
    comes from the normal open()/FileWatcher path immediately after
    this check, unchanged."""
    try:
        with open(path, "rb") as f:
            sample = f.read(_BINARY_SNIFF_SAMPLE_BYTES)
    except Exception:
        return False
    return b"\x00" in sample


# US-78 (2026-09-02): plain domain-list detection, per Gal's own explicit
# choice when asked to add support for zeus_dga_domains.log (a real,
# 31,000-line Zeus/GameOver Zeus DGA threat-intel wordlist -- bare domain
# names, one per line, no timestamp or severity concept anywhere in the
# format): "reg. zeus files if its not logs please don't parse it and
# skipp this file with message to the user."
#
# Root cause this addresses: with no dedicated parser, every line in a
# file shaped like this falls through to the generic/unrecognized path,
# so normalizer.py's timestamp-fallback mechanism (see US-77's own
# writeup) kicks in for all 31,000 lines, and every one lands as an
# UNKNOWN-severity, "~ Inferred timestamp" row -- exactly what Gal's
# screenshots showed. Rather than inventing a fake timestamp/severity for
# a file that fundamentally has neither (there is nothing "log-shaped"
# about a plain domain list -- no event, no outcome, just membership on a
# list), Gal's direction is to skip the whole file cleanly, same
# treatment as US-29's binary-content skip right above -- not import it
# as 31,000 garbage records, and not silently drop it either: the user
# sees a clear reason via IngestResult.error (surfaced by
# AddLogsView/ingest_worker.py exactly like the binary-file message).
#
# Detection is content-shape-based, not filename-based -- same reasoning
# US-29's own docstring gives for preferring a real, mechanical signal
# over an extension allowlist ("stay blind to every other binary format
# nobody's hit yet"): a file whose name happens not to say "zeus" but is
# still just a bare domain-name list should get the same treatment, and a
# file that happens to be named similarly but contains real log content
# must NOT be wrongly skipped. Confirmed directly against Gal's real
# file: every one of its 31,000 lines matches
# `<label>(.<label>)+` (letters/digits/hyphens per label, e.g.
# `1aofh7lcccs3i1dud6zm1vc2qb9.com`) with nothing else on the line -- no
# timestamp, no separator, no second token. Requiring EVERY sampled line
# to match this exact shape, with no exceptions, is what makes this a
# safe, conservative signal rather than a guess: no real log format this
# app already supports has every one of its lines be nothing but a bare
# dotted hostname token, so a genuine log file (even an unrecognized one)
# essentially cannot trigger a false positive here. `_DOMAIN_LIST_SNIFF_
# LINES` caps the read at a small, fixed sample (cheap even for a huge
# file, same "read a bounded prefix, never the whole file" discipline as
# `_looks_like_binary_content`'s own byte cap) with a minimum sample size
# so a tiny file (too few lines to be a confident signal either way)
# never gets guessed at.
_DOMAIN_LIST_SNIFF_LINES = 50
_DOMAIN_LIST_MIN_SAMPLE_LINES = 10
_DOMAIN_LIST_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_DOMAIN_LIST_LINE_RE = re.compile(rf"^{_DOMAIN_LIST_LABEL}(?:\.{_DOMAIN_LIST_LABEL})+$")


def _looks_like_domain_list_content(path: str) -> bool:
    """True if the first _DOMAIN_LIST_SNIFF_LINES non-blank lines of
    `path` are ALL bare dotted-hostname tokens (`label.label...`) with
    nothing else on the line -- e.g. `1aofh7lcccs3i1dud6zm1vc2qb9.com`.
    Fewer than _DOMAIN_LIST_MIN_SAMPLE_LINES available (a too-small
    sample to be confident either way) or any read failure returns False
    -- same "never guess, never let an early peek change what happens
    next on uncertainty" contract as `_looks_like_binary_content` right
    above; a genuine read problem still gets its own clear error from the
    normal path immediately after this check."""
    try:
        lines = []
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                stripped = line.strip()
                if not stripped:
                    continue
                lines.append(stripped)
                if len(lines) >= _DOMAIN_LIST_SNIFF_LINES:
                    break
    except Exception:
        return False
    if len(lines) < _DOMAIN_LIST_MIN_SAMPLE_LINES:
        return False
    return all(_DOMAIN_LIST_LINE_RE.match(line) for line in lines)


@dataclass
class IngestResult:
    """Outcome of ingesting one file: the real NormalizedLogRecords parsed
    from it, any non-fatal warnings the File Watcher raised along the way
    (e.g. a line that couldn't be read), and a fatal `error` if the file
    couldn't be ingested at all (missing, permission denied, source limit).
    `cancelled=True` means the user cancelled partway through (AC per Gal
    2026-08-12).

    US-40 (2026-08-19): when ingest_file() is called WITHOUT `on_chunk`
    (every existing caller, exactly as before this change), `records` is
    fully populated and `cancelled=True` still means "nothing was kept" --
    unchanged. When called WITH `on_chunk` (the new streaming path, used
    for real, on-disk databases -- see ingest_file()'s own docstring),
    `records` is deliberately left EMPTY even on a clean finish -- every
    record already went through `on_chunk` (and was durably stored there)
    as it was produced, instead of being accumulated here. `cancelled=True`
    in that mode does NOT mean nothing was kept: whatever chunks were
    already handed to `on_chunk` before the cancellation stay stored,
    matching the same "kept, not rolled back" precedent LogStore.
    insert_many()'s own should_cancel already established. `total_count`
    and `severity_counts` are populated correctly in BOTH modes, so
    callers should always prefer them over `len(result.records)` for a
    summary count."""

    file_path: str
    records: List[NormalizedLogRecord] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    error: str = ""
    cancelled: bool = False
    # US-40: true total record count, valid even when `records` is empty
    # (streaming mode). Non-streaming callers get this set to
    # len(records) at the end, same number either way -- always safe to
    # use instead of len(result.records).
    total_count: int = 0
    # US-40: source values that should be retagged "reference_file" after
    # this ingest. The non-streaming path still tags `records` directly,
    # inline, exactly as before (needs every record in memory at once,
    # which it already has) -- this list stays empty for that path. The
    # streaming path can't do that all-or-nothing check inline (records
    # are already gone by the time end-of-file is reached), so it reports
    # here instead; the caller (IngestWorker, which owns a real database
    # connection) is responsible for actually applying the tag via
    # SearchService.retag_source_as_reference_file().
    reference_file_sources: List[str] = field(default_factory=list)
    # US-40: running severity counts, populated incrementally by the
    # streaming path only (see severity_counts below).
    _severity_counts: Dict[str, int] = field(default_factory=dict)
    # 2026-08-23 (AC per Gal -- see search_service.hash_file_contents()'s
    # docstring for the full root-cause writeup: a real, 220MB OneDrive-
    # synced access.log was fully re-parsed for ~7 minutes straight, every
    # single time, because OneDrive's own sync/hydration cycle can touch a
    # file's mtime without changing a single byte of content, silently
    # defeating the (size, mtime)-only "already imported, skip" check).
    # Left as None by ingest_file() itself -- this function never touches
    # disk again purely to hash what it just read, since that would cost a
    # SECOND full read of a potentially huge file on every ordinary
    # ingest, for no benefit to the common case. IngestWorker.run() (the
    # one caller with a background thread to spend on it, and the one
    # place a hash actually gets USED downstream) computes and fills this
    # in itself once a file has finished being fully, successfully
    # ingested -- see that method's own comment.
    content_hash: Optional[str] = None

    @property
    def severity_counts(self) -> dict:
        if self._severity_counts:
            return dict(self._severity_counts)
        counts: dict = {}
        for record in self.records:
            counts[record.severity.value] = counts.get(record.severity.value, 0) + 1
        return counts


def ingest_file(
    path: str,
    on_progress: Optional[Callable[[str, int], None]] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
    on_chunk: Optional[Callable[[List[NormalizedLogRecord]], None]] = None,
    chunk_size: int = _CHUNK_SIZE,
    on_checkpoint: Optional[Callable[[int, int, int], None]] = None,
    start_byte_offset: int = 0,
    start_line_number: int = 0,
) -> IngestResult:
    """One-shot real ingestion of a single file: tail it once (US-05),
    group lines into logical records and normalize them (US-06). Never
    raises -- unreadable/missing files come back as an IngestResult with
    `error` set, so the UI can show a friendly message instead of crashing
    (same "never a silent failure or crash" principle US-05/US-06 already
    follow for their own test suites).

    on_progress(stage, count), if given, is called every _PROGRESS_EVERY
    items with stage="reading" (raw lines read so far) then
    stage="parsing" (records grouped/normalized so far) when `on_chunk` is
    NOT given -- two stages because that's genuinely where the two halves
    of the work are for a file small enough to fit comfortably in memory.
    When `on_chunk` IS given (see below), reading/parsing/storing happen
    interleaved rather than as two sequential passes, so progress is
    reported as a single stage="processing" count instead. should_cancel(),
    if given, is polled at the same cadence; when it returns True,
    ingestion stops as soon as possible.

    US-40 (2026-08-19): `on_chunk`, if given, switches this function into
    STREAMING mode -- read, parse, and normalize proceed one line/record
    at a time (never materializing the whole file's raw lines or parsed
    records into one Python list, unlike the default mode below), and
    every `chunk_size` normalized records, `on_chunk(chunk)` is called
    with that batch so the caller can store (and discard) it immediately
    before this function reads any further. `IngestResult.records` comes
    back EMPTY in this mode -- every record already went through
    `on_chunk` -- with `total_count`/`severity_counts`/
    `reference_file_sources` populated instead so callers never need the
    full list for a summary. Real evidence this exists to fix: Gal's own
    conn.log (2.7GB, 22,694,356 records) took 4144.41s just to reach this
    point in the OLD non-streaming code path, and measuring real
    RawLineEvent/NormalizedLogRecord instances with tracemalloc showed
    the old code's two simultaneous full-file lists (raw events, then
    normalized records) would have peaked at roughly 16GB of Python
    object memory for a file this size -- almost certainly why the whole
    app (not just this one import) slowed to a crawl, not a bug in the
    parsing/normalizing logic itself. should_cancel() is honored the same
    way as the non-streaming path, with one real, deliberate behavior
    difference: whatever chunks were already handed to `on_chunk` before
    a cancellation are NOT discarded (see IngestResult's own docstring)
    -- this is a genuine improvement over the non-streaming path's
    cancel behavior, not just a side effect, since a multi-GB import
    cancelled partway through used to mean losing everything parsed so
    far, and now it doesn't.

    US-26 (2026-08-19): a path ending in a known archive extension
    (.zip/.tar/.tar.gz/.tgz/.gz/.rar) is dispatched to
    archive_ingest.ingest_archive() instead of read directly -- see that
    module's docstring for the full design (one Source per file inside
    the archive, and why each archive member's dedup id/source has to be
    rewritten away from its ephemeral temp-extraction path). This check
    is deliberately the very first thing this function does, so
    IngestWorker/AddLogsView (and every other existing caller) need zero
    changes -- they just keep calling ingest_file(path) exactly as
    before; archive handling is entirely internal to this call.
    `on_chunk`/`chunk_size` are passed straight through -- see
    archive_ingest.py's own US-40 update for how it streams per member.

    US-35 (2026-08-19): a `.json` path is offered to
    json_bundle_ingest.try_ingest_json_bundle() next -- see that module's
    docstring for the full design (a JSON object mapping vendor/source
    names to arrays of raw log-line strings, e.g. Gal's real
    complex_network_logs.json, gets one Source per top-level key, each
    run through this same ingest_file() pipeline). That function returns
    None for any `.json` file that doesn't have exactly this shape (not
    an error -- just "not a bundle"), in which case this falls straight
    through to the ordinary single-file text path below exactly as
    before this module existed, so no other .json file's behavior
    changes.

    US-82 (2026-09-03): right after the JSON-bundle check above, a `.json`
    path is next offered to honeypot_ingest.try_ingest_honeypot_ndjson() --
    same "returns None if it isn't a real match" contract. A real MongoDB-
    extended-JSON NDJSON export (one JSON object per physical line, e.g.
    Gal's real honeypot.json -- an hpfeeds-based honeypot network's 6
    real event channels) gets one Source per real `channel` value, each
    run through this same ingest_file() pipeline. try_ingest_json_bundle()
    always sees the file first and correctly declines it (NDJSON isn't a
    single parseable JSON document), so the two checks never compete for
    the same file. See honeypot_ingest.py's own docstring for the full
    design, including the real per-channel field breakdown.

    US-38 (2026-08-19): a `.csv` path is offered to
    csv_bundle_ingest.try_ingest_csv_bundle() next, same reasoning and
    same "returns None if it isn't a real bundle" contract -- a
    two-column "Vendor,<message>" CSV (e.g. Gal's real
    complex_network_logs.csv) gets one Source per distinct Vendor value,
    each run through this same ingest_file() pipeline. See that module's
    docstring for the full design, including the real disclosed
    edge cases in Gal's own sample data.

    Resume support (2026-08-29, see search_service.py's
    resume_checkpoint()/record_resume_checkpoint() for the full
    root-cause writeup): `on_checkpoint(byte_offset, line_number,
    stored_in_chunk)`, if given, is called right after each `on_chunk()`
    call in STREAMING mode ONLY, with the exact position right after the
    last fully-closed logical record in that chunk -- always a safe
    place a LATER call could resume reading from (see
    _ingest_file_streaming()'s own comment for why this holds regardless
    of single-line vs. multi-line-grouped formats). `start_byte_offset`/
    `start_line_number`, if non-zero, seek the file to that position
    before reading anything, with the line-number counter starting from
    `start_line_number` instead of 0 -- the caller is responsible for
    only ever passing a non-zero value when it has already confirmed
    (via an exact, unchanged size+mtime match) that this is genuinely
    resuming a previous, interrupted read of the SAME file content, never
    a guess. Deliberately NOT threaded into the archive/JSON-bundle/
    CSV-bundle dispatches above -- resume is scoped to plain single-file
    text ingestion only, where Gal's own real incidents (HDFS.log,
    conn.log) actually happened; every other path keeps today's existing
    "unchanged -> skip entirely via file_fingerprint(), anything else ->
    full reparse from 0" behavior, completely unaffected by any of this."""
    # Local imports to avoid circular imports (archive_ingest.py,
    # json_bundle_ingest.py, and csv_bundle_ingest.py all import
    # ingest_file from this module for each extracted member).
    from logscan_desktop_app.archive_ingest import is_archive_path, ingest_archive
    from logscan_desktop_app.json_bundle_ingest import try_ingest_json_bundle
    from logscan_desktop_app.honeypot_ingest import try_ingest_honeypot_ndjson
    from logscan_desktop_app.csv_bundle_ingest import try_ingest_csv_bundle

    if is_archive_path(path):
        return ingest_archive(
            path, on_progress=on_progress, should_cancel=should_cancel, on_chunk=on_chunk, chunk_size=chunk_size
        )

    bundle_result = try_ingest_json_bundle(
        path, on_progress=on_progress, should_cancel=should_cancel, on_chunk=on_chunk, chunk_size=chunk_size
    )
    if bundle_result is not None:
        return bundle_result

    honeypot_result = try_ingest_honeypot_ndjson(
        path, on_progress=on_progress, should_cancel=should_cancel, on_chunk=on_chunk, chunk_size=chunk_size
    )
    if honeypot_result is not None:
        return honeypot_result

    csv_bundle_result = try_ingest_csv_bundle(
        path, on_progress=on_progress, should_cancel=should_cancel, on_chunk=on_chunk, chunk_size=chunk_size
    )
    if csv_bundle_result is not None:
        return csv_bundle_result

    # US-29 follow-up (2026-08-31): deliberately AFTER the archive/JSON-
    # bundle/CSV-bundle checks above (a real .zip/.tar.gz's own compressed
    # bytes routinely contain NUL bytes too -- checking binary-ness first
    # would wrongly skip real, supported archives instead of routing them
    # to ingest_archive() as before) but BEFORE the ordinary text-reading
    # path below, so a genuinely binary file (confirmed real case:
    # HDFS.npz, a numpy .npz archive) never reaches the line-by-line
    # watcher that would otherwise force-decode it into garbled pseudo-log
    # text. See _looks_like_binary_content()'s own comment for the full
    # real-evidence root-cause writeup.
    if _looks_like_binary_content(path):
        return IngestResult(
            file_path=path,
            error=(
                "This file looks like binary content, not a text log file "
                "(a NUL byte was found near the start of the file) -- "
                "skipped rather than importing it as garbled text."
            ),
        )

    # US-78 (2026-09-02): deliberately AFTER the binary check above (same
    # ordering discipline -- a genuinely binary file should get the
    # binary message, not a confusing domain-list one) but still BEFORE
    # the ordinary text-reading path, so a plain domain-list file (real
    # case: zeus_dga_domains.log, a Zeus/GameOver Zeus DGA threat-intel
    # wordlist) never reaches the line-by-line watcher/normalizer that
    # would otherwise fabricate a timestamp and UNKNOWN severity for
    # every one of its lines. See _looks_like_domain_list_content()'s own
    # comment for the full real-evidence writeup and Gal's exact
    # instruction ("if its not logs please don't parse it and skipp this
    # file with message to the user").
    if _looks_like_domain_list_content(path):
        return IngestResult(
            file_path=path,
            error=(
                "This file looks like a plain list of domain names (e.g. a "
                "threat-intel wordlist), not a log file with timestamped "
                "events -- skipped rather than importing every domain as an "
                "UNKNOWN-severity log line."
            ),
        )

    if on_chunk is not None:
        return _ingest_file_streaming(
            path,
            on_progress=on_progress,
            should_cancel=should_cancel,
            on_chunk=on_chunk,
            chunk_size=chunk_size,
            on_checkpoint=on_checkpoint,
            start_byte_offset=start_byte_offset,
            start_line_number=start_line_number,
        )

    events = []
    warnings: List[str] = []

    def _on_line(event) -> None:
        events.append(event)
        n = len(events)
        if n % _PROGRESS_EVERY == 0:
            if on_progress is not None:
                on_progress("reading", n)
            if should_cancel is not None and should_cancel():
                raise IngestCancelled()

    watcher = FileWatcher(on_line=_on_line, on_warning=lambda _path, msg: warnings.append(msg))
    try:
        source_id = watcher.add_source(path)
    except FileWatcherError as exc:
        return IngestResult(file_path=path, error=str(exc))

    try:
        watcher.ingest_once(source_id)
    except IngestCancelled:
        return IngestResult(file_path=path, warnings=warnings, cancelled=True)

    if not events:
        # Either genuinely empty, or add_source couldn't open it and logged
        # a warning instead of raising -- surface the warning as the error
        # so AddLogsView can tell "empty file" apart from "0 records, fine".
        error = warnings[-1] if warnings else ""
        return IngestResult(file_path=path, warnings=warnings, error=error)

    if on_progress is not None:
        on_progress("reading", len(events))

    normalizer = Normalizer()
    records: List[NormalizedLogRecord] = []
    try:
        for i, logical_record in enumerate(group_into_records(events), start=1):
            records.append(normalizer.normalize(logical_record))
            if i % _PROGRESS_EVERY == 0:
                if on_progress is not None:
                    on_progress("parsing", i)
                if should_cancel is not None and should_cancel():
                    raise IngestCancelled()
    except IngestCancelled:
        return IngestResult(file_path=path, warnings=warnings, cancelled=True)

    if on_progress is not None:
        on_progress("parsing", len(records))

    # Added 2026-08-18, AC per Gal: he added two real files
    # (abnormal_label.txt, anomaly_labels.txt) that aren't logs at all --
    # they're plain-text ground-truth/label documentation shipped alongside
    # a Hadoop/OpenStack log dataset (e.g. "Machine down: + application_...")
    # with no timestamp or severity anywhere in them. LogScan happily
    # ingested them anyway (nothing crashes -- every line just becomes its
    # own standalone "unrecognized" record, per parser_layer.py's existing
    # design), but every row then showed a misleading severity=UNKNOWN in
    # Log Explorer, indistinguishable from a real log this app just failed
    # to parse. Gal's own call when asked "leave them out" vs. "flag them
    # distinctly in the UI": flag them.
    #
    # Detection is deliberately the strongest possible signal, not a
    # heuristic score: only when EVERY SINGLE record from this file failed
    # to match any real LOG_FORMATS pattern (format == "unrecognized" for
    # 100% of records, not just "mostly") is the whole file tagged
    # "reference_file". A real log that's mostly parsed correctly but has
    # a few stray unrecognized lines (a common, normal thing -- see every
    # format fix's own "N of M lines matched" writeup in README.md) must
    # never trip this, so an all-or-nothing check is the safe choice.
    # Tagging every record (not the file/source as a whole) reuses the
    # exact same KNOWN_TAGS/tag-filter machinery search_service.py and
    # explorer_view.py already have for "unrecognized"/"multiline"/
    # "timestamp_fallback" -- no new schema, no new filter UI plumbing,
    # just one more entry in an existing list (see search_service.py's
    # KNOWN_TAGS and explorer_view.py's tag_labels).
    if records and all(r.format == "unrecognized" for r in records):
        for record in records:
            record.tags.append("reference_file")

    return IngestResult(file_path=path, records=records, warnings=warnings, total_count=len(records))


def _ingest_file_streaming(
    path: str,
    on_progress: Optional[Callable[[str, int], None]],
    should_cancel: Optional[Callable[[], bool]],
    on_chunk: Callable[[List[NormalizedLogRecord]], None],
    chunk_size: int,
    on_checkpoint: Optional[Callable[[int, int, int], None]] = None,
    start_byte_offset: int = 0,
    start_line_number: int = 0,
) -> IngestResult:
    """US-40 (2026-08-19): the streaming counterpart to the body of
    ingest_file() above -- see that function's own docstring for the full
    "why this exists" writeup. Never materializes more than one chunk's
    worth of RawLineEvents/NormalizedLogRecords at a time: each raw line
    is fed directly into a persistent ParserLayer as it's read (instead of
    being collected into a list first), each LogicalRecord it completes is
    normalized immediately and appended to the current chunk, and once
    that chunk reaches `chunk_size`, `on_chunk(chunk)` is called and the
    chunk is discarded before any further reading happens.

    Resume support (2026-08-29): `last_record_end_offset`/
    `last_record_end_line` below track the byte offset/line number right
    after the LAST fully-closed LogicalRecord folded into the chunk
    currently being built -- by construction (ParserLayer.feed() only
    ever returns a record once it's genuinely closed, i.e. the NEXT
    header line already started a fresh one) this is always the position
    where the original, uninterrupted read would be about to read its
    very next raw line, regardless of whether the just-closed record was
    a single physical line or a multi-line group (a Java stack trace,
    etc.) -- a fresh ParserLayer fed starting from exactly that byte,
    with no open record of its own, reproduces the exact same grouping
    decisions the original continuous read would have made from there.
    `on_checkpoint`, if given, is called with this position (plus how
    many records were in the chunk just flushed) right after every
    `on_chunk()` call, including the final, possibly-partial chunk at
    EOF -- see search_service.record_resume_checkpoint()'s own docstring
    for what the caller does with it."""
    warnings: List[str] = []
    normalizer = Normalizer()
    parser_layer = ParserLayer()

    current_chunk: List[NormalizedLogRecord] = []
    total_count = 0
    unrecognized_count = 0
    severity_counts: Dict[str, int] = {}
    first_source: Optional[str] = None
    read_count = 0
    last_record_end_offset = start_byte_offset
    last_record_end_line = start_line_number

    def _flush_chunk() -> None:
        nonlocal current_chunk
        if current_chunk:
            stored_in_chunk = len(current_chunk)
            on_chunk(current_chunk)
            if on_checkpoint is not None:
                on_checkpoint(last_record_end_offset, last_record_end_line, stored_in_chunk)
            current_chunk = []

    def _handle_logical_record(logical_record) -> None:
        nonlocal total_count, unrecognized_count, first_source, last_record_end_offset, last_record_end_line
        normalized = normalizer.normalize(logical_record)
        if first_source is None:
            first_source = normalized.source
        total_count += 1
        if normalized.format == "unrecognized":
            unrecognized_count += 1
        severity_counts[normalized.severity.value] = severity_counts.get(normalized.severity.value, 0) + 1
        current_chunk.append(normalized)
        last_event = (
            logical_record.continuation_events[-1]
            if logical_record.continuation_events
            else logical_record.header_event
        )
        last_record_end_offset = last_event.byte_offset
        last_record_end_line = last_event.line_number
        if len(current_chunk) >= chunk_size:
            _flush_chunk()

    def _on_line(event) -> None:
        nonlocal read_count
        read_count += 1
        logical_record = parser_layer.feed(event)
        if logical_record is not None:
            _handle_logical_record(logical_record)
        if read_count % _PROGRESS_EVERY == 0:
            if on_progress is not None:
                on_progress("processing", total_count)
            if should_cancel is not None and should_cancel():
                raise IngestCancelled()

    watcher = FileWatcher(on_line=_on_line, on_warning=lambda _path, msg: warnings.append(msg))
    try:
        source_id = watcher.add_source(path, start_byte_offset=start_byte_offset, start_line_number=start_line_number)
    except FileWatcherError as exc:
        return IngestResult(file_path=path, error=str(exc))

    try:
        watcher.ingest_once(source_id)
    except IngestCancelled:
        # Real, deliberate behavior difference from the non-streaming
        # path -- see ingest_file()'s own docstring: whatever was already
        # handed to on_chunk() stays stored, it's never rolled back.
        _flush_chunk()
        return IngestResult(
            file_path=path,
            warnings=warnings,
            cancelled=True,
            total_count=total_count,
            _severity_counts=severity_counts,
        )

    if read_count == 0:
        # 2026-08-29: when resuming (start_byte_offset > 0), reading
        # nothing at all is NOT an error -- it means the file was already
        # fully read up to this exact position by a previous, interrupted
        # run, and there's genuinely nothing left after it (the file
        # hasn't grown since). That's a clean, complete success with 0
        # NEW records this call, not "empty/unreadable file" -- the
        # original read_count==0 error path below still applies exactly
        # as before for a true fresh (start_byte_offset == 0) read.
        if start_byte_offset > 0:
            return IngestResult(file_path=path, warnings=warnings, total_count=0)
        error = warnings[-1] if warnings else ""
        return IngestResult(file_path=path, warnings=warnings, error=error)

    # End of file: one logical record may still be open (e.g. a stack
    # trace whose last continuation line was the file's last line) --
    # flush() hands it back so it isn't silently dropped.
    tail = parser_layer.flush()
    if tail is not None:
        _handle_logical_record(tail)
    _flush_chunk()

    if on_progress is not None:
        on_progress("processing", total_count)

    # US-40 counterpart to the non-streaming path's inline reference_file
    # tagging above -- see IngestResult's own docstring for why this has
    # to be reported back instead of applied directly here: by the time
    # end-of-file is reached, every record has already been handed to
    # on_chunk() (and very likely already committed to the database), so
    # there's no in-memory `records` list left to tag. Same all-or-nothing
    # signal as the non-streaming path (100% unrecognized, not "mostly").
    reference_file_sources = []
    if total_count > 0 and unrecognized_count == total_count and first_source is not None:
        reference_file_sources.append(first_source)

    return IngestResult(
        file_path=path,
        warnings=warnings,
        total_count=total_count,
        reference_file_sources=reference_file_sources,
        _severity_counts=severity_counts,
    )


def real_context_lines(file_records: list, index: int, before: int = 150, after: int = 150) -> List[ContextLine]:
    """The real 150-before/150-after surrounding log context (AC per Gal
    2026-08-11, widened from 25/25 to 150/150 per Gal 2026-08-12) for a
    record at `index` within the full list of records parsed from the
    SAME file -- unlike the placeholder version in sample_data.py, this
    is genuinely the other records that were in that file, not generated
    sample text."""
    start = max(0, index - before)
    end = min(len(file_records), index + 1 + after)

    lines: List[ContextLine] = []
    for i in range(start, end):
        record = file_records[i]
        ts = record.timestamp.strftime("%Y-%m-%d %H:%M:%S") if record.timestamp else "unknown"
        lines.append(
            ContextLine(
                timestamp=ts,
                severity=record.severity.value,
                source=record.logger or record.format,
                message=record.message,
                is_target=(i == index),
            )
        )
    return lines
