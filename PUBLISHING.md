# Publishing (for the maintainer)

## 1. After the first push

- **Actions tab:** wait for `tests` to pass on Linux, Windows and macOS.
- **Settings → Pages:** Source "Deploy from a branch", branch `main`, folder
  `/docs`. This turns on the live demo.
- **Security settings:** turn on private vulnerability reporting.

## 2. First release on PyPI (makes `pip install pyflowlens` work)

1. Create an account at pypi.org and turn on two-factor authentication.
2. Open https://pypi.org/manage/account/publishing/ and add a **pending
   publisher**:
   - PyPI project name: `pyflowlens`
   - Owner: your GitHub username
   - Repository name: `pyflowlens`
   - Workflow name: `publish.yml`
   - Environment name: `pypi`
3. On GitHub: **Releases → Draft a new release**, tag `v0.1.0`, **Publish**.
   The `publish` workflow builds the package and uploads it. No password or
   token is stored anywhere.

A pending publisher does **not** reserve the name, so release soon after step 2.

Then change the install line in `README.md` to `pip install pyflowlens`.

## Later releases

Raise `__version__` in `pyflowlens/__init__.py`, commit, and publish a new release
with a matching tag.
