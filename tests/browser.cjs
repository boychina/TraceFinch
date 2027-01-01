const { chromium } = require("playwright-core"),
  z = require("zlib"),
  assert = require("assert");
const fs = require("node:fs"),
  os = require("node:os"),
  path = require("node:path");
(async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "finch-ui-"));
  const proc = require("node:child_process").spawn(
    "target/debug/tracefinch",
    [],
    {
      env: {
        PATH: process.env.PATH,
        FINCH_DB: path.join(dir, "test.db"),
        FINCH_PORT: "0",
        FINCH_REPLAY: "1",
        FINCH_ADMIN_TOKEN: "admin-test-123456",
        FINCH_STRICT: "1"
      }
    }
  );
  let b;
  try {
    const [start] = await require("node:events").once(proc.stdout, "data");
    const url = start.toString().split(" ")[1];
    b = await chromium.launch({ channel: "chrome" });
    const errors = [];
    const p = await b.newPage();
    p.on("pageerror", e => errors.push(e.message));
    p.setDefaultTimeout(15000);
    await p.setContent("<p>TraceFinch Replay Fixture</p>");
    await p.addScriptTag({
      path: path.join(
        path.dirname(require.resolve("rrweb")),
        "rrweb.umd.min.cjs"
      )
    });
    const events = await p.evaluate(async () => {
      const a = [];
      const stop = rrweb.record({ emit: e => a.push(e) });
      document.querySelector("p").append(" test");
      await new Promise(r => setTimeout(r, 250));
      stop();
      return a;
    });
    const recordscreen = z
      .gzipSync(
        Buffer.from(Buffer.from(JSON.stringify(events)).toString("base64"))
      )
      .toString("base64");
    await p.goto(url);
    await p.fill("#token", "admin-test-123456");
    await p.click("#signin button");
    p.once("dialog", d => d.accept("A"));
    await p.click("#manage");
    await p.waitForSelector("#toggle");
    const res = await p.request.post(url + "/trackweb", {
      data: {
        baseInfo: { appCode: "A", sessionId: "s", appVersion: "v2" },
        eventInfo: [
          {
            eventType: "error",
            errMessage: "Test",
            errStack: "at a (a.js:1:1)",
            recordscreen
          }
        ]
      }
    });
    assert(res.ok());
    const uploaded = await p.request.post(url + "/api/deployments", {
      headers: { Authorization: "Bearer admin-test-123456" },
      data: {
        app: "A",
        version: "v2",
        revision: "abc",
        asset: "a.js",
        map: { version: 3, sources: ["auto.ts"], names: [], mappings: "AAAA" }
      }
    });
    assert(uploaded.ok());
    await p.click("#reload");
    await p.click("#table button");
    await p.waitForSelector("text=auto.ts:1:1");
    await p.setInputFiles("#map", {
      name: "a.map",
      mimeType: "application/json",
      buffer: Buffer.from(
        JSON.stringify({
          version: 3,
          sources: ["source.ts"],
          names: [],
          mappings: "AAAA"
        })
      )
    });
    await p.waitForSelector("text=source.ts:1:1");
    console.log("map ok");
    await p
      .frameLocator("#replay iframe")
      .locator(".rr-player")
      .waitFor();
    console.log("player mounted");
    await p
      .frameLocator("#replay iframe")
      .frameLocator("iframe")
      .getByText("TraceFinch Replay Fixture")
      .waitFor();
    await p.click("#detail button");
    await p.click("#demo");
    await p.waitForSelector("text=360");
    await p
      .locator("#cards button")
      .last()
      .click();
    assert.equal(await p.innerText("#chartTitle"), "错误事件趋势");
    assert.equal(await p.locator("#bars button").count(), 24);
    await p
      .locator("#cards button")
      .first()
      .click();
    if (process.env.FINCH_PREVIEW)
      await p.screenshot({ path: process.env.FINCH_PREVIEW });
    await p.setViewportSize({ width: 390, height: 844 });
    assert(
      await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth)
    );
    await p.setViewportSize({ width: 1280, height: 800 });
    for (const tab of [
      "访客",
      "路径",
      "自定义事件",
      "漏斗",
      "留存",
      "性能与回归",
      "版本调查",
      "错误分组"
    ]) {
      await p
        .locator("#tabs")
        .getByText(tab, { exact: true })
        .click();
      await p.waitForSelector("#table td");
      if (tab === "性能与回归") {
        await p.selectOption("#target", "2.0");
        await p.selectOption("#baseline", "1.0");
        await p.click("#compare");
        await p
          .locator("#table")
          .getByText(/回归提示/)
          .first()
          .waitFor();
        await p
          .locator("#table button")
          .first()
          .click();
        await p
          .locator("#table td")
          .getByText("2.0", { exact: true })
          .first()
          .waitFor();
      }
      if (tab === "漏斗") {
        await p
          .locator("#table button")
          .first()
          .click();
        await p.getByText("访客 · 点击查看时间线").waitFor();
        await p
          .locator("#table button")
          .first()
          .click();
        await p.getByText("发生时间 ↑").waitFor();
      }
      console.log(tab, (await p.innerText("#table")).slice(0, 64));
    }
    const saved = p.waitForResponse(r => r.url().endsWith("/api/issues"));
    await p
      .locator("#table select")
      .first()
      .selectOption("resolved");
    assert((await saved).ok());
    await p
      .getByText("备注", { exact: true })
      .first()
      .click();
    await p.fill("#editForm textarea", "verified");
    const save = async () => {
      await p.click("#editForm button");
      await p.waitForSelector("#editor", { state: "hidden" });
    };
    await save();
    await p
      .getByText("备注", { exact: true })
      .first()
      .click();
    await p
      .locator("#prior")
      .getByText(/verified/)
      .waitFor();
    await p.click("#editor > button");
    const tab = async name =>
      p
        .locator("#tabs")
        .getByText(name, { exact: true })
        .click();
    await tab("埋点字典");
    await p.click("#tools button");
    await p.fill("[name=name]", "refund");
    await p.fill("[name=fields]", JSON.stringify({ amount: "number" }));
    await save();
    await p
      .locator("#table")
      .getByText("refund")
      .waitFor();
    await tab("分群看板");
    await p.click("#tools button");
    await p.fill("[name=title]", "Version A");
    await p.fill("[name=version]", "2.0");
    await save();
    await p.getByText("Version A", { exact: true }).click();
    await p
      .locator("#table td")
      .getByText("2.0", { exact: true })
      .first()
      .waitFor();
    await tab("应用日报");
    await p
      .locator("#table")
      .getByText("查看", { exact: true })
      .first()
      .waitFor();
    await tab("发布记录");
    await p.getByText("登记发布", { exact: true }).waitFor();
    await tab("数据仓库");
    await p.getByText(/当前使用 SQLite/).waitFor();
    assert.equal(
      await p.locator('link[rel="icon"]').getAttribute("href"),
      "/favicon.svg"
    );
    await p.addScriptTag({ url: url + "/finch.js" });
    assert.deepStrictEqual(
      await p.evaluate(async () => {
        const sdk = window.TraceFinch({
          appCode: document.querySelector("#app").value,
          dsn: "/trackweb",
          visitor: "test-visitor",
          plugins: [
            e =>
              e.eventName === "drop"
                ? null
                : { ...e, eventName: "sdk-integration" }
          ]
        });
        const accepted = [sdk.track("drop"), sdk.track("buy")];
        await sdk.stop();
        return accepted;
      }),
      [false, true]
    );
    await tab("实时监控");
    await p
      .locator("#table")
      .getByText("sdk-integration")
      .first()
      .waitFor();
    assert.equal(await p.locator(".minutes div").count(), 15);
    await p.getByText("暂停刷新", { exact: true }).click();
    await p.getByText("继续刷新", { exact: true }).click();
    await tab("人群留存");
    await p.getByLabel("首次自定义事件").fill("sdk-integration");
    await p.getByText("分析人群", { exact: true }).click();
    await p
      .locator("#table .heat")
      .first()
      .waitFor({ state: "detached" });
    await p
      .locator("#table th")
      .getByText("入群日期")
      .waitFor();
    await tab("成员审计");
    await p
      .locator("#table")
      .getByText("/api/apps", { exact: true })
      .first()
      .waitFor();
    await p.click("#toggle");
    await p.waitForSelector("text=恢复采集");
    assert.deepStrictEqual(errors, []);
    console.log("Browser tests passed");
  } finally {
    proc.kill();
    fs.rmSync(dir, { recursive: true, force: true });
    await b?.close();
  }
})();
