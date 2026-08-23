"""Synthetic large-log-file generator for US-18 (performance & load
testing with large log files).

Why this exists: US-18's own backlog entry scopes it as "Gal runs on
real hardware/large files; Claude prepares test scripts/synthetic data
generators" -- this project's real multi-GB evidence (see
ingest_pipeline.py's own docstring: Gal's real conn.log, 2.7GB /
22,694,356 records / 4144.41s to parse under the old non-streaming code)
came from Gal's own real files, which aren't available in this sandbox.
This script produces a large, REALISTIC (not degenerate) log file so
the same load test can be run here (for a sandbox baseline -- see this
project's own repeated, explicit "fast in this project's own dev
sandbox, slow on Gal's real Windows machine" caveat, named at least 5
times across this codebase's own history) and later re-run by Gal
against his own real hardware for the authoritative numbers.

Output shape matches `log4j_style_level_bracket_thread` in
_vendored_parsers.py -- the classic log4j PatternLayout shape
("%d %p [%t] %c: %m%n"), which is ALSO the exact format LogScan's own
logscan.log uses (Python `logging`'s default formatter). Chosen
deliberately over a bare "{ts} {SEVERITY} - {message}" shape: that
simpler shape collides with skybox_level_dash/skybox_timestamp_msg (this
project's Skybox-specific formats), whose LEVEL vocabulary doesn't
include FATAL -- confirmed the hard way while building this generator
(a FATAL-severity synthetic line silently came back severity=UNKNOWN,
format=skybox_timestamp_msg, because that format has no <level> capture
group at all). log4j_style_level_bracket_thread's own real-evidence
comment confirms it supports the full TRACE/DEBUG/INFO/WARNING/WARN/
ERROR/CRITICAL/FATAL vocabulary and was verified against 1,559 real
logscan.log lines, so this generator's output goes through the same
well-understood, already-format-verified path -- nothing new needs to be
taught to the parser, and every severity level this generator emits is
confirmed to round-trip correctly.

Deliberately NOT a degenerate "every line identical" file -- that would
make clustering/detection trivially fast in a way that hides real
scaling behavior. Instead:
  - A realistic severity mix (mostly INFO/DEBUG chatter, a smaller
    steady trickle of WARN, a rarer-but-real stream of ERROR/FATAL) --
    modeled on the "mostly noise, some real problems" shape every real
    log this project has ever ingested from Gal has had.
  - Messages drawn from a template pool with embedded varying IDs/values
    (mirrors normalize_text()'s own <NUM> placeholder rationale in
    cluster.py -- see detection_service.py's US-09 test comments) so
    error messages cluster the way REAL repeated errors do (many
    occurrences of "the same" templated message, not many one-off
    exact-string duplicates), rather than either all-identical (trivial)
    or all-unique (never clusters, also unrealistic).
  - A small fraction of ERROR records get a real multi-line Java-style
    stack trace attached, to exercise the multi-line continuation-line
    parsing path (parser_layer.py's existing rule) at scale too, not
    just single-line parsing.

Usage:
    python generate_synthetic_load.py --out big.log --size-mb 1000
    python generate_synthetic_load.py --out big.log --records 20000000
    python generate_synthetic_load.py --out big.log --size-mb 100 --seed 7

Exactly one of --size-mb / --records is required. --seed defaults to a
fixed value so the same command always produces byte-identical output
(useful for comparing timings across runs) -- pass a different --seed to
get different message content instead.
"""

from __future__ import annotations

import argparse
import random
import sys
from datetime import datetime, timedelta

# Rough shape of a real production service's severity mix -- not derived
# from one specific real Gal file (unlike this project's other numbers),
# but chosen to be recognizably "mostly noise, real problems are the
# minority" the same way every real file this project has ever ingested
# has looked, so the resulting file exercises the SAME clustering/
# ranking/severity-filter code paths a real file would, at realistic
# proportions.
_SEVERITY_WEIGHTS = [
    ("DEBUG", 35),
    ("INFO", 45),
    ("WARN", 12),
    ("ERROR", 7),
    ("FATAL", 1),
]

_SERVICES = [
    "payment-service", "auth-service", "gateway", "inventory-worker",
    "notification-service", "search-indexer", "billing-api", "order-processor",
]

_INFO_TEMPLATES = [
    "request completed in {ms}ms",
    "cache hit for key user:{id}",
    "cache miss for key session:{id}",
    "processed batch of {n} items",
    "health check ok",
    "connection pool size: {n}",
    "scheduled job {job} started",
    "scheduled job {job} finished in {ms}ms",
]

_WARN_TEMPLATES = [
    "retrying request to {svc} (attempt {n})",
    "slow query detected: {ms}ms for user {id}",
    "connection pool near capacity ({n}/50)",
    "deprecated endpoint called: /api/v1/legacy/{id}",
    "rate limit approaching for client {id}",
]

_ERROR_TEMPLATES = [
    "java.lang.Exception: timeout calling {svc} for user {id}",
    "java.lang.NullPointerException: failed to process order {id}",
    "java.sql.SQLException: connection to database lost (attempt {n})",
    "com.example.PaymentException: charge failed for transaction {id}",
    "java.io.IOException: failed to write to disk, retrying (attempt {n})",
]

_FATAL_TEMPLATES = [
    "java.lang.OutOfMemoryError: heap space exhausted",
    "com.example.FatalStartupException: required config missing: {svc}.endpoint",
    "java.lang.StackOverflowError: recursive call in {svc} handler",
]

_STACK_FRAMES = [
    "com.example.{svc}.Handler.process(Handler.java:{n})",
    "com.example.{svc}.Service.call(Service.java:{n})",
    "com.example.core.Dispatcher.dispatch(Dispatcher.java:{n})",
    "java.base/java.util.concurrent.ThreadPoolExecutor.runWorker(ThreadPoolExecutor.java:{n})",
    "java.base/java.lang.Thread.run(Thread.java:{n})",
]

# Roughly this many bytes per rendered line on average (timestamp +
# severity + message + occasional stack trace, amortized) -- used only to
# convert a --size-mb target into an approximate record count up front;
# the script streams and stops once the ACTUAL byte count is reached, so
# this estimate only affects the progress-reporting cadence, never
# correctness of the final file size.
_APPROX_BYTES_PER_LINE = 62


def _weighted_severity(rng: random.Random) -> str:
    total = sum(w for _, w in _SEVERITY_WEIGHTS)
    pick = rng.uniform(0, total)
    upto = 0.0
    for severity, weight in _SEVERITY_WEIGHTS:
        upto += weight
        if pick <= upto:
            return severity
    return _SEVERITY_WEIGHTS[-1][0]


def _render_message(rng: random.Random, severity: str) -> str:
    template_pool = {
        "DEBUG": _INFO_TEMPLATES,
        "INFO": _INFO_TEMPLATES,
        "WARN": _WARN_TEMPLATES,
        "ERROR": _ERROR_TEMPLATES,
        "FATAL": _FATAL_TEMPLATES,
    }[severity]
    template = rng.choice(template_pool)
    return template.format(
        ms=rng.randint(1, 4000),
        id=rng.randint(10000, 99999),
        n=rng.randint(1, 12),
        job=rng.choice(["cleanup", "reindex", "billing-sync", "report-gen"]),
        svc=rng.choice(_SERVICES),
    )


def _maybe_stack_trace(rng: random.Random, severity: str) -> str:
    # Real evidence this matters: this project's own multi-line
    # continuation parsing (Java stack traces, Skybox multi-line dumps --
    # see README's US-47 writeup) is a real, separate code path from
    # single-line records. ~15% of ERROR/FATAL records get a 2-5 frame
    # stack trace so a load test exercises that path at scale too, not
    # just plain single-line throughput.
    if severity not in ("ERROR", "FATAL") or rng.random() > 0.15:
        return ""
    frame_count = rng.randint(2, 5)
    svc = rng.choice(_SERVICES)
    lines = ["\tat " + f.format(svc=svc, n=rng.randint(10, 900)) for f in rng.sample(_STACK_FRAMES, frame_count)]
    return "\n" + "\n".join(lines)


def generate(out_path: str, target_records: int = None, target_bytes: int = None, seed: int = 42) -> dict:
    if (target_records is None) == (target_bytes is None):
        raise ValueError("pass exactly one of target_records / target_bytes")

    rng = random.Random(seed)
    start = datetime(2026, 1, 1, 0, 0, 0)
    # A realistic-ish rate: a few hundred log lines per second of
    # simulated time, so timestamps span a believable multi-day range
    # for a multi-million-line file rather than all landing in the same
    # second (which would make every time-range/histogram test trivial).
    step = timedelta(milliseconds=8)

    written_bytes = 0
    written_records = 0
    severity_counts = {s: 0 for s, _ in _SEVERITY_WEIGHTS}
    report_every = 500_000

    with open(out_path, "w", encoding="utf-8") as f:
        ts = start
        while True:
            if target_records is not None and written_records >= target_records:
                break
            if target_bytes is not None and written_bytes >= target_bytes:
                break

            severity = _weighted_severity(rng)
            svc = rng.choice(_SERVICES)
            message = _render_message(rng, severity)
            stack = _maybe_stack_trace(rng, severity)
            ts_str = ts.strftime("%Y-%m-%d %H:%M:%S,%f")[:-3]
            # log4j_style_level_bracket_thread shape: "TS LEVEL [thread]
            # logger: message" -- see module docstring for why this exact
            # shape was chosen (FATAL support, already format-verified).
            line = f"{ts_str} {severity:<7} [worker-{written_records % 8}] com.example.{svc}.Service: {message}{stack}\n"
            f.write(line)

            written_bytes += len(line.encode("utf-8"))
            written_records += 1
            severity_counts[severity] += 1
            ts += step

            if written_records % report_every == 0:
                print(
                    f"  ... {written_records:,} records / {written_bytes / (1024*1024):.1f}MB written",
                    file=sys.stderr,
                )

    return {
        "records": written_records,
        "bytes": written_bytes,
        "severity_counts": severity_counts,
        "seed": seed,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", required=True, help="Output file path")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--size-mb", type=float, help="Target approximate output size in MB")
    group.add_argument("--records", type=int, help="Target exact record count")
    parser.add_argument("--seed", type=int, default=42, help="RNG seed (default 42, for reproducible output)")
    args = parser.parse_args()

    target_bytes = int(args.size_mb * 1024 * 1024) if args.size_mb else None
    target_records = args.records

    print(f"Generating {args.out} ...", file=sys.stderr)
    stats = generate(args.out, target_records=target_records, target_bytes=target_bytes, seed=args.seed)
    print(
        f"Done: {stats['records']:,} records, {stats['bytes'] / (1024*1024):.1f}MB, "
        f"severity mix {stats['severity_counts']}",
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
