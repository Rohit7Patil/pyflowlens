# pyflowlens

Watch your project run, one step at a time, across all its files. Works with
Python, JavaScript, TypeScript, PHP, Ruby, Java, C, C++, Rust and Go.

Start your program through pyflowlens, use it as usual, then step through what
happened in your browser: which file and function ran, which variables changed,
and a plain-English note for each step.

**[Try the live demo](https://Rohit7Patil.github.io/pyflowlens/)**, a recorded run of a small sample shop.

![pyflowlens stepping through a checkout request across three files](https://raw.githubusercontent.com/Rohit7Patil/pyflowlens/main/docs/screenshot.png)

Recording and viewing both happen on your own computer. pyflowlens sends nothing
anywhere and has no dependencies.

## Install

pyflowlens itself needs Python 3.11 or newer, whatever language your project is
in. For a Python project, install it with the project's virtual environment
active:

    pip install pyflowlens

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

| Language | Needs | Examples |
|---|---|---|
| JavaScript | Node 22 or newer | `pyflowlens run node server.js`, `pyflowlens run npm start` |
| TypeScript | Node 22.18 or newer | `pyflowlens run server.ts` |
| PHP | PHP 8.0 or newer | `pyflowlens run index.php`, `pyflowlens run php artisan serve` |
| Ruby | Ruby 3 | `pyflowlens run app.rb` |
| Java | JDK 17 or newer | `pyflowlens run Main.java`, `pyflowlens run java -jar app.jar` |
| C, C++ | gcc or g++, GDB, Linux | `pyflowlens run main.c util.c`, `pyflowlens run ./myprogram` |
| Rust | rustc or cargo, GDB, Linux | `pyflowlens run main.rs`, `pyflowlens run cargo run` |
| Go | Go, GDB, Linux | `pyflowlens run main.go`, `pyflowlens run go run .` |

- **Web servers:** Python, Node and PHP show each request separately. In the
  other languages a server appears as one long run.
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

### Full-stack projects

Start the backend with pyflowlens and the frontend as you always do. Use your app
in the browser. With a Python, Node or PHP backend, each API call appears at the top
of the viewer as its own walkthrough.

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

- **Code running in a browser is not traced.** JavaScript and TypeScript are
  recorded when Node runs them.
- **Python is the most complete.** For other languages, the notes and sections
  are read from the shape of the code, so they are simpler, and code laid out
  unusually may be split oddly. Some values can't be shown, such as most Rust
  enums and structs returned from a function.
- **Only your project's files** are recorded. Calls into libraries run normally
  and you see their results.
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
- Values are hidden when their name (`password`, `token`, `api_key` and the like)
  or their shape (access tokens, private keys, passwords inside database URLs)
  looks secret. **This will not catch everything.** Secrets typed into your
  source code, printed in error messages or placed in URL paths can still show.
- For languages other than Python, values pass through a private temporary
  folder before secrets are hidden. It is deleted when pyflowlens stops.
- An exported report contains your source code and the values seen. Read it
  before you share it.

Please report security problems privately, through the repository's
"Security" tab, not in a public issue.

## Contributing

    pip install -e ".[test]"
    pytest

| File | Does |
|---|---|
| `pyflowlens/tracer.py` | Records Python calls, lines and variable changes |
| `pyflowlens/languages/` | Recorders for the other languages |
| `pyflowlens/serialize.py` | Snapshots values without running your code |
| `pyflowlens/analyze.py` | Splits functions into sections and writes the notes |
| `pyflowlens/web.py` | Separates web requests |
| `pyflowlens/server.py` | Serves the viewer and exports HTML |
| `pyflowlens/static/` | The viewer |

## License

MIT. See [LICENSE](https://github.com/Rohit7Patil/pyflowlens/blob/main/LICENSE).
Includes [acorn](https://github.com/acornjs/acorn) (MIT) to read JavaScript.
