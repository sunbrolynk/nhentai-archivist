# Standard library
import unittest

# Internal
from tests.scripts.support import ZERO_SHA, Repo, write_executable

STUB_CI = """#!/usr/bin/env bash
echo "local-ci ran at $(git rev-parse HEAD)" >> "$STUB_CI_LOG"
exit "${STUB_CI_EXIT:-0}"
"""


class PrePushTests(unittest.TestCase):
    """pre-push.sh with scripts/local-ci.sh replaced by a stub that records
    whether the gate was started."""

    def setUp(self):
        self.repo = Repo(self)
        self.log = self.repo.tmp / "ci.log"
        self.log.touch()
        write_executable(self.repo.path / "scripts" / "local-ci.sh", STUB_CI)
        self.repo.git("switch", "-q", "-c", "feature")
        self.head = self.repo.commit("stub gate", {})

    def push(self, refs: str, **env: str):
        return self.repo.run(
            "bash", "scripts/pre-push.sh",
            env={"STUB_CI_LOG": str(self.log), **env}, stdin=refs,
        )

    def ref_line(self, sha: str, ref: str = "refs/heads/feature") -> str:
        return f"{ref} {sha} {ref} {ZERO_SHA}\n"

    def gate_ran(self) -> bool:
        return "local-ci ran" in self.log.read_text()

    def test_pushing_head_on_a_clean_tree_runs_the_gate_and_allows(self):
        done = self.push(self.ref_line(self.head))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("local CI green, allowing push", done.stdout)
        self.assertTrue(self.gate_ran())

    def test_dirty_tree_is_blocked_before_the_gate(self):
        for dirt in ("untracked.txt", "README.md"):
            with self.subTest(dirt=dirt):
                self.repo.write(dirt, "dirty\n")
                done = self.push(self.ref_line(self.head))
                self.assertEqual(done.returncode, 1)
                self.assertIn("BLOCKED - uncommitted changes", done.stderr)
                self.assertFalse(self.gate_ran())
                self.repo.git("reset", "-q", "--hard")
                self.repo.git("clean", "-qfd")

    def test_dirty_tree_is_blocked_even_when_the_gate_is_skipped(self):
        self.repo.write("untracked.txt", "dirty\n")
        done = self.push(self.ref_line(self.head), NHA_SKIP_PREPUSH="1")
        self.assertEqual(done.returncode, 1)
        self.assertIn("BLOCKED - uncommitted changes", done.stderr)

    def test_pushed_ref_that_is_not_head_is_blocked(self):
        other = self.repo.git("rev-parse", "main")
        done = self.push(self.ref_line(other, "refs/heads/main"))
        self.assertEqual(done.returncode, 1)
        self.assertIn("refs/heads/main is at", done.stderr)
        self.assertFalse(self.gate_ran())

    def test_one_ref_not_at_head_among_several_blocks_the_push(self):
        other = self.repo.git("rev-parse", "main")
        refs = self.ref_line(self.head) + self.ref_line(other, "refs/heads/main")
        self.assertEqual(self.push(refs).returncode, 1)
        self.assertFalse(self.gate_ran())

    def test_tag_object_pointing_at_head_is_allowed(self):
        self.repo.git("tag", "-a", "-m", "v", "v1")
        tag_object = self.repo.git("rev-parse", "v1")
        self.assertNotEqual(tag_object, self.head)
        done = self.push(self.ref_line(tag_object, "refs/tags/v1"))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_unresolvable_sha_is_blocked(self):
        done = self.push(self.ref_line("1" * 40))
        self.assertEqual(done.returncode, 1)
        self.assertIn("cannot resolve", done.stderr)

    def test_branch_deletion_is_allowed_without_running_the_gate(self):
        done = self.push(f"(delete) {ZERO_SHA} refs/heads/old {self.head}\n")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("branch deletion only", done.stdout)
        self.assertFalse(self.gate_ran())

    def test_deletion_alongside_a_code_push_still_runs_the_gate(self):
        refs = f"(delete) {ZERO_SHA} refs/heads/old {self.head}\n" + self.ref_line(self.head)
        done = self.push(refs)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue(self.gate_ran())

    def test_failing_gate_blocks_the_push(self):
        done = self.push(self.ref_line(self.head), STUB_CI_EXIT="3")
        self.assertEqual(done.returncode, 1)
        self.assertIn("LOCAL CI FAILED, push blocked", done.stderr)
        self.assertTrue(self.gate_ran())

    def test_skip_variable_allows_a_clean_push_without_the_gate_and_says_so(self):
        done = self.push(self.ref_line(self.head), NHA_SKIP_PREPUSH="1")
        self.assertEqual(done.returncode, 0)
        self.assertIn("GATE SKIPPED", done.stderr)
        self.assertFalse(self.gate_ran())


if __name__ == "__main__":
    unittest.main()
