"""pyproject.toml settings the code relies on: the version and the import bans."""

# Standard library
import subprocess
import sys
import tomllib
from pathlib import Path

# Third party
import pytest

# Internal
from app import __version__

ROOT = Path(__file__).resolve().parents[1]
HTTPX = "import httpx\n\nprint(httpx.get)\n"
HTTPX_FROM = "from httpx import Client\n\nprint(Client)\n"
SQLITE = "import sqlite3\n\nprint(sqlite3.connect)\n"


def test_package_version_matches_pyproject() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert __version__ == project["version"]
    assert __version__ != project["version"] + ".1"


def ruff(source: str, filename: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "ruff", "check", "--no-cache", "--stdin-filename", filename, "-"],
        cwd=ROOT,
        input=source,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize(
    ("source", "filename"),
    [
        (HTTPX, "app/services/nhentai/gallery.py"),
        (HTTPX_FROM, "app/cli.py"),
        (SQLITE, "app/services/nhentai/gallery.py"),
        (SQLITE, "app/cli.py"),
        (SQLITE, "migrations/env.py"),
        (SQLITE, "app/db/new_module.py"),
        (HTTPX, "app/db/new_module.py"),
    ],
)
def test_banned_imports_fail_lint_outside_their_home(source: str, filename: str) -> None:
    done = ruff(source, filename)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "TID251" in done.stdout


@pytest.mark.parametrize(
    ("source", "filename"),
    [
        (HTTPX, "app/services/nhentai/client.py"),
        (SQLITE, "app/db/adopt.py"),
        (SQLITE, "app/db/session.py"),
        (HTTPX, "tests/services/nhentai/test_x.py"),
        (SQLITE, "tests/db/test_x.py"),
    ],
)
def test_banned_imports_pass_lint_where_they_are_allowed(source: str, filename: str) -> None:
    done = ruff(source, filename)
    assert done.returncode == 0, done.stdout + done.stderr
