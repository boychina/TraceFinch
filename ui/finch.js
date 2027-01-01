// Browser SDK. Hooks run in registration order, before data leaves the page.
(function(root) {
  root.TraceFinch = function({
    appCode,
    dsn,
    version,
    visitor,
    session,
    plugins = []
  }) {
    const endpoint = new URL(dsn, location.href);
    if (!appCode || !dsn || !["https:", "http:"].includes(endpoint.protocol))
      throw Error("appCode and HTTP dsn required");
    let queue = [],
      running;
    const id = () =>
      Array.from(crypto.getRandomValues(new Uint8Array(16)), n =>
        n.toString(16).padStart(2, "0")
      ).join("");
    const baseInfo = {
      appCode,
      appVersion: version,
      sdkUserUuid: visitor,
      sessionId: session || id()
    };
    async function send() {
      while (queue.length) {
        const batch = queue.slice(0, 25);
        const response = await fetch(endpoint, {
          method: "POST",
          credentials: "omit",
          body: JSON.stringify({ baseInfo, eventInfo: batch }),
          keepalive: true
        });
        if (!response.ok) throw Error("TraceFinch HTTP " + response.status);
        queue.splice(0, batch.length);
      }
    }
    function flush() {
      if (!running)
        running = send().finally(() => {
          running = undefined;
        });
      return running;
    }
    function track(eventName, properties = {}, eventType = "custom") {
      let event = {
        eventName,
        properties,
        eventType,
        triggerTime: Date.now(),
        triggerPageUrl: location.pathname
      };
      for (const hook of plugins) {
        event = hook(event);
        if (!event) return false;
      }
      event = JSON.parse(JSON.stringify({ ...event, eventUid: id() }));
      if (queue.length >= 500 || new Blob([JSON.stringify(event)]).size > 2000)
        return false;
      queue.push(event);
      if (queue.length >= 25) background();
      return true;
    }
    function background() {
      flush().catch(() => {});
    }
    const timer = setInterval(background, 5000);
    addEventListener("pagehide", background);
    return {
      track,
      flush,
      stop() {
        clearInterval(timer);
        removeEventListener("pagehide", background);
        return flush();
      }
    };
  };
})(window);
