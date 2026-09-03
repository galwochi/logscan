"""Background-thread runner for Alert Center's Acknowledge/Resolve
button actions (2026-08-19). Root-caused from a real crash in Gal's own
`logscan.log`, then generalized per his direct instruction: "we need to
fix this issue. UI shouldn't freeze in any state."

Real evidence, not a guess. Gal reported "UI freezing while import log
save the results from raw logs" and sent a fresh `logscan.log` excerpt.
It showed a background connection's WAL-checkpoint retry logging "busy"
at 20:16:23, then -- about 4 minutes later, at 20:20:31 -- an UNCAUGHT
exception on `[MainThread]`:

    File "alerts_view.py", line 359, in _on_acknowledge_clicked
        self._alert_service.acknowledge(alert_id)
    File "alert_service.py", line 185, in acknowledge
        self._conn.execute("UPDATE alerts SET status=?, ...")
    sqlite3.OperationalError: database is locked

Root cause: `AlertsView._on_acknowledge_clicked()`/`_on_resolve_clicked()`
called `AlertService.acknowledge()`/`.resolve()` directly, on the
main/UI thread, against the SAME shared connection every other
main-thread read in this app uses (`search_service.store.connection`).
Every other real DB-touching action in this app already learned this
lesson and runs on its own background `QThread` with its own fresh
connection (see `alerts_evaluate_worker.py`, `dashboard_rebuild_worker.
py`, `ranked_issues_worker.py`, `distinct_sources_worker.py`,
`search_worker.py`, `context_lines_worker.py`) -- these two button
clicks were the one remaining spot that still ran a real SQLite WRITE
synchronously on the main thread.

Why that froze the whole window, not just "was a bit slow": `connect()`
opens every connection with `timeout=_BUSY_TIMEOUT_SECONDS` (300.0s, see
schema.py) so a contended write retries automatically instead of
failing fast -- correct and safe for a BACKGROUND thread (the UI stays
responsive no matter how long the wait is), but when the call blocked
inside that wait is running on the MAIN thread, "the thread waiting"
IS the whole Qt event loop: no repaint, no other click, nothing, for as
long as the wait lasts -- up to the full 5 minutes, exactly matching the
~4-minute gap in Gal's log before the uncaught exception finally fired.

Same fix shape as every other worker in this project: run the actual
write on its own QThread, with its own fresh connection (never reusing
AlertsView's UI-thread connection -- sqlite3 connections are not safe
to share across threads), and let the UI thread pump events (via a
nested QEventLoop, the same pattern `_fetch_live_evaluation()` in
alerts_view.py already used for `evaluate()`) while it waits -- so even
a multi-minute lock wait no longer freezes the window, it just takes
that long to visually confirm.

Addendum, 2026-08-19, same day: while fixing the above, disclosed to Gal
(not part of the evidenced crash, but the identical theoretical risk) --
`alert_rules_dialog.py`'s `AlertRulesDialog._on_add()`/`_on_edit()`/
`_on_delete()` called `AlertService.add_rule()`/`.update_rule()`/
`.delete_rule()` the same synchronous, main-thread way acknowledge()/
resolve() used to, against the same shared UI-thread connection. Rule
management is a much rarer action than acknowledging/resolving alerts,
so this wasn't part of the original crash evidence, but per Gal's own
instruction -- "UI shouldn't freeze in any state" -- it carries the exact
same freeze risk and gets the exact same fix here: `AlertRuleActionWorker`
below, used by `AlertRulesDialog` the same way `AlertActionWorker` is
used by `AlertsView`."""

from __future__ import annotations

import sqlite3
import time

from PySide6.QtCore import QThread, Signal

from logscan_desktop_app.alert_service import AlertService
from logscan_desktop_app.app_logging import get_logger
from logscan_desktop_app.detection_service import DetectionService
from logscan_desktop_app.search_service import SearchService

logger = get_logger(__name__)

# The only two AlertService methods this worker is allowed to run --
# deliberately an allowlist, not "any attribute name the caller passes
# in", so a typo'd/unexpected action string fails loudly and immediately
# (ValueError in __init__, on the UI thread, before a thread is even
# started) rather than silently doing nothing or calling something
# unintended via getattr().
_ALLOWED_ACTIONS = ("acknowledge", "resolve")

# 2026-08-20: real evidence from Gal's own logscan.log, captured live
# while testing v4.9.41 -- clicking Acknowledge/Resolve in Alert Center
# repeatedly failed with an IMMEDIATE (well under 1s)
# `sqlite3.OperationalError: database is locked`, while a real, very
# large import (tg_snort_full.7z, 3,003,670 records) was still storing
# in the background:
#
#   2026-08-20 16:00:29 ERROR AlertActionWorker: background acknowledge(21) failed
#   sqlite3.OperationalError: database is locked
#   (repeated at 16:00:41, 16:00:56, 16:01:08 x2, 16:04:02 -- never once succeeded)
#
# Two things confirmed directly from that same log, not guessed: (1) no
# `add_records: stored ...` line ever appeared for tg_snort_full.7z in
# the whole window -- its store phase (still, in v4.9.41, ONE
# transaction with a single commit at the very end -- exactly the
# architecture problem US-40/v4.9.46 replaced with per-chunk commits,
# not yet on Gal's machine at the time of this report) was genuinely
# still open, holding the write lock, the entire time; (2) dozens of
# OTHER connections were simultaneously retrying their own startup
# WAL-checkpoint attempts (schema.py's checkpoint_wal_truncate_with_retry(),
# triggered by ordinary navigation -- every tab switch opens a fresh
# connection) during the exact same window, piling up real contention on
# top of the store transaction.
#
# Verified empirically (a standalone two-connection repro, one holding
# an open write transaction while another writes with the same
# timeout=300.0 this project's connect() already sets) that ordinary
# SQLITE_BUSY contention on its own DOES wait/retry patiently via that
# timeout, exactly as connect()'s own docstring says it should -- so the
# instant failures in Gal's real log are not explained by that
# mechanism alone, and relying only on the connection's built-in
# busy-wait is demonstrably not enough here. Same reasoning schema.py's
# checkpoint_wal_truncate_with_retry() already established for the exact
# same class of problem (v4.9.35): don't trust a single attempt (or an
# assumption about how patiently SQLite will wait) -- add an explicit,
# bounded outer retry around the real write, and if it's still
# contended after that, say so clearly instead of failing silently.
#
# This retry is deliberately short (10 attempts x 0.5s = 5s of budget,
# the same order of magnitude as the checkpoint retry's own proven
# window) -- it's meant to ride out a brief contention blip (like one of
# the concurrent checkpoint attempts above), not to sit and wait out an
# hour-long store transaction. If the underlying store transaction is
# still the real blocker after that budget, the caller (AlertsView)
# needs to know and tell the user, not spin silently.
_LOCK_RETRY_ATTEMPTS = 10
_LOCK_RETRY_DELAY_SECONDS = 0.5


def _is_lock_contention(exc: BaseException) -> bool:
    return isinstance(exc, sqlite3.OperationalError) and (
        "locked" in str(exc).lower() or "busy" in str(exc).lower()
    )


def _run_with_lock_retry(action_label: str, fn) -> None:
    """Calls `fn()`, retrying up to `_LOCK_RETRY_ATTEMPTS` times ONLY on a
    lock/busy `sqlite3.OperationalError` (see the module comment above
    for the real evidence this is built from). Any other exception, or a
    lock error on the final attempt, propagates immediately."""
    for attempt in range(1, _LOCK_RETRY_ATTEMPTS + 1):
        try:
            fn()
            return
        except Exception as exc:
            if not _is_lock_contention(exc) or attempt == _LOCK_RETRY_ATTEMPTS:
                raise
            logger.warning(
                "%s: hit lock contention on attempt %d/%d -- retrying in %.1fs",
                action_label, attempt, _LOCK_RETRY_ATTEMPTS, _LOCK_RETRY_DELAY_SECONDS,
            )
            time.sleep(_LOCK_RETRY_DELAY_SECONDS)


class AlertActionWorker(QThread):
    """Runs ONE `AlertService.acknowledge(alert_id)` or
    `.resolve(alert_id)` call on a background thread, against its own
    fresh connection -- mirrors `AlertsEvaluateWorker`'s own
    "cannot reuse AlertsView's existing alert_service/search_service,
    both of which belong to the UI thread" reasoning exactly."""

    finished_ok = Signal()
    error = Signal(str)

    def __init__(self, db_path: str, action: str, alert_id: int, parent=None) -> None:
        super().__init__(parent)
        if action not in _ALLOWED_ACTIONS:
            raise ValueError(f"Unknown AlertActionWorker action: {action!r} (expected one of {_ALLOWED_ACTIONS})")
        self._db_path = db_path
        self._action = action
        self._alert_id = alert_id

    def run(self) -> None:  # noqa: D102 -- QThread override, no docstring needed
        search_service = None
        try:
            # check_wal_bloat=False added 2026-08-24 (US-40 part 4). This
            # worker opens a brand-new connection for exactly one
            # Acknowledge/Resolve click, then closes it -- the same
            # "opened-and-closed-every-UI-action" shape v4.9.68 already
            # fixed for search_worker.py/context_lines_worker.py/
            # distinct_sources_worker.py/ranked_issues_worker.py, just
            # missed here at the time. Caught live in Gal's own
            # logscan.log: a "connect: startup WAL checkpoint starting"
            # line from this worker's connection landed at the same
            # moment as add_records()'s own post-insert checkpoint,
            # producing a real "WAL checkpoint busy on attempt N/10 --
            # retrying" storm (7 attempts) that stretched one checkpoint
            # from its usual 0.003-0.024s to 3.051s. See
            # schema.connect()'s own docstring for the full mechanism.
            search_service = SearchService(db_path=self._db_path, check_wal_bloat=False)
            detection_service = DetectionService(search_service)
            alert_service = AlertService(search_service, detection_service)
            _run_with_lock_retry(
                f"AlertActionWorker: {self._action}({self._alert_id})",
                lambda: getattr(alert_service, self._action)(self._alert_id),
            )
        except Exception as exc:
            logger.exception(
                "AlertActionWorker: background %s(%d) failed", self._action, self._alert_id
            )
            if _is_lock_contention(exc):
                # Distinguishable from a generic failure -- AlertsView
                # uses this to show a specific, honest "still busy, try
                # again shortly" message instead of a raw error string.
                self.error.emit(
                    f"database still locked after {_LOCK_RETRY_ATTEMPTS} retries "
                    f"({_LOCK_RETRY_ATTEMPTS * _LOCK_RETRY_DELAY_SECONDS:.0f}s) -- {exc}"
                )
            else:
                self.error.emit(str(exc))
            return
        finally:
            if search_service is not None:
                search_service.close()
        logger.info(
            "AlertActionWorker: %s(%d) completed (background thread)", self._action, self._alert_id
        )
        self.finished_ok.emit()


# Same allowlist reasoning as _ALLOWED_ACTIONS above: a deliberate list,
# not "any attribute name the caller passes in".
_ALLOWED_RULE_ACTIONS = ("add_rule", "update_rule", "delete_rule")


class AlertRuleActionWorker(QThread):
    """Runs ONE `AlertService.add_rule(rule)` / `.update_rule(rule)` /
    `.delete_rule(rule_id)` call on a background thread, against its own
    fresh connection -- same reasoning and same pattern as
    `AlertActionWorker` above, just for rule management instead of
    alert acknowledge/resolve.

    `payload` is an `AlertRule` for add_rule/update_rule, or a plain
    `int` rule id for delete_rule -- whichever type the target
    `AlertService` method itself expects, passed straight through via
    `getattr(alert_service, action)(payload)`. For add_rule specifically,
    `AlertService.add_rule()` mutates the passed-in `AlertRule` in place
    (sets its real database-assigned `.id`) -- since `payload` is handed
    to this thread before `start()` and only read again after `wait()`
    joins it, that mutation is safe to observe from the caller afterward
    with no extra locking (the QThread join is itself the happens-before
    edge), though today's caller (AlertRulesDialog) doesn't actually need
    it -- it just re-reads the full rule list from the UI thread after
    the worker completes."""

    finished_ok = Signal()
    error = Signal(str)

    def __init__(self, db_path: str, action: str, payload, parent=None) -> None:
        super().__init__(parent)
        if action not in _ALLOWED_RULE_ACTIONS:
            raise ValueError(
                f"Unknown AlertRuleActionWorker action: {action!r} (expected one of {_ALLOWED_RULE_ACTIONS})"
            )
        self._db_path = db_path
        self._action = action
        self._payload = payload

    def run(self) -> None:  # noqa: D102 -- QThread override, no docstring needed
        search_service = None
        try:
            # check_wal_bloat=False added 2026-08-24 -- same fix as
            # AlertActionWorker.run() above, same reasoning (see that
            # method's own comment for the live logscan.log evidence).
            search_service = SearchService(db_path=self._db_path, check_wal_bloat=False)
            detection_service = DetectionService(search_service)
            alert_service = AlertService(search_service, detection_service)
            # 2026-08-20: same lock-retry treatment as AlertActionWorker
            # above, for the same reason -- this worker opens a fresh
            # connection and writes exactly the same way, so it carries
            # the identical, now-evidenced risk even though the reported
            # crash happened to be an Acknowledge click rather than a
            # rule edit.
            _run_with_lock_retry(
                f"AlertRuleActionWorker: {self._action}",
                lambda: getattr(alert_service, self._action)(self._payload),
            )
        except Exception as exc:
            logger.exception("AlertRuleActionWorker: background %s failed", self._action)
            if _is_lock_contention(exc):
                self.error.emit(
                    f"database still locked after {_LOCK_RETRY_ATTEMPTS} retries "
                    f"({_LOCK_RETRY_ATTEMPTS * _LOCK_RETRY_DELAY_SECONDS:.0f}s) -- {exc}"
                )
            else:
                self.error.emit(str(exc))
            return
        finally:
            if search_service is not None:
                search_service.close()
        logger.info("AlertRuleActionWorker: %s completed (background thread)", self._action)
        self.finished_ok.emit()
