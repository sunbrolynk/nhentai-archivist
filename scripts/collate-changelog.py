#!/usr/bin/env python3
"""Fold changelog.d/ fragments into CHANGELOG.md under a dated version heading.

A change adds one file, changelog.d/<slug>.<section>.md, where section is
added, changed, fixed, removed or security. Its content is the bullet exactly
as it should read in CHANGELOG.md. At release time this moves everything under
[Unreleased], plus every fragment (filename order), into a new
"## [<version>] - <date>" section, leaves [Unreleased] empty and deletes the
fragments. A version that is already in CHANGELOG.md is refused, so a second
run changes nothing. --dry-run prints the result instead of writing it.

Usage: scripts/collate-changelog.py <version> [--dry-run] [--root DIR]
"""

# Standard library
import argparse
import datetime
import os
import re
import sys
from pathlib import Path

SECTIONS = ["Added", "Changed", "Fixed", "Removed", "Security"]
HEADING = "## [Unreleased]\n"
SECTION_NAMES = "|".join(s.lower() for s in SECTIONS)
FRAGMENT = re.compile(rf"^.+\.({SECTION_NAMES})\.md$")
SEMVER = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")


def read_fragments(frag_dir: Path) -> list[tuple[Path, str, str]]:
    found = []
    for path in sorted(frag_dir.glob("*.md")):
        # Same rule as the fragment globs in scripts/check-changelog.sh.
        match = FRAGMENT.match(path.name)
        if not match:
            sys.exit(f"{path}: name must be <slug>.<{SECTION_NAMES}>.md")
        section = match[1].capitalize()
        text = path.read_text().strip("\n")
        if not text:
            sys.exit(f"{path}: empty fragment")
        found.append((path, section, text))
    return found


def collate(
    changelog: str, fragments: list[tuple[Path, str, str]], version: str, date: str
) -> str:
    if re.search(rf"^## \[{re.escape(version)}\]", changelog, flags=re.MULTILINE):
        sys.exit(f"CHANGELOG.md already has a [{version}] section")
    start = changelog.find(HEADING)
    if start < 0:
        sys.exit("CHANGELOG.md has no '## [Unreleased]' heading")
    start += len(HEADING)
    end = changelog.find("\n## [", start)
    end = len(changelog) if end < 0 else end + 1
    parts = re.split(r"^### (.+)\n", changelog[start:end], flags=re.MULTILINE)
    headings = parts[1::2]
    for heading in headings:
        if headings.count(heading) > 1:
            sys.exit(f"[Unreleased] has more than one '### {heading}' heading; merge them first")
    sections = {parts[i]: parts[i + 1].strip("\n") for i in range(1, len(parts), 2)}
    for _, section, text in fragments:
        sections[section] = f"{sections[section]}\n\n{text}" if sections.get(section) else text
    ordered = sorted(
        (n for n in sections if sections[n]),
        key=lambda n: SECTIONS.index(n) if n in SECTIONS else len(SECTIONS),
    )
    if not ordered and not parts[0].strip():
        sys.exit("nothing to release: [Unreleased] is empty and there are no fragments")
    pre = "\n" + parts[0].strip("\n") + "\n" if parts[0].strip() else ""
    body = f"\n## [{version}] - {date}\n" + pre
    body += "".join(f"\n### {n}\n\n{sections[n]}\n" for n in ordered)
    return changelog[:start] + body + ("\n" if end < len(changelog) else "") + changelog[end:]


def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    ap.add_argument("version", help="SemVer version for the new section, e.g. 1.2.0")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    args = ap.parse_args()
    if not SEMVER.match(args.version):
        sys.exit(f"{args.version}: not a SemVer version")
    changelog_path = args.root / "CHANGELOG.md"
    fragments = read_fragments(args.root / "changelog.d")
    date = datetime.date.today().isoformat()
    result = collate(changelog_path.read_text(), fragments, args.version, date)
    if args.dry_run:
        print(result, end="")
        return
    tmp = changelog_path.with_name(changelog_path.name + ".tmp")
    tmp.write_text(result)
    os.replace(tmp, changelog_path)
    for path, _, _ in fragments:
        path.unlink()
    print(f"collated {len(fragments)} fragment(s) into [{args.version}]")


if __name__ == "__main__":
    main()
