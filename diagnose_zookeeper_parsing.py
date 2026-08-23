"""One-off diagnostic for the v4.9.22 Zookeeper-severity mystery.

Gal's screenshots show real Zookeeper.log rows still reporting
severity=UNKNOWN even after a freshly confirmed v4.9.22 re-ingest (his
own logscan.log proves this was a genuine first-time insert of all
74,380 records under the updated code -- not stale pre-fix data). That
contradicts extensive testing here, which shows the new
zookeeper_dash_level_bracket_context pattern matching 100% of the same
real file's lines.

This script answers the one question that testing here can't: is
Gal's actual Python process loading the exact file we pushed, or some
OTHER copy of _vendored_parsers.py from a different location on disk
(a second checkout, a venv's site-packages, a stale editable install,
etc.)? It imports the real app package exactly like run_app.py does,
prints exactly which file on disk that import resolved to, confirms
whether the new pattern is present and in the right position, and then
feeds it three real lines straight out of Gal's own Zookeeper.log to
show, line by line, which pattern (if any) matches and what severity
results.

Usage (from this project's folder, same Python/venv used to run the app --
same place run_app.py and checkpoint_now.py live):

    python diagnose_zookeeper_parsing.py

Safe to run any time -- read-only, touches no files or database.
"""

import sys
from pathlib import Path

# Make sure this resolves the package the same way run_app.py does, no
# matter what directory this script is invoked from -- insert this
# file's own folder (the project's outer folder) at the front of
# sys.path before importing anything from logscan_desktop_app.
_PROJECT_ROOT = Path(__file__).resolve().parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))


def main() -> int:
    print("Python executable:", sys.executable)
    print("Python version:", sys.version.split()[0])
    print()

    try:
        import logscan_desktop_app
    except Exception as exc:
        print(f"ERROR: could not import logscan_desktop_app: {exc}")
        print("Run this from the project's outer folder (the one containing")
        print("the 'logscan_desktop_app' package folder and run_app.py).")
        return 1

    print("logscan_desktop_app.__version__:", getattr(logscan_desktop_app, "__version__", "<missing>"))
    print("logscan_desktop_app.__build_date__:", getattr(logscan_desktop_app, "__build_date__", "<missing>"))
    print("logscan_desktop_app package loaded from:", logscan_desktop_app.__file__)
    print()

    from logscan_desktop_app._vendored_ingestion import _vendored_parsers

    print("_vendored_parsers loaded from:", _vendored_parsers.__file__)
    print()

    names = [name for name, _pattern in _vendored_parsers.LOG_FORMATS]
    print(f"LOG_FORMATS has {len(names)} patterns, in this order:")
    for i, name in enumerate(names):
        marker = "  <-- NEW in v4.9.22" if name == "zookeeper_dash_level_bracket_context" else ""
        print(f"  [{i:2d}] {name}{marker}")
    print()

    if "zookeeper_dash_level_bracket_context" not in names:
        print("*** THE NEW PATTERN IS NOT PRESENT AT ALL in the loaded module. ***")
        print("This means the file printed above under '_vendored_parsers loaded")
        print("from:' is NOT the file we updated -- there is a second copy of this")
        print("project on disk somewhere that Python is actually importing instead.")
        print("Compare that path against:")
        print(r"  C:\Dev\Claude_Log_Scan_Project\logscan_desktop_app\_vendored_ingestion\_vendored_parsers.py")
        print("If they differ, that's the whole mystery solved.")
        print()

    # Three real lines, verbatim, from Gal's own uploaded Zookeeper.log --
    # exactly the ones his screenshots showed still reporting UNKNOWN.
    test_lines = [
        "2015-08-25 11:23:58,960 - WARN  [LearnerHandler-/10.10.34.11:45441:Leader@576] - First is 0x0",
        "2015-07-29 17:41:41,733 - WARN  [WorkerSender[myid=1]:QuorumCnxManager@368] - Cannot open channel to 2 at election address /10.10.34.12:3888",
        "2015-07-29 19:54:21,146 - ERROR [CommitProcessor:1:NIOServerCnxn@180] - Unexpected Exception: ",
    ]

    print("Testing real Zookeeper.log lines directly against the loaded LOG_FORMATS:")
    for line in test_lines:
        matched_name = None
        matched_groups = None
        for fmt_name, pattern in _vendored_parsers.LOG_FORMATS:
            m = pattern.match(line)
            if m:
                matched_name = fmt_name
                matched_groups = m.groupdict()
                break
        print(f"\n  Line: {line!r}")
        if matched_name is None:
            print("    -> NO PATTERN MATCHED AT ALL (would become format='unrecognized')")
        else:
            print(f"    -> matched pattern: {matched_name!r}")
            print(f"    -> level captured: {matched_groups.get('level')!r}")
            print(f"    -> message captured: {matched_groups.get('message')!r}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
