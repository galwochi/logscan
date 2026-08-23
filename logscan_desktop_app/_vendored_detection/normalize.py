"""Text normalization for error-signature clustering (US-09).

AC1: "Errors clustered by signature (error type + normalized message/stack
trace), ignoring variable data like IDs/timestamps." This module is the
"ignoring variable data" half -- it strips the specific per-occurrence
values (IP addresses, UUIDs, hex addresses, timestamps, bare numbers) that
make two occurrences of the SAME underlying bug look different, while
leaving the structural text that makes two DIFFERENT bugs look different
untouched.

Order matters: more specific patterns (timestamps, UUIDs, IPs, hex) run
before the generic bare-number pattern, so e.g. an IP octet doesn't get
partially eaten by <NUM> before the whole IP is recognized as <IP>.
"""

import re

__all__ = ["normalize_text", "extract_error_type", "normalize_stack_trace"]

_TIMESTAMP_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b")
_UUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_IPV4_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
_HEX_RE = re.compile(r"\b0x[0-9a-fA-F]+\b")
_NUM_RE = re.compile(r"\b\d+\b")
_TRAILING_PUNCT_RE = re.compile(r"[.,;:]+\s*$")

_EXCEPTION_TYPE_LINE_RE = re.compile(r"^\s*(?:Caused by:\s*)?([\w.$]+(?:Exception|Error))\b")
_EXCEPTION_TYPE_ANYWHERE_RE = re.compile(r"\b([\w.$]+(?:Exception|Error))\b")
_FRAME_RE = re.compile(r"^\s*(?:at\s+)?([\w.$<>]+)\(")


def normalize_text(text: str) -> str:
    """Replaces variable-looking tokens with stable placeholders, in order from
    most to least specific, so the result is identical across occurrences of the
    same underlying error that only differ by IDs/timestamps/addresses."""
    if not text:
        return ""
    t = text
    t = _TIMESTAMP_RE.sub("<TS>", t)
    t = _UUID_RE.sub("<UUID>", t)
    t = _IPV4_RE.sub("<IP>", t)
    t = _HEX_RE.sub("<HEX>", t)
    t = _NUM_RE.sub("<NUM>", t)
    # A trailing "." vs "," (or trailing whitespace) is exactly the kind of
    # superficial, non-structural difference that shouldn't fragment an otherwise
    # identical error into its own issue -- found via a real case in this
    # project's error.log (see US-09 notes): one occurrence of an otherwise
    # identical 21-line cluster ended in "skipped." instead of "skipped,".
    t = _TRAILING_PUNCT_RE.sub("", t)
    return t.strip()


def extract_error_type(message: str, stack_trace: str = None) -> str:
    """Best-effort exception/error class name for this record: prefer the stack
    trace's own first line (e.g. "java.io.FileNotFoundException: ...") since
    that's the authoritative type; fall back to scanning the message text (some
    single-line errors mention the exception type inline without a separate
    stack trace, e.g. "...JSchException: Auth cancel")."""
    if stack_trace:
        first_line = stack_trace.split("\n", 1)[0].strip()
        m = _EXCEPTION_TYPE_LINE_RE.match(first_line)
        if m:
            return m.group(1)
    if message:
        m = _EXCEPTION_TYPE_ANYWHERE_RE.search(message)
        if m:
            return m.group(1)
    return None


def normalize_stack_trace(stack_trace: str, max_frames: int = 6) -> str:
    """Reduces a stack trace to a compact, comparable fingerprint: the first
    `max_frames` call-site identifiers (ClassName.method, with file:line and any
    other variable detail stripped) plus any exception-type header lines
    (normalized), in order. "... N more" elision lines are dropped since the
    count is itself variable data. Two occurrences of the same bug at the same
    call site produce identical output even if line numbers shifted or the
    exact per-call argument text differs; two different call sites -- even for
    the same exception class -- produce different output, which is exactly the
    "different bug, same exception type" case clustering needs to keep apart."""
    if not stack_trace:
        return ""
    out = []
    frame_count = 0
    for raw_line in stack_trace.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("..."):
            continue  # "... N more" -- the count is variable, not structural
        frame_match = _FRAME_RE.match(line) if line.startswith("at ") else None
        if frame_match:
            if frame_count < max_frames:
                out.append(frame_match.group(1))
                frame_count += 1
            continue
        # Not a call-site frame -- an exception-type / "Caused by:" header line.
        out.append(normalize_text(line))
    return " | ".join(out)
