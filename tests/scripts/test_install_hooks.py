# Standard library
import unittest

# Internal
from tests.scripts.support import Repo, write_executable

HOOKS = ("commit-msg", "pre-commit", "pre-merge-commit", "pre-push")
GUARD = """#!/usr/bin/env bash
echo "guard $1" >> "$GUARD_LOG"
exit "${GUARD_EXIT:-0}"
"""


class InstallHooksTests(unittest.TestCase):
    def setUp(self):
        self.repo = Repo(self)
        self.hooks = self.repo.path / ".git" / "hooks"
        self.log = self.repo.tmp / "guard.log"
        self.log.touch()
        self.repo.env["GUARD_LOG"] = str(self.log)

    def install(self):
        done = self.repo.run("bash", "scripts/install-hooks.sh")
        self.assertEqual(done.returncode, 0, done.stderr)
        return done

    def guard(self, mode: int = 0o755):
        path = write_executable(self.hooks / "nha-guard", GUARD)
        path.chmod(mode)

    def commit(self, **env: str):
        self.repo.write("change.txt", self.repo.head())
        self.repo.git("add", "-A")
        return self.repo.run("git", "commit", "-q", "-m", "change", env=env)

    def test_every_hook_is_written_executable(self):
        done = self.install()
        for name in HOOKS:
            with self.subTest(hook=name):
                hook = self.hooks / name
                self.assertTrue(hook.stat().st_mode & 0o111, name)
                self.assertTrue(
                    hook.read_text().startswith("#!/usr/bin/env bash\nset -euo pipefail\n"))
                self.assertIn(f"wrote {hook}", done.stdout)

    def test_rerunning_rewrites_identical_hooks(self):
        self.install()
        first = {n: (self.hooks / n).read_bytes() for n in HOOKS}
        (self.hooks / "pre-commit").write_text("tampered\n")
        self.install()
        self.assertEqual({n: (self.hooks / n).read_bytes() for n in HOOKS}, first)

    def test_hooks_go_to_the_shared_git_dir_from_a_linked_worktree(self):
        linked = self.repo.tmp / "linked"
        self.repo.git("worktree", "add", "-q", "-b", "side", str(linked))
        done = self.repo.run("bash", "scripts/install-hooks.sh", cwd=linked)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue((self.hooks / "pre-push").exists())
        self.assertFalse((self.hooks.parent / "worktrees" / "linked" / "hooks").exists())

    def test_present_executable_guard_runs_on_commit_and_can_block_it(self):
        self.install()
        self.guard()
        self.assertEqual(self.commit().returncode, 0)
        calls = self.log.read_text()
        self.assertIn("guard staged", calls)
        self.assertIn("guard msg", calls)
        before = self.repo.head()
        self.assertNotEqual(self.commit(GUARD_EXIT="1").returncode, 0)
        self.assertEqual(self.repo.head(), before)

    def test_guard_that_is_not_executable_is_not_called(self):
        self.install()
        self.guard(0o644)
        done = self.commit()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.log.read_text(), "")

    def test_missing_guard_lets_hooks_pass(self):
        self.install()
        self.assertEqual(self.commit().returncode, 0)
        self.assertEqual(self.log.read_text(), "")

    def test_pre_push_hook_passes_refs_to_the_guard_and_the_gate(self):
        self.install()
        self.guard()
        write_executable(self.repo.path / "scripts" / "pre-push.sh",
                         '#!/usr/bin/env bash\necho "gate $(cat)" >> "$GUARD_LOG"\n')
        self.repo.commit("stub gate")
        done = self.repo.run("git", "push", "-q", "origin", "main")
        self.assertEqual(done.returncode, 0, done.stderr)
        calls = self.log.read_text()
        self.assertIn("guard push", calls)
        self.assertIn(f"gate refs/heads/main {self.repo.head()} refs/heads/main", calls)

    def test_pre_push_hook_blocks_when_the_gate_script_is_missing(self):
        self.install()
        self.repo.git("rm", "-q", "scripts/pre-push.sh")
        self.repo.git("commit", "-q", "-m", "drop gate")
        done = self.repo.run("git", "push", "-q", "origin", "main")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("pre-push.sh is missing", done.stderr)

    def test_pre_merge_commit_hook_blocks_a_merge_bringing_in_an_uncovered_product_commit(self):
        self.install()
        self.repo.git("switch", "-q", "-c", "feature")
        self.repo.commit("fix", {"app/x.py": "1\n"})
        self.repo.git("switch", "-q", "main")
        self.repo.commit("docs", {"docs.md": "x\n"})
        before = self.repo.head()
        done = self.repo.run("git", "merge", "--no-ff", "--no-edit", "feature")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("no changelog entry", done.stderr)
        self.repo.git("merge", "--abort")
        self.assertEqual(self.repo.head(), before)
        self.repo.git("switch", "-q", "feature")
        self.repo.commit("entry", {"changelog.d/x.fixed.md": "- Fixed.\n"})
        self.repo.git("switch", "-q", "main")
        done = self.repo.run("git", "merge", "--no-ff", "--no-edit", "feature")
        self.assertEqual(done.returncode, 0, done.stderr)


if __name__ == "__main__":
    unittest.main()
