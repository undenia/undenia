#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# End-to-end test of the Linux sensor with real eBPF, for a disposable VM or
# a self-hosted CI runner (it creates a system user and loads programs into
# the kernel). Run as root from the repository root:
#
#   sudo sensor/linux/scripts/integration-test.sh
#
# Target kernels: 5.15 (Ubuntu 22.04), 6.1 (Debian 12), 6.8 (Ubuntu 24.04).
# A minimal VM recipe with virtme-ng (one kernel per CI job):
#
#   vng --run v6.1 --rwdir . --user root -- sensor/linux/scripts/integration-test.sh
#
# vm-test.sh boots a kernel in QEMU with an already built sensor instead.
#
# What it checks:
#   1. the programs load and attach (verifier accepts them on this kernel);
#   2. privileges are dropped (sensor runs as `undenia` with no capability);
#   3. a fake agent's processes, file operations and connections are
#      recorded, its secrets masked, unrelated processes ignored;
#   4. the agent killing the sensor is recorded as `sensor.tamper`;
#   5. the export verifies INTACT with undenia-verify;
#   6. a restart continues the chain (still INTACT, no gap).
set -euo pipefail

[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
work="$(mktemp -d /tmp/undenia-it.XXXXXX)"
chmod 755 "${work}"
trap 'pkill -f "undenia-sensor --config ${work}" 2>/dev/null || true; rm -rf "${work}"' EXIT
fail() { echo "FAIL: $*" >&2; [ -f "${work}/sensor.log" ] && tail -50 "${work}/sensor.log" >&2; exit 1; }

echo "== kernel $(uname -r)"
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-${repo}/target}"
obj="$("${repo}/sensor/linux/scripts/build-ebpf.sh" "${work}/undenia.bpf.o")"
chown root:root "${obj}"
(cd "${repo}" && cargo build --release -p undenia-sensor -p undenia-verify)
bin="${CARGO_TARGET_DIR}/release/undenia-sensor"
verify="${CARGO_TARGET_DIR}/release/undenia-verify"

id undenia >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin undenia
getent group undenia-sdk >/dev/null || groupadd --system undenia-sdk
mountpoint -q /sys/kernel/tracing || mount -t tracefs tracefs /sys/kernel/tracing

cat > "${work}/sensor.toml" <<TOML
[sensor]
state_dir = "${work}/state"
[upload]
mode = "file"
dir = "${work}/export"
[sdk]
socket = "${work}/run/sdk.sock"
[capture]
protected_paths = ["${work}/state/"]
[platform]
user = "undenia"
bpf_object = "${obj}"
TOML

start() {
  "${bin}" --config "${work}/sensor.toml" run >>"${work}/sensor.log" 2>&1 &
  for _ in $(seq 50); do
    "${bin}" --config "${work}/sensor.toml" health >/dev/null 2>&1 && return 0
    sleep 0.2
  done
  fail "sensor did not become healthy"
}

"${bin}" --config "${work}/sensor.toml" init
start
pid="$(pgrep -f "undenia-sensor --config ${work}/sensor.toml run")"
[ "$(stat -c %U /proc/${pid})" = undenia ] || fail "privileges not dropped"
grep -q '^CapEff:\s*0000000000000000' "/proc/${pid}/status" || fail "capabilities left"

mkdir -p "${work}/bin" "${work}/agentwork"
cat > "${work}/bin/claude" <<'AGENT'
#!/bin/bash
cd "$1"
echo hello > /tmp/undenia-it-notes.txt
mv /tmp/undenia-it-notes.txt /tmp/undenia-it-renamed.txt
rm /tmp/undenia-it-renamed.txt
env OPENAI_API_KEY=sk-test-0123456789abcdef true
bash -c 'exec 3<>/dev/tcp/127.0.0.1/9 2>/dev/null' || true
touch "$2/state/tamper-probe" 2>/dev/null || true   # agent write to a protected path
exit 7
AGENT
chmod 755 "${work}/bin/claude"
ls /etc >/dev/null   # not an agent: must not be recorded
# When this script itself runs under an AI agent (an agent-driven runner),
# everything it starts is a descendant of that agent and is recorded.
nested=0
p=$$
while [ "${p}" -gt 1 ] 2>/dev/null; do
  if tr '\0' ' ' <"/proc/${p}/cmdline" 2>/dev/null | grep -qE '(^|/)(claude|codex|cursor-agent|gemini|aider)( |$)'; then nested=1; fi
  p="$(awk '{print $4}' "/proc/${p}/stat" 2>/dev/null || echo 1)"
done
export UNDENIA_IT_NESTED="${nested}"
"${work}/bin/claude" "${work}/agentwork" "${work}" || true
sleep 1
bash -c "exec -a claude /bin/bash -c 'kill -TERM ${pid}'"
for _ in $(seq 100); do kill -0 "${pid}" 2>/dev/null || break; sleep 0.2; done
kill -0 "${pid}" 2>/dev/null && fail "sensor did not stop"

export_file="$(ls "${work}"/export/*.jsonl)"
"${verify}" "${export_file}" | tee "${work}/verify.txt"
grep -q '^INTACT' "${work}/verify.txt" || fail "export not intact"
python3 - "${export_file}" <<'PY'
import json, sys
ev = [json.loads(l) for l in open(sys.argv[1]) if '"kind"' in l]
kinds = {}
for e in ev:
    kinds.setdefault(e["kind"], []).append(e)
def need(cond, what):
    if not cond:
        sys.exit("FAIL: " + what)
need(any("/tmp/undenia-it-notes.txt" == e["data"]["path"] for e in kinds.get("file.write", [])), "file.write")
need(any(e["data"].get("new_path") == "/tmp/undenia-it-renamed.txt" for e in kinds.get("file.rename", [])), "file.rename")
need(any(e["data"]["path"] == "/tmp/undenia-it-renamed.txt" for e in kinds.get("file.delete", [])), "file.delete")
need(any(e["data"]["dst_port"] == 9 for e in kinds.get("net.connect", [])), "net.connect")
need(any(e["data"].get("code") == 7 for e in kinds.get("process.exit", [])), "exit code")
need(not any("sk-test-0123456789abcdef" in json.dumps(e) for e in ev), "secret masked")
import os
if os.environ.get("UNDENIA_IT_NESTED") == "1":
    print("note: running under an agent, skipping the non-agent check")
else:
    need(not any(e["data"].get("argv", [None])[0] == "ls" for e in kinds.get("process.exec", [])), "non-agent ignored")
need(any(e["data"]["action"] == "signal" for e in kinds.get("sensor.tamper", [])), "tamper: signal")
need(any(e["data"]["action"] == "file" for e in kinds.get("sensor.tamper", [])), "tamper: file")
print("content checks: ok")
PY

start
"${bin}" --config "${work}/sensor.toml" health
pid="$(pgrep -f "undenia-sensor --config ${work}/sensor.toml run")"
kill -TERM "${pid}"
for _ in $(seq 100); do kill -0 "${pid}" 2>/dev/null || break; sleep 0.2; done
"${verify}" "${export_file}" | grep -q '^INTACT' || fail "export not intact after restart"
echo "PASS on $(uname -r)"
