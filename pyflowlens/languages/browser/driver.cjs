"use strict";
// Opens Chrome or Edge on the project's app, rewrites its scripts as they load
// and writes down what the page reports. Talks to the browser over a private
// pipe (no network port), and closes it when pyflowlens stops.
//
//   node driver.cjs <address of the app>

const { spawn } = require("child_process");
const fs = require("fs");
const net = require("net");
const os = require("os");
const path = require("path");
const { rewriteScript, rewritePage, builtWithoutMaps } = require("./rewrite.cjs");

const START = process.argv[2];
const BINDING = "__pyflowlensSend";
const events = fs.openSync(path.join(process.env.PYFLOWLENS_EVENTS, `browser-${process.pid}.ndjson`), "a");
const maxSteps = Number(process.env.PYFLOWLENS_MAX_STEPS) || 4000;
const runtime = `globalThis.__pyflowlensMaxSteps=${maxSteps};\n` + fs.readFileSync(path.join(__dirname, "runtime.js"), "utf8");
const say = (text) => process.stderr.write(`pyflowlens: ${text}\n`);

function findBrowser() {
  if (process.env.PYFLOWLENS_BROWSER) return process.env.PYFLOWLENS_BROWSER;
  const candidates = [];
  if (process.platform === "darwin") {
    for (const base of ["/Applications", path.join(os.homedir(), "Applications")]) {
      for (const app of ["Google Chrome", "Microsoft Edge", "Chromium", "Brave Browser"]) {
        candidates.push(path.join(base, `${app}.app`, "Contents", "MacOS", app));
      }
    }
  } else if (process.platform === "win32") {
    for (const base of [process.env.PROGRAMFILES, process.env["PROGRAMFILES(X86)"], process.env.LOCALAPPDATA]) {
      if (!base) continue;
      candidates.push(path.join(base, "Google", "Chrome", "Application", "chrome.exe"),
        path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"));
    }
  } else {
    for (const name of ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge",
      "brave-browser"]) {
      for (const folder of (process.env.PATH || "").split(path.delimiter)) candidates.push(path.join(folder, name));
    }
  }
  return candidates.find((file) => { try { return fs.statSync(file).isFile(); } catch { return false; } });
}

const exe = findBrowser();
if (!exe) {
  say("recording the browser needs Google Chrome or Microsoft Edge. " +
    "If one is installed, set PYFLOWLENS_BROWSER to its full path.");
  process.exit(1);
}

const profile = fs.mkdtempSync(path.join(os.tmpdir(), "pyflowlens-browser-"));
const extra = (process.env.PYFLOWLENS_BROWSER_ARGS || "").split(/\s+/).filter(Boolean);
const browser = spawn(exe, ["--remote-debugging-pipe", `--user-data-dir=${profile}`, "--no-first-run",
  "--no-default-browser-check", "--disable-component-update", ...extra, "about:blank"], { stdio: ["ignore", "ignore", "ignore", "pipe", "pipe"] });
const toBrowser = browser.stdio[3], fromBrowser = browser.stdio[4];
toBrowser.on("error", () => {});

let next = 0, buffered = "", closing = false;
let opened = false, recorded = false, toldAboutMaps = false;
const waiting = new Map();
const pages = new Set();

function call(method, params = {}, sessionId) {
  return new Promise((resolve, reject) => {
    const id = ++next;
    waiting.set(id, { resolve, reject });
    toBrowser.write(JSON.stringify({ id, method, params, sessionId }) + "\0");
  });
}

function close() {
  if (closing) return;
  closing = true;
  call("Browser.close").catch(() => {});
  setTimeout(() => browser.kill(), 3000).unref();
}

function cleanUp(code) {
  try {
    // Windows can hold the files for a moment after the browser has gone.
    fs.rmSync(profile, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
  } catch { /* still in use: it is in the temporary folder */ }
  process.exit(code);
}

browser.on("error", (error) => { say(`could not start ${exe}: ${error.message}`); cleanUp(1); });
browser.on("exit", (code) => {
  if (!closing && code) say(`the browser stopped unexpectedly (exit code ${code})`);
  if (opened && !recorded && !toldAboutMaps) {
    say("nothing was recorded in the browser. If your scripts are bundled, check that the build has source maps.");
  }
  cleanUp(closing ? 0 : code || 0);
});

// Only the app on this computer is rewritten, not other sites someone visits.
function isLocal(address) {
  try {
    const { hostname, protocol } = new URL(address);
    return /^https?:$/.test(protocol) && (hostname === new URL(START).hostname ||
      /^(localhost|127\.\d+\.\d+\.\d+|0\.0\.0\.0|\[::1\])$|\.localhost$/.test(hostname));
  } catch {
    return false;
  }
}

async function fetchText(address) {
  if (!isLocal(address)) throw new Error("not local");
  const response = await fetch(address, { signal: AbortSignal.timeout(15000) });
  if (!response.ok) throw new Error(String(response.status));
  return response.text();
}

let complained = false;

async function paused(request, session) {
  const { requestId, responseStatusCode: status, responseHeaders: headers = [], resourceType } = request;
  try {
    const url = request.request.url;
    if (status === 200 && isLocal(url)) {
      const { body, base64Encoded } = await call("Fetch.getResponseBody", { requestId }, session);
      const type = (headers.find((h) => h.name.toLowerCase() === "content-type") || {}).value || "";
      const charset = /charset=["']?([\w-]+)/i.exec(type);
      const bytes = Buffer.from(body, base64Encoded ? "base64" : "utf8");
      const text = base64Encoded ? new TextDecoder(charset ? charset[1] : "utf-8").decode(bytes) : body;
      let out = null;
      if (resourceType === "Script") {
        out = await rewriteScript(text, url, fetchText);
        if (out === null && !toldAboutMaps && builtWithoutMaps(text)) {
          toldAboutMaps = true;
          say("this build has no source maps, so its code cannot be matched to your files. " +
            'In webpack.config.js set devtool: "eval-source-map", then restart your app.');
        }
      } else if (/html/i.test(type)) out = rewritePage(text);
      if (out !== null) {
        const dropped = new Set(["content-length", "content-encoding", "transfer-encoding", "etag",
          "last-modified", "content-type", "cache-control"]);
        await call("Fetch.fulfillRequest", {
          requestId, responseCode: 200,
          responseHeaders: [...headers.filter((h) => !dropped.has(h.name.toLowerCase())),
            { name: "Content-Type", value: `${type.split(";")[0] || "text/javascript"}; charset=utf-8` },
            { name: "Cache-Control", value: "no-store" }],
          body: Buffer.from(out, "utf8").toString("base64"),
        }, session);
        return;
      }
    }
  } catch (error) {
    if (!complained && !closing) say(`could not record ${request.request.url}: ${error.message}`);
    complained = true;
  }
  await call("Fetch.continueRequest", { requestId }, session).catch(() => {});
}

async function setUp(session, type, waitingForStart) {
  const commands = [];
  const run = (method, params) => commands.push(call(method, params, session).catch(() => {}));
  if (type === "page" || type === "iframe") {
    run("Page.enable");
    run("Runtime.enable");
    run("Runtime.addBinding", { name: BINDING });
    run("Page.addScriptToEvaluateOnNewDocument", { source: runtime });
    run("Page.setBypassCSP", { enabled: true });
    run("Network.enable");
    run("Network.setCacheDisabled", { cacheDisabled: true });
    run("Network.setBypassServiceWorker", { bypass: true });
    run("Fetch.enable", { patterns: [
      { urlPattern: "*", resourceType: "Script", requestStage: "Response" },
      { urlPattern: "*", resourceType: "Document", requestStage: "Response" }] });
    run("Target.setAutoAttach", { autoAttach: true, waitForDebuggerOnStart: true, flatten: true });
  }
  if (waitingForStart) run("Runtime.runIfWaitingForDebugger");
  await Promise.all(commands);
}

let firstPage = null;
const ready = new Promise((resolve) => { firstPage = resolve; });

function handle(message) {
  if (message.id) {
    const found = waiting.get(message.id);
    waiting.delete(message.id);
    if (found) message.error ? found.reject(new Error(message.error.message)) : found.resolve(message.result);
    return;
  }
  const { method, params, sessionId } = message;
  if (method === "Runtime.bindingCalled" && params.name === BINDING) {
    try {
      fs.writeSync(events, params.payload.replace(/\n/g, " ") + "\n");
      recorded = true;
    } catch { /* the viewer is gone */ }
  } else if (method === "Fetch.requestPaused") {
    paused(params, sessionId);
  } else if (method === "Target.attachedToTarget") {
    const { type, targetId } = params.targetInfo;
    const page = type === "page";
    if (page) pages.add(params.sessionId);
    setUp(params.sessionId, type, params.waitingForDebugger).then(() => page && firstPage({ session: params.sessionId, targetId }));
  } else if (method === "Target.detachedFromTarget") {
    if (pages.delete(params.sessionId) && !pages.size) close();     // the last window was closed
  }
}

fromBrowser.setEncoding("utf8");             // never cut a character in half
fromBrowser.on("data", (chunk) => {
  const parts = (buffered + chunk).split("\0");
  buffered = parts.pop();
  for (const part of parts) {
    try { handle(JSON.parse(part)); } catch (error) { say(`browser message not understood: ${error.message}`); }
  }
});

// pyflowlens closes our input when it wants the browser gone.
process.stdin.on("end", close);
process.stdin.on("error", close);
process.stdin.resume();
process.on("SIGINT", close);
process.on("SIGTERM", close);

// Only open a connection: asking for the page would show up as a request of its own.
function listening() {
  const url = new URL(START);
  return new Promise((resolve) => {
    const socket = net.connect({ host: url.hostname.replace(/^\[|\]$/g, ""),
      port: Number(url.port) || (url.protocol === "https:" ? 443 : 80) });
    const answer = (yes) => { socket.destroy(); resolve(yes); };
    socket.setTimeout(3000, () => answer(false));
    socket.once("connect", () => answer(true));
    socket.once("error", () => answer(false));
  });
}

// Gives the app two minutes to start. One attempt can itself take a few seconds.
async function reachable() {
  const began = Date.now();
  let told = false;
  while (!closing && Date.now() - began < 120000) {
    if (await listening()) return true;
    if (!told && Date.now() - began > 5000) {
      told = true;
      say(`waiting for ${START} to answer …`);
    }
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  return false;
}

(async () => {
  await call("Target.setAutoAttach", { autoAttach: true, waitForDebuggerOnStart: true, flatten: true });
  const { session } = await ready;
  if (!(await reachable())) {
    if (!closing) say(`${START} did not answer. Start your app, then run this again.`);
    close();
    return;
  }
  await call("Page.navigate", { url: START }, session);
  opened = true;
  say(`recording ${START} in the browser window that opened. Use your app there.`);
})().catch((error) => {
  if (!closing) say(`could not set up the browser: ${error.message}`);
  close();
});
