"""Loopback benchmark against the release binary with an isolated WAL database."""
import concurrent.futures, json, os, statistics, subprocess, tempfile, time
from urllib.request import urlopen

batches, size, concurrency = 120, 100, 4
with tempfile.TemporaryDirectory() as tmp, subprocess.Popen(
        [os.getenv("FINCH_BIN", "target/release/tracefinch")], stdout=subprocess.PIPE,
        env=dict(PATH=os.environ["PATH"], FINCH_DB=tmp+"/bench.db", FINCH_PORT="0")) as p:
    try:
        url = p.stdout.readline().decode().split()[1]

        def write(i):
            body = json.dumps({"baseInfo": {"appCode": "bench","sdkUserUuid":str(i),
                               "sessionId":str(i)}, "eventInfo":[
                {"eventType":"pv","eventUid":f"{i}-{j}","triggerPageUrl":"/shop"}
                for j in range(size)]}).encode()
            start = time.perf_counter()
            assert json.load(urlopen(url+"/trackweb", body, timeout=20))["inserted"] == size
            return 1000*(time.perf_counter()-start)

        start = time.perf_counter()
        with concurrent.futures.ThreadPoolExecutor(concurrency) as pool:
            samples = list(pool.map(write, range(batches)))
        rate = size*batches/(time.perf_counter()-start)
        queries = []
        for _ in range(10):
            start = time.perf_counter()
            r = json.load(urlopen(url+"/api/report?app=bench&hours=168"))
            queries.append(1000*(time.perf_counter()-start))
            assert r["totals"] == [batches*size,batches*size,batches,batches,0]
            assert sum(r["series"][0]) == batches*size
        print(f"{rate:.0f} events/s; POST P95 {sorted(samples)[113]:.1f}ms; "
              f"report median {statistics.median(queries):.1f}ms; {r['totals']}")
    finally:
        p.kill()
