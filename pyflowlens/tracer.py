"""Record what the project's code does, one step at a time.

Only files inside the project folder are recorded; libraries run untouched.
Each run (the script itself, or one web request) is a Trace: a flat list of
steps plus a table of function calls ("frames").
"""
import contextvars
import dis
import inspect
import os
import sys
import threading
import time
import tokenize
import traceback
import types

from .analyze import analyze
from .serialize import is_secret, snapshot

PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__)) + os.sep
SKIP_DIRS = {"site-packages", "dist-packages", "node_modules", "__pypackages__",
             ".venv", "venv", ".git", "__pycache__", ".tox"}
SKIP_NAMES = {"<genexpr>", "<listcomp>", "<dictcomp>", "<setcomp>", "<lambda>"}
YIELD_OPS = {dis.opmap[n] for n in ("YIELD_VALUE", "YIELD_FROM") if n in dis.opmap}
RETURN_OPS = {dis.opmap[n] for n in ("RETURN_VALUE", "RETURN_CONST") if n in dis.opmap}
RESUME_OP = dis.opmap.get("RESUME")
QUIET_ERRORS = (StopIteration, StopAsyncIteration, GeneratorExit)

current_trace = contextvars.ContextVar("pyflowlens_trace", default=None)


def _exit_kind(raw, at):
    """Did the function return, pause (yield/await), or blow up?"""
    op = raw[at] if 0 <= at < len(raw) else None
    if op in RETURN_OPS:
        return "return"
    if op in YIELD_OPS:
        return "yield"
    # Newer Pythons point just past the yield, at the instruction that resumes.
    if op == RESUME_OP and at >= 2 and raw[at - 2] in YIELD_OPS:
        return "yield"
    return "raise"


class Trace:
    def __init__(self, tracer, kind, label, **meta):
        self.tracer = tracer
        self.kind = kind
        self.label = label
        self.meta = meta
        self.id = None          # assigned when the first step arrives
        self.steps = []
        self.frames = []
        self.done = False
        self.truncated = False
        self.started = time.time()
        self.ms = None

    def summary(self):
        return {"id": self.id, "kind": self.kind, "label": self.label, "done": self.done,
                "truncated": self.truncated, "steps": len(self.steps), "ms": self.ms,
                "started": int(self.started * 1000),
                "files": sorted({f["file"] for f in self.frames}), **self.meta}

    def full(self):
        return {**self.summary(), "stepList": self.steps, "frames": self.frames}


class _Live:
    __slots__ = ("code", "trace", "frame", "seen", "pending", "stmt", "child",
                 "suspended", "error", "analysis")

    def __init__(self, code, trace, frame_record, analysis):
        self.code = code
        self.trace = trace
        self.frame = frame_record
        self.analysis = analysis
        self.seen = {}
        self.pending = None     # the step whose effects we have not seen yet
        self.stmt = None
        self.child = None       # record of a call made by the pending line
        self.suspended = False
        self.error = None


class Tracer:
    def __init__(self, root, max_steps=4000, max_traces=100):
        self.root = os.path.realpath(root)
        self.max_steps = max_steps
        self.max_traces = max_traces
        self.run_id = f"{os.getpid()}-{time.time_ns()}"
        self.lock = threading.RLock()
        self.traces = []
        self.files = {}         # relative path -> source and analysis
        self.file_list = None   # every .py file in the project, for the viewer
        self.main = Trace(self, "script", "Program run")
        self._live = {}
        self._rel = {}
        self._types = {}
        self._globals = {}
        self._next_id = 1
        self._complained = False

    # ---- which files and types belong to the project -----------------------

    def relpath(self, filename):
        try:
            return self._rel[filename]
        except KeyError:
            pass
        rel = None
        if filename and not filename.startswith("<"):
            full = os.path.realpath(filename)
            folded = os.path.normcase(full)
            if folded.startswith(os.path.normcase(self.root + os.sep)) \
                    and not folded.startswith(os.path.normcase(PACKAGE_DIR)):
                candidate = os.path.relpath(full, self.root)
                if not SKIP_DIRS.intersection(candidate.split(os.sep)[:-1]):
                    rel = candidate.replace(os.sep, "/")
        self._rel[filename] = rel
        return rel

    def is_project_type(self, t):
        try:
            return self._types[t]
        except KeyError:
            module = sys.modules.get(getattr(t, "__module__", None) or "")
            answer = self.relpath(getattr(module, "__file__", None)) is not None
            self._types[t] = answer
            return answer

    def file_info(self, rel):
        info = self.files.get(rel)
        if info is None:
            try:
                with tokenize.open(os.path.join(self.root, rel)) as fh:
                    source = fh.read()
            except (OSError, SyntaxError, UnicodeError):
                source = ""
            if rel.endswith(".py"):
                info = {"source": source, **analyze(source)}
            else:
                from .languages import outline     # imported late: it imports this module
                info = {"source": source, **outline.analyze(source, rel.rsplit(".", 1)[-1])}
            self.files[rel] = info
        return info

    # ---- lifecycle ----------------------------------------------------------

    def install(self):
        threading.settrace(self._on_call)
        sys.settrace(self._on_call)

    def uninstall(self):
        sys.settrace(None)
        threading.settrace(None)

    def finish(self, trace):
        with self.lock:
            trace.done = True
            trace.ms = round((time.time() - trace.started) * 1000, 1)

    def _register(self, trace):
        trace.id = self._next_id
        self._next_id += 1
        self.traces.append(trace)
        if trace.kind == "request":
            self.main.label = "Startup"       # what ran before the first request
        if len(self.traces) > self.max_traces:
            for old in self.traces:
                if old is not self.main:
                    self.traces.remove(old)
                    break

    def _add(self, trace, step):
        if len(trace.steps) >= self.max_steps:
            trace.truncated = True
            return None
        step["n"] = len(trace.steps)
        trace.steps.append(step)
        return step

    # ---- reading variables ---------------------------------------------------

    def _global_names(self, code):
        names = self._globals.get(code)
        if names is None:
            names = tuple(sorted({
                i.argval for i in dis.get_instructions(code)
                if i.opname in ("LOAD_GLOBAL", "STORE_GLOBAL")}))
            self._globals[code] = names
        return names

    def _variables(self, frame):
        out = {}
        module_level = frame.f_code.co_name == "<module>"
        for name, value in list(frame.f_locals.items()):
            if name.startswith("__") or name.startswith("."):
                continue
            if module_level and (issubclass(type(value), (types.ModuleType, types.FunctionType, type))):
                continue
            out[name] = snapshot(value, name, self.is_project_type)
        if not module_level:
            for name in self._global_names(frame.f_code):
                if name.startswith("__") or name in out or name not in frame.f_globals:
                    continue
                value = frame.f_globals[name]
                snap = snapshot(value, name, self.is_project_type)
                if snap["k"] not in ("func", "opaque"):
                    out["global " + name] = snap
        return out

    def _flush(self, live, frame):
        """Attach whatever changed since we last looked to the right step."""
        if live.pending is None:
            return
        now = self._variables(frame)
        changed = {k: v for k, v in now.items() if live.seen.get(k) != v}
        removed = [k for k in live.seen if k not in now]
        live.seen = now
        target = live.pending
        if live.child is not None:
            # The line called another function: show the effect on the way back.
            back = {"f": live.frame["id"], "ev": "back", "line": target["line"],
                    "from": live.child["id"]}
            target = self._add(live.trace, back)
            live.child = None
        if target is not None:
            if changed:
                target.setdefault("set", {}).update(changed)
            if removed:
                target["del"] = removed

    # ---- trace hooks -----------------------------------------------------------

    def _on_call(self, frame, event, arg):
        if event != "call":
            return None
        code = frame.f_code
        rel = self.relpath(code.co_filename)
        if rel is None or code.co_name in SKIP_NAMES:
            return None
        if not code.co_flags & inspect.CO_OPTIMIZED and code.co_name != "<module>":
            return None         # class bodies are noise
        try:
            with self.lock:
                return self._enter(frame, code, rel)
        except Exception:
            self._report()
            return None

    def _enter(self, frame, code, rel):
        live = self._live.get(id(frame))
        if live is not None and live.suspended and live.code is code:
            live.suspended = False
            step = self._add(live.trace, {"f": live.frame["id"], "ev": "resume",
                                          "line": frame.f_lineno})
            live.pending = live.pending or step
            return self._on_event

        trace = current_trace.get() or self.main
        if trace.truncated:
            return None
        parent = None
        back = frame.f_back
        while back is not None:
            candidate = self._live.get(id(back))
            if candidate is not None and candidate.code is back.f_code and candidate.trace is trace:
                parent = candidate
                break
            back = back.f_back

        if trace.id is None:
            self._register(trace)
        name = code.co_qualname
        record = {
            "id": len(trace.frames),
            "name": rel.rsplit("/", 1)[-1] + " (file)" if name == "<module>" else name,
            "file": rel,
            "key": "module" if name == "<module>" else str(code.co_firstlineno),
            "line": code.co_firstlineno,
            "parent": parent.frame["id"] if parent else None,
            "depth": parent.frame["depth"] + 1 if parent else 0,
            "at": parent.pending["line"] if parent and parent.pending else None,
            "async": bool(code.co_flags & inspect.CO_COROUTINE),
        }
        live = _Live(code, trace, record, self.file_info(rel))
        live.seen = self._variables(frame)
        step = self._add(trace, {"f": record["id"], "ev": "call",
                                 "line": max(1, code.co_firstlineno), "set": dict(live.seen)})
        if step is None:
            return None
        trace.frames.append(record)
        if parent is not None:
            parent.child = record
        self._live[id(frame)] = live
        return self._on_event

    def _on_event(self, frame, event, arg):
        try:
            with self.lock:
                live = self._live.get(id(frame))
                if live is None or live.code is not frame.f_code:
                    return None
                if event == "line":
                    self._line(live, frame)
                elif event == "exception":
                    self._error(live, arg)
                elif event == "return":
                    self._exit(live, frame, arg)
        except Exception:
            self._report()
        return self._on_event

    def _line(self, live, frame):
        if live.trace.truncated:
            frame.f_trace_lines = False     # stop paying for steps we will not keep
            return
        line = frame.f_lineno
        stmt = live.analysis["stmt"].get(line, line)
        if stmt == live.stmt and live.child is None:
            return              # another line of the same statement
        self._flush(live, frame)
        live.stmt = stmt
        live.pending = self._add(live.trace, {"f": live.frame["id"], "ev": "line", "line": stmt})

    def _error(self, live, arg):
        etype, value, _ = arg
        if issubclass(etype, QUIET_ERRORS):
            return
        text = snapshot(value)["v"] if value is not None else etype.__name__
        live.error = text
        if live.pending is not None:
            live.pending["exc"] = text

    def _exit(self, live, frame, arg):
        raw = frame.f_code.co_code
        kind = _exit_kind(raw, frame.f_lasti)
        self._flush(live, frame)
        fid = live.frame["id"]
        line = live.stmt or frame.f_lineno
        if kind == "yield":
            step = {"f": fid, "ev": "suspend", "line": line,
                    "why": "await" if live.frame["async"] else "yield"}
            if not live.frame["async"]:
                step["value"] = snapshot(arg, "", self.is_project_type)
            self._add(live.trace, step)
            live.suspended = True
            live.pending = None
            live.stmt = None
            return
        if kind == "return":
            name = live.code.co_name
            value = {"k": "hidden", "v": "hidden"} if is_secret(name) and arg is not None \
                else snapshot(arg, "", self.is_project_type)
            self._add(live.trace, {"f": fid, "ev": "return", "line": line, "value": value})
            live.frame["ret"] = value
        else:
            self._add(live.trace, {"f": fid, "ev": "raise", "line": line,
                                   "exc": live.error or "an error"})
            live.frame["exc"] = live.error or "an error"
        del self._live[id(frame)]

    def _report(self):
        if not self._complained:
            self._complained = True
            sys.stderr.write("pyflowlens: recording problem (your program keeps running):\n"
                             + traceback.format_exc())
