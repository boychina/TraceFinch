"""Publish one immutable build version and its JS source maps to local TraceFinch."""
import argparse
import json
import os
from pathlib import Path
from urllib.request import Request, urlopen

parser = argparse.ArgumentParser()
parser.add_argument("app")
parser.add_argument("version")
parser.add_argument("revision")
parser.add_argument("directory", type=Path)
args = parser.parse_args()
files = sorted(args.directory.rglob("*.js.map")) + sorted(args.directory.rglob("*.mjs.map"))
if not files or len({p.stem for p in files}) != len(files):
    parser.error("Expected at least one map and unique script basenames")
port = int(os.environ.get("FINCH_PORT","17001"))
headers = {"Content-Type":"application/json"}
if os.getenv("FINCH_ADMIN_TOKEN"):
    headers["Authorization"] = "Bearer " + os.environ["FINCH_ADMIN_TOKEN"]
for path in files:
    mapping = json.loads(path.read_text(encoding="utf8"))
    mapping.pop("sourcesContent",None)
    data = dict(app=args.app,version=args.version,revision=args.revision,asset=path.stem,map=mapping)
    req = Request(f"http://127.0.0.1:{port}/api/deployments",json.dumps(data).encode(),headers)
    with urlopen(req,timeout=20) as response:
        if not json.load(response)["ok"]:
            raise RuntimeError(path.name)
    print("Uploaded",path.name)
