"""v0.7 integration tests: isolated DB, loopback only, no model credentials."""
import json, os, sqlite3, subprocess, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError

admin, viewer = "admin-test-123456", "viewer-test-123456"
binary = "target/debug/tracefinch"
calls = []


class Model(BaseHTTPRequestHandler):
    def do_POST(self):
        calls.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"choices":[{"message":{"content":"test response"}}]}')


def api(path, payload=None, role=admin, code=200):
    headers = {"Content-Type": "application/json", "Authorization": "Bearer " + role}
    body = None if payload is None else json.dumps(payload).encode()
    try:
        with urlopen(Request(url + path, body, headers), timeout=8) as r:
            assert r.status == code, path
            return json.load(r)
    except HTTPError as exc:
        assert code == exc.code, (path, exc.code, exc.read())


with tempfile.TemporaryDirectory() as tmp, HTTPServer(("127.0.0.1", 0), Model) as model:
    threading.Thread(target=model.serve_forever, daemon=True).start()
    db = tmp + "/legacy.db"
    conn = sqlite3.connect(db)
    conn.executescript(Path("src/schema.sql").read_text() + """
        INSERT INTO events(app,kind,name,page,message,version,occurred,received)
        VALUES('legacy','pv','','/','','',1,1);
        PRAGMA user_version=1;""")
    conn.close()
    env = dict(os.environ, FINCH_DB=db, FINCH_PORT="0", FINCH_STRICT="1",
               FINCH_REPLAY="1", FINCH_ADMIN_TOKEN=admin, FINCH_VIEWER_TOKEN=viewer,
               FINCH_AI_MODEL="mock", FINCH_AI_KEY="dummy",
               FINCH_AI_URL=f"http://127.0.0.1:{model.server_port}/completions")
    with subprocess.Popen([binary], stdout=subprocess.PIPE, env=env) as proc:
        try:
            url = proc.stdout.readline().decode().split()[1]
            api("/api/apps", role="", code=401)
            assert api("/api/apps", role=viewer) == ["legacy"]
            app = {"app": "shop"}
            api("/api/apps", app, viewer, 403)
            payload = {"baseInfo": {"appCode": "shop", "sessionId": "s", "sdkUserUuid": "v",
                                    "platform": "mac", "appVersion": "r1"}, "eventInfo": []}
            t = (int(time.time()) // 86400 - 4) * 86400000 + 500
            payload["eventInfo"] = [
                dict(eventType="click", triggerTime=t+5),
                dict(eventType="pv", triggerTime=t, triggerPageUrl="/"),
                dict(eventType="pv", triggerTime=t+2, triggerPageUrl="/cart"),
                dict(eventType="custom", eventName="paid", triggerTime=t+8000000),
                dict(eventType="error", errMessage="Err 14", triggerTime=t+86400000,
                     errStack="at abc (a.js:2:3)", recordscreen=[{"type": 2}]),
                dict(eventType="error", errMessage="Err 19", triggerTime=t+86400001,
                     errStack="at abc (a.js:2:3)")]
            api("/trackweb", payload, code=403)
            api("/api/apps", app)
            api("/api/apps", dict(app, enabled=False))
            api("/trackweb", payload, code=403)
            api("/api/apps", dict(app, enabled=True))
            api("/trackweb", payload)
            report = api("/api/report?app=shop&hours=168")
            assert report["quality"]["missingUid"] == 6
            query = "/api/insights?app=shop&hours=168&steps=pv,click,custom:paid"
            x = api(query, role=viewer)
            assert x["counts"] == [1,1,1] and api(query+"&window=1")["counts"] == [1,1,0]
            assert x["retention"][0] == {"day":1,"eligible":1,"returned":1}
            assert x["paths"] == [[["/","/cart"],1]]
            assert x["custom"] == {"paid":1}
            assert x["issues"][0][2:4] == [2,1]
            api("/api/issues", dict(app,fingerprint=x["issues"][0][0], status="resolved"))
            assert api(query)["issues"][0][-1] == "resolved"
            events = api("/api/events?app=shop&hours=168&visitor="+x["visitors"][0][0])
            assert events[0]["page"] == "/" and events[2]["kind"] == "click"
            assert api("/api/recording?app=shop&id=6") == [{"type":2}]
            api("/api/recording?app=legacy&id=6", code=404)
            api("/api/investigate", dict(app,ai=True), viewer, 403)
            assert api("/api/investigate?app=shop&hours=168", role=viewer)["evidence"] == [["r1",1,1,2]]
            assert not calls
            assert api("/api/investigate", dict(app,hours=168,ai=True))["summary"]=="test response"
            assert json.loads(calls[0]["messages"][1]["content"]) == [["r1",1,1,2]]
            requests = [{"jsonrpc":"2.0","id":i,"method":method,"params":params}
                        for i,(method,params) in enumerate([("initialize",{}),("tools/list",{}),
                        ("tools/call",{"name":"report","arguments":dict(app,hours=168)}),
                        ("tools/call",{"name":"unknown"})])]
            result = subprocess.check_output([binary,"mcp"],timeout=15,
                       env=dict(env,FINCH_PORT=url.split(":")[-1],FINCH_MCP_TOKEN=viewer),
                       input="".join(json.dumps(r)+"\n" for r in requests).encode())
            replies = list(map(json.loads,result.splitlines()))
            assert len(replies[1]["result"]["tools"]) == 5
            assert json.loads(replies[2]["result"]["content"][0]["text"])["totals"]==report["totals"]
            assert replies[3]["error"]["code"] == -32602
        finally:
            proc.kill()
            model.shutdown()
print("TraceFinch 0.7 integration passed")
