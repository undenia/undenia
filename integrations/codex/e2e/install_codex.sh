#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Install a Codex CLI release from npm for the end-to-end check.
#   install_codex.sh <lowest|locked|latest|VERSION> <directory>
# locked: npm ci from codex/package-lock.json (versions and integrity pinned);
# lowest: the version in codex-versions.txt; latest: the newest release.
# Prints the path of the codex launcher on the last line.
set -eu
which=$1
dest=$2
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$dest"
case "$which" in
  locked)
    cp "$here/codex/package.json" "$here/codex/package-lock.json" "$dest/"
    (cd "$dest" && npm ci --ignore-scripts --no-audit --no-fund)
    ;;
  lowest | latest | [0-9]*)
    if [ "$which" = lowest ]; then
      version=$(sed -n 's/^lowest=//p' "$here/codex-versions.txt")
    elif [ "$which" = latest ]; then
      version=$(npm view @openai/codex version)
    else
      version=$which
    fi
    (cd "$dest" && npm install --ignore-scripts --no-audit --no-fund --no-save \
      "@openai/codex@$version")
    ;;
  *)
    echo "usage: $0 <lowest|locked|latest|VERSION> <directory>" >&2
    exit 2
    ;;
esac
"$dest/node_modules/.bin/codex" --version >&2
echo "$dest/node_modules/.bin/codex"
