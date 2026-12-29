#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Install a release of Letta Code from npm for the tests.
#   install_letta.sh <lowest|tested|latest|VERSION> <directory>
# lowest and tested: the versions in letta-versions.txt; latest: the newest
# release. The package pins its own dependencies. Prints the path of the letta
# launcher on the last line.
set -eu
which=$1
dest=$2
here=$(cd "$(dirname "$0")" && pwd)
case "$which" in
  lowest | tested) version=$(sed -n "s/^$which=//p" "$here/letta-versions.txt") ;;
  latest | [0-9]*) version=$which ;;
  *)
    echo "usage: $0 <lowest|tested|latest|VERSION> <directory>" >&2
    exit 2
    ;;
esac
mkdir -p "$dest"
echo '{"private": true}' >"$dest/package.json"
(cd "$dest" && npm install --ignore-scripts --no-audit --no-fund \
  "@letta-ai/letta-code@$version")
"$dest/node_modules/.bin/letta" --version >&2
echo "$dest/node_modules/.bin/letta"
