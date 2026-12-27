"""Give every web request its own trace (Flask, Django, FastAPI/Starlette).

Also switches off auto-reloaders: they restart your app in a new process that
pyflowlens would not be watching.
"""
import functools
import importlib
import sys
from urllib.parse import parse_qsl

from .serialize import is_secret, looks_secret
from .tracer import Trace, current_trace


def _label(method, path, query):
    if query:
        parts = [f"{k}={'hidden' if is_secret(k) or looks_secret(v) else v}"
                 for k, v in parse_qsl(query, keep_blank_values=True)]
        path += "?" + "&".join(parts)
    return f"{method} {path}"


def _wsgi(tracer, original):
    @functools.wraps(original)
    def call(app, environ, start_response):
        if current_trace.get() is not None:
            return original(app, environ, start_response)
        trace = Trace(tracer, "request",
                      _label(environ.get("REQUEST_METHOD", "GET"), environ.get("PATH_INFO", "/"),
                             environ.get("QUERY_STRING", "")),
                      origin=(environ.get("HTTP_REFERER") or environ.get("HTTP_ORIGIN") or "")
                      .split("?")[0], status=None)

        def capture(status, headers, exc_info=None):
            trace.meta["status"] = int(status.split()[0])
            return start_response(status, headers, exc_info)

        token = current_trace.set(trace)
        try:
            return original(app, environ, capture)
        finally:
            current_trace.reset(token)
            tracer.finish(trace)
    return call


def _asgi(tracer, original):
    @functools.wraps(original)
    async def call(app, scope, receive, send):
        if scope.get("type") != "http" or current_trace.get() is not None:
            return await original(app, scope, receive, send)
        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        origin = (headers.get(b"referer") or headers.get(b"origin") or b"").decode("latin-1")
        trace = Trace(tracer, "request",
                      _label(scope.get("method", "GET"), scope.get("path", "/"),
                             scope.get("query_string", b"").decode("latin-1")),
                      origin=origin.split("?")[0], status=None)

        async def capture(message):
            if message.get("type") == "http.response.start":
                trace.meta["status"] = message.get("status")
            await send(message)

        token = current_trace.set(trace)
        try:
            return await original(app, scope, receive, capture)
        finally:
            current_trace.reset(token)
            tracer.finish(trace)
    return call


def _load(name):
    try:
        return importlib.import_module(name)
    except ImportError:
        return None


def install(tracer):
    """Patch whichever web frameworks are installed. Returns their names."""
    found = []
    targets = [
        ("flask", "flask", "Flask", "wsgi_app", _wsgi),
        ("django", "django.core.handlers.wsgi", "WSGIHandler", "__call__", _wsgi),
        ("django", "django.core.handlers.asgi", "ASGIHandler", "__call__", _asgi),
        ("starlette", "starlette.applications", "Starlette", "__call__", _asgi),
    ]
    for label, module_name, class_name, method, wrap in targets:
        module = _load(module_name)
        if module is None:
            continue
        cls = getattr(module, class_name)
        setattr(cls, method, wrap(tracer, getattr(cls, method)))
        if label not in found:
            found.append(label)

    reloader = _load("werkzeug._reloader")
    if reloader is not None:
        def serve_in_this_process(main_func, *args, **kwargs):
            print("pyflowlens: auto-reload is off while tracing", file=sys.stderr)
            main_func()
        reloader.run_with_reloader = serve_in_this_process

    uvicorn_main = _load("uvicorn.main")
    if uvicorn_main is not None:
        uvicorn_run = uvicorn_main.run

        def one_process_run(*args, **kwargs):
            if kwargs.get("reload") or (kwargs.get("workers") or 1) > 1:
                print("pyflowlens: auto-reload and extra workers are off while tracing",
                      file=sys.stderr)
            kwargs["reload"] = False
            kwargs["workers"] = 1
            return uvicorn_run(*args, **kwargs)
        uvicorn_main.run = one_process_run
        sys.modules["uvicorn"].run = one_process_run
    return found
