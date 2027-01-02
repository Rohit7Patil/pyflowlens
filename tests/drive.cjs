"use strict";
// Test helper: clicks and types in the page that pyflowlens opened.
//   node drive.cjs <debugging port> <app address> <action>...
// Actions: click:<selector>  fill:<selector>=<text>  wait:<ms>  reload  eval:<code>  title  close

const [port, address, ...actions] = process.argv.slice(2);
const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function findPage() {
  // As long as pyflowlens waits for the app to start, which can be slow on a Mac.
  for (let attempt = 0; attempt < 750; attempt++) {
    try {
      const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
      const page = list.find((t) => t.type === "page" && t.url.startsWith(address));
      if (page) return page;
    } catch { /* not listening yet */ }
    await pause(200);
  }
  throw new Error("the page did not open");
}

(async () => {
  const socket = new WebSocket((await findPage()).webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = reject; });
  let next = 0;
  const waiting = new Map();
  socket.onmessage = (message) => {
    const data = JSON.parse(message.data);
    if (waiting.has(data.id)) waiting.get(data.id)(data);
    if (data.method === "Runtime.exceptionThrown") {
      console.log("page error:", data.params.exceptionDetails.exception?.description || data.params.exceptionDetails.text);
    }
    if (data.method === "Runtime.consoleAPICalled" && ["error", "warning"].includes(data.params.type)) {
      console.log("console:", data.params.args.map((a) => a.value || a.description).join(" ").slice(0, 300));
    }
  };
  const call = (method, params = {}) => new Promise((resolve, reject) => {
    const id = ++next;
    waiting.set(id, (data) => (data.error ? reject(new Error(data.error.message)) : resolve(data.result)));
    socket.send(JSON.stringify({ id, method, params }));
  });
  const value = async (expression) =>
    (await call("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true })).result.value;
  const until = async (expression) => {
    for (let attempt = 0; attempt < 150; attempt++) {
      const found = await value(expression).catch(() => null);
      if (found) return found;
      await pause(200);
    }
    throw new Error("never happened: " + expression);
  };
  const point = (selector) => until(`(() => { const e = document.querySelector(${JSON.stringify(selector)});
    if (!e) return null; e.scrollIntoView({block: "center"}); const r = e.getBoundingClientRect();
    return r.width ? {x: r.x + r.width / 2, y: r.y + r.height / 2} : null; })()`);
  const click = async (selector) => {
    const { x, y } = await point(selector);
    for (const type of ["mousePressed", "mouseReleased"]) {
      await call("Input.dispatchMouseEvent", { type, x, y, button: "left", clickCount: 1 });
    }
  };

  await call("Runtime.enable");
  await until("document.readyState === 'complete'");
  await pause(2200);                       // let the page load count as its own action
  for (const action of actions) {
    const at = action.indexOf(":");
    const kind = at < 0 ? action : action.slice(0, at), target = at < 0 ? "" : action.slice(at + 1);
    if (kind === "click") await click(target);
    else if (kind === "fill") {
      const [selector, text] = target.split(/=(?=[^=\]]*$)/);
      await click(selector);
      await call("Input.insertText", { text });
    } else if (kind === "wait") await pause(Number(target));
    else if (kind === "reload") { await call("Page.reload"); await until("document.readyState === 'complete'"); }
    else if (kind === "eval") console.log("eval:", JSON.stringify(await value(target)));
    else if (kind === "title") console.log("title:", await value("document.title"));
    else if (kind === "close") {            // as if the person closed the window
      const { id } = await findPage();
      await fetch(`http://127.0.0.1:${port}/json/close/${id}`);
      return;
    }
    await pause(2200);
  }
  socket.close();
})().catch((error) => { console.log("drive failed:", error.message); process.exit(1); });
