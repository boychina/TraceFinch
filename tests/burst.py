"""Concurrent idempotent ingestion and online backup. Uses only temporary data."""
from concurrent.futures import ThreadPoolExecutor
import os
import sqlite3
import subprocess
import tempfile
import time
from v2 import start, stop, call

with tempfile.TemporaryDirectory() as tmp:
    db = tmp + "/a.db"
    url, proc = start(FINCH_DB=db)
    try:
        def write(i):
            body = {"baseInfo": {"appCode": "burst"}, "eventInfo": [
                {"eventType":"pv","eventUid":f"{i % 40}-{n}"} for n in range(100)]}
            begin = time.perf_counter()
            r = call(url,"/trackweb",body,expect=200)[1]
            return r["inserted"], r["duplicates"], time.perf_counter()-begin

        with ThreadPoolExecutor(max_workers=24) as executor:
            tasks = list(executor.map(write, range(80)))
        assert sum(r[0] for r in tasks) == sum(r[1] for r in tasks) == 4000
        print(f"24 writers, 4,000 unique + 4,000 retries, POST P95 {sorted(r[2] for r in tasks)[75]*1000:.1f}ms")
        script = ["python3","scripts/snapshot.py"]
        backup, restored = tmp+"/backup.db", tmp+"/restored.db"
        subprocess.run(script + [db,backup],check=True)
        assert subprocess.run(script + [db,backup],stderr=subprocess.DEVNULL).returncode != 0
        subprocess.run(script + [backup,restored],check=True)
        with sqlite3.connect(restored) as conn:
            assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 4000
    finally:
        stop(proc)
