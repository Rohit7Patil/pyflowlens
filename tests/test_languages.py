"""The recorders for languages other than Python.

Each test runs a small program of two files under pyflowlens and checks the
recording. A test is skipped when its language's tools are not installed.
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import textwrap
import time
import urllib.request

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from pyflowlens import languages                  # noqa: E402
from pyflowlens.languages import outline          # noqa: E402


def needs(*programs, linux=False):
    missing = [p for p in programs if not shutil.which(p)]
    if linux and not sys.platform.startswith("linux"):
        return pytest.mark.skip(reason="compiled languages are recorded on Linux only")
    return pytest.mark.skipif(bool(missing), reason=f"needs {', '.join(missing)}")


def php_version():
    if not shutil.which("php"):
        return 0
    done = subprocess.run(["php", "-r", "echo PHP_VERSION_ID;"], capture_output=True, text=True, timeout=30)
    return int(done.stdout or 0)


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def stop_with_children(process):
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True)
    else:
        process.terminate()     # pyflowlens passes this on to the program it runs
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            pass
        process.kill()          # the viewer stays up after the program ends
    process.wait(timeout=15)


def record(tmp_path, files, *command, code=0):
    """Run a program under pyflowlens and return what was recorded."""
    for name, body in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(body).lstrip("\n"), encoding="utf-8")
    done = subprocess.run(
        [sys.executable, "-m", "pyflowlens", "run", "--no-serve", "--export", "out.html", *command],
        cwd=tmp_path, env={**os.environ, "PYTHONPATH": ROOT}, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=300)
    assert done.returncode == code, done.stderr
    assert "recording problem" not in done.stderr, done.stderr
    html = (tmp_path / "out.html").read_text(encoding="utf-8")
    data = json.loads(re.search(r"window\.PYFLOWLENS_DATA=(.*?)</script>", html, re.S).group(1))
    (trace,) = data["traces"].values()
    recording = Recording(done.stdout, trace)
    recording.stderr = done.stderr
    return recording


class Recording:
    def __init__(self, output, trace):
        self.output = output
        self.frames = trace["frames"]
        self.steps = trace["stepList"]
        self.files = {f["file"].replace("\\", "/") for f in self.frames}

    def of(self, name):
        ids = {f["id"] for f in self.frames if f["name"] == name}
        assert ids, f"{name} was not recorded, only {sorted({f['name'] for f in self.frames})}"
        return [s for s in self.steps if s["f"] in ids]

    def returned(self, name):
        return [s["value"].get("v") for s in self.of(name) if s["ev"] == "return" and "value" in s]

    def seen(self, variable):
        return [s["set"][variable].get("v") for s in self.steps if variable in s.get("set", {})]

    def errors(self):
        return [s["exc"] for s in self.steps if "exc" in s]


@needs("node")
def test_javascript(tmp_path):
    run = record(tmp_path, {
        "cart.js": """
            function total(items) {
              let sum = 0;
              for (const price of items) {
                sum += price;
              }
              return sum;
            }
            module.exports = { total };
        """,
        "main.js": """
            const { total } = require("./cart");

            function main() {
              const password = "hunter2";
              const answer = total([3, 5]);
              console.log(answer, password.length);
            }
            main();
        """}, "node", "main.js")
    assert run.output == "8 7\n"
    assert run.files == {"main.js", "cart.js"}
    assert run.returned("total") == ["8"]
    assert run.seen("sum") == ["0", "3", "8"]
    assert run.seen("password") == ["hidden"]


@needs("ruby")
def test_ruby(tmp_path):
    run = record(tmp_path, {
        "cart.rb": """
            def total(items)
              sum = 0
              items.each do |price|
                sum += price
              end
              sum
            end
        """,
        "main.rb": """
            require_relative "cart"
            password = "hunter2"
            puts total([3, 5]) + password.length
        """}, "main.rb")
    assert run.output == "15\n"
    assert run.files == {"main.rb", "cart.rb"}
    assert run.returned("total") == ["8"]
    assert run.seen("password") == ["hidden"]


@needs("java", "javac")
def test_java(tmp_path):
    run = record(tmp_path, {
        "Cart.java": """
            import java.util.List;

            public class Cart {
                static int total(List<Integer> items) {
                    int sum = 0;
                    for (int price : items) {
                        sum += price;
                    }
                    return sum;
                }
            }
        """,
        "Main.java": """
            import java.util.List;

            public class Main {
                public static void main(String[] args) {
                    String password = "hunter2";
                    System.out.println(Cart.total(List.of(3, 5)) + password.length());
                    Object nothing = null;
                    nothing.hashCode();
                }
            }
        """}, "Main.java", code=1)
    assert run.output == "15\n"
    assert run.files == {"Main.java", "Cart.java"}
    assert run.returned("Cart.total") == ["8"]
    assert run.seen("sum") == ["0", "3", "8"]
    assert run.seen("password") == ["hidden"]
    assert any("NullPointerException" in error for error in run.errors())


@needs("php")
def test_php(tmp_path):
    run = record(tmp_path, {
        "src/Cart.php": """
            <?php
            class Cart
            {
                private array $items = [];

                public function add(int $price): void
                {
                    $this->items[] = $price;
                }

                public function total(): int
                {
                    $sum = 0;
                    foreach ($this->items as $price) {
                        $sum += $price;
                    }
                    return $sum;
                }
            }
        """,
        "main.php": """
            <?php
            require __DIR__ . '/src/Cart.php';

            function numbers() { yield 1; yield 2; }

            $password = 'hunter2';
            $cart = new Cart();
            $cart->add(3);
            $cart->add(5);
            $count = 0;
            foreach (numbers() as $n) {
                $count += $n;
            }
            try {
                throw new InvalidArgumentException('negative price');
            } catch (InvalidArgumentException $error) {
                echo $cart->total(), " ", $count, " ", strlen($password), "\\n";
            }
        """}, "main.php")
    assert run.output == "8 3 7\n"
    assert run.files == {"main.php", "src/Cart.php"}
    assert run.returned("Cart::total") == ["8"]
    assert run.seen("$sum") == ["0", "3", "8"]
    assert run.seen("$password") == ["hidden"]
    assert [s["ev"] for s in run.of("numbers")].count("suspend") == 2


@needs("php")
def test_php_runs_the_same_when_recorded(tmp_path):
    """Recording must not change what a program does, down to the small things."""
    files = {
        "main.php": """
            <?php
            declare(strict_types=1);

            class Box {
                public function unbound(): Closure { return function () { return 'free'; }; }
                public function keywords(): array { return ['list' => 1]; }
                public function default(): string { return 'named like a keyword'; }
            }
            function args(int $a, int $b = 2): array { return get_defined_vars(); }
            function &shared(array &$list) { return $list[0]; }

            $broken = json_decode('{');
            $copy = 1;
            echo json_last_error_msg(), "\\n";
            preg_match('/(/', '') === false;
            $copy = 2;
            echo preg_last_error(), "\\n";
            var_dump(new Box());
            echo implode(',', array_keys(args(1))), "\\n";
            $free = Closure::bind((new Box())->unbound(), null, null);
            echo $free(), " ", (new Box())->default(), "\\n";
            $list = [1];
            $first = &shared($list);
            $first = 9;
            echo $list[0], "\\n";
            switch ($copy) {
                case 1: echo "one"; break;
                case 2:
                    echo "two\\n";
                    break;
                default: echo "many";
            }
            $i = 0;
            do $i++; while ($i < 3);
            if ($i > 2) echo "braceless $i\\n"; else echo "no\\n";
            for ($j = 0; $j < 2; $j++): echo $j; endfor;
            echo "\\n", match (true) { $i > 1 => "big", default => "small" }, "\\n";
            set_error_handler(function (int $level, string $message, string $file, int $line) {
                echo basename($file), ":$line $message\\n";
            });
            unlink('missing');
            restore_error_handler();
            @rmdir('missing');
            echo error_get_last()['message'], "\\n";
            set_exception_handler(function (Throwable $error) {
                echo "handled ", $error->getMessage(), "\\n";
            });
            throw new RuntimeException('once');
        """,
    }
    run = record(tmp_path, files, "main.php")
    plain = subprocess.run(["php", "main.php"], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert run.output == plain.stdout
    assert "handled once" in run.output


@pytest.mark.skipif(php_version() < 80400, reason="property hooks need PHP 8.4")
def test_php_property_hooks(tmp_path):
    run = record(tmp_path, {"main.php": """
        <?php
        class Person
        {
            public string $name = '' {
                get => ucfirst($this->name);
                set(string $value) {
                    $clean = trim($value);
                    $this->name = $clean;
                }
            }
            public array $tags = [] {
                &get {
                    return $this->tags;
                }
            }
        }

        $person = new Person();
        $person->name = ' asha ';
        $person->tags[] = 'new';
        echo $person->name, " ", implode(',', $person->tags), "\\n";
    """}, "main.php")
    # Returning from "&get" must still hand back the property itself, not a copy.
    assert run.output == "Asha new\n"
    assert run.seen("$clean") == ['"asha"']
    assert run.of("Person::$name::set") and run.of("Person::$tags::get")


@needs("php")
def test_php_web_server_records_each_request(tmp_path):
    (tmp_path / "public").mkdir()
    (tmp_path / "public" / "index.php").write_text(textwrap.dedent("""\
        <?php
        function greet(string $name): string
        {
            return "hello $name";
        }
        echo greet($_GET['name'] ?? 'there');
    """), encoding="utf-8")
    web, viewer = free_port(), free_port()
    process = subprocess.Popen(
        [sys.executable, "-m", "pyflowlens", "run", "--port", str(viewer),
         "php", "-S", f"127.0.0.1:{web}", "-t", "public"],
        cwd=tmp_path, env={**os.environ, "PYTHONPATH": ROOT},
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def get(url):
        deadline = time.monotonic() + 30
        while True:
            try:
                with opener.open(url, timeout=10) as response:
                    return response.read().decode()
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.1)

    try:
        assert get(f"http://127.0.0.1:{web}/?name=Ann") == "hello Ann"
        assert get(f"http://127.0.0.1:{web}/") == "hello there"
        deadline = time.monotonic() + 30
        while True:
            traces = json.loads(get(f"http://127.0.0.1:{viewer}/api/session"))["traces"]
            done = [t for t in traces if t.get("status") == 200]
            if len(done) == 2 or time.monotonic() > deadline:
                break
            time.sleep(0.1)
        assert sorted(t["label"] for t in done) == ["GET /", "GET /?name=Ann"]
    finally:
        stop_with_children(process)


@needs("gcc", "gdb", linux=True)
def test_c(tmp_path):
    run = record(tmp_path, {
        "cart.c": """
            int total(const int *items, int count) {
                int sum = 0;
                for (int i = 0; i < count; i++) {
                    sum += items[i];
                }
                return sum;
            }
        """,
        "main.c": """
            #include <stdio.h>
            int total(const int *items, int count);

            int main(int argc, char **argv) {
                int items[2] = {3, 5};
                int answer = total(items, 2);
                printf("%d %s\\n", answer, argv[1]);
                return 3;
            }
        """}, "main.c", "cart.c", "two words", code=3)
    assert run.output == "8 two words\n"
    assert run.files == {"main.c", "cart.c"}
    assert run.returned("total") == ["8"]
    assert run.seen("sum") == ["0", "3", "8"]


@needs("g++", "gdb", linux=True)
def test_cpp_exceptions_and_lambdas(tmp_path):
    run = record(tmp_path, {
        "main.cpp": """
            #include <algorithm>
            #include <iostream>
            #include <stdexcept>
            #include <vector>

            int checked(int price) {
                if (price < 0) {
                    throw std::invalid_argument("negative price");
                }
                return price;
            }

            int main() {
                std::vector<int> prices = {3, 9};
                std::sort(prices.begin(), prices.end(), [](int a, int b) { return a > b; });
                try {
                    checked(-1);
                } catch (const std::invalid_argument &error) {
                    std::cout << prices[0] << std::endl;
                }
            }
        """}, "main.cpp")
    assert run.output == "9\n"
    assert run.returned("main lambda")
    assert "std::invalid_argument: negative price" in run.errors()


@needs("rustc", "gdb", linux=True)
def test_rust(tmp_path):
    run = record(tmp_path, {
        "cart.rs": """
            pub fn total(items: &[u32]) -> u32 {
                let mut sum = 0;
                for price in items {
                    sum += price;
                }
                sum
            }
        """,
        "main.rs": """
            mod cart;

            fn main() {
                let items = vec![3, 5];
                println!("{}", cart::total(&items));
                let index = items.len() + 1;
                println!("{}", items[index]);
            }
        """}, "main.rs", code=101)
    assert run.output == "8\n"
    assert run.files == {"main.rs", "cart.rs"}
    assert run.returned("total") == ["8"]
    assert "a panic" in run.errors()


@needs("go", "gdb", linux=True)
def test_go(tmp_path):
    run = record(tmp_path, {
        "go.mod": "module shop\n\ngo 1.21\n",
        "cart.go": """
            package main

            func total(items []int) int {
            	sum := 0
            	for _, price := range items {
            		sum += price
            	}
            	return sum
            }
        """,
        "main.go": """
            package main

            import "fmt"

            func divide(a, b int) (result int) {
            	defer func() {
            		if recover() != nil {
            			result = -1
            		}
            	}()
            	result = a / b
            	return
            }

            func main() {
            	fmt.Println(total([]int{3, 5}), divide(1, 0))
            }
        """}, "go", "run", ".")
    assert run.output == "8 -1\n"
    assert run.files == {"main.go", "cart.go"}
    assert run.returned("total") == ["8"]
    assert run.returned("divide") == ["-1"]


@pytest.mark.parametrize("command, language", [
    (["python", "app.py"], "python"),
    (["npm", "start"], "node"),
    (["rails", "server"], "ruby"),
    (["java", "-jar", "app.jar"], "java"),
    (["go", "run", "."], "native"),
    (["cargo", "run"], "native"),
    (["php", "-S", "localhost:8000"], "php"),
    (["php8.3", "artisan", "serve"], "php"),
    (["composer", "test"], "php"),
])
def test_the_language_is_worked_out_from_the_command(command, language):
    assert languages.detect(command)[0] == language


@pytest.mark.parametrize("line, sentence", [
    ("std::vector<int> prices = {3, 9};", "Works out `{3, 9}` and stores it in `prices`"),
    ("let (a, b) = pair();", "Calls `pair()` and stores it in `(a, b)`"),
    ("defer wg.Done()", "Schedules `wg.Done()` to run when this function ends"),
    ("out <- n * 2", "Sends `n * 2` to the channel `out`"),
    ("head = head->next;", "Works out `head->next` and stores it in `head`"),
    ("with_log do", "Calls `with_log` with a block"),
    ("$this->items[] = $item;", "Appends `$item` to `$this->items`"),
    ("$name ??= 'anon';", "Sets `$name` to `'anon'` if it has no value"),
    ("} elseif ($total > 100) {", "Otherwise, checks whether `$total > 100`"),
    ("require_once __DIR__ . '/cart.php';", "Loads `__DIR__ . '/cart.php'`"),
])
def test_explanations(line, sentence):
    assert outline.describe(line)[1] == sentence


@pytest.mark.parametrize("name", ["main.cpp", "missing.js", "src/app.py"])
def test_a_missing_file_gets_a_plain_message(tmp_path, name):
    done = subprocess.run(
        [sys.executable, "-m", "pyflowlens", "run", "--no-serve", name],
        cwd=tmp_path, env={**os.environ, "PYTHONPATH": ROOT}, capture_output=True, text=True,
        timeout=60)
    assert done.returncode == 1
    assert f"no file or module called {name!r}" in done.stderr
    assert "Traceback" not in done.stderr


@needs("node")
def test_javascript_installed_on_another_windows_drive():
    script = """
        const path = require("path");
        const { within } = require(process.argv[1]);
        const check = (a, b) => within(a, b, path.win32);
        console.log(JSON.stringify([
          check("D:\\\\tools\\\\pyflowlens", "C:\\\\work\\\\main.js"),
          check("C:\\\\work", "C:\\\\work\\\\src\\\\main.js"),
          check("C:\\\\work", "C:\\\\other\\\\main.js"),
          check("C:\\\\work", "C:\\\\work\\\\..hidden.js"),
        ]));
    """
    helper = os.path.join(ROOT, "pyflowlens", "languages", "node", "instrument.cjs")
    done = subprocess.run(["node", "-e", script, helper], capture_output=True, text=True, timeout=60)
    assert json.loads(done.stdout) == [None, "src\\main.js", None, "..hidden.js"], done.stderr


def layout(entry, **files):
    """A small program that prints 42, written out as file names and contents."""
    names = {key.replace("_dot_", "."): body for key, body in files.items()}
    return pytest.param(entry, names, id=f"{entry} {'+'.join(sorted(names))}")


TYPED = "(x: number): number"
NODE_LAYOUTS = [
    layout("main.ts", main_dot_ts=f"const double = {TYPED} => x * 2;\nconsole.log(double(21));\n"),
    layout("main.ts", main_dot_ts='import { f } from "./lib.ts";\nconsole.log(f(21));\n',
           lib_dot_ts=f"export function f{TYPED} {{\n  return x * 2;\n}}\n"),
    layout("main.ts", package_dot_json='{"type": "commonjs"}',
           main_dot_ts='const { f } = require("./lib.ts");\nconsole.log(f(21));\n',
           lib_dot_ts=f"function f{TYPED} {{\n  return x * 2;\n}}\nmodule.exports = {{ f }};\n"),
    layout("main.cts", main_dot_cts='const { f } = require("./lib.cts");\nconsole.log(f(21));\n',
           lib_dot_cts=f"function f{TYPED} {{\n  return x * 2;\n}}\nmodule.exports = {{ f }};\n"),
    layout("main.js", main_dot_js='import { f } from "./lib.js";\nconsole.log(f(21));\n',
           lib_dot_js="export function f(x) {\n  return x * 2;\n}\n"),
    layout("main.js", main_dot_js='const { f } = require("./lib.mjs");\nconsole.log(f(21));\n',
           lib_dot_mjs="export function f(x) {\n  return x * 2;\n}\n"),
    layout("main.js", main_dot_js='const { f } = require("./lib.ts");\nconsole.log(f(21));\n',
           lib_dot_ts=f"export function f{TYPED} {{\n  return x * 2;\n}}\n"),
    layout("main.js", main_dot_js="const f = (x) => x * 2;\n"
           "await new Promise((done) => setTimeout(done, 5));\nconsole.log(f(21));\n"),
]


def node_version():
    done = subprocess.run(["node", "--version"], capture_output=True, text=True)
    return tuple(int(n) for n in done.stdout.strip().lstrip("v").split("."))


@needs("node")
@pytest.mark.parametrize("entry, files", NODE_LAYOUTS)
def test_every_way_node_loads_a_file(tmp_path, entry, files):
    if any(name.endswith("ts") for name in files) and node_version() < (22, 18):
        pytest.skip("this Node cannot run TypeScript by itself")
    run = record(tmp_path, files, "node", entry)
    assert run.output == "42\n"
    assert run.files == set(files) - {"package.json"}
    # Node must not say anything it would not have said anyway.
    plain = subprocess.run(["node", entry], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    unnumbered = lambda text: re.sub(r"\(node:\d+\)", "", text)
    ours = [line for line in unnumbered(run.stderr).splitlines() if not line.startswith("pyflowlens: saved")]
    assert ours == unnumbered(plain.stderr).splitlines()
