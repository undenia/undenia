#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Install a Gemini CLI release from npm for the end-to-end check.
#   install_gemini.sh <lowest|locked|latest|VERSION> <directory>
# locked: npm ci from gemini-cli/package-lock.json (versions and integrity
# pinned); lowest: the version in gemini-cli-versions.txt; latest: the newest
# release. Prints the path of the gemini launcher on the last line.
set -eu
which=$1
dest=$2
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$dest"
case "$which" in
  locked)
    cp "$here/gemini-cli/package.json" "$here/gemini-cli/package-lock.json" "$dest/"
    (cd "$dest" && npm ci --ignore-scripts --no-audit --no-fund)
    ;;
  lowest | latest | [0-9]*)
    if [ "$which" = lowest ]; then
      version=$(sed -n 's/^lowest=//p' "$here/gemini-cli-versions.txt")
    elif [ "$which" = latest ]; then
      version=$(npm view @google/gemini-cli version)
    else
      version=$which
    fi
    (cd "$dest" && npm install --ignore-scripts --no-audit --no-fund --no-save \
      "@google/gemini-cli@$version")
    ;;
  *)
    echo "usage: $0 <lowest|locked|latest|VERSION> <directory>" >&2
    exit 2
    ;;
esac
"$dest/node_modules/.bin/gemini" --version >&2
echo "$dest/node_modules/.bin/gemini"
