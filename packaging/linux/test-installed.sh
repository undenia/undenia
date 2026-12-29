#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Installs the DEB on a disposable machine with systemd (CI), runs a fake
# agent and checks that the installed service recorded it in an export that
# verifies INTACT. The detailed capture checks are in
# sensor/linux/scripts/integration-test.sh.
#
# Usage (root): test-installed.sh <package.deb> <undenia-verify binary>
set -euo pipefail

[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
[ "$#" = 2 ] || { echo "usage: test-installed.sh <package.deb> <undenia-verify>" >&2; exit 2; }
deb="$(realpath "$1")"
verify="$(realpath "$2")"
fail() {
  echo "FAIL: $*" >&2
  systemctl status undenia-sensor --no-pager >&2 || true
  journalctl -u undenia-sensor --no-pager -n 80 >&2 || true
  exit 1
}

echo "== kernel $(uname -r)"
apt-get install -y -qq "${deb}"
for _ in $(seq 60); do
  undenia-sensor health >/dev/null 2>&1 && break
  sleep 0.5
done
undenia-sensor health || fail "the service is not healthy after the installation"
pid="$(systemctl show -p MainPID --value undenia-sensor)"
[ "$(stat -c %U "/proc/${pid}")" = undenia ] || fail "privileges not dropped"
grep -Eq '^CapPrm:\s0+$' "/proc/${pid}/status" || fail "capabilities not dropped"
grep -Eq '^NoNewPrivs:\s1$' "/proc/${pid}/status" || fail "no_new_privs not set"

work="$(mktemp -d /tmp/undenia-installed.XXXXXX)"
trap 'rm -rf "${work}"' EXIT
marker="${work}/written-by-the-agent.txt"
cat > "${work}/claude" <<'AGENT'
#!/bin/bash
# The sensor recognizes an agent just after it starts: see the limits in
# sensor/linux/README.md.
sleep 0.5
echo hello > "$1"
# Every CPU: Linux 7.0 needs perf events on each of them (src/perf.rs).
for cpu in $(seq 0 $(($(nproc) - 1))); do
  taskset -c "${cpu}" bash -c 'echo hello > "$1"' _ "$1.cpu${cpu}"
done
exit 7
AGENT
chmod 755 "${work}/claude"
"${work}/claude" "${marker}" || true
sleep 2
systemctl stop undenia-sensor

export_file="$(find /var/lib/undenia/export -name '*.jsonl' | head -1)"
[ -n "${export_file}" ] || fail "no export"
"${verify}" "${export_file}" | tee "${work}/verify.txt"
grep -q '^INTACT' "${work}/verify.txt" || fail "export not intact"
grep -F "${marker}" "${export_file}" | grep -q '"file.write"' || { cut -c1-400 "${export_file}" >&2; fail "the agent's file is not recorded"; }
for cpu in $(seq 0 $(($(nproc) - 1))); do
  grep -F "${marker}.cpu${cpu}\"" "${export_file}" | grep -q '"file.write"' || fail "file written on CPU ${cpu} not recorded"
done
grep -q '"sensor.stopped"' "${export_file}" || fail "the stop is not recorded"
echo "PASS: $(basename "${deb}") on $(uname -r)"
