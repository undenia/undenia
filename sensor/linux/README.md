# Undenia sensor for Linux

Records what AI agents do on a Linux machine — the processes they start, the
files they open, write, rename and delete, the connections they open — with
eBPF, chains and signs the events, and sends them to Undenia, to a
self-hosted community server, or to a local export that anyone can check with
`undenia-verify`.

Part of the [Undenia sensor](../README.md); the platform-independent logic
(agent recognition, hash chain, encrypted buffer, upload) is in
[`sensor/core`](../core/README.md).

## Requirements

| | |
| --- | --- |
| Kernel | 5.8 or later with BPF ring buffer and tracepoints; tested on 5.15, 6.1, 6.8, 6.18 and 7.0. No BTF or CO-RE needed: the programs only use stable tracepoints and read tracepoint layouts from tracefs at load time. |
| tracefs | Mounted on `/sys/kernel/tracing` (systemd does it) |
| Privileges at start | root, or `CAP_BPF` + `CAP_PERFMON` (+ `CAP_SYS_RESOURCE` before 5.11, `CAP_DAC_READ_SEARCH` when not root). Dropped after loading. |
| Architectures | x86_64, aarch64 |

Not supported as is: environments without access to the host kernel
(Fargate, GKE Autopilot, Cloud Run, gVisor, Kata).

## Install

Packages (not published yet) install the binary, the systemd unit, a default
configuration and the `undenia` user:

```sh
sudo apt install ./undenia-sensor_<version>-1_amd64.deb     # Debian, Ubuntu
sudo dnf install ./undenia-sensor-<version>-1.x86_64.rpm    # Fedora, RHEL
sudo undenia-sensor init          # prints the sensor id and public key
# token from the console (single use), read from a file or stdin, never argv
sudo undenia-sensor enroll --url https://api.undenia.com --token-file /root/enroll-token
sudo systemctl status undenia-sensor
```

Containers and Kubernetes: see [`packaging/container`](../../packaging/container/)
and the `undenia-sensor` Helm chart.

## Build

The userspace binary builds with stable Rust. The eBPF object needs a nightly
toolchain and [`bpf-linker`](https://github.com/aya-rs/bpf-linker) whose LLVM
major version matches nightly `rustc` (`rustc +nightly -vV | grep LLVM`):

```sh
rustup toolchain install nightly --component rust-src
cargo binstall bpf-linker            # or see scripts/build-ebpf.sh for a source build
obj=$(sensor/linux/scripts/build-ebpf.sh)
UNDENIA_EBPF_OBJECT="$obj" cargo build --release -p undenia-sensor --features embed-bpf
```

With `embed-bpf` the object is inside the binary, so the binary's signature
covers it. Without it (development, `cargo build --all-features` in CI with
no object) the sensor loads the object from `[platform] bpf_object`, which
must be owned by root and not writable by anyone else.

Packages: `packaging/linux/build.sh target/release/undenia-sensor <version> <directory>`
after the release build above (`cargo deb` and `cargo generate-rpm`; metadata in
`Cargo.toml`, files in [`packaging/linux`](../../packaging/linux/)). The script
refuses a binary that does not embed the eBPF programs. The packages need
glibc 2.34 or later: Debian 12, Ubuntu 22.04, RHEL 9, Fedora.

## Usage

```text
undenia-sensor [--config /etc/undenia/sensor.toml] run           # the service
undenia-sensor [--config ...] init                               # create id, keys, directories
undenia-sensor [--config ...] enroll --url URL --token-file FILE|- [--ca-file PEM]
               [--api platform|community] [--os linux|kubernetes|docker|ci]
               [--tls-dir DIR] [--force | --if-needed]           # get the mTLS client certificate
undenia-sensor [--config ...] check-config                       # validate and exit
undenia-sensor [--config ...] health                             # exit 0 if running and live
```

`enroll` creates the sensor id and keys if needed, generates an ECDSA P-256
TLS key and a certificate request on the host, signs the proof of possession
(SPEC §9, vector `spec/vectors/enroll-proof.json`) with the checkpoint signing
key, sends `POST <url>/v1/enroll` over TLS 1.3 and writes `client.key` (0600),
`client.crt` and `ca.crt` in `<state_dir>/tls` (mode 0700): the paths the
Helm chart expects (`upload.cert_file`, `upload.key_file`). It refuses to
replace an existing key without `--force` (re-enrolment needs a token issued
for this sensor); `--if-needed` exits 0 at once when a key and certificate
already exist (init containers). The token is single use and is never logged or stored.
`--api community` speaks the community server's `POST /v1/enroll`; its
returned CA issues client certificates, not the server's, so `ca.crt` is only
written for the platform: give the community server's CA with `upload.ca_file`.

`health` reads a status file that the running sensor refreshes every two
seconds in its buffer directory; it opens no port, which suits exec probes.

## Configuration

TOML, unknown keys rejected, every size and interval bounded. The packaged
file is [`packaging/linux/sensor.toml`](../../packaging/linux/sensor.toml).

| Section | Key | Default | Meaning |
| --- | --- | --- | --- |
| `sensor` | `state_dir` | `/var/lib/undenia` | Sensor id, `keys/`, `buffer/` |
| | `key_file` | `<state_dir>/keys/sensor.key` | Ed25519 seed, 0600 root |
| | `host` | system host name | Written in `sensor.started` |
| `buffer` | `max_bytes` | 256 MiB | Bound of the encrypted buffer |
| | `segment_bytes` | 8 MiB | Journal segment size |
| | `key_file` | `<state_dir>/keys/buffer.key` | Buffer encryption key, 0600 root |
| | `queue_capacity` | 65536 | Observations queued before chaining |
| `chain` | `checkpoint_every_events` | 1000 | At most 1000 (SPEC §5) |
| | `checkpoint_every_secs` | 10 | At most 10 (SPEC §5) |
| `health` | `interval_secs` | 30 | `sensor.health` heartbeat |
| `upload` | `mode` | `platform` | `platform`, `community`, `file`, `none` |
| | `endpoint` | | `https://host:port` (`http://` only on loopback, community) |
| | `ca_file`, `cert_file`, `key_file` | | TLS; the platform requires mutual TLS |
| | `server_name` | | TLS name override |
| | `dir` | | Export directory (`file`) |
| | `batch_max_events`, `max_in_flight` | 500, 20000 | Flow control |
| | `backoff_min_ms`, `backoff_max_ms`, `timeout_secs` | 500, 60000, 15 | Reconnection |
| `sdk` | `enabled`, `socket`, `group` | `true`, `/run/undenia/sdk.sock`, `undenia-sdk` | Local SDK socket, mode 0660 |
| | `allowed_uids` | any | Restrict SDK clients |
| | `max_message_bytes`, `max_connections`, `max_messages_per_sec` | 256 KiB, 64, 500 | Limits |
| `metrics` | `listen`, `allow_remote` | off, `false` | Prometheus `/metrics`, `/healthz`, `/readyz`; loopback only unless allowed |
| `agents` | `builtin_rules` | `true` | Claude Code, Codex, Cursor Agent, Gemini CLI, Aider, OpenHands, Python agent frameworks |
| | `rules` | | `[[agents.rules]]` with `id`, `name`, `exe_names`, `exe_paths`, `argv_contains`, `cgroup_contains` (globs `*`, `?`) |
| | `max_tracked_processes` | 65536 | |
| `capture` | `exclude_path_prefixes` | `/proc/self/`, `/dev/null`, ... | Dropped file events |
| | `file_reads` | `true` | Record read-only opens |
| | `redact_argv` | `true` | Mask secrets in command lines |
| | `protected_paths` | `/etc/undenia/`, `/var/lib/undenia/`, the binary and unit | Agent writes there are `sensor.tamper` |
| `platform` | `user` | `undenia` | User to switch to after loading |
| | `bpf_object` | `/usr/lib/undenia/undenia-sensor.bpf.o` | When not embedded |
| | `ring_buffer_bytes` | 8 MiB | Kernel ring buffer |

The most reliable way to scope recording is to run agents in a dedicated
cgroup (systemd slice, container) and add a `cgroup_contains` rule: name
heuristics can be evaded by renaming a binary.

## What is captured

| Event | Source |
| --- | --- |
| `process.exec`, `process.exit` | `sched_process_exec`, `sys_enter_execve(at)` (arguments), `sched_process_fork`, `sched_process_exit`, `sys_enter_exit_group` (exit code) |
| `file.open`, `file.write`, `file.delete`, `file.rename` | `sys_enter/exit` of `open(at)(2)`, `creat`, `unlink(at)`, `rmdir`, `rename(at)(2)`; only successful calls |
| `net.connect` | `inet_sock_set_state` to `SYN_SENT` (TCP, IPv4 and IPv6) |
| `sensor.tamper` | `signal_generate` targeting the sensor; agent writes to protected paths |
| `llm.*`, `mcp.*`, `approval.*` | SDKs through the local socket |
| `sensor.started`, `sensor.stopped`, `sensor.health`, `sensor.gap` | The sensor itself |

Only agent processes and their descendants are recorded. The kernel keeps a
map of tracked processes (agent roots added by userspace when an exec matches
a rule, descendants added by the kernel at fork). Exec events are always
read, since userspace decides what is an agent. Until it has decided (under a
millisecond on an idle machine), the kernel also passes the file and network
events of the new process to the sensor, so that an agent is recorded from its
first instant; the sensor discards those of every other process in memory,
without storing or sending them. After that, the events of other processes
never leave the kernel. See
[design 0045](../../design/0045-linux-agent-first-instant.md).

Limits of this version:

- arguments: 16 per exec, 127 bytes each (`argv_truncated` is set beyond);
  paths: 255 bytes;
- relative paths stay relative when the working directory of the process
  cannot be read after the privilege drop (`cwd` is then empty); absolute
  paths through LSM/fentry hooks with `bpf_d_path` are planned for kernels
  with BTF;
- UDP and DNS names are not captured yet (`dst_host` is absent);
- what an agent does before the sensor recognized it is captured, unless the
  ring buffer is more than half full (the other half is kept for the agents
  already known) or the sensor takes more than 10 seconds: a `sensor.gap` then
  declares how many operations are missing;
- on Linux 6.19 or later, file operations and exec arguments on a CPU brought
  online after the sensor started are not captured until it restarts; it logs a
  warning (see `src/perf.rs`);
- processes reusing the pid of a tracked process whose exit was lost could
  be misattributed until they exec.

## Security

The sensor runs privileged on machines where agents act; it is built as a
security component.

- **Least privilege.** Started as root (or with the capabilities above), it
  reads its keys, binds its local socket, loads and attaches the programs,
  then switches to the `undenia` user, clears every capability set and sets
  `no_new_privs` before starting any thread. Before Linux 5.19 only, it keeps
  `CAP_BPF` when the kernel refuses eBPF to unprivileged users: it could not
  use its own maps otherwise (`kept` in the log says so). The systemd unit also limits the
  bounding set to `CAP_BPF CAP_PERFMON CAP_SYS_RESOURCE CAP_SETUID CAP_SETGID
  CAP_CHOWN`, makes the file system read-only except its state, and filters
  system calls.
- **No listening port** by default. The SDK socket is a Unix socket (0660,
  group `undenia-sdk`); peers are identified by the kernel (`SO_PEERCRED`),
  never by the message, and may only send `llm.*`, `mcp.*` and `approval.*`.
  Prometheus metrics are opt-in and loopback-only unless explicitly allowed.
- **Keys.** The Ed25519 key is generated on the host, stored as a 0600 root
  file, refused if its owner or mode is wrong, and wiped from memory on drop.
  It signs through a `CheckpointSigner` interface so that a TPM-sealed key can
  replace the file (see `sensor/core/src/keys.rs`).
- **Buffer.** Events wait in an XChaCha20-Poly1305 encrypted, bounded,
  append-only journal that survives crashes; only flushed data is uploaded,
  so a crash cannot make the sensor reuse a position the server already has.
  Losses (full buffer, kernel ring buffer overflow, crash) are recorded as
  `sensor.gap` events, never silent.
- **Transport.** gRPC over TLS (rustls) with mutual TLS for the platform; the
  sensor resumes after the server's `stored_seq` and refuses to continue when
  the server claims positions the sensor never wrote.
- **Input handling.** Ring buffer records are decoded with bounds checks
  (fuzzed with property tests); SDK lines are size-, depth- and rate-limited.

### Threat model (short)

| Threat | Mitigation | Residual risk |
| --- | --- | --- |
| The agent kills or stops the sensor | Agents run unprivileged and cannot signal a root/`undenia` service. Signals sent to the sensor are recorded (`sensor.tamper`) and made durable at once; systemd restarts it; a restart after a crash records `sensor.gap` (`crash`). The server alerts when heartbeats (`sensor.health`) stop. | An agent running as root can stop it: then only the missing heartbeat tells. `SIGKILL` leaves no event of its own. |
| The agent edits the configuration, keys or binary | Files are root-owned; agent writes to protected paths are recorded as `sensor.tamper`. | Root agents. |
| The agent evades recognition (renamed binary) | Descendants are always followed; cgroup rules and SDK declaration do not rely on names. | Name-only rules can be evaded. |
| The agent floods to hide activity | Bounded queues and buffer, losses declared with counts. | Declared gaps remain gaps. |
| Forged SDK events | Kernel peer credentials recorded with each event; allowed kinds only; optional uid allow-list. | A local user in `undenia-sdk` can declare false LLM calls (they are declarations, cross-checked server-side). |
| Compromise of the running sensor | No capabilities after start (`CAP_BPF` before Linux 5.19), no listening port, `no_new_privs`, systemd sandbox. | The sensor user can read its buffer and in-memory key. |
| Tampering with stored evidence | Hash chain and signed checkpoints; journal frames authenticated and bound to their position. | Deletion of the newest, not yet uploaded events is detectable only as a gap or missing heartbeat. |

## eBPF licensing

The eBPF programs call GPL-only kernel helpers (`bpf_probe_read_*_str`), so
the object declares the `GPL` license to the kernel. The source of
[`ebpf/`](ebpf/) is offered under Apache-2.0 **or** GPL-2.0-only; the
compiled object is distributed under GPL-2.0-only. Everything else is
Apache-2.0. The GPL text is in [`LICENSES/GPL-2.0-only.txt`](../../LICENSES/GPL-2.0-only.txt);
see also [`NOTICE`](../../NOTICE).

## Tests

- `cargo test -p undenia-sensor`: decoding (offsets checked against the C
  layouts, property tests on arbitrary bytes), assembly, tracefs layouts of
  old and new kernels, `/proc` parsing and start-up scan, configuration, and
  the privilege drop (`tests/privileges.rs`, single-threaded harness).
- `cargo test -p undenia-sensor-core`: pipeline, crash-at-any-byte property
  tests, end-to-end simulated capture to verified export and gRPC upload.
- [`scripts/integration-test.sh`](scripts/integration-test.sh): real eBPF on a
  VM or self-hosted runner (root): loads the programs, drives a fake agent,
  checks the recorded events, the privilege drop, tamper detection and that
  `undenia-verify` reports the export INTACT across a restart.
- [`scripts/vm-test.sh`](scripts/vm-test.sh): boots a given kernel in QEMU with
  a built sensor (no root needed) and checks what is recorded of agents that
  act while the sensor cannot run. CI does it on Linux 5.15 and 6.1.
