const { chromium } = require("playwright-core"),
  assert = require("node:assert/strict"),
  path = require("node:path"),
  fs = require("node:fs"),
  os = require("node:os");
(async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "tf-sdk-"));
  const server = require("node:child_process").spawn(
    "target/debug/tracefinch",
    [],
    {
      env: {
        PATH: process.env.PATH,
        FINCH_DB: path.join(dir, "sdk.db"),
        FINCH_PORT: "0"
      }
    }
  );
  const site = require("node:http").createServer((req, res) => {
    res.setHeader("Content-Type", "text/html");
    res.end("<button>Order</button>");
  });
  site.listen(0, "127.0.0.1");
  let b;
  try {
    const [line] = await require("node:events").once(server.stdout, "data");
    const url = line.toString().split(" ")[1];
    b = await chromium.launch({ channel: "chrome" });
    for (const xhr of [true, false]) {
      const app = xhr ? "xhr" : "beacon",
        page = await b.newPage();
      await page.goto("http://127.0.0.1:" + site.address().port + "/shop");
      const sent = [];
      page.on("request", r => {
        if (r.url() === url + "/trackweb") sent.push(r.resourceType());
      });
      await page.addScriptTag({
        path:
          process.env.SDK_JS ||
          path.resolve("../web-tracing/packages/core/dist/index.iife.min.js")
      });
      await page.evaluate(
        ({ url, app, xhr }) => {
          WebTracing.init({
            dsn: url + "/trackweb",
            appCode: app,
            appName: "SDK test",
            ext: { appVersion: "release-test" },
            sendTypeByXmlBody: xhr,
            cacheWatingTime: 100
          });
          WebTracing.traceCustomEvent({ eventId: "order_submit" }, true);
        },
        { url, app, xhr }
      );
      let events = [];
      for (let i = 0; i < 50; i++) {
        events = await (await page.request.get(
          url + "/api/events?app=" + app
        )).json();
        if (events.some(e => e.name === "order_submit")) break;
        await page.waitForTimeout(100);
      }
      assert(
        events.some(
          e =>
            e.kind === "custom" &&
            e.name === "order_submit" &&
            e.version === "release-test"
        ),
        JSON.stringify(events)
      );
      assert(sent.includes(xhr ? "xhr" : "ping"));
      console.log(app, sent, events.map(e => e.kind));
      await page.close();
    }
  } finally {
    site.close();
    server.kill();
    await b?.close();
    fs.rmSync(dir, { recursive: true, force: true });
  }
})();
