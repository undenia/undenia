# Windows sensor (`undenia-sensor.exe`)

Part of the [Undenia sensor](../README.md). A Windows service that observes AI agents with Event Tracing for Windows (ETW) and hands what it sees to the shared Rust core ([`sensor/core`](../core)), which recognizes agents, chains and signs the events ([SPEC](../../spec/SPEC.md)), buffers them encrypted and uploads them. The [`undenia-filter`](../windows-driver/README.md) minifilter protects the sensor against tampering.

## What is captured

| SPEC §6 event | Source |
| --- | --- |
| `process.exec` | `Microsoft-Windows-Kernel-Process` event 1, enriched with the command line (`NtQueryInformationProcess`) and the user (relative id of the token's SID as `uid`; `4294967295` when unknown) |
| `process.exit` | `Microsoft-Windows-Kernel-Process` event 2 (exit code) |
| `file.open`, `file.write`, `file.delete`, `file.rename` | `Microsoft-Windows-Kernel-File` events 12, 30, 16, 14, 26, 27; writes are attributed to the process that opened the file, also when the cache manager flushes them |
| `net.connect` | `Microsoft-Windows-Kernel-Network` events 12/28 (TCP connect) and 42/58 (UDP send, once per destination and process per minute) |
| `llm.*`, `mcp.*`, `approval.*` | SDKs, through the named pipe `\\.\pipe\undenia-sdk` |
| `sensor.tamper` | Minifilter notifications (any process), and changes to protected paths by an agent |
| `sensor.started`, `sensor.stopped` (with the reason), `sensor.gap`, `sensor.health` | Core |

Only processes that belong to an agent session are recorded: the core's rules recognize agent executables (Claude Code, Codex, Gemini CLI, Aider, Python agent frameworks…), and their descendants follow. On Windows, rules also match `.exe` paths (`*\claude.exe`) and npm paths with backslashes. File and network events of other processes are dropped in the ETW callback, before the queue.

Paths are reported in Win32 form (`C:\Users\…`): NT device paths from the kernel are translated with the drive letter map, refreshed every minute.

## Installation

Use the MSI ([`packaging/msi`](../../packaging/msi/README.md)); it installs the service, the driver, the event log source and the folders with their ACLs.

```powershell
msiexec /i undenia-sensor-0.1.0-x64.msi /qn
sc.exe query UndeniaSensor
& "$env:ProgramFiles\Undenia\undenia-sensor.exe" pubkey    # public key to register on the platform
```

Other commands: `run` (console mode, Ctrl+C to stop), `check` (validate the configuration), `version`. Logs go to standard error in console mode (`UNDENIA_LOG=debug`), and life-cycle and tampering events go to the Application event log (source `Undenia Sensor`: 1000 started, 1001 stopping, 1002 stopped, 1100 error, 1200 tampering, 1300 degraded protection).

## Configuration

`%ProgramData%\Undenia\config.toml`: the sections of the core (`[upload]`, `[buffer]`, `[chain]`, `[agents]`, `[capture]`, `[sdk]` limits, `[metrics]`), plus:

```toml
[windows]
etw_session = "Undenia-Sensor"
key_protection = "auto"          # "tpm", "dpapi"
pipe_name = '\\.\pipe\undenia-sdk'
pipe_allowed_sids = ["S-1-5-11"] # Authenticated Users; SYSTEM and Administrators always allowed
driver = true                    # connect to the minifilter when present
driver_required = false          # refuse to start without it
process_details = true
max_open_files = 65536
udp_window_secs = 60
etw_buffer_kib = 256
```

Windows defaults: state in `%ProgramData%\Undenia\state`, protected paths `%ProgramData%\Undenia\` and `%ProgramFiles%\Undenia\`. `sdk.socket` and `sdk.group` do not apply (use `windows.pipe_*`).

The SDK pipe accepts one JSON object per line, either the envelope of the Undenia SDKs (`{"v":1,"type":"declared","kind":…,"agent":…,"data":…}`) or the core's local form (`{"kind":…,"data":…}`), and answers `{"ok":true}` or `{"ok":false,"error":…}`.

## Permissions and protection

| Asset | Protection |
| --- | --- |
| Service | LocalSystem with a service SID and a restricted privilege list; protected service DACL (administrators can stop it, not reconfigure it through the SCM); automatic restart on failure, including error exits; preshutdown handling so that the final checkpoint is signed; every stop recorded in the chain (`sensor.stopped` with `service_stop`, `system_shutdown`…) and in the event log |
| Signing key and buffer key | 32-byte secrets wrapped by a non-exportable **TPM 2.0** RSA key (Microsoft Platform Crypto Provider, RSA-OAEP-SHA256) or, without a TPM, **DPAPI machine scope**; a per-purpose label is bound to each blob; files under `state\keys` with a SYSTEM-only protected DACL, checked before every read (a file readable by anyone else is refused, not repaired); unwrapped only in the service's memory, wiped on drop |
| Local buffer | Encrypted by the core; SYSTEM-only DACL |
| Folders | Protected DACLs (no inheritance from `%ProgramData%`); reparse points (links, junctions) refused |
| SDK pipe | Protected DACL (no `FILE_CREATE_PIPE_INSTANCE` for clients), remote clients rejected, network logons denied, first-instance flag against name squatting; sender identified by the kernel (`GetNamedPipeClientProcessId`) and its token; bounded lines, connections and rate |
| Files, registry keys and process | Minifilter: see [`windows-driver`](../windows-driver/README.md) |

**Why a TPM-wrapped Ed25519 key rather than a TPM key?** The evidence format requires Ed25519 (SPEC §2); TPM 2.0 chips do not implement it. Wrapping keeps the seed unusable outside this machine and this TPM; the price is that the seed lives in the service's memory while it runs. The [`keystore`](src/keystore.rs) abstraction lets a provider that signs Ed25519 in hardware replace it later.

## Threat covered

- An agent running as a standard user: cannot read the keys, the buffer or the configuration, cannot stop or reconfigure the service, cannot impersonate another process on the SDK pipe, cannot hide its processes, file writes or connections from the kernel providers.
- An agent running as administrator (misconfiguration): with the driver, cannot modify or delete the sensor's files, kill or suspend the service, or change the service and driver registry keys; its attempts are recorded. It can still stop the service through the SCM, which is recorded and visible on the platform as a stop followed by missing heartbeats.

## Limits

- ETW is asynchronous: events are observed, not blocked. A process that runs for a very short time may be gone before its command line is read (`argv` then holds only the image path). `cwd` is not reported.
- ETW real-time sessions can lose events under extreme load; losses of the sensor's own queue are recorded as `sensor.gap`.
- An administrator can stop or uninstall the sensor, disable ETW providers, or boot without the driver; this is visible (stop event, gaps, heartbeats) but not preventable. Protected Process Light is not available outside the Microsoft Virus Initiative.
- DNS names are not resolved (`dst_host` absent).
- The `uid` of `process.exec` is the relative id of the user's SID, not the full SID.

## Development

The platform-independent logic (ETW decoding with simulated events, path translation, command-line splitting, configuration, key file format, security descriptors, driver protocol, SDK envelope) is tested on every OS:

```sh
cargo test -p undenia-sensor-windows
cargo clippy -p undenia-sensor-windows --all-targets --target x86_64-pc-windows-msvc -- -D warnings
```

The Windows bindings (`src/windows/`) are the only code with `unsafe`; each block states why it is sound.
