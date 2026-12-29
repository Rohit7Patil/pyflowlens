"""The recorders for languages other than Python.

Each test runs a small program of two files under pyflowlens and checks the
recording. A test is skipped when its language's tools are not installed.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap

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
    return Recording(done.stdout, trace)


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
