#!/usr/bin/env bash
# Scans only the commits this branch contributes, so accepted findings in old
# upstream history never block a change while a secret about to be introduced
# still does. GITLEAKS_RANGE overrides the range. A missing scanner, or a scan
# that covers zero commits of a range that holds some, fails; only a HEAD with
# no commits of its own passes unscanned. SKIP_SECRETS=1 in local-ci.sh is the
# only opt-out.
set -euo pipefail

repo_root="$(git rev-parse --show-toplevel)"
cd "$repo_root"

gitleaks="$repo_root/.tools/gitleaks"
if [[ ! -x "$gitleaks" ]]; then
    echo "  ! $gitleaks not found; run scripts/install-tools.sh" >&2
    exit 1
fi

# shellcheck source=scripts/lib/contributed-range.sh
source "$repo_root/scripts/lib/contributed-range.sh"
contributed="$(contributed_range)"
gl_range="${GITLEAKS_RANGE:-$contributed}"
read -ra gl_revs <<< "$gl_range"
echo "  range: $gl_range"
# gitleaks walks `git log -p`, which shows no patch for a merge commit.
gl_expected="$(git rev-list --count --no-merges "${gl_revs[@]}")"
if [[ "$gl_expected" -eq 0 ]]; then
    ahead="$(git rev-list --count "$contributed")"
    if [[ "$ahead" -eq 0 ]]; then
        echo "  HEAD has no commits ahead of $NHA_BASE, nothing to scan"
        exit 0
    fi
    echo "  ! the range holds no commits with changes, but HEAD is $ahead commit(s) ahead of $NHA_BASE; nothing would be scanned, failing" >&2
    exit 1
fi

gl_log="$(mktemp)"
trap 'rm -f "$gl_log"' EXIT
gl_status=0
"$gitleaks" git --config="$repo_root/.gitleaks.toml" \
    --log-opts="$gl_range" --no-banner --no-color --redact "$repo_root" > "$gl_log" 2>&1 || gl_status=$?
cat "$gl_log"
if [[ "$gl_status" -ne 0 ]]; then
    exit "$gl_status"
fi

gl_scanned="$(sed -nE 's/.* ([0-9]+) commits scanned.*/\1/p' "$gl_log")"
if [[ "${gl_scanned:-0}" -eq 0 ]]; then
    echo "  ! gitleaks scanned ${gl_scanned:-no} commits but the range holds $gl_expected; the scan saw nothing, failing" >&2
    exit 1
fi
