"""PHP: every PHP process loads the recorder through an extra .ini folder."""
import os
import subprocess
import sys

from . import HERE, need

PHP = os.path.join(HERE, "php")
# Options of the php command that take the next word as their value.
WITH_VALUE = {"-S", "-t", "-d", "-c"}


def _option(args, name, default):
    for i, arg in enumerate(args):
        if arg.startswith(name + "="):
            return arg.split("=", 1)[1]
        if arg == name and i + 1 < len(args):
            return args[i + 1]
    return default


def server(command):
    """Put our router in front of PHP's built-in server.

    Returns (command, the project's own router, folder to start in), or None when
    the command does not start a server.
    """
    ours = os.path.join(PHP, "router.php")
    if len(command) > 2 and os.path.basename(command[1]) == "artisan" and command[2] == "serve":
        # `artisan serve` starts its own `php -S`, out of reach, so start it for it.
        folder = os.path.dirname(os.path.abspath(command[1]))
        public = os.path.join(folder, "public")
        routers = [os.path.join(folder, "server.php"), os.path.join(
            folder, "vendor", "laravel", "framework", "src", "Illuminate", "Foundation",
            "resources", "server.php")]
        router = next((path for path in routers if os.path.isfile(path)), None)
        if router and os.path.isdir(public):
            address = "{}:{}".format(_option(command[3:], "--host", "127.0.0.1"),
                                     _option(command[3:], "--port", "8000"))
            return [command[0], "-S", address, "-t", public, ours], router, public
        return None
    if not any(arg.startswith("-S") for arg in command[1:]):
        return None
    i = 1
    while i < len(command):
        if command[i] in WITH_VALUE:
            i += 2
        elif command[i].startswith("-"):
            i += 1
        else:                                   # the first plain word is the router
            router = os.path.abspath(command[i])
            return [*command[:i], ours, *command[i + 1:]], router, None
    return [*command, ours], "", None


def _ask(php):
    """The PHP version and any auto_prepend_file already configured."""
    code = 'echo PHP_VERSION_ID, "\\n", (int) class_exists("PhpToken"), "\\n", ini_get("auto_prepend_file");'
    done = subprocess.run([php, "-r", code], capture_output=True, text=True, timeout=60)
    lines = done.stdout.split("\n")
    if done.returncode or len(lines) < 3 or not lines[0].isdigit():
        raise SystemExit(f"pyflowlens: could not run PHP\n{done.stderr or done.stdout}".rstrip())
    return int(lines[0]), lines[1] == "1", lines[2].strip()


def prepare(command, env, folder):
    """Set up `env` for recording. Returns (command, folder to start in)."""
    name = os.path.basename(command[0]).lower()
    php = command[0] if name.startswith("php") and not name.startswith("phpunit") else need(
        "php", "recording PHP")
    version, tokenizer, prepend = _ask(php)
    if version < 80000 or not tokenizer:
        raise SystemExit("pyflowlens: recording PHP needs PHP 8.0 or newer with the tokenizer extension")
    ini = os.path.join(folder, "zz-pyflowlens.ini")
    ours = os.path.join(PHP, "prepend.php").replace("\\", "/")
    with open(ini, "w", encoding="utf-8") as handle:
        handle.write(f'auto_prepend_file="{ours}"\nopcache.enable=0\nopcache.enable_cli=0\n')
    # An empty entry stands for PHP's usual folder of .ini files.
    env["PHP_INI_SCAN_DIR"] = env.get("PHP_INI_SCAN_DIR", "") + os.pathsep + folder
    if prepend:
        env["PYFLOWLENS_PREPEND"] = prepend
    env.pop("PYFLOWLENS_ROUTER", None)
    found = server(command)
    if found is None:
        return command, None
    command, router, start_in = found
    env["PYFLOWLENS_ROUTER"] = router
    print("pyflowlens: each request to PHP is recorded separately", file=sys.stderr)
    return command, start_in
