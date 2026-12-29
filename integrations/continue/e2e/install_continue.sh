#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Install a release of Continue's command line from npm for the tests.
#   install_continue.sh <lowest|tested|latest|VERSION> <directory>
# lowest and tested: the versions in continue-versions.txt; latest: the newest
# release. Its optional packages (image binaries, LGPL) are left out. Prints
# the path of the cn launcher on the last line.
set -eu
which=$1
dest=$2
here=$(cd "$(dirname "$0")" && pwd)
case "$which" in
  lowest | tested) version=$(sed -n "s/^$which=//p" "$here/continue-versions.txt") ;;
  latest | [0-9]*) version=$which ;;
  *)
    echo "usage: $0 <lowest|tested|latest|VERSION> <directory>" >&2
    exit 2
    ;;
esac
mkdir -p "$dest"
echo '{"private": true}' >"$dest/package.json"
(cd "$dest" && npm install --ignore-scripts --omit=optional --no-audit --no-fund \
  "@continuedev/cli@$version")
"$dest/node_modules/.bin/cn" --version >&2
echo "$dest/node_modules/.bin/cn"
