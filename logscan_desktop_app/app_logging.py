"""App-level diagnostic logging (added 2026-08-12, per Gal: "can you add ui
logs folder in order to debug such issues in UI?" -- asked right after
reporting the second "Not Responding" freeze on a 51MB file).

Until now, diagnosing a freeze meant Gal describing what the screen said
(or sending a screenshot) and guessing from there. This module gives
LogScan its own log file -- every run appends timestamped lines for the
things that matter for exactly this class of bug: when a file starts/
finishes ingesting, how many records, how long each stage took, when
something was cancelled, and the full traceback of anything that raises
(including crashes Qt itself would otherwise swallow silently). Next time
something looks stuck, the fix is "open the logs folder, attach
logscan.log" instead of a screenshot + guesswork.

Where the log lives: `~/.logscan/logs/logscan.log` (next to the database
`default_db_path()` already puts at `~/.logscan/logscan.db` -- same
dotfile folder, its own `logs/` subfolder). Rotates at 2MB, keeps 5 old
files (`logscan.log.1` ... `.5`), so it can't grow without bound across
many app runs but always has recent history.

Usage: `setup_logging()` is called exactly once, at app startup
(`main.py`), before `MainWindow` is constructed. Every other module gets
its own logger with `get_logger(__name__)` and just logs normally --
nothing else needs to know where the file lives or how it's configured.

Kept Qt-free on purpose (same reasoning as search_service.py): this module
is plain stdlib `logging`, so it's usable and testable without a
QApplication.
"""

from __future__ import annotations

import logging
import logging.handlers
import sys
from pathlib import Path
from typing import Optional

_LOGGER_NAME = "logscan"
_MAX_BYTES = 2 * 1024 * 1024  # 2MB per file
_BACKUP_COUNT = 5

_configured = False


def default_log_dir() -> Path:
    """Where log files live when the caller doesn't override it -- a
    `logs/` subfolder next to the database (see search_service's
    default_db_path()). Not OS-specific (e.g. QStandardPaths) for the same
    reason default_db_path() isn't: keeps this module Qt-free."""
    return Path.home() / ".logscan" / "logs"


def setup_logging(log_dir: Optional[Path] = None, level: int = logging.INFO) -> Path:
    """Configures the app's root "logscan" logger with a rotating file
    handler (and, if a real terminal is attached, a console handler too --
    handy when running via `python run_app.py` from a terminal). Also
    installs a `sys.excepthook` that logs any uncaught exception's full
    traceback before the default hook runs, so a crash still leaves a
    record even if the app closes immediately after.

    Safe to call more than once (e.g. accidentally from a test) -- only
    the first call actually attaches handlers; later calls are a no-op
    that just returns the same directory, so repeated calls never produce
    duplicate log lines or pile up file handles.

    Returns the directory the log file was created in, so callers (e.g.
    the "Open Logs Folder" button in the topbar) know where to point the
    OS file browser without importing this module's internals.
    """
    global _configured

    directory = log_dir or default_log_dir()
    directory.mkdir(parents=True, exist_ok=True)

    if _configured:
        return directory

    logger = logging.getLogger(_LOGGER_NAME)
    logger.setLevel(level)

    file_handler = logging.handlers.RotatingFileHandler(
        directory / "logscan.log",
        maxBytes=_MAX_BYTES,
        backupCount=_BACKUP_COUNT,
        encoding="utf-8",
    )
    formatter = logging.Formatter(
        fmt="%(asctime)s %(levelname)-7s [%(threadName)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    if sys.stderr is not None and getattr(sys.stderr, "isatty", lambda: False)():
        console_handler = logging.StreamHandler(sys.stderr)
        console_handler.setFormatter(formatter)
        console_handler.setLevel(logging.WARNING)
        logger.addHandler(console_handler)

    def _log_uncaught_exception(exc_type, exc_value, exc_tb):
        logger.critical("Uncaught exception -- app may be about to crash", exc_info=(exc_type, exc_value, exc_tb))
        sys.__excepthook__(exc_type, exc_value, exc_tb)

    sys.excepthook = _log_uncaught_exception

    logger.info("LogScan logging started -- writing to %s", directory / "logscan.log")
    _configured = True
    return directory


def get_logger(name: str) -> logging.Logger:
    """Child logger for a module, e.g. get_logger(__name__). Works even
    before setup_logging() has run (messages just aren't written to the
    file yet, matching normal Python logging behavior) -- so modules can
    module-level `logger = get_logger(__name__)` unconditionally."""
    return logging.getLogger(_LOGGER_NAME).getChild(name)
