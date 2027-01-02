"""C# and .NET: the project is built with copies of its files that report what runs."""
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile

from . import HERE, follow, need, recorder_env
from .events import Tail

CSHARP = os.path.join(HERE, "csharp")
TOOL = "pyflowlens-rewriter.dll"


def cache_folder():
    base = os.environ.get("XDG_CACHE_HOME")
    if not base and sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
    return os.path.join(base or os.path.expanduser("~/.cache"), "pyflowlens")


def sdk_version(dotnet, folder):
    done = subprocess.run([dotnet, "--version"], capture_output=True, text=True, timeout=120, cwd=folder)
    version = done.stdout.strip()
    major = version.split(".")[0]
    if done.returncode or not major.isdigit() or int(major) < 8:
        raise SystemExit("pyflowlens: recording C# needs the .NET SDK 8 or newer"
                         + (f"; `dotnet --version` says {version}" if version else ""))
    return version


def rewriter(dotnet):
    """Build the rewriter, once for each version of pyflowlens and of the SDK."""
    cache = cache_folder()
    os.makedirs(cache, exist_ok=True)
    key = hashlib.sha256(sdk_version(dotnet, cache).encode())
    sources = ["Rewriter.cs", "Rewriter.csproj"]
    for name in sources:
        with open(os.path.join(CSHARP, name), "rb") as handle:
            key.update(handle.read())
    built = os.path.join(cache, "csharp-" + key.hexdigest()[:16])
    if os.path.isfile(os.path.join(built, TOOL)):
        return os.path.join(built, TOOL)
    print("pyflowlens: preparing the C# recorder (only the first time) …", file=sys.stderr, flush=True)
    with tempfile.TemporaryDirectory(dir=cache, ignore_cleanup_errors=True) as work:
        os.mkdir(os.path.join(work, "src"))
        for name in sources:
            shutil.copy(os.path.join(CSHARP, name), os.path.join(work, "src", name))
        done = subprocess.run([dotnet, "build", "src", "-c", "Release", "-o", "out", "-p:UseSharedCompilation=false"],
                              cwd=work, capture_output=True, text=True, errors="replace", timeout=600,
                              env={**os.environ, "MSBUILDDISABLENODEREUSE": "1"})
        if done.returncode:
            sys.stderr.write(done.stdout[-4000:])
            raise SystemExit("pyflowlens: could not prepare the C# recorder")
        shutil.rmtree(built, ignore_errors=True)
        try:
            os.rename(os.path.join(work, "out"), built)
        except OSError:
            if not os.path.isfile(os.path.join(built, TOOL)):      # not just built by another run
                raise
    return os.path.join(built, TOOL)


def dotnet_command(command):
    """The `dotnet run` or `dotnet test` command that stands for what was typed."""
    first = command[0]
    if first.lower().endswith(".cs"):
        folder = os.path.dirname(os.path.abspath(first))
        projects = [n for n in os.listdir(folder) if n.lower().endswith(".csproj")]
        target = ["--project", os.path.join(folder, projects[0])] if projects else [first]
        return ["dotnet", "run", *target, "--", *command[1:]]
    if len(command) > 1 and command[1].lower().endswith(".cs"):        # `dotnet app.cs`
        return [first, "run", *command[1:]]
    if len(command) < 2 or command[1] not in ("run", "test"):
        raise SystemExit("pyflowlens: for C#, use `dotnet run` or `dotnet test`, "
                         "so that the project can be built with the recorder")
    return command


def run(tracer, command, assembler):
    command = dotnet_command(command)
    dotnet = need(command[0], "recording C#") if not os.path.isfile(command[0]) else command[0]
    before = command[2:command.index("--")] if "--" in command else command[2:]
    for option in ("--no-build", "--no-restore"):
        if option in before:
            raise SystemExit(f"pyflowlens: leave out {option}, as the project has to be built to record it")
    tool = rewriter(dotnet)
    with tempfile.TemporaryDirectory(prefix="pyflowlens-cs-", ignore_cleanup_errors=True) as folder:
        events = os.path.join(folder, "events")
        os.mkdir(events)
        env = {**recorder_env(tracer, events),
               "PYFLOWLENS_CSHARP_TOOL": tool,
               "PYFLOWLENS_CSHARP_RUNTIME": os.path.join(CSHARP, "Runtime.cs"),
               "MSBUILDDISABLENODEREUSE": "1"}
        properties = [
            "-p:CustomAfterMicrosoftCommonTargets=" + os.path.join(CSHARP, "hook.targets"),
            # Build somewhere else, leaving the project's own bin and obj alone.
            "-p:ArtifactsPath=" + os.path.join(folder, "build"),
            "-p:TreatWarningsAsErrors=false",
            "-p:RunAnalyzers=false",
            "-p:UseSharedCompilation=false",
        ]
        tail = Tail(events, assembler)
        tail.start()
        try:
            code = follow([dotnet, command[1], *properties, *command[2:]], env)
        finally:
            tail.close()
            assembler.finish_all()
        if code and not os.listdir(events):
            print("pyflowlens: nothing ran. If the build failed, try the same command without pyflowlens: "
                  "while recording, column numbers in compiler messages are shifted.", file=sys.stderr)
        return code
