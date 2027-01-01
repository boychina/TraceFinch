"""Real ClickHouse test against an ephemeral CI service only."""
import json, os, subprocess, tempfile, time, secrets
from urllib.request import urlopen
from urllib.error import HTTPError

with tempfile.TemporaryDirectory() as tmp:
    env = dict(PATH=os.environ["PATH"], FINCH_PORT="0", FINCH_DB=tmp+"/db",
               FINCH_TEAM="ci"+secrets.token_hex(6), FINCH_CH_URL="http://127.0.0.1:8123",
               FINCH_CH_USER="default", FINCH_CH_PASSWORD=os.environ["CLICKHOUSE_PASSWORD"])
    with subprocess.Popen(["target/debug/tracefinch"],stdout=subprocess.PIPE,env=env) as p:
        try:
            base=p.stdout.readline().decode().split()[1]
            payload={"baseInfo":{"appCode":"shop"},"eventInfo":[{"eventType":"pv"}]*3}
            assert json.load(urlopen(base+"/trackweb",json.dumps(payload).encode()))["inserted"]==3
            for _ in range(35):
                try:
                    data=json.load(urlopen(base+"/api/warehouse?app=shop"))
                    if data["pending"]==0 and data["rows"]:
                        assert int(data["rows"][0]["total"])==3 and data["rows"][0]["kind"]=="pv"
                        versions = json.load(urlopen(base+"/api/warehouse?app=shop&breakdown=version"))["rows"]
                        assert len(versions)==1 and int(versions[0]["total"])==3 and int(versions[0]["errors"])==0
                        break
                except HTTPError as e:
                    if e.code!=502: raise
                time.sleep(1)
            else:
                import sqlite3, base64
                from urllib.request import Request
                pending = sqlite3.connect(tmp+"/db").execute("select count(*) from ch_queue").fetchone()[0]
                print(f"::error::Sync timeout, pending={pending}")
                auth = base64.b64encode(("default:"+env["FINCH_CH_PASSWORD"]).encode()).decode()
                try:
                    req=Request(env["FINCH_CH_URL"], b"SELECT event_time,exception FROM system.query_log WHERE exception_code!=0 ORDER BY event_time DESC LIMIT 2", {"Authorization":"Basic "+auth})
                    print("::error::"+str(urlopen(req,timeout=5).read()[:700]))
                except HTTPError as e:
                    print("::error::"+str(e.read()[:300]))
                raise AssertionError("ClickHouse sync timed out")
        finally:
            p.kill()
