import asyncio
import json
import os
import runpy
import socket
import subprocess
import sys
import textwrap
import time
import urllib.request

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from pyflowlens import server                     # noqa: E402
from pyflowlens.analyze import analyze            # noqa: E402
from pyflowlens.serialize import snapshot         # noqa: E402
from pyflowlens.tracer import Tracer              # noqa: E402


def record(tmp_path, files, **kwargs):
    for name, body in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(body))
    tracer = Tracer(str(tmp_path), **kwargs)
    sys.path.insert(0, str(tmp_path))
    tracer.install()
    try:
        runpy.run_path(str(tmp_path / "main.py"), run_name="__main__")
    finally:
        tracer.uninstall()
        sys.path.remove(str(tmp_path))
        for name in files:
            sys.modules.pop(name[:-3].replace("/", "."), None)
    return tracer


def steps_of(tracer, function):
    trace = tracer.main
    ids = {f["id"] for f in trace.frames if f["name"] == function}
    return [s for s in trace.steps if s["f"] in ids]


def changes(steps, name):
    return [s["set"][name]["v"] for s in steps if name in s.get("set", {})]


def test_flow_across_files_and_changes_after_a_call(tmp_path):
    t = record(tmp_path, {
        "helper.py": """
            def double(n):
                return n * 2
        """,
        "main.py": """
            from helper import double

            def run():
                total = 0
                for i in (1, 2):
                    total += double(i)
                return total

            run()
        """})
    frames = {f["name"]: f for f in t.main.frames}
    assert frames["double"]["file"] == "helper.py"
    assert frames["double"]["parent"] == frames["run"]["id"]
    run = steps_of(t, "run")
    assert changes(run, "total") == ["0", "2", "6"]
    backs = [s for s in run if s["ev"] == "back"]
    assert [b["set"]["total"]["v"] for b in backs] == ["2", "6"]
    assert run[-1]["ev"] == "return" and run[-1]["value"]["v"] == "6"


def test_exceptions_generators_and_async(tmp_path):
    t = record(tmp_path, {"main.py": """
        import asyncio

        def boom():
            raise ValueError("bad input")

        def safe():
            try:
                boom()
            except ValueError:
                return "caught"

        def count():
            yield 1
            yield 2

        async def slow(x):
            await asyncio.sleep(0.01)
            y = x + 1
            return y

        async def main():
            a, b = await asyncio.gather(slow(1), slow(10))
            c = await slow(100)
            return a + b + c

        safe()
        list(count())
        asyncio.run(main())
    """})
    assert steps_of(t, "boom")[-1]["ev"] == "raise"
    assert "bad input" in steps_of(t, "boom")[-1]["exc"]
    assert steps_of(t, "safe")[-1]["value"]["v"] == "'caught'"
    assert [s["ev"] for s in steps_of(t, "count")].count("suspend") == 2
    assert [f["name"] for f in t.main.frames].count("count") == 1
    assert [f["name"] for f in t.main.frames].count("slow") == 3
    assert steps_of(t, "main")[-1]["value"]["v"] == "114"
    assert all("raise" != s["ev"] for s in steps_of(t, "slow"))


def test_exception_through_await_is_not_mistaken_for_a_pause(tmp_path):
    t = record(tmp_path, {"main.py": """
        import asyncio

        async def fail():
            await asyncio.sleep(0)
            raise KeyError("nope")

        async def outer():
            await fail()

        try:
            asyncio.run(outer())
        except KeyError:
            pass
    """})
    assert steps_of(t, "outer")[-1]["ev"] == "raise"
    assert steps_of(t, "fail")[-1]["ev"] == "raise"


def test_secrets_are_hidden(tmp_path):
    t = record(tmp_path, {"main.py": """
        def get_password_hash(password):
            return "HASH-" + password

        def login(user, password):
            headers = {"Authorization": "Bearer abc123", "Accept": "json"}
            digest = get_password_hash(password)
            return user

        login("asha", "hunter2")
    """})
    blob = json.dumps([t.main.full()])
    assert "hunter2" not in blob.replace("HASH-hunter2", "")
    assert "abc123" not in blob
    assert "asha" in blob


def test_looking_at_values_runs_no_project_code():
    ran = []

    class Nosy(list):
        def __iter__(self):
            ran.append("iter")
            return super().__iter__()

        def __len__(self):
            ran.append("len")
            return 1

    class Model:
        def __init__(self):
            self.name = "x"

        @property
        def lazy(self):
            ran.append("property")

        def __repr__(self):
            ran.append("repr")
            return "?"

    out = snapshot({"a": Nosy([1]), "b": Model()}, "data", lambda cls: True)
    assert ran == []
    assert out["e"][1][1]["a"] == [["name", {"k": "str", "v": "'x'"}]]


def test_cycles_and_large_values_stay_small():
    loop = []
    loop.append(loop)
    assert snapshot(loop)["i"][0]["k"] == "cycle"
    assert len(snapshot(list(range(10 ** 5)))["i"]) == 25
    assert snapshot(10 ** 10000)["v"] == "very large int"


def test_step_limit(tmp_path):
    t = record(tmp_path, {"main.py": """
        def spin():
            n = 0
            while n < 1000:
                n += 1

        spin()
    """}, max_steps=50)
    assert t.main.truncated and len(t.main.steps) == 50


def test_sections_and_notes():
    info = analyze(textwrap.dedent('''
        def f(items):
            """Doc."""
            # Add up
            total = 0
            for x in items:
                total += x

            return total
    '''))
    titles = [s["title"] for s in info["functions"]["2"]["sections"]]
    assert titles == ["Add up", "Return the result"]
    assert info["notes"][7]["text"] == "Adds `x` to `total`"
    assert 3 not in info["stmt"]


APPS = {
    "flask": ("""
        from flask import Flask
        from logic import greet
        app = Flask(__name__)

        @app.get("/hi/<name>")
        def hi(name):
            return greet(name)

        app.run(port=PORT, debug=True)
    """, ["main.py"]),
    "fastapi": ("""
        import asyncio
        import uvicorn
        from fastapi import FastAPI
        from logic import greet
        app = FastAPI()

        @app.get("/hi/{name}")
        def hi(name: str):
            return greet(name)

        @app.get("/later/{name}")
        async def later(name: str):
            await asyncio.sleep(0.05)
            return greet(name)

        uvicorn.run(app, port=PORT, log_level="warning")
    """, ["main.py"]),
    "django": ("""
        import sys
        from django.conf import settings
        from django.core.management import execute_from_command_line
        from django.http import HttpResponse
        from django.urls import path
        from logic import greet

        def hi(request, name):
            return HttpResponse(greet(name))

        urlpatterns = [path("hi/<name>", hi)]
        settings.configure(ROOT_URLCONF=__name__, DEBUG=True, ALLOWED_HOSTS=["*"])
        execute_from_command_line(sys.argv)
    """, ["main.py", "runserver", "PORT"]),
}


def fetch(url):
    with urllib.request.urlopen(url, timeout=5) as response:
        return response.read()


def wait_for(url, seconds=90):
    end = time.time() + seconds
    while time.time() < end:
        try:
            return fetch(url)
        except OSError:
            time.sleep(0.1)
    raise AssertionError("never came up: " + url)


@pytest.mark.parametrize("framework", list(APPS))
def test_real_server_records_each_request(tmp_path, framework):
    pytest.importorskip(framework)
    port = 8900 + list(APPS).index(framework)
    viewer = port + 100
    source, command = APPS[framework]
    (tmp_path / "main.py").write_text(textwrap.dedent(source).replace("PORT", str(port)))
    (tmp_path / "logic.py").write_text("def greet(name):\n    message = 'hi ' + name\n    return message\n")
    args = [a.replace("PORT", str(port)) for a in command]
    process = subprocess.Popen(
        [sys.executable, "-m", "pyflowlens", "run", "--port", str(viewer), "--root", str(tmp_path), *args],
        cwd=tmp_path, env={**os.environ, "PYTHONPATH": ROOT},
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        paths = ["/hi/a", "/hi/b"] + (["/later/c"] if framework == "fastapi" else [])
        wait_for(f"http://127.0.0.1:{port}{paths[0]}")
        for p in paths[1:]:
            fetch(f"http://127.0.0.1:{port}{p}")
        base = f"http://127.0.0.1:{viewer}/api/"
        requests = [t for t in json.loads(fetch(base + "session"))["traces"] if t["kind"] == "request"]
        assert [t["label"] for t in requests] == ["GET " + p for p in paths]
        for summary in requests:
            assert summary["status"] == 200 and summary["done"]
            trace = json.loads(fetch(base + f"trace/{summary['id']}"))
            names = [f["name"] for f in trace["frames"]]
            assert "greet" in names and len(names) == 2, names
            assert trace["frames"][1]["parent"] == 0
        assert b"def greet" in fetch(base + "file?path=logic.py")
        # Only recorded files are served, and only to this computer's own name.
        for bad in ("file?path=../../etc/passwd", "file?path=/etc/passwd"):
            with pytest.raises(urllib.error.HTTPError):
                fetch(base + bad)
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(urllib.request.Request(base + "session", headers={"Host": "evil.example"}), timeout=5)
    finally:
        process.terminate()
        output = process.communicate(timeout=10)[0].decode(errors="replace")
        print(output)               # pytest shows this only when the test fails
        assert "recording problem" not in output, output


def test_tree_with_children_lists_keeps_its_levels():
    class Node:
        def __init__(self, value, children=()):
            self.value = value
            self.children = list(children)

    tree = Node(1, [Node(2, [Node(3, [Node(4)])])])
    text = json.dumps(snapshot(tree, "root", lambda cls: True))
    assert '"4"' in text


@pytest.mark.parametrize("framework,command", [
    ("flask", ["flask", "--app", "app", "run", "--debug", "--port", "PORT"]),
    ("fastapi", ["uvicorn", "app:app", "--reload", "--port", "PORT"]),
])
def test_usual_server_commands_keep_requests_visible(tmp_path, framework, command):
    """Auto-reload would move the app into a process nobody is recording."""
    pytest.importorskip(framework)
    port = 8950 + (framework == "fastapi")
    imports = {"flask": "from flask import Flask\napp = Flask(__name__)\n",
               "fastapi": "from fastapi import FastAPI\napp = FastAPI()\n"}
    (tmp_path / "app.py").write_text(
        imports[framework] + "\n@app.get('/hi')\ndef hi():\n    message = 'hi'\n    return message\n")
    args = [a.replace("PORT", str(port)) for a in command]
    process = subprocess.Popen(
        [sys.executable, "-m", "pyflowlens", "run", "--port", str(port + 100), *args],
        cwd=tmp_path, env={**os.environ, "PYTHONPATH": ROOT},
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        wait_for(f"http://127.0.0.1:{port}/hi")
        session = json.loads(fetch(f"http://127.0.0.1:{port + 100}/api/session"))
        assert "GET /hi" in [t["label"] for t in session["traces"]]
    finally:
        process.terminate()
        print(process.communicate(timeout=10)[0].decode(errors="replace"))


@pytest.mark.parametrize("value", [
    "Bearer abcdef1234567890", "sk-proj_abcdefgh12345678", "ghp_" + "a1" * 12,
    "AKIAABCDEFGHIJKLMNOP", "eyJhbGciOiJI.eyJzdWIiOiIx.c2lnbmF0dXJl",
    "postgres://admin:hunter2@db.local/shop", "-----BEGIN RSA PRIVATE KEY-----",
])
def test_credential_shaped_values_are_hidden_whatever_their_name(value):
    assert snapshot(value, "x")["k"] == "hidden"
    assert snapshot({"x": [value]})["e"][0][1]["i"][0]["k"] == "hidden"


@pytest.mark.parametrize("value", [
    "Basic understanding of tea", "https://example.com/a:b", "asha@example.com", "task-list",
])
def test_ordinary_text_is_still_shown(value):
    assert snapshot(value, "x")["k"] == "str"


def test_help_version_and_python_prefix(tmp_path):
    def run(*args):
        return subprocess.run([sys.executable, "-m", "pyflowlens", *args], cwd=tmp_path,
                              env={**os.environ, "PYTHONPATH": ROOT}, capture_output=True,
                              text=True, timeout=30)
    assert run("--version").stdout.startswith("pyflowlens ")
    assert run("--help").returncode == 0
    (tmp_path / "main.py").write_text("print('ran')\n")
    result = run("run", "--no-serve", "python", "main.py")
    assert result.stdout.strip() == "ran" and result.returncode == 0, result.stderr
    assert "needs a number" in run("run", "--port", "abc", "main.py").stderr


def test_viewer_starts_without_looking_up_a_host_name(tmp_path, monkeypatch):
    def lookup(*args):
        raise AssertionError("host name lookup: slow on some computers")

    monkeypatch.setattr(socket, "getfqdn", lookup)
    first, url = server.start(Tracer(str(tmp_path)), 8990)
    second, other = server.start(Tracer(str(tmp_path)), 8990)
    try:
        assert url != other         # the second viewer moves to a free port
    finally:
        for running in (first, second):
            running.shutdown()
            running.server_close()
