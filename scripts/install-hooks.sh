#!/usr/bin/env bash
# Writes the git hooks into the shared git directory, so every worktree uses
# them. Safe to rerun: each hook is rewritten with the same content.
set -euo pipefail

hooks_dir="$(git rev-parse --path-format=absolute --git-common-dir)/hooks"
mkdir -p "$hooks_dir"

guard='g="$(git rev-parse --git-common-dir)/hooks/nha-guard"'

write_hook() {
    local name="$1" body="$2"
    printf '#!/usr/bin/env bash\nset -euo pipefail\n%s\n' "$body" > "$hooks_dir/$name"
    chmod 0755 "$hooks_dir/$name"
    echo "install-hooks: wrote $hooks_dir/$name"
}

write_hook commit-msg "$guard
if [[ -x \"\$g\" ]]; then \"\$g\" msg \"\$1\"; fi"

write_hook pre-commit "$guard
if [[ -x \"\$g\" ]]; then \"\$g\" staged; fi"

write_hook pre-merge-commit "$guard
if [[ -x \"\$g\" ]]; then \"\$g\" staged; fi
c=\"\$(git rev-parse --show-toplevel)/scripts/check-changelog.sh\"
[[ -f \"\$c\" ]] || exit 0
# git merge exports GITHEAD_<sha> for every head it merges.
for v in \$(compgen -e); do
    [[ \"\$v\" == GITHEAD_* ]] || continue
    bash \"\$c\" \"HEAD..\${v#GITHEAD_}\"
done"

write_hook pre-push "refs=\"\$(cat)\"
$guard
if [[ -x \"\$g\" ]]; then printf '%s\\n' \"\$refs\" | \"\$g\" push; fi
gate=\"\$(git rev-parse --show-toplevel)/scripts/pre-push.sh\"
if [[ ! -f \"\$gate\" ]]; then
    echo \"pre-push: BLOCKED - \$gate is missing; merge origin/main into this branch first.\" >&2
    exit 1
fi
printf '%s\\n' \"\$refs\" | bash \"\$gate\" \"\$@\""
