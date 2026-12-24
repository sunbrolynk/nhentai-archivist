# Standard library
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

# Internal
from tests.scripts.support import SCRIPTS, Repo, clean_env

NONE_TRAILER = "\n\nChangelog: none"


class CheckChangelogTests(unittest.TestCase):
    def setUp(self):
        self.repo = Repo(self)
        self.repo.git("switch", "-q", "-c", "feature")

    def check(self, *args: str):
        return self.repo.run("bash", "scripts/check-changelog.sh", *args)

    def assertPasses(self, done):
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def assertMissing(self, done, *shas: str):
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        for sha in shas:
            self.assertIn(sha[:7], done.stderr)

    def test_product_commit_with_a_fragment_passes(self):
        self.repo.commit("add feature", {"app/x.py": "1\n", "changelog.d/x.added.md": "- X\n"})
        self.assertPasses(self.check())

    def test_product_commit_with_changelog_none_trailer_passes(self):
        self.repo.commit("refactor" + NONE_TRAILER, {"app/x.py": "1\n"})
        self.assertPasses(self.check())

    def test_product_commit_with_neither_fails_and_names_the_commit(self):
        sha = self.repo.commit("add feature", {"app/x.py": "1\n"})
        self.assertMissing(self.check(), sha)

    def test_changelog_none_trailer_is_case_insensitive(self):
        for value in ("None", "NONE", " none "):
            with self.subTest(value=value):
                self.repo.git("reset", "-q", "--hard", "main")
                self.repo.commit(f"refactor\n\nChangelog: {value}", {"app/x.py": "1\n"})
                self.assertPasses(self.check())

    def test_padded_none_trailer_opts_out(self):
        self.repo.commit("refactor\n\nChangelog:  none  \t", {"app/x.py": "1\n"})
        self.assertPasses(self.check())

    def test_none_with_whitespace_inside_does_not_opt_out(self):
        for value in ("no ne", "n o n e"):
            with self.subTest(value=value):
                self.repo.git("reset", "-q", "--hard", "main")
                sha = self.repo.commit(f"refactor\n\nChangelog: {value}", {"app/x.py": "1\n"})
                self.assertMissing(self.check(), sha)

    def test_trailer_with_another_value_does_not_opt_out(self):
        sha = self.repo.commit("add feature\n\nChangelog: later", {"app/x.py": "1\n"})
        self.assertMissing(self.check(), sha)

    def test_every_product_path_needs_an_entry(self):
        for path in ("app/x.py", "frontend/src/a.tsx", "migrations/x.py", "packaging/x.spec",
                     "alembic.ini", "pyproject.toml", "requirements.in", "requirements.txt",
                     "requirements-dev.in", "requirements-tooling.txt", "Dockerfile",
                     "docker-compose.yml"):
            with self.subTest(path=path):
                self.repo.git("reset", "-q", "--hard", "main")
                sha = self.repo.commit("change", {path: "1\n"})
                self.assertMissing(self.check(), sha)

    def test_the_removed_rust_paths_are_no_longer_product_code(self):
        for path in ("src/main.rs", "Cargo.toml", "Cargo.lock", "requirements.md"):
            with self.subTest(path=path):
                self.repo.git("reset", "-q", "--hard", "main")
                self.repo.commit("change", {path: "1\n"})
                done = self.check()
                self.assertPasses(done)
                self.assertIn("no product code changed", done.stdout)

    def test_non_product_commit_needs_nothing(self):
        self.repo.commit("docs", {"docs.md": "x\n", "tests/test_a.py": "x\n"})
        done = self.check()
        self.assertPasses(done)
        self.assertIn("no product code changed", done.stdout)

    def test_frontend_test_files_are_not_product_code(self):
        for path in ("frontend/src/a.test.ts", "frontend/src/a.test.tsx",
                     "frontend/src/__tests__/b.ts"):
            with self.subTest(path=path):
                self.repo.git("reset", "-q", "--hard", "main")
                self.repo.commit("tests", {path: "x\n"})
                self.assertIn("no product code changed", self.check().stdout)
        self.repo.commit("code", {"frontend/src/a.ts": "x\n"})
        self.assertEqual(self.check().returncode, 1)

    def test_fragment_added_in_a_later_commit_covers_earlier_product_commits(self):
        self.repo.commit("part 1", {"app/x.py": "1\n"})
        self.repo.commit("part 2", {"app/x.py": "2\n"})
        self.repo.commit("changelog", {"changelog.d/x.fixed.md": "- X\n"})
        self.assertPasses(self.check())

    def test_fragment_edited_not_added_in_a_later_commit_does_not_count(self):
        self.repo.commit("earlier fragment", {"changelog.d/x.fixed.md": "- X\n"})
        self.repo.git("switch", "-q", "main")
        self.repo.git("merge", "-q", "--ff-only", "feature")
        self.repo.git("push", "-q", "origin", "main")
        self.repo.git("switch", "-q", "feature")
        sha = self.repo.commit("fix", {"app/x.py": "1\n"})
        self.repo.commit("reword", {"changelog.d/x.fixed.md": "- X, reworded\n"})
        self.assertMissing(self.check(), sha)

    def test_entry_before_the_product_commit_does_not_cover_it(self):
        self.repo.commit("changelog", {"changelog.d/x.fixed.md": "- X\n"})
        sha = self.repo.commit("fix", {"app/x.py": "1\n"})
        self.assertMissing(self.check(), sha)

    def test_fragment_with_an_unknown_section_does_not_count(self):
        sha = self.repo.commit("fix", {"app/x.py": "1\n", "changelog.d/x.misc.md": "- X\n"})
        self.assertMissing(self.check(), sha)
        self.repo.commit("rename", {"changelog.d/y.md": "- Y\n"})
        self.assertMissing(self.check(), sha)

    def test_a_fragment_name_counts_here_exactly_when_collate_accepts_it(self):
        accepted = ["a.added.md", "b.changed.md", "c.fixed.md", "d.removed.md",
                    "e.security.md", "my-slug.fixed.md", "a.b.added.md"]
        refused = ["added.md", ".added.md", "x.Added.md", "x.upgrade.md", "x.md"]
        for name in accepted + refused:
            with self.subTest(name=name):
                with tempfile.TemporaryDirectory(prefix="nha-test-") as tmp:
                    root = Path(tmp)
                    (root / "changelog.d").mkdir()
                    (root / "changelog.d" / name).write_text("- Entry.\n")
                    (root / "CHANGELOG.md").write_text("# Changelog\n\n## [Unreleased]\n")
                    collate = subprocess.run(
                        [sys.executable, str(SCRIPTS / "collate-changelog.py"), "1.0.0",
                         "--dry-run", "--root", str(root)],
                        env=clean_env(), capture_output=True, text=True, timeout=60, check=False,
                    )
                self.assertEqual(collate.returncode == 0, name in accepted, collate.stderr)
                self.repo.git("reset", "-q", "--hard", "main")
                self.repo.commit("fix", {"app/x.py": "1\n", f"changelog.d/{name}": "- Entry.\n"})
                check = self.check()
                self.assertEqual(check.returncode == 0, name in accepted, check.stderr)

    def test_changelog_md_edit_counts_as_an_entry(self):
        self.repo.commit("release", {"app/x.py": "1\n", "CHANGELOG.md": "## [1.0.0]\n"})
        self.assertPasses(self.check())

    def test_explicit_range_argument_is_checked_instead_of_the_contributed_range(self):
        uncovered = self.repo.commit("fix", {"app/x.py": "1\n"})
        self.repo.commit("docs", {"docs.md": "x\n"})
        self.assertPasses(self.check("HEAD~1..HEAD"))
        self.assertMissing(self.check("HEAD~2..HEAD"), uncovered)

    def test_merge_that_only_brings_in_another_branchs_entry_does_not_cover(self):
        sha = self.repo.commit("fix", {"app/x.py": "1\n"})
        self.repo.git("switch", "-q", "-c", "other", "main")
        self.repo.commit("other entry", {"CHANGELOG.md": "- other\n"})
        self.repo.git("switch", "-q", "feature")
        self.repo.git("merge", "-q", "--no-edit", "other")
        self.assertMissing(self.check(), sha)

    def test_merge_that_writes_its_own_entry_covers(self):
        self.repo.commit("fix", {"app/x.py": "1\n"})
        self.repo.git("switch", "-q", "-c", "other", "main")
        self.repo.commit("other entry", {"CHANGELOG.md": "- other\n"})
        self.repo.git("switch", "-q", "feature")
        self.repo.git("merge", "-q", "--no-commit", "other")
        self.repo.write("CHANGELOG.md", "- other\n- fix\n")
        self.repo.git("add", "CHANGELOG.md")
        self.repo.git("commit", "-q", "--no-edit")
        self.assertPasses(self.check())

    def test_merge_matching_one_parent_does_not_hide_the_other_sides_product_commits(self):
        self.repo.git("switch", "-q", "-c", "side", "main")
        hidden = self.repo.commit("fix on side", {"app/x.py": "1\n"})
        self.repo.git("switch", "-q", "feature")
        self.repo.commit("same fix", {"app/x.py": "1\n", "changelog.d/x.fixed.md": "- X\n"})
        self.repo.git("merge", "-q", "--no-edit", "side")
        self.assertEqual(self.repo.git("diff", "HEAD^1", "HEAD", "--", "app"), "")
        self.assertMissing(self.check(), hidden)

    def test_missing_base_fails_rather_than_passing(self):
        self.repo.commit("docs", {"docs.md": "x\n"})
        done = self.repo.run("bash", "scripts/check-changelog.sh",
                             env={"NHA_BASE": "origin/nowhere"})
        self.assertNotEqual(done.returncode, 0)


if __name__ == "__main__":
    unittest.main()
