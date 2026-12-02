"""Format and lint the project's Python code, notebooks included, with Ruff.

    uv run python tools/format.py          rewrite files in place
    uv run python tools/format.py --check  report only; exit 1 if anything needs fixing

Ruff runs through uvx, so the only requirement is uv. pyproject.toml sets the
style. The formatter runs twice: trailing commas added between the runs put
each argument of a call that does not fit on one line on its own line.
"""

import subprocess
import sys

ruff = ["uvx", "ruff@0.17.6"]


def run(*args):
    return subprocess.run([*ruff, *args], check=False).returncode


if "--check" in sys.argv:
    status = run("format", "--check") | run("check")
else:
    run("format")
    run("check", "--fix", "--select", "COM812", "--quiet")
    run("format")
    status = run("check")
sys.exit(status)
