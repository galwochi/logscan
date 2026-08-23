"""Placeholder/sample data for the US-13 shell views.

US-13's AC2 explicitly asks for a navigation shell that "loads (even
with placeholder data)" -- wiring real ingested data into these views is
later work (US-14: Log Explorer, US-15: Dashboard widgets, US-16:
Alerting). Keeping placeholder data in one small module, rather than
scattered inline in each view, makes it obvious what's real vs. stubbed
and gives US-14/15/16 a single place to swap a real data provider in.

The counts here intentionally match this project's own real error.log
findings (see US-09/US-11 project notes: 107 clustered issues, top
occurrence counts 83/50/20) and the US-12 wireframe's nav badges
(107 issues, 2 alerts), so the shell "feels" like it already reflects
this project's real data even though nothing is wired up yet.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import List

TOTAL_ISSUE_COUNT = 107
ACTIVE_ALERT_COUNT = 2


@dataclass(frozen=True)
class PlaceholderIssue:
    signature: str
    occurrence_count: int
    severity: str
    # Full path to a representative occurrence's source file (AC per Gal
    # 2026-08-11: "add full file path in order to give the user quick link
    # to the full log file"). Placeholder for now, same reasoning as the
    # rest of this module -- US-14 will attach the real per-occurrence path.
    source_path: str = r"C:\LogScan\samples\payment-service.log"


@dataclass(frozen=True)
class PlaceholderAlert:
    description: str
    status: str


@dataclass(frozen=True)
class PlaceholderLogRow:
    timestamp: str
    severity: str
    source: str
    message: str
    # Full path to this row's source file (AC per Gal 2026-08-11, same as
    # PlaceholderIssue.source_path above).
    source_path: str = ""


@dataclass(frozen=True)
class ContextLine:
    """One line of surrounding log context around an error/exception
    (AC per Gal 2026-08-11: "add 25 lines of the trace before and after
    the errors/exception ... to understand what occurred before and
    after"; widened to 150 lines before/after per Gal 2026-08-12).
    `is_target` marks the error/exception line itself, so the UI can
    highlight it inside the 301-line window."""

    timestamp: str
    severity: str
    source: str
    message: str
    is_target: bool = False


TOP_ISSUES: List[PlaceholderIssue] = [
    PlaceholderIssue("java.lang.Exception", 83, "ERROR"),
    PlaceholderIssue("com.tikalknowledge.openframe.exception.SystemException", 50, "ERROR"),
    PlaceholderIssue("com.tikalknowledge.openframe.exception.ValidationException", 20, "ERROR"),
]

ACTIVE_ALERTS: List[PlaceholderAlert] = [
    PlaceholderAlert("Error volume spike -- payment-service (3.2x baseline)", "Triggered"),
    PlaceholderAlert("New error type seen -- SystemException", "Acknowledged"),
]

SAMPLE_LOG_ROWS: List[PlaceholderLogRow] = [
    PlaceholderLogRow(
        "2026-08-11 09:14:02", "ERROR", "payment-service", "java.lang.Exception: timeout calling gateway",
        source_path=r"C:\LogScan\samples\payment-service.log",
    ),
    PlaceholderLogRow(
        "2026-08-11 09:13:58", "WARN", "payment-service", "retrying request, attempt 2/3",
        source_path=r"C:\LogScan\samples\payment-service.log",
    ),
    PlaceholderLogRow(
        "2026-08-11 09:12:41", "INFO", "auth-service", "user session refreshed",
        source_path=r"C:\LogScan\samples\auth-service.log",
    ),
]


def sample_stack_trace(header: str, occurrence_count: int = None) -> str:
    """A realistic multi-line trace for the expandable stack-trace panel
    (AC per Gal 2026-08-11: exception/error stack traces need to be
    expandable to show more lines). Same frames as the US-12 wireframe's
    renderStackTrace() sample data, so the real app and the wireframe agree
    on what "a stack trace" looks like here.
    """
    tail = (
        f"\t... {occurrence_count - 1} more (normalized, US-09 clustering)"
        if occurrence_count
        else "\t... 9 more"
    )
    return "\n".join(
        [
            header,
            "\tat com.skybox.view.agent.agenlet.CollectorAgenlet.work(CollectorAgenlet.java:214)",
            "\tat com.skybox.view.agent.agenlet.CollectorAgenlet.connect(CollectorAgenlet.java:187)",
            "\tat com.skybox.view.agent.transport.TcpTransport.open(TcpTransport.java:92)",
            "\tat com.skybox.view.agent.transport.TcpTransport.send(TcpTransport.java:58)",
            "\tat com.skybox.view.agent.AgentRunner.dispatch(AgentRunner.java:143)",
            "\tat com.skybox.view.agent.AgentRunner.run(AgentRunner.java:76)",
            "\tat java.util.concurrent.ThreadPoolExecutor.runWorker(ThreadPoolExecutor.java:1149)",
            "\tat java.util.concurrent.ThreadPoolExecutor$Worker.run(ThreadPoolExecutor.java:642)",
            "\tat java.lang.Thread.run(Thread.java:844)",
            tail,
        ]
    )


# Rotating templates for the "surrounding log context" placeholder --
# mostly routine INFO/DEBUG activity with the occasional WARN, so the
# error/exception line stands out visually once highlighted. US-14 will
# replace this with the real N rows immediately before/after the record
# in logscan_storage, ordered by timestamp.
_BEFORE_TEMPLATES = [
    ("INFO", "auth-service", "session token validated for user 88213"),
    ("INFO", "payment-service", "connection pool acquired (size=12)"),
    ("DEBUG", "payment-service", "request received: POST /v2/payments/charge"),
    ("DEBUG", "payment-service", "request payload validated"),
    ("INFO", "payment-service", "calling downstream gateway (attempt 1/3)"),
    ("WARN", "payment-service", "gateway response slow (1.8s)"),
    ("INFO", "payment-service", "retrying request, attempt 2/3"),
    ("DEBUG", "payment-service", "connection reused from pool"),
]

_AFTER_TEMPLATES = [
    ("ERROR", "payment-service", "marking transaction txn_88213 as failed"),
    ("WARN", "payment-service", "circuit breaker opened for gateway"),
    ("INFO", "payment-service", "returning 502 to caller"),
    ("INFO", "notification-service", "queued failure alert for on-call"),
    ("DEBUG", "payment-service", "connection released back to pool"),
    ("INFO", "auth-service", "session token validated for user 41029"),
    ("INFO", "payment-service", "request received: POST /v2/payments/charge"),
]


def sample_context_lines(
    error_timestamp: str,
    error_severity: str,
    error_source: str,
    error_message: str,
    before: int = 150,
    after: int = 150,
) -> List[ContextLine]:
    """150 lines before + the error/exception itself + 150 lines after, all
    from the same log stream (AC per Gal 2026-08-11, widened from 25/25 to
    150/150 per Gal 2026-08-12). Placeholder data for now -- same reasoning
    as `sample_stack_trace` -- US-14 will swap this for the real
    surrounding rows once the Log Explorer is wired to `logscan_storage`.
    """
    try:
        anchor = datetime.strptime(error_timestamp, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        anchor = datetime(2026, 8, 11, 9, 14, 2)

    lines: List[ContextLine] = []
    for i in range(before, 0, -1):
        severity, source, message = _BEFORE_TEMPLATES[(before - i) % len(_BEFORE_TEMPLATES)]
        ts = anchor - timedelta(seconds=i * 2)
        lines.append(ContextLine(ts.strftime("%Y-%m-%d %H:%M:%S"), severity, source, message))

    lines.append(ContextLine(error_timestamp, error_severity, error_source, error_message, is_target=True))

    for i in range(1, after + 1):
        severity, source, message = _AFTER_TEMPLATES[(i - 1) % len(_AFTER_TEMPLATES)]
        ts = anchor + timedelta(seconds=i * 2)
        lines.append(ContextLine(ts.strftime("%Y-%m-%d %H:%M:%S"), severity, source, message))

    return lines
