"use strict";
// Adds recording calls to a project's JavaScript as Node loads it. Only text is
// inserted, never a new line, so line numbers in errors stay the same.

const path = require("path");
const acorn = require("./vendor/acorn.cjs");

const ROOT = path.resolve(process.env.PYFLOWLENS_ROOT || process.cwd());
const HERE = path.resolve(__dirname, "..", "..");
const LOOPS = new Set(["ForStatement", "ForInStatement", "ForOfStatement", "WhileStatement", "DoWhileStatement"]);
const FUNCTIONS = new Set(["FunctionDeclaration", "FunctionExpression", "ArrowFunctionExpression"]);

// The path of `filename` inside `folder`, or null if it is somewhere else.
// `paths` is path.win32 or path.posix in tests.
function within(folder, filename, paths = path) {
  const inside = paths.relative(folder, filename);
  // On Windows a file on another drive comes back as an absolute path.
  if (!inside || inside === ".." || inside.startsWith(".." + paths.sep) || paths.isAbsolute(inside)) return null;
  return inside;
}

function shouldRecord(filename) {
  if (!path.isAbsolute(filename) || within(HERE, filename) !== null) return false;
  const inside = within(ROOT, filename);
  if (inside === null) return false;
  return !inside.split(path.sep).slice(0, -1).some((part) => part === "node_modules" || part.startsWith("."));
}

function parse(source, sourceType) {
  return acorn.parse(source, {
    ecmaVersion: "latest", sourceType, locations: true, preserveParens: true, allowHashBang: true,
    allowReturnOutsideFunction: true, allowAwaitOutsideFunction: true,
  });
}

function children(node) {
  const out = [];
  for (const key of Object.keys(node)) {
    if (key === "loc") continue;
    const value = node[key];
    if (Array.isArray(value)) out.push(...value.filter((x) => x && typeof x.type === "string"));
    else if (value && typeof value.type === "string") out.push(value);
  }
  return out;
}

function namesIn(pattern, out = []) {
  if (!pattern) return out;
  if (pattern.type === "Identifier") out.push(pattern.name);
  else if (pattern.type === "AssignmentPattern") namesIn(pattern.left, out);
  else if (pattern.type === "RestElement") namesIn(pattern.argument, out);
  else if (pattern.type === "ArrayPattern") pattern.elements.forEach((e) => namesIn(e, out));
  else if (pattern.type === "ObjectPattern") pattern.properties.forEach((p) => namesIn(p.value || p.argument, out));
  return out;
}

// Variables worth showing: not functions, classes or imported modules.
function declaredBy(statement) {
  if (!statement) return [];
  if (statement.type === "ExportNamedDeclaration") return declaredBy(statement.declaration);
  if (statement.type !== "VariableDeclaration") return [];
  return statement.declarations.filter((d) => {
    let init = d.init;
    while (init && (init.type === "AwaitExpression" || init.type === "MemberExpression")) init = init.argument || init.object;
    if (!init) return true;
    if (FUNCTIONS.has(init.type) || init.type === "ClassExpression" || init.type === "ImportExpression") return false;
    return !(init.type === "CallExpression" && init.callee.name === "require");
  }).flatMap((d) => namesIn(d.id));
}

function referenced(node, out = new Set()) {
  if (node.type === "Identifier") out.add(node.name);
  if (node.type === "MemberExpression" && !node.computed) return referenced(node.object, out);
  if (node.type === "Property" && !node.computed && !node.shorthand) return referenced(node.value, out);
  children(node).forEach((child) => referenced(child, out));
  return out;
}

function breaksOut(loop) {
  const search = (node, nested) => {
    if (node.type === "BreakStatement") return node.label !== null || !nested;
    if (FUNCTIONS.has(node.type)) return false;
    const deeper = nested || LOOPS.has(node.type) || node.type === "SwitchStatement";
    return children(node).some((child) => search(child, deeper));
  };
  return search(loop.body, false);
}

function instrument(source, filename, sourceType) {
  const tree = parse(source, sourceType);
  const edits = [];
  const add = (at, text) => edits.push({ at, text });
  const file = JSON.stringify(filename);

  const vars = (scope) => {
    const entries = [...new Set(scope.locals)].map((n) => `${JSON.stringify(n)}:()=>${n}`);
    for (const [name, label] of scope.outer) if (!scope.locals.includes(name)) entries.push(`${JSON.stringify(label)}:()=>${name}`);
    if (scope.hasThis) entries.push('"this":()=>this');
    return `{${entries.join(",")}}`;
  };
  const nested = (scope) => ({ ...scope, locals: [...scope.locals] });
  const line = (node, scope) => `;__pf.line(${node.loc.start.line},${vars(scope)});`;

  function functionName(node, parent) {
    if (node.id) return node.id.name;
    if (!parent) return "function";
    if (parent.type === "VariableDeclarator" && parent.id.name) return parent.id.name;
    if (parent.type === "MethodDefinition" || parent.type === "Property" || parent.type === "PropertyDefinition") {
      return parent.key.name || String(parent.key.value || "method");
    }
    if (parent.type === "AssignmentExpression") return source.slice(parent.left.start, parent.left.end).slice(0, 40);
    if (parent.type === "CallExpression" || parent.type === "NewExpression") {
      const callee = source.slice(parent.callee.start, parent.callee.end).split("\n").pop().slice(-30);
      const first = parent.arguments[0];
      const route = first && typeof first.value === "string" ? ` "${first.value.slice(0, 30)}"` : "";
      return `${callee}${route} callback`;
    }
    return "callback";
  }

  function enterFunction(node, parent, outerScope, className, isMethod) {
    let name = functionName(node, parent);
    if (className) name = name === "constructor" ? `${className}.constructor` : `${className}.${name}`;
    const params = node.params.flatMap((p) => namesIn(p));
    const used = referenced(node.body);
    const outer = [];
    for (const [n, label] of outerScope.outer) if (used.has(n)) outer.push([n, label]);
    for (const n of outerScope.locals) if (used.has(n)) outer.push([n, outerScope.isModule ? `global ${n}` : n]);
    const scope = {
      locals: params, outer: outer.filter(([n]) => !params.includes(n)), isModule: false,
      // An arrow function shares its surroundings' "this"; only show it for real methods.
      hasThis: isMethod && node.type !== "ArrowFunctionExpression",
    };
    node.params.forEach((p) => visit(p, node, scope));
    const enter = `const __pf=globalThis.__pyfl.enter(${file},${JSON.stringify(name)},${node.loc.start.line},${node.async},${vars({ ...scope, hasThis: false })});try{`;
    const leave = "}catch(__e){__pf.raise(__e);throw __e}finally{__pf.exit()}";

    if (node.body.type !== "BlockStatement") {
      add(node.body.start, `{${enter}return __pf.ret(${node.body.loc.start.line},${vars(scope)},(`);
      visit(node.body, node, scope);
      add(node.body.end, `))${leave}}`);
      return;
    }
    const body = node.body.body;
    let first = 0;
    while (first < body.length && body[first].directive) first++;
    add(first < body.length ? body[first].start : node.body.end - 1, enter);
    const inside = nested(scope);
    statements(body.slice(first), node.body, inside);
    add(node.body.end - 1, `;__pf.end(${vars(inside)});${leave}`);
  }

  function statements(list, parent, scope) {
    for (const statement of list) statement_(statement, parent, scope);
  }

  // A statement that sits in a list, or alone after if/else/while.
  function statement_(node, parent, scope) {
    const bare = node.type === "ExportNamedDeclaration" || node.type === "ExportDefaultDeclaration" ? node.declaration : node;
    const silent = !bare || bare.type === "FunctionDeclaration" || node.type === "ImportDeclaration" ||
      node.type === "EmptyStatement" || node.type === "BlockStatement";
    const core = node.type === "LabeledStatement" ? node.body : node;
    const loop = LOOPS.has(core.type);
    if (!silent && !loop) add(node.start, line(node, scope));
    visit(node, parent, scope);
    if (loop && (core.type === "ForInStatement" || core.type === "ForOfStatement") && !breaksOut(core)) {
      add(node.end, line(node, scope));
    }
    scope.locals.push(...declaredBy(node));
    if (bare && bare.type === "ClassDeclaration" && bare.id) add(node.end, `;globalThis.__pyfl.own(${bare.id.name});`);
  }

  // The body of an if or a loop, which may or may not have braces.
  function block(node, parent, scope, opening) {
    const inside = nested(scope);
    if (node.type === "BlockStatement") {
      if (opening) add(node.start + 1, opening(inside));
      statements(node.body, node, inside);
    } else {
      add(node.start, `{${opening ? opening(inside) : ""}`);
      statement_(node, parent, inside);
      add(node.end, "}");
    }
  }

  function visit(node, parent, scope, className) {
    switch (node.type) {
      case "FunctionDeclaration":
      case "FunctionExpression":
      case "ArrowFunctionExpression": {
        const method = parent && parent.type === "MethodDefinition";
        return enterFunction(node, parent, scope, method ? className : null, method);
      }
      case "ClassDeclaration":
      case "ClassExpression": {
        const name = node.id ? node.id.name : parent && parent.id ? parent.id.name : "class";
        if (node.superClass) visit(node.superClass, node, scope);
        for (const member of node.body.body) {
          if (member.type === "MethodDefinition") visit(member.value, member, scope, name);
          else if (member.value) visit(member.value, member, scope);
        }
        return;
      }
      case "BlockStatement":
      case "StaticBlock":
        return statements(node.body, node, nested(scope));
      case "IfStatement":
        visit(node.test, node, scope);
        block(node.consequent, node, scope);
        if (node.alternate) block(node.alternate, node, scope);
        return;
      case "WhileStatement":
      case "DoWhileStatement":
      case "ForStatement": {
        const inside = nested(scope);
        if (node.init) { visit(node.init, node, inside); inside.locals.push(...declaredBy(node.init)); }
        if (node.test) {
          add(node.test.start, `__pf.test(${node.loc.start.line},${vars(inside)},(`);
          visit(node.test, node, inside);
          add(node.test.end, "))");
        }
        if (node.update) visit(node.update, node, inside);
        return block(node.body, node, inside, node.test ? null : (s) => line(node, s));
      }
      case "ForInStatement":
      case "ForOfStatement": {
        const inside = nested(scope);
        visit(node.right, node, scope);
        inside.locals.push(...(node.left.type === "VariableDeclaration"
          ? node.left.declarations.flatMap((d) => namesIn(d.id)) : []));
        return block(node.body, node, inside, (s) => line(node, s));
      }
      case "SwitchStatement":
        visit(node.discriminant, node, scope);
        for (const one of node.cases) statements(one.consequent, one, nested(scope));
        return;
      case "CatchClause": {
        const inside = nested(scope);
        inside.locals.push(...namesIn(node.param));
        return statements(node.body.body, node.body, inside);
      }
      case "ReturnStatement":
        if (!node.argument) return add(node.start + 6, ` __pf.ret(${node.loc.start.line},${vars(scope)})`);
        add(node.argument.start, ` __pf.ret(${node.loc.start.line},${vars(scope)},(`);
        visit(node.argument, node, scope);
        return add(node.argument.end, "))");
      case "AwaitExpression":
      case "YieldExpression": {
        if (node.delegate) return visit(node.argument, node, scope);
        const pause = `__pf.pause(${node.loc.start.line},${vars(scope)},`;
        add(node.start, "__pf.resume(");
        if (node.argument) {
          add(node.argument.start, ` ${pause}(`);
          visit(node.argument, node, scope);
          add(node.argument.end, "))");
          return add(node.end, ")");
        }
        return add(node.end, ` ${pause}void 0))`);
      }
      default:
        for (const child of children(node)) visit(child, node, scope);
    }
  }

  const body = tree.body;
  let first = 0;
  while (first < body.length && body[first].directive) first++;
  if (first >= body.length) return source;
  const scope = { locals: [], outer: [], hasThis: false, isModule: true };
  add(body[first].start, `const __pf=globalThis.__pyfl.module(${file});`);
  statements(body.slice(first), tree, scope);
  add(source.length, `\n;__pf.end(${vars(scope)});__pf.exit();\n`);

  // Insertions at one spot keep the order they were made in: outer before inner
  // when opening, inner before outer when closing.
  edits.sort((a, b) => a.at - b.at);
  let out = "", done = 0;
  for (const edit of edits) {
    out += source.slice(done, edit.at) + edit.text;
    done = edit.at;
  }
  return out + source.slice(done);
}

let complained = false;

// Never let a mistake here stop the person's program from loading.
function safeInstrument(source, filename, sourceType) {
  try {
    const out = instrument(source, filename, sourceType);
    parse(out, sourceType);
    return out;
  } catch (error) {
    if (!complained) process.stderr.write(`pyflowlens: not recording ${filename}: ${error.message}\n`);
    complained = true;
    return source;
  }
}

module.exports = { instrument: safeInstrument, shouldRecord, within };
