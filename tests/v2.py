#!/usr/bin/env python3
"""v2.0 regression: catalog, panels, notes, deployments, digest, events filters and MCP.

Uses a temporary database and ephemeral port. No external services required.
"""
import json
import os
import select
import sqlite3
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN = os.environ.get("FINCH_BIN", os.path.join(ROOT, "target", "debug", "tracefinch"))
DAY = 86400000

ALICE = "alice-token-0123456789abc"
BOB = "bob-token-0123456789abcde"
CAROL = "carol-token-0123456789abc"
MEMBERS = [
    {"name": "alice", "role": "admin", "token": ALICE},
    {"name": "bob", "role": "editor", "token": BOB},
    {"name": "carol", "role": "viewer", "token": CAROL},
]


def clean_env(**extra):
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", "/tmp"),
    }
    env.update({k: str(v) for k, v in extra.items()})
    return env


def start(**env_extra):
    env_extra.setdefault("FINCH_PORT", "0")
    proc = subprocess.Popen(
        [BIN],
        cwd=ROOT,
        env=clean_env(**env_extra),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    ready, _, _ = select.select([proc.stdout], [], [], 20)
    line = proc.stdout.readline().decode() if ready else ""
    if not line.startswith("TraceFinch "):
        err = ""
        if proc.poll() is not None:
            err = proc.stderr.read().decode(errors="replace")
        proc.kill()
        raise RuntimeError(f"server failed to start: {line!r} {err[:400]}")
    return line.split()[1].rstrip("/"), proc


def stop(proc):
    proc.kill()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def call(url, path, body=None, token=None, method=None, headers=None, expect=None, raw=False):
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
        assert status == expect, (
            f"{method or 'GET'} {path} -> {status} (expected {expect}): {text[:300]!r}"
        )
    if raw:
        return status, text
    if not text:
        return status, None
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text.decode(errors="replace")


def test_startup_validation(tmp):
    def expect_fail(env_extra, needle):
        proc = subprocess.run([BIN], cwd=ROOT, env=clean_env(FINCH_PORT="0", FINCH_DB=tmp + "/v.db", **env_extra),
                              capture_output=True, timeout=10)
        out = (proc.stderr + proc.stdout).decode(errors="replace")
        assert proc.returncode != 0, f"unexpected startup success: {out[:300]}"
        assert needle in out, f"missing {needle!r} in {out[:400]}"

    good = "member-token-0123456789"
    for members in [
        [],
        [{"name": "a", "role": "admin", "token": ""}],
        [{"name": "a", "role": "admin", "token": "short"}],
        [{"name": "a", "role": "admin", "token": "has space 0123456789"}],
        [{"name": "a", "role": "owner", "token": good}],
        [{"name": " ", "role": "admin", "token": good}],
        [{"name": "a", "role": "admin", "token": good}, {"name": "a", "role": "viewer", "token": good + "x"}],
        [{"name": "a", "role": "admin", "token": good}, {"name": "b", "role": "viewer", "token": good}],
    ]:
        expect_fail({"FINCH_MEMBERS": json.dumps(members)}, "FINCH_MEMBERS")
    expect_fail({"FINCH_MEMBERS": "{bad"}, "Bad member configuration")
    for key in ["", "short", "bad/key-0123456789abcdef", "has space 0123456789"]:
        expect_fail({"FINCH_WRITE_KEY": key}, "FINCH_WRITE_KEY")


def test_workspace(tmp):
    db = tmp + "/ws.db"
    url, proc = start(
        FINCH_DB=db,
        FINCH_STRICT="1",
        FINCH_REPLAY="1",
        FINCH_MEMBERS=json.dumps(MEMBERS),
    )
    try:
        # --- authentication and roles -------------------------------------
        call(url, "/api/apps", expect=401)
        call(url, "/api/apps", token="wrong-token-0123456789", expect=401)
        _, me = call(url, "/api/me", token=ALICE, expect=200)
        assert me == {
            "admin": True,
            "name": "alice",
            "role": "admin",
            "team": None,
            "dsn": "/trackweb",
        }, me
        for token, role, admin in [(ALICE, "admin", True), (BOB, "editor", False), (CAROL, "viewer", False)]:
            _, me = call(url, "/api/me", token=token, expect=200)
            assert me["admin"] is admin and me["role"] == role and me["name"], me
        call(url, "/api/apps", token=CAROL, expect=200)
        call(url, "/api/apps", {"app": "shop"}, token=CAROL, expect=403)
        call(url, "/api/apps", {"app": "shop"}, token=BOB, expect=403)
        call(url, "/api/deployments", {"app": "shop", "version": "1", "revision": "r"}, token=BOB, expect=403)
        call(url, "/api/investigate", {"app": "shop"}, token=BOB, expect=403)
        call(url, "/api/warehouse?app=shop", token=CAROL, expect=200)[1] == {"enabled": False}

        # --- catalog definitions (editor allowed) ---------------------------
        for bad in [
            {"app": "shop", "name": "signup", "owner": "a", "fields": []},
            {"app": "shop", "name": "signup", "owner": "a", "fields": {"x": "date"}},
            {"app": "shop", "name": "", "owner": "a", "fields": {}},
            {"app": "shop", "name": "signup", "owner": "a" * 101, "fields": {}},
            {"app": "shop", "name": "signup", "owner": "a", "fields": {f"k{i}": "string" for i in range(65)}},
        ]:
            call(url, "/api/catalog", bad, token=BOB, expect=400)
        call(
            url,
            "/api/catalog",
            {"app": "shop", "name": "signup", "owner": "alice",
             "fields": {"plan": "string", "seats": "number", "trial": "boolean"}},
            token=BOB,
            expect=200,
        )
        call(url, "/api/catalog", {"app": "shop", "name": "paid", "owner": "alice", "fields": {"amount": "number"}},
             token=BOB, expect=200)
        # upsert owner/fields; surrounding whitespace is trimmed
        call(url, "/api/catalog", {"app": " shop ", "name": " paid ", "owner": " bob ", "fields": {"amount": "number"}},
             token=BOB, expect=200)
        _, cat = call(url, "/api/catalog?app=shop", token=CAROL, expect=200)
        assert sorted(c["name"] for c in cat) == ["paid", "signup"], cat
        cpaid = {c["name"]: c for c in cat}["paid"]
        assert cpaid["owner"] == "bob" and cpaid["count"] == 0 and cpaid["bad"] == 0, cpaid

        # --- strict registration --------------------------------------------
        call(url, "/api/apps", {"app": "shop"}, token=ALICE, expect=200)
        call(url, "/api/apps", {"app": "shop"}, token=ALICE, expect=409)
        call(url, "/api/apps", {"app": ""}, token=ALICE, expect=400)

        now = int(time.time() * 1000)
        base = {"appCode": "shop", "sdkUserUuid": "u1", "sessionId": "s1",
                "appVersion": "1.0", "platform": "web"}
        # unregistered app rejected in strict mode
        call(url, "/trackweb", {"baseInfo": {"appCode": "ghost"}, "eventInfo": [{"eventType": "pv"}]},
             expect=403)

        ev = [
            {"eventType": "pv", "eventUid": "e1", "triggerPageUrl": "/home?secret=1", "triggerTime": now - 5000},
            {"eventType": "pv", "eventUid": "e2", "triggerPageUrl": "/cart", "triggerTime": now - 4000},
            {"eventType": "click", "eventUid": "e3", "eventId": "buy", "triggerPageUrl": "/cart", "triggerTime": now - 3000},
            {"eventType": "custom", "eventUid": "e4", "eventName": "signup", "triggerPageUrl": "/signup",
             "properties": {"plan": "pro", "seats": 3, "trial": True}, "triggerTime": now - 2000},
            {"eventType": "custom", "eventUid": "e5", "eventName": "signup", "triggerPageUrl": "/signup",
             "properties": {"plan": 123, "trial": "yes"}, "triggerTime": now - 1500},
            {"eventType": "custom", "eventUid": "e6", "eventName": "paid", "triggerPageUrl": "/pay",
             "amount": 9, "triggerTime": now - 1000},
            {"eventType": "custom", "eventUid": "e7", "eventName": "ghost", "triggerPageUrl": "/x", "triggerTime": now - 900},
            {"eventType": "error", "eventUid": "e8", "errMessage": "Checkout timeout", "triggerPageUrl": "/pay",
             "triggerTime": now - 800},
            {"eventType": "error", "eventUid": "e9", "errMessage": "Checkout timeout 500", "triggerPageUrl": "/pay",
             "triggerTime": now - 700},
            # duplicate UID must be ignored entirely (no second violation)
            {"eventType": "custom", "eventUid": "e5", "eventName": "signup", "triggerPageUrl": "/signup",
             "properties": {"plan": 123, "trial": "yes"}, "triggerTime": now - 1500},
        ]
        _, res = call(url, "/trackweb", {"baseInfo": base, "eventInfo": ev}, expect=200)
        assert res == {"code": 200, "inserted": 9, "duplicates": 1}, res

        # --- catalog validation results --------------------------------------
        _, cat = call(url, "/api/catalog?app=shop", token=CAROL, expect=200)
        by = {c["name"]: c for c in cat}
        assert set(by) == {"signup", "paid", "ghost"}, by.keys()
        assert by["signup"]["count"] == 2 and by["signup"]["bad"] == 1, by["signup"]
        assert by["signup"]["owner"] == "alice"
        assert json.loads(by["signup"]["fields"]) == {"plan": "string", "seats": "number", "trial": "boolean"}
        assert by["paid"]["count"] == 1 and by["paid"]["bad"] == 0 and by["paid"]["example"] is None
        assert by["ghost"]["count"] == 1 and by["ghost"]["bad"] == 1, by["ghost"]
        assert by["ghost"]["example"] == "未登记" and by["ghost"]["owner"] is None and by["ghost"]["fields"] is None
        reason = by["signup"]["example"]
        for piece in ["plan 期望 string，实际 number", "seats 期望 number，实际 missing", "trial 期望 boolean，实际 string"]:
            assert piece in reason, reason
        assert [c["bad"] for c in cat] == sorted((c["bad"] for c in cat), reverse=True)
        assert all(isinstance(c["last"], int) for c in cat)

        # catalog window uses received time
        with sqlite3.connect(db, timeout=5) as conn:
            conn.execute("UPDATE events SET received=? WHERE app='shop' AND name='paid'", (now - 2 * 3600000,))
        _, cat1 = call(url, "/api/catalog?app=shop&hours=1", token=CAROL, expect=200)
        b1 = {c["name"]: c for c in cat1}
        assert b1["paid"]["count"] == 0 and b1["paid"]["owner"] == "bob", b1["paid"]
        _, cat24 = call(url, "/api/catalog?app=shop&hours=24", token=CAROL, expect=200)
        assert {c["name"]: c for c in cat24}["paid"]["count"] == 1

        # --- saved panels -----------------------------------------------------
        panels = [
            {"app": "shop", "title": "signup", "kind": "custom", "name": "signup"},
            {"app": "shop", "title": "errors", "kind": "error"},
            {"app": "shop", "title": "v9", "kind": "custom", "name": "signup", "version": "9.9"},
            {"app": "shop", "title": "web", "platform": "web"},
            {"app": "shop", "title": "page", "page": "/pay"},
        ]
        for p in panels:
            call(url, "/api/panels", p, token=BOB, expect=200)
        _, got = call(url, "/api/panels?app=shop", token=CAROL, expect=200)
        g = {x["filter"]["title"]: x for x in got}
        assert set(g) == {"signup", "errors", "v9", "web", "page"}, g.keys()
        assert (g["signup"]["events"], g["signup"]["users"], g["signup"]["sessions"], g["signup"]["errors"]) == (2, 1, 1, 0), g["signup"]
        assert (g["errors"]["events"], g["errors"]["errors"]) == (2, 2), g["errors"]
        assert g["v9"]["events"] == 0, g["v9"]
        assert g["web"]["events"] == 9, g["web"]
        assert g["page"]["events"] == 3, g["page"]
        assert g["signup"]["filter"] == {
            "app": "shop", "title": "signup", "version": "", "platform": "",
            "page": "", "kind": "custom", "name": "signup", "remove": False,
        }, g["signup"]["filter"]
        call(url, "/api/panels", {"app": "shop", "title": "v9", "remove": True}, token=BOB, expect=200)
        _, got2 = call(url, "/api/panels?app=shop", token=CAROL, expect=200)
        assert "v9" not in {x["filter"]["title"] for x in got2}
        call(url, "/api/panels", {"app": "shop", "title": "v9", "remove": True}, token=BOB, expect=200)
        call(url, "/api/panels", {"app": "shop", "title": "", "kind": "error"}, token=BOB, expect=400)
        call(url, "/api/panels", {"app": "", "title": "x"}, token=BOB, expect=400)
        call(url, "/api/panels", {"app": "shop", "title": "x" * 257}, token=BOB, expect=400)
        assert call(url, "/api/panels?app=other", token=CAROL, expect=200)[1] == []

        # --- deployments, maps and source map lookup --------------------------
        smap = {"version": 3, "sources": ["src/app.ts"], "names": ["f"], "mappings": "AAAA"}
        call(url, "/api/deployments", {"app": "shop", "version": "1.0", "revision": "r1",
                                       "asset": "app.js", "map": smap}, token=ALICE, expect=200)
        time.sleep(0.02)
        call(url, "/api/deployments", {"app": "shop", "version": "2.0", "revision": "r2"}, token=ALICE, expect=200)
        _, deps = call(url, "/api/deployments?app=shop", token=CAROL, expect=200)
        assert [d[0] for d in deps] == ["2.0", "1.0"], deps
        assert deps[0][1] == "r2" and deps[0][3] == 0 and deps[1][1] == "r1" and deps[1][3] == 1, deps
        _, m = call(url, "/api/deployments?app=shop&version=1.0&asset=app.js", token=CAROL, expect=200)
        assert m == smap
        call(url, "/api/deployments?app=shop&version=1.0&asset=missing.js", token=CAROL, expect=404)
        for bad in [
            {"app": "shop", "version": "bad1", "revision": "r", "asset": "a.js",
             "map": {"version": 2, "sources": [], "mappings": ""}},
            {"app": "shop", "version": "bad2", "revision": "r", "asset": "a.js",
             "map": {"version": 3, "sources": []}},
            {"app": "shop", "version": "bad3", "revision": "r", "asset": "a.js",
             "map": {"version": 3, "sources": {}, "mappings": ""}},
            {"app": "shop", "version": "bad4", "revision": "r", "asset": "a/b.js", "map": smap},
            {"app": "shop", "version": "bad5", "revision": "r", "asset": "a.js"},
            {"app": "shop", "version": "bad6", "revision": "r", "map": smap},
            {"app": "shop", "version": "", "revision": "r"},
            {"app": "shop", "version": "bad7", "revision": ""},
        ]:
            call(url, "/api/deployments", bad, token=ALICE, expect=400)
        _, deps2 = call(url, "/api/deployments?app=shop", token=CAROL, expect=200)
        assert {d[0] for d in deps2} == {"1.0", "2.0"}, deps2

        with tempfile.TemporaryDirectory() as maps:
            with open(os.path.join(maps, "entry.mjs.map"), "w") as f:
                json.dump(dict(smap, sourcesContent=["private"]), f)
            subprocess.run(["python3", "scripts/upload.py", "shop", "3.0", "rev", maps],
                           cwd=ROOT, check=True, env=dict(os.environ, FINCH_PORT=url.split(":")[-1].strip("/"), FINCH_ADMIN_TOKEN=ALICE))
            _, uploaded = call(url, "/api/deployments?app=shop&version=3.0&asset=entry.mjs", token=CAROL, expect=200)
            assert uploaded == smap

        # --- issue notes ------------------------------------------------------
        _, errs = call(url, "/api/events?app=shop&kind=error", token=CAROL, expect=200)
        fps = {e["fingerprint"] for e in errs}
        assert fps == {"Checkout timeout", "Checkout timeout #"}, fps
        fp = "Checkout timeout"
        q = quote(fp)
        assert call(url, f"/api/notes?app=shop&fingerprint={q}", token=CAROL, expect=200)[1] == []
        call(url, "/api/notes", {"app": "shop", "fingerprint": fp, "body": "   "}, token=BOB, expect=400)
        call(url, "/api/notes", {"app": "shop", "fingerprint": fp, "body": "x" * 4001}, token=BOB, expect=400)
        call(url, "/api/notes", {"app": "shop", "fingerprint": "nope", "body": "hi"}, token=BOB, expect=404)
        call(url, "/api/notes", {"app": "noapp", "fingerprint": fp, "body": "hi"}, token=BOB, expect=404)
        call(url, "/api/notes", {"app": "shop", "fingerprint": fp, "body": "investigating"}, token=CAROL, expect=403)
        t0 = int(time.time() * 1000)
        call(url, "/api/notes", {"app": "shop", "fingerprint": fp, "body": "investigating"}, token=BOB, expect=200)
        call(url, "/api/notes", {"app": "shop", "fingerprint": fp, "body": "y" * 4000}, token=ALICE, expect=200)
        _, notes = call(url, f"/api/notes?app=shop&fingerprint={q}", token=CAROL, expect=200)
        assert len(notes) == 2, notes
        assert notes[0][0] == "alice" and notes[0][1] == "y" * 4000 and notes[0][2] >= t0, notes[0]
        assert notes[1][0] == "bob" and notes[1][1] == "investigating", notes[1]
        assert call(url, f"/api/notes?app=shop&fingerprint={quote('Checkout timeout #')}",
                    token=CAROL, expect=200)[1] == []
        assert call(url, "/api/notes?app=shop", token=CAROL, expect=200)[1] == []

        # editor may maintain issue status
        call(url, "/api/issues", {"app": "shop", "fingerprint": fp, "status": "resolved"}, token=BOB, expect=200)
        call(url, "/api/issues", {"app": "shop", "fingerprint": fp, "status": "bogus"}, token=BOB, expect=400)
        call(url, "/api/issues", {"app": "shop", "fingerprint": "nope", "status": "resolved"}, token=BOB, expect=404)
        call(url, "/api/issues", {"app": "shop", "fingerprint": fp, "status": "open"}, token=CAROL, expect=403)

        # --- event filters ------------------------------------------------------
        def events(qs):
            return call(url, "/api/events?app=shop&" + qs, token=CAROL, expect=200)[1]

        assert len(events("name=signup")) == 2 and all(e["name"] == "signup" for e in events("name=signup"))
        assert len(events("platform=web")) == 9 and events("platform=ios") == []
        assert len(events("page=%2Fpay")) == 3
        assert len(events("version=1.0&kind=custom&name=paid")) == 1
        assert events("version=9.9") == []
        assert len(events("page=%2Fpay&kind=error")) == 2
        home = events("page=%2Fhome")
        assert len(home) == 1 and home[0]["page"] == "/home", home
        assert all("?" not in e["page"] for e in events(""))

        # --- batch validation and rollback ---------------------------------------
        before_total = call(url, "/api/report?app=shop", token=CAROL, expect=200)[1]["totals"][0]
        call(url, "/trackweb", {"baseInfo": base, "eventInfo": [
            {"eventType": "pv", "eventUid": "roll1", "triggerPageUrl": "/"}, {}]}, expect=400)
        call(url, "/trackweb", {"baseInfo": base, "eventInfo": [
            {"eventType": "pv", "eventUid": "roll2", "triggerPageUrl": "/", "appCode": "shop"},
            {"eventType": "pv", "eventUid": "roll3", "appCode": "other"}]}, expect=400)
        for bad in [
            {"baseInfo": base, "eventInfo": []},
            {"baseInfo": base, "eventInfo": [{}] * 501},
            {"baseInfo": base, "eventInfo": [{"eventType": "pv", "triggerTime": -5}]},
            {"baseInfo": base, "eventInfo": [{"eventType": "pv", "triggerTime": "abc"}]},
            {"baseInfo": base, "eventInfo": [{"eventType": "pv", "triggerTime": now + 3600000}]},
        ]:
            call(url, "/trackweb", bad, expect=400)
        after_total = call(url, "/api/report?app=shop", token=CAROL, expect=200)[1]["totals"][0]
        assert after_total == before_total, (before_total, after_total)
        assert "other" not in call(url, "/api/apps", token=CAROL, expect=200)[1]

        # --- daily digest snapshot for today -------------------------------------
        _, daily = call(url, "/api/daily?app=shop", token=CAROL, expect=200)
        td = daily["today"]
        assert td["events"] == before_total, (td, before_total)
        assert td["errors"] == 2 and td["visitors"] == 1 and td["affected"] == 1 and td["previous"] == 0, td
        assert td["invalid"] == 2, td
        assert td["hotspots"][0][:2] == ["1.0", "/pay"] and td["hotspots"][0][3] == 2, td["hotspots"]
        assert isinstance(daily["history"], list)

        # --- pagination and time window ------------------------------------------
        call(url, "/api/apps", {"app": "paging"}, token=ALICE, expect=200)
        tnow = int(time.time() * 1000)
        pev = [{"eventType": "pv", "eventUid": f"p{i}", "triggerPageUrl": "/p",
                "triggerTime": tnow - 100000 + i, "sessionId": "ps"} for i in range(60)]
        pev.append({"eventType": "pv", "eventUid": "old", "triggerPageUrl": "/old",
                    "triggerTime": str(tnow - 25 * 3600000), "sessionId": "ps"})
        _, r = call(url, "/trackweb", {"baseInfo": {"appCode": "paging", "sdkUserUuid": "pu"}, "eventInfo": pev}, expect=200)
        assert r["inserted"] == 61, r
        p1 = call(url, "/api/events?app=paging", token=CAROL, expect=200)[1]
        p2 = call(url, f"/api/events?app=paging&before={p1[-1]['id']}", token=CAROL, expect=200)[1]
        assert len(p1) == 50 and len(p2) == 10, (len(p1), len(p2))
        ids = [e["id"] for e in p1 + p2]
        assert len(set(ids)) == 60 and ids == sorted(ids, reverse=True), ids
        assert all(e["page"] == "/p" for e in p1 + p2)
        assert len(call(url, "/api/events?app=paging&page=%2Fold&hours=168", token=CAROL, expect=200)[1]) == 1
        assert call(url, "/api/events?app=paging&page=%2Fold&hours=24", token=CAROL, expect=200)[1] == []
        assert call(url, "/api/report?app=paging&hours=168", token=CAROL, expect=200)[1]["totals"][0] == 61
        assert call(url, "/api/report?app=paging&hours=24", token=CAROL, expect=200)[1]["totals"][0] == 60

        # --- MCP bridge: new tools ------------------------------------------------
        tool_cases = [
            ("catalog", {"app": "shop"}, "/api/catalog?app=shop"),
            ("panels", {"app": "shop"}, "/api/panels?app=shop"),
            ("apps", {}, "/api/apps"),
            ("releases", {"app": "shop"}, "/api/releases?app=shop"),
            ("report", {"app": "shop"}, "/api/report?app=shop"),
            ("insights", {"app": "shop"}, "/api/insights?app=shop"),
            ("events", {"app": "shop"}, "/api/events?app=shop"),
        ]
        reqs = [json.dumps({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {}})]
        reqs.append(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}))
        idx = 2
        for name, args, _ in tool_cases:
            reqs.append(json.dumps({"jsonrpc": "2.0", "id": idx, "method": "tools/call",
                                    "params": {"name": name, "arguments": args}}))
            idx += 1
        reqs.append(json.dumps({"jsonrpc": "2.0", "id": idx, "method": "tools/call",
                                "params": {"name": "daily", "arguments": {"app": "shop"}}}))
        daily_id = idx
        idx += 1
        reqs.append(json.dumps({"jsonrpc": "2.0", "id": idx, "method": "tools/call",
                                "params": {"name": "catalog", "arguments": {}}}))
        missing_id = idx
        idx += 1
        reqs.append(json.dumps({"jsonrpc": "2.0", "id": idx, "method": "tools/call",
                                "params": {"name": "nope", "arguments": {}}}))
        unknown_tool = idx
        idx += 1
        reqs.append(json.dumps({"jsonrpc": "2.0", "id": idx, "method": "bogus/method"}))
        unknown_method = idx
        # notification must not produce a reply
        reqs.append(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        payload = "not json\n" + "".join(r + "\n" for r in reqs)
        port = url.rsplit(":", 1)[1]
        out = subprocess.run([BIN, "mcp"], cwd=ROOT,
                             env=clean_env(FINCH_PORT=port, FINCH_MCP_TOKEN=CAROL),
                             input=payload.encode(), capture_output=True, timeout=30)
        assert out.returncode == 0, out.stderr
        replies = [json.loads(l) for l in out.stdout.decode().splitlines() if l.strip()]
        assert replies[0]["id"] is None and replies[0]["error"]["code"] == -32700, replies[0]
        by_id = {r["id"]: r for r in replies[1:]}
        assert set(by_id) == {0, 1, 2, 3, 4, 5, 6, 7, 8, daily_id, missing_id, unknown_tool, unknown_method}, by_id.keys()
        tools = [t["name"] for t in by_id[1]["result"]["tools"]]
        assert tools == ["catalog", "daily", "panels", "apps", "releases", "report", "insights", "events"], tools
        for i, (name, args, http_path) in enumerate(tool_cases):
            r = by_id[2 + i]
            assert not r["result"]["isError"], (name, r)
            via_mcp = json.loads(r["result"]["content"][0]["text"])
            via_http = call(url, http_path, token=CAROL, expect=200)[1]
            if name == "report":
                # start is derived from the request clock, so it advances between calls
                via_mcp.pop("start"), via_http.pop("start")
            assert via_mcp == via_http, name
        r = by_id[daily_id]
        assert not r["result"]["isError"], r
        assert json.loads(r["result"]["content"][0]["text"]) == call(url, "/api/daily?app=shop", token=CAROL, expect=200)[1]
        assert by_id[missing_id]["result"]["isError"] is True, by_id[missing_id]
        assert by_id[unknown_tool]["error"]["code"] == -32602
        assert by_id[unknown_method]["error"]["code"] == -32601
        # MCP without token on member-protected server
        bare = subprocess.run([BIN, "mcp"], cwd=ROOT, env=clean_env(FINCH_PORT=port),
                              input=(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                 "params": {"name": "apps", "arguments": {}}}) + "\n").encode(),
                              capture_output=True, timeout=30)
        resp = json.loads(bare.stdout.decode().splitlines()[0])
        assert resp["result"]["isError"] is True, resp
    finally:
        stop(proc)


def test_digest(tmp):
    calls = []

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            calls.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"choices": [{"message": {"content": "mock analysis"}}]}).encode())

        def log_message(self, *args):
            pass

    model = HTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    admin = "admin-digest-0123456789"
    db = tmp + "/digest.db"
    env = dict(
        FINCH_DB=db,
        FINCH_STRICT="1",
        FINCH_ADMIN_TOKEN=admin,
        FINCH_AI_DAILY="1",
        FINCH_AI_URL=f"http://127.0.0.1:{model.server_port}/completions",
        FINCH_AI_MODEL="mock",
    )
    proc = None
    try:
        url, proc = start(**env)
        call(url, "/api/apps", {"app": "dapp"}, token=admin, expect=200)
        call(url, "/api/apps", {"app": "clean"}, token=admin, expect=200)
        now = int(time.time() * 1000)
        ystart = (now // DAY - 1) * DAY
        tstart = now // DAY * DAY
        base = {"appCode": "dapp", "sdkUserUuid": "u1", "sessionId": "s1",
                "appVersion": "1.0", "platform": "web"}
        call(url, "/trackweb", {"baseInfo": base, "eventInfo": [
            {"eventType": "pv", "triggerPageUrl": "/home", "triggerTime": ystart + 1000},
            {"eventType": "pv", "triggerPageUrl": "/pay", "triggerTime": ystart + 2000},
            {"eventType": "error", "errMessage": "Boom", "triggerPageUrl": "/pay", "triggerTime": ystart + 3000},
            {"eventType": "pv", "triggerPageUrl": "/today", "triggerTime": max(now - 1000, tstart)},
        ]}, expect=200)
        call(url, "/trackweb", {"baseInfo": {"appCode": "clean", "sdkUserUuid": "c1", "sessionId": "cs"},
                                "eventInfo": [{"eventType": "pv", "triggerPageUrl": "/", "triggerTime": max(now - 1000, tstart)}]}, expect=200)
        _, d = call(url, "/api/daily?app=dapp", token=admin, expect=200)
        td = d["today"]
        assert td["events"] == 1 and td["errors"] == 0 and td["affected"] == 0, td
        assert td["previous"] == 1 and td["visitors"] == 1, td
        assert calls == [], calls

        # restart: startup archive writes yesterday's digest and calls the model once
        stop(proc)
        url, proc = start(**env)
        history = []
        deadline = time.time() + 8
        while time.time() < deadline:
            _, d = call(url, "/api/daily?app=dapp", token=admin, expect=200)
            history = d["history"]
            if history:
                break
            time.sleep(0.1)
        assert history, "yesterday digest was not archived"
        h = history[0]
        assert h["start"] == ystart, (h, ystart)
        assert h["events"] == 3 and h["errors"] == 1 and h["previous"] == 0, h
        assert h["visitors"] == 1 and h["affected"] == 1 and h["invalid"] == 0, h
        assert h["hotspots"] == [["1.0", "/pay", "web", 1, 1]], h["hotspots"]
        assert h.get("analysis") == "mock analysis", h
        assert len(calls) == 1, calls
        assert json.loads(calls[0]["messages"][1]["content"]) == [["1.0", 1, 1, 1]], calls[0]
        _, dc = call(url, "/api/daily?app=clean", token=admin, expect=200)
        assert dc["history"] and dc["history"][0]["events"] == 0 and "analysis" not in dc["history"][0], dc
        assert len(calls) == 1

        # second restart must not recompute or re-call the model
        stop(proc)
        url, proc = start(**env)
        time.sleep(0.6)
        _, d = call(url, "/api/daily?app=dapp", token=admin, expect=200)
        assert len(d["history"]) == 1 and len(calls) == 1, (d["history"], calls)

        # digest retention boundary: keep 30 days, drop older
        today = int(time.time() * 1000) // DAY
        with sqlite3.connect(db, timeout=5) as conn:
            conn.execute("INSERT OR REPLACE INTO digests VALUES('dapp', ?, '{\"old\":1}')", (today - 31,))
            conn.execute("INSERT OR REPLACE INTO digests VALUES('dapp', ?, '{\"keep\":1}')", (today - 30,))
        stop(proc)
        url, proc = start(**env)
        time.sleep(0.6)
        with sqlite3.connect(db, timeout=5) as conn:
            days = [r[0] for r in conn.execute("SELECT day FROM digests WHERE app='dapp' ORDER BY day")]
        assert (today - 31) not in days and (today - 30) in days and (today - 1) in days, days
    finally:
        if proc:
            stop(proc)
        model.shutdown()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        test_startup_validation(tmp)
        print("member and write-key validation passed")
        test_workspace(tmp)
        print("workspace, catalog, panels, notes, deployments, events, digest, MCP passed")
        test_digest(tmp)
        print("daily digest archive and retention passed")
