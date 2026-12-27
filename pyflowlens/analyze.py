"""Read a source file and work out its sections and a plain-English note per line."""
import ast

COMPOUND = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, ast.With, ast.AsyncWith,
            ast.Match, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
if hasattr(ast, "TryStar"):
    COMPOUND += (ast.TryStar,)


def short(node, limit=48):
    try:
        text = " ".join(ast.unparse(node).split())
    except Exception:
        return "…"
    return text if len(text) <= limit else text[: limit - 1] + "…"


def code(node, limit=48):
    return f"`{short(node, limit)}`"


def call_name(node):
    if isinstance(node, ast.Await):
        node = node.value
    return short(node.func, 32) if isinstance(node, ast.Call) else None


METHODS = {
    "append": "Adds {a} to the end of `{o}`",
    "extend": "Adds every item of {a} to `{o}`",
    "insert": "Inserts into `{o}`",
    "pop": "Takes an item out of `{o}`",
    "remove": "Removes {a} from `{o}`",
    "add": "Adds {a} to `{o}`",
    "update": "Updates `{o}` with {a}",
    "sort": "Sorts `{o}` in place",
    "clear": "Empties `{o}`",
    "commit": "Saves the pending changes through `{o}`",
}


def describe_call(node):
    func = node.func
    if isinstance(func, ast.Attribute) and func.attr in METHODS:
        arg = code(node.args[0], 32) if node.args else "a value"
        return METHODS[func.attr].format(a=arg, o=short(func.value, 30))
    if isinstance(func, ast.Name) and func.id == "print":
        return "Prints to the console"
    return f"Calls {code(node, 60)}"


def describe_value(node):
    if isinstance(node, ast.Await):
        return f"waits for {code(node.value)}"
    if isinstance(node, ast.Call):
        return f"calls {code(node)}"
    if isinstance(node, ast.ListComp):
        return f"builds a list from {code(node.generators[0].iter)}"
    if isinstance(node, ast.DictComp):
        return f"builds a dictionary from {code(node.generators[0].iter)}"
    if isinstance(node, ast.SetComp):
        return f"builds a set from {code(node.generators[0].iter)}"
    return f"works out {code(node)}"


def describe(node):
    """Return (kind, sentence) for one statement."""
    if isinstance(node, (ast.Assign, ast.AnnAssign)):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        names = ", ".join(code(t, 30) for t in targets)
        if node.value is None:
            return "declare", f"Declares {names}"
        if isinstance(node.value, (ast.Constant, ast.Name, ast.Attribute, ast.List, ast.Dict,
                                   ast.Tuple)):
            return "assign", f"Stores {code(node.value)} in {names}"
        value = describe_value(node.value)
        return "assign", f"{value[0].upper()}{value[1:]} and stores it in {names}"
    if isinstance(node, ast.AugAssign):
        verb = {ast.Add: "Adds {v} to {t}", ast.Sub: "Subtracts {v} from {t}",
                ast.Mult: "Multiplies {t} by {v}", ast.Div: "Divides {t} by {v}"}
        return "assign", verb.get(type(node.op), "Updates {t} using {v}").format(
            v=code(node.value, 32), t=code(node.target, 30))
    if isinstance(node, ast.If):
        return "if", f"Checks whether {code(node.test)}"
    if isinstance(node, (ast.For, ast.AsyncFor)):
        return "for", f"Takes the next item from {code(node.iter)} as {code(node.target, 30)}"
    if isinstance(node, ast.While):
        return "while", f"Repeats while {code(node.test)}"
    if isinstance(node, ast.Return):
        if node.value is None:
            return "return", "Leaves the function"
        return "return", f"Prepares the result {code(node.value, 60)}"
    if isinstance(node, ast.Raise):
        return "raise", f"Raises an error: {code(node.exc)}" if node.exc else "Passes the error on"
    if isinstance(node, ast.Expr):
        value = node.value.value if isinstance(node.value, ast.Await) else node.value
        if isinstance(value, ast.Call):
            text = describe_call(value)
            if isinstance(node.value, ast.Await):
                text = "Waits: " + text[0].lower() + text[1:]
            return "call", text
        if isinstance(value, (ast.Yield, ast.YieldFrom)):
            return "yield", f"Hands {code(value.value) if value.value else 'control'} back to the caller"
        return "expr", f"Evaluates {code(node.value)}"
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        names = ", ".join(a.asname or a.name for a in node.names)
        return "import", f"Loads `{names}`"
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return "def", f"Defines the function `{node.name}` (it does not run yet)"
    if isinstance(node, ast.ClassDef):
        return "def", f"Defines the class `{node.name}`"
    if isinstance(node, (ast.With, ast.AsyncWith)):
        return "with", f"Opens {code(node.items[0].context_expr)}; it closes by itself afterwards"
    if isinstance(node, ast.Try) or type(node).__name__ == "TryStar":
        return "try", "Starts a block whose errors are handled below"
    if isinstance(node, ast.Match):
        return "match", f"Picks a case for {code(node.subject)}"
    simple = {ast.Break: "Stops the loop early", ast.Continue: "Skips to the next loop turn",
              ast.Pass: "Does nothing"}
    return "other", simple.get(type(node), f"Runs {code(node)}")


def title_for(stmts):
    first = stmts[0]
    if isinstance(first, ast.If):
        return f"Check {short(first.test, 34)}"
    if isinstance(first, (ast.For, ast.AsyncFor)):
        return f"Loop over {short(first.iter, 34)}"
    if isinstance(first, ast.While):
        return f"Repeat while {short(first.test, 30)}"
    if isinstance(first, ast.Try) or type(first).__name__ == "TryStar":
        return "Try, and handle errors"
    if isinstance(first, (ast.With, ast.AsyncWith)):
        return f"Using {short(first.items[0].context_expr, 34)}"
    if isinstance(first, ast.Match):
        return f"Choose by {short(first.subject, 34)}"
    if isinstance(first, ast.Raise):
        return f"Raise {short(first.exc, 30)}" if first.exc else "Pass the error on"
    if isinstance(first, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return f"Define {first.name}"
    if all(isinstance(s, (ast.Import, ast.ImportFrom)) for s in stmts):
        return "Imports"
    if isinstance(stmts[-1], ast.Return):
        return "Return the result" if len(stmts) == 1 else "Finish and return"
    names, calls = [], []
    for s in stmts:
        if isinstance(s, (ast.Assign, ast.AnnAssign)):
            for t in (s.targets if isinstance(s, ast.Assign) else [s.target]):
                names.append(short(t, 20))
        elif isinstance(s, ast.AugAssign):
            names.append(short(s.target, 20))
        elif isinstance(s, ast.Expr) and call_name(s.value):
            calls.append(call_name(s.value))
    if names:
        return "Set " + ", ".join(list(dict.fromkeys(names))[:3])
    if calls:
        return "Call " + ", ".join(calls[:2])
    return "Steps"


def comment_above(lines, lineno):
    found = []
    i = lineno - 2
    while i >= 0 and lines[i].strip().startswith("#"):
        found.append(lines[i].strip().lstrip("#").strip(" -=*#"))
        i -= 1
    found = [c for c in reversed(found) if c]
    return found[0] if found else ""


def first_line(node):
    decorators = getattr(node, "decorator_list", None)
    return min([node.lineno] + [d.lineno for d in decorators or []])


def sections_of(body, lines):
    body = list(body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
            and isinstance(body[0].value.value, str):
        body = body[1:]
    groups = []
    previous_compound = True
    for stmt in body:
        start = first_line(stmt)
        comment = comment_above(lines, start)
        blank = start >= 2 and not lines[start - 2].strip()
        compound = isinstance(stmt, COMPOUND)
        # "# Add up every line / total = 0 / for ..." is one section, not two.
        joins = (compound and not previous_compound and not comment and not blank
                 and groups and groups[-1]["comment"])
        if joins:
            groups[-1]["stmts"].append(stmt)
        elif not groups or compound or previous_compound or comment or blank:
            groups.append({"comment": comment, "stmts": [stmt]})
        else:
            groups[-1]["stmts"].append(stmt)
        previous_compound = compound
    return [{"start": first_line(g["stmts"][0]),
             "end": g["stmts"][-1].end_lineno,
             "title": g["comment"] or title_for(g["stmts"])} for g in groups]


def analyze(source):
    result = {"notes": {}, "stmt": {}, "functions": {}}
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return result
    lines = source.splitlines()
    result["functions"]["module"] = {
        "doc": (ast.get_docstring(tree) or "").strip().split("\n")[0],
        "sections": sections_of(tree.body, lines),
    }

    def visit(node):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                result["functions"][str(first_line(child))] = {
                    "doc": (ast.get_docstring(child) or "").strip().split("\n")[0],
                    "sections": sections_of(child.body, lines),
                }
            if isinstance(child, ast.excepthandler):
                what = code(child.type) if child.type else "any error"
                result["notes"][child.lineno] = {"kind": "except", "text": f"Catches {what}"}
                result["stmt"][child.lineno] = child.lineno
            docstring = (isinstance(child, ast.Expr) and isinstance(child.value, ast.Constant)
                         and isinstance(child.value.value, str))
            if isinstance(child, ast.stmt) and not docstring:
                kind, text = describe(child)
                note = {"kind": kind, "text": text}
                body = getattr(child, "body", None)
                end = child.end_lineno
                if isinstance(body, list) and body:
                    end = max(child.lineno, body[0].lineno - 1)
                    if isinstance(child, (ast.If, ast.For, ast.AsyncFor, ast.While)):
                        note["body"] = [body[0].lineno, body[-1].end_lineno]
                result["notes"][child.lineno] = note
                for n in range(child.lineno, end + 1):
                    result["stmt"][n] = child.lineno
            visit(child)

    visit(tree)
    return result
