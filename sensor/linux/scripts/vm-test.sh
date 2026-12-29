#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Boots a kernel in QEMU with the sensor and checks what it records of agents
# that act before the sensor recognizes them. Finds what depends on the kernel
# (verifier, access to eBPF maps after the privilege drop) without a machine
# that runs it.
#
# Usage: vm-test.sh <vmlinuz> <undenia-sensor (built with embed-bpf)> <undenia-verify>
#
# Needs qemu-system-x86_64, cpio, a static busybox and bash. Uses KVM when it
# is available. No root needed.
set -euo pipefail

[ "$#" = 3 ] || { echo "usage: vm-test.sh <vmlinuz> <undenia-sensor> <undenia-verify>" >&2; exit 2; }
kernel="$(realpath "$1")"
sensor="$(realpath "$2")"
verify="$(realpath "$3")"
work="$(mktemp -d /tmp/undenia-vm.XXXXXX)"
trap 'rm -rf "${work}"' EXIT
root="${work}/root"
mkdir -p "${root}"/{bin,dev,etc,proc,run,sys,tmp,usr/bin,var/s,bb}

cp "${sensor}" "${root}/usr/bin/undenia-sensor"
cp "${verify}" "${root}/usr/bin/undenia-verify"
cp "$(command -v bash)" "${root}/bin/bash"
cp "$(command -v busybox)" "${root}/bin/busybox"
for b in "${sensor}" "${verify}" "$(command -v bash)"; do
  ldd "${b}" | grep -oE '/[^ ]+' | while read -r lib; do
    install -D "$(realpath "${lib}")" "${root}${lib}"
  done
done
echo 'root:x:0:0:root:/:/bin/bash
undenia:x:998:998::/var/lib/undenia:/bin/false' > "${root}/etc/passwd"
echo 'root:x:0:
undenia:x:998:' > "${root}/etc/group"
echo undenia-vm > "${root}/etc/hostname"
echo 0123456789abcdef0123456789abcdef > "${root}/etc/machine-id"
cat > "${root}/etc/sensor.toml" <<'TOML'
[sensor]
state_dir = "/var/s/state"
[upload]
mode = "file"
dir = "/var/s/export"
[sdk]
socket = "/run/undenia/sdk.sock"
[platform]
user = "undenia"
TOML

# An agent whose processes act at once, down to a grandchild.
cat > "${root}/usr/bin/claude" <<'AGENT'
#!/bin/bash
echo a > /tmp/agent
bash -c 'echo b > /tmp/agent-child; bash -c "echo c > /tmp/agent-grandchild"; true'
(exec 3<>/dev/tcp/127.0.0.1/9) 2>/dev/null
exit 7
AGENT
# Not an agent, then a program that becomes one.
cat > "${root}/usr/bin/other" <<'OTHER'
#!/bin/bash
echo a > /tmp/other
bash -c 'echo a > /tmp/other-child; true'
OTHER
cat > "${root}/usr/bin/wrapper" <<'WRAPPER'
#!/bin/bash
echo a > /tmp/other-before-exec
exec claude
WRAPPER
# More file operations than the ring buffer holds.
cat > "${root}/usr/bin/codex" <<'FLOOD'
#!/bin/bash
i=0; while [ $i -lt 12000 ]; do : < /etc/hostname; i=$((i+1)); done
FLOOD
chmod 755 "${root}"/usr/bin/*

cat > "${root}/init" <<'INIT'
#!/bin/busybox sh
export PATH=/usr/bin:/bin:/bb
/bin/busybox --install -s /bb
rm -f /bb/bash
mount -t proc p /proc; mount -t sysfs s /sys; mount -t devtmpfs d /dev
mount -t tracefs t /sys/kernel/tracing; mount -t bpf b /sys/fs/bpf
ip link set lo up
chmod 1777 /tmp
# What most distributions set.
echo 2 > /proc/sys/kernel/unprivileged_bpf_disabled
end() { cut -c1-300 /tmp/sensor.log; echo "RESULT $*"; poweroff -f; }
echo "== kernel $(uname -r), $(nproc) CPUs"
undenia-sensor --config /etc/sensor.toml init
undenia-sensor --config /etc/sensor.toml run > /tmp/sensor.log 2>&1 &
S=$!
i=0
until undenia-sensor --config /etc/sensor.toml health > /dev/null 2>&1; do
  i=$((i+1)); [ $i -lt 60 ] || end "FAIL: the sensor is not healthy"
  sleep 0.5
done
grep -E '^(Uid|CapPrm|CapEff)' /proc/$S/status
grep -q '^Uid:.998' /proc/$S/status || end "FAIL: privileges not dropped"

# The sensor cannot recognize anything while it is stopped: whatever is
# recorded of these processes was kept by the kernel.
kill -STOP $S; claude; other; wrapper; kill -CONT $S
sleep 1
# Now awake.
claude; other
sleep 1
kill -STOP $S; codex; kill -CONT $S
sleep 3
kill $S; wait $S

F=$(ls /var/s/export/*.jsonl)
undenia-verify $F > /tmp/verify.txt 2>&1
cat /tmp/verify.txt
# The flood leaves a declared gap, and nothing else may be missing.
if grep -q '^INCOMPLETE' /tmp/verify.txt; then
  [ "$(grep -c '^  \[' /tmp/verify.txt)" = "$(grep -c 'declared_gap' /tmp/verify.txt)" ] || end "FAIL: undeclared gap"
else
  grep -q '^INTACT' /tmp/verify.txt || end "FAIL: export not intact"
fi
grep -o '"path":"/tmp/[^"]*"' $F | sort | uniq -c
for f in agent agent-child agent-grandchild; do
  n=$(grep '"file.write"' $F | grep -c "\"/tmp/$f\"")
  [ "$n" = 3 ] || end "FAIL: /tmp/$f recorded $n times, not 3"
done
grep -q '/tmp/other' $F && end "FAIL: a process that is not an agent is recorded"
n=$(grep '"net.connect"' $F | grep -c '"dst_port":9')
[ "$n" = 3 ] || end "FAIL: $n connections recorded, not 3"
n=$(grep '"process.exit"' $F | grep -c '"code":7')
[ "$n" = 3 ] || end "FAIL: $n exits with code 7 recorded, not 3"
seen=$(grep '"file.open"' $F | grep -c '"/etc/hostname"')
lost=$(grep '"sensor.gap"' $F | grep -o '"lost":[0-9]*' | cut -d: -f2 | awk '{s+=$1} END {print s+0}')
echo "flood: $seen recorded, $lost declared lost"
[ $((seen + lost)) -ge 12000 ] || end "FAIL: operations lost without a sensor.gap"
end "PASS"
INIT
chmod 755 "${root}/init"
(cd "${root}" && find . | cpio -o -H newc 2>/dev/null | gzip -1) > "${work}/initramfs.gz"

accel=(-cpu max)
if [ -w /dev/kvm ]; then accel=(-enable-kvm -cpu host); fi
timeout 300 qemu-system-x86_64 "${accel[@]}" -m 1500 -smp 4 -nographic -no-reboot \
  -kernel "${kernel}" -initrd "${work}/initramfs.gz" \
  -append "console=ttyS0 quiet panic=-1" < /dev/null | tr -d '\r' | tee "${work}/console.txt"
grep -q '^RESULT PASS' "${work}/console.txt"
