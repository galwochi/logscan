"""LogScan desktop application shell (US-13).

A PySide6 (Qt for Python) desktop app shell providing the four-view
navigation frame -- Overview Dashboard / Log Explorer / Issues / Alert
Center -- approved in US-12's wireframes. This package is the "shell":
it wires up navigation and lays out each view with placeholder data.
Wiring the views to real ingested data is later work (US-14/15/16).
"""

# Added 2026-08-12, after a bug report's traceback showed line numbers and
# code (`insert_many`'s old one-commit-per-row loop, `_on_worker_finished`'s
# old unchunked `add_records` call) that no longer exist in the delivered
# fixes for those exact freezes -- strong evidence Gal was running a stale
# copy of this app, not the build actually being sent to him, with no way
# for either of us to tell just from what was on screen. This string is
# now shown in the window title AND the status bar (see main_window.py) so
# any future screenshot or bug report makes the running build unambiguous
# at a glance. Bump this on every delivered zip.
__version__ = "4.9.157"
__build_date__ = "2026-09-09"

from logscan_desktop_app.main_window import MainWindow

__all__ = ["MainWindow", "__version__", "__build_date__"]
