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
                        break
                except HTTPError as e:
                    if e.code!=502: raise
                time.sleep(1)
            else:
                raise AssertionError("ClickHouse sync timed out")
        finally:
            p.kill()
