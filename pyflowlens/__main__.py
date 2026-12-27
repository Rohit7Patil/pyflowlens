"""Command line:  pyflowlens run [options] <script.py | module> [its arguments]"""
import importlib.util
import os
import runpy
import sys
import time
import traceback
import webbrowser

from . import __version__, server, web
from .tracer import Tracer

USAGE = """usage: pyflowlens run [options] <script.py | -m module | module> [arguments]

options (put them BEFORE the program):
  --root DIR       project folder to record (default: current folder)
  --port N         viewer port (default 8765)
  --max-steps N    most steps kept per run or request (default 4000)
  --export FILE    also save everything recorded as one HTML file
  --no-serve       do not start the viewer (use with --export)
  --open           open the viewer in your browser

examples:
  pyflowlens run main.py
  pyflowlens run flask --app app run
  pyflowlens run uvicorn main:app
  pyflowlens run manage.py runserver
"""


def parse(argv):
    if argv[:1] == ["--version"]:
        print(f"pyflowlens {__version__}")
        raise SystemExit(0)
    if argv[:1] in (["-h"], ["--help"]) or argv[:2] == ["run", "--help"]:
        print(USAGE)
        raise SystemExit(0)
    if not argv or argv[0] != "run":
        raise SystemExit(USAGE)
    options = {"root": ".", "port": 8765, "max_steps": 4000, "export": None,
               "serve": True, "open": False}
    rest = argv[1:]
    while rest and rest[0].startswith("--"):
        flag = rest.pop(0)
        if flag == "--no-serve":
            options["serve"] = False
        elif flag == "--open":
            options["open"] = True
        elif flag in ("--root", "--port", "--max-steps", "--export") and rest:
            key = flag[2:].replace("-", "_")
            value = rest.pop(0)
            if key in ("port", "max_steps"):
                if not value.isdigit():
                    raise SystemExit(f"pyflowlens: {flag} needs a number, not {value!r}")
                value = int(value)
            options[key] = value
        else:
            raise SystemExit(USAGE)
    module = False
    if rest and rest[0] in ("python", "python3", "py"):
        rest.pop(0)             # "pyflowlens run python main.py" means the same thing
    if rest and rest[0] == "-m":
        module = True
        rest.pop(0)
    if not rest:
        raise SystemExit(USAGE)
    target, args = rest[0], rest[1:]
    if not module and not os.path.isfile(target):
        sys.path.insert(0, os.getcwd())
        if importlib.util.find_spec(target) is None:
            raise SystemExit(f"pyflowlens: no file or module called {target!r}")
        module = True
    if "runserver" in args and "--noreload" not in args:
        args.append("--noreload")
    return options, module, target, args


def main(argv=None):
    options, is_module, target, args = parse(list(sys.argv[1:] if argv is None else argv))
    tracer = Tracer(options["root"], max_steps=options["max_steps"])
    if is_module:
        sys.path.insert(0, os.getcwd())
    else:
        sys.path.insert(0, os.path.dirname(os.path.abspath(target)))
    frameworks = web.install(tracer)

    url = None
    if options["serve"]:
        _, url = server.start(tracer, options["port"])
        print(f"pyflowlens: viewer at {url}", file=sys.stderr)
        if options["open"]:
            webbrowser.open(url)
    if frameworks:
        print(f"pyflowlens: each request is recorded separately ({', '.join(frameworks)})",
              file=sys.stderr)

    sys.argv = [target] + args
    exit_code = 0
    tracer.install()
    try:
        if is_module:
            runpy.run_module(target, run_name="__main__", alter_sys=True)
        else:
            runpy.run_path(os.path.abspath(target), run_name="__main__")
    except SystemExit as stop:
        exit_code = stop.code
    except KeyboardInterrupt:
        pass
    except BaseException:
        traceback.print_exc()
        exit_code = 1
    finally:
        tracer.uninstall()
        tracer.finish(tracer.main)

    if options["export"]:
        server.export_html(tracer, options["export"])
        print(f"pyflowlens: saved {options['export']}", file=sys.stderr)
    if options["serve"]:
        print(f"pyflowlens: program finished. Viewer still at {url}  (Ctrl+C to quit)",
              file=sys.stderr)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
