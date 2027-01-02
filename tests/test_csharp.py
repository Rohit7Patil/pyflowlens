"""Recording C#. Skipped when the .NET SDK is not installed."""
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
import time
import urllib.request

import pytest

from test_browser import labelled, needs_browser, record as record_browser, steps_of
from test_languages import ROOT, free_port, record, stop_with_children

from pyflowlens import languages
from pyflowlens.languages import outline

os.environ.setdefault("DOTNET_CLI_TELEMETRY_OPTOUT", "1")
os.environ.setdefault("DOTNET_NOLOGO", "1")


def sdk_major():
    if not shutil.which("dotnet"):
        return 0
    done = subprocess.run(["dotnet", "--version"], capture_output=True, text=True, timeout=120)
    major = done.stdout.split(".")[0]
    return int(major) if major.isdigit() else 0


SDK = sdk_major()
needs_dotnet = pytest.mark.skipif(SDK < 8, reason="needs the .NET SDK 8 or newer")


def project(kind="Microsoft.NET.Sdk", output="Exe", items=""):
    return f"""
        <Project Sdk="{kind}">
          <PropertyGroup>
            <OutputType>{output}</OutputType>
            <TargetFramework>net{SDK}.0</TargetFramework>
            <ImplicitUsings>enable</ImplicitUsings>
            <Nullable>enable</Nullable>
          </PropertyGroup>
          {items}
        </Project>
    """


def write(folder, files):
    for name, body in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(body).lstrip("\n"), encoding="utf-8")


def plainly(folder, *command):
    return subprocess.run(command, cwd=folder, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=300)


@needs_dotnet
def test_csharp(tmp_path):
    files = {
        "App/App.csproj": project(items='<ItemGroup><ProjectReference Include="../Lib/Lib.csproj" /></ItemGroup>'),
        "App/Program.cs": """
            var password = "hunter2";
            var cart = new Cart();
            cart.Add(3);
            cart.Add(5);
            var big = new[] { 1, 4, 9 }.Where(n => n > 3).ToList();
            try
            {
                Check.Positive(-1);
            }
            catch (ArgumentException)
            {
                Console.WriteLine($"{cart.Total()} {big.Count} {password.Length}");
            }
        """,
        "App/Cart.cs": """
            public class Cart
            {
                private readonly List<int> items = new();

                public void Add(int price) => items.Add(price);

                public int Total()
                {
                    var sum = 0;
                    foreach (var price in items)
                    {
                        sum += price;
                    }
                    return sum;
                }
            }
        """,
        "Lib/Lib.csproj": project(output="Library"),
        "Lib/Check.cs": """
            public static class Check
            {
                public static void Positive(int number)
                {
                    if (number < 0)
                    {
                        throw new ArgumentException("negative");
                    }
                }
            }
        """,
    }
    write(tmp_path, files)
    # A project that was built before must record too, and keep what it built.
    assert plainly(tmp_path, "dotnet", "build", "App").returncode == 0
    built = {p: p.read_bytes() for p in tmp_path.glob("*/bin/**/*.dll")}
    run = record(tmp_path, files, "dotnet", "run", "--project", "App")
    assert run.output.splitlines()[-1] == "8 2 7"
    assert run.files == {"App/Program.cs", "App/Cart.cs", "Lib/Check.cs"}
    assert run.returned("Cart.Total") == ["8"]
    assert run.seen("sum") == ["0", "3", "8"]
    assert run.seen("password") == ["hidden"]
    assert run.of("Cart.Add") and run.of("Where callback")
    assert [s["exc"] for s in run.of("Check.Positive") if s["ev"] == "raise"] == ["ArgumentException: negative"]
    assert built and all(path.read_bytes() == before for path, before in built.items())


@needs_dotnet
def test_csharp_runs_the_same_when_recorded(tmp_path):
    """Recording must not change what a program does, or stop it compiling."""
    files = {
        "app.csproj": project(items="<PropertyGroup><AllowUnsafeBlocks>true</AllowUnsafeBlocks>"
                                    "<TreatWarningsAsErrors>true</TreatWarningsAsErrors></PropertyGroup>"),
        "Program.cs": """
            using System.Linq.Expressions;

            var numbers = new[] { 5, 3, 8, 1 };
            ref int First(int[] all) { return ref all[0]; }
            First(numbers) += 100;

            static int Sum(ReadOnlySpan<int> all) { var t = 0; foreach (var x in all) t += x; return t; }
            Console.WriteLine(Sum(stackalloc int[] { 1, 2, 3 }));
            unsafe { fixed (int* p = numbers) { Console.WriteLine(*p); } }

            dynamic any = 4;
            int Twice(int x) => x * 2;
            Console.WriteLine(Twice(any));

            IEnumerable<int> Upto(int n) { try { for (var i = 0; i < n; i++) yield return i; } finally { Console.WriteLine("end"); } }
            Console.WriteLine(string.Join(" ", Upto(3)));

            async Task<int> Later(int x) { await Task.Delay(1); await Task.Yield(); return x + await Task.FromResult(1); }
            Console.WriteLine(await Later(4));

            string Kind(object o) => o switch { int n when n > 0 => "positive", string { Length: > 2 } s => s, _ => "other" };
            Console.WriteLine(Kind(3) + Kind("word") + Kind(2.5));

            Expression<Func<int, int>> tree = x => x + 1;
            Console.WriteLine(tree);
            var pairs = numbers.Select(x => new { x, Square = x * x }).Where(p => p.Square > 10);
            Console.WriteLine(pairs.Count());

            var box = new Box();
            box.Grow();
            Console.WriteLine($"{box.Size} {new Person("Ada", 36) with { Age = 37 }}");
            const int Late = 3;
            if (int.TryParse("12", out var parsed)) Console.WriteLine(parsed + Late); else Console.WriteLine("no");
            return 3;

            struct Box { public int Size; public void Grow() { Size++; } }
            record Person(string Name, int Age);
            static class Extra
            {
                // A constant is "assigned" before the line that declares it.
                public static uint Mask(uint value)
                {
                    value++;
                    const uint low = 0x55555555;
                    return value & low;
                }
            }
        """,
    }
    write(tmp_path, files)
    plain = plainly(tmp_path, "dotnet", "run")
    assert plain.returncode == 3, plain.stdout + plain.stderr
    run = record(tmp_path, files, "dotnet", "run", code=3)
    assert run.output == plain.stdout
    assert run.returned("Later") == ["5"]
    assert [s["ev"] for s in run.of("Upto")].count("suspend") == 3


@needs_dotnet
def test_csharp_records_a_crash(tmp_path):
    files = {"app.csproj": project(), "Program.cs": """
        var stock = 3;
        void Take(int wanted)
        {
            if (wanted > stock)
            {
                throw new InvalidOperationException("not enough");
            }
        }
        Take(5);
    """}
    write(tmp_path, files)
    plain = plainly(tmp_path, "dotnet", "run")
    assert plain.returncode != 0
    run = record(tmp_path, files, "dotnet", "run", code=plain.returncode)
    failed = {f["name"] for f in run.frames if f.get("exc")}
    assert failed == {"Take", "Program.cs (file)"}


@pytest.mark.skipif(SDK < 10, reason="running one .cs file needs the .NET SDK 10")
def test_csharp_single_file(tmp_path):
    run = record(tmp_path, {"app.cs": """
        #!/usr/bin/env dotnet
        #:property PublishAot=false

        int Square(int x) => x * x;
        Console.WriteLine(Square(int.Parse(args[0])));
    """}, "app.cs", "7")
    assert run.output == "49\n"
    assert run.returned("Square") == ["49"]


@pytest.mark.skipif(SDK < 10, reason="running one .cs file needs the .NET SDK 10")
def test_csharp_single_file_as_it_is(tmp_path):
    """With nothing switched off: such an app is set up for ahead-of-time compiling."""
    files = {"app.cs": """
        var total = Add(2, 3);
        Console.WriteLine(total);
        static int Add(int a, int b) => a + b;
    """}
    write(tmp_path, files)
    plain = plainly(tmp_path, "dotnet", "run", "app.cs")
    if plain.returncode:
        pytest.skip("the compiler packages could not be downloaded")
    run = record(tmp_path, files, "app.cs")
    assert run.output == plain.stdout
    assert run.returned("Add") == ["5"]


@needs_dotnet
def test_csharp_web_server_records_each_request(tmp_path):
    write(tmp_path, {
        "web.csproj": project("Microsoft.NET.Sdk.Web"),
        "Program.cs": """
            var app = WebApplication.CreateBuilder(args).Build();
            app.MapGet("/greet/{name}", async (string name) =>
            {
                await Task.Delay(20);
                return Results.Ok(Greeter.Greet(name));
            });
            app.Run();
        """,
        "Greeter.cs": """
            public static class Greeter
            {
                public static string Greet(string name)
                {
                    return "hello " + name;
                }
            }
        """,
    })
    web, viewer = free_port(), free_port()
    log = tmp_path / "log.txt"
    with open(log, "w") as out:
        process = subprocess.Popen(
            [sys.executable, "-m", "pyflowlens", "run", "--port", str(viewer), "dotnet", "run"],
            cwd=tmp_path, stdout=out, stderr=out,
            env={**os.environ, "PYTHONPATH": ROOT, "ASPNETCORE_URLS": f"http://127.0.0.1:{web}"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def get(url):
        deadline = time.monotonic() + 240         # the project is built first
        while True:
            try:
                with opener.open(url, timeout=10) as response:
                    return response.read().decode()
            except OSError:
                if time.monotonic() > deadline or process.poll() is not None:
                    raise AssertionError(log.read_text(errors="replace"))
                time.sleep(0.2)

    try:
        assert get(f"http://127.0.0.1:{web}/greet/Ann") == '"hello Ann"'
        assert get(f"http://127.0.0.1:{web}/greet/Bo") == '"hello Bo"'
        deadline = time.monotonic() + 30
        while True:
            traces = json.loads(get(f"http://127.0.0.1:{viewer}/api/session"))["traces"]
            done = [t for t in traces if t.get("status") == 200]
            if len(done) == 2 or time.monotonic() > deadline:
                break
            time.sleep(0.2)
        assert sorted(t["label"] for t in done) == ["GET /greet/Ann", "GET /greet/Bo"]
        assert all(set(t["files"]) == {"Program.cs", "Greeter.cs"} for t in done), done
    finally:
        stop_with_children(process)


@needs_dotnet
@needs_browser
def test_a_click_is_followed_into_csharp(tmp_path):
    write(tmp_path, {
        "web.csproj": project("Microsoft.NET.Sdk.Web"),
        "Program.cs": """
            var app = WebApplication.CreateBuilder(args).Build();
            app.UseDefaultFiles();
            app.UseStaticFiles();
            app.MapPost("/api/pay", () =>
            {
                var total = 3 + 5;
                return Results.Ok(new { total });
            });
            app.MapPost("/quit", (IHostApplicationLifetime host) => host.StopApplication());
            app.Run();
        """,
        "wwwroot/index.html": '<button id="pay">Pay</button><script src="app.js"></script>\n',
        "wwwroot/app.js": """
            async function pay() {
              await fetch("/api/pay", { method: "POST" });
            }
            document.getElementById("pay").addEventListener("click", pay);
        """,
    })
    port = free_port()
    os.environ["ASPNETCORE_URLS"] = f"http://127.0.0.1:{port}"
    try:
        traces, _, _ = record_browser(tmp_path, f"http://127.0.0.1:{port}/", [
            "click:#pay", "eval:fetch('/quit', {method: 'POST'}).then(r => r.status)", "close"],
            command=["dotnet", "run"])
    finally:
        del os.environ["ASPNETCORE_URLS"]
    (click,) = labelled(traces, "Click button “Pay”")
    (served,) = labelled(traces, "POST /api/pay")
    assert [(f["method"], f["path"]) for f in click["fetches"]] == [("POST", "/api/pay")]
    assert click["started"] <= served["started"] <= click["started"] + 20000
    assert steps_of(click, "pay") and served["files"] == ["Program.cs"]


@needs_dotnet
def test_dotnet_test(tmp_path):
    made = plainly(tmp_path, "dotnet", "new", "xunit", "-o", ".", "-n", "Sums", "--no-restore")
    if made.returncode or plainly(tmp_path, "dotnet", "restore").returncode:
        pytest.skip("the test framework could not be downloaded")
    (tmp_path / "UnitTest1.cs").unlink(missing_ok=True)
    files = {"Tests.cs": """
        public class Tests
        {
            static int Add(int a, int b) => a + b;

            [Xunit.Fact]
            public void Adds()
            {
                var sum = Add(2, 3);
                Xunit.Assert.Equal(5, sum);
            }
        }
    """}
    run = record(tmp_path, files, "dotnet", "test")
    assert run.returned("Tests.Add") == ["5"]
    assert run.of("Tests.Adds")


@pytest.mark.parametrize("command", [["dotnet", "run"], ["dotnet", "test"], ["dotnet.exe", "run"]])
def test_dotnet_is_worked_out_from_the_command(command):
    assert languages.detect(command)[0] == "csharp"


@pytest.mark.parametrize("line, sentence", [
    ("public sealed class Cart", "Defines the class `Cart`"),
    ("public async Task<IActionResult> Get(string name)", "Defines the function `Get`"),
    ("public decimal Total => items.Sum(i => i.Price);", "Defines the property `Total`"),
    ("await foreach (var item in Stream())", "Loops: `var item in Stream()`"),
    ('Console.WriteLine($"total {total}");', "Prints to the console"),
    ("lock (gate)", "Takes the lock on `gate`"),
    ("yield return item;", "Hands out `item`, then pauses here"),
    ('> 0 => "positive",', 'For `> 0`, gives `"positive"`'),
    ("select x * 2;", "Query: produces `x * 2`"),
    ("match = regex.Match(text);", "Calls `regex.Match(text)` and stores it in `match`"),
])
def test_csharp_explanations(line, sentence):
    assert outline.describe(line, "cs")[1] == sentence
