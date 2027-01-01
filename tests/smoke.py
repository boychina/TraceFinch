"""Run after cargo build. Uses a temporary DB and an ephemeral port."""
import json
import os
import subprocess
import tempfile
import urllib.parse
import urllib.request
import urllib.error
from contextlib import contextmanager


@contextmanager
def server(path):
    with subprocess.Popen(["target/debug/tracefinch"], stdout=subprocess.PIPE,
                          env=dict(PATH=os.environ["PATH"], FINCH_DB=path, FINCH_PORT="0")) as proc:
        try:
            yield proc.stdout.readline().decode().split()[1]
        finally:
            proc.kill()


def api(route, body=None):
    raw = None if body is None else json.dumps(body).encode()
    with urllib.request.urlopen(url + route, raw, timeout=5) as response:
        return json.load(response)


with tempfile.TemporaryDirectory() as tmp:
    db = tmp + "/smoke.db"
    payload = {"baseInfo": {"appCode": "test", "sdkUserUuid": "u", "sessionId": "s"},
               "eventInfo": [{"eventType": "PV", "triggerPageUrl": "/shop?token=secret", "eventUid": "1"},
                             {"eventType": "error", "eventId": "code", "errMessage": "Oops"},
                             {"eventType": "error", "eventId": "code", "errMessage": "Oops"}]}
    with server(db) as url:
        assert api("/trackweb", payload)["inserted"] == 3
        assert api("/api/trackweb", payload)["duplicates"] == 1
        payload["baseInfo"]["appCode"] = "other"
        assert api("/trackweb?v=" + urllib.parse.quote(json.dumps(payload)))["inserted"] == 3
        payload["eventInfo"].append({})
        try:
            api("/trackweb", payload)
            raise AssertionError("accepted invalid batch")
        except urllib.error.HTTPError as e:
            assert e.code == 400
        assert len(api("/api/events?app=other")) == 3
    with server(db) as url:
        assert api("/api/apps") == ["other", "test"]
        report = api("/api/report?app=test")
        assert report["totals"] == [5, 1, 1, 1, 4], report
        assert sum(report["trend"]) == 5
        assert report["groups"]["pages"][0]["label"] == "/shop"
        assert report["groups"]["issues"][0]["count"] == 4
        session = report["groups"]["sessions"][0]["label"]
        assert len(api("/api/events?app=test&session=" + session)) == 5
        assert len(api("/api/events?app=test&kind=error&message=Oops")) == 4
        assert not api("/api/events?app=other&session=" + session)
print("TraceFinch smoke tests passed")
