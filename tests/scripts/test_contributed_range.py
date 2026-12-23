# Standard library
import unittest

# Internal
from tests.scripts.support import Repo


def lib_call(repo: Repo, call: str, env: dict[str, str] | None = None):
    return repo.run("bash", "-c", f"source scripts/lib/contributed-range.sh; {call}", env=env)


class ContributedRangeTests(unittest.TestCase):
    def test_range_starts_where_head_left_the_base(self):
        repo = Repo(self)
        base = repo.head()
        repo.git("switch", "-q", "-c", "feature")
        repo.commit("feature work")
        done = lib_call(repo, "contributed_range")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.strip(), f"{base}..HEAD")

    def test_missing_base_fails_instead_of_printing_a_range(self):
        repo = Repo(self)
        done = lib_call(repo, "contributed_range", env={"NHA_BASE": "origin/no-such-branch"})
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(done.stdout.strip(), "")
        self.assertIn("cannot find where HEAD leaves origin/no-such-branch", done.stderr)

    def test_base_with_no_shared_history_fails(self):
        repo = Repo(self)
        repo.git("switch", "-q", "--orphan", "unrelated")
        repo.commit("unrelated root")
        done = lib_call(repo, "contributed_range", env={"NHA_BASE": "main"})
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(done.stdout.strip(), "")


class FetchBaseTests(unittest.TestCase):
    def _advance_origin(self, repo: Repo) -> str:
        """Pushes a new main commit from a second clone; returns its sha."""
        other = repo.tmp / "other"
        repo._git_in(repo.tmp, "clone", "-q", str(repo.origin), str(other))
        repo._git_in(other, "-c", "user.name=T", "-c", "user.email=t@example.invalid",
                     "commit", "-q", "--allow-empty", "-m", "upstream")
        repo._git_in(other, "push", "-q", "origin", "main")
        return repo._git_in(other, "rev-parse", "HEAD")

    def test_remote_base_is_fetched_and_exported(self):
        repo = Repo(self)
        upstream = self._advance_origin(repo)
        self.assertNotEqual(repo.git("rev-parse", "origin/main"), upstream)
        done = lib_call(repo, 'fetch_base && echo "fetched=$NHA_FETCHED_BASE"')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("fetched=origin/main", done.stdout)
        self.assertEqual(repo.git("rev-parse", "origin/main"), upstream)

    def test_a_base_already_fetched_this_run_is_not_fetched_again(self):
        repo = Repo(self)
        upstream = self._advance_origin(repo)
        before = repo.git("rev-parse", "origin/main")
        done = lib_call(repo, "fetch_base", env={"NHA_FETCHED_BASE": "origin/main"})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(repo.git("rev-parse", "origin/main"), before)
        self.assertNotEqual(before, upstream)

    def test_unreachable_remote_fails(self):
        repo = Repo(self)
        repo.git("remote", "set-url", "origin", str(repo.tmp / "gone.git"))
        done = lib_call(repo, 'fetch_base; echo "status=$?"')
        self.assertIn("status=1", done.stdout)
        self.assertIn("could not fetch origin/main", done.stderr)

    def test_local_branch_base_is_used_without_fetching(self):
        repo = Repo(self)
        # A remote with the same name as the local branch must not be fetched.
        repo.git("remote", "add", "backup", str(repo.tmp / "gone.git"))
        repo.git("branch", "backup")
        done = lib_call(repo, 'fetch_base; echo "status=$?"', env={"NHA_BASE": "backup"})
        self.assertIn("status=0", done.stdout)
        self.assertEqual(done.stderr, "")


if __name__ == "__main__":
    unittest.main()
