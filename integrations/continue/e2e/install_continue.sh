#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Install a release of Continue's command line from npm for the tests.
#   install_continue.sh <lowest|locked|latest|VERSION> <directory>
# locked: npm ci from continue-cli/package-lock.json (versions and integrity
# pinned); lowest: the version in continue-versions.txt; latest: the newest
# release. Prints the path of the cn launcher on the last line.
set -eu
which=$1
dest=$2
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$dest"
case "$which" in
  locked)
    cp "$here/continue-cli/package.json" "$here/continue-cli/package-lock.json" "$dest/"
    (cd "$dest" && npm ci --ignore-scripts --no-audit --no-fund)
    ;;
  lowest | latest | [0-9]*)
    if [ "$which" = lowest ]; then
      version=$(sed -n 's/^lowest=//p' "$here/continue-versions.txt")
    elif [ "$which" = latest ]; then
      version=$(npm view @continuedev/cli version)
    else
      version=$which
    fi
    (cd "$dest" && npm install --ignore-scripts --no-audit --no-fund --no-save \
      "@continuedev/cli@$version")
    ;;
  *)
    echo "usage: $0 <lowest|locked|latest|VERSION> <directory>" >&2
    exit 2
    ;;
esac
"$dest/node_modules/.bin/cn" --version >&2
echo "$dest/node_modules/.bin/cn"
