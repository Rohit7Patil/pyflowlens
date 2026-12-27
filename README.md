# pyflowlens

Watch your Python project run, one step at a time, across all its files.

Start your program through pyflowlens, use it as usual, then step through what
happened in your browser: which file and function ran, which variables changed,
and a plain-English note for each step. Works with scripts, tests, Flask,
FastAPI and Django.

**[Try the live demo](https://Rohit7Patil.github.io/pyflowlens/)**, a recorded run of a small sample shop.

![pyflowlens stepping through a checkout request across three files](https://raw.githubusercontent.com/Rohit7Patil/pyflowlens/main/docs/screenshot.png)

Recording and viewing both happen on your own computer. pyflowlens sends nothing
anywhere and has no dependencies.

## Install

Needs Python 3.11 or newer. With your project's virtual environment active:

    pip install git+https://github.com/Rohit7Patil/pyflowlens

## Run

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

### Full-stack projects

Start the backend with pyflowlens and the frontend as you always do. Use your app
in the browser. Each API call appears at the top of the viewer as its own
walkthrough.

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

- **Python only.** JavaScript running in the browser is not traced.
- **Only your project's files** are recorded. Calls into libraries run normally
  and you see their results.
- **For development, not production.** Recording slows your code while it runs,
  and auto-reload is switched off. Restart pyflowlens after editing code.
- **One process.** Work done in child processes (multiprocessing, Celery or
  gunicorn workers) is not recorded.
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
- An exported report contains your source code and the values seen. Read it
  before you share it.

Please report security problems privately, through the repository's
"Security" tab, not in a public issue.

## Contributing

    pip install -e ".[test]"
    pytest

| File | Does |
|---|---|
| `pyflowlens/tracer.py` | Records calls, lines and variable changes |
| `pyflowlens/serialize.py` | Snapshots values without running your code |
| `pyflowlens/analyze.py` | Splits functions into sections and writes the notes |
| `pyflowlens/web.py` | Separates web requests |
| `pyflowlens/server.py` | Serves the viewer and exports HTML |
| `pyflowlens/static/` | The viewer |

## License

MIT. See [LICENSE](https://github.com/Rohit7Patil/pyflowlens/blob/main/LICENSE).
