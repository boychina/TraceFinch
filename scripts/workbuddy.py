"""Start an isolated, seeded browser acceptance environment until Ctrl+C."""
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import tempfile
import time
from urllib.request import Request, urlopen

root = Path(__file__).resolve().parents[1]
exe = "tracefinch.exe" if os.name == "nt" else "tracefinch"
binary = next((p for p in (root / exe, root / "target/debug" / exe, root / "target/release" / exe)
               if p.is_file()), None)
if binary is None:
    raise SystemExit("Run cargo build --locked before launching the fixture.")
members = [dict(name="qa-"+role, role=role, token=secrets.token_hex(24))
           for role in ("admin", "editor", "viewer")]
key = secrets.token_hex(24)
day = 86400000
start = (int(time.time()*1000) // day - 35)*day
events = []


def add(user, offset, path, session, kind="pv"):
    events.append(dict(userUuid=user, sessionId=session, triggerTime=start+day*offset+len(events)+1,
                       platform="mac", eventType=kind, eventName="buy" if kind=="custom" else "view",
                       eventUid="qa-"+str(len(events)), triggerPageUrl=path))


for u in ("one", "two"):
    add(u, 0, "/", "first", "custom")
    add(u, 0, "/a", "first")
    add(u, 0, "/b", "first")
add("one", 1, "/c", "second")
add("one", 1, "/d", "second")
add("two", 7, "/z", "third")
for u in ("one", "two"):
    add(u, 30, "/f", "fourth")
events.extend(dict(eventType="error", appVersion="3.0", triggerPageUrl="/pay",
                   errMessage="Payment timeout", eventUid=f"fail-{n}", sessionId=f"recent-{n}")
              for n in range(5))


def submit(path, payload, admin=False):
    headers = {"Content-Type":"application/json"}
    if admin:
        headers["Authorization"] = "Bearer " + members[0]["token"]
    with urlopen(Request(url + path, json.dumps(payload).encode(), headers),timeout=10) as response:
        return json.load(response)


def finish(*_):
    raise KeyboardInterrupt


signal.signal(signal.SIGTERM, finish)
with tempfile.TemporaryDirectory(prefix="finch-qa-") as tmp:
    env = dict(PATH=os.environ["PATH"], FINCH_STRICT="1", FINCH_PORT="0",
               FINCH_DB=str(Path(tmp)/"demo.db"), FINCH_WRITE_KEY=key,
               FINCH_MEMBERS=json.dumps(members))
    with subprocess.Popen([str(binary)], cwd=tmp, env=env, stdout=subprocess.PIPE) as proc:
        try:
            url = proc.stdout.readline().decode().split()[1]
            for app in ("WorkBuddyQA", "ZeroEvents"):
                submit("/api/apps", {"app":app}, True)
            result = submit("/collect/"+key, {"baseInfo":{"appCode":"WorkBuddyQA"}, "eventInfo":events})
            if result["inserted"] != 16:
                raise RuntimeError(result)
            print(json.dumps(dict(url=url, members=members, dsn="/collect/"+key)), flush=True)
            proc.wait()
        except KeyboardInterrupt:
            pass
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)
