"use strict";
// Runs inside the traced Node program: reports calls, lines and variables.
// Looking at a value must never run the program's code, so no getters,
// toString or toJSON are called, and Proxies are left alone.

const fs = require("fs");
const path = require("path");
const util = require("util");
const { AsyncLocalStorage } = require("async_hooks");

const MAX_STEPS = Number(process.env.PYFLOWLENS_MAX_STEPS) || 4000;
const LINKS = new Set(["next", "prev", "left", "right", "children"]);
const output = fs.openSync(path.join(process.env.PYFLOWLENS_EVENTS, `node-${process.pid}-${Date.now()}.ndjson`), "a");
const requests = new AsyncLocalStorage();
const program = { tr: null, stack: [], count: 0 };
const own = new WeakSet();
let ids = 0;
let requestCount = 0;

function send(event) {
  try { fs.writeSync(output, JSON.stringify(event) + "\n"); } catch { /* the viewer is gone */ }
}

const has = (object, key) => Object.getOwnPropertyDescriptor(object, key);

function property(object, key, depth, seen, budget) {
  const found = has(object, key);
  if (!found) return { k: "none", v: "undefined" };
  if (!("value" in found)) return { k: "opaque", v: "getter" };
  return snap(found.value, key, depth, seen, budget);
}

function snap(value, name = "", depth = 0, seen = new Set(), budget = { left: 300 }) {
  if (value === null || value === undefined) return { k: "none", v: String(value) };
  const type = typeof value;
  if (type === "boolean") return { k: "bool", v: String(value) };
  if (type === "number" || type === "bigint") return { k: "num", v: String(value).slice(0, 80) };
  if (type === "string") return { k: "str", v: JSON.stringify(value.slice(0, 160)) + (value.length > 160 ? "…" : "") };
  if (type === "symbol") return { k: "value", v: "symbol" };
  if (util.types.isProxy(value)) return { k: "opaque", v: "Proxy" };
  if (type === "function") {
    const found = has(value, "name");
    return { k: "func", v: (found && found.value) || "function" };
  }
  if (--budget.left < 0) return { k: "more", v: "…" };
  if (seen.has(value)) return { k: "cycle", v: "↺ points back" };
  if (util.types.isDate(value)) {
    const time = Date.prototype.getTime.call(value);
    return { k: "value", v: Number.isNaN(time) ? "Invalid Date" : new Date(time).toISOString() };
  }
  if (util.types.isPromise(value)) return { k: "opaque", v: "Promise" };
  if (util.types.isNativeError(value)) {
    const message = has(value, "message");
    return { k: "error", v: `Error: ${message && typeof message.value === "string" ? message.value.slice(0, 160) : ""}` };
  }
  if (ArrayBuffer.isView(value) || util.types.isAnyArrayBuffer(value)) return { k: "opaque", v: "bytes" };

  const deepest = LINKS.has(name) ? 14 : 3;
  seen.add(value);
  try {
    if (Array.isArray(value)) {
      if (depth >= deepest) return { k: "more", v: `list of ${value.length}` };
      const items = [];
      const inner = LINKS.has(name) ? name : "";
      for (let i = 0; i < Math.min(value.length, 25); i++) {
        const found = has(value, i);
        items.push(found && "value" in found ? snap(found.value, inner, depth + 1, seen, budget) : { k: "none", v: "empty" });
      }
      return { k: "list", n: value.length, i: items };
    }
    if (util.types.isSet(value)) {
      const items = [...Set.prototype.values.call(value)];
      if (depth >= 3) return { k: "more", v: `set of ${items.length}` };
      return { k: "set", n: items.length, i: items.slice(0, 25).map((x) => snap(x, "", depth + 1, seen, budget)) };
    }
    if (util.types.isMap(value)) {
      const entries = [...Map.prototype.entries.call(value)];
      if (depth >= 3) return { k: "more", v: `map of ${entries.length}` };
      return { k: "dict", cls: "Map", n: entries.length, e: entries.slice(0, 25).map(([key, item]) =>
        [snap(key, "", depth + 1, seen, budget).v || "key", snap(item, typeof key === "string" ? key : "", depth + 1, seen, budget)]) };
    }
    const proto = Object.getPrototypeOf(value);
    const plain = proto === Object.prototype || proto === null;
    const builder = plain ? null : has(proto, "constructor");
    const className = builder && builder.value ? builder.value.name : "Object";
    if (!plain && !(builder && own.has(builder.value))) return { k: "opaque", v: className };
    if (depth >= deepest) return { k: "more", v: className };
    const keys = Object.keys(value);
    const pairs = keys.slice(0, 25).map((key) => [key, property(value, key, depth + 1, seen, budget)]);
    return plain ? { k: "dict", n: keys.length, e: pairs } : { k: "obj", cls: className, a: pairs };
  } finally {
    seen.delete(value);
  }
}

// `getters` is {name: () => variable}; one that is not ready yet is left out.
function read(getters) {
  const out = {};
  for (const name of Object.keys(getters || {})) {
    try {
      const value = getters[name]();
      if (typeof value !== "function") out[name] = snap(value, name.replace("global ", ""));
    } catch { /* not initialised yet */ }
  }
  return out;
}

class Frame {
  constructor(context) {
    this.context = context;
    this.id = ++ids;
    this.paused = false;
    this.done = false;
  }
  get muted() { return this.context.count > MAX_STEPS; }
  remove() {
    const at = this.context.stack.lastIndexOf(this);
    if (at >= 0) this.context.stack.splice(at, 1);
  }
  wake(line) {
    if (!this.paused) return;
    this.paused = false;
    this.context.stack.push(this);
    send({ e: "resume", id: this.id, line });
  }
  line(number, getters) {
    this.wake(number);
    this.context.count++;
    if (!this.muted) send({ e: "line", id: this.id, line: number, vars: read(getters) });
  }
  test(number, getters, value) {
    this.line(number, getters);
    return value;
  }
  pause(number, getters, value) {
    send({ e: "suspend", id: this.id, line: number, vars: read(getters) });
    this.paused = true;
    this.remove();
    return value;
  }
  resume(value) {
    this.wake();
    return value;
  }
  ret(number, getters, value) {
    this.value = snap(value);
    this.final = read(getters);
    return value;
  }
  end(getters) { this.final = read(getters); }
  raise(error) {
    let text = "an error";
    try {
      const shown = snap(error);
      text = shown.v || (error && error.constructor && error.constructor.name) || text;
    } catch { /* keep the general text */ }
    this.error = text;
  }
  exit() {
    if (this.done) return;
    this.wake();
    this.done = true;
    this.remove();
    if (this.error !== undefined) send({ e: "raise", id: this.id, exc: this.error });
    else send({ e: "return", id: this.id, value: this.value || { k: "none", v: "undefined" }, vars: this.final });
  }
}

const silent = { line() {}, test: (n, g, v) => v, pause: (n, g, v) => v, resume: (v) => v,
  ret: (n, g, v) => v, end() {}, raise() {}, exit() {} };

function start(file, name, line, isAsync, getters, isModule) {
  const context = requests.getStore() || program;
  if (context.count > MAX_STEPS) return silent;
  context.count++;
  const frame = new Frame(context);
  const parent = context.stack[context.stack.length - 1];
  send({ e: "call", id: frame.id, parent: parent ? parent.id : null, tr: context.tr, file, fn: name,
    def: line, line, async: isAsync, module: isModule, vars: read(getters) });
  context.stack.push(frame);
  return frame;
}

function watchRequests() {
  for (const name of ["http", "https"]) {
    const server = require(name).Server.prototype;
    const emit = server.emit;
    server.emit = function (event, request, response) {
      if (event !== "request" || requests.getStore()) return emit.apply(this, arguments);
      const tr = `${process.pid}-${++requestCount}`;
      const [route, query] = String(request.url).split(/\?(.*)/s);
      send({ e: "request", tr, method: request.method, path: route, query: query || "",
        origin: String(request.headers.referer || request.headers.origin || "").split("?")[0] });
      response.once("close", () => send({ e: "done", tr, status: response.statusCode }));
      return requests.run({ tr, stack: [], count: 0 }, () => emit.apply(this, arguments));
    };
  }
}

module.exports = {
  enter: (file, name, line, isAsync, getters) => start(file, name, line, isAsync, getters, false),
  module: (file) => start(file, "", 1, false, null, true),
  own: (type) => own.add(type),
  watchRequests,
};
