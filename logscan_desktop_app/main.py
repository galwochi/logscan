"""Entry point for the LogScan desktop app shell (US-13).

Run via the outer folder's run_app.py (simplest for PyCharm: right-click
run_app.py -> Run), or directly:

    python -m logscan_desktop_app.main

from inside the logscan_desktop_app outer folder (with that folder
marked as a Sources Root, per this project's established package
layout -- see the dev-environment project notes).
"""

import sys

from PySide6.QtWidgets import QApplication

from logscan_desktop_app import __build_date__, __version__
from logscan_desktop_app.app_logging import get_logger, setup_logging
from logscan_desktop_app.main_window import MainWindow

logger = get_logger(__name__)


def run() -> int:
    log_dir = setup_logging()
    # Version logged first, before anything else -- so logscan.log itself
    # is self-identifying (2026-08-12, see __init__.py's __version__
    # comment for why this matters).
    logger.info("LogScan v%s (built %s) starting (log folder: %s)", __version__, __build_date__, log_dir)
    app = QApplication(sys.argv)
    # lazy=True (v4.9.5): Explorer/Issues/Alerts each build with a real
    # synchronous database read, which on a large real database was slow
    # enough to keep the window from appearing at all (Gal's real launch,
    # even after v4.9.4's WAL fix -- see main_window.py's `lazy` docstring
    # for the full writeup). Only the real entry point opts into this --
    # every test still constructs MainWindow() the fully-synchronous way.
    window = MainWindow(lazy=True)
    window.show()
    exit_code = app.exec()
    logger.info("LogScan exiting (code %s)", exit_code)
    return exit_code


if __name__ == "__main__":
    sys.exit(run())
