#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Install the official agentgateway release binary, checked against a pinned
# SHA-256 (lowest, locked) or the checksum published with the release (latest).
#
#   e2e/install_agentgateway.sh lowest|locked|latest DEST_DIR
#
# Writes DEST_DIR/agentgateway, DEST_DIR/version and DEST_DIR/image (the
# official image reference, pinned by digest for lowest and locked, for the
# docker and compose runs). lowest and locked come from
# e2e/agentgateway-versions.txt; latest is the highest vX.Y.Z tag of the
# repository (pre-releases excluded). Needs curl, git and sha256sum.
set -euo pipefail

which=${1:?usage: install_agentgateway.sh lowest|locked|latest DEST_DIR}
dest=${2:?usage: install_agentgateway.sh lowest|locked|latest DEST_DIR}
repo=https://github.com/agentgateway/agentgateway
here=$(cd "$(dirname "$0")" && pwd)

case "$which" in
  lowest|locked)
    read -r version sha digest < <(awk -v n="$which" '$1 == n { print $2, $3, $4 }' "$here/agentgateway-versions.txt")
    image="cr.agentgateway.dev/agentgateway:v$version@$digest"
    ;;
  latest)
    version=$(git ls-remote --tags --refs "$repo" 'v*' | awk -F/ '{ print $3 }' \
      | grep -E '^v[0-9]+\.[0-9]+\.[0-9]+$' | sed 's/^v//' | sort -V | tail -n 1)
    sha=$(curl -fsSL --retry 3 "$repo/releases/download/v$version/agentgateway-linux-amd64.sha256" | awk '{ print $1 }')
    image="cr.agentgateway.dev/agentgateway:v$version"
    ;;
  *)
    echo "unknown version set: $which" >&2
    exit 2
    ;;
esac
if [[ -z "${version:-}" || ! "${sha:-}" =~ ^[0-9a-f]{64}$ ]]; then
  echo "no version or checksum for '$which'" >&2
  exit 1
fi

mkdir -p "$dest"
curl -fsSL --retry 3 -o "$dest/agentgateway.part" "$repo/releases/download/v$version/agentgateway-linux-amd64"
echo "$sha  $dest/agentgateway.part" | sha256sum -c --quiet -
mv "$dest/agentgateway.part" "$dest/agentgateway"
chmod 0755 "$dest/agentgateway"
echo "$version" >"$dest/version"
echo "$image" >"$dest/image"
echo "installed agentgateway $("$dest/agentgateway" -V) ($which, $image) in $dest"
