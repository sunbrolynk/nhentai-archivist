#!/usr/bin/env bash
# The authoritative gate. The pre-push hook and the GitHub workflow both run it.
# A step with nothing to check yet prints one n/a line. SKIP_SECRETS=1 and
# SKIP_DOCKER=1 each leave a step NOT RUN; a run that skipped
# anything exits 3, never reports ALL LOCAL CI GREEN and never records a receipt.
# NHA_BASE is the base every check measures against (default origin/main).
# Runs are serialised across worktrees: a second run waits for the first.
set -euo pipefail

repo_root="$(git rev-parse --show-toplevel)"
cd "$repo_root"

# Every base-relative check and the receipt key measure against NHA_BASE, so it
# is fetched once here; a stale base would miss whatever just landed on main.
export GIT_TERMINAL_PROMPT=0
# shellcheck source=scripts/lib/contributed-range.sh
source scripts/lib/contributed-range.sh
if ! fetch_base; then
    echo "local-ci: could not fetch $NHA_BASE (offline?); the checks would measure a stale base, failing" >&2
    exit 1
fi

git_common="$(git rev-parse --path-format=absolute --git-common-dir)"

# A full green run on a clean tree records a receipt for the exact commit and
# base it tested, so the pre-push run right after a manual run does not repeat
# it. The commit, not just its tree, because the secret and changelog checks
# read history and messages too.
receipt_dir="$git_common/nha-ci-receipts"
receipt=""
if [[ -z "$(git status --porcelain)" ]]; then
    receipt_base="$(git rev-parse -q --verify "${NHA_BASE}^{commit}" || echo none)"
    receipt="$receipt_dir/$(git rev-parse HEAD)-${receipt_base}-full"
    if [[ -f "$receipt" ]]; then
        echo "local-ci: this exact commit already passed the full gate ($(cat "$receipt")); not rerunning"
        exit 0
    fi
fi

# fd 9 holds the lock until this script and every child that inherited it exit.
if ! command -v flock >/dev/null 2>&1; then
    echo "local-ci: flock not found (util-linux); cannot serialise runs, failing" >&2
    exit 1
fi
lock_file="$git_common/local-ci.lock"
exec 9>>"$lock_file"
if ! flock -n 9; then
    echo "local-ci: another run holds the gate lock ($lock_file):" >&2
    echo "    $(cat "$lock_file" 2>/dev/null || echo unknown)" >&2
    echo "local-ci: waiting for it to finish (pid $$, $repo_root)..." >&2
    flock 9
    echo "local-ci: lock acquired, starting" >&2
fi
: > "$lock_file"
echo "pid $$ in $repo_root since $(date '+%F %T')" >> "$lock_file"

section() { echo; echo "== $1 =="; }
not_applicable() { echo; echo "== $1: n/a ($2) =="; }
skipped=()
not_run() {
    echo; echo "== $1: NOT RUN ($2=1), $3 ==" >&2
    skipped+=("$2")
}
not_wired() {
    echo "local-ci: $1 exists but the $2 checks are not part of this script, failing" >&2
    exit 1
}

# ----------------------------------------------------------------- python ----
if [[ -f pyproject.toml ]]; then
    if ! command -v python3.12 >/dev/null 2>&1; then
        echo "local-ci: pyproject.toml exists but python3.12 is not installed, failing" >&2
        exit 1
    fi
    section "python: venv from the hash-pinned locks"
    # --clear: a package dropped from a lock must not linger and keep an import working.
    python3.12 -m venv --clear .venv
    # The lock list comes from the lock sync check, so the two never disagree.
    lock_list="$(python3.12 scripts/check-lock-sync.py --list)"
    mapfile -t locks <<< "$lock_list"
    install_args=()
    for lock in "${locks[@]}"; do install_args+=(-r "$lock"); done
    .venv/bin/python -m pip install -q --disable-pip-version-check --require-hashes \
        --no-deps --only-binary :all: "${install_args[@]}"
    export PATH="$repo_root/.venv/bin:$PATH"

    section "python: lock sync"
    python scripts/check-lock-sync.py

    section "python: ruff"
    ruff check app tests scripts

    section "python: mypy"
    mypy

    section "python: bandit (high severity, any confidence)"
    bandit -q -c pyproject.toml -r app migrations --severity-level high --confidence-level all
    section "python: bandit (medium severity, medium confidence)"
    bandit -q -c pyproject.toml -r app migrations --severity-level medium --confidence-level medium

    section "python: pip-audit (advisories new against $NHA_BASE)"
    bash scripts/audit-new-advisories.sh "${locks[@]}"

    if [[ ! -f alembic.ini ]]; then
        echo "local-ci: pyproject.toml exists but there is no alembic.ini, so the migration checks are not wired, failing" >&2
        exit 1
    fi
    section "python: alembic single head"
    heads="$(alembic heads)"
    echo "$heads"
    head_count=0
    while read -r line; do
        if [[ "$line" == *"(head)"* ]]; then
            head_count=$((head_count + 1))
        fi
    done <<< "$heads"
    if [[ "$head_count" -ne 1 ]]; then
        echo "local-ci: alembic has $head_count heads, expected exactly 1, failing" >&2
        exit 1
    fi

    section "python: pytest (not network)"
    # tests/scripts runs under unittest below; collecting it here would run it twice.
    pytest -m "not network" -q --ignore=tests/scripts
else
    not_applicable python "no pyproject.toml yet"
fi

# ----------------------------------------------------------- script tests ----
if [[ -d tests/scripts ]]; then
    section "script tests: unittest (tests/scripts)"
    python3 -m unittest discover -s tests/scripts -t .
else
    not_applicable "script tests" "no tests/scripts yet"
fi

# ---------------------------------------------------------------- secrets ----
if [[ "${SKIP_SECRETS:-0}" == "1" ]]; then
    not_run secrets SKIP_SECRETS "NO SECRET SCAN RAN"
else
    section "secrets: gitleaks (contributed commits)"
    bash scripts/check-secrets.sh
fi

# -------------------------------------------------------------- changelog ----
section "changelog: product changes carry a changelog.d fragment or 'Changelog: none'"
bash scripts/check-changelog.sh

# --------------------------------------------------------------- frontend ----
if [[ -f frontend/package.json ]]; then
    not_wired frontend/package.json frontend
else
    not_applicable frontend "no frontend/package.json yet"
fi

# ----------------------------------------------------------------- docker ----
# The active context may be a remote engine reached over SSH: the build context
# is uploaded to it, and a bind mount would name a path on that machine, so the
# check only builds and inspects the image.
if [[ "${SKIP_DOCKER:-0}" == "1" ]]; then
    not_run docker SKIP_DOCKER "NO IMAGE WAS BUILT"
elif [[ -f Dockerfile ]]; then
    if ! command -v docker >/dev/null 2>&1; then
        echo "local-ci: a Dockerfile exists but docker is not installed, failing" >&2
        exit 1
    fi
    docker_context="$(docker context show)"
    image_tag="nha-local-ci:$$"
    section "docker: build Dockerfile on context '$docker_context'"
    docker build -t "$image_tag" .
    image_id="$(docker image inspect --format '{{.Id}}' "$image_tag")"
    echo "docker: built $image_id on context '$docker_context'"
    # Removing by tag only untags when another tag shares the image.
    docker image rm "$image_tag" >/dev/null
else
    not_applicable docker "no Dockerfile"
fi

echo
if [[ ${#skipped[@]} -gt 0 ]]; then
    echo "local-ci: every step that ran passed, but NOT RUN: ${skipped[*]}; this is not a green gate and no receipt was recorded" >&2
    # Non-zero, so a push or a workflow never treats a partial run as the gate.
    exit 3
elif [[ -n "$(git status --porcelain)" ]]; then
    echo "local-ci: every step passed on a tree with uncommitted changes; this vouches for no commit and no receipt was recorded"
else
    echo "local-ci: ALL LOCAL CI GREEN"
    if [[ -n "$receipt" ]]; then
        if ! { mkdir -p "$receipt_dir" && date -Iseconds > "$receipt"; }; then
            echo "local-ci: WARNING could not write the receipt $receipt; the next run will repeat the gate" >&2
        fi
    fi
fi
