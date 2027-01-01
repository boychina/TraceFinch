"""Retention, replay cascade, host guard and webhook suppression."""
import json, os, sqlite3, subprocess, tempfile, threading, time
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.request import Request, urlopen
from urllib.error import HTTPError

alerts = []


class Sink(BaseHTTPRequestHandler):
    def do_POST(self):
        alerts.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(204)
        self.end_headers()


with tempfile.TemporaryDirectory() as tmp, HTTPServer(("127.0.0.1", 0), Sink) as sink:
    threading.Thread(target=sink.serve_forever, daemon=True).start()
    db = tmp + "/ops.db"
    env = dict(PATH=os.environ["PATH"], FINCH_DB=db, FINCH_PORT="0",
               FINCH_RETENTION_DAYS="1", FINCH_CHECK_SECONDS="1", FINCH_ERROR_LIMIT="2",
               FINCH_REPLAY="1", FINCH_WEBHOOK=f"http://127.0.0.1:{sink.server_port}")
    with subprocess.Popen(["target/debug/tracefinch"], stdout=subprocess.PIPE, env=env) as p:
        try:
            url = p.stdout.readline().decode().split()[1]
            try:
                urlopen(Request(url+"/api/apps",headers={"Host":"invalid.test"}))
                raise AssertionError("untrusted host accepted")
            except HTTPError as e:
                assert e.code == 403
            body = {"baseInfo":{"appCode":"shop"}, "eventInfo":[
                {"eventType":"pv","recordscreen":[]},
                {"eventType":"error"},{"eventType":"error"}]}
            assert json.load(urlopen(url+"/trackweb",json.dumps(body).encode()))["inserted"] == 3
            with sqlite3.connect(db) as conn:
                assert conn.execute("SELECT count(*) FROM recordings").fetchone()[0] == 1
                conn.execute("UPDATE events SET received=1 WHERE kind='pv'")
            health = json.load(urlopen(url+"/api/health?app=shop"))
            assert health == dict(days=1,errors=2,threshold=2,webhook=True)
            time.sleep(3.3)
            assert alerts == [dict(app="shop",errors=2,threshold=2,windowSeconds=300)], alerts
            assert conn.execute("SELECT count(*) FROM events").fetchone()[0] == 2
            assert conn.execute("SELECT count(*) FROM recordings").fetchone()[0] == 0
            conn.close()
        finally:
            p.kill()
            sink.shutdown()
print("Operations tests passed")
