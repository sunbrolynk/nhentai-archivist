# Standard library
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

# Internal
from tests.scripts.support import SCRIPTS

HASH = "    --hash=sha256:" + "a" * 64
LOCK = f"""# generated
anyio==4.0.0 \\
{HASH}
    # via httpx
httpx==0.29.0 \\
{HASH} \\
{HASH.replace("a", "b")}
"""


class CheckLockSyncTests(unittest.TestCase):
    """check-lock-sync.py reads the requirements files next to its own scripts/ folder."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="nha-test-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "scripts").mkdir()
        shutil.copy(SCRIPTS / "check-lock-sync.py", self.root / "scripts")
        self.write("requirements.in", "httpx==0.29.0  # the HTTP client\n")
        self.write("requirements.txt", LOCK)

    def write(self, name: str, text: str):
        (self.root / name).write_text(text)

    def check(self, *args: str):
        return subprocess.run(
            [sys.executable, "-I", str(self.root / "scripts" / "check-lock-sync.py"), *args],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def assertFails(self, *messages: str):
        done = self.check()
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        for message in messages:
            self.assertIn(message, done.stderr)
        self.assertIn("locks out of step", done.stderr)

    def test_locks_in_step_with_their_inputs_pass(self):
        self.write("requirements-dev.in", "-c requirements.txt\npytest==9.2.0\n")
        self.write("requirements-dev.txt", f"pytest==9.2.0 \\\n{HASH}\n")
        done = self.check()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("2 lock(s) in step", done.stdout)
        self.assertEqual(done.stderr, "")

    def test_name_spelling_differences_still_match(self):
        self.write("requirements.in", "Typing_Extensions==4.12.0\n")
        self.write("requirements.txt", f"typing-extensions==4.12.0 \\\n{HASH}\n")
        self.assertEqual(self.check().returncode, 0)

    def test_version_drift_fails_naming_both_versions(self):
        self.write("requirements.in", "httpx==0.30.0\n")
        self.assertFails("requirements.in: httpx==0.30.0 but requirements.txt has 0.29.0")

    def test_pin_missing_from_the_lock_fails(self):
        self.write("requirements.in", "httpx==0.29.0\nalembic==1.20.1\n")
        self.assertFails("alembic==1.20.1 but requirements.txt has absent")

    def test_lock_entry_without_a_hash_fails(self):
        self.write("requirements.txt", LOCK + "idna==3.10\n    # via anyio\n")
        self.assertFails("requirements.txt: idna==3.10 has no sha256 hash")

    def test_loose_pin_in_the_input_fails(self):
        for line in ("httpx>=0.29.0", "httpx", "httpx==0.29.0; python_version>'3'"):
            with self.subTest(line=line):
                self.write("requirements.in", line + "\n")
                self.assertFails(f"requirements.in: not an exact name==version pin: {line!r}")

    def test_loose_entry_in_the_lock_fails(self):
        self.write("requirements.txt", LOCK + f"idna>=3 \\\n{HASH}\n")
        self.assertFails("requirements.txt: not an exact pin: 'idna>=3 \\\\'")

    def test_missing_lock_fails(self):
        (self.root / "requirements.txt").unlink()
        self.assertFails("requirements.in: its lock requirements.txt is missing")

    def test_no_inputs_at_all_fails(self):
        (self.root / "requirements.in").unlink()
        self.assertFails("no requirements*.in found")

    def test_one_package_at_two_versions_across_locks_fails_naming_both(self):
        self.write("requirements-dev.in", "pytest==9.2.0\n")
        self.write("requirements-dev.txt", f"anyio==4.1.0 \\\n{HASH}\npytest==9.2.0 \\\n{HASH}\n")
        self.assertFails("anyio is 4.1.0 in requirements-dev.txt but 4.0.0 in requirements.txt")
        self.write("requirements-dev.txt", f"anyio==4.0.0 \\\n{HASH}\npytest==9.2.0 \\\n{HASH}\n")
        self.assertEqual(self.check().returncode, 0)

    def test_list_prints_one_lock_per_input_sorted(self):
        for name in ("requirements-tooling.in", "requirements-dev.in", "requirements-x.in"):
            self.write(name, "")
        done = self.check("--list")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(
            done.stdout.splitlines(),
            [
                "requirements-dev.txt",
                "requirements-tooling.txt",
                "requirements-x.txt",
                "requirements.txt",
            ],
        )
        self.assertEqual(done.stderr, "")

    def test_list_with_no_inputs_fails(self):
        (self.root / "requirements.in").unlink()
        done = self.check("--list")
        self.assertEqual(done.returncode, 1)
        self.assertEqual(done.stdout, "")
        self.assertIn("no requirements*.in found", done.stderr)


if __name__ == "__main__":
    unittest.main()
