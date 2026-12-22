#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Install the official OpenTelemetry Collector contrib distribution from its
# official image, pinned by digest.
#
#   e2e/install_otelcol.sh lowest|locked|latest DEST_DIR
#
# Writes DEST_DIR/otelcol-contrib (the binary, copied out of the image) and
# DEST_DIR/image (the image reference, tag@digest, for the docker and compose
# runs). lowest and locked come from e2e/otelcol-versions.txt; latest is the
# newest X.Y.Z tag on Docker Hub, with the digest Docker Hub reports for it.
# Needs docker, curl and jq.
set -euo pipefail

which=${1:?usage: install_otelcol.sh lowest|locked|latest DEST_DIR}
dest=${2:?usage: install_otelcol.sh lowest|locked|latest DEST_DIR}
repo=otel/opentelemetry-collector-contrib
here=$(cd "$(dirname "$0")" && pwd)

case "$which" in
  lowest|locked)
    read -r version digest < <(awk -v n="$which" '$1 == n { print $2, $3 }' "$here/otelcol-versions.txt")
    ;;
  latest)
    tags=$(curl -fsSL --retry 3 \
      "https://hub.docker.com/v2/repositories/$repo/tags?page_size=100&ordering=last_updated")
    version=$(jq -r '.results[].name | select(test("^[0-9]+\\.[0-9]+\\.[0-9]+$"))' <<<"$tags" \
      | sort -V | tail -n 1)
    digest=$(jq -r --arg v "$version" '.results[] | select(.name == $v) | .digest' <<<"$tags")
    ;;
  *)
    echo "unknown version set: $which" >&2
    exit 2
    ;;
esac
if [[ -z "${version:-}" || ! "${digest:-}" =~ ^sha256:[0-9a-f]{64}$ ]]; then
  echo "no version or digest for '$which'" >&2
  exit 1
fi

image="$repo:$version@$digest"
docker pull -q "$image" >/dev/null
mkdir -p "$dest"
id=$(docker create "$image")
trap 'docker rm "$id" >/dev/null' EXIT
docker cp "$id:/otelcol-contrib" "$dest/otelcol-contrib"
chmod 0755 "$dest/otelcol-contrib"
echo "$image" >"$dest/image"
echo "installed $("$dest/otelcol-contrib" --version) ($which, $image) in $dest"
