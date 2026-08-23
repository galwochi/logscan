"""Convenience launcher for Gal's local run/verification (US-13 test step
1: "Gal builds and launches the app locally and confirms it opens
without errors").

In PyCharm: right-click this file -> Run 'run_app'.
From a terminal (with the venv activated, from this outer folder):

    python run_app.py
"""

import sys

from logscan_desktop_app.main import run

if __name__ == "__main__":
    sys.exit(run())
