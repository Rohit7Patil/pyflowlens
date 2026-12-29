"""Record a compiled program (C, C++, Rust, Go). Runs inside GDB, not on its own.

Breakpoints are placed on the project's own functions only, so library code
runs at full speed, and project code called back by a library is still seen.
A function's line breakpoints are added the first time it is entered.
"""
import importlib.util
import json
import os
import re

import gdb

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location(
    "pyflowlens_serialize", os.path.join(HERE, os.pardir, "serialize.py"))
_limits = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_limits)
MAX_ITEMS, MAX_STR, MAX_DEPTH = _limits.MAX_ITEMS, _limits.MAX_STR, _limits.MAX_DEPTH
MAX_CHAIN_DEPTH, BUDGET, LINKS = _limits.MAX_CHAIN_DEPTH, _limits.BUDGET, _limits.LINKS

ROOT = os.path.realpath(os.environ["PYFLOWLENS_ROOT"])
MAX_STEPS = int(os.environ.get("PYFLOWLENS_MAX_STEPS", "5000"))
OUT = open(os.path.join(os.environ["PYFLOWLENS_EVENTS"], "native.ndjson"), "a",
           encoding="utf-8")
SOURCES = (".c", ".h", ".cpp", ".cc", ".cxx", ".hpp", ".hh", ".rs", ".go")
NOT_MINE = {"target", "vendor", "node_modules", "third_party", ".cargo", "pkg"}
CLOSER = re.compile(r"^\s*[}\])]+[;,)]*\s*(//.*)?$")
LOOP = re.compile(r"^\s*(\}\s*)?('?\w+\s*:\s*)?(for|while|loop)\b")
CRASHES = {"SIGSEGV": "bad memory access", "SIGABRT": "aborted", "SIGFPE": "arithmetic error",
           "SIGBUS": "bad memory access", "SIGILL": "illegal instruction"}
MAX_STACK = 400
STD_ERRORS = {f"std::{kind}" for kind in (
    "logic_error", "invalid_argument", "domain_error", "length_error", "out_of_range",
    "runtime_error", "range_error", "overflow_error", "underflow_error")}


def send(**event):
    OUT.write(json.dumps(event) + "\n")
    OUT.flush()


def quiet(command):
    return gdb.execute(command, to_string=True)


def warn(message):
    os.write(4, f"pyflowlens: {message}\n".encode())      # the real error output


def breakpoint(*where, **how):
    point = gdb.Breakpoint(*where, internal=True, **how)
    point.silent = True
    return point


_mine = {}


def is_mine(path):
    if path not in _mine:
        real = os.path.realpath(path)
        inside = os.path.isabs(path) and real.startswith(ROOT + os.sep) and os.path.isfile(real)
        _mine[path] = (inside and real.endswith(SOURCES)
                       and not NOT_MINE & set(os.path.relpath(real, ROOT).split(os.sep)[:-1]))
    return _mine[path]


_texts = {}


def text_of(path, line):
    if path not in _texts:
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                _texts[path] = handle.read().split("\n")
        except OSError:
            _texts[path] = []
    lines = _texts[path]
    return lines[line - 1] if 0 < line <= len(lines) else ""


TOKEN = re.compile(
    r"operator\s*(?:\(\)|\[\]|->\*?|<<=?|>>=?|<=>|<=|>=|==|!=|&&|\|\||\+\+|--|[-+*/%^&|]=|[-+*/%^&|<>=!~,])"
    r"|<lambda\([^()]*\)>|\{lambda\([^()]*\)#\d+\}|.")


def bare_name(name):
    """C++ and Rust names without parameters, template arguments or return type."""
    tokens = TOKEN.findall(name.replace("(anonymous namespace)::", ""))
    out, depth, i = [], 0, 0
    while i < len(tokens):
        token = tokens[i]
        if token.startswith(("<lambda", "{lambda")):
            out.append("lambda" if depth == 0 else "")
        elif token == "<":
            depth += 1
        elif token == ">":
            depth = max(0, depth - 1)
        elif token == "(" and depth == 0:
            level = 0
            while i < len(tokens):
                level += {"(": 1, ")": -1}.get(tokens[i], 0)
                i += 1
                if level == 0:
                    break
            rest = "".join(tokens[i:]).replace(" const::", "::", 1)
            if not rest.startswith("::"):       # not a scope such as main()::lambda
                break
            tokens, i = list(TOKEN.findall(rest)), 0
            continue
        elif depth == 0:
            out.append(token)
        i += 1
    text = "".join(out)
    if "operator" not in text and text.split():
        text = text.split()[-1]
    return text


def short_name(name, language):
    """main::cart::Cart::total -> Cart::total, main.(*Cart).Total -> Cart.Total."""
    if language == "go":
        parts = name.replace("(*", "").replace(")", "").split(".")
        return ".".join(parts[1:]) if len(parts) > 1 else name
    parts = [p for p in bare_name(name).split("::") if p]
    if "lambda" in parts:
        where = parts.index("lambda")
        return f"{parts[where - 1]} lambda" if where else "lambda"
    if not parts:
        return name
    if parts[-1].startswith("{closure"):
        return f"{parts[-2]} closure" if len(parts) > 1 else "closure"
    if len(parts) > 1 and (parts[-2][:1].isupper() or parts[-2].startswith("{impl")):
        return "::".join(parts[-2:])
    return parts[-1]


def short_type(t):
    name = str(t.strip_typedefs().unqualified())
    if t.name:
        name = t.name
    name = re.sub(r"^(const |volatile |struct |class |union |enum )+", "", name)
    if name.startswith("("):
        return "tuple"
    if name.startswith(("[", "&[")):
        return "array"
    name = re.sub(r"<.*>", "", name).rstrip(" *&")
    return name.split("::")[-1].split(".")[-1] or "value"


# ---- values -------------------------------------------------------------------

class Snapper:
    def __init__(self, language):
        self.language = language
        self.budget = BUDGET

    def empty(self):
        return {"k": "none", "v": {"go": "nil", "rust": "null"}.get(self.language, "NULL")}

    def snap(self, value, name="", depth=0, path=frozenset()):
        try:
            return self._snap(value, name, depth, path)
        except gdb.MemoryError:
            return {"k": "more", "v": "unreadable memory"}
        except Exception:
            return {"k": "more", "v": "unreadable"}

    def text(self, raw):
        cut = raw[:MAX_STR]
        return {"k": "str", "v": json.dumps(cut, ensure_ascii=False) + ("…" if len(raw) > MAX_STR else "")}

    def c_string(self, address, limit=MAX_STR + 1):
        memory = gdb.selected_inferior()
        out = b""
        while len(out) < limit:
            try:
                chunk = bytes(memory.read_memory(address + len(out), 16))
            except gdb.MemoryError:
                try:
                    chunk = bytes(memory.read_memory(address + len(out), 1))
                except gdb.MemoryError:
                    if out:
                        break
                    raise
            end = chunk.find(b"\0")
            if end >= 0:
                return (out + chunk[:end]).decode("utf-8", "replace")
            out += chunk
        return out[:limit].decode("utf-8", "replace")

    def argument_list(self, argv):
        """C's `char **argv` ends with a null pointer."""
        items = []
        try:
            while len(items) < MAX_ITEMS and int(argv[len(items)]):
                items.append(self.text(self.c_string(int(argv[len(items)]))))
        except gdb.MemoryError:
            pass
        return {"k": "list", "n": len(items), "i": items}

    def _snap(self, value, name, depth, path):
        t = value.type.strip_typedefs()
        if t.code in (gdb.TYPE_CODE_REF, gdb.TYPE_CODE_RVALUE_REF):
            value = value.referenced_value()
            t = value.type.strip_typedefs()
        self.budget -= 1
        if self.budget < 0:
            return {"k": "more", "v": "…"}
        code = t.code
        if value.is_optimized_out:
            return {"k": "more", "v": "optimized away"}
        if code == gdb.TYPE_CODE_BOOL:
            return {"k": "bool", "v": "true" if bool(value) else "false"}
        if code == gdb.TYPE_CODE_CHAR or (code == gdb.TYPE_CODE_INT and t.sizeof == 1
                                          and value.type.name in ("char", "signed char")):
            number = int(value)
            char = chr(number) if 32 <= number < 0x110000 else None
            return {"k": "str", "v": f"'{char}'"} if char and char.isprintable() \
                else {"k": "num", "v": str(number)}
        if code == gdb.TYPE_CODE_INT:
            return {"k": "num", "v": str(int(value))}
        if code == gdb.TYPE_CODE_FLT:
            return {"k": "num", "v": "%g" % float(value)}
        if code == gdb.TYPE_CODE_ENUM:
            return {"k": "enum", "v": str(value).split("::")[-1]}
        if code == gdb.TYPE_CODE_FUNC:
            return {"k": "func", "v": "function"}

        if code == gdb.TYPE_CODE_PTR and int(value) == 0:
            return self.empty()
        printer = gdb.default_visualizer(value)
        if printer is not None:
            return self._printed(printer, value, t, name, depth, path)

        if code == gdb.TYPE_CODE_PTR:
            return self._pointer(value, t, name, depth, path)
        if code == gdb.TYPE_CODE_ARRAY:
            low, high = t.range()
            count = max(0, high - low + 1)
            element = t.target().strip_typedefs()
            if element.sizeof == 1 and t.target().name == "char":
                raw = bytes(gdb.selected_inferior().read_memory(value.address, min(count, MAX_STR + 1)))
                return self.text(raw.split(b"\0")[0].decode("utf-8", "replace"))
            if depth >= MAX_DEPTH and name not in LINKS:
                return {"k": "more", "v": f"array of {count}"}
            inner = name if name in LINKS else ""
            return {"k": "list", "n": count,
                    "i": [self.snap(value[low + i], inner, depth + 1, path)
                          for i in range(min(count, MAX_ITEMS))]}
        if code in (gdb.TYPE_CODE_STRUCT, gdb.TYPE_CODE_UNION):
            if self.language == "rust":
                variant = self._rust_variant(value, t)
                if variant is not None:
                    return variant
            limit = MAX_CHAIN_DEPTH if name in LINKS else MAX_DEPTH
            if depth >= limit:
                return {"k": "more", "v": short_type(value.type)}
            return {"k": "obj", "cls": short_type(value.type),
                    "a": [[key.lstrip("_") if key[2:].isdigit() else key,
                           self.snap(item, key, depth + 1, path)]
                          for key, item in self._fields(value, t)][:MAX_ITEMS]}
        return {"k": "value", "v": str(value)[:MAX_STR]}

    def _fields(self, value, t):
        for field in t.fields():
            if field.is_base_class:
                base = value.cast(field.type)
                yield from self._fields(base, field.type.strip_typedefs())
            elif field.artificial or not hasattr(field, "bitpos") or field.name is None \
                    or field.name.startswith("_vptr"):
                continue
            else:
                yield field.name, value[field]

    def _rust_variant(self, value, t):
        """Rust enums such as Some(3): let GDB's own printing name the variant."""
        fields = t.fields()
        if fields and not any(f.artificial for f in fields):
            return None
        shown = str(value)
        shown = re.sub(r"\b(?:\w+::)+(?=\w)", "", re.sub(r"<[^<>]*(?:<[^<>]*>[^<>]*)*>", "", shown))
        if shown == "None":
            return {"k": "none", "v": "None"}
        return {"k": "value", "v": shown[:MAX_STR]}

    def _pointer(self, value, t, name, depth, path):
        address = int(value)
        if address == 0:
            return self.empty()
        target = t.target().strip_typedefs()
        if target.code == gdb.TYPE_CODE_FUNC:
            return {"k": "func", "v": "function"}
        if self.language == "rust":             # references; raw pointers are rare
            return self.snap(value.dereference(), name, depth, path | {address})
        if t.target().unqualified().name == "char":
            return self.text(self.c_string(address))
        if target.code == gdb.TYPE_CODE_VOID:
            return {"k": "value", "v": hex(address)}
        if address in path:
            return {"k": "cycle", "v": "↺ points back"}
        if target.code in (gdb.TYPE_CODE_STRUCT, gdb.TYPE_CODE_UNION):
            return self.snap(value.dereference(), name, depth, path | {address})
        inner = self.snap(value.dereference(), name, depth + 1, path | {address})
        return {"k": "value", "v": f"→ {inner.get('v', '…')}"}

    def _printed(self, printer, value, t, name, depth, path):
        """A value GDB has a pretty-printer for: standard containers and strings."""
        hint = printer.display_hint() if hasattr(printer, "display_hint") else None
        if hint == "string":
            raw = printer.to_string()
            if hasattr(raw, "value") and hasattr(raw, "length"):    # gdb.LazyString
                if int(raw.address) == 0:
                    return self.text("")
                length = raw.length
                if length < 0:
                    return self.text(self.c_string(int(raw.address)))
                raw = bytes(gdb.selected_inferior().read_memory(
                    raw.address, min(length, MAX_STR + 1))).decode("utf-8", "replace")
            elif isinstance(raw, gdb.Value):
                raw = raw.string()
            return self.text(str(raw))
        if not hasattr(printer, "children"):
            shown = printer.to_string()
            if isinstance(shown, gdb.Value):
                return self.snap(shown, name, depth + 1, path)
            return {"k": "value", "v": str(shown)[:MAX_STR]}
        limit = MAX_CHAIN_DEPTH if name in LINKS else MAX_DEPTH
        kind = short_type(value.type)
        if depth >= limit:
            return {"k": "more", "v": kind}

        def item(child, child_name, extra=1):
            if isinstance(child, gdb.Value):
                return self.snap(child, child_name, depth + extra, path)
            if isinstance(child, str):
                return self.text(child)
            return {"k": "value", "v": str(child)}

        if hint == "map":
            entries, pending, total = [], None, 0
            for index, (_, child) in enumerate(printer.children()):
                if index >= MAX_ITEMS * 2:
                    break
                if index % 2 == 0:
                    pending = item(child, "").get("v", "?")
                else:
                    entries.append([pending, item(child, str(pending).strip('"'))])
                    total += 1
            return {"k": "dict", "cls": kind, "n": total, "e": entries}
        children = []
        for index, pair in enumerate(printer.children()):
            if index >= MAX_ITEMS:
                break
            children.append(pair)
        if hint == "array":
            inner = name if name in LINKS else ""
            count = len(children)
            if count >= MAX_ITEMS:          # ask the container for its real length
                found = re.search(r"(?:length|size) (\d+)|\((?:size=)?(\d+)\)", str(printer.to_string() or ""))
                count = int(found.group(1) or found.group(2)) if found else count
            return {"k": "list", "n": count, "i": [item(c, inner) for _, c in children]}
        if not children:
            return {"k": "value", "v": str(printer.to_string())[:MAX_STR]}
        if len(children) == 1 and children[0][0] == "get()":
            return self.snap(children[0][1], name, depth, path)
        return {"k": "obj", "cls": kind,
                "a": [[str(key).strip("[]"), item(child, str(key))] for key, child in children]}


SCALARS = (gdb.TYPE_CODE_INT, gdb.TYPE_CODE_BOOL, gdb.TYPE_CODE_FLT, gdb.TYPE_CODE_CHAR,
           gdb.TYPE_CODE_PTR, gdb.TYPE_CODE_REF, gdb.TYPE_CODE_ENUM)


def returned(language, value, name):
    if value is None:
        return None
    t = value.type.strip_typedefs()
    if language == "rust" and t.code not in SCALARS and t.sizeof <= 16:
        kind = short_type(value.type)
        return {"k": "more", "v": f"{'an' if kind[0] in 'AEIOU' else 'a'} {kind} value"}
    return Snapper(language).snap(value, name)


GO_REGISTERS = ("rax", "rbx", "rcx", "rdi", "rsi", "r8", "r9", "r10", "r11")
NOT_SHOWN = {"k": "more", "v": "a value (not shown)"}


def go_results(block):
    """The function's results, in order: (name, type)."""
    header = text_of(block.function.symtab.fullname(), header_of(block))
    listed = re.search(r"\)\s*\(([^()]*)\)\s*\{?\s*$", header)
    named = [part.split()[0] for part in listed.group(1).split(",") if part.split()] if listed else []
    found = []
    for symbol in block:
        name = symbol.name.lstrip("&")
        unnamed = re.fullmatch(r"~r(\d+)", name)
        if unnamed:
            found.append((int(unnamed.group(1)), name, symbol.type))
        elif name in named and (symbol.is_argument or symbol.name.startswith("&")):
            kind = symbol.type.target() if symbol.name.startswith("&") else symbol.type
            found.append((named.index(name), name, kind))
    return [(name, kind) for _, name, kind in sorted(found, key=lambda r: r[0])]


def go_returned(results):
    """Read results from registers, following Go's calling convention (x86-64)."""
    frame = gdb.newest_frame()
    if not results:
        return None
    if "x86-64" not in frame.architecture().name():
        return NOT_SHOWN
    registers, floats, values = list(GO_REGISTERS), 0, []
    snapper = Snapper("go")

    def take():
        return int(frame.read_register(registers.pop(0))) & 0xFFFFFFFFFFFFFFFF

    try:
        for name, kind in results:
            t = kind.strip_typedefs()
            fields = [f.name for f in t.fields()] if t.code == gdb.TYPE_CODE_STRUCT else []
            if t.code == gdb.TYPE_CODE_FLT:
                raw = frame.read_register(f"xmm{floats}")
                floats += 1
                values.append(snapper.snap(raw["v2_double" if t.sizeof == 8 else "v4_float"][0]))
            elif t.code in (gdb.TYPE_CODE_INT, gdb.TYPE_CODE_BOOL, gdb.TYPE_CODE_PTR):
                number = take()
                if t.code == gdb.TYPE_CODE_PTR and not number:
                    values.append(snapper.empty())
                else:
                    value = gdb.Value(number.to_bytes(8, "little")[:t.sizeof], kind)
                    values.append(snapper.snap(value, name))
            elif str(t).endswith("string") or fields == ["str", "len"]:
                address, length = take(), take()
                raw = bytes(gdb.selected_inferior().read_memory(address, min(length, MAX_STR + 1))) \
                    if length else b""
                values.append(snapper.text(raw.decode("utf-8", "replace")))
            elif kind.name in ("error", "runtime.iface", "runtime.eface") or "data" in fields:
                first, _ = take(), take()
                values.append({"k": "error", "v": "an error"} if first else snapper.empty())
            elif fields == ["array", "len", "cap"]:
                _, length, _ = take(), take(), take()
                values.append({"k": "more", "v": f"slice of {length}"})
            else:
                return NOT_SHOWN
    except (gdb.error, gdb.MemoryError, ValueError, IndexError):
        return NOT_SHOWN
    return values[0] if len(values) == 1 else {"k": "tuple", "n": len(values), "i": values}


# ---- frames and variables -----------------------------------------------------

def language_of(path):
    return "rust" if path.endswith(".rs") else "go" if path.endswith(".go") else "c"


GENERATED = re.compile(r"^\s*(template\s*<.*>\s*)?(typedef\s+)?(struct|class|union)\b[^(]*$|^\s*#\[derive")


def generated(path, line):
    """True when nobody wrote this function: it is filed under the type's own line."""
    return GENERATED.match(text_of(path, line)) is not None


WRAPPER = re.compile(r"\.(gowrap|deferwrap)\d+\b")


def function_block(frame):
    block = frame.block()
    while block is not None and block.function is None:
        block = block.superblock
    return block


_headers = {}


def header_of(block):
    """The line a function starts on. Lambdas may not record one."""
    if block.start not in _headers:
        rows = [row.line for row in block.function.symtab.linetable()
                if block.start <= row.pc < block.end]
        _headers[block.start] = block.function.line or min(rows, default=1)
    return _headers[block.start]


def full_name(block):
    name = block.function.name
    if name.startswith("operator()"):       # a lambda: the symbol table says whose
        found = re.match(r"(.+?) in section", quiet(f"info symbol {block.start}"))
        return found.group(1) if found else name
    return name


def symbols(frame):
    """Variables of this frame, the innermost declaration of each name first."""
    found = {}
    block = frame.block()
    while block is not None:
        for symbol in block:
            if symbol.is_argument or symbol.is_variable:
                found.setdefault(symbol.name, symbol)
        if block.function is not None:
            break
        block = block.superblock
    return found


def global_symbols(frame):
    try:
        static = frame.block().static_block
        both = [static, static.global_block]
    except (RuntimeError, AttributeError):
        return []
    return [s for block in both for s in block
            if s.is_variable and s.symtab is not None and is_mine(s.symtab.fullname())
            and not s.name.startswith(("runtime.", "__", "_ZZ", "main..")) and "::__" not in s.name]


def used_globals(frame, path):
    """The project's globals whose names appear in this function's source."""
    block = function_block(frame)
    header = header_of(block)
    end = max([row.line for row in frame.find_sal().symtab.linetable()
               if block.start <= row.pc < block.end] or [header])
    body = "\n".join(text_of(path, n) for n in range(header, end + 1))
    return [s for s in global_symbols(frame)
            if re.search(rf"\b{re.escape(re.split(r'::|[.]', s.name)[-1])}\b", body)][:8]


def variables(record, frame, line, arguments_only=False):
    snapper = Snapper(record.language)
    out = {}
    for name, symbol in symbols(frame).items():
        if arguments_only and (not symbol.is_argument
                               or name.lstrip("&") in [n for n, _ in record.results]):
            continue
        if name.startswith(("~", "__", ".")) or name in ("iter", "&iter"):
            continue
        # A local exists once execution has passed the line that declares it.
        if not symbol.is_argument and name not in record.shown \
                and not (symbol.line < line and symbol.line <= record.reached):
            continue
        try:
            value = symbol.value(frame)
            if record.language == "go" and name.startswith("&"):    # moved to the heap
                name, value = name[1:], value.dereference()
        except (gdb.error, gdb.MemoryError):
            continue
        record.shown.add(symbol.name)
        if name == "argv" and symbol.is_argument and value.type.strip_typedefs().code == gdb.TYPE_CODE_PTR:
            out[name] = snapper.argument_list(value)
        else:
            out[name] = snapper.snap(value, name)
    for symbol in record.globals:
        try:
            label = "global " + re.split(r"::|[.]", symbol.name)[-1]
            out[label] = snapper.snap(symbol.value(frame), symbol.name)
        except (gdb.error, gdb.MemoryError):
            pass
    return out


def project_frames():
    """The project's frames on this thread's stack, outermost first."""
    frames = []
    frame = gdb.newest_frame()
    for _ in range(MAX_STACK * 4):
        if frame is None:
            break
        symtab = frame.find_sal().symtab
        if symtab is not None and frame.function() is not None and is_mine(symtab.fullname()) \
                and not generated(symtab.fullname(), frame.function().line) \
                and not WRAPPER.search(frame.function().name):
            frames.append(frame)
        try:
            frame = frame.older()
        except gdb.error:
            break
    frames.reverse()
    return frames


def stack_address(frame):
    found = re.search(r"stack=(0x[0-9a-f]+)", str(frame))
    return found.group(1) if found else str(frame.level())


def identity(frame):
    start = function_block(frame).start
    where = None if frame.find_sal().symtab.filename.endswith(".go") else stack_address(frame)
    return (start, where)


class Record:
    def __init__(self, ident, frame):
        sal = frame.find_sal()
        self.id = ident
        self.path = sal.symtab.fullname()
        self.language = language_of(self.path)
        block = function_block(frame)
        self.function = full_name(block)
        self.header = header_of(block)
        self.results = go_results(block) if self.language == "go" else []
        self.start = block.start
        # Go moves its stacks when they grow, so addresses cannot identify frames.
        self.where = None if self.language == "go" else stack_address(frame)
        self.shown = set()
        self.reached = 0            # the furthest line stepped on so far
        self.globals = used_globals(frame, self.path)
        self.final = None           # variables seen at the closing brace
        self.returned = False
        self.value = None
        self.finish = None
        self.back = None            # Go: the address it returns to

    def identity(self):
        return (self.start, self.where)

    def is_frame(self, frame):
        block = function_block(frame)
        return (block is not None and block.start == self.start
                and (self.where is None or self.where == stack_address(frame)))


class Recorder:
    def __init__(self):
        self.stacks = {}            # thread or goroutine -> [Record]
        self.ids = 0
        self.steps = 0
        self.lines_done = set()     # start addresses of functions that have line breakpoints
        self.ours = set()           # numbers of the breakpoints that mean "a line"
        self.errors = {}            # thread -> exception being raised
        self.catchers = set()
        self.entries = set()        # breakpoints that mean "a function was called"
        self.dead = set()           # frames a panic is unwinding
        self.stray = set()          # stops that do not stand for a line
        self.returns = set()        # Go: addresses where calls come back
        self.signal = None
        self.exit_code = None
        self.hit = []
        self.full = False
        self.go = False

    # ---- setting up ---------------------------------------------------------

    def find_functions(self):
        """(path, line) of every function the project defines."""
        found, path = [], None
        for row in quiet("info functions -n").split("\n"):
            if row.startswith("File ") and row.endswith(":"):
                path = row[5:-1]
                path = path if is_mine(path) else None
            elif path:
                match = re.match(r"(\d+):\s", row)
                if match and not generated(path, int(match.group(1))) and not WRAPPER.search(row):
                    found.append((path, int(match.group(1))))
        return sorted(set(found))

    def prepare(self):
        functions = self.find_functions()
        for path, line in functions:
            try:
                point = breakpoint(source=path, line=line)
                self.ours.add(point.number)
                self.entries.add(point.number)
            except (gdb.error, RuntimeError):
                pass
        if not functions:
            return False
        self.go = any(path.endswith(".go") for path, _ in functions)
        endings = {os.path.splitext(path)[1] for path, _ in functions}
        traps = []
        if endings & {".cpp", ".cc", ".cxx", ".hpp", ".hh"}:
            traps.append(("catch throw", "an exception"))
        if ".rs" in endings:
            traps.append(("break __rustc::rust_panic", "a panic"))
            traps.append(("break rust_panic", "a panic"))        # older Rust
        if self.go:
            traps.append(("break runtime.gopanic", "a panic"))
        for command, what in traps:
            before = {b.number for b in gdb.breakpoints()}
            try:
                reply = quiet(command)
            except gdb.error:
                continue
            numbers = {b.number for b in gdb.breakpoints()} - before
            numbers |= {int(n) for n in re.findall(r"(?:Catchpoint|Breakpoint) (\d+)", reply)}
            for b in gdb.breakpoints():
                if b.number in numbers:
                    b.silent = True
            self.catchers |= {(n, what) for n in numbers}
        return True

    def add_lines(self, record, frame):
        if record.start in self.lines_done:
            return
        self.lines_done.add(record.start)
        block = function_block(frame)
        symtab = frame.find_sal().symtab
        header = record.header
        entry = frame.pc()
        first, last = {}, {}
        rows = [(row.line, row.pc) for row in symtab.linetable()]
        here = frame.find_sal().line
        after = min(((pc, line) for line, pc in rows if entry < pc < block.end), default=(0, here))[1]
        if record.language == "rust" and header < after < here:
            self.stray.add(entry)
            rows = [(line, pc) for line, pc in rows if pc != entry]
        for line, pc in rows:
            if block.start <= pc < block.end and line > header:
                first[line] = min(pc, first.get(line, pc))
                last[line] = max(pc, last.get(line, pc))
        self.add_nested(block, rows, header, max(first, default=header))
        wanted = set(first.values())
        # A loop's line is reached again at its condition, which comes last.
        wanted |= {pc for line, pc in last.items() if LOOP.match(text_of(record.path, line))}
        for pc in sorted(wanted):
            if pc != entry or entry in self.stray:
                point = breakpoint(f"*{pc:#x}")
                self.ours.add(point.number)

    def add_nested(self, outer, rows, header, end):
        """Break on the lambdas written inside this function."""
        nested = {}
        for line, pc in rows:
            if outer.start <= pc < outer.end or not header <= line <= end:
                continue
            block = gdb.block_for_pc(pc)
            while block is not None and block.function is None:
                block = block.superblock
            if block is None or block.start == outer.start or block.start in nested:
                continue
            path = block.function.symtab.fullname()
            starts = header_of(block)
            if header <= starts <= end and is_mine(path) and not generated(path, starts):
                pcs = sorted(p for _, p in rows if block.start <= p < block.end)
                nested[block.start] = pcs[1] if len(pcs) > 1 else pcs[0]
        for pc in nested.values():
            self.ours.add(breakpoint(f"*{pc:#x}").number)

    # ---- one stop -----------------------------------------------------------

    def thread_key(self):
        if self.go:
            try:
                frame = gdb.newest_frame()
                register = "r14" if "x86-64" in frame.architecture().name() else "x28"
                g = frame.read_register(register).cast(gdb.lookup_type("runtime.g").pointer())
                return ("g", int(g["goid"]))
            except (gdb.error, ValueError):
                pass
        return ("t", gdb.selected_thread().global_num)

    def leave(self, stack, record):
        stack.remove(record)
        value = record.value
        event = {"e": "return", "id": record.id}
        if record.final is not None:
            event["vars"] = record.final
        if value is not None:
            event["value"] = value
        send(**event)

    def unwind(self, key, record, stack, returned=False):
        """A frame that vanished without returning was left by an error."""
        error = self.errors.get(key)
        if error and not returned:
            stack.remove(record)
            send(e="raise", id=record.id, exc=error)
        else:
            self.leave(stack, record)

    def watch_return(self, record, frame):
        if record.language == "go":
            # Go moves stacks around, which loses GDB's "finish" breakpoints.
            older = frame.older()
            if older is not None:
                record.back = older.pc()
                if record.back not in self.returns:
                    self.returns.add(record.back)
                    breakpoint(f"*{record.back:#x}")
            return
        try:
            record.finish = gdb.FinishBreakpoint(frame, internal=True)
            record.finish.silent = True
        except (ValueError, gdb.error):
            pass                        # the outermost frame cannot be finished

    def finished(self, key, points):
        """Note the values of functions that have just returned."""
        stack = self.stacks.get(key, [])
        if self.go:
            if not stack or stack[-1].back != gdb.newest_frame().pc():
                return False
            stack[-1].returned = True
            stack[-1].value = go_returned(stack[-1].results)
            return True
        found = False
        for record in stack:
            if record.finish is not None and record.finish in points:
                found = record.returned = True
                record.value = returned(record.language, record.finish.return_value,
                                        record.function)
        return found

    def sync(self, key):
        """Bring our idea of the stack in line with the real one."""
        stack = self.stacks.setdefault(key, [])
        frames = [f for f in project_frames() if identity(f) not in self.dead]
        same = 0
        while same < len(stack) and same < len(frames) and stack[same].is_frame(frames[same]):
            same += 1
        gone = stack[same:]
        for record in reversed(gone):
            self.unwind(key, record, stack, record.returned)
        # Go runs deferred functions while the panic is still under way.
        if not self.go or any(record.returned for record in gone):
            self.errors.pop(key, None)
        for frame in frames[same:]:
            if len(stack) >= MAX_STACK:
                return None, None
            self.ids += 1
            record = Record(self.ids, frame)
            header = record.header
            send(e="call", id=record.id, parent=stack[-1].id if stack else None,
                 file=record.path, fn=short_name(record.function, record.language), line=header,
                 **{"def": header},
                 vars=variables(record, frame, frame.find_sal().line, arguments_only=True))
            self.steps += 1
            stack.append(record)
            self.watch_return(record, frame)
            self.add_lines(record, frame)
        return (stack[-1], frames[-1]) if stack and frames else (None, None)

    def line(self, key):
        record, frame = self.sync(key)
        if record is None or frame != gdb.newest_frame():
            return
        line = frame.find_sal().line
        if line <= record.header or frame.pc() in self.stray:
            return
        current = variables(record, frame, line)
        if CLOSER.match(text_of(record.path, line)):
            record.final = current
            return
        record.final = None
        record.reached = max(record.reached, line)
        send(e="line", id=record.id, line=line, vars=current)
        self.steps += 1

    def handle(self):
        if self.signal:
            name = self.signal
            if name in CRASHES:
                key = self.thread_key()
                record, _ = self.sync(key)
                for record in reversed(self.stacks.get(key, [])):
                    send(e="raise", id=record.id, exc=f"crashed: {CRASHES[name]} ({name})")
                self.stacks[key] = []
            return
        points = self.hit
        key = self.thread_key()
        if self.finished(key, points):
            self.sync(key)
        for number, what in self.catchers:
            if any(p.is_valid() and p.number == number for p in points):
                self.sync(key)
                if what == "a panic" and self.go:
                    stack = self.stacks[key]
                    if stack:
                        send(e="error", id=stack[-1].id, exc=what)
                    self.errors[key] = what
                elif what == "a panic":
                    stack = self.stacks[key]
                    for record in reversed(stack):
                        self.dead.add(record.identity())
                        send(e="raise", id=record.id, exc=what)
                    stack.clear()
                else:
                    self.errors[key] = self.describe(what)
                return
        if any(p.is_valid() and p.number in self.entries for p in points) and self.dead:
            self.dead.discard(identity(gdb.newest_frame()))         # a new call
        if any(p.is_valid() and p.number in self.ours for p in points):
            self.line(key)

    def describe(self, what):
        """What was thrown. Read from memory: nothing in the program is run."""
        if what != "an exception":
            return what
        try:
            frame = gdb.newest_frame()
            arm = "aarch64" in frame.architecture().name()
            thrown = int(frame.read_register("x0" if arm else "rdi"))
            info = int(frame.read_register("x1" if arm else "rsi"))
            found = re.match(r"typeinfo for (.+?)(@\S+)? in section", quiet(f"info symbol {info}"))
            if not found:
                return what
            kind = found.group(1)
            text = gdb.lookup_type("char").pointer().pointer()
            if kind in STD_ERRORS:          # they keep their message after the vtable pointer
                address = int(gdb.Value(thrown + text.target().sizeof).cast(text).dereference())
            elif kind in ("char const*", "char*"):
                address = int(gdb.Value(thrown).cast(text).dereference())
            elif kind == "int":
                return f"int: {int(gdb.Value(thrown).cast(gdb.lookup_type('int').pointer()).dereference())}"
            else:
                return kind
            return f"{kind}: {Snapper('c').c_string(address)[:MAX_STR]}"
        except (gdb.error, gdb.MemoryError, ValueError):
            return what

    # ---- running ------------------------------------------------------------

    def on_stop(self, event):
        self.signal = event.stop_signal if isinstance(event, gdb.SignalEvent) else None
        self.hit = list(getattr(event, "breakpoints", []) or [])

    def on_exit(self, event):
        self.exit_code = getattr(event, "exit_code", None)

    def run(self):
        for setting in ("pagination off", "confirm off", "breakpoint pending on",
                        "print thread-events off", "print inferior-events off",
                        "filename-display absolute", "disable-randomization off",
                        "print frame-arguments none",
                        "debuginfod enabled off"):
            try:
                quiet("set " + setting)
            except gdb.error:
                pass
        quiet("handle all nostop noprint pass")
        for name in CRASHES:
            quiet(f"handle {name} stop print pass")
        gdb.events.stop.connect(self.on_stop)
        gdb.events.exited.connect(self.on_exit)
        if not self.prepare():
            warn("no functions of this project were found in the program. Build it with "
                 "debugging information (C/C++: -g -O0) from the project folder.")
        quiet(f"set args {gdb.parameter('args') or ''} 1>&3 2>&4 3>&- 4>&-")
        quiet("run")
        last_signal = None
        while gdb.selected_inferior().pid:
            last_signal = self.signal or last_signal
            if self.signal == "SIGINT":
                quiet("kill")
                break
            if not self.full:
                try:
                    self.handle()
                except Exception as error:       # keep the program going
                    warn(f"recording problem: {error!r}")
                if self.steps > MAX_STEPS:
                    self.full = True
                    for point in gdb.breakpoints():
                        point.delete()
            self.signal, self.hit = None, []
            quiet("continue")
        for key, stack in self.stacks.items():
            for record in reversed(list(stack)):
                self.unwind(key, record, stack)
        if self.exit_code is None:
            number = {"SIGINT": 2, "SIGILL": 4, "SIGABRT": 6, "SIGBUS": 7, "SIGFPE": 8,
                      "SIGSEGV": 11, "SIGTERM": 15, "SIGKILL": 9}
            return 128 + number.get(self.signal or last_signal, 9)
        return self.exit_code


def main():
    open(os.path.join(os.environ["PYFLOWLENS_EVENTS"], "started"), "w").close()
    try:
        code = Recorder().run()
    except gdb.error as error:
        warn(f"GDB could not run the program: {error}")
        code = 1
    OUT.close()
    gdb.execute(f"quit {code}")


main()
