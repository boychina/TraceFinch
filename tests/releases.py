"""Version comparison, metric provenance and issue isolation."""
import json
import os
import subprocess
import tempfile
from urllib.request import urlopen

with tempfile.TemporaryDirectory() as root:
    env = dict(PATH=os.environ["PATH"], FINCH_PORT="0", FINCH_DB=root + "/test.db")
    with subprocess.Popen(["target/debug/tracefinch"], stdout=subprocess.PIPE, env=env) as proc:
        try:
            url = proc.stdout.readline().decode().split()[1]

            def api(path, body=None):
                data = None if body is None else json.dumps(body).encode()
                return json.load(urlopen(url + path, data, timeout=10))

            for version, factor in [("old", 1), ("new", 2)]:
                batch = [{"eventType":"performance","eventId":"page","ttfb":str(i*factor),
                          "cls":0.12,"inp":-1,"eventUid":version+str(i),
                          "sessionId":str(i)} for i in range(1,21)]
                batch += [dict(batch[0]), {"eventType":"error","errMessage":"shared","sessionId":"2"},
                          {"eventType":"performance","eventId":"resource","duration":80},
                          {"eventType":"performance","eventId":"server","duration":50}]
                if version == "new":
                    batch.append({"eventType":"error","errMessage":"introduced",
                                  "triggerPageUrl":"/pay?private=yes","sessionId":"3"})
                res = api("/trackweb", {"baseInfo":{"appCode":"demo","ext":{"appVersion":version}},
                                        "eventInfo":batch})
                assert res["duplicates"] == 1
            r = api("/api/releases?app=demo&target=new&baseline=old")
            m = r["metrics"]
            assert m["ttfb"]["target"] == {"n":20,"p50":20,"p75":30,"p95":38}
            assert m["ttfb"]["baseline"]["p75"] == 15
            assert m["ttfb"]["regression"] and m["ttfb"]["delta"] == 1
            assert not m["resource"]["regression"]
            assert "inp" not in m and m["cls"]["target"]["p50"] == 0.12
            assert m["resource"]["target"]["p75"] == 80
            assert m["server"]["target"]["p75"] == 50
            assert r["newIssues"] == [["introduced",1,1,"/pay"]], r
            assert ["new",20,2] in r["versions"] and ["old",20,1] in r["versions"]
            assert not api("/api/releases?app=empty")["metrics"]
            assert not api("/api/events?app=demo&version=old&fingerprint=introduced")
            assert len(api("/api/events?app=demo&version=new&fingerprint=introduced"))==1
        finally:
            proc.kill()
print("Release comparison passed")
