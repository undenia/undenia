#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Builds the DEB and RPM packages of the Linux sensor from a sensor binary
# that embeds the eBPF programs. Run it on the architecture of the binary
# (the library dependencies are read from the system).
#
# Usage: build.sh <undenia-sensor binary> <version> <output directory>
#
# Needs cargo-deb and cargo-generate-rpm. With SOURCE_DATE_EPOCH set, the
# same binary gives byte-for-byte identical packages.
#
# Writes undenia-sensor_<version>-1_<amd64|arm64>.deb and
# undenia-sensor-<version>-1.<x86_64|aarch64>.rpm.
set -euo pipefail

[ "$#" = 3 ] || { echo "usage: build.sh <binary> <version> <output directory>" >&2; exit 2; }
bin="$(realpath "$1")"
version="$2"
mkdir -p "$3"
out="$(realpath "$3")"
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

# The sensor cannot capture anything without its programs: never package a
# binary that would look for them on disk.
# (ELF header of a relocatable little-endian eBPF object.)
if ! python3 -c 'import sys
sys.exit(b"\x7fELF\x02\x01\x01" + bytes(9) + b"\x01\x00\xf7\x00" not in open(sys.argv[1], "rb").read())' "${bin}"; then
  echo "${bin} does not embed the eBPF programs (build it with --features embed-bpf)" >&2
  exit 1
fi

# A pre-release sorts before its release in both formats: 0.2.0~rc.1.
pkg_version="${version/-/\~}"

# The package metadata (sensor/linux/Cargo.toml) names target/release/undenia-sensor.
export CARGO_TARGET_DIR="${repo}/target"
install -D -m 0755 "${bin}" "${CARGO_TARGET_DIR}/release/undenia-sensor.pkg"
mv "${CARGO_TARGET_DIR}/release/undenia-sensor.pkg" "${CARGO_TARGET_DIR}/release/undenia-sensor"

cd "${repo}"
umask 022
cargo deb --package undenia-sensor --no-build --no-strip \
  --deb-version "${pkg_version}-1" --output "${out}/"
# Metadata overrides: the version, and the timestamp for reproducibility.
rpm_args=(--package sensor/linux --output "${out}/" --set-metadata "version = \"${pkg_version}\"")
[ -n "${SOURCE_DATE_EPOCH:-}" ] && rpm_args+=(--source-date "${SOURCE_DATE_EPOCH}")
cargo generate-rpm "${rpm_args[@]}"
# GitHub replaces "~" in the names of release files: rename them here, so that
# SHA256SUMS lists the published names.
for f in "${out}"/*~*; do
  [ -e "${f}" ] && mv "${f}" "${f//\~/-}"
done
ls -l "${out}"
