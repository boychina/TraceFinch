#!/usr/bin/env python3
"""v2.0 infrastructure regression: write-key ingress, ClickHouse mirror, teams supervisor."""
import json
import os
import re
import select
import signal
import socket
import sqlite3
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlparse
from urllib.request import Request, urlopen

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN = os.environ.get("FINCH_BIN", os.path.join(ROOT, "target", "debug", "tracefinch"))


def clean_env(**extra):
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", "/tmp"),
    }
    env.update({k: str(v) for k, v in extra.items()})
    return env


def start(**env_extra):
    env_extra.setdefault("FINCH_PORT", "0")
    proc = subprocess.Popen([BIN], cwd=ROOT, env=clean_env(**env_extra),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    ready, _, _ = select.select([proc.stdout], [], [], 20)
    line = proc.stdout.readline().decode() if ready else ""
    if not line.startswith("TraceFinch "):
        err = proc.stderr.read().decode(errors="replace") if proc.poll() is not None else ""
        proc.kill()
        raise RuntimeError(f"server failed to start: {line!r} {err[:400]}")
    return line.split()[1].rstrip("/"), proc


def stop(proc):
    proc.kill()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def call(url, path, body=None, token=None, headers=None, expect=None, method=None, raw=False):
    h = dict(headers or {})
    if token is not None:
        h["Authorization"] = "Bearer " + token
    data = None
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        h.setdefault("Content-Type", "application/json")
    req = Request(url + path, data=data, headers=h, method=method)
    try:
        with urlopen(req, timeout=30) as r:
            status, text = r.status, r.read()
    except HTTPError as e:
        status, text = e.code, e.read()
    if expect is not None:
        assert status == expect, f"{method or 'GET'} {path} -> {status} (expected {expect}): {text[:300]!r}"
    if raw:
        return status, text
    if not text:
        return status, None
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text.decode(errors="replace")


def free_port(taken=()):
    for _ in range(50):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        p = s.getsockname()[1]
        s.close()
        if p not in taken:
            return p
    raise RuntimeError("no free port")


def listening(port):
    s = socket.socket()
    s.settimeout(0.3)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()


def test_write_key(tmp):
    key = "single_write_key_0123456789"
    url, proc = start(FINCH_DB=tmp + "/wk.db", FINCH_WRITE_KEY=key)
    try:
        _, me = call(url, "/api/me", expect=200)
        assert me == {"admin": True, "name": "local", "role": "admin", "team": None,
                      "dsn": f"/collect/{key}"}, me
        # local mode with no tokens still allows management
        call(url, "/api/apps", expect=200)
        payload = {"baseInfo": {"appCode": "shop", "sdkUserUuid": "u", "sessionId": "s"},
                   "eventInfo": [{"eventType": "pv", "triggerPageUrl": "/x", "eventUid": "w1"}]}
        call(url, "/trackweb", payload, expect=404)
        call(url, "/api/trackweb", payload, expect=404)
        call(url, "/collect/wrong", payload, expect=404)
        _, res = call(url, f"/collect/{key}", payload, expect=200)
        assert res == {"code": 200, "inserted": 1, "duplicates": 0}, res
        q = quote(json.dumps({"baseInfo": {"appCode": "shop", "sdkUserUuid": "u", "sessionId": "s"},
                              "eventInfo": [{"eventType": "pv", "triggerPageUrl": "/y", "eventUid": "w2"}]}))
        _, res = call(url, f"/collect/{key}?v={q}", expect=200)
        assert res["inserted"] == 1, res
        # collection endpoint keeps CORS open, console enforces Host
        st, h = call(url, f"/collect/{key}", payload, headers={"Origin": "http://example.com"}, raw=True)
        assert st == 200
        req = Request(url + f"/collect/{key}", data=b"{}", method="OPTIONS",
                      headers={"Origin": "http://example.com", "Access-Control-Request-Method": "POST"})
        with urlopen(req, timeout=10) as r:
            assert r.status == 200 and r.headers.get("access-control-allow-origin"), r.headers
        call(url, "/api/apps", headers={"Host": "evil.test"}, expect=403)
        call(url, "/api/catalog?app=shop", headers={"Host": "evil.test"}, expect=403)
        _, apps = call(url, "/api/apps", expect=200)
        assert apps == ["shop"], apps
    finally:
        stop(proc)


class ClickHouseMock:
    def __init__(self):
        self.rows = []
        self.queries = []
        self.fail = False
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length).decode() if length else ""
                query = parse_qs(urlparse(self.path).query, keep_blank_values=True).get("query", [""])[0]
                outer.queries.append((query, body))
                if query.startswith("CREATE TABLE"):
                    self.send_response(200)
                    self.end_headers()
                elif query.startswith("INSERT INTO"):
                    if outer.fail:
                        self.send_response(503)
                        self.end_headers()
                        self.wfile.write(b"insert unavailable")
                        return
                    for line in body.splitlines():
                        if line.strip():
                            outer.rows.append(json.loads(line))
                    self.send_response(200)
                    self.end_headers()
                elif query.startswith("SELECT kind, count()"):
                    m = re.search(r"FROM (\w+) FINAL", query)
                    hexm = re.search(r"unhex\('([0-9a-f]*)'\)", query)
                    rng = re.search(r"occurred BETWEEN (\d+) AND (\d+)", query)
                    assert m and hexm and rng, query
                    app = bytes.fromhex(hexm.group(1)).decode()
                    start, end = int(rng.group(1)), int(rng.group(2))
                    latest = {}
                    for row in outer.rows:
                        if row["id"] not in latest or row["seq"] > latest[row["id"]]["seq"]:
                            latest[row["id"]] = row
                    counts = {}
                    for row in latest.values():
                        if row["removed"] == 0 and row["app"] == app and start <= row["occurred"] <= end:
                            counts[row["kind"]] = counts.get(row["kind"], 0) + 1
                    data = [{"kind": k, "total": str(v)}
                            for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"data": data}).encode())
                else:
                    self.send_response(200)
                    self.end_headers()

            def log_message(self, *args):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_port
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()


def wait_pending(url, app, want, timeout):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        _, w = call(url, f"/api/warehouse?app={app}", expect=200)
        last = w
        if w.get("pending") == want:
            return w
        time.sleep(0.25)
    raise AssertionError(f"warehouse pending did not reach {want}: {last}")


def test_warehouse(tmp):
    ch = ClickHouseMock()
    db = tmp + "/wh.db"
    url, proc = start(FINCH_DB=db, FINCH_CH_URL=f"http://127.0.0.1:{ch.port}", FINCH_TEAM="sales-eu")
    try:
        now = int(time.time() * 1000)
        base = {"appCode": "shop", "sdkUserUuid": "u", "sessionId": "s", "appVersion": "1.0"}
        _, w = call(url, "/api/warehouse?app=shop", expect=200)
        assert w == {"enabled": True, "pending": 0, "rows": []}, w
        call(url, "/trackweb", {"baseInfo": base, "eventInfo": [
            {"eventType": "pv", "triggerPageUrl": "/a", "eventUid": "w1", "triggerTime": now - 3000},
            {"eventType": "pv", "triggerPageUrl": "/b", "eventUid": "w2", "triggerTime": now - 2000},
            {"eventType": "error", "errMessage": "E", "eventUid": "w3", "triggerTime": now - 1000},
        ]}, expect=200)
        w = wait_pending(url, "shop", 0, 12)
        assert w["rows"] == [{"kind": "pv", "total": "2"}, {"kind": "error", "total": "1"}], w
        assert len(ch.rows) == 3 and all(r["removed"] == 0 for r in ch.rows), ch.rows
        assert {r["app"] for r in ch.rows} == {"shop"} and {r["kind"] for r in ch.rows} == {"pv", "error"}
        assert all(r["version"] == "1.0" for r in ch.rows), ch.rows
        assert any(q.startswith("CREATE TABLE IF NOT EXISTS tracefinch_sales_eu") for q, _ in ch.queries)
        assert any(q.startswith("INSERT INTO tracefinch_sales_eu FORMAT JSONEachRow") for q, _ in ch.queries)

        # deletion emits a tombstone that wins in ReplacingMergeTree(seq)
        with sqlite3.connect(db, timeout=5) as conn:
            eid = conn.execute("SELECT id FROM events WHERE app='shop' AND kind='error'").fetchone()[0]
            conn.execute("DELETE FROM events WHERE id=?", (eid,))
        wait_pending(url, "shop", 0, 12)
        tomb = [r for r in ch.rows if r["id"] == eid and r["removed"] == 1]
        assert len(tomb) == 1, ch.rows
        _, w = call(url, "/api/warehouse?app=shop", expect=200)
        assert w["rows"] == [{"kind": "pv", "total": "2"}], w

        # sink outage keeps the outbox and retries on the next cycle
        ch.fail = True
        call(url, "/trackweb", {"baseInfo": base, "eventInfo": [
            {"eventType": "pv", "triggerPageUrl": "/c", "eventUid": "w4", "triggerTime": now}]}, expect=200)
        time.sleep(6.3)
        _, w = call(url, "/api/warehouse?app=shop", expect=200)
        assert w["pending"] == 1, w
        ch.fail = False
        w = wait_pending(url, "shop", 0, 12)
        assert w["rows"] == [{"kind": "pv", "total": "3"}], w
    finally:
        stop(proc)
        ch.httpd.shutdown()


def expect_fail(env, needle, timeout=10):
    p = subprocess.run([BIN], cwd=ROOT, env=clean_env(FINCH_PORT="0", **env),
                       capture_output=True, timeout=timeout)
    out = (p.stderr + p.stdout).decode(errors="replace")
    assert p.returncode != 0, f"unexpected success: {out[:300]}"
    if needle:
        assert needle in out, f"missing {needle!r} in: {out[:400]}"
    return out


def test_warehouse_startup_guards(tmp):
    expect_fail({"FINCH_DB": tmp + "/g1.db", "FINCH_CH_URL": "http://example.com:8123"},
                "ClickHouse requires HTTPS or local endpoint")
    expect_fail({"FINCH_DB": tmp + "/g2.db", "FINCH_CH_URL": "http://127.0.0.1:1", "FINCH_TEAM": "Bad!"},
                "Invalid warehouse namespace")
    expect_fail({"FINCH_DB": tmp + "/g3.db", "FINCH_CH_URL": "ftp://127.0.0.1:8123"},
                "ClickHouse requires HTTPS or local endpoint")


def teams_config(ports, alpha_tokens, beta_token, alpha_key, beta_key):
    return [
        {"id": "alpha", "port": ports[0], "write_key": alpha_key, "members": [
            {"name": "Ada", "role": "admin", "token": alpha_tokens[0]},
            {"name": "Eli", "role": "editor", "token": alpha_tokens[1]},
            {"name": "Vic", "role": "viewer", "token": alpha_tokens[2]},
        ]},
        {"id": "beta", "port": ports[1], "write_key": beta_key, "members": [
            {"name": "Bea", "role": "admin", "token": beta_token},
        ]},
    ]


def wait_healthy(port, timeout=12):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as r:
                if r.status == 200:
                    return
        except (URLError, OSError):
            time.sleep(0.1)
    raise AssertionError(f"team server on {port} did not become healthy")


def test_teams(tmp):
    p2 = free_port()
    p1 = free_port({p2})
    alpha_admin = "alpha-admin-token-0123456789"
    alpha_editor = "alpha-editor-token-0123456789"
    alpha_viewer = "alpha-viewer-token-0123456789"
    beta_admin = "beta-admin-token-0123456789"
    alpha_key = "alpha_write_key_0123456789"
    beta_key = "beta_write_key_0123456789"
    data_dir = tmp + "/teamdata"
    cfg = tmp + "/teams.json"
    with open(cfg, "w") as f:
        json.dump(teams_config([p1, p2], [alpha_admin, alpha_editor, alpha_viewer],
                               beta_admin, alpha_key, beta_key), f)
    sup = subprocess.Popen([BIN], cwd=ROOT,
                           env=clean_env(FINCH_TEAMS=cfg, FINCH_DATA_DIR=data_dir),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    a, b = f"http://127.0.0.1:{p1}", f"http://127.0.0.1:{p2}"
    try:
        wait_healthy(p1)
        wait_healthy(p2)
        _, me = call(a, "/api/me", token=alpha_admin, expect=200)
        assert me == {"admin": True, "name": "Ada", "role": "admin", "team": "alpha",
                      "dsn": f"/collect/{alpha_key}"}, me
        _, me = call(b, "/api/me", token=beta_admin, expect=200)
        assert me == {"admin": True, "name": "Bea", "role": "admin", "team": "beta",
                      "dsn": f"/collect/{beta_key}"}, me
        _, me = call(a, "/api/me", token=alpha_editor, expect=200)
        assert me["admin"] is False and me["role"] == "editor" and me["team"] == "alpha", me
        call(a, "/api/me", expect=401)
        call(a, "/api/me", token=beta_admin, expect=401)
        call(b, "/api/me", token=alpha_admin, expect=401)

        # write-key ingress only on its own tenant and port
        payload = {"baseInfo": {"appCode": "shop", "sdkUserUuid": "u", "sessionId": "s"},
                   "eventInfo": [{"eventType": "pv", "triggerPageUrl": "/home", "eventUid": "t1"}]}
        call(a, "/trackweb", payload, expect=404)
        call(a, "/api/trackweb", payload, expect=404)
        call(a, f"/collect/{beta_key}", payload, expect=404)
        call(a, f"/collect/{alpha_key}", payload, expect=403)  # strict: app not registered
        call(a, "/api/apps", {"app": "shop"}, token=alpha_admin, expect=200)
        call(b, "/api/apps", {"app": "beta-shop"}, token=beta_admin, expect=200)
        _, res = call(a, f"/collect/{alpha_key}", payload, expect=200)
        assert res["inserted"] == 1, res
        call(a, f"/collect/{alpha_key}", {"baseInfo": {"appCode": "beta-shop"}, "eventInfo": [
            {"eventType": "pv"}]}, expect=403)
        q = quote(json.dumps({"baseInfo": {"appCode": "shop", "sdkUserUuid": "u", "sessionId": "s"},
                              "eventInfo": [{"eventType": "pv", "triggerPageUrl": "/g", "eventUid": "t2"}]}))
        _, res = call(a, f"/collect/{alpha_key}?v={q}", expect=200)
        assert res["inserted"] == 1, res

        # tenant isolation
        _, rep_a = call(a, "/api/report?app=shop", token=alpha_viewer, expect=200)
        assert rep_a["totals"][0] == 2, rep_a["totals"]
        call(b, "/api/report?app=shop", token=beta_admin, expect=404)
        assert call(b, "/api/events?app=shop", token=beta_admin, expect=200)[1] == []
        assert os.path.exists(data_dir + "/alpha.db") and os.path.exists(data_dir + "/beta.db")

        # role boundaries
        call(a, "/api/catalog", {"app": "shop", "name": "paid", "owner": "Eli",
                                 "fields": {"amount": "number"}}, token=alpha_editor, expect=200)
        call(a, "/api/panels", {"app": "shop", "title": "pv", "kind": "pv"}, token=alpha_editor, expect=200)
        call(a, "/api/apps", {"app": "x"}, token=alpha_editor, expect=403)
        call(a, "/api/deployments", {"app": "shop", "version": "1", "revision": "r"},
             token=alpha_editor, expect=403)
        call(a, "/api/issues", {"app": "shop", "fingerprint": "nope", "status": "resolved"},
             token=alpha_editor, expect=404)  # path allowed, resource missing
        call(a, "/api/panels", {"app": "shop", "title": "x"}, token=alpha_viewer, expect=403)
        call(a, "/api/notes", {"app": "shop", "fingerprint": "x", "body": "y"}, token=alpha_viewer, expect=403)
        _, panels = call(a, "/api/panels?app=shop", token=alpha_viewer, expect=200)
        assert len(panels) == 1 and panels[0]["events"] == 2, panels
        assert call(a, "/api/warehouse?app=shop", token=alpha_viewer, expect=200)[1] == {"enabled": False}
        _, daily = call(a, "/api/daily?app=shop", token=alpha_viewer, expect=200)
        assert daily["today"]["events"] == 2, daily

        # Ctrl+C shuts down children
        sup.send_signal(signal.SIGINT)
        rc = sup.wait(timeout=10)
        assert rc == 0, (rc, sup.stderr.read().decode(errors="replace")[:300])
        time.sleep(0.5)
        assert not listening(p1) and not listening(p2), (listening(p1), listening(p2))
    finally:
        if sup.poll() is None:
            sup.kill()
            sup.wait(timeout=5)


def test_teams_config_guards(tmp):
    admin = "guard-admin-token-0123456789"
    editor = "guard-editor-token-0123456789"
    key = "guard_write_key_0123456789"
    base_member = {"name": "A", "role": "admin", "token": admin}

    def run(cfg, needle="", env_extra=None):
        path = tmp + "/bad.json"
        with open(path, "w") as f:
            if isinstance(cfg, str):
                f.write(cfg)
            else:
                json.dump(cfg, f)
        return expect_fail({"FINCH_TEAMS": path, "FINCH_DATA_DIR": tmp + "/bad-data", **(env_extra or {})},
                           needle)

    def one(**over):
        t = {"id": "alpha", "port": free_port(), "write_key": key, "members": [dict(base_member)]}
        t.update(over)
        return [t]

    run([], "No teams configured")
    run(one(id="Alpha"), "Invalid team id, port, write key or missing admin")
    run(one(id="a_b"), "Invalid team id, port, write key or missing admin")
    run(one(port=0), "Invalid team id, port, write key or missing admin")
    run([one()[0], {**one()[0], "id": "beta"}], "Invalid team id, port, write key or missing admin")
    run(one(write_key="short"), "Invalid team id, port, write key or missing admin")
    run(one(write_key="bad/key_0123456789abcdef"), "Invalid team id, port, write key or missing admin")
    run(one(members=[{"name": "A", "role": "viewer", "token": admin}]), "missing admin")
    run(one(members=[]), "missing admin")
    run(one(members=[base_member, {"name": "A", "role": "editor", "token": editor}]),
        "Invalid member or duplicate token")
    run(one(members=[base_member, {"name": "B", "role": "owner", "token": editor}]),
        "Invalid member or duplicate token")
    run(one(members=[base_member, {"name": "B", "role": "viewer", "token": "short"}]),
        "Invalid member or duplicate token")
    # member token must not reuse the write key
    run(one(members=[base_member, {"name": "B", "role": "viewer", "token": key}]),
        "Invalid member or duplicate token")
    t = one()[0]
    run([t, {"id": "beta", "port": free_port({t["port"]}), "write_key": "beta_write_key_0123456789",
             "members": [{"name": "B", "role": "admin", "token": admin}]}],
        "Invalid member or duplicate token")
    run(one(unknown=1), "")
    run("{not json", "")
    # container replay ports must not collide with another tenant's port
    q = free_port()
    run([{"id": "alpha", "port": q, "write_key": key, "members": [dict(base_member)]},
         {"id": "beta", "port": q + 1, "write_key": "beta_write_key_0123456789",
          "members": [{"name": "B", "role": "admin", "token": editor}]}],
        "Reserve port+1 for replay", {"FINCH_CONTAINER": "1"})


def test_teams_child_failure(tmp):
    mismatch = free_port()
    p1 = free_port({mismatch})
    alpha = "far-admin-token-0123456789ab"
    beta = "feb-admin-token-0123456789ab"
    cfg = tmp + "/fail.json"
    with open(cfg, "w") as f:
        json.dump([
            {"id": "alpha", "port": p1, "write_key": "alpha_write_key_0123456789",
             "members": [{"name": "A", "role": "admin", "token": alpha}]},
            {"id": "beta", "port": mismatch, "write_key": "beta_write_key_0123456789",
             "members": [{"name": "B", "role": "admin", "token": beta}]},
        ], f)
    # occupy beta's port so its child exits; supervisor must stop the healthy alpha child
    blocker = socket.socket()
    blocker.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    blocker.bind(("127.0.0.1", mismatch))
    blocker.listen(1)
    try:
        sup = subprocess.Popen([BIN], cwd=ROOT, env=clean_env(FINCH_TEAMS=cfg, FINCH_DATA_DIR=tmp + "/faildata"),
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            rc = sup.wait(timeout=12)
        except subprocess.TimeoutExpired:
            sup.kill()
            sup.wait(timeout=5)
            raise AssertionError("supervisor did not stop after a child exited")
        err = sup.stderr.read().decode(errors="replace")
        assert rc != 0 and "Team process exited; stopping supervisor" in (err + sup.stdout.read().decode(errors="replace")), (rc, err[:300])
        deadline = time.time() + 3
        while time.time() < deadline and listening(p1):
            time.sleep(0.1)
        assert not listening(p1), "healthy child left running after supervisor exit"
    finally:
        blocker.close()


def test_teams_sigterm(tmp):
    port = free_port()
    admin = "term-admin-token-0123456789ab"
    cfg = tmp + "/term.json"
    with open(cfg, "w") as f:
        json.dump([{"id": "solo", "port": port, "write_key": "solo_write_key_0123456789",
                    "members": [{"name": "A", "role": "admin", "token": admin}]}], f)
    sup = subprocess.Popen([BIN], cwd=ROOT, env=clean_env(FINCH_TEAMS=cfg, FINCH_DATA_DIR=tmp + "/termdata"),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        wait_healthy(port)
        sup.terminate()
        rc = sup.wait(timeout=10)
        assert rc == 0, rc
        time.sleep(0.6)
        assert not listening(port), "SIGTERM left the team child running (orphaned)"
        print("SIGTERM cleaned up team child")
    finally:
        if sup.poll() is None:
            sup.kill()
            sup.wait(timeout=5)
        if listening(port):
            out = subprocess.run(["lsof", "-ti", f"tcp:{port}", "-sTCP:LISTEN"],
                                 capture_output=True, text=True).stdout.split()
            for pid in out:
                try:
                    os.kill(int(pid), signal.SIGKILL)
                except ProcessLookupError:
                    pass


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        test_write_key(tmp)
        print("write-key ingress and host guard passed")
        test_warehouse_startup_guards(tmp)
        print("warehouse startup guards passed")
        test_warehouse(tmp)
        print("ClickHouse outbox mirror passed")
        test_teams_config_guards(tmp)
        print("teams config validation passed")
        test_teams_child_failure(tmp)
        print("teams child failure shutdown passed")
        test_teams(tmp)
        print("teams supervisor, roles and isolation passed")
        test_teams_sigterm(tmp)
