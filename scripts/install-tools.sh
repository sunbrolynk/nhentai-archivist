#!/usr/bin/env bash
# Installs the pinned gitleaks binary to .tools/gitleaks for scripts/check-secrets.sh.
# The tarball must match both the hash pinned here and the release's checksums
# file, so a replaced release asset fails instead of installing.
set -euo pipefail

version="8.30.1"
asset="gitleaks_${version}_linux_x64.tar.gz"
sha256="551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb"
url="https://github.com/gitleaks/gitleaks/releases/download/v${version}"

repo_root="$(git rev-parse --show-toplevel)"
dest="$repo_root/.tools/gitleaks"

if [[ "$(uname -s)-$(uname -m)" != "Linux-x86_64" ]]; then
    echo "install-tools: only linux x86_64 is supported, this is $(uname -s)-$(uname -m)" >&2
    exit 1
fi

if [[ -x "$dest" ]]; then
    installed="$("$dest" version)" || installed=""
    if [[ "$installed" == "$version" || "$installed" == "v$version" ]]; then
        echo "install-tools: gitleaks $version already installed at $dest"
        exit 0
    fi
fi

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
mkdir "$work/dl" "$work/extract"

curl -fsSL --proto '=https' --tlsv1.2 -o "$work/dl/$asset" "$url/$asset"
curl -fsSL --proto '=https' --tlsv1.2 -o "$work/dl/checksums.txt" "$url/gitleaks_${version}_checksums.txt"

listed="$(awk -v a="$asset" '$2 == a { print $1 }' "$work/dl/checksums.txt")"
actual="$(sha256sum "$work/dl/$asset")"
actual="${actual%% *}"
if [[ "$listed" != "$sha256" ]]; then
    echo "install-tools: CHECKSUM MISMATCH - the release checksums file lists '${listed:-nothing}' for $asset, expected $sha256" >&2
    exit 1
fi
if [[ "$actual" != "$sha256" ]]; then
    echo "install-tools: CHECKSUM MISMATCH - $asset hashes to $actual, expected $sha256" >&2
    exit 1
fi

tar -xzf "$work/dl/$asset" -C "$work/extract" gitleaks
mkdir -p "$repo_root/.tools"
install -m 0755 "$work/extract/gitleaks" "$dest"
echo "install-tools: gitleaks $version installed at $dest (sha256 $sha256 verified)"
