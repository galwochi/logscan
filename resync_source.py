"""One-off cleanup tool for the "old data doesn't retroactively get the
new parser fix" gotcha Gal hit with Zookeeper.log after v4.9.22.

**Why this exists:** LogScan computes severity/format/etc. for a record
exactly ONCE, at ingest time (see normalizer.py), and then persists that
result straight into SQLite. Fixing the *parser* (like v4.9.22's new
Zookeeper pattern) only changes what happens for records ingested AFTER
the fix -- it does NOT retroactively repair rows that were already
imported and stored under the old, buggy parsing. Worse: AddLogsView's
"skip unchanged files" optimization (file_fingerprint(), keyed on the
file's exact size+mtime) means simply re-dragging the SAME unchanged
file back in gets silently skipped as "already imported" -- it will NOT
re-parse on its own.

This script deletes a source's existing rows (from both `log_records`
and its `ingested_files` fingerprint) so the next Add Logs of that exact
file is treated as brand new and gets parsed fresh, with today's parser.

**Before running this: close LogScan first.** SQLite's WAL mode allows
one writer at a time; running this while the app is open risks a
"database is locked" error if the app happens to write at the same
moment.

Usage (from PowerShell/cmd, in this project's folder -- same place
run_app.py and checkpoint_now.py live):

    python resync_source.py                     # dry run: lists matches for "zookeeper" (case-insensitive substring), deletes nothing
    python resync_source.py --yes                # actually deletes the matches
    python resync_source.py --match "some_other_file.log" --yes
    python resync_source.py --db-path "C:\\custom\\path\\logscan.db" --yes   # only if you didn't use the default DB location

After it reports success, reopen LogScan and re-add the file via Add
Logs (drag-and-drop or Browse) -- it will now be treated as new and
parsed with the current code.
"""

import argparse
import sqlite3
import sys
from pathlib import Path


def default_db_path() -> str:
    # Mirrors logscan_desktop_app/search_service.py's default_db_path()
    # exactly -- kept as a plain literal here (not imported) so this
    # script has zero dependency on the app package and can be run even
    # if the app itself won't currently launch.
    directory = Path.home() / ".logscan"
    return str(directory / "logscan.db")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db-path", default=None, help="Path to logscan.db (default: ~/.logscan/logscan.db)")
    parser.add_argument("--match", default="zookeeper", help='Case-insensitive substring to match against source file paths (default: "zookeeper")')
    parser.add_argument("--yes", action="store_true", help="Actually perform the deletion (default: dry run, lists matches only)")
    args = parser.parse_args()

    db_path = args.db_path or default_db_path()
    if not Path(db_path).exists():
        print(f"ERROR: no database found at {db_path!r}. Pass --db-path if LogScan uses a non-default location.")
        return 1

    print(f"Using database: {db_path}")
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    try:
        rows = conn.execute(
            "SELECT source, COUNT(*) AS n FROM log_records WHERE source LIKE ? COLLATE NOCASE GROUP BY source",
            (f"%{args.match}%",),
        ).fetchall()
    except sqlite3.OperationalError as e:
        print(f"ERROR reading log_records: {e}")
        print("Is LogScan currently open and mid-write? Close it and try again.")
        return 1

    if not rows:
        print(f'No sources found matching "{args.match}". Nothing to do.')
        return 0

    print(f'Sources matching "{args.match}":')
    total = 0
    for row in rows:
        print(f"  {row['n']:>8,} records  --  {row['source']}")
        total += row["n"]
    print(f"  {'-' * 8}")
    print(f"  {total:>8,} records total across {len(rows)} source(s)")

    if not args.yes:
        print("\nDry run only -- nothing deleted. Re-run with --yes to actually delete these rows.")
        return 0

    print("\nDeleting...")
    try:
        with conn:
            for row in rows:
                conn.execute("DELETE FROM log_records WHERE source = ?", (row["source"],))
                conn.execute("DELETE FROM ingested_files WHERE source = ?", (row["source"],))
        # Fold the WAL back into the main db file so the deletion is
        # fully durable on disk right away, not just in the WAL.
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.OperationalError as e:
        print(f"ERROR during delete: {e}")
        print("Is LogScan currently open? Close it fully and try again.")
        return 1
    finally:
        conn.close()

    print(f"Done -- removed {total:,} records across {len(rows)} source(s), and cleared their "
          f"file-fingerprint entries so they'll be treated as new on next import.")
    print("\nNext: reopen LogScan and re-add the affected file(s) via Add Logs "
          "(drag-and-drop or Browse). They'll be parsed fresh with the current parser.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
