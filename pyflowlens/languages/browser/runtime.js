// Runs inside the page being recorded, before any of its scripts. Reports calls,
// lines and variables, and groups them by what the person did: one walkthrough
// per page load, click, form submission and so on.
// Looking at a value must never run the page's code, so no getters, toString or
// toJSON are called.
(() => {
  "use strict";
  const binding = globalThis.__pyflowlensSend;
  if (globalThis.__pyfl || typeof binding !== "function") return;

  const MAX_STEPS = globalThis.__pyflowlensMaxSteps || 4000;
  const QUIET = 1500;                 // this long with nothing happening ends an action
  const LINKS = new Set(["next", "prev", "left", "right", "children"]);
  const page = Math.random().toString(36).slice(2, 8);
  const realTimeout = globalThis.setTimeout.bind(globalThis);
  const realInterval = globalThis.setInterval.bind(globalThis);
  const realFrame = globalThis.requestAnimationFrame && globalThis.requestAnimationFrame.bind(globalThis);
  const now = () => performance.now();
  const own = new WeakSet();          // classes declared by the project
  const running = [];                 // frames executing now, innermost last
  const open = new Set();             // actions not yet reported as finished
  let ids = 0, actions = 0, override = null, frameLoop = false, animation = null;
  let previous = { at: -1000, type: "" };

  function send(event) {
    try { binding(JSON.stringify(event)); } catch { /* the recorder is gone */ }
  }

  // ---- which action does work belong to? ---------------------------------

  const action = (label) => ({ tr: `${page}-${++actions}`, label, at: Date.now(), count: 0, last: now(), pending: 0,
    sent: false, loading: false, gesture: "" });
  let current = action(`Page load ${location.pathname}`);
  current.loading = document.readyState !== "complete";
  const loading = current;
  addEventListener("load", () => { loading.loading = false; loading.last = now(); });

  function context() {
    if (running.length) return running[running.length - 1].context;
    if (override) return override;
    if (!current.loading && !current.pending && now() - current.last > QUIET) {
      current = action("Timer or background work");
    }
    return current;
  }

  function touch(one) {
    one.last = now();
    if (!one.sent) {
      one.sent = true;
      send({ e: "action", tr: one.tr, label: one.label, at: one.at });
    }
    open.add(one);
  }

  function finish(force) {
    for (const one of open) {
      if (force || (!one.pending && !one.loading && now() - one.last > QUIET)) {
        open.delete(one);
        send({ e: "done", tr: one.tr });
      }
    }
  }
  realInterval(() => finish(false), 400);
  addEventListener("pagehide", () => finish(true));

  function named(element) {
    if (!element || element === window || element === document) return "the page";
    const target = (element.closest && element.closest("button, a, input, select, textarea, [role=button], label, form"))
      || element;
    const tag = (target.localName || "element");
    const read = (name) => (target.getAttribute && target.getAttribute(name)) || "";
    let text = read("aria-label");
    // What someone typed is never used as a name: only what the page calls the field.
    if (!text && tag === "input" && /^(button|submit|reset)$/i.test(read("type"))) text = read("value");
    if (!text && (tag === "button" || tag === "a" || tag === "label" || read("role") === "button")) {
      text = (target.textContent || "").replace(/\s+/g, " ").trim();
    }
    text = text || read("name") || read("id") || read("placeholder") || read("title");
    return text ? `${tag} “${text.slice(0, 30)}”` : tag;
  }

  const VERBS = { click: "Click", dblclick: "Double-click", submit: "Submit", change: "Change", input: "Type in",
    keydown: "Press Enter in" };

  const FOLLOWS = { click: ["submit", "change", "input"], keydown: ["click", "submit", "change", "input"],
    input: ["change"] };

  function onGesture(event) {
    if (running.length) return;                       // the program fired it itself
    if (event.type === "keydown" && event.key !== "Enter" && event.key !== "Escape") return;
    const at = now();
    // One gesture often fires several events: a click can submit a form or tick a
    // box, and Enter can click a button. Those belong to the first of them.
    const together = at - previous.at < 50 && FOLLOWS[previous.type]?.includes(event.type);
    if (together) return;
    previous = { at, type: event.type };
    const what = named(event.target);
    const gesture = `${event.type} ${what}`;
    const typing = event.type === "input" || event.type === "change";
    if (typing && current.gesture === gesture && at - current.last < 2000) {
      current.last = at;
      return;
    }
    let label = `${VERBS[event.type]} ${what}`;
    if (event.type === "keydown") label = `Press ${event.key} in ${what}`;
    if (event.type === "popstate" || event.type === "hashchange") label = `Go to ${location.pathname}${location.hash}`;
    current = action(label);
    current.gesture = gesture;
  }
  for (const type of ["click", "dblclick", "submit", "change", "input", "keydown", "popstate", "hashchange"]) {
    addEventListener(type, onGesture, true);
  }

  // Run `work` as part of the action `owner`.
  function within(owner, work, self, args) {
    const before = override;
    override = owner;
    try { return work.apply(self, args); } finally { override = before; }
  }

  globalThis.setTimeout = function (work, delay, ...rest) {
    if (!running.length || typeof work !== "function" || delay > 10000) return realTimeout(work, delay, ...rest);
    const owner = context();
    return realTimeout(function (...args) { return within(owner, work, this, args); }, delay, ...rest);
  };

  globalThis.setInterval = function (work, delay, ...rest) {
    if (!running.length || typeof work !== "function") return realInterval(work, delay, ...rest);
    let owner = null;
    return realInterval(function (...args) {
      owner = owner || action(`Repeating timer (every ${Number(delay) || 0} ms)`);
      return within(owner, work, this, args);
    }, delay, ...rest);
  };

  if (realFrame) {
    globalThis.requestAnimationFrame = function (work) {
      if (!running.length || typeof work !== "function") return realFrame(work);
      // A frame asked for from inside a frame is an animation, not part of a click.
      const owner = frameLoop ? (animation = animation || action("Animation frames")) : context();
      return realFrame(function (...args) {
        const before = frameLoop;
        frameLoop = true;
        try { return within(owner, work, this, args); } finally { frameLoop = before; }
      });
    };
  }

  // ---- requests to the server --------------------------------------------

  function asked(method, address) {
    const frame = running[running.length - 1];
    const one = context();
    one.pending++;
    let key = null;
    try {
      const url = new URL(address, location.href);
      if (frame && !frame.muted && /^https?:$/.test(url.protocol)) {
        key = `${page}-${++ids}`;
        send({ e: "fetch", id: frame.id, key, method: String(method).toUpperCase(), path: url.pathname,
          query: url.search.slice(1), at: Date.now() });
      }
    } catch { /* not an address we can read */ }
    return (status) => {
      one.pending--;
      one.last = now();
      if (key) send({ e: "fetched", key, status });
    };
  }

  const realFetch = globalThis.fetch;
  if (realFetch) {
    globalThis.fetch = function (input, init) {
      const request = typeof input === "object" && input && "url" in input ? input : null;
      const answered = asked((init && init.method) || (request && request.method) || "GET",
        request ? request.url : String(input));
      return realFetch.apply(this, arguments).then(
        (response) => { answered(response.status); return response; },
        (error) => { answered(0); throw error; });
    };
  }

  if (globalThis.XMLHttpRequest) {
    const proto = XMLHttpRequest.prototype;
    const realOpen = proto.open, realSend = proto.send;
    const addresses = new WeakMap();
    proto.open = function (method, url) {
      addresses.set(this, [method, String(url)]);
      return realOpen.apply(this, arguments);
    };
    proto.send = function () {
      const [method, url] = addresses.get(this) || ["GET", ""];
      const answered = asked(method, url);
      this.addEventListener("loadend", () => answered(this.status), { once: true });
      return realSend.apply(this, arguments);
    };
  }

  // ---- reading values ----------------------------------------------------

  const has = (object, key) => Object.getOwnPropertyDescriptor(object, key);
  const data = (object, key) => { const found = has(object, key); return found && "value" in found ? found.value : undefined; };

  function property(object, key, depth, seen, budget) {
    const found = has(object, key);
    if (!found) return { k: "none", v: "undefined" };
    if ("value" in found) return snap(found.value, key, depth, seen, budget);
    return { k: "opaque", v: "getter" };
  }

  function element(node) {
    const tag = node.localName || (node.nodeName || "node").toLowerCase();
    const id = node.id ? `#${node.id}` : "";
    const cls = typeof node.className === "string" && node.className ? `.${node.className.trim().split(/\s+/)[0]}` : "";
    return { k: "value", v: `<${tag}${id}${cls}>` };
  }

  function snap(value, name = "", depth = 0, seen = new Set(), budget = { left: 300 }) {
    if (value === null || value === undefined) return { k: "none", v: String(value) };
    const type = typeof value;
    if (type === "boolean") return { k: "bool", v: String(value) };
    if (type === "number" || type === "bigint") return { k: "num", v: String(value).slice(0, 80) };
    if (type === "string") return { k: "str", v: JSON.stringify(value.slice(0, 160)) + (value.length > 160 ? "…" : "") };
    if (type === "symbol") return { k: "value", v: "symbol" };
    if (type === "function") return { k: "func", v: data(value, "name") || "function" };
    if (--budget.left < 0) return { k: "more", v: "…" };

    const raw = value.__v_raw;                 // Vue's reactive wrapper: read what is inside
    if (raw) value = raw;
    if (seen.has(value)) return { k: "cycle", v: "↺ points back" };
    if (globalThis.Node && value instanceof Node) return element(value);
    if (globalThis.Event && value instanceof Event) return { k: "value", v: `${value.type} event` };
    if (value === window) return { k: "opaque", v: "Window" };
    const kind = data(value, "$$typeof");      // React describes an element with this
    if (typeof kind === "symbol" && /react\..*element/.test(String(kind))) {
      const made = data(value, "type");
      const tag = typeof made === "string" ? made : (made && data(made, "name")) || "component";
      return { k: "value", v: `<${tag}>` };
    }
    if (value instanceof Date) {
      const time = Date.prototype.getTime.call(value);
      return { k: "value", v: Number.isNaN(time) ? "Invalid Date" : new Date(time).toISOString() };
    }
    if (value instanceof Promise) return { k: "opaque", v: "Promise" };
    if (value instanceof Error) {
      const message = data(value, "message");
      return { k: "error", v: `Error: ${typeof message === "string" ? message.slice(0, 160) : ""}` };
    }
    if (ArrayBuffer.isView(value) || value instanceof ArrayBuffer) return { k: "opaque", v: "bytes" };
    if (globalThis.Response && value instanceof Response) return { k: "value", v: `Response ${value.status}` };
    if (data(value, "__v_isRef") || value.__v_isRef === true) {        // a Vue ref
      // A computed value that nothing has asked for yet has not been worked out.
      if (has(value, "fn") && data(value, "_value") === undefined) return { k: "opaque", v: "computed, not read yet" };
      return has(value, "_value") ? snap(data(value, "_value"), name, depth, seen, budget) : { k: "opaque", v: "ref" };
    }

    if (data(value, "__v_isVNode")) {          // what Vue makes from a template
      const made = data(value, "type");
      let tag = typeof made === "string" ? made : made && (data(made, "__name") || data(made, "name"));
      const file = !tag && made && data(made, "__file");
      if (file) tag = file.split("/").pop().replace(/\.\w+$/, "");
      tag = tag || "component";
      return { k: "value", v: `<${tag}>` };
    }

    const deepest = LINKS.has(name) ? 14 : 3;
    seen.add(value);
    try {
      if (Array.isArray(value)) {
        if (depth >= deepest) return { k: "more", v: `list of ${value.length}` };
        const inner = LINKS.has(name) ? name : "";
        const items = [];
        for (let i = 0; i < Math.min(value.length, 25); i++) {
          const found = has(value, i);
          items.push(found && "value" in found ? snap(found.value, inner, depth + 1, seen, budget) : { k: "none", v: "empty" });
        }
        return { k: "list", n: value.length, i: items };
      }
      if (value instanceof Set) {
        const items = [...Set.prototype.values.call(value)];
        if (depth >= 3) return { k: "more", v: `set of ${items.length}` };
        return { k: "set", n: items.length, i: items.slice(0, 25).map((x) => snap(x, "", depth + 1, seen, budget)) };
      }
      const form = globalThis.FormData && value instanceof FormData;
      if (value instanceof Map || form || (globalThis.URLSearchParams && value instanceof URLSearchParams)) {
        const entries = [...value.entries()];
        if (depth >= 3) return { k: "more", v: `map of ${entries.length}` };
        return { k: "dict", n: entries.length, e: entries.slice(0, 25).map(([key, item]) =>
          [snap(key, "", depth + 1, seen, budget).v || "key",
            snap(item, typeof key === "string" ? key : "", depth + 1, seen, budget)]) };
      }
      const proto = Object.getPrototypeOf(value);
      const plain = proto === Object.prototype || proto === null;
      const builder = plain ? null : data(proto, "constructor");
      const className = (builder && data(builder, "name")) || "Object";
      if (!plain && !(builder && own.has(builder))) return { k: "opaque", v: className };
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

  // ---- what the rewritten code calls -------------------------------------

  class Frame {
    constructor(one) {
      this.context = one;
      this.id = `${page}:${++ids}`;
      this.paused = false;
      this.done = false;
    }
    get muted() { return this.context.count > MAX_STEPS; }
    remove() {
      const at = running.lastIndexOf(this);
      if (at >= 0) running.splice(at, 1);
    }
    wake(line) {
      if (!this.paused) return;
      this.paused = false;
      running.push(this);
      send({ e: "resume", id: this.id, line });
    }
    line(number, getters) {
      this.wake(number);
      this.context.count++;
      touch(this.context);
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
      try { text = snap(error).v || text; } catch { /* keep the general text */ }
      this.error = text;
    }
    exit() {
      if (this.done) return;
      this.wake();
      this.done = true;
      this.remove();
      this.context.last = now();
      if (this.error !== undefined) send({ e: "raise", id: this.id, exc: this.error });
      else send({ e: "return", id: this.id, value: this.value || { k: "none", v: "undefined" }, vars: this.final });
    }
  }

  const silent = { line() {}, test: (n, g, v) => v, pause: (n, g, v) => v, resume: (v) => v,
    ret: (n, g, v) => v, end() {}, raise() {}, exit() {} };

  // `as` names a function that is shown as a file, such as a component's setup.
  function start(file, name, line, isAsync, getters, isModule, as) {
    const one = context();
    if (one.count > MAX_STEPS) return silent;
    one.count++;
    touch(one);
    const frame = new Frame(one);
    const parent = running[running.length - 1];
    send({ e: "call", id: frame.id, parent: parent && parent.context === one ? parent.id : null, tr: one.tr,
      file, fn: name, def: line, line, async: isAsync, module: isModule, as, vars: read(getters) });
    running.push(frame);
    // A file whose top level throws never says goodbye, so say it for the file.
    if (isModule) queueMicrotask(() => { if (!frame.done && !frame.paused) frame.exit(); });
    return frame;
  }

  Object.defineProperty(globalThis, "__pyfl", { configurable: true, writable: true, value: {
    enter: (file, name, line, isAsync, getters) => start(file, name, line, isAsync, getters, false),
    module: (file, as) => start(file, "", 1, false, null, true, as),
    own: (type) => own.add(type),
  } });
})();
