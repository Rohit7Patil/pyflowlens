"use strict";
// Takes what a server sends to the browser and adds recording calls to the parts
// that were written in the project. Served code is often not the code on disk
// (React, TypeScript, Vue), so source maps are followed back to the real files.

const fs = require("fs");
const path = require("path");
const { instrument, within, parse } = require("../node/instrument.cjs");

const ROOT = path.resolve(process.env.PYFLOWLENS_ROOT || process.cwd());
const SOURCES = /\.(m?js|cjs|jsx|m?ts|cts|tsx|vue|svelte|astro)$/i;
const PAGES = /\.(html?|php|jinja2?|j2|twig|erb|ejs|hbs|njk|cshtml|jsp|vue)$/i;
const NOT_SOURCE = new Set(["node_modules", "dist", "build", "out", "coverage", "vendor", "target", "venv",
  "__pycache__", "bower_components", "site-packages"]);

// Helpers that build tools add. They would only be noise among the variables.
const GENERATED = /^(_c\d*|_s\d*|_jsx\w*|\w*__WEBPACK\w*|\$Refresh\w+|\$RefreshSig\$|__vite\w*|_hoisted_\d+|_sfc_\w+|_ctx|_cache|\$props|\$setup|\$data|\$options|prevRefresh\w+)$/;

// Statements that a build tool adds, for hot reloading or to set up a component.
const HELPERS = new RegExp("^(" + [
  "_c\\d*\\s*=", "_s\\d*\\(", "\\$Refresh", "var\\s+_[cs]\\d*\\b", "import\\.meta\\.hot",       // React
  "__expose\\(", "const __returned__", "Object\\.defineProperty\\(__", "const _hoisted_",             // Vue
  "const _sfc_main\\b", "_sfc_main\\.__", "typeof __VUE", "export default (/\\*[^*]*\\*/\\s*)?_export_sfc",
].join("|") + ")");

// Lets rewritten code run where the recorder is not loaded, such as in a worker.
const GUARD = ";globalThis.__pyfl||(globalThis.__pyfl=(s=>({module:()=>s,enter:()=>s,own(){}}))" +
  "({line(){},test:(n,g,v)=>v,pause:(n,g,v)=>v,resume:v=>v,ret:(n,g,v)=>v,end(){},raise(){},exit(){}}));";

// ---- the project's files ---------------------------------------------------

let index = null, indexedAt = 0;

function buildIndex() {
  const byName = new Map(), pages = [];
  let seen = 0;
  const walk = (folder, depth) => {
    let entries;
    try { entries = fs.readdirSync(folder, { withFileTypes: true }); } catch { return; }
    for (const entry of entries) {
      if (seen > 20000) return;
      const full = path.join(folder, entry.name);
      if (entry.isDirectory()) {
        if (!entry.name.startsWith(".") && !NOT_SOURCE.has(entry.name) && depth < 12) walk(full, depth + 1);
      } else if (SOURCES.test(entry.name) || PAGES.test(entry.name)) {
        seen++;
        if (SOURCES.test(entry.name)) {
          if (!byName.has(entry.name)) byName.set(entry.name, []);
          byName.get(entry.name).push(full);
        }
        if (PAGES.test(entry.name)) pages.push(full);
      }
    }
  };
  walk(ROOT, 0);
  index = { byName, pages };
  indexedAt = Date.now();
}

const tidy = (text) => text.replace(/^\uFEFF/, "").replace(/\r\n?/g, "\n").trimEnd();

function readFile(file) {
  try { return tidy(fs.readFileSync(file, "utf8")); } catch { return null; }
}

function projectFiles() {
  if (!index) buildIndex();
  return index;
}

// The project file with this name and exactly this content.
function byContent(name, content) {
  const wanted = tidy(content);
  for (let attempt = 0; attempt < 2; attempt++) {
    for (const file of projectFiles().byName.get(name) || []) {
      if (readFile(file) === wanted) return file;
    }
    if (Date.now() - indexedAt < 1500) break;
    buildIndex();                               // the file may be new
  }
  return null;
}

// ---- source maps -------------------------------------------------------------

const BASE64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

// For every generated line, its [column, source, original line] in column order.
function decode(mappings) {
  const lines = [];
  let line = [], column = 0, source = 0, original = 0, originalColumn = 0;
  let values = [], value = 0, shift = 0;
  const end = () => {
    if (!values.length) return;
    column += values[0];
    if (values.length > 3) {
      source += values[1];
      original += values[2];
      originalColumn += values[3];
      line.push([column, source, original]);
    } else {
      line.push([column, -1, -1]);
    }
    values = [];
  };
  for (const char of mappings) {
    if (char === ",") end();
    else if (char === ";") {
      end();
      line.sort((a, b) => a[0] - b[0]);
      lines.push(line);
      line = [];
      column = 0;
    } else {
      const digit = BASE64.indexOf(char);
      value += (digit & 31) * 2 ** shift;
      if (digit & 32) shift += 5;
      else {
        values.push(value % 2 ? -Math.floor(value / 2) : value / 2);
        value = shift = 0;
      }
    }
  }
  end();
  line.sort((a, b) => a[0] - b[0]);
  lines.push(line);
  return lines;
}

// A map as {sources, contents, lines}; maps made of sections are joined.
function flatten(map) {
  if (!map.sections) {
    const root = map.sourceRoot ? map.sourceRoot.replace(/\/?$/, "/") : "";
    return { sources: (map.sources || []).map((s) => root + s), contents: map.sourcesContent || [],
      lines: decode(map.mappings || "") };
  }
  const out = { sources: [], contents: [], lines: [] };
  for (const section of map.sections) {
    if (!section.map) continue;
    const part = flatten(section.map);
    const base = out.sources.length;
    part.sources.forEach((s, i) => { out.sources.push(s); out.contents.push(part.contents[i]); });
    part.lines.forEach((segments, i) => {
      const at = section.offset.line + i;
      while (out.lines.length <= at) out.lines.push([]);
      const shift = i === 0 ? section.offset.column : 0;
      for (const [column, source, line] of segments) {
        out.lines[at].push([column + shift, source < 0 ? -1 : source + base, line]);
      }
    });
  }
  return out;
}

async function mapOf(code, url, fetchText) {
  const found = [...code.matchAll(/\/\/[#@]\s*sourceMappingURL=(\S+)\s*$/gm)].pop();
  if (!found) return null;
  const address = found[1];
  try {
    if (address.startsWith("data:")) {
      const comma = address.indexOf(",");
      const body = address.slice(comma + 1);
      const text = /;base64/i.test(address.slice(0, comma)) ? Buffer.from(body, "base64").toString("utf8")
        : decodeURIComponent(body);
      return flatten(JSON.parse(text));
    }
    return flatten(JSON.parse(await fetchText(new URL(address, url).href)));
  } catch {
    return null;
  }
}

// Which project file a source map entry stands for, or null.
function projectSource(name, content, url) {
  const clean = decodeURIComponentSafe(name.split("?")[0])
    .replace(/^[a-z-]+:\/\/\/?[^/]*(?=\/\.\/)/, "")        // webpack://app/./src/x.js -> /./src/x.js
    .replace(/^(webpack(-internal)?|turbopack|file):\/*(\([^)]*\)\/)?/, "")
    .replace(/^\[project\]\//, "")
    .replace(/^\/?(\.\/)+/, "");
  if (/(^|\/)node_modules\/|^\(?webpack\)?\/|^\\0/.test(clean) || !SOURCES.test(clean)) return null;
  const base = clean.split("/").pop();
  if (content !== undefined && content !== null) return byContent(base, content);
  // No copy of the source in the map: go by the path alone.
  const guesses = [path.resolve(ROOT, clean), path.resolve("/", clean)];
  try { guesses.push(path.resolve(ROOT, "." + path.posix.join(path.posix.dirname(new URL(url).pathname), clean))); } catch { /* not a URL */ }
  for (const guess of guesses) {
    if (within(ROOT, guess) !== null && fs.existsSync(guess)) return guess;
  }
  const same = (projectFiles().byName.get(base) || []).filter((f) => f.split(path.sep).join("/").endsWith("/" + clean));
  return same.length === 1 ? same[0] : null;
}

function decodeURIComponentSafe(text) {
  try { return decodeURIComponent(text); } catch { return text; }
}

// ---- rewriting ---------------------------------------------------------------

function sourceType(code) {
  try { parse(code, "script"); return "script"; } catch { return "module"; }
}

function record(code, filename, locate) {
  const found = (node) => (HELPERS.test(code.substr(node.start, 60)) ? null : locate(node));
  const out = instrument(code, filename, sourceType(code),
    { locate: found, hide: (n) => GENERATED.test(n), prelude: GUARD });
  return out.includes("globalThis.__pyfl.") ? out : null;        // null: nothing to record in it
}

// webpack's default development build puts each module inside eval("...").
async function rewriteEvals(code, url, fetchText) {
  if (!/\beval\(|__webpack_require__\.ts\(/.test(code) || !code.includes("sourceURL")) return null;
  let tree;
  try { tree = parse(code, sourceType(code)); } catch { return null; }
  const found = [];
  const walk = (node) => {
    if (node.type === "CallExpression" && node.callee.type === "Identifier" && node.callee.name === "eval") {
      let text = node.arguments[0];
      if (text && text.type === "CallExpression" && text.arguments.length) text = text.arguments[0];   // trusted types
      if (text && text.type === "Literal" && typeof text.value === "string" && text.value.includes("sourceURL")) {
        found.push(text);
        return;
      }
    }
    for (const key of Object.keys(node)) {
      const value = node[key];
      if (Array.isArray(value)) value.forEach((v) => v && typeof v.type === "string" && walk(v));
      else if (value && typeof value.type === "string") walk(value);
    }
  };
  walk(tree);
  let out = "", done = 0, changed = false;
  for (const literal of found.sort((a, b) => a.start - b.start)) {
    const inner = await rewriteScript(literal.value, url, fetchText);
    if (inner === null) continue;
    out += code.slice(done, literal.start) + JSON.stringify(inner);
    done = literal.end;
    changed = true;
  }
  return changed ? out + code.slice(done) : null;
}

// True for webpack's default development build: the project's modules run
// through eval() with no source map, so nothing says which lines they are.
function builtWithoutMaps(code) {
  return /\beval\(/.test(code) && !/\/\/# sourceMappingURL=data:/.test(code) &&
    /\/\/# sourceURL=webpack:\/\/[^\s"'\\?]*\/\.\/(?!node_modules\/)[^\s"'\\?]+\.(m?js|cjs|jsx|m?ts|cts|tsx|vue|svelte)\b/.test(code);
}

// The new code for a script, or null to leave it as it is.
async function rewriteScript(code, url, fetchText) {
  let address = "";
  try { address = decodeURIComponentSafe(new URL(url).pathname); } catch { /* inside an eval */ }
  if (/\/node_modules\/|\/@vite\/|\/@react-refresh|\/@id\/__x00__/.test(address)) return null;
  const inside = await rewriteEvals(code, url, fetchText);
  if (inside !== null) return inside;

  const map = await mapOf(code, url, fetchText);
  if (map) {
    const files = map.sources.map((name, i) => projectSource(name, map.contents[i], url));
    if (!files.some(Boolean)) return null;
    const written = files.map((file) => file && (readFile(file) || "").split("\n"));
    const locate = (node) => {
      const segments = map.lines[node.loc.start.line - 1];
      if (!segments || !segments.length) return null;
      let low = 0, high = segments.length;
      while (low < high) {                                   // the last segment at or before the column
        const middle = (low + high) >> 1;
        if (segments[middle][0] <= node.loc.start.column) low = middle + 1;
        else high = middle;
      }
      if (!low) return null;
      const [, source, line] = segments[low - 1];
      if (source < 0 || !files[source]) return null;
      // An "import" becomes all sorts of code; none of it is a step worth seeing.
      if (node.type !== "Program" && /^\s*import\b/.test(written[source][line] || "")) return null;
      return { file: files[source], line: line + 1 };
    };
    return record(code, "", locate);
  }

  const file = byContent(address.split("/").pop(), code);   // served just as written
  return file && record(code, file, (node) => ({ file, line: node.loc.start.line }));
}

// Scripts written straight into a page. The page may be built from a template,
// so each script is looked for, word for word, in the project's pages.
function rewritePage(html) {
  const pattern = /(<script\b([^>]*)>)([\s\S]*?)(<\/script\s*>)/gi;
  let changed = false;
  const out = html.replace(pattern, (whole, opening, attributes, body, closing) => {
    if (/\bsrc\s*=/i.test(attributes) || !body.trim()) return whole;
    const type = /\btype\s*=\s*["']?([^"'\s>]+)/i.exec(attributes);
    if (type && !/^(module|text\/javascript|application\/javascript)$/i.test(type[1])) return whole;
    const wanted = body.replace(/\r\n?/g, "\n");
    for (const file of projectFiles().pages) {
      const source = readFile(file);
      const at = source === null ? -1 : source.indexOf(wanted.trimEnd());
      if (at < 0) continue;
      const before = source.slice(0, at).split("\n").length - 1;
      const result = record(wanted, file, (node) => ({ file, line: node.loc.start.line + before }));
      if (result === null) return whole;
      changed = true;
      return opening + result + closing;
    }
    return whole;
  });
  // A script that has been changed no longer matches its integrity check.
  const clean = out.replace(/\sintegrity\s*=\s*("[^"]*"|'[^']*')/gi, "");
  return changed || clean !== html ? clean : null;
}

module.exports = { rewriteScript, rewritePage, builtWithoutMaps, decode, flatten };
