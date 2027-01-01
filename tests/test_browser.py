"""Recording the JavaScript that runs in the browser.

These drive a real Chrome or Edge with tests/drive.cjs, which needs Node 22.
They are skipped when either is missing.
"""
import base64
import functools
import http.server
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import textwrap
import threading

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DRIVE = os.path.join(ROOT, "tests", "drive.cjs")


def find_browser():
    if os.environ.get("PYFLOWLENS_BROWSER"):
        return os.environ["PYFLOWLENS_BROWSER"]
    if sys.platform == "darwin":
        paths = [f"/Applications/{app}.app/Contents/MacOS/{app}" for app in ("Google Chrome", "Microsoft Edge")]
    elif sys.platform == "win32":
        bases = [os.environ.get(n) for n in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        paths = [os.path.join(b, *tail) for b in bases if b for tail in (
            ("Google", "Chrome", "Application", "chrome.exe"), ("Microsoft", "Edge", "Application", "msedge.exe"))]
    else:
        paths = [shutil.which(n) for n in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge")]
    return next((p for p in paths if p and os.path.isfile(p)), None)


def node_version():
    if not shutil.which("node"):
        return 0
    done = subprocess.run(["node", "--version"], capture_output=True, text=True, timeout=30)
    return int(done.stdout.lstrip("v").split(".")[0] or 0)


needs_browser = pytest.mark.skipif(not find_browser() or node_version() < 22,
                                   reason="needs Chrome or Edge, and Node 22")


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def write(folder, files):
    for name, body in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(body).lstrip("\n"), encoding="utf-8")


def record(tmp_path, url, actions, command=None):
    """Use the app in a browser under pyflowlens. Returns (walkthroughs, page, messages)."""
    debug = free_port()
    env = {**os.environ, "PYTHONPATH": ROOT, "PYFLOWLENS_BROWSER": find_browser(),
           "PYFLOWLENS_BROWSER_ARGS": f"--headless=new --no-sandbox --remote-debugging-port={debug}"}
    options = ["--no-serve", "--export", "out.html"]
    args = ["browser", *options, url] if command is None else ["run", *options, "--browser", url, *command]
    with open(tmp_path / "messages.txt", "w", encoding="utf-8") as messages:
        process = subprocess.Popen([sys.executable, "-m", "pyflowlens", *args], cwd=tmp_path, env=env,
                                   stdin=subprocess.DEVNULL, stdout=messages, stderr=messages)
        try:
            driven = subprocess.run(["node", DRIVE, str(debug), url, *actions], capture_output=True, text=True,
                                    encoding="utf-8", errors="replace", timeout=180)
            said = (tmp_path / "messages.txt").read_text(encoding="utf-8", errors="replace")
            assert driven.returncode == 0, driven.stdout + said
            process.wait(timeout=60)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
    said = (tmp_path / "messages.txt").read_text(encoding="utf-8", errors="replace")
    assert process.returncode == 0, said
    assert "page error" not in driven.stdout, driven.stdout
    assert "could not record" not in said and "not recording" not in said, said
    html = (tmp_path / "out.html").read_text(encoding="utf-8")
    data = json.loads(re.search(r"window\.PYFLOWLENS_DATA=(.*?)</script>", html, re.S).group(1))
    return list(data["traces"].values()), html, said


def labelled(traces, start):
    found = [t for t in traces if t["label"].startswith(start)]
    assert found, f"no walkthrough starts with {start!r}: {[t['label'] for t in traces]}"
    return found


def steps_of(trace, name):
    ids = {f["id"] for f in trace["frames"] if f["name"] == name}
    assert ids, f"{name} was not recorded, only {sorted({f['name'] for f in trace['frames']})}"
    return [s for s in trace["stepList"] if s["f"] in ids]


def returned(trace, name):
    return [s["value"].get("v") for s in steps_of(trace, name) if s["ev"] == "return"]


def bundled(original, name):
    """`original` as webpack serves it in development: inside eval(), with a source map."""
    lines = original.rstrip("\n").split("\n")
    source_map = {"version": 3, "sources": [f"webpack://shop/./{name}"], "sourcesContent": [original],
                  "names": [], "mappings": ";;AAAA" + ";AACA" * (len(lines) - 1)}
    data = base64.b64encode(json.dumps(source_map).encode()).decode()
    code = "\n".join(["{window.__bundled = true;", "", *lines, f"//# sourceURL=webpack://shop/./{name}?",
                      f"//# sourceMappingURL=data:application/json;base64,{data}", "}"])
    return f"eval({json.dumps(code)});\n"


PAGE = """
<!doctype html>
<html><head><title>Shop</title></head><body>
<button id="add">Add tea</button>
<input id="word" type="password" name="password">
<button id="send">Send</button>
<p id="out"></p>
<script>
  var opened = 1;
</script>
<script src="dist/bundle.js"></script>
<script src="dist/nomaps.js"></script>
<script type="module" src="main.js"></script>
</body></html>
"""

MAIN = """
import { total } from "./cart.js";

const items = [];

async function send() {
  const password = document.getElementById("word").value;
  const response = await fetch("/data.json");
  const data = await response.json();
  return data.ok && password.length > 0;
}

document.getElementById("add").addEventListener("click", () => {
  items.push({ name: "tea", price: 3 });
  document.getElementById("out").textContent = total(items);
});
document.getElementById("send").addEventListener("click", () => {
  send();
});
"""

CART = """
export function total(items) {
  let sum = 0;
  for (const item of items) {
    sum += item.price;
  }
  return sum;
}
"""

EXTRA = """function double(value) {
  return value * 2;
}
window.doubled = double(21);
"""


@needs_browser
def test_a_page_in_the_browser(tmp_path):
    write(tmp_path, {"static/index.html": PAGE, "static/main.js": MAIN, "static/cart.js": CART,
                     "static/extra.js": EXTRA, "static/data.json": '{"ok": true}\n'})
    (tmp_path / "static" / "dist").mkdir()           # where builds go: not the project's code
    (tmp_path / "static" / "dist" / "bundle.js").write_text(bundled(EXTRA, "extra.js"), encoding="utf-8")
    (tmp_path / "static" / "dist" / "nomaps.js").write_text(
        'eval("{window.x = 1;\\n//# sourceURL=webpack://shop/./cart.js?\\n}");\n', encoding="utf-8")

    class Quiet(http.server.SimpleHTTPRequestHandler):
        extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map,
                          ".js": "text/javascript"}          # Windows can get this wrong

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(Quiet, directory=str(tmp_path / "static")))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        traces, html, said = record(tmp_path, f"http://127.0.0.1:{server.server_port}/", [
            "click:#add", "click:#add", "fill:#word=hunter2", "click:#send", "close"])
    finally:
        server.shutdown()

    assert "hunter2" not in html
    assert "no source maps" in said
    (load,) = labelled(traces, "Page load")
    files = {f["file"].replace("\\", "/") for f in load["frames"]}
    assert {"static/index.html", "static/main.js", "static/extra.js"} <= files
    # The bundled file is shown as it was written.
    assert returned(load, "double") == ["42"]
    assert [s["line"] for s in steps_of(load, "double")] == [1, 2, 2]
    # A script inside the page keeps the page's line numbers.
    assert 8 in [s["line"] for s in steps_of(load, "index.html (file)")]

    first, second = labelled(traces, "Click button “Add tea”")
    assert returned(first, "total") == ["3"] and returned(second, "total") == ["6"]
    assert {2, 3, 4, 6} <= {s["line"] for s in steps_of(second, "total")}

    (send,) = labelled(traces, "Click button “Send”")
    (fetch,) = [s for s in send["stepList"] if s["ev"] == "fetch"]
    assert (fetch["method"], fetch["path"], fetch["status"]) == ("GET", "/data.json", 200)
    assert {"suspend", "resume"} <= {s["ev"] for s in steps_of(send, "send")}
    assert returned(send, "send") == ["true"]


APP = """
import sys
import threading

from flask import Flask, jsonify, request
from werkzeug.serving import make_server

app = Flask(__name__, static_folder="static", static_url_path="")


@app.get("/")
def home():
    return app.send_static_file("index.html")


@app.post("/api/pay")
def pay():
    amount = request.get_json()["amount"]
    return jsonify(ok=amount > 0)


@app.post("/quit")
def stop():
    threading.Thread(target=server.shutdown).start()
    return "bye"


server = make_server("127.0.0.1", int(sys.argv[1]), app, threaded=True)
server.serve_forever()
"""

SHOP = """
<!doctype html>
<html><head><title>Shop</title></head><body>
<button id="pay">Pay</button>
<script>
  document.getElementById("pay").addEventListener("click", async () => {
    await fetch("/api/pay", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ amount: 7 }) });
    document.title = "paid";
  });
</script>
</body></html>
"""


@needs_browser
def test_a_click_and_what_the_server_did(tmp_path):
    pytest.importorskip("flask")
    write(tmp_path, {"app.py": APP, "static/index.html": SHOP})
    port = free_port()
    traces, _, _ = record(tmp_path, f"http://127.0.0.1:{port}/", [
        "click:#pay", "eval:fetch('/quit', {method: 'POST'}).then(r => r.status)", "close"],
        command=["app.py", str(port)])

    (click,) = labelled(traces, "Click button “Pay”")
    (served,) = labelled(traces, "POST /api/pay")
    assert click["kind"] == "browser" and served["kind"] == "request"
    assert served["label"] == "POST /api/pay 200" or served.get("status") == 200
    # What the viewer needs to jump from the click to the server's work.
    assert [(f["method"], f["path"]) for f in click["fetches"]] == [("POST", "/api/pay")]
    assert click["started"] <= served["started"] <= click["started"] + 20000
    assert returned(served, "pay")


@pytest.mark.skipif(node_version() < 18, reason="needs Node 18")
def test_a_components_setup_keeps_its_name():
    script = """
const { instrument } = require(process.argv[1]);
const code = "const c = { setup(props) { const items = []; return items; } };";
const locate = (node) => (node.type === "VariableDeclaration" && node.start > 20 ? { file: "/p/App.vue", line: 2 } : null);
process.stdout.write(instrument(code, "", "script", { locate }));
"""
    rewriter = os.path.join(ROOT, "pyflowlens", "languages", "node", "instrument.cjs")
    done = subprocess.run(["node", "-e", script, rewriter], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    assert '__pyfl.module("/p/App.vue","setup")' in done.stdout
