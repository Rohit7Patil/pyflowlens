"""Record the JavaScript that runs in the browser.

A small Node program (browser/driver.cjs) opens Chrome or Edge on the app,
rewrites the project's scripts as they load and writes down what they report.
"""
import os
import subprocess
import tempfile

from .events import Assembler, Tail

DRIVER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "browser", "driver.cjs")


def address(text):
    """"localhost:5173" means "http://localhost:5173"."""
    return text if "://" in text else "http://" + text


class Browser:
    def __init__(self, tracer, url):
        from . import need, recorder_env
        node = need("node", "recording the browser")
        version = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=30).stdout
        if int(version.lstrip("v").split(".")[0] or 0) < 18:
            raise SystemExit(f"pyflowlens: recording the browser needs Node 18 or newer, not {version.strip()}")
        self.folder = tempfile.TemporaryDirectory(prefix="pyflowlens-")
        self.tail = Tail(self.folder.name, Assembler(tracer))
        self.process = subprocess.Popen([node, DRIVER, address(url)], stdin=subprocess.PIPE,
                                        env=recorder_env(tracer, self.folder.name))
        self.tail.start()
        self.closed = False

    def running(self):
        return self.process.poll() is None

    def wait(self):
        """Until the browser window is closed, or Ctrl+C."""
        try:
            while self.running():
                try:
                    self.process.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    pass
        except KeyboardInterrupt:
            pass

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.process.stdin.close()          # the driver closes the browser and stops
        except OSError:
            pass
        try:
            self.process.wait(timeout=8)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            self.process.kill()
            self.process.wait()
        self.tail.close()
        try:
            self.folder.cleanup()
        except OSError:
            pass
