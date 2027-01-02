"""Command line:  pyflowlens run [options] <script.py | module> [its arguments]"""
import importlib.util
import os
import runpy
import sys
import time
import traceback
import webbrowser

from . import __version__, languages, server, web
from .tracer import Tracer

USAGE = """usage: pyflowlens run [options] <your usual command or source file>
       pyflowlens browser [options] <address of your app>

options (put them BEFORE the program):
  --root DIR       project folder to record (default: current folder)
  --port N         viewer port (default 8765)
  --max-steps N    most steps kept per run or request (default 4000)
  --export FILE    also save everything recorded as one HTML file
  --no-serve       do not start the viewer (use with --export)
  --open           open the viewer in your browser
  --browser URL    also record the JavaScript your app runs in the browser;
                   a Chrome or Edge window opens on URL

examples:
  pyflowlens run main.py
  pyflowlens run flask --app app run
  pyflowlens run uvicorn main:app
  pyflowlens run manage.py runserver
  pyflowlens run node server.js       (also .ts, npm start)
  pyflowlens run app.rb
  pyflowlens run index.php
  pyflowlens run php -S localhost:8000 -t public      (or php artisan serve)
  pyflowlens run Main.java
  pyflowlens run dotnet run                           (C#; also dotnet test)
  pyflowlens run main.c               (also .cpp, .rs, .go)

  pyflowlens browser localhost:5173                          (the frontend only)
  pyflowlens run --browser localhost:5173 uvicorn main:app   (frontend and backend)
"""


def parse(argv):
    if argv[:1] == ["--version"]:
        print(f"pyflowlens {__version__}")
        raise SystemExit(0)
    if argv[:1] in (["-h"], ["--help"]) or argv[:2] in (["run", "--help"], ["browser", "--help"]):
        print(USAGE)
        raise SystemExit(0)
    if not argv or argv[0] not in ("run", "browser"):
        raise SystemExit(USAGE)
    options = {"root": ".", "port": 8765, "max_steps": 4000, "export": None,
               "serve": True, "open": False, "browser": None}
    rest = argv[1:]
    while rest and rest[0].startswith("--"):
        flag = rest.pop(0)
        if flag == "--no-serve":
            options["serve"] = False
        elif flag == "--open":
            options["open"] = True
        elif flag in ("--root", "--port", "--max-steps", "--export", "--browser") and rest:
            key = flag[2:].replace("-", "_")
            value = rest.pop(0)
            if key in ("port", "max_steps"):
                if not value.isdigit():
                    raise SystemExit(f"pyflowlens: {flag} needs a number, not {value!r}")
                value = int(value)
            options[key] = value
        else:
            raise SystemExit(USAGE)
    if argv[0] == "browser":
        if len(rest) != 1:
            raise SystemExit(USAGE)
        options["browser"] = rest[0]
        return options, "browser", False, None, []
    module = False
    if rest and rest[0] in ("python", "python3", "py"):
        rest.pop(0)             # "pyflowlens run python main.py" means the same thing
    if rest and rest[0] == "-m":
        module = True
        rest.pop(0)
    if not rest:
        raise SystemExit(USAGE)
    if not module:
        language, command = languages.detect(rest)
        if language != "python":
            return options, language, False, None, command
    target, args = rest[0], rest[1:]
    if not module and not os.path.isfile(target):
        sys.path.insert(0, os.getcwd())
        try:
            found = importlib.util.find_spec(target)
        except (ImportError, ValueError):    # e.g. "main.cpp", read as module main, part cpp
            found = None
        if found is None:
            raise SystemExit(f"pyflowlens: no file or module called {target!r}")
        module = True
    if "runserver" in args and "--noreload" not in args:
        args.append("--noreload")
    return options, "python", module, target, args


def run_python(tracer, is_module, target, args):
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
    return exit_code


def main(argv=None):
    options, language, is_module, target, args = parse(list(sys.argv[1:] if argv is None else argv))
    tracer = Tracer(options["root"], max_steps=options["max_steps"])
    frameworks = []
    if language == "python":
        if is_module:
            sys.path.insert(0, os.getcwd())
        else:
            sys.path.insert(0, os.path.dirname(os.path.abspath(target)))
        frameworks = web.install(tracer)

    browser = url = None
    if options["serve"]:
        _, url = server.start(tracer, options["port"])
        print(f"pyflowlens: viewer at {url}", file=sys.stderr)
        if options["open"]:
            webbrowser.open(url)
    if frameworks:
        print(f"pyflowlens: each request is recorded separately ({', '.join(frameworks)})",
              file=sys.stderr)

    if options["browser"]:
        from .languages.browser import Browser
        browser = Browser(tracer, options["browser"])
    try:
        if language == "python":
            exit_code = run_python(tracer, is_module, target, args)
        elif language == "browser":
            exit_code = 0
            browser.wait()
            exit_code = browser.process.poll() or 0
        else:
            try:
                exit_code = languages.run(tracer, language, args)
            finally:
                tracer.finish(tracer.main)
        if browser and browser.running() and language != "browser":
            print("pyflowlens: program finished. Close the browser window when you are done.",
                  file=sys.stderr)
            browser.wait()
    finally:
        if browser:
            browser.close()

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
