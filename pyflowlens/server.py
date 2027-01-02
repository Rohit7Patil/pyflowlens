"""The viewer: a tiny web server on this computer only, plus HTML export."""
import json
import os
import socketserver
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .tracer import SKIP_DIRS

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
TYPES = {"index.html": "text/html", "app.js": "text/javascript", "style.css": "text/css"}
LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]"}


SOURCES = (".py", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx", ".vue", ".svelte",
           ".java", ".c", ".h", ".cpp", ".cc", ".cxx", ".hpp", ".rs", ".go", ".rb", ".php", ".cs")
NOT_SOURCE = SKIP_DIRS | {"target", "build", "dist", "vendor", "coverage"}


def project_files(root, limit=2000, max_folders=5000):
    out = []
    for seen, (folder, dirs, files) in enumerate(os.walk(root)):
        if seen >= max_folders:
            break
        if os.path.basename(folder) == "storage" and "framework" in dirs:
            dirs.remove("framework")        # Laravel's generated PHP
        dirs[:] = sorted(d for d in dirs if d not in NOT_SOURCE and not d.startswith(".")
                         and not os.path.exists(os.path.join(folder, d, "pyvenv.cfg")))
        for name in sorted(files):
            if name.endswith(SOURCES):
                out.append(os.path.relpath(os.path.join(folder, name), root).replace(os.sep, "/"))
                if len(out) >= limit:
                    return out
    return out


def listed_files(tracer):
    """Scan once; files that run later are added by the viewer anyway."""
    if tracer.file_list is None:
        tracer.file_list = project_files(tracer.root)
    return tracer.file_list


def session_data(tracer):
    return {"run": tracer.run_id, "project": os.path.basename(tracer.root),
            "projectFiles": listed_files(tracer),
            "traces": [t.summary() for t in tracer.traces]}


def file_data(info):
    return {k: info[k] for k in ("source", "notes", "functions", "stmt")}


def make_handler(tracer):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            sys.settrace(None)          # never record the viewer itself
            super().setup()

        def log_message(self, *args):
            pass

        def reply(self, body, content_type="application/json", status=200):
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            # Refuse other host names so a web page cannot read traces via DNS tricks.
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            if host not in LOCAL_HOSTS:
                return self.reply('{"error":"forbidden"}', status=403)
            url = urlparse(self.path)
            name = url.path.lstrip("/") or "index.html"
            if name in TYPES:
                with open(os.path.join(STATIC, name), encoding="utf-8") as fh:
                    return self.reply(fh.read(), TYPES[name])
            body = None
            if url.path == "/api/session":
                listed_files(tracer)            # slow part, done outside the lock
            with tracer.lock:
                if url.path == "/api/session":
                    body = json.dumps(session_data(tracer))
                elif url.path.startswith("/api/trace/"):
                    wanted = url.path.rsplit("/", 1)[-1]
                    for trace in tracer.traces:
                        if str(trace.id) == wanted:
                            body = json.dumps(trace.full())
                elif url.path == "/api/file":
                    path = parse_qs(url.query).get("path", [""])[0]
                    info = tracer.files.get(path)       # recorded files only
                    if info is not None:
                        body = json.dumps(file_data(info))
            if body is None:
                return self.reply('{"error":"not found"}', status=404)
            self.reply(body)

    return Handler


class ViewerServer(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows, "reuse" would let two viewers share one port without any error.
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        # HTTPServer looks up the machine's host name here, which can take many
        # seconds on some computers (macOS especially). We never use the name.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def start(tracer, port):
    for candidate in [port] + list(range(port + 1, port + 20)):
        try:
            server = ViewerServer(("127.0.0.1", candidate), make_handler(tracer))
            break
        except OSError:
            continue
    else:
        raise SystemExit(f"pyflowlens: no free port near {port}")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def export_html(tracer, path):
    """Write one self-contained HTML file that replays everything recorded."""
    def read(name):
        with open(os.path.join(STATIC, name), encoding="utf-8") as fh:
            return fh.read()

    with tracer.lock:
        data = {"session": session_data(tracer),
                "traces": {str(t.id): t.full() for t in tracer.traces},
                "files": {name: file_data(info) for name, info in tracer.files.items()}}
        blob = json.dumps(data).replace("<", "\\u003c")
    html = read("index.html")
    html = html.replace('<link rel="stylesheet" href="style.css">',
                        "<style>\n" + read("style.css") + "\n</style>")
    html = html.replace('<script src="app.js"></script>',
                        "<script>window.PYFLOWLENS_DATA=" + blob + "</script>\n<script>\n"
                        + read("app.js") + "\n</script>")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(html)
