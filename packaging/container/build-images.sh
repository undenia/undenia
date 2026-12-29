#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Assembles the container images of a release from the binaries of its Linux
# archives (see Dockerfile.release). Nothing is pushed.
#
# Usage: build-images.sh <version> <output directory> <archive directory>...
#
# Each archive directory is an extracted undenia-<version>-<target>.tar.gz
# for one architecture (read from the binaries). Writes one multi-platform
# OCI archive per image: sensor.tar, gateway.tar and community-server.tar.
# With SOURCE_DATE_EPOCH set, the same binaries give the same digests.
#
# Needs Docker with buildx. No emulation: the build runs no command.
# UNDENIA_BUILDKIT_CONFIG: optional buildkitd.toml (registry mirror or CA).
set -euo pipefail

# moby/buildkit:v0.35.2
BUILDKIT_IMAGE="docker.io/moby/buildkit@sha256:806a47f64ca083ba5729962932a9a5221cce2caf09948e20e671161835091f0c"

[ "$#" -ge 3 ] || { echo "usage: build-images.sh <version> <output directory> <archive directory>..." >&2; exit 2; }
version="$1"
mkdir -p "$2"
out="$(realpath "$2")"
shift 2
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
revision="${GITHUB_SHA:-$(git -C "${repo}" rev-parse HEAD)}"

ctx="$(mktemp -d)"
builder="undenia-images-$$"
cleanup() {
  docker buildx rm --force "${builder}" > /dev/null 2>&1 || true
  rm -rf "${ctx}"
}
trap cleanup EXIT

platforms=""
for dir in "$@"; do
  # e_machine of the ELF header.
  case "$(od -An -tx1 -j18 -N2 "${dir}/undenia-sensor" | tr -d ' ')" in
    3e00) arch=amd64 ;;
    b700) arch=arm64 ;;
    *) echo "${dir}/undenia-sensor: unsupported architecture" >&2; exit 1 ;;
  esac
  mkdir "${ctx}/${arch}"
  cp "${dir}"/undenia-{sensor,gateway,server} "${ctx}/${arch}/"
  platforms="${platforms:+${platforms},}linux/${arch}"
  # Neither works without the files embedded when it is built.
  python3 - "${ctx}/${arch}" <<'PY'
import sys
d = sys.argv[1]
if b"\x7fELF\x02\x01\x01" + bytes(9) + b"\x01\x00\xf7\x00" not in open(f"{d}/undenia-sensor", "rb").read():
    sys.exit("undenia-sensor does not embed the eBPF programs")
if b"The web interface was not built into this binary" in open(f"{d}/undenia-server", "rb").read():
    sys.exit("undenia-server does not embed the web interface")
PY
done

mkdir "${ctx}/doc" "${ctx}/empty"
cp "${repo}/LICENSE" "${repo}/NOTICE" "${ctx}/doc/"
cp "${repo}/LICENSES/GPL-2.0-only.txt" "${ctx}/"
cp "${repo}/packaging/container/sensor.toml" "${ctx}/"
cp "${repo}/community-server/docker/config.toml" "${ctx}/"
# Copied as they are: COPY --chmod would also apply to the parent directories.
chmod -R u=rwX,go=rX "${ctx}"

docker buildx create --name "${builder}" --driver docker-container \
  --driver-opt "image=${BUILDKIT_IMAGE}" \
  ${UNDENIA_BUILDKIT_CONFIG:+--buildkitd-config "${UNDENIA_BUILDKIT_CONFIG}"} > /dev/null
for image in sensor gateway community-server; do
  # No BuildKit attestation: signatures, SBOM and provenance are attached to
  # the pushed digest by the release workflow.
  docker buildx build --builder "${builder}" --platform "${platforms}" \
    --file "${repo}/packaging/container/Dockerfile.release" --target "${image}" \
    --build-arg "VERSION=${version}" --build-arg "REVISION=${revision}" \
    --provenance=false --sbom=false \
    --output "type=oci,dest=${out}/${image}.tar,rewrite-timestamp=true" "${ctx}"
done
ls -l "${out}"
