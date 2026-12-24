#!/usr/bin/env bash
# Fails only on advisories a change introduces; advisories already in the same
# lock on the base are reported, not blocking. A lock the base does not have
# yet has no baseline, so every advisory in it blocks. A blocking advisory
# passes only when audit-waivers.txt lists it as `<advisory-id> <reason>`.
# A pip-audit failure (offline, an unauditable package) fails the step. The
# cache is per run, so an offline run fails instead of reading stale answers.
# Usage: scripts/audit-new-advisories.sh <lock>...   (base ref: NHA_BASE, default origin/main)
set -euo pipefail

repo_root="$(git rev-parse --show-toplevel)"
cd "$repo_root"
# shellcheck source=scripts/lib/contributed-range.sh
source scripts/lib/contributed-range.sh
base="$NHA_BASE"
if ! git rev-parse --verify -q "$base^{commit}" >/dev/null; then
    echo "  ! base $base does not exist; set NHA_BASE to a branch that does" >&2
    exit 1
fi
[[ $# -gt 0 ]] || { echo "  ! usage: $0 <lock>..." >&2; exit 1; }

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

waived="$tmp/waived"
: > "$waived"
if [[ -f audit-waivers.txt ]]; then
    # The second test keeps a last line that has no trailing newline.
    while read -r id reason || [[ -n "$id" ]]; do
        [[ -z "$id" || "$id" == \#* ]] && continue
        if [[ -z "$reason" ]]; then
            echo "  ! audit-waivers.txt: $id has no reason" >&2
            exit 1
        fi
        echo "$id" >> "$waived"
    done < audit-waivers.txt
fi

# Prints `name==version advisory-id` per advisory, sorted.
audit() {
    local out="$tmp/out.json"
    # A crash must not leave the previous lock's report to be read.
    rm -f "$out"
    pip-audit --strict --require-hashes --disable-pip --cache-dir "$tmp/cache" -f json -r "$1" -o "$out" >/dev/null 2>"$tmp/err" || true
    python3 -I - "$out" <<'PY' || { cat "$tmp/err" >&2; echo "  ! pip-audit failed on $1" >&2; return 1; }
import json, sys
for d in json.load(open(sys.argv[1]))["dependencies"]:
    for v in d.get("vulns", []):
        print(f'{d["name"]}=={d["version"]} {v["id"]}')
PY
}

status=0
for lock in "$@"; do
    audit "$lock" > "$tmp/now.raw"
    sort -u "$tmp/now.raw" > "$tmp/now"
    if git show "$base:$lock" > "$tmp/base.txt" 2>/dev/null; then
        audit "$tmp/base.txt" > "$tmp/was.raw"
        sort -u "$tmp/was.raw" > "$tmp/was"
    else
        echo "$lock: not on $base, so every advisory in it blocks"
        : > "$tmp/was"
    fi
    known="$(comm -12 "$tmp/now" "$tmp/was")"
    new="$(comm -23 "$tmp/now" "$tmp/was" | awk 'FILENAME == ARGV[1] { w[$1]; next } !($2 in w)' "$waived" -)"
    waived_here="$(comm -23 "$tmp/now" "$tmp/was" | awk 'FILENAME == ARGV[1] { w[$1]; next } ($2 in w)' "$waived" -)"
    if [[ -n "$known" ]]; then
        echo "$lock: already on $base (not blocking, update through the normal path):"
        echo "$known" | sed 's/^/  /'
    fi
    if [[ -n "$waived_here" ]]; then
        echo "$lock: waived in audit-waivers.txt:"
        echo "$waived_here" | sed 's/^/  /'
    fi
    if [[ -n "$new" ]]; then
        echo "$lock: NEW advisories introduced by this change:" >&2
        echo "$new" | sed 's/^/  /' >&2
        status=1
    else
        echo "$lock: no new advisories"
    fi
done
exit "$status"
