# Standard library
import unittest
from pathlib import Path

# Internal
from tests.scripts.support import Repo, write_executable

FAKE_GITLEAKS = """#!/usr/bin/env bash
echo "gitleaks $*" >> "$FAKE_TOOL_LOG"
if [[ -n "${FAKE_GITLEAKS_DIRTIES:-}" ]]; then touch "$FAKE_GITLEAKS_DIRTIES"; fi
echo "INF 1 commits scanned."
"""
FAKE_DOCKER = """#!/usr/bin/env bash
echo "docker $*" >> "$FAKE_TOOL_LOG"
case "$1 ${2:-}" in
    "context show") echo fake-context ;;
    "image inspect") echo sha256:fake ;;
esac
"""


class LocalCiTests(unittest.TestCase):
    """local-ci.sh in a repo with no pyproject.toml, tests/scripts or frontend/,
    so those steps are n/a, and a fake gitleaks so the secret step runs offline."""

    def setUp(self):
        self.repo = Repo(self)
        self.log = self.repo.tmp / "tools.log"
        self.log.touch()
        write_executable(self.repo.path / ".tools" / "gitleaks", FAKE_GITLEAKS)
        with open(self.repo.path / ".git" / "info" / "exclude", "a") as f:
            f.write(".tools/\n")
        self.repo.git("switch", "-q", "-c", "feature")
        self.repo.commit("docs", {"docs.md": "x\n"})
        self.receipts = self.repo.path / ".git" / "nha-ci-receipts"
        self.bin = self.repo.tmp / "bin"
        write_executable(self.bin / "docker", FAKE_DOCKER)

    def ci(self, **env: str):
        return self.repo.run(
            "bash", "scripts/local-ci.sh",
            env={"FAKE_TOOL_LOG": str(self.log),
                 "PATH": f"{self.bin}:{self.repo.env['PATH']}", **env},
        )

    def tool_calls(self) -> str:
        return self.log.read_text()

    def receipt_files(self) -> list[Path]:
        return sorted(self.receipts.glob("*")) if self.receipts.exists() else []

    def assertGreen(self, done):
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("ALL LOCAL CI GREEN", done.stdout)

    def test_clean_full_run_is_green_and_writes_a_receipt_keyed_by_head_and_base(self):
        done = self.ci()
        self.assertGreen(done)
        for step in ("python: n/a", "script tests: n/a", "frontend: n/a", "docker: n/a"):
            self.assertIn(step, done.stdout)
        self.assertIn("gitleaks git", self.tool_calls())
        base = self.repo.git("rev-parse", "origin/main")
        self.assertEqual([p.name for p in self.receipt_files()],
                         [f"{self.repo.head()}-{base}-full"])

    def test_skip_variable_prints_not_run_exits_3_and_writes_no_receipt(self):
        for var in ("SKIP_SECRETS", "SKIP_DOCKER"):
            with self.subTest(var=var):
                done = self.ci(**{var: "1"})
                self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
                self.assertIn(f"NOT RUN ({var}=1)", done.stderr)
                self.assertIn(f"NOT RUN: {var}", done.stderr)
                self.assertNotIn("ALL LOCAL CI GREEN", done.stdout)
                self.assertEqual(self.receipt_files(), [])

    def test_skip_secrets_does_not_run_the_scanner(self):
        self.ci(SKIP_SECRETS="1")
        self.assertNotIn("gitleaks", self.tool_calls())

    def test_skip_variable_set_to_anything_but_1_does_not_skip(self):
        self.assertGreen(self.ci(SKIP_SECRETS="0", SKIP_DOCKER="yes"))

    def test_dirty_tree_passes_but_writes_no_receipt(self):
        self.repo.write("untracked.txt", "x\n")
        done = self.ci()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("uncommitted changes", done.stdout)
        self.assertNotIn("ALL LOCAL CI GREEN", done.stdout)
        self.assertEqual(self.receipt_files(), [])

    def test_tree_dirtied_during_the_run_writes_no_receipt(self):
        done = self.ci(FAKE_GITLEAKS_DIRTIES=str(self.repo.path / "written-mid-run.txt"))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("uncommitted changes", done.stdout)
        self.assertEqual(self.receipt_files(), [])

    def test_second_run_on_a_receipted_commit_exits_0_without_rerunning(self):
        self.assertGreen(self.ci())
        self.log.write_text("")
        done = self.ci()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("already passed the full gate", done.stdout)
        self.assertEqual(self.tool_calls(), "")

    def test_dirty_tree_on_a_receipted_commit_reruns_the_checks(self):
        self.assertGreen(self.ci())
        self.repo.write("untracked.txt", "x\n")
        self.log.write_text("")
        done = self.ci()
        self.assertNotIn("already passed", done.stdout)
        self.assertIn("gitleaks git", self.tool_calls())

    def test_a_new_commit_is_not_covered_by_the_previous_receipt(self):
        self.assertGreen(self.ci())
        self.repo.commit("more docs", {"docs.md": "y\n"})
        self.log.write_text("")
        done = self.ci()
        self.assertGreen(done)
        self.assertNotIn("already passed", done.stdout)
        self.assertIn("gitleaks git", self.tool_calls())

    def test_a_moved_base_is_not_covered_by_the_previous_receipt(self):
        self.assertGreen(self.ci())
        self.repo.git("switch", "-q", "main")
        self.repo.commit("upstream")
        self.repo.git("push", "-q", "origin", "main")
        self.repo.git("switch", "-q", "feature")
        self.log.write_text("")
        done = self.ci()
        self.assertGreen(done)
        self.assertNotIn("already passed", done.stdout)
        self.assertIn("gitleaks git", self.tool_calls())
        self.assertEqual(len(self.receipt_files()), 2)

    def test_unfetchable_base_fails_before_any_check(self):
        self.repo.git("remote", "set-url", "origin", str(self.repo.tmp / "gone.git"))
        done = self.ci()
        self.assertEqual(done.returncode, 1)
        self.assertIn("could not fetch origin/main", done.stderr)
        self.assertEqual(self.tool_calls(), "")

    def test_failing_changelog_check_fails_the_gate_with_no_receipt(self):
        self.repo.commit("feature", {"app/x.py": "1\n"})
        done = self.ci()
        self.assertNotEqual(done.returncode, 0)
        self.assertNotIn("ALL LOCAL CI GREEN", done.stdout)
        self.assertEqual(self.receipt_files(), [])

    def test_dockerfile_is_built_and_skip_docker_leaves_it_unbuilt(self):
        self.repo.commit("image\n\nChangelog: none", {"Dockerfile": "FROM scratch\n"})
        done = self.ci(SKIP_DOCKER="1")
        self.assertEqual(done.returncode, 3)
        self.assertNotIn("docker", self.tool_calls())
        self.assertGreen(self.ci())
        self.assertIn("docker build -t nha-local-ci:", self.tool_calls())
        self.assertIn("docker image rm nha-local-ci:", self.tool_calls())

    def test_unwired_project_files_fail_the_gate_instead_of_passing_unchecked(self):
        for path, kind in (("pyproject.toml", "python"), ("frontend/package.json", "frontend")):
            with self.subTest(path=path):
                self.repo.git("reset", "-q", "--hard", "main")
                self.repo.commit("docs", {"docs.md": f"{path}\n"})
                self.assertIn(f"{kind}: n/a", self.ci().stdout)
                self.repo.commit(f"add {path}\n\nChangelog: none", {path: "{}\n"})
                done = self.ci()
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn(f"local-ci: {path} exists but the {kind} checks are not part "
                              "of this script", done.stderr)
                self.assertNotIn("ALL LOCAL CI GREEN", done.stdout)
                self.assertNotIn(self.repo.head(), " ".join(p.name for p in self.receipt_files()))

    def _commit_script_test(self, body: str):
        self.repo.commit("script test", {
            ".gitignore": "__pycache__/\n",
            "tests/__init__.py": "",
            "tests/scripts/__init__.py": "",
            "tests/scripts/test_x.py": "import unittest\n\n\nclass T(unittest.TestCase):\n"
                                       f"    def test_x(self):\n        {body}\n",
        })

    def test_passing_script_tests_run_and_the_gate_is_green(self):
        self._commit_script_test("self.assertTrue(True)")
        done = self.ci()
        self.assertGreen(done)
        self.assertIn("== script tests: unittest (tests/scripts) ==", done.stdout)
        self.assertIn("Ran 1 test", done.stderr)

    def test_failing_script_test_fails_the_gate(self):
        self._commit_script_test("self.fail('broken')")
        done = self.ci()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("FAILED (failures=1)", done.stderr)
        self.assertNotIn("ALL LOCAL CI GREEN", done.stdout)
        self.assertEqual(self.receipt_files(), [])

    def test_unwritable_receipt_store_warns_and_the_run_stays_green(self):
        self.receipts.write_text("a file where the receipt directory should be\n")
        done = self.ci()
        self.assertGreen(done)
        self.assertIn("WARNING could not write the receipt", done.stderr)
        self.log.write_text("")
        self.assertGreen(self.ci())
        self.assertIn("gitleaks git", self.tool_calls())

    def test_writable_receipt_store_gives_no_warning(self):
        done = self.ci()
        self.assertGreen(done)
        self.assertNotIn("WARNING", done.stderr)


if __name__ == "__main__":
    unittest.main()
