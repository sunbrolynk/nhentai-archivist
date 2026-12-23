# Standard library
import unittest

# Internal
from tests.scripts.support import Repo, write_executable

# Records its arguments; FAKE_GITLEAKS_SCANNED and FAKE_GITLEAKS_EXIT shape the scan.
FAKE_GITLEAKS = """#!/usr/bin/env bash
printf '%s\\n' "$@" >> "$FAKE_TOOL_LOG"
echo "INF ${FAKE_GITLEAKS_SCANNED:-1} commits scanned."
if [[ "${FAKE_GITLEAKS_EXIT:-0}" != 0 ]]; then echo "WRN leaks found: 1"; fi
exit "${FAKE_GITLEAKS_EXIT:-0}"
"""


class CheckSecretsTests(unittest.TestCase):
    def setUp(self):
        self.repo = Repo(self)
        self.base = self.repo.head()
        self.log = self.repo.tmp / "tools.log"
        self.log.touch()
        self.gitleaks = write_executable(self.repo.path / ".tools" / "gitleaks", FAKE_GITLEAKS)
        with open(self.repo.path / ".git" / "info" / "exclude", "a") as f:
            f.write(".tools/\n")
        self.repo.git("switch", "-q", "-c", "feature")

    def scan(self, **env: str):
        return self.repo.run("bash", "scripts/check-secrets.sh",
                             env={"FAKE_TOOL_LOG": str(self.log), **env})

    def scanner_args(self) -> list[str]:
        return self.log.read_text().splitlines()

    def test_head_with_no_commits_of_its_own_passes_with_nothing_to_scan(self):
        done = self.scan()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("nothing to scan", done.stdout)
        self.assertEqual(self.scanner_args(), [])

    def test_contributed_commits_are_scanned_and_a_clean_scan_passes(self):
        self.repo.commit("one", {"a.txt": "1\n"})
        self.repo.commit("two", {"a.txt": "2\n"})
        done = self.scan()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("nothing to scan", done.stdout)
        args = self.scanner_args()
        self.assertEqual(args[0], "git")
        self.assertIn(f"--log-opts={self.base}..HEAD", args)
        self.assertIn(f"--config={self.repo.path}/.gitleaks.toml", args)
        self.assertIn("--redact", args)

    def test_a_reported_leak_fails_the_check(self):
        self.repo.commit("one", {"a.txt": "1\n"})
        done = self.scan(FAKE_GITLEAKS_EXIT="1")
        self.assertEqual(done.returncode, 1)
        self.assertIn("leaks found", done.stdout)

    def test_a_scan_that_saw_zero_commits_of_a_nonempty_range_fails(self):
        self.repo.commit("one", {"a.txt": "1\n"})
        for scanned in ("0", "none"):
            with self.subTest(scanned=scanned):
                done = self.scan(FAKE_GITLEAKS_SCANNED=scanned)
                self.assertEqual(done.returncode, 1)
                self.assertIn("the scan saw nothing, failing", done.stderr)

    def test_an_override_range_with_no_commits_fails_when_head_is_ahead(self):
        self.repo.commit("one", {"a.txt": "1\n"})
        done = self.scan(GITLEAKS_RANGE="HEAD..HEAD")
        self.assertEqual(done.returncode, 1)
        self.assertIn("nothing would be scanned, failing", done.stderr)
        self.assertEqual(self.scanner_args(), [])

    def test_an_override_range_is_what_gets_scanned(self):
        self.repo.commit("one", {"a.txt": "1\n"})
        done = self.scan(GITLEAKS_RANGE="HEAD~1..HEAD")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("--log-opts=HEAD~1..HEAD", self.scanner_args())

    def test_missing_scanner_fails_and_points_at_install_tools(self):
        self.repo.commit("one", {"a.txt": "1\n"})
        self.gitleaks.chmod(0o644)
        done = self.scan()
        self.assertEqual(done.returncode, 1)
        self.assertIn("run scripts/install-tools.sh", done.stderr)


if __name__ == "__main__":
    unittest.main()
