"""Throwaway git repositories for the script tests.

Every subprocess gets an environment with no inherited GIT_*, NHA_*, SKIP_* or
GITLEAKS_* variables: the suite runs inside the pre-push hook, which exports
its own, and those would point git and the gate at the real repository.
"""

# Standard library
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
ZERO_SHA = "0" * 40
_STRIPPED = ("GIT_", "NHA_", "SKIP_", "GITLEAKS_")


def clean_env(**extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(_STRIPPED)}
    # No system or user git config: a global hooksPath or signing setting would
    # change what the scripts see.
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env.update(extra)
    return env


def write_executable(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


class Repo:
    """A work repository on branch main, optionally with a local bare origin."""

    def __init__(self, test: unittest.TestCase, origin: bool = True, scripts: bool = True):
        tmp = tempfile.TemporaryDirectory(prefix="nha-test-")
        test.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.path = self.tmp / "work"
        self.env = clean_env()
        self._git_in(self.tmp, "init", "-q", "-b", "main", str(self.path))
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        if scripts:
            shutil.copytree(SCRIPTS, self.path / "scripts")
        self.write("README.md", "test repo\n")
        self.commit("initial")
        if origin:
            self.origin = self.tmp / "origin.git"
            self._git_in(self.tmp, "init", "-q", "--bare", "-b", "main", str(self.origin))
            self.git("remote", "add", "origin", str(self.origin))
            self.git("push", "-q", "-u", "origin", "main")

    def _git_in(self, cwd: Path, *args: str) -> str:
        done = subprocess.run(
            ["git", *args], cwd=cwd, env=self.env, capture_output=True, text=True, check=False
        )
        if done.returncode != 0:
            raise AssertionError(f"git {' '.join(args)} failed:\n{done.stdout}{done.stderr}")
        return done.stdout.strip()

    def git(self, *args: str) -> str:
        return self._git_in(self.path, *args)

    def write(self, rel: str, text: str) -> Path:
        path = self.path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def commit(self, message: str, files: dict[str, str] | None = None) -> str:
        for rel, text in (files or {}).items():
            self.write(rel, text)
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")

    def head(self) -> str:
        return self.git("rev-parse", "HEAD")

    def run(
        self, *cmd: str, env: dict[str, str] | None = None, stdin: str = "",
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            list(cmd),
            cwd=cwd or self.path,
            env={**self.env, **(env or {})},
            input=stdin,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
