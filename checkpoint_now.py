"""One-off unblock script -- NOT part of the LogScan app itself.

Run this manually (from PyCharm's Python Console, or `python checkpoint_now.py`
in a terminal) to shrink LogScan's bloated WAL file BEFORE trying to launch
the app again. This does the same thing v4.9.3's post-import checkpoint does
(PRAGMA wal_checkpoint(TRUNCATE)), just run once, by hand, against a database
that already has a huge WAL file left over from before that fix existed.

IMPORTANT: before running this, make sure LogScan (and any other hung copy of
it) is NOT still running -- check Windows Task Manager for any `python.exe`
or `pythonw.exe` processes and End Task on all of them first. A checkpoint
needs to briefly get exclusive access to the database file; another process
still holding it open (even a hung/stuck one) will make this script wait
indefinitely or fail with "database is locked".

Usage:
    python checkpoint_now.py
    (edit DB_PATH below first if your LogScan database isn't at the default
    location)
"""

import os
import sqlite3
import time

DB_PATH = os.path.expanduser(r"~\.logscan\logscan.db")


def main() -> None:
    wal_path = DB_PATH + "-wal"
    db_size = os.path.getsize(DB_PATH) if os.path.exists(DB_PATH) else 0
    wal_size = os.path.getsize(wal_path) if os.path.exists(wal_path) else 0
    print(f"Database: {DB_PATH}")
    print(f"  main db file: {db_size / 1_000_000:,.1f} MB")
    print(f"  WAL file:     {wal_size / 1_000_000:,.1f} MB (this is what's slowing startup down)")

    if wal_size == 0:
        print("WAL file is already empty -- nothing to checkpoint. If the app is still")
        print("slow/silent to open, the WAL bloat isn't the (whole) cause; let's look further.")
        return

    print("\nCheckpointing (this folds the WAL back into the main database file and")
    print("empties it out -- may take a minute or two for a WAL this size, please wait)...")
    started = time.perf_counter()
    conn = sqlite3.connect(DB_PATH, timeout=30)
    try:
        busy, log_pages, checkpointed_pages = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        conn.commit()
    finally:
        conn.close()
    elapsed = time.perf_counter() - started

    new_wal_size = os.path.getsize(wal_path) if os.path.exists(wal_path) else 0
    print(f"\nDone in {elapsed:.1f}s.")
    print(f"  busy={busy} (0 = fully succeeded, nonzero = another connection was still open --")
    print(f"        if nonzero, double check no python.exe process is still running and re-run this)")
    print(f"  checkpointed {checkpointed_pages}/{log_pages} WAL pages")
    print(f"  WAL file is now {new_wal_size / 1_000_000:,.1f} MB (was {wal_size / 1_000_000:,.1f} MB)")
    print("\nYou can now try launching LogScan again -- it should open in a few seconds,")
    print("not silently hang.")


if __name__ == "__main__":
    main()
