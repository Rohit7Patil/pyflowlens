"""Turn what recorders for other languages report into traces.

A recorder only says what it sees: a function was entered, a line is about to
run, these variables are visible. Working out what changed, building the call
tree and hiding secrets happens here, the same way for every language.

One event is one dict:

    {"e": "call", "id": 7, "parent": 3, "tr": None, "file": "/abs/path",
     "fn": "add", "def": 4, "line": 4, "vars": {...}, "module": False}
    {"e": "line",    "id": 7, "line": 5, "vars": {...}}
    {"e": "return",  "id": 7, "value": {...}, "vars": {...}}
    {"e": "raise",   "id": 7, "exc": "Error: ...", "vars": {...}}
    {"e": "error",   "id": 7, "exc": "a panic"}     # raised, but maybe handled
    {"e": "suspend", "id": 7, "line": 6, "vars": {...}}
    {"e": "resume",  "id": 7, "line": 6}
    {"e": "request", "tr": "r1", "method": "GET", "path": "/", "query": "", "origin": ""}
    {"e": "done",    "tr": "r1", "status": 200}

The browser recorder also reports what the person did, and requests it sent:

    {"e": "action",  "tr": "a1", "label": "Click button \u201cAdd\u201d", "at": 0}
    {"e": "fetch",   "id": 7, "key": "k1", "method": "GET", "path": "/api", "query": "", "at": 0}
    {"e": "fetched", "key": "k1", "status": 200}

Values use the shapes of serialize.py, for example {"k": "num", "v": "3"}.
"""
import json
import os
import sys
import threading
import traceback

from ..serialize import LINKS, is_secret, looks_secret
from ..tracer import Trace
from ..web import _label
from . import outline

HIDDEN = {"k": "hidden", "v": "hidden"}


def redact(snap, name="", depth=0):
    """Hide secrets by name and by shape, all the way down a value."""
    if not isinstance(snap, dict) or "k" not in snap or depth > 16:
        return {"k": "opaque", "v": "value"}
    if snap["k"] in ("none", "bool"):
        return snap
    if is_secret(name):
        return HIDDEN
    if "i" in snap:
        inner = name if name in LINKS else ""
        return {**snap, "i": [redact(x, inner, depth + 1) for x in snap["i"]]}
    if "e" in snap:
        entries = []
        for key, value in snap["e"]:
            key = str(key)
            shown = "hidden" if looks_secret(key) else key
            entries.append([shown, redact(value, key.strip("'\":"), depth + 1)])
        return {**snap, "e": entries}
    if "a" in snap:
        return {**snap, "a": [[k, redact(v, str(k), depth + 1)] for k, v in snap["a"]]}
    if looks_secret(str(snap.get("v", ""))):
        return HIDDEN
    return snap


class _Live:
    def __init__(self, trace, frame, seen):
        self.trace = trace
        self.frame = frame
        self.seen = seen
        self.pending = None     # the step whose effects we have not seen yet
        self.child = None       # record of a call made by that step
        self.line = frame["line"]


class Assembler:
    KINDS = ("call", "line", "return", "raise", "error", "suspend", "resume", "request", "done",
             "action", "fetch", "fetched")

    def __init__(self, tracer):
        self.tracer = tracer
        self.live = {}          # (source, call id) -> _Live
        self.traces = {}        # (source, request id) -> Trace
        self.sent = {}          # (source, key) -> (trace, step) of a request awaiting its answer
        self._complained = False

    def feed(self, source, event):
        try:
            if event.get("e") in self.KINDS:
                with self.tracer.lock:
                    getattr(self, "_" + event["e"])(source, event)
        except Exception:
            self.report()

    def report(self):
        if not self._complained:
            self._complained = True
            sys.stderr.write("pyflowlens: recording problem (your program keeps running):\n"
                             + traceback.format_exc())

    def finish_all(self):
        with self.tracer.lock:
            for trace in self.traces.values():
                if not trace.done:
                    self.tracer.finish(trace)

    # ---- helpers ------------------------------------------------------------

    def _find(self, source, event):
        return self.live.get((source, event.get("id")))

    @staticmethod
    def _vars(event):
        if "vars" not in event:
            return None
        # PHP names keep their "$", which the rules for secret names do not expect.
        return {name: redact(value, name.replace("global ", "").lstrip("$"))
                for name, value in event["vars"].items()}

    def _flush(self, live, now):
        if live.pending is None:
            live.child = None      # it ran before this frame had taken a step
            return
        if now is None:
            return
        changed = {k: v for k, v in now.items() if live.seen.get(k) != v}
        removed = [k for k in live.seen if k not in now]
        live.seen = now
        target = live.pending
        if live.child is not None:
            back = {"f": live.frame["id"], "ev": "back", "line": target["line"],
                    "from": live.child["id"]}
            target = self.tracer._add(live.trace, back)
            live.child = None
        if target is not None:
            if changed:
                target.setdefault("set", {}).update(changed)
            if removed:
                target["del"] = removed

    # ---- one method per event -------------------------------------------------

    def _request(self, source, event):
        self.traces[(source, event["tr"])] = Trace(
            self.tracer, "request",
            _label(event.get("method", "GET"), event.get("path", "/"), event.get("query", "")),
            origin=event.get("origin", ""), status=None)

    def _done(self, source, event):
        trace = self.traces.get((source, event.get("tr")))
        if trace is not None:
            trace.meta["status"] = event.get("status")
            self.tracer.finish(trace)

    def _action(self, source, event):
        label = str(event.get("label") or "Something in the browser")[:120]
        if looks_secret(label):
            label = "Something in the browser"
        trace = self.traces[(source, event["tr"])] = Trace(self.tracer, "browser", label, fetches=[])
        if isinstance(event.get("at"), (int, float)):
            trace.started = event["at"] / 1000      # when it happened, not when we heard

    def _fetch(self, source, event):
        live = self._find(source, event)
        if live is None:
            return
        method = str(event.get("method") or "GET")[:10]
        path = str(event.get("path") or "/")[:300]
        shown = _label(method, path, str(event.get("query") or ""))[len(method) + 1:]
        if looks_secret(shown):
            path = shown = "(hidden address)"
        step = self.tracer._add(live.trace, {"f": live.frame["id"], "ev": "fetch", "line": live.line,
                                             "method": method, "path": path, "shown": shown})
        if step is not None:
            live.trace.meta.setdefault("fetches", []).append(
                {"n": step["n"], "method": method, "path": path, "at": event.get("at")})
            self.sent[(source, event.get("key"))] = step

    def _fetched(self, source, event):
        step = self.sent.pop((source, event.get("key")), None)
        if step is not None:
            step["status"] = event.get("status")

    def _call(self, source, event):
        trace = self.traces.get((source, event.get("tr")), self.tracer.main)
        rel = self.tracer.relpath(event.get("file"))
        if rel is None or trace.truncated:
            return
        info = self.tracer.file_info(rel)
        module = bool(event.get("module"))
        lines = info.get("lines")
        first = event.get("def") or event.get("line") or 1
        if not module and lines is not None and not event.get("def"):
            first = outline.header_line(lines, event.get("line") or 1)
        key = "module" if module else str(first)
        if lines is not None and key not in info["functions"]:
            info["functions"][key] = outline.function(info, None if module else first)
        if trace.id is None:
            self.tracer._register(trace)
        parent = self.live.get((source, event.get("parent")))
        if parent is not None and parent.trace is not trace:
            parent = None
        record = {
            "id": len(trace.frames),
            "name": (event.get("as") or rel.rsplit("/", 1)[-1] + " (file)") if module
                    else event.get("fn") or "(anonymous)",
            "file": rel,
            "key": key,
            "line": first,
            "parent": parent.frame["id"] if parent else None,
            "depth": parent.frame["depth"] + 1 if parent else 0,
            "at": parent.line if parent else None,
            "async": bool(event.get("async")),
        }
        seen = self._vars(event) or {}
        step = self.tracer._add(trace, {"f": record["id"], "ev": "call",
                                        "line": max(1, first), "set": dict(seen)})
        if step is None:
            return
        trace.frames.append(record)
        if parent is not None:
            parent.child = record
        self.live[(source, event.get("id"))] = _Live(trace, record, seen)

    def _line(self, source, event):
        live = self._find(source, event)
        if live is None:
            return
        now = self._vars(event)
        last = live.pending
        if (last is not None and last["ev"] == "line" and last["line"] == event["line"]
                and live.child is None and now == live.seen):
            return          # more of the same line, such as a one-line loop body
        self._flush(live, now)
        live.line = event["line"]
        live.pending = self.tracer._add(live.trace, {"f": live.frame["id"], "ev": "line",
                                                     "line": live.line})

    def _suspend(self, source, event):
        live = self._find(source, event)
        if live is None:
            return
        self._flush(live, self._vars(event))
        self.tracer._add(live.trace, {"f": live.frame["id"], "ev": "suspend",
                                      "why": event.get("why") or "await",
                                      "line": event.get("line") or live.line})
        live.pending = None

    def _resume(self, source, event):
        live = self._find(source, event)
        if live is None:
            return
        live.pending = self.tracer._add(live.trace, {"f": live.frame["id"], "ev": "resume",
                                                     "line": event.get("line") or live.line})

    def _return(self, source, event):
        live = self._find(source, event)
        if live is None:
            return
        self._flush(live, self._vars(event))
        value = event.get("value") or {"k": "none", "v": "nothing"}
        value = redact(value, live.frame["name"])
        self.tracer._add(live.trace, {"f": live.frame["id"], "ev": "return",
                                      "line": live.line, "value": value})
        live.frame["ret"] = value
        del self.live[(source, event.get("id"))]

    def _error(self, source, event):
        live = self._find(source, event)
        if live is not None and live.pending is not None:
            live.pending["exc"] = str(event.get("exc") or "an error")

    def _raise(self, source, event):
        live = self._find(source, event)
        if live is None:
            return
        self._flush(live, self._vars(event))
        text = str(event.get("exc") or "an error")
        if looks_secret(text):
            text = "an error (message hidden)"
        if live.pending is not None:
            live.pending["exc"] = text
        self.tracer._add(live.trace, {"f": live.frame["id"], "ev": "raise",
                                      "line": live.line, "exc": text})
        live.frame["exc"] = text
        del self.live[(source, event.get("id"))]


class Tail(threading.Thread):
    """Follow the files that recorders append to, one JSON event per line."""

    def __init__(self, folder, assembler):
        super().__init__(daemon=True)
        self.folder = folder
        self.assembler = assembler
        self.offsets = {}
        self.stopping = threading.Event()

    def drain(self):
        for name in sorted(os.listdir(self.folder)):
            if not name.endswith(".ndjson"):
                continue
            with open(os.path.join(self.folder, name), "rb") as handle:
                handle.seek(self.offsets.get(name, 0))
                data = handle.read()
            end = data.rfind(b"\n") + 1     # a half-written line waits for next time
            self.offsets[name] = self.offsets.get(name, 0) + end
            for line in data[:end].splitlines():
                try:
                    event = json.loads(line.decode("utf-8", "replace"))
                except ValueError:
                    self.assembler.report()
                    continue
                self.assembler.feed(name, event)

    def run(self):
        while not self.stopping.wait(0.05):
            self.drain()

    def close(self):
        self.stopping.set()
        self.join()
        self.drain()
        self.assembler.finish_all()
