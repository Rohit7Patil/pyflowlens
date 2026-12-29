"""Build (if needed) and record C, C++, Rust and Go programs with GDB."""
import json
import os
import subprocess
import sys
import tempfile

from . import follow, need, recorder_env
from .events import Tail

DRIVER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gdb_driver.py")
C_FILES = (".c",)
CPP_FILES = (".cpp", ".cc", ".cxx")


def _compile(command):
    if subprocess.run(command).returncode:
        raise SystemExit("pyflowlens: the program did not build, so there is nothing to record")


def _leading(command, endings):
    """Split `main.c util.c 5` into source files and the program's arguments."""
    count = 0
    while count < len(command) and command[count].lower().endswith(endings) \
            and os.path.isfile(command[count]):
        count += 1
    return command[:count], command[count:]


def _go(sources, flags, output):
    need("go", "building Go code")
    _compile(["go", "build", *flags, "-gcflags=all=-N -l", "-o", output, *sources])


def _cargo(command):
    """`cargo run [flags] [-- args]`: build, then find the program that was built."""
    need("cargo", "building this Rust project")
    flags, args = command[2:], []
    if "--" in flags:
        flags, args = flags[:flags.index("--")], flags[flags.index("--") + 1:]
    built = subprocess.run(["cargo", "build", *flags, "--message-format=json-render-diagnostics"],
                           stdout=subprocess.PIPE, text=True)
    if built.returncode:
        raise SystemExit("pyflowlens: the program did not build, so there is nothing to record")
    programs = []
    for row in built.stdout.splitlines():
        message = json.loads(row) if row.startswith("{") else {}
        if message.get("reason") == "compiler-artifact" and message.get("executable") \
                and "bin" in message["target"]["kind"]:
            programs.append(message["executable"])
    if len(programs) != 1:
        raise SystemExit("pyflowlens: choose which program to run with `cargo run --bin NAME`")
    return programs[0], args


def build(command, folder):
    """Return (program, arguments)."""
    output = os.path.join(folder, "program")
    first = command[0]
    tool = os.path.basename(first)
    if tool == "cargo":
        return _cargo(command)
    if tool == "go" and command[1:2] == ["run"]:
        rest, flags = command[2:], []
        while rest and rest[0].startswith("-"):
            flags.append(rest.pop(0))
        sources, args = _leading(rest, (".go",))
        if not sources:
            sources, args = rest[:1] or ["."], rest[1:]
        _go(sources, flags, output)
        return output, args
    lower = first.lower()
    if lower.endswith(C_FILES + CPP_FILES):
        sources, args = _leading(command, C_FILES + CPP_FILES)
        cpp = any(s.lower().endswith(CPP_FILES) for s in sources)
        compiler = need("g++" if cpp else "gcc", "building " + ("C++" if cpp else "C"))
        _compile([compiler, "-g", "-O0", "-o", output, *sources, "-pthread", "-lm"])
        return output, args
    if lower.endswith(".rs"):
        need("rustc", "building Rust")
        _compile(["rustc", "--edition", "2021", "-g", "-C", "opt-level=0", "-o", output, first])
        return output, command[1:]
    if lower.endswith(".go"):
        sources, args = _leading(command, (".go",))
        _go(sources, [], output)
        return output, args
    return os.path.abspath(first), command[1:]


def _ask(command):
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def printers(program):
    """GDB options that let it show Rust and Go containers readably."""
    with open(program, "rb") as handle:
        content = handle.read()
    options, extra = [], []
    if b"gdb_load_rust_pretty_printers" in content:
        sysroot = _ask(["rustc", "--print", "sysroot"])
        folder = os.path.join(sysroot, "lib", "rustlib", "etc")
        if sysroot and os.path.isdir(folder):
            options += [f"--directory={folder}", "-iex", f"add-auto-load-safe-path {folder}"]
            extra.append(folder)
    if b"runtime-gdb.py" in content:
        root = _ask(["go", "env", "GOROOT"])
        script = os.path.join(root, "src", "runtime", "runtime-gdb.py")
        if root and os.path.isfile(script):
            options += ["-iex", f"add-auto-load-safe-path {script}"]
    return options, extra


def run(tracer, command, assembler):
    if not sys.platform.startswith("linux"):
        raise SystemExit("pyflowlens: recording C, C++, Rust and Go works on Linux only "
                         "(on Windows, use WSL)")
    gdb = need("gdb", "recording compiled programs")
    with tempfile.TemporaryDirectory(prefix="pyflowlens-") as folder:
        program, args = build(list(command), folder)
        env = recorder_env(tracer, folder)
        options, extra = printers(program)
        if extra:
            env["PYTHONPATH"] = os.pathsep.join(filter(None, [*extra, env.get("PYTHONPATH")]))
        # GDB's own chatter goes to a log; descriptors 3 and 4 keep the terminal
        # for the program being recorded.
        log = os.path.join(folder, "gdb.log")
        launcher = ["/bin/sh", "-c", 'exec 3>&1 4>&2; log=$1; shift; exec "$@" >"$log" 2>&1',
                    "sh", log, gdb, "-q", "-nx", "-batch", *options, "-x", DRIVER,
                    "--args", program, *args]
        tail = Tail(folder, assembler)
        tail.start()
        try:
            code = follow(launcher, env)
        finally:
            tail.close()
        if not os.path.exists(os.path.join(folder, "started")):
            with open(log, encoding="utf-8", errors="replace") as handle:
                sys.stderr.write(handle.read()[-2000:])
            raise SystemExit("pyflowlens: GDB could not start the recorder "
                             "(it needs a GDB built with Python support)")
        return code
