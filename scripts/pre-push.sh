#!/usr/bin/env bash
# The pre-push gate: runs scripts/local-ci.sh on the commit being pushed and
# blocks the push if anything fails. Git passes the pushed refs on stdin, one
# "<local ref> <local sha> <remote ref> <remote sha>" line each (githooks(5)).
# NHA_SKIP_PREPUSH=1 skips the gate.
set -euo pipefail

refs="$(cat)"

if [[ -n "$(git status --porcelain)" ]]; then
    echo "pre-push: BLOCKED - uncommitted changes in $(pwd). The gate would test files the push does not send." >&2
    git status --short >&2
    exit 1
fi

if [[ "${NHA_SKIP_PREPUSH:-0}" == "1" ]]; then
    echo "pre-push: GATE SKIPPED (NHA_SKIP_PREPUSH=1); nothing was checked before this push" >&2
    exit 0
fi

# The gate tests the checked-out commit, so every ref pushed must be that commit.
head="$(git rev-parse HEAD)"
pushing_code=0
while read -r local_ref local_sha _ _; do
    [[ -n "$local_ref" && ! "$local_sha" =~ ^0+$ ]] || continue
    pushing_code=1
    commit="$(git rev-parse -q --verify "${local_sha}^{commit}")" \
        || { echo "pre-push: BLOCKED - cannot resolve $local_ref ($local_sha) to a commit." >&2; exit 1; }
    if [[ "$commit" != "$head" ]]; then
        echo "pre-push: BLOCKED - $local_ref is at ${commit:0:12} but HEAD is ${head:0:12}; the gate would test a commit the push does not send. Check out what you push." >&2
        exit 1
    fi
done <<< "$refs"
if [[ "$pushing_code" == "0" ]]; then
    echo "pre-push: branch deletion only, nothing to test, allowing."
    exit 0
fi

cd "$(git rev-parse --show-toplevel)"
if ! bash scripts/local-ci.sh; then
    echo "" >&2
    echo "pre-push: LOCAL CI FAILED, push blocked." >&2
    exit 1
fi

echo "pre-push: local CI green, allowing push."
