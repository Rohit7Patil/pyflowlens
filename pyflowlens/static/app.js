"use strict";
// Everything from the traced program is put on screen with textContent, never as HTML.

const DATA = window.PYFLOWLENS_DATA || null;
const S = {
  session: null, traceId: null, trace: null, files: {}, unit: "line",
  chunks: [], pos: 0, timer: null, colors: new Map(), seen: new Set(),
  links: { byStep: new Map(), byRequest: new Map() },
};
const $ = (id) => document.getElementById(id);

function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node[key] = value;
    else if (value !== false && value != null) node.setAttribute(key, value);
  }
  node.append(...children.filter((c) => c != null));
  return node;
}

function svg(tag, attrs, text) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attrs || {})) node.setAttribute(key, value);
  if (text != null) node.textContent = text;
  return node;
}

// "Adds `x` to `y`" -> text nodes and <code> nodes
function rich(text) {
  return String(text).split("`").map((part, i) => (i % 2 ? el("code", null, part) : document.createTextNode(part)));
}
const P = (cls, text) => el("p", { class: cls }, ...rich(text));
const LI = (text) => el("li", null, ...rich(text));

function color(file) {
  if (!S.colors.has(file)) S.colors.set(file, S.colors.size % 8);
  return `var(--f${S.colors.get(file)})`;
}

async function get(url) {
  const response = await fetch(url);
  if (!response.ok) throw new Error(url + " " + response.status);
  return response.json();
}

// ---- loading -------------------------------------------------------------

// Which server walkthrough answered each request that the browser sent: the same
// method and address, starting right after it was sent.
function linkUp(traces) {
  const requests = traces.filter((t) => t.kind === "request").sort((a, b) => a.started - b.started);
  const sent = traces.filter((t) => t.kind === "browser")
    .flatMap((t) => (t.fetches || []).map((f) => ({ ...f, tr: t.id, label: t.label })))
    .sort((a, b) => a.at - b.at);
  const byStep = new Map(), byRequest = new Map(), used = new Set();
  for (const one of sent) {
    const path = (request) => request.label.slice(request.label.indexOf(" ") + 1).split("?")[0];
    const fits = (request, exact) => !used.has(request.id) && request.label.startsWith(one.method + " ") &&
      request.started > one.at - 1000 && request.started < one.at + 20000 &&
      // A development server may pass "/api/items" on to the backend as "/items".
      (exact ? path(request) === one.path : path(request) !== "/" && one.path.endsWith(path(request)));
    const found = requests.find((r) => fits(r, true)) || requests.find((r) => fits(r, false));
    if (!found) continue;
    used.add(found.id);
    byStep.set(`${one.tr}:${one.n}`, found.id);
    byRequest.set(found.id, one);
  }
  return { byStep, byRequest };
}

const walkthrough = (t) => t.kind === "request" || t.kind === "browser";

async function refresh() {
  const session = DATA ? DATA.session : await get("/api/session");
  if (S.session && S.session.run !== session.run) return location.reload();
  // In the order things happened: a click before the request that it sends.
  session.traces.sort((a, b) => a.started - b.started);
  S.session = session;
  $("project").textContent = session.project;
  const traces = session.traces;
  $("empty").hidden = traces.length > 0;

  let wanted = traces.find((t) => t.id === S.traceId);
  const walks = traces.filter(walkthrough);
  if (!wanted && traces.length) wanted = walks[0] || traces[0];
  // Move from the startup recording to the first real request or action by itself.
  if (wanted && !walkthrough(wanted) && walks.length && !S.touched) wanted = walks[0];

  const linked = JSON.stringify(linksFrom(S.traceId));
  S.links = linkUp(traces);
  if (wanted && (wanted.id !== S.traceId || wanted.steps !== S.trace.stepList.length || wanted.done !== S.trace.done)) {
    await select(wanted.id, wanted.id === S.traceId);
  } else if (S.trace && linked !== JSON.stringify(linksFrom(S.traceId))) {
    render();                   // the other side of a link has just arrived
  }
  drawTraceList();
}

const linksFrom = (id) => [S.links.byRequest.get(id),
  [...S.links.byStep].filter(([key]) => key.startsWith(id + ":"))];

// Open another walkthrough at a particular step.
async function follow(id, step) {
  S.touched = true;
  await select(id);
  if (step !== undefined) jump(step);
}

async function select(id, keepPosition) {
  const trace = DATA ? DATA.traces[id] : await get("/api/trace/" + id);
  for (const file of new Set(trace.frames.map((f) => f.file))) {
    const known = S.files[file];
    // Other languages are outlined as their functions run, so ask again for new ones.
    const stale = !known || (!DATA && trace.frames.some((f) => f.file === file && !known.functions[f.key]));
    if (stale) S.files[file] = DATA ? DATA.files[file] : await get("/api/file?path=" + encodeURIComponent(file));
  }
  if (!keepPosition) stop();
  S.traceId = id;
  S.trace = trace;
  S.seen.add(id);
  trace.frames.forEach((f) => color(f.file));
  const at = keepPosition && S.chunks[S.pos] ? S.chunks[S.pos].start : 0;
  buildChunks();
  S.pos = chunkAt(at);
  $("app").hidden = false;
  drawTraceList();
  drawStatic();
  render();
}

function drawTraceList() {
  const signature = JSON.stringify([S.traceId, [...S.seen], S.session.traces.map((t) => [t.id, t.label, t.status, t.done])]);
  if (signature === S.listDrawn) return;
  S.listDrawn = signature;
  $("traces").replaceChildren(...S.session.traces.map((t) => {
    const failed = t.status >= 400;
    const fresh = walkthrough(t) && !S.seen.has(t.id) && S.traceId !== null;
    return el("button", {
      class: (failed ? "fail " : "") + (fresh ? "fresh" : ""),
      "aria-pressed": String(t.id === S.traceId),
      onclick: () => { S.touched = true; select(t.id); },
    }, t.label, el("span", { class: "status" },
      t.status ? String(t.status) : t.done || t.label === "Startup" || t.kind === "browser" ? "" : "running"));
  }));
}

// ---- sections and chunks ---------------------------------------------------

const frameOf = (step) => S.trace.frames[step.f];
const fileOf = (frame) => S.files[frame.file];
const fnInfo = (frame) => fileOf(frame).functions[frame.key] || { sections: [], doc: "" };

function sectionIndex(i) {
  const step = S.trace.stepList[i];
  const list = fnInfo(frameOf(step)).sections;
  if (step.ev === "call") {
    // Entering belongs with the first thing the function then does.
    const next = S.trace.stepList.find((s, j) => j > i && s.f === step.f);
    return next ? list.findIndex((x) => next.line >= x.start && next.line <= x.end) : -1;
  }
  return list.findIndex((x) => step.line >= x.start && step.line <= x.end);
}

function buildChunks() {
  const steps = S.trace.stepList;
  S.chunks = [];
  let last = null;
  steps.forEach((step, i) => {
    const key = S.unit === "line" ? i : S.unit === "section" ? step.f + ":" + sectionIndex(i) : step.f;
    if (key !== last) S.chunks.push({ start: i, end: i, f: step.f });
    else S.chunks[S.chunks.length - 1].end = i;
    last = key;
  });
}

function chunkAt(i) {
  const found = S.chunks.findIndex((c) => i >= c.start && i <= c.end);
  return found < 0 ? 0 : found;
}

// Variables of one function call, after step `upto`.
function stateAt(frameId, upto) {
  const vars = new Map();
  for (let i = 0; i <= upto; i++) {
    const step = S.trace.stepList[i];
    if (step.f !== frameId) continue;
    for (const [k, v] of Object.entries(step.set || {})) vars.set(k, v);
    for (const k of step.del || []) vars.delete(k);
  }
  return vars;
}

// ---- words ---------------------------------------------------------------

function preview(s, limit = 48) {
  if (!s) return "?";
  let text;
  if (s.k === "list" || s.k === "tuple" || s.k === "set") {
    const [a, b] = s.k === "list" ? ["[", "]"] : s.k === "tuple" ? ["(", ")"] : ["{", "}"];
    text = a + s.i.map((x) => preview(x, 16)).join(", ") + (s.n > s.i.length ? ", …" : "") + b;
  } else if (s.k === "dict") {
    text = "{" + s.e.map(([k, v]) => k + ": " + preview(v, 16)).join(", ") + (s.n > s.e.length ? ", …" : "") + "}";
  } else if (s.k === "obj") {
    text = s.cls + "(" + s.a.map(([k, v]) => k + "=" + preview(v, 14)).join(", ") + ")";
  } else if (s.k === "opaque") {
    text = "a " + s.v + " object";
  } else text = s.v;
  return text.length > limit ? text.slice(0, limit - 1) + "…" : text;
}
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const quoted = (s, limit) => "`" + preview(s, limit).replace(/`/g, "'") + "`";
const shortName = (frame) => (frame.key === "module" ? frame.name : frame.name + "()");

function changeSentences(before, after) {
  const out = [];
  for (const [name, value] of after) {
    const old = before.get(name);
    if (old && same(old, value)) continue;
    const label = "`" + name.replace("global ", "") + "`" + (name.startsWith("global ") ? " (shared)" : "");
    if (!old) out.push(`${label} is now ${quoted(value)}`);
    else if (old.n !== undefined && value.n > old.n) out.push(`${label} grew from ${old.n} to ${value.n}: ${quoted(value)}`);
    else if (old.n !== undefined && value.n < old.n) out.push(`${label} shrank from ${old.n} to ${value.n}: ${quoted(value)}`);
    else out.push(`${label} changed from ${quoted(old, 30)} to ${quoted(value, 30)}`);
  }
  return out;
}

// Did an if / for / while at step i go into its block?
function entered(i, note) {
  const steps = S.trace.stepList;
  if (!note || !note.body || note.body[0] === steps[i].line) return null;
  const next = steps.find((s, j) => j > i && s.f === steps[i].f && s.ev === "line");
  if (!next && !steps.some((s, j) => j > i && s.f === steps[i].f)) return null;
  return !!next && next.line >= note.body[0] && next.line <= note.body[1];
}

function sentence(i) {
  const step = S.trace.stepList[i];
  const frame = frameOf(step);
  const note = fileOf(frame).notes[step.line];
  if (step.ev === "call") {
    const parent = frame.parent != null ? S.trace.frames[frame.parent] : null;
    const args = Object.entries(step.set || {}).filter(([k]) => !k.startsWith("global "))
      .slice(0, 4).map(([k, v]) => `\`${k}\` = ${quoted(v, 30)}`).join(", ");
    let text = `Enters \`${shortName(frame)}\` in ${frame.file}`;
    if (parent) text += `, called from line ${frame.at} of ${parent.file}`;
    else if (S.trace.kind === "request") text = `The request reaches \`${shortName(frame)}\` in ${frame.file}`;
    else if (S.trace.kind === "browser" && frame.key !== "module") text = `The browser calls \`${shortName(frame)}\` in ${frame.file}`;
    return text + (args && frame.key !== "module" ? `, with ${args}.` : ".");
  }
  if (step.ev === "return") return frame.key === "module" ? `Finished running ${frame.file}.`
    : `\`${shortName(frame)}\` returns ${quoted(step.value, 60)}.`;
  if (step.ev === "back") {
    const child = S.trace.frames[step.from];
    if (child.name.endsWith(".__init__") && !child.exc) {
      return `Back in \`${shortName(frame)}\` with a new \`${child.name.split(".").slice(-2)[0]}\` object.`;
    }
    const result = child.ret ? ` It gave back ${quoted(child.ret)}.` : child.exc ? " It ended with an error." : "";
    return `Back in \`${shortName(frame)}\` after \`${shortName(child)}\`.${result}`;
  }
  if (step.ev === "raise") return `\`${shortName(frame)}\` stops with an error: ${step.exc}`;
  if (step.ev === "suspend") {
    if (step.why === "await") return "Pauses here to wait. Other work can run in the meantime.";
    const given = step.value ? quoted(step.value) : "a value";
    return `Hands ${given} to the caller and pauses here.`;
  }
  if (step.ev === "resume") return "Carries on from where it paused.";
  if (step.ev === "fetch") {
    const answer = step.status ? `, which answers with ${step.status}` : step.status === 0 ? ", but no answer comes back" : "";
    return `Sends \`${step.method} ${step.shown}\` to the server${answer}.`;
  }

  let text = (note ? note.text : "Runs this line") + ".";
  const went = entered(i, note);
  if (went !== null) {
    if (note.kind === "if") text += went ? " It is true, so the block runs." : " It is not true, so the block is skipped.";
    if (note.kind === "while") text += went ? " Still true, so it goes round again." : " No longer true, so the loop ends.";
    if (note.kind === "for") {
      const turn = S.trace.stepList.filter((s, j) => j <= i && s.f === step.f && s.ev === "line" && s.line === step.line).length;
      text += went ? ` This is turn ${turn}.` : " Nothing is left, so the loop ends.";
    }
  }
  return text;
}

// ---- drawing data --------------------------------------------------------

function atom(s, old, extra) {
  const changed = old !== undefined && old !== null && !same(s, old);
  const muted = ["hidden", "opaque", "more", "cycle"].includes(s.k);
  const node = el("span", { class: "atom" + (changed ? " changed" : "") + (muted ? " muted" : "") + (extra || "") }, preview(s, 90));
  return node;
}

const LINK_NAMES = ["next", "left", "right", "children"];
const isNode = (s) => s && s.k === "obj" && s.a.some(([k, v]) => LINK_NAMES.includes(k) && (v.k === "obj" || (k === "children" && v.k === "list")));

function drawValue(s, old, depth = 0) {
  if (isNode(s) && depth === 0) return drawGraph(s);
  if (s.k === "list" || s.k === "tuple" || s.k === "set") {
    if (!s.i.length) return atom(s, old);
    const prev = old && old.i ? old.i : null;
    const first = s.i[0];
    const keys = (x) => (x.k === "dict" ? x.e.map((e) => e[0]) : x.k === "obj" ? x.a.map((a) => a[0]) : null);
    const columns = keys(first);
    if (columns && columns.length && s.i.every((x) => same(keys(x), columns))) {
      const values = (x) => (x.k === "dict" ? x.e : x.a).map((pair) => pair[1]);
      const rows = s.i.map((item, i) => {
        const before = prev && prev[i] ? values(prev[i]) : null;
        return el("tr", null, el("th", null, String(i)), ...values(item).map((v, c) =>
          el("td", { class: prev && (!before || !same(before[c], v)) ? "changed" : "" }, drawValue(v, before && before[c], depth + 1))));
      });
      return el("table", { class: "data" }, el("tr", null, el("th", null, first.cls && first.k === "obj" ? first.cls : "#"),
        ...columns.map((c) => el("th", null, c.replace(/^'|'$/g, "")))), ...rows,
        s.n > s.i.length ? el("tr", null, el("td", { colspan: String(columns.length + 1) }, `… ${s.n - s.i.length} more`)) : null);
    }
    return el("div", { class: "row" }, ...s.i.map((item, i) => el("div", { class: "cell" + (prev && !same(prev[i], item) ? " changed" : "") },
      el("div", null, drawValue(item, prev && prev[i], depth + 1)),
      s.k === "set" ? null : el("div", { class: "idx" }, String(i)))),
      s.n > s.i.length ? el("div", { class: "cell" }, el("div", null, `+${s.n - s.i.length}`)) : null);
  }
  if (s.k === "dict" || s.k === "obj") {
    const pairs = s.k === "dict" ? s.e : s.a;
    if (!pairs.length) return atom(s, old);
    const before = new Map(old && (old.e || old.a) ? old.e || old.a : []);
    const table = el("table", { class: "data" }, ...pairs.map(([k, v]) => el("tr", null, el("th", null, k),
      el("td", { class: old && (!before.has(k) || !same(before.get(k), v)) ? "changed" : "" }, drawValue(v, before.get(k), depth + 1)))));
    return s.k === "obj" ? el("div", null, el("div", { class: "boxtitle" }, s.cls), table) : table;
  }
  return atom(s, old);
}

// Linked lists and trees, drawn as boxes joined by arrows.
let graphs = 0;
function drawGraph(root) {
  let column = 0;
  const nodes = [], links = [];
  const chain = !root.a.some(([k]) => k === "left" || k === "right" || k === "children");
  function walk(s, depth) {
    const label = s.a.filter(([k, v]) => !LINK_NAMES.includes(k) && k !== "prev" && ["num", "str", "bool", "enum", "value"].includes(v.k))
      .map(([, v]) => v.v).join(" ").slice(0, 14) || s.cls;
    const node = { label, depth, x: 0 };
    nodes.push(node);
    const children = [];
    const sides = s.a.filter(([k, v]) => (k === "left" || k === "right") && v.k === "obj").length;
    for (const [k, v] of s.a) {
      if (!LINK_NAMES.includes(k)) continue;
      const list = v.k === "list" ? v.i : [v];
      for (const child of list) {
        if (child.k === "obj") children.push(walk(child, depth + 1));
        else if (child.k === "none" && sides === 1 && (k === "left" || k === "right")) children.push({ ghost: true, x: column++ });
      }
    }
    node.x = children.length && !chain ? children.reduce((a, c) => a + c.x, 0) / children.length : column++;
    children.filter((c) => !c.ghost).forEach((c) => links.push([node, c]));
    return node;
  }
  walk(root, 0);
  if (chain) nodes.forEach((n) => { n.x = n.depth; n.depth = 0; });
  const boxW = Math.max(30, Math.max(...nodes.map((n) => n.label.length)) * 7 + 14);
  const W = boxW + (chain ? 26 : 10), H = 46;
  const width = (Math.max(...nodes.map((n) => n.x)) + 1) * W;
  const height = (Math.max(...nodes.map((n) => n.depth)) + 1) * H;
  const picture = svg("svg", { class: "graph", width, height, viewBox: `0 0 ${width} ${height}`,
    style: `max-width:100%;height:auto;min-width:${Math.min(width, width * 0.7)}px` });
  const centre = (n) => [n.x * W + W / 2, n.depth * H + H / 2];
  const arrow = "tip" + ++graphs;
  const tip = svg("marker", { id: arrow, viewBox: "0 0 8 8", refX: 7, refY: 4, markerWidth: 7, markerHeight: 7, orient: "auto" });
  tip.append(svg("path", { d: "M0 0L8 4L0 8z", fill: "var(--soft)" }));
  picture.append(tip);
  for (const [a, b] of links) {
    const [x1, y1] = centre(a), [x2, y2] = centre(b);
    picture.append(svg("line", { x1: chain ? x1 + boxW / 2 : x1, y1: chain ? y1 : y1 + 12,
      x2: chain ? x2 - boxW / 2 : x2, y2: chain ? y2 : y2 - 12,
      stroke: "var(--soft)", "stroke-width": 1.5, "marker-end": `url(#${arrow})` }));
  }
  for (const n of nodes) {
    const [x, y] = centre(n);
    picture.append(svg("rect", { x: x - boxW / 2, y: y - 12, width: boxW, height: 24, rx: 4, fill: "var(--panel)", stroke: "var(--ink)" }));
    picture.append(svg("text", { x, y: y + 4, "text-anchor": "middle" }, n.label));
  }
  return picture;
}

// ---- panels --------------------------------------------------------------

function drawStatic() {
  const t = S.trace;
  const ran = new Set(t.frames.map((f) => f.file));
  const all = [...new Set([...ran, ...S.session.projectFiles])];
  $("files").replaceChildren(...all.map((file) => el("li", {
    class: ran.has(file) ? "ran" : "", style: ran.has(file) ? `--c:${color(file)}` : "",
    title: ran.has(file) ? "Ran in this recording" : "Did not run in this recording",
  }, file)));

  $("calls").replaceChildren(...t.frames.slice(0, 800).map((frame) => {
    const index = t.stepList.findIndex((s) => s.f === frame.id);
    const result = frame.exc ? " ✕ error" : frame.ret && frame.ret.k !== "none" ? " → " + preview(frame.ret, 22) : "";
    return el("li", { style: `padding-left:${Math.min(frame.depth, 8) * 12}px` },
      el("button", { "data-frame": frame.id, style: `--c:${color(frame.file)}`, title: `${frame.file} line ${frame.line}`,
        onclick: () => jump(index) }, shortName(frame), el("span", { class: "ret" }, result)));
  }));
  const notice = $("notice");
  notice.hidden = !t.truncated;
  notice.textContent = "Recording stopped at the step limit. Restart with a larger --max-steps to see the rest.";
  drawRoute();
}

const route = { step: 20, x: (i) => 16 + (i + 0.5) * route.step, y: null };

function drawRoute() {
  const t = S.trace, steps = t.stepList;
  const request = t.kind === "request";
  const server = t.kind === "browser" && steps.some((s) => s.ev === "fetch");
  const outside = { browser: "your frontend", server: "your server" };
  const rows = (request ? ["browser"] : []).concat([...new Set(t.frames.map((f) => f.file))], server ? ["server"] : []);
  $("route-labels").replaceChildren(...rows.map((file) => el("div", {
    style: `color:${outside[file] ? "var(--soft)" : color(file)}`, title: outside[file] || file,
  }, "\u200e" + (outside[file] || file))));

  const room = $("route-scroll").clientWidth || 800;
  route.step = Math.max(11, Math.min(56, (room - 60) / Math.max(steps.length, 1)));
  route.y = (file) => rows.indexOf(file) * 30 + 15;
  const width = 40 + steps.length * route.step, height = rows.length * 30;
  const picture = $("route");
  picture.setAttribute("width", width);
  picture.setAttribute("height", height);
  picture.replaceChildren();
  picture.append(svg("rect", { id: "band", y: 0, height, fill: "var(--mark)", opacity: 0.28 }));
  rows.forEach((file) => picture.append(svg("line", { x1: 0, x2: width, y1: route.y(file), y2: route.y(file), stroke: "var(--rule)" })));

  const points = steps.map((s, i) => [route.x(i), route.y(s.ev === "fetch" ? "server" : frameOf(s).file), color(frameOf(s).file)]);
  if (request && points.length) {
    points.unshift([4, route.y("browser"), points[0][2]]);
    if (t.done) points.push([width - 6, route.y("browser"), points[points.length - 1][2]]);
  }
  for (let i = 1; i < points.length; i++) {
    const [x1, y1] = points[i - 1], [x2, y2, c] = points[i];
    const mid = (x1 + x2) / 2;
    picture.append(svg("path", { d: `M${x1} ${y1} C${mid} ${y1} ${mid} ${y2} ${x2} ${y2}`, fill: "none", stroke: c, "stroke-width": 4, "stroke-linecap": "round" }));
  }
  const labelEnd = {};
  steps.forEach((s, i) => {
    if (s.ev !== "call") return;
    const frame = frameOf(s), x = route.x(i), y = route.y(frame.file);
    picture.append(svg("circle", { cx: x, cy: y, r: 4.5, fill: "var(--panel)", stroke: color(frame.file), "stroke-width": 2.5 }));
    if (x > (labelEnd[frame.file] || 0)) {
      const text = shortName(frame);
      picture.append(svg("text", { x: x - 4, y: y - 7, fill: color(frame.file) }, text));
      labelEnd[frame.file] = x + text.length * 6.8 + 6;
    }
  });
  picture.append(svg("circle", { id: "marker", r: 7.5, fill: "var(--mark)", stroke: "var(--ink)", "stroke-width": 2 }));
}

// Just enough colouring to make the code easy to scan.
const words = (list) => "\\b(" + list.split(" ").join("|") + ")\\b";
const STRING = `"(?:\\\\.|[^"\\\\])*"|'(?:\\\\.|[^'\\\\])*'`;
const GRAMMARS = {
  py: { comment: "#.*$", text: `[rbfRBF]{0,2}(?:"""|\'\'\')|[rbfRBF]{0,2}(?:${STRING})`,
    keys: "False None True and as assert async await break class continue def del elif else except finally for from global if import in is lambda nonlocal not or pass raise return try while with yield match case" },
  php: { comment: "(?:\\/\\/|#(?!\\[)).*$", text: `\\/\\*|${STRING}`,
    keys: "abstract and array as break case catch class clone const continue declare default do echo else elseif empty enum extends final finally fn for foreach function global if implements include include_once instanceof interface isset list match namespace new null or parent private protected public readonly require require_once return self static switch this throw trait true false try unset use var while xor yield" },
  rb: { comment: "#.*$", text: STRING,
    keys: "alias and begin break case class def defined do else elsif end ensure false for if in module next nil not or redo rescue retry return self super then true undef unless until when while yield require attr_accessor attr_reader" },
  c: { comment: "\\/\\/.*$", text: `\\/\\*|\`|${STRING}`,
    keys: "abstract as async auto await bool break byte case catch char class const continue crate default defer delete do double dyn else enum export extends extern false final finally float fn for from func function go goto if impl implements import in instanceof int interface let long loop match mod mut namespace new nil null override package private protected pub public range return select self short signed sizeof static struct super switch template this throw throws trait true try type typedef typeof undefined union unsafe unsigned use using var virtual void while yield" },
  cs: { comment: "\\/\\/.*$", text: `\\/\\*|"""|\\$?@\\$?"(?:""|[^"])*"?|${STRING}`,
    keys: "abstract add and as ascending async await base bool break byte case catch char checked class const continue decimal default delegate descending do double dynamic else enum event explicit extern false finally fixed float for foreach from get global goto group if implicit in init int interface internal into is join let lock long nameof namespace new not null object operator or orderby out override params partial private protected public readonly record ref remove required return sbyte sealed select set short sizeof stackalloc static string struct switch this throw true try typeof uint ulong unchecked unsafe ushort using var virtual void volatile when where while with yield" },
};
// In Rust a lone quote starts a lifetime, not a string.
GRAMMARS.rs = { ...GRAMMARS.c, text: `\\/\\*|"(?:\\\\.|[^"\\\\])*"|'(?:\\\\.|[^'\\\\])'` };
for (const grammar of Object.values(GRAMMARS)) {
  grammar.tokens = new RegExp(`(${grammar.comment})|(${grammar.text})|${words(grammar.keys)}|\\b(\\d[\\d_.]*)\\b`, "g");
}
const grammarFor = (file) => {
  const ext = file.split(".").pop();
  return GRAMMARS[ext] || GRAMMARS.c;
};

function highlight(line, state, grammar) {
  const out = [];
  let rest = line;
  if (state.close) {          // inside a comment or string that spans lines
    const end = rest.indexOf(state.close);
    if (end < 0) return [el("span", { class: state.cls }, rest)];
    out.push(el("span", { class: state.cls }, rest.slice(0, end + state.close.length)));
    rest = rest.slice(end + state.close.length);
    state.close = null;
  }
  const pattern = new RegExp(grammar.tokens);
  let last = 0, m;
  while ((m = pattern.exec(rest))) {
    out.push(rest.slice(last, m.index));
    const opening = m[2] && (/("""|\'\'\')$/.exec(m[2]) || (m[2] === "/*" && [0, "*/"]) || (m[2] === "`" && [0, "`"]));
    if (opening) {
      const close = opening[1], cls = close === "*/" ? "cm" : "st";
      const found = rest.indexOf(close, pattern.lastIndex);
      const end = found < 0 ? rest.length : found + close.length;
      out.push(el("span", { class: cls }, rest.slice(m.index, end)));
      if (found < 0) { state.close = close; state.cls = cls; }
      pattern.lastIndex = last = end;
      continue;
    }
    out.push(el("span", { class: m[1] ? "cm" : m[2] ? "st" : m[3] ? "kw" : "nu" }, m[0]));
    last = pattern.lastIndex;
  }
  out.push(rest.slice(last));
  return out;
}

function drawCode(frame, step, chunk, changes) {
  const info = fileOf(frame);
  const counts = new Map();
  S.trace.stepList.forEach((s) => {
    if (frameOf(s).file === frame.file && (s.ev === "line" || s.ev === "call")) counts.set(s.line, (counts.get(s.line) || 0) + 1);
  });
  const section = fnInfo(frame).sections[sectionIndex(chunk.end)];
  const state = { close: null };
  const grammar = grammarFor(frame.file);
  const rows = info.source.replace(/\n$/, "").split("\n").map((text, i) => {
    const n = i + 1;
    const start = info.stmt[n];
    let cls = "ln";
    if (start !== undefined && !counts.has(start)) cls += " skipped";
    if (section && S.unit !== "function" && n >= section.start && n <= section.end) cls += " insection";
    if (step.ev !== "call" && n === step.line || step.ev === "call" && n === step.line && frame.key !== "module") cls += " now";
    const times = start === n && counts.get(n) > 1 ? "×" + counts.get(n) : "";
    return el("div", { class: cls, style: `--c:${color(frame.file)}` },
      el("span", { class: "no" }, String(n)), el("span", { class: "times", title: times ? "Times this line ran" : null }, times),
      el("span", { class: "src" }, ...highlight(text, state, grammar)),
      cls.includes(" now") && changes.length ? el("span", { class: "live" }, changes.join(",  ")) : null);
  });
  $("codefile").textContent = frame.file;
  $("codefile").style.color = color(frame.file);
  const box = $("code");
  box.replaceChildren(...rows);
  const now = box.querySelector(".now");
  if (now) box.scrollTop = now.offsetTop - box.clientHeight / 3;
}

function drawSections(frame, chunk) {
  const list = fnInfo(frame).sections;
  const current = sectionIndex(chunk.end);
  $("sections").replaceChildren(...list.map((section, i) => {
    const index = S.trace.stepList.findIndex((s) => s.f === frame.id && s.ev !== "call" && s.line >= section.start && s.line <= section.end);
    return el("li", null, el("button", {
      "aria-current": String(i === current), disabled: index < 0,
      title: index < 0 ? "Did not run in this call" : `Lines ${section.start} to ${section.end}`,
      onclick: () => jump(index),
    }, `${i + 1}. ${section.title}`));
  }));
  const active = $("sections").querySelector('[aria-current="true"]');
  if (active) $("sections").scrollLeft = active.offsetLeft - $("sections").clientWidth / 3;
}

function drawStory(frame, chunk, before, after) {
  const steps = S.trace.stepList, step = steps[chunk.end];
  const parts = [el("div", { class: "where", style: `--c:${color(frame.file)}` }, `${frame.file}, line ${step.line}, in ${shortName(frame)}`)];
  const info = fnInfo(frame);
  const from = S.links.byRequest.get(S.traceId);
  if (from) {
    parts.push(el("button", { class: "jump", onclick: () => follow(from.tr, from.n) }, `Sent by: ${from.label}`));
  }
  const request = steps.slice(chunk.start, chunk.end + 1)
    .map((s) => S.links.byStep.get(`${S.traceId}:${s.n}`)).find((id) => id !== undefined);
  if (request !== undefined) {
    parts.push(el("button", { class: "jump", onclick: () => follow(request) }, "See what the server did"));
  }
  if (S.unit === "line") {
    parts.push(P("lead", sentence(chunk.end)));
    if (step.ev === "call" && info.doc) parts.push(P("doc", info.doc));
  } else {
    const section = info.sections[sectionIndex(chunk.end)];
    parts.push(P("lead", S.unit === "section" && section ? section.title
      : `${chunk.start === steps.findIndex((s) => s.f === frame.id) ? "Inside" : "Back inside"} \`${shortName(frame)}\``));
    if (info.doc && S.unit === "function") parts.push(P("doc", info.doc));
    const all = Array.from({ length: chunk.end - chunk.start + 1 }, (_, i) => chunk.start + i);
    const shown = all.length > 16
      ? [...all.slice(0, 10).map(sentence), `… ${all.length - 14} more steps (switch to Line to see each one) …`, ...all.slice(-4).map(sentence)]
      : all.map(sentence);
    parts.push(el("ol", null, ...shown.map(LI)));
  }
  const errors = steps.slice(chunk.start, chunk.end + 1).filter((s) => s.exc && s.ev === "line");
  if (errors.length) parts.push(P("lead error", "This line raised " + errors[errors.length - 1].exc));
  const changes = step.ev === "call" ? [] : changeSentences(before, after);
  if (changes.length) parts.push(el("ul", { class: "changes" }, ...changes.map(LI)));
  $("story").replaceChildren(...parts);
  $("story").scrollTop = 0;
}

function drawVars(before, after, entering) {
  const block = ([name, value]) => {
    const old = before.get(name);
    const isNew = !old && !entering;
    const changed = old && !same(old, value);
    return el("div", { class: "var" },
      el("div", { class: "name" }, name.replace("global ", ""),
        isNew ? el("span", { class: "tag" }, "new") : changed ? el("span", { class: "tag" }, "changed") : null),
      el("div", { class: "val" }, drawValue(value, old), changed && !value.i && !value.e && !value.a ? el("span", { class: "was" }, preview(old, 30)) : null));
  };
  const local = [...after].filter(([k]) => !k.startsWith("global "));
  const shared = [...after].filter(([k]) => k.startsWith("global "));
  $("vars").replaceChildren(...local.map(block),
    shared.length ? el("h3", null, "Shared by the whole program") : "", ...shared.map(block));
  if (!after.size) $("vars").append(el("p", { class: "hint" }, "This function has no variables yet."));
}

function render() {
  const chunk = S.chunks[S.pos];
  if (!chunk) return;
  const step = S.trace.stepList[chunk.end];
  const frame = frameOf(step);
  const before = stateAt(frame.id, chunk.start - 1);
  const after = stateAt(frame.id, chunk.end);
  const entering = S.trace.stepList[chunk.start].ev === "call";

  const inline = [];
  if (step.ev !== "call") {
    for (const [name, value] of after) {
      if (!same(before.get(name), value)) inline.push(`${name.replace("global ", "")} = ${preview(value, 34)}`);
    }
  }
  drawStory(frame, chunk, before, after);
  drawSections(frame, chunk);
  drawCode(frame, step, chunk, inline.slice(0, 3));
  drawVars(before, after, entering);

  const slider = $("slider");
  slider.max = S.chunks.length - 1;
  slider.value = S.pos;
  $("counter").textContent = `${S.pos + 1} of ${S.chunks.length}`;
  for (const button of document.querySelectorAll("[data-unit]")) button.setAttribute("aria-pressed", String(button.dataset.unit === S.unit));

  const stack = new Set();
  for (let f = frame; f; f = f.parent != null ? S.trace.frames[f.parent] : null) stack.add(f.id);
  for (const button of $("calls").querySelectorAll("button")) {
    const id = Number(button.dataset.frame);
    button.classList.toggle("stack", stack.has(id));
    button.classList.toggle("now", id === frame.id);
    if (id === frame.id) $("calls").scrollTop = button.offsetTop - $("calls").offsetTop - $("calls").clientHeight / 2;
  }

  const band = document.getElementById("band"), marker = document.getElementById("marker");
  band.setAttribute("x", route.x(chunk.start) - route.step / 2);
  band.setAttribute("width", route.step * (chunk.end - chunk.start + 1));
  marker.setAttribute("cx", route.x(chunk.end));
  marker.setAttribute("cy", route.y(step.ev === "fetch" && S.trace.kind === "browser" ? "server" : frame.file));
  const scroll = $("route-scroll"), x = route.x(chunk.end);
  if (x < scroll.scrollLeft + 40 || x > scroll.scrollLeft + scroll.clientWidth - 40) scroll.scrollLeft = x - scroll.clientWidth / 2;
}

// ---- moving around -------------------------------------------------------

function go(pos) {
  S.touched = true;
  S.pos = Math.max(0, Math.min(S.chunks.length - 1, pos));
  render();
}
const jump = (stepIndex) => { if (stepIndex >= 0) go(chunkAt(stepIndex)); };

function skipOver() {
  // Next position that is in this function call or one of its callers.
  const here = S.trace.frames[S.chunks[S.pos].f];
  let next = S.pos + 1;
  while (next < S.chunks.length - 1 && S.trace.frames[S.chunks[next].f].depth > here.depth) next++;
  go(next);
}

function stop() {
  clearInterval(S.timer);
  S.timer = null;
  $("play").textContent = "Play";
}

function play() {
  if (S.timer) return stop();
  if (S.pos >= S.chunks.length - 1) go(0);
  $("play").textContent = "Pause";
  S.timer = setInterval(() => (S.pos >= S.chunks.length - 1 ? stop() : go(S.pos + 1)), Number($("speed").value));
}

$("first").onclick = () => go(0);
$("back").onclick = () => go(S.pos - 1);
$("next").onclick = () => go(S.pos + 1);
$("over").onclick = skipOver;
$("play").onclick = play;
$("speed").onchange = () => { if (S.timer) { stop(); play(); } };
$("slider").oninput = (e) => go(Number(e.target.value));
for (const button of document.querySelectorAll("[data-unit]")) {
  button.onclick = () => {
    const at = S.chunks[S.pos].start;
    S.unit = button.dataset.unit;
    buildChunks();
    go(chunkAt(at));
  };
}
$("route").onclick = (e) => {
  const x = e.clientX - $("route").getBoundingClientRect().left;
  jump(Math.max(0, Math.min(S.trace.stepList.length - 1, Math.round((x - 16) / route.step - 0.5))));
};
document.addEventListener("keydown", (e) => {
  if (!S.trace || e.target.closest("select, input") || e.ctrlKey || e.metaKey || e.altKey) return;
  if (e.key === " " && e.target.closest("button")) return;
  const actions = { ArrowRight: () => go(S.pos + 1), ArrowLeft: () => go(S.pos - 1), Home: () => go(0),
    End: () => go(S.chunks.length - 1), " ": play, o: skipOver };
  if (actions[e.key]) { e.preventDefault(); actions[e.key](); }
});
window.addEventListener("resize", () => { if (S.trace) { drawRoute(); render(); } });

async function loop() {
  try { await refresh(); } catch (error) { console.warn(error); }
  if (!DATA) setTimeout(loop, 1200);
}
loop();
