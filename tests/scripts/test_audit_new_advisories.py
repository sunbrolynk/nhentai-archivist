# Standard library
import unittest

# Internal
from tests.scripts.support import Repo, write_executable

# Reports one advisory per lock line tagged `# vuln: <id>`; FAKE_PIP_AUDIT_FAIL makes it crash.
FAKE_PIP_AUDIT = """#!/usr/bin/env python3
import json, os, re, sys
args = sys.argv[1:]
if os.environ.get("FAKE_PIP_AUDIT_FAIL"):
    sys.exit("pip-audit: network unreachable")
lock, out = args[args.index("-r") + 1], args[args.index("-o") + 1]
deps = []
for line in open(lock):
    m = re.match(r"([\\w.-]+)==(\\S+).*# vuln: (\\S+)", line)
    if m:
        deps.append({"name": m[1], "version": m[2], "vulns": [{"id": m[3]}]})
json.dump({"dependencies": deps}, open(out, "w"))
"""
CLEAN = "httpx==0.29.0\n"
VULNERABLE = "httpx==0.29.0  # vuln: GHSA-aaaa\n"


class AuditNewAdvisoriesTests(unittest.TestCase):
    """audit-new-advisories.sh with a fake pip-audit on PATH, so it runs offline."""

    def setUp(self):
        self.repo = Repo(self)
        self.bin = self.repo.tmp / "bin"
        write_executable(self.bin / "pip-audit", FAKE_PIP_AUDIT)
        self.repo.git("switch", "-q", "-c", "feature")

    def on_base(self, lock: str):
        self.repo.git("switch", "-q", "main")
        self.repo.commit("lock", {"requirements.txt": lock})
        self.repo.git("push", "-q", "origin", "main")
        self.repo.git("switch", "-q", "feature")
        self.repo.git("reset", "-q", "--hard", "main")

    def audit(self, lock: str, **env: str):
        self.repo.write("requirements.txt", lock)
        return self.repo.run(
            "bash",
            "scripts/audit-new-advisories.sh",
            "requirements.txt",
            env={"PATH": f"{self.bin}:{self.repo.env['PATH']}", **env},
        )

    def assertBlocks(self, done, line: str = "httpx==0.29.0 GHSA-aaaa"):
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("NEW advisories introduced by this change", done.stderr)
        self.assertIn(line, done.stderr)

    def test_lock_not_on_base_passes_when_clean_and_blocks_on_any_advisory(self):
        done = self.audit(CLEAN)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(
            "requirements.txt: not on origin/main, so every advisory in it blocks", done.stdout
        )
        self.assertIn("requirements.txt: no new advisories", done.stdout)
        self.assertBlocks(self.audit(VULNERABLE))

    def test_advisory_already_on_base_is_reported_not_blocking(self):
        self.on_base(VULNERABLE)
        done = self.audit(VULNERABLE)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("already on origin/main (not blocking", done.stdout)
        self.assertBlocks(
            self.audit(VULNERABLE + "idna==3.10  # vuln: GHSA-bbbb\n"), "idna==3.10 GHSA-bbbb"
        )

    def test_waiver_with_a_reason_lets_the_advisory_through(self):
        self.repo.write(
            "audit-waivers.txt",
            "# id reason\n\nGHSA-aaaa not reachable: we never call the parser\n",
        )
        done = self.audit(VULNERABLE)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("waived in audit-waivers.txt", done.stdout)
        self.assertBlocks(
            self.audit(VULNERABLE.replace("GHSA-aaaa", "GHSA-cccc")), "httpx==0.29.0 GHSA-cccc"
        )

    def test_last_waiver_line_without_a_newline_still_waives(self):
        self.repo.write(
            "audit-waivers.txt", "GHSA-zzzz other\nGHSA-aaaa not reachable from our code"
        )
        done = self.audit(VULNERABLE)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("waived in audit-waivers.txt", done.stdout)

    def test_last_waiver_line_without_a_newline_or_a_reason_fails(self):
        self.repo.write("audit-waivers.txt", "GHSA-zzzz other\nGHSA-aaaa")
        done = self.audit(CLEAN)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("audit-waivers.txt: GHSA-aaaa has no reason", done.stderr)

    def test_empty_waiver_file_waives_nothing(self):
        self.repo.write("audit-waivers.txt", "")
        self.assertBlocks(self.audit(VULNERABLE))

    def test_waiver_without_a_reason_fails_the_step(self):
        self.repo.write("audit-waivers.txt", "GHSA-aaaa\n")
        done = self.audit(CLEAN)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("audit-waivers.txt: GHSA-aaaa has no reason", done.stderr)

    def test_pip_audit_failure_fails_the_step(self):
        done = self.audit(CLEAN, FAKE_PIP_AUDIT_FAIL="1")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("pip-audit failed on requirements.txt", done.stderr)
        self.assertIn("network unreachable", done.stderr)

    def test_missing_base_fails_before_auditing(self):
        done = self.audit(CLEAN, NHA_BASE="origin/nope")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("base origin/nope does not exist", done.stderr)


if __name__ == "__main__":
    unittest.main()
