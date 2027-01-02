# pyflowlens

Watch your project run, one step at a time, across all its files. Works with
Python, JavaScript and TypeScript (on the server and in the browser), C#, PHP,
Ruby, Java, C, C++, Rust and Go.

Start your program through pyflowlens, use it as usual, then step through what
happened in your browser: which file and function ran, which variables changed,
and a plain-English note for each step.

**[Try the live demo](https://Rohit7Patil.github.io/pyflowlens/)**, a recorded run of a small sample shop.

![pyflowlens stepping through a checkout request across three files](https://raw.githubusercontent.com/Rohit7Patil/pyflowlens/main/docs/screenshot.png)

Recording and viewing both happen on your own computer. pyflowlens sends nothing
anywhere and has no dependencies.

## Supported languages

| Language | You need | Runs on | Web apps |
|---|---|---|---|
| Python | Python 3.11 or newer | Linux, Windows, macOS | Each request separately (Flask, FastAPI, Django) |
| JavaScript | Node 22 or newer | Linux, Windows, macOS | Each request separately |
| TypeScript | Node 22.18 or newer | Linux, Windows, macOS | Each request separately |
| JavaScript and TypeScript in the browser | Chrome or Edge, Node 18 or newer | Linux, Windows, macOS | Each click or other action separately |
| C# | .NET SDK 8 or newer | Linux, Windows, macOS | Each request separately (ASP.NET Core) |
| PHP | PHP 8.0 or newer | Linux, Windows, macOS | Each request separately (built-in server, `artisan serve`) |
| Ruby | Ruby 3 | Linux, Windows, macOS | One long run |
| Java | JDK 17 or newer | Linux, Windows, macOS | One long run |
| C and C++ | gcc or g++, GDB | Linux (WSL on Windows) | One long run |
| Rust | rustc or cargo, GDB | Linux (WSL on Windows) | One long run |
| Go | Go, GDB | Linux (WSL on Windows) | One long run |

pyflowlens itself needs Python 3.11 or newer for every language. Other
languages, such as Kotlin, Swift and Dart, are not supported yet.

## Install

    pip install pyflowlens

For a Python project, run that with the project's virtual environment active.

## Run a Python project

Go to your project folder and put `pyflowlens run` in front of your usual command:

| You normally type | Type this instead |
|---|---|
| `python main.py` | `pyflowlens run main.py` |
| `python -m mypackage` | `pyflowlens run -m mypackage` |
| `flask --app app run` | `pyflowlens run flask --app app run` |
| `uvicorn main:app` | `pyflowlens run uvicorn main:app` |
| `python manage.py runserver` | `pyflowlens run manage.py runserver` |
| `pytest tests/test_x.py` | `pyflowlens run pytest tests/test_x.py` |

Then open http://127.0.0.1:8765 (or add `--open` after `run`).

Options go **before** your command: `--root DIR`, `--port N`, `--max-steps N`,
`--export report.html`, `--no-serve`, `--open`.

## Run other languages

Put `pyflowlens run` in front of your command, or give it source files.

| Language | Examples |
|---|---|
| JavaScript | `pyflowlens run node server.js`, `pyflowlens run npm start` |
| TypeScript | `pyflowlens run server.ts` |
| C# | `pyflowlens run dotnet run`, `pyflowlens run dotnet test`, `pyflowlens run app.cs` (SDK 10) |
| PHP | `pyflowlens run index.php`, `pyflowlens run php artisan serve` |
| Ruby | `pyflowlens run app.rb` |
| Java | `pyflowlens run Main.java`, `pyflowlens run java -jar app.jar` |
| C, C++ | `pyflowlens run main.c util.c`, `pyflowlens run ./myprogram` |
| Rust | `pyflowlens run main.rs`, `pyflowlens run cargo run` |
| Go | `pyflowlens run main.go`, `pyflowlens run go run .` |

- **C#** is recorded by building your project with copies of its files that
  report what runs. The build goes to a temporary folder, so your `bin` and `obj`
  stay as they are, and your project files are not changed. Warnings are not
  treated as errors in that build. A file that would not compile with the
  additions is left out, with a warning saying so. Use `dotnet run` or
  `dotnet test`, not `--no-build`. .NET Framework projects that `dotnet run`
  cannot start, and F# and Visual Basic, are not supported.
- **C# values** are read from the fields of your own objects and from .NET's
  collections. Your properties and methods are never called to read them, so a
  computed property isn't shown, and a lazy query shows only its type.
- **PHP web apps** are recorded on PHP's built-in server, for example
  `pyflowlens run php -S localhost:8000 -t public`, or with `php artisan serve`.
  Apache, PHP-FPM and containers you start yourself are not recorded. Start
  `artisan serve` directly, not through `composer run dev`.
- **PHP property hooks** (8.4) with a `{ ... }` body show as their own steps.
  One-line `get => ...;` hooks do not.
- **Your own build:** to record a program you built yourself, build it with
  debugging information and no optimisation (C and C++: `-g -O0`), and run
  pyflowlens from the project folder.
- **TypeScript** must be the kind Node can run directly. Enums and namespaces
  need a build step first.
- **Java** built with Maven or Gradle: build it, then run it with `java`. Compile
  with debugging information (their default) to see variables.
- **Windows and macOS:** C, C++, Rust and Go are not supported there. On Windows,
  use WSL. In a Docker container, GDB needs `--cap-add=SYS_PTRACE`.

## Record what runs in the browser

For the JavaScript your app runs in the browser, pyflowlens opens the app in its
own Chrome or Edge window. Use the app there: each page load, click and form
submission becomes its own walkthrough. Run it from your project folder.

| What to record | Type |
|---|---|
| The frontend of an app that is already running | `pyflowlens browser localhost:5173` |
| Frontend and backend together | `pyflowlens run --browser localhost:5000 flask --app app run` |
| A Python API, with the frontend already running | `pyflowlens run --browser localhost:5173 uvicorn main:app` |
| A C# web app and its pages | `pyflowlens run --browser localhost:5000 dotnet run` |

Give the address you would normally open. When the backend is recorded too (the
`run --browser` forms) and is Python, Node, PHP or ASP.NET Core, a click's
walkthrough has a **See what the server did** button, and the request it sent has
a **Sent by** button to go back.

- **Needs** Node 18 or newer, and Google Chrome or Microsoft Edge. To use another
  Chromium-based browser, set `PYFLOWLENS_BROWSER` to its path. Firefox and
  Safari are not supported.
- **Tried with** plain JavaScript, React and Vue on Vite (also with TypeScript),
  and webpack. Next.js, Angular and Svelte have not been tried.
- **Source maps:** bundled code is shown as you wrote it only if the build has
  source maps. Vite's development server does. For webpack, set
  `devtool: "eval-source-map"` if yours does not.
- **The window uses a new, empty profile**, separate from your normal browser, so
  you may have to log in again. The profile is deleted when you close the window.
- **Use that window for your app only.** To change your scripts, pyflowlens turns
  off the cache, service workers and Content Security Policy in it.
- **Not recorded:** web workers, and anything your project's files did not write.
- **React StrictMode** runs each component twice in development. You will see both.

### Full-stack projects without the browser window

Start the backend with pyflowlens and the frontend as you always do, and use your
app in any browser. With a Python, Node, PHP or ASP.NET Core backend, each API call appears at
the top of the viewer as its own walkthrough.

### Try the example

    git clone https://github.com/Rohit7Patil/pyflowlens
    cd pyflowlens
    pip install . flask
    cd examples/shop
    pyflowlens run app.py

Open the shop at http://127.0.0.1:5050 and the viewer at http://127.0.0.1:8765,
then click the shop's buttons.

## Using the viewer

- **The lines at the top** show execution moving between files. Click anywhere on
  them to jump there.
- **Step by** Line, Section or Function. A section is a block of a function: a
  loop, an `if`, or a group of lines. Put a comment above a block and it becomes
  that section's name.
- **Keys:** ← → step, space play or pause, O skip over a call, Home and End.
- **Variables** show what changed. Lists of records become tables; linked lists
  and trees (`next`, `left`, `right`, `children`) are drawn.
- **Export** with `--export report.html` to get one file you can open anywhere.

## Limits

- **The browser is recorded only** with `pyflowlens browser` or `--browser`, in
  the window that it opens.
- **Python is the most complete.** For other languages, the notes and sections
  are read from the shape of the code, so they are simpler, and code laid out
  unusually may be split oddly. Some values can't be shown, such as most Rust
  enums and structs returned from a function.
- **Only your project's files** are recorded. Calls into libraries run normally
  and you see their results.
- **C# notices the recording in small ways:** code that reads its own stack
  frames by position, or relies on how fast it runs, may behave differently.
  Code inside expression trees (such as database queries) is not stepped through.
- **PHP notices the recording in small ways:** stack traces have an extra entry,
  and the warning for a file that can't be opened (for example by `include` or
  `file_get_contents`) is worded differently.
- **For development, not production.** Recording slows your code while it runs,
  and auto-reload is switched off. Restart pyflowlens after editing code.
- **One process.** Work done in child processes (multiprocessing, Celery or
  gunicorn workers) is not recorded.
- **Compiled languages record slowly,** because GDB pauses at every line.
- **Long runs are cut off** at 4000 steps per run or request (`--max-steps`).
  Large values are shortened.
- **Explanations are built from the code's structure**, not written by AI. They
  say what a line does, not why you wrote it.

## Privacy and safety

- The viewer listens on `127.0.0.1` only. It has no password, so on a computer
  shared with other users they could read it while it runs.
- The recording window talks to pyflowlens over a private pipe, not a network
  port. What you type into a field is never used as a walkthrough's name.
- Values are hidden when their name (`password`, `token`, `api_key` and the like)
  or their shape (access tokens, private keys, passwords inside database URLs)
  looks secret. **This will not catch everything.** Secrets typed into your
  source code, printed in error messages or placed in URL paths can still show.
- For languages other than Python, values pass through a private temporary
  folder before secrets are hidden. It is deleted when pyflowlens stops.
- Recording C# also keeps a small helper program, built from pyflowlens's own
  source, in your cache folder (`~/.cache/pyflowlens`).
- An exported report contains your source code and the values seen. Read it
  before you share it.

Please report security problems privately, through the repository's
"Security" tab, not in a public issue.

## Contributing

    pip install -e ".[test]"
    pytest

Tests for a language are skipped if its tools are not installed. The browser
tests need Chrome or Edge, and Node 22.

| File | Does |
|---|---|
| `pyflowlens/tracer.py` | Records Python calls, lines and variable changes |
| `pyflowlens/languages/` | Recorders for the other languages |
| `pyflowlens/languages/browser/` | Records the JavaScript in the browser |
| `pyflowlens/languages/csharp/` | Adds the recording to C# files as they are built |
| `pyflowlens/serialize.py` | Snapshots values without running your code |
| `pyflowlens/analyze.py` | Splits functions into sections and writes the notes |
| `pyflowlens/web.py` | Separates web requests |
| `pyflowlens/server.py` | Serves the viewer and exports HTML |
| `pyflowlens/static/` | The viewer |

## License

MIT. See [LICENSE](https://github.com/Rohit7Patil/pyflowlens/blob/main/LICENSE).
Includes [acorn](https://github.com/acornjs/acorn) (MIT) to read JavaScript.
