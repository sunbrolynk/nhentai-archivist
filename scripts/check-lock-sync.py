#!/usr/bin/env python3
"""Fails when a lock has drifted from its input file.

For every requirements*.in at the repo root: each line is an exact `name==version`
pin (or a `-c` constraint), and that pin appears with the same version in the
matching .txt. Every entry in each .txt carries at least one sha256 hash, and
a package in more than one lock has the same version in each, since the gate
installs them into one venv. `--list` prints the locks, one per line, for the
gate to install.
"""

# Standard library
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)")


def normalise(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def read_lock(path: Path, errors: list[str]) -> dict[str, str]:
    pins: dict[str, str] = {}
    hashed: set[str] = set()
    current = ""
    for line in path.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[0].isspace():
            if current and "--hash=sha256:" in line:
                hashed.add(current)
            continue
        match = PIN.match(line)
        if not match:
            errors.append(f"{path.name}: not an exact pin: {line!r}")
            current = ""
            continue
        current = normalise(match[1])
        pins[current] = match[2]
    for name in pins.keys() - hashed:
        errors.append(f"{path.name}: {name}=={pins[name]} has no sha256 hash")
    return pins


def main() -> int:
    errors: list[str] = []
    inputs = sorted(ROOT.glob("requirements*.in"))
    if not inputs:
        errors.append("no requirements*.in found")
    elif sys.argv[1:] == ["--list"]:
        print("\n".join(source.with_suffix(".txt").name for source in inputs))
        return 0
    first_seen: dict[str, tuple[str, str]] = {}
    for source in inputs:
        lock = source.with_suffix(".txt")
        if not lock.is_file():
            errors.append(f"{source.name}: its lock {lock.name} is missing")
            continue
        locked = read_lock(lock, errors)
        for name, version in locked.items():
            other_version, other_lock = first_seen.setdefault(name, (version, lock.name))
            if other_version != version:
                errors.append(f"{name} is {other_version} in {other_lock} but {version} in "
                              f"{lock.name}; one venv cannot hold both")
        for line in source.read_text().splitlines():
            line = line.partition("#")[0].strip()
            if not line or line.startswith("-c "):
                continue
            match = PIN.match(line)
            if not match or match.end() != len(line):
                errors.append(f"{source.name}: not an exact name==version pin: {line!r}")
                continue
            name, version = normalise(match[1]), match[2]
            if locked.get(name) != version:
                found = locked.get(name, "absent")
                errors.append(f"{source.name}: {name}=={version} but {lock.name} has {found}")
    for error in errors:
        print(f"  ! {error}", file=sys.stderr)
    if errors:
        print("check-lock-sync: locks out of step with their .in files, failing", file=sys.stderr)
        return 1
    print(f"  {len(inputs)} lock(s) in step with their .in files, every entry hashed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
