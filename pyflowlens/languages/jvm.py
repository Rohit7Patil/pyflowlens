"""Record Java programs. A second JVM runs java/Recorder.java, which watches yours."""
import os
import re
import subprocess
import sys
import tempfile
import time

from . import follow, need, recorder_env
from .events import Tail

RECORDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "java", "Recorder.java")


def prepare(command, folder):
    """Return the arguments for `java`, compiling first if given source files."""
    count = 0
    while count < len(command) and command[count].endswith(".java") and os.path.isfile(command[count]):
        count += 1
    if not count:
        return command
    files, args = command[:count], command[count:]
    javac = need("javac", "compiling Java (install a JDK)")
    with open(files[0], encoding="utf-8", errors="replace") as handle:
        found = re.search(r"^\s*package\s+([\w.]+)\s*;", handle.read(), re.M)
    package = found.group(1) if found else ""
    base = os.path.dirname(os.path.abspath(files[0]))
    parts = package.split(".") if package else []
    if parts and base.split(os.sep)[-len(parts):] == parts:
        base = os.sep.join(base.split(os.sep)[:-len(parts)])
    classes = os.path.join(folder, "classes")
    if subprocess.run([javac, "-g", "-d", classes, "-sourcepath", base, *files]).returncode:
        raise SystemExit("pyflowlens: the program did not build, so there is nothing to record")
    name = os.path.splitext(os.path.basename(files[0]))[0]
    return ["-cp", classes, f"{package}.{name}" if package else name, *args]


def run(tracer, command, assembler):
    java = need("java", "recording Java")
    with tempfile.TemporaryDirectory(prefix="pyflowlens-") as folder:
        program = prepare(list(command), folder)
        env = recorder_env(tracer, folder)
        log_path, port_file = os.path.join(folder, "recorder.log"), os.path.join(folder, "port")
        with open(log_path, "w", encoding="utf-8") as log:
            # Its own session, so Ctrl+C reaches your program and not the recorder.
            recorder = subprocess.Popen(
                [java, "--add-modules", "jdk.jdi", RECORDER, folder], env=env,
                stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)

        def report(everything=False):
            with open(log_path, encoding="utf-8", errors="replace") as handle:
                for row in handle:
                    if everything or row.startswith("pyflowlens:"):
                        sys.stderr.write(row)

        try:
            deadline = time.monotonic() + 60
            while not os.path.exists(port_file):
                if recorder.poll() is not None or time.monotonic() > deadline:
                    report(everything=True)
                    raise SystemExit("pyflowlens: the Java recorder did not start (it needs JDK 17+)")
                time.sleep(0.05)
            with open(port_file) as handle:
                port = int(handle.read())
            agent = f"-agentlib:jdwp=transport=dt_socket,server=n,suspend=y,address=127.0.0.1:{port}"
            tail = Tail(folder, assembler)
            tail.start()
            try:
                return follow([java, agent, *program], env)
            finally:
                try:
                    recorder.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    recorder.kill()
                tail.close()
        finally:
            if recorder.poll() is None:
                recorder.kill()
                recorder.wait()
            report()
