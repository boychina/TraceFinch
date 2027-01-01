"""3.0 acceptance in a disposable team, no production API calls."""
import json
import sqlite3
import tempfile
import threading
import time
from http.server import HTTPServer, BaseHTTPRequestHandler
from v2 import ALICE, BOB, CAROL, DAY, MEMBERS, call, start, stop

alerts = []
prompts = []


class Receiver(BaseHTTPRequestHandler):
    def do_POST(self):
        obj = json.loads(self.rfile.read(int(self.headers["content-length"])))
        (alerts if self.path == "/alert" else prompts).append(obj)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"choices":[{"message":{"content":"check release"}}]}')


def logs(app, n):
    return {"resourceLogs": [{
        "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": app}},
                                    {"key": "service.version", "value": {"stringValue": "v3"}}]},
        "scopeLogs": [{"logRecords": [
            {"severityNumber": 17, "timeUnixNano": str(time.time_ns()),
             "body": {"stringValue": "confidential detail"}} for _ in range(n)]}]
    }]}


def check(tmp, callback):
    key = "test-write-abcdefghijkl"
    route = "/collect/" + key
    db = tmp + "/team.db"
    config = dict(FINCH_DB=db, FINCH_MEMBERS=json.dumps(MEMBERS), FINCH_WRITE_KEY=key,
                  FINCH_AI_URL=callback + "/ai", FINCH_AI_MODEL="mock",
                  FINCH_WEBHOOK=callback + "/alert", FINCH_CHECK_SECONDS=1,
                  FINCH_SPIKE_ALERTS=1, FINCH_ERROR_LIMIT=100)
    url, proc = start(**config)
    try:
        assert "<svg" in call(url, "/favicon.svg", expect=200)[1]
        assert "/favicon.svg" in call(url, "/", expect=200)[1]
        call(url, "/api/pulse?app=A", expect=401)
        call(url, "/api/team", token=BOB, expect=403)
        call(url, "/api/team", {"name": "alice", "suspend": True}, ALICE, expect=400)
        call(url, "/api/team", {"name": "bob", "suspend": True}, ALICE, expect=200)
        call(url, "/api/me", token=BOB, expect=403)
        stop(proc)
        url, proc = start(**config)
        call(url, "/api/me", token=BOB, expect=403)
        call(url, "/api/team", {"name": "bob", "suspend": False}, ALICE, expect=200)
        call(url, "/api/me", token=BOB, expect=200)
        team = call(url, "/api/team", token=ALICE, expect=200)[1]
        assert len(team["audit"]) == 2 and all(m["token"] not in str(team) for m in MEMBERS)
        day = int(time.time() * 1000) // DAY - 35
        events = []

        def add(person, d, page, session="s", kind="pv"):
            events.append(dict(eventType=kind, userUuid=person, sessionId=session,
                               eventName="buy", platform="mac", triggerPageUrl=page,
                               triggerTime=(day + d)*DAY + len(events) + 10))
        for person in ["u", "v"]:
            add(person, 0, "/", kind="custom")
            add(person, 0, "/a")
            add(person, 0, "/b")
        add("u", 1, "/c", "other")
        add("u", 1, "/d", "other")
        add("v", 7, "/z", "third")
        add("u", 30, "/f", "fourth")
        add("v", 30, "/f", "fourth")
        call(url, route, {"baseInfo": {"appCode": "A"}, "eventInfo": events}, expect=200)
        path = "/api/cohorts?app=A&event=buy&hours=2160&platform="
        result = call(url, path+"mac", token=CAROL, expect=200)[1]
        assert result["cohorts"] == [[day, 1, 2, 2, 1], [day, 7, 2, 2, 1], [day, 30, 2, 2, 2]], result
        assert result["paths"] == [["/a", "/b", 2, 2], ["/c", "/d", 1, 1]], result
        assert not call(url, path+"ios", token=BOB, expect=200)[1]["cohorts"]
        call(url, "/v1/logs", logs("A", 1), expect=404)
        endpoint = route + "/v1/logs"
        mixed = logs("A", 2)
        mixed["resourceLogs"].extend(logs("B", 1)["resourceLogs"])
        call(url, endpoint, mixed, expect=400)
        call(url, endpoint, logs("A", 501), expect=400)
        call(url, endpoint, logs("A", 4), expect=200)
        path = "/api/pulse?app=A"
        assert not call(url, path, token=BOB, expect=200)[1]["spike"]
        call(url, endpoint, logs("A", 1), expect=200)
        r = call(url, path, token=CAROL, expect=200)[1]
        assert r["errors"] == 5 and r["spike"] and r["hotspots"][0][-1] == 5, r
        call(url, "/api/pulse", {"app": "A"}, BOB, expect=403)
        assert call(url, "/api/pulse", {"app": "A"}, ALICE, expect=200)[1]["analysis"] == "check release"
        assert "confidential" not in str(prompts) and "v3" in str(prompts)
        time.sleep(2.3)
        assert len(alerts) == 1 and alerts[0]["type"] == "spike", alerts
        with sqlite3.connect(db) as conn:
            conn.execute("UPDATE events SET received=received-600000 WHERE kind='error'")
        r = call(url, path, token=BOB, expect=200)[1]
        assert not r["spike"] and r["baseline"] == 5/12
        assert not call(url, "/api/events?app=A&kind=error&pulse_at="+str(r["at"]), token=BOB, expect=200)[1]
    finally:
        stop(proc)


with tempfile.TemporaryDirectory() as tmp, HTTPServer(("127.0.0.1", 0), Receiver) as server:
    threading.Thread(target=server.serve_forever, daemon=True).start()
    check(tmp, "http://127.0.0.1:" + str(server.server_port))
    server.shutdown()
print("3.0 team audit, cohorts, OTLP, anomaly detection, AI and alerts passed")
