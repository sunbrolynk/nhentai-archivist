# Standard library
import hashlib
import io
import re
import tarfile
import unittest

# Internal
from tests.scripts.support import Repo, write_executable

VERSION = "8.30.1"
ASSET = f"gitleaks_{VERSION}_linux_x64.tar.gz"
CHECKSUMS = f"gitleaks_{VERSION}_checksums.txt"
# Stands in for the real download: serves files from FAKE_DL_DIR by URL basename.
FAKE_CURL = """#!/usr/bin/env bash
out=""
while [[ $# -gt 1 ]]; do
    if [[ "$1" == "-o" ]]; then out="$2"; shift; fi
    shift
done
echo "curl $1" >> "$FAKE_TOOL_LOG"
cp "$FAKE_DL_DIR/${1##*/}" "$out"
"""
FAKE_UNAME = """#!/usr/bin/env bash
case "$1" in -s) echo Darwin ;; -m) echo arm64 ;; esac
"""


def gitleaks_tarball(version_output: str) -> bytes:
    body = f"#!/usr/bin/env bash\necho {version_output}\n".encode()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo("gitleaks")
        info.size = len(body)
        info.mode = 0o755
        tar.addfile(info, io.BytesIO(body))
    return buf.getvalue()


class InstallToolsTests(unittest.TestCase):
    def setUp(self):
        self.repo = Repo(self, origin=False)
        self.script = self.repo.path / "scripts" / "install-tools.sh"
        pinned = re.search(r'^sha256="([0-9a-f]{64})"$', self.script.read_text(), re.MULTILINE)
        if pinned is None:
            self.fail(f"no pinned sha256=\"<64 hex>\" line in {self.script}")
        self.pinned = pinned[1]
        self.dl = self.repo.tmp / "dl"
        self.dl.mkdir()
        self.bin = self.repo.tmp / "bin"
        write_executable(self.bin / "curl", FAKE_CURL)
        self.log = self.repo.tmp / "tools.log"
        self.log.touch()
        self.dest = self.repo.path / ".tools" / "gitleaks"
        self.tarball = gitleaks_tarball(VERSION)
        self.tar_hash = hashlib.sha256(self.tarball).hexdigest()

    def serve(self, listed_hash: str | None):
        (self.dl / ASSET).write_bytes(self.tarball)
        listing = f"{'0' * 64}  gitleaks_{VERSION}_darwin_arm64.tar.gz\n"
        if listed_hash:
            listing += f"{listed_hash}  {ASSET}\n"
        (self.dl / CHECKSUMS).write_text(listing)

    def pin(self, sha: str):
        """Rewrites the pinned hash in this repo's copy of the script."""
        self.script.write_text(self.script.read_text().replace(self.pinned, sha))

    def install(self):
        return self.repo.run(
            "bash", str(self.script),
            env={"PATH": f"{self.bin}:{self.repo.env['PATH']}",
                 "FAKE_DL_DIR": str(self.dl), "FAKE_TOOL_LOG": str(self.log)},
        )

    def test_tarball_matching_the_pinned_hash_and_the_checksums_file_installs(self):
        self.pin(self.tar_hash)
        self.serve(self.tar_hash)
        done = self.install()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"sha256 {self.tar_hash} verified", done.stdout)
        self.assertEqual(self.repo.run(str(self.dest), "version").stdout.strip(), VERSION)
        self.assertTrue(self.dest.stat().st_mode & 0o100)

    def test_tarball_not_matching_the_pinned_hash_is_refused_and_nothing_installed(self):
        self.serve(self.pinned)
        done = self.install()
        self.assertEqual(done.returncode, 1)
        self.assertIn(f"CHECKSUM MISMATCH - {ASSET} hashes to {self.tar_hash}", done.stderr)
        self.assertFalse(self.dest.exists())

    def test_checksums_file_disagreeing_with_the_pinned_hash_is_refused(self):
        self.pin(self.tar_hash)
        self.serve("f" * 64)
        done = self.install()
        self.assertEqual(done.returncode, 1)
        self.assertIn(f"checksums file lists '{'f' * 64}'", done.stderr)
        self.assertFalse(self.dest.exists())

    def test_checksums_file_not_listing_the_asset_is_refused(self):
        self.pin(self.tar_hash)
        self.serve(None)
        done = self.install()
        self.assertEqual(done.returncode, 1)
        self.assertIn("lists 'nothing'", done.stderr)
        self.assertFalse(self.dest.exists())

    def test_only_the_exact_asset_line_of_the_checksums_file_is_used(self):
        self.pin(self.tar_hash)
        self.serve(self.tar_hash)
        listing = (self.dl / CHECKSUMS).read_text()
        (self.dl / CHECKSUMS).write_text(
            f"{'e' * 64}  {ASSET}.sig\n{'d' * 64}  x{ASSET}\n" + listing)
        done = self.install()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue(self.dest.exists())

    def test_pinned_version_already_installed_is_kept_without_downloading(self):
        for reported in (VERSION, f"v{VERSION}"):
            with self.subTest(reported=reported):
                write_executable(self.dest, f"#!/usr/bin/env bash\necho {reported}\n")
                done = self.install()
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn("already installed", done.stdout)
                self.assertEqual(self.log.read_text(), "")

    def test_other_installed_version_is_replaced(self):
        write_executable(self.dest, "#!/usr/bin/env bash\necho 8.0.0\n")
        self.pin(self.tar_hash)
        self.serve(self.tar_hash)
        done = self.install()
        self.assertEqual(done.returncode, 0, done.stderr)
        url = f"https://github.com/gitleaks/gitleaks/releases/download/v{VERSION}/{ASSET}"
        self.assertIn(f"curl {url}", self.log.read_text())
        self.assertEqual(self.repo.run(str(self.dest), "version").stdout.strip(), VERSION)

    def test_unsupported_platform_is_refused_before_downloading(self):
        write_executable(self.bin / "uname", FAKE_UNAME)
        done = self.install()
        self.assertEqual(done.returncode, 1)
        self.assertIn("only linux x86_64 is supported, this is Darwin-arm64", done.stderr)
        self.assertEqual(self.log.read_text(), "")


if __name__ == "__main__":
    unittest.main()
