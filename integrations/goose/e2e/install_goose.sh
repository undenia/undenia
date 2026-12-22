#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Install the official Goose CLI release binary, checked by SHA-256.
#
#   e2e/install_goose.sh lowest|locked|hooks-lowest|latest DEST_DIR
#
# lowest, locked and hooks-lowest come from e2e/goose-versions.txt (version + checksum
# pinned in the repository). latest asks the GitHub API for the newest release
# and checks the archive against the digest GitHub recorded at upload; it needs
# GH_TOKEN (any token that can read public repositories).
set -euo pipefail

which=${1:?usage: install_goose.sh lowest|locked|hooks-lowest|latest DEST_DIR}
dest=${2:?usage: install_goose.sh lowest|locked|hooks-lowest|latest DEST_DIR}
repo=aaif-goose/goose
asset=goose-x86_64-unknown-linux-gnu.tar.bz2
here=$(cd "$(dirname "$0")" && pwd)

case "$which" in
  lowest|locked|hooks-lowest)
    read -r version sha256 < <(awk -v n="$which" '$1 == n { print $2, $3 }' "$here/goose-versions.txt")
    ;;
  latest)
    # Newest published vX.Y.Z release (the moving "stable" and "canary" tags
    # are releases too, so /releases/latest is not used).
    release=$(gh api "repos/$repo/releases?per_page=30" --jq \
      '[.[] | select(.draft == false and .prerelease == false
                     and (.tag_name | test("^v[0-9]+\\.[0-9]+\\.[0-9]+$")))][0]')
    version=$(jq -r '.tag_name | ltrimstr("v")' <<<"$release")
    sha256=$(jq -r --arg a "$asset" '.assets[] | select(.name == $a) | .digest // empty' <<<"$release")
    sha256=${sha256#sha256:}
    ;;
  *)
    echo "unknown version set: $which" >&2
    exit 2
    ;;
esac
if [[ -z "${version:-}" || ! "${sha256:-}" =~ ^[0-9a-f]{64}$ ]]; then
  echo "no version or checksum for '$which'" >&2
  exit 1
fi

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
curl -fsSL --retry 3 -o "$tmp/$asset" "https://github.com/$repo/releases/download/v$version/$asset"
echo "$sha256  $tmp/$asset" | sha256sum -c -
mkdir -p "$dest"
mkdir "$tmp/x"
tar -xjf "$tmp/$asset" -C "$tmp/x"
bin=$(find "$tmp/x" -type f -name goose | head -n 1)
[[ -n "$bin" ]] || { echo "no goose binary in $asset" >&2; exit 1; }
install -m 0755 "$bin" "$dest/goose"
echo "installed goose $("$dest/goose" --version | tr -d ' ') ($which) in $dest"
