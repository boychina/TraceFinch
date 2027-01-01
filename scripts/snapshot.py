"""Online SQLite backup or offline restore to a NEW path, never overwrite a DB."""
import argparse
import os
import sqlite3
from contextlib import closing
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("source", type=Path)
parser.add_argument("destination", type=Path)
args = parser.parse_args()
source = args.source.resolve(strict=True)
target = args.destination.absolute()
if any(Path(str(target) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
    parser.error("destination has SQLite sidecars")
with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src:
    src.execute("SELECT app,occurred FROM events LIMIT 1")
    os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    try:
        with closing(sqlite3.connect(target)) as dst:
            src.backup(dst, pages=512)
            if dst.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("SQLite integrity check failed")
            if dst.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("Foreign key check failed")
            print("Verified snapshot:", dst.execute("SELECT count(*) FROM events").fetchone()[0], "events")
    except BaseException:
        target.unlink()
        raise
