"""Turn live values into small, JSON-safe snapshots.

Looking at a value must never run the project's code: no repr() on unknown
objects, no properties, no overridden __len__ or __iter__. (A Django QuerySet's
repr(), for example, runs a database query.) Everything here goes through the
built-in type's own methods.
"""
import collections
import datetime
import decimal
import enum
import itertools
import pathlib
import re
import types
import uuid

SECRET = re.compile(
    r"passw|passwd|pwd|secret|token|api[_-]?key|authori[sz]ation|cookie|credential"
    r"|access[_-]?key|signing[_-]?key|encryption[_-]?key|passphrase|jwt|bearer"
    r"|private[_-]?key|session[_-]?(id|key)|csrf|card[_-]?(number|num)|cvv|ssn"
    r"|database[_-]?url|dsn$|connection[_-]?string|^auth$",
    re.I,
)

SECRET_VALUE = re.compile(
    r"\b(?:Bearer|Basic)\s+(?=[\w.~+/=-]*[0-9=])[\w.~+/=-]{12,}"
    r"|\bsk-[\w-]{16,}|\bgh[pousr]_[A-Za-z0-9]{20,}|\bgithub_pat_\w{20,}"
    r"|\bAKIA[0-9A-Z]{16}\b|\bxox[abprs]-[A-Za-z0-9-]{10,}"
    r"|\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{4,}"           # JSON web tokens
    r"|-----BEGIN [A-Z ]*PRIVATE KEY"
    r"|\b[a-zA-Z][\w+.-]*://[^/\s:@]*:[^/\s@]+@"        # passwords inside URLs
)

MAX_DEPTH = 3
MAX_CHAIN_DEPTH = 14
MAX_ITEMS = 25
MAX_STR = 160
BUDGET = 300
LINKS = {"next", "prev", "left", "right", "children"}


def is_secret(name):
    return bool(name) and SECRET.search(name) is not None


def looks_secret(text):
    return SECRET_VALUE.search(text[:4000]) is not None


def snapshot(value, name="", is_project_type=lambda t: False):
    return _Snapper(is_project_type).snap(value, name, 0, set())


class _Snapper:
    def __init__(self, is_project_type):
        self.is_project_type = is_project_type
        self.budget = BUDGET

    def snap(self, v, name, depth, path):
        try:
            return self._snap(v, name, depth, path)
        except Exception:
            return {"k": "opaque", "v": type(v).__name__}

    def _snap(self, v, name, depth, path):
        t = type(v)  # never isinstance(): lazy proxies fake __class__
        if v is None:
            return {"k": "none", "v": "None"}
        if t is bool:
            return {"k": "bool", "v": "True" if v else "False"}
        if is_secret(name):
            return {"k": "hidden", "v": "hidden"}
        self.budget -= 1
        if self.budget < 0:
            return {"k": "more", "v": "…"}
        if issubclass(t, enum.Enum):
            return {"k": "enum", "v": f"{t.__name__}.{object.__getattribute__(v, '_name_')}"}
        if issubclass(t, int):
            return {"k": "num", "v": int.__repr__(v) if int.bit_length(v) < 512 else "very large int"}
        if issubclass(t, float):
            return {"k": "num", "v": float.__repr__(v)}
        if issubclass(t, complex):
            return {"k": "num", "v": complex.__repr__(v)}
        if issubclass(t, str):
            s = str.__str__(v)
            if looks_secret(s):
                return {"k": "hidden", "v": "hidden"}
            return {"k": "str", "v": repr(s[:MAX_STR]) + ("…" if len(s) > MAX_STR else "")}
        if issubclass(t, (bytes, bytearray)):
            base = bytes if issubclass(t, bytes) else bytearray
            return {"k": "str", "v": repr(bytes(base.__getitem__(v, slice(0, 60))))}
        for base in (datetime.datetime, datetime.date, datetime.time, datetime.timedelta):
            if issubclass(t, base):
                return {"k": "value", "v": base.__str__(v)}
        for base in (decimal.Decimal, uuid.UUID, pathlib.PurePath):
            if issubclass(t, base):
                return {"k": "value", "v": base.__str__(v)}
        if issubclass(t, (types.FunctionType, types.BuiltinFunctionType, types.MethodType, type)):
            return {"k": "func", "v": getattr(v, "__name__", t.__name__)}
        if issubclass(t, types.ModuleType):
            return {"k": "func", "v": "module"}
        if t in (types.GeneratorType, types.CoroutineType, types.AsyncGeneratorType):
            return {"k": "opaque", "v": t.__name__}
        if issubclass(t, BaseException):
            args = BaseException.args.__get__(v)
            msg = str.__str__(args[0])[:MAX_STR] if args and type(args[0]) is str else ""
            if looks_secret(msg):
                msg = "message hidden"
            return {"k": "error", "v": f"{t.__name__}: {msg}" if msg else t.__name__}

        if id(v) in path:
            return {"k": "cycle", "v": "↺ points back"}
        path = path | {id(v)}

        if issubclass(t, dict):
            n = dict.__len__(v)
            if depth >= MAX_DEPTH:
                return {"k": "more", "v": f"dict of {n}"}
            entries = []
            for key, val in list(itertools.islice(dict.items(v), MAX_ITEMS)):
                label = self.snap(key, "", depth + 1, path).get("v", type(key).__name__)
                secret_name = str.__str__(key) if issubclass(type(key), str) else ""
                entries.append([label, self.snap(val, secret_name, depth + 1, path)])
            return {"k": "dict", "cls": t.__name__, "n": n, "e": entries}

        if issubclass(t, tuple) and "_fields" in t.__dict__:
            fields = t.__dict__["_fields"]
            return {"k": "obj", "cls": t.__name__,
                    "a": [[f, self.snap(x, f, depth + 1, path)]
                          for f, x in zip(fields, tuple.__iter__(v))]}

        for base, kind in ((list, "list"), (tuple, "tuple"), (set, "set"),
                           (frozenset, "set"), (collections.deque, "list")):
            if issubclass(t, base):
                n = base.__len__(v)
                if depth >= MAX_DEPTH and depth >= MAX_CHAIN_DEPTH - 2:
                    return {"k": "more", "v": f"{kind} of {n}"}
                if depth >= MAX_DEPTH and name not in LINKS:
                    return {"k": "more", "v": f"{kind} of {n}"}
                items = list(itertools.islice(base.__iter__(v), MAX_ITEMS))
                inner = name if name in LINKS else ""
                return {"k": kind, "n": n,
                        "i": [self.snap(x, inner, depth + 1, path) for x in items]}

        return self._object(v, t, name, depth, path)

    def _object(self, v, t, name, depth, path):
        if t is not types.SimpleNamespace and not self.is_project_type(t):
            return {"k": "opaque", "v": t.__name__}
        limit = MAX_CHAIN_DEPTH if name in LINKS else MAX_DEPTH
        if depth >= limit:
            return {"k": "more", "v": t.__name__}
        attrs = {}
        try:
            d = object.__getattribute__(v, "__dict__")
            if type(d) is dict:
                attrs.update(d)
        except AttributeError:
            pass
        for klass in t.__mro__:
            for key, member in list(klass.__dict__.items()):
                if type(member) is types.MemberDescriptorType and key not in attrs:
                    try:
                        attrs[key] = member.__get__(v, t)
                    except AttributeError:
                        pass
        public = [(k, x) for k, x in attrs.items() if not k.startswith("_")][:MAX_ITEMS]
        return {"k": "obj", "cls": t.__name__,
                "a": [[k, self.snap(x, k, depth + 1, path)] for k, x in public]}
