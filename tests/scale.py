"""Exercise the former 50k cutoff with two cohorts and a late conversion."""
import json
import os
import sqlite3
import subprocess
import tempfile
import time
from urllib.request import urlopen

with tempfile.TemporaryDirectory() as tmp:
    path = tmp + "/scale.db"
    env = dict(PATH=os.environ["PATH"], FINCH_PORT="0", FINCH_DB=path)
    with subprocess.Popen(["target/debug/tracefinch"], stdout=subprocess.PIPE, env=env) as server:
        try:
            url = server.stdout.readline().decode().split()[1]
            t = int(time.time()*1000) - 1000000
            with sqlite3.connect(path) as db:
                db.execute("INSERT INTO applications(app) VALUES ('large')")
                db.executemany("""INSERT INTO events
                    (app,kind,name,page,message,version,occurred,received,visitor,session)
                    VALUES('large',?,?,'/','','',?,?,?,?)""",
                    (("pv" if i < 100 else "click" if i < 100000 else "custom",
                      "paid" if i == 100000 else "", t+i, t+i, str(i%100), str(i%100))
                     for i in range(100001)))
            db.close()
            data = json.load(urlopen(url+"/api/insights?app=large&steps=pv,click,custom:paid", timeout=60))
            assert data["scanned"] == 100001 and data["counts"] == [100,100,1]
            assert data["paths"] == [[["/"],100]] and data["custom"] == {"paid":1}
            assert data["losses"][0] == [] and len(data["losses"][1]) == 20
            assert data["losses"][1][0] == ["99", t+99999]
            assert all(v != "0" for v,_ in data["losses"][1])
            print("100,001 events passed: full counts, final conversion and 20 recent drop-offs")
        finally:
            server.kill()
