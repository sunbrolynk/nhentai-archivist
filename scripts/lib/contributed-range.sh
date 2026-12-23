# shellcheck shell=bash
# Sourced by the gate scripts. NHA_BASE is the one base every check measures
# against; local-ci.sh fetches it once per run and the checks it starts reuse
# that fetch.
: "${NHA_BASE:=origin/main}"
export NHA_BASE

# Fetches NHA_BASE when it names a branch on a configured remote, unless this
# run already did. A local branch is used as it stands.
fetch_base() {
    local remote="${NHA_BASE%%/*}"
    [[ "${NHA_FETCHED_BASE:-}" == "$NHA_BASE" ]] && return 0
    if [[ "$NHA_BASE" == */* ]] && git remote | grep -qxF "$remote"; then
        GIT_TERMINAL_PROMPT=0 timeout 30 git -c http.lowSpeedLimit=1000 -c http.lowSpeedTime=10 \
            fetch -q "$remote" "${NHA_BASE#*/}" || {
            echo "  ! could not fetch $NHA_BASE (offline?)" >&2
            return 1
        }
    fi
    export NHA_FETCHED_BASE="$NHA_BASE"
}

# Prints the revisions this branch contributes, as git rev-list arguments: every
# commit on HEAD since it left NHA_BASE. Fails when NHA_BASE is missing or shares
# no history with HEAD, so a check never runs over a range it could not work out.
contributed_range() {
    local base
    base="$(git merge-base "$NHA_BASE" HEAD)" || {
        echo "  ! cannot find where HEAD leaves $NHA_BASE; run git fetch origin" >&2
        return 1
    }
    echo "${base}..HEAD"
}
