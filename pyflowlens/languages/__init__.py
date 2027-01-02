"""Recording programs that are not Python.

`detect` works out the language from the command, `run` records it.
"""
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile

from .events import Assembler, Tail

HERE = os.path.dirname(os.path.abspath(__file__))

NODE_TOOLS = {"node", "nodejs", "npm", "npx", "yarn", "pnpm", "nodemon"}
RUBY_TOOLS = {"ruby", "bundle", "rails", "rake", "rackup"}
PHP_TOOLS = {"composer", "phpunit", "pest"}
NODE_FILES = (".js", ".mjs", ".cjs", ".ts", ".mts", ".cts")
NATIVE_FILES = (".c", ".cpp", ".cc", ".cxx", ".rs", ".go")


def detect(command):
    """Return (language, command to run)."""
    first = command[0]
    tool = os.path.basename(first).lower()
    tool = tool[:-4] if tool.endswith((".exe", ".cmd")) else tool
    if tool in ("python", "python3", "py"):
        return "python", command
    if tool in NODE_TOOLS:
        return "node", command
    if tool in RUBY_TOOLS:
        return "ruby", command
    if tool in PHP_TOOLS or re.fullmatch(r"php(\d+(\.\d+)?)?", tool):
        return "php", command
    if tool == "java":
        return "java", command[1:]
    if tool == "dotnet":
        return "csharp", command
    if tool in ("go", "cargo") and command[1:2] == ["run"]:
        return "native", command
    if os.path.isfile(first):
        lower = first.lower()
        if lower.endswith(NODE_FILES):
            return "node", ["node", *command]
        if lower.endswith(".rb"):
            return "ruby", ["ruby", *command]
        if lower.endswith(".java"):
            return "java", command
        if lower.endswith(".cs"):
            return "csharp", command
        if lower.endswith(NATIVE_FILES):
            return "native", command
        if lower.endswith(".php"):
            return "php", ["php", *command]
        with open(first, "rb") as handle:
            head = handle.read(80)
        magic = head[:4]
        if head.startswith(b"#!") and b"php" in head.split(b"\n")[0]:     # artisan, for one
            return "php", ["php", *command]
        if magic in (b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe"):
            return "native", command
    return "python", command


def need(program, why):
    found = shutil.which(program)
    if not found:
        raise SystemExit(f"pyflowlens: {why} needs `{program}`, which is not installed")
    return found


def follow(command, env, cwd=None):
    """Run a program to the end. Stopping pyflowlens stops the program too."""
    process = subprocess.Popen(command, env=env, cwd=cwd)
    stopped = []

    def stop(number, frame):
        stopped.append(number)
        process.terminate()

    previous = signal.signal(signal.SIGTERM, stop)
    try:
        try:
            code = process.wait()
        except KeyboardInterrupt:       # Ctrl+C reaches the program as well
            try:
                code = process.wait(timeout=5)
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                process.kill()
                code = process.wait()
    finally:
        signal.signal(signal.SIGTERM, previous)
    if stopped:
        raise SystemExit(128 + signal.SIGTERM)
    if sys.platform == "win32" and code >= 1 << 31:
        code -= 1 << 32     # a crash, such as 0xE0434352: sys.exit only passes it on as negative
    return code


def recorder_env(tracer, folder):
    return {**os.environ, "PYFLOWLENS_EVENTS": folder, "PYFLOWLENS_ROOT": tracer.root,
            "PYFLOWLENS_MAX_STEPS": str(tracer.max_steps)}


def run_hooked(tracer, language, command, assembler):
    """Node, Ruby and PHP load the recorder into every process through an env variable."""
    command = [need(command[0], f"recording {language}") if not os.path.isfile(command[0])
               else command[0], *command[1:]]
    with tempfile.TemporaryDirectory(prefix="pyflowlens-") as folder:
        env = recorder_env(tracer, folder)
        start_in = None
        if language == "php":
            from . import php
            command, start_in = php.prepare(command, env, folder)
        elif language == "node":
            hook = os.path.join(HERE, "node", "register.cjs").replace("\\", "/")
            env["NODE_OPTIONS"] = f'{env.get("NODE_OPTIONS", "")} --require "{hook}"'.strip()
        else:
            # RUBYOPT is split at spaces, so give the folder separately.
            env["RUBYLIB"] = os.pathsep.join(filter(None, [os.path.join(HERE, "ruby"),
                                                           env.get("RUBYLIB")]))
            env["RUBYOPT"] = f'{env.get("RUBYOPT", "")} -rpyflowlens_recorder'.strip()
        tail = Tail(folder, assembler)
        tail.start()
        try:
            return follow(command, env, start_in)
        finally:
            tail.close()


def run(tracer, language, command):
    assembler = Assembler(tracer)
    if language in ("node", "ruby", "php"):
        return run_hooked(tracer, language, command, assembler)
    if language == "java":
        from . import jvm
        return jvm.run(tracer, command, assembler)
    if language == "csharp":
        from . import csharp
        return csharp.run(tracer, command, assembler)
    from . import native
    try:
        return native.run(tracer, command, assembler)
    finally:
        assembler.finish_all()
