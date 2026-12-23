# Standard library
import datetime
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

# Internal
from tests.scripts.support import SCRIPTS, clean_env

HEAD = "# Changelog\n\nIntro.\n\n## [Unreleased]\n"
OLD = "\n## [0.1.0] - 2026-01-01\n\n### Added\n\n- Old thing.\n"


class CollateChangelogTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="nha-test-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "changelog.d").mkdir()
        self.today = datetime.date.today().isoformat()

    def changelog(self, text: str) -> Path:
        path = self.root / "CHANGELOG.md"
        path.write_text(text)
        return path

    def fragment(self, name: str, text: str) -> Path:
        path = self.root / "changelog.d" / name
        path.write_text(text)
        return path

    def collate(self, *args: str):
        return subprocess.run(
            [sys.executable, str(SCRIPTS / "collate-changelog.py"), *args,
             "--root", str(self.root)],
            env=clean_env(), capture_output=True, text=True, timeout=60, check=False,
        )

    def test_fragments_fold_under_the_dated_version_in_section_order_and_are_deleted(self):
        log = self.changelog(HEAD + OLD)
        frags = [
            self.fragment("b-fix.fixed.md", "- Fixed B.\n"),
            self.fragment("a-new.added.md", "- Added A.\n"),
            self.fragment("c-new.added.md", "- Added C.\n"),
        ]
        done = self.collate("1.0.0")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(
            log.read_text(),
            HEAD + f"\n## [1.0.0] - {self.today}\n\n### Added\n\n- Added A.\n\n- Added C.\n"
            "\n### Fixed\n\n- Fixed B.\n" + OLD,
        )
        for frag in frags:
            self.assertFalse(frag.exists(), frag)
        self.assertIn("collated 3 fragment(s) into [1.0.0]", done.stdout)

    def test_existing_unreleased_entries_move_into_the_version_and_merge_with_fragments(self):
        log = self.changelog(HEAD + "\n### Fixed\n\n- Hand-written fix.\n" + OLD)
        self.fragment("x.fixed.md", "- Fragment fix.\n")
        self.fragment("y.security.md", "- Patched.\n")
        self.assertEqual(self.collate("1.0.0").returncode, 0)
        self.assertEqual(
            log.read_text(),
            HEAD + f"\n## [1.0.0] - {self.today}\n\n### Fixed\n\n- Hand-written fix.\n\n"
            "- Fragment fix.\n\n### Security\n\n- Patched.\n" + OLD,
        )

    def test_hand_written_sections_outside_the_known_five_follow_them(self):
        log = self.changelog(HEAD + "\n### Deprecated\n\n- Old API.\n" + OLD)
        self.fragment("x.fixed.md", "- Fixed.\n")
        self.assertEqual(self.collate("1.0.0").returncode, 0)
        self.assertEqual(
            log.read_text(),
            HEAD + f"\n## [1.0.0] - {self.today}\n\n### Fixed\n\n- Fixed.\n"
            "\n### Deprecated\n\n- Old API.\n" + OLD,
        )

    def test_changelog_without_an_unreleased_heading_is_refused_and_nothing_changes(self):
        log = self.changelog("# Changelog\n" + OLD)
        frag = self.fragment("x.added.md", "- New.\n")
        done = self.collate("0.2.0")
        self.assertEqual(done.returncode, 1)
        self.assertIn("no '## [Unreleased]' heading", done.stderr)
        self.assertEqual(log.read_text(), "# Changelog\n" + OLD)
        self.assertTrue(frag.exists())

    def test_a_section_heading_repeated_under_unreleased_is_refused_and_nothing_changes(self):
        text = HEAD + "\n### Added\n\n- One.\n\n### Fixed\n\n- F.\n\n### Added\n\n- Two.\n" + OLD
        log = self.changelog(text)
        frag = self.fragment("x.added.md", "- New.\n")
        done = self.collate("0.2.0")
        self.assertEqual(done.returncode, 1)
        self.assertIn("more than one '### Added' heading", done.stderr)
        self.assertEqual(log.read_text(), text)
        self.assertTrue(frag.exists())
        self.assertFalse((self.root / "CHANGELOG.md.tmp").exists())

    def test_a_heading_repeated_only_in_an_older_version_is_not_a_duplicate(self):
        log = self.changelog(HEAD + "\n### Added\n\n- One.\n" + OLD)
        self.assertEqual(self.collate("0.2.0").returncode, 0)
        self.assertIn("### Added\n\n- One.\n", log.read_text())

    def test_first_release_with_no_older_version_ends_the_file_cleanly(self):
        log = self.changelog(HEAD)
        self.fragment("x.changed.md", "- Changed.\n")
        self.assertEqual(self.collate("0.1.0").returncode, 0)
        self.assertEqual(
            log.read_text(), HEAD + f"\n## [0.1.0] - {self.today}\n\n### Changed\n\n- Changed.\n"
        )

    def test_a_version_already_in_the_changelog_is_refused_and_nothing_changes(self):
        log = self.changelog(HEAD + OLD)
        frag = self.fragment("x.added.md", "- New.\n")
        done = self.collate("0.1.0")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("already has a [0.1.0] section", done.stderr)
        self.assertEqual(log.read_text(), HEAD + OLD)
        self.assertTrue(frag.exists())

    def test_a_second_run_for_the_same_version_is_refused(self):
        self.changelog(HEAD + OLD)
        self.fragment("x.added.md", "- New.\n")
        self.assertEqual(self.collate("0.2.0").returncode, 0)
        self.fragment("y.added.md", "- Late.\n")
        self.assertNotEqual(self.collate("0.2.0").returncode, 0)

    def test_an_empty_release_is_refused(self):
        log = self.changelog(HEAD + OLD)
        done = self.collate("0.2.0")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("nothing to release", done.stderr)
        self.assertEqual(log.read_text(), HEAD + OLD)

    def test_names_not_slug_dot_lowercase_section_are_refused_and_nothing_changes(self):
        for name in ("added.md", ".added.md", "x.Added.md", "x.upgrade.md", "x.misc.md",
                     "x.md", "x.added.txt.md"):
            with self.subTest(name=name):
                log = self.changelog(HEAD + OLD)
                good = self.fragment("good.added.md", "- Good.\n")
                bad = self.fragment(name, "- Bad.\n")
                done = self.collate("0.2.0")
                self.assertEqual(done.returncode, 1, done.stderr)
                self.assertIn(f"{name}: name must be <slug>.<added|", done.stderr)
                self.assertEqual(log.read_text(), HEAD + OLD)
                self.assertTrue(good.exists())
                self.assertTrue(bad.exists())
                bad.unlink()

    def test_slugged_lowercase_fragment_names_are_accepted_including_dotted_slugs(self):
        log = self.changelog(HEAD + OLD)
        frags = [self.fragment("my-slug.fixed.md", "- Fixed.\n"),
                 self.fragment("a.b.added.md", "- Added.\n")]
        done = self.collate("0.2.0")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(
            log.read_text(),
            HEAD + f"\n## [0.2.0] - {self.today}\n\n### Added\n\n- Added.\n"
            "\n### Fixed\n\n- Fixed.\n" + OLD,
        )
        for frag in frags:
            self.assertFalse(frag.exists())

    def test_an_empty_fragment_is_rejected(self):
        self.changelog(HEAD + OLD)
        self.fragment("x.added.md", "\n\n")
        done = self.collate("0.2.0")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("empty fragment", done.stderr)

    def test_a_non_semver_version_is_rejected(self):
        log = self.changelog(HEAD + OLD)
        self.fragment("x.added.md", "- New.\n")
        for version in ("1.2", "v1.2.0", "1.2.0.4", "latest"):
            with self.subTest(version=version):
                done = self.collate(version)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn("not a SemVer version", done.stderr)
                self.assertEqual(log.read_text(), HEAD + OLD)
        for version in ("1.2.0-rc.1", "1.2.0+build.5"):
            with self.subTest(version=version):
                self.assertIn(f"## [{version}]", self.collate(version, "--dry-run").stdout)

    def test_dry_run_prints_the_result_and_changes_nothing(self):
        log = self.changelog(HEAD + OLD)
        frag = self.fragment("x.added.md", "- New.\n")
        done = self.collate("0.2.0", "--dry-run")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(f"## [0.2.0] - {self.today}\n\n### Added\n\n- New.\n", done.stdout)
        self.assertEqual(log.read_text(), HEAD + OLD)
        self.assertTrue(frag.exists())
        self.assertFalse((self.root / "CHANGELOG.md.tmp").exists())


if __name__ == "__main__":
    unittest.main()
