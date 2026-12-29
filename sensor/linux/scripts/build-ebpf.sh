#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Builds the eBPF object of the Linux sensor.
#
# Requirements:
#   - rustup with a nightly toolchain and rust-src
#       rustup toolchain install nightly --component rust-src
#   - bpf-linker whose LLVM major version matches the nightly rustc
#     (`rustc +nightly -vV | grep LLVM`):
#       cargo binstall bpf-linker          # prebuilt, recommended
#     or from source against a matching LLVM (see bpf-linker BUILDING.md):
#       LLVM_PREFIX=/path/to/llvm cargo install bpf-linker \
#         --no-default-features --features llvm-<major>
#
# UNDENIA_EBPF_TOOLCHAIN selects another toolchain than "nightly" (releases
# pin a dated one).
#
# Usage: build-ebpf.sh [output path]
# Prints the path of the object. Pass it to the userspace build with
#   UNDENIA_EBPF_OBJECT=<path> cargo build --release -p undenia-sensor --features embed-bpf
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
crate="${here}/../ebpf"
target_dir="${CARGO_TARGET_DIR:-${crate}/target}/ebpf"
out="${1:-${target_dir}/undenia-sensor.bpf.o}"

command -v bpf-linker >/dev/null || { echo "bpf-linker not found (see the header of this script)" >&2; exit 1; }

(
  cd "${crate}"
  CARGO_TARGET_DIR="${target_dir}" cargo "+${UNDENIA_EBPF_TOOLCHAIN:-nightly}" build --release --locked
)
mkdir -p "$(dirname "${out}")"
install -m 0644 "${target_dir}/bpfel-unknown-none/release/undenia-sensor-ebpf" "${out}"
echo "${out}"
