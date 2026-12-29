# Windows sensor (`undenia-sensor.exe`)

Part of the [Undenia sensor](../README.md). A Windows service that observes AI agents with Event Tracing for Windows (ETW) and hands what it sees to the shared Rust core ([`sensor/core`](../core)), which recognizes agents, chains and signs the events ([SPEC](../../spec/SPEC.md)), buffers them encrypted and uploads them.

The released installer runs the sensor with **ETW only** (capture mode `etw`). The [`undenia-filter`](../windows-driver/README.md) minifilter, which adds tamper protection, is optional and **not shipped**: it needs an EV certificate and Microsoft signing, and is kept in this repository, built and test-signed in CI, for development. The service detects it at start and uses it only if a developer installed a test-signed build (capture mode `etw+minifilter`).

## What is captured

| SPEC §6 event | Source |
| --- | --- |
| `process.exec` | `Microsoft-Windows-Kernel-Process` event 1, enriched with the command line (`NtQueryInformationProcess`) and the user (relative id of the token's SID as `uid`; `4294967295` when unknown) |
| `process.exit` | `Microsoft-Windows-Kernel-Process` event 2 (exit code) |
| `file.open`, `file.write`, `file.delete`, `file.rename` | `Microsoft-Windows-Kernel-File` events 12, 30, 16, 14, 26, 27; writes are attributed to the process that opened the file, also when the cache manager flushes them |
| `net.connect` | `Microsoft-Windows-Kernel-Network` events 12/28 (TCP connect) and 42/58 (UDP send, once per destination and process per minute) |
| `llm.*`, `mcp.*`, `approval.*` | SDKs, through the named pipe `\\.\pipe\undenia-sdk` |
| `sensor.tamper` | ETW only: changes to protected paths by an agent process, recorded after the fact. With the minifilter: also attempts by any process, attempts to terminate or suspend the service, and changes to its registry keys, all denied |
| `sensor.started`, `sensor.stopped` (with the reason), `sensor.gap`, `sensor.health` | Core, with `capture_mode` (`etw` or `etw+minifilter`) |

Only processes that belong to an agent session are recorded: the core's rules recognize agent executables (Claude Code, Codex, Gemini CLI, Aider, Python agent frameworks…), and their descendants follow. On Windows, rules also match `.exe` paths (`*\claude.exe`) and npm paths with backslashes. File and network events of other processes are dropped in the ETW callback, before the queue.

Paths are reported in Win32 form (`C:\Users\…`): NT device paths from the kernel are translated with the drive letter map, refreshed every minute.

## Capture modes

| | `etw` (released installer) | `etw+minifilter` (development, test-signed driver) |
| --- | --- | --- |
| Processes, files, network of agent processes, SDK events | Yes | Yes |
| Change to a protected path (configuration, keys, buffer, binaries) by an agent | Recorded after the fact (`sensor.tamper`), not prevented | Denied and recorded |
| Same change by a non-agent process, including an administrator's shell | Not seen (ETW events of non-agent processes are dropped) | Denied and recorded |
| Attempt to terminate, suspend or write the memory of the service | Not seen; only administrators have the rights, and a stop is visible as missing heartbeats | Denied and recorded (`sensor.tamper`, `signal` 9) |
| Change to the service's registry keys | Standard users are stopped by the service DACL; administrators are neither stopped nor recorded | Denied and recorded |
| Protection of the sensor's files from boot, before the service starts | ACLs only | Driver, from boot |

How the mode is chosen and reported:

- **At start**, the service tries **once** to connect to the driver's port (`\UndeniaSensorPort`). Driver absent: ETW only, no error, no retry loop; the Application log gets an information event 1010 with the mode. Driver loaded but refusing the connection: ETW only, with a warning in the service log. `windows.driver = false` skips the detection; `windows.driver_required = true` (development only) makes an absent driver a start failure.
- **In the evidence**, `sensor.started`, `sensor.stopped` and every `sensor.health` carry `capture_mode`. The status file and the Prometheus endpoint report it too (`undenia_sensor_capture_mode{mode="etw"} 1`).
- **If the driver goes away while the service runs** (unloaded or removed), the service switches to ETW only at once and writes a signed `sensor.health` event with `capture_mode = "etw"`, `previous_capture_mode = "etw+minifilter"` and `capture_mode_reason = "driver_disconnected"`, plus a warning 1300 in the Application log. It then makes **one** reconnection attempt 30 seconds later (a driver being updated); if the driver is back, a second `sensor.health` records `driver_reconnected`. Otherwise it stays in ETW mode until the service restarts. There is never more than one attempt per service run.

The detection and supervision logic is in [`src/capture_mode.rs`](src/capture_mode.rs), written against a `DriverProbe` trait so that it is tested on every OS with a simulated driver ([`tests/etw_only.rs`](tests/etw_only.rs): driver absent; present then removed; removed then back).

## Installation

Use the MSI ([`packaging/msi`](../../packaging/msi/README.md)); it installs the service, the event log source and the folders with their ACLs. It installs no driver.

```powershell
msiexec /i undenia-sensor-0.1.0-x64.msi /qn
sc.exe query UndeniaSensor
& "$env:ProgramFiles\Undenia\undenia-sensor.exe" pubkey    # public key of the sensor
```

### Enrollment

From an administrator's PowerShell, with the service running and a single-use token:

```powershell
Get-Content .\token.txt | & "$env:ProgramFiles\Undenia\undenia-sensor.exe" enroll --url https://api.undenia.com --token-file -
```

`enroll [--ca-file PEM] [--api platform|community] [--force | --if-needed]` works as on Linux and macOS: a new TLS key and its certificate are written to `%ProgramData%\Undenia\state\tls` (`client.key`, `client.crt`, `ca.crt`), readable by SYSTEM only. Then set `[upload]` in `config.toml` to these files and run `Restart-Service UndeniaSensor`.

The signing key is readable by SYSTEM only, so the command does not enrol by itself: it asks the service, over the pipe `\\.\pipe\undenia-control`, reserved to SYSTEM and Administrators. Before sending the token, it checks that the pipe is served by the process that the Service Control Manager runs as `UndeniaSensor`. The token is never written to disk, logged or put on a command line. `pubkey` uses the same pipe while the service runs.

Other commands: `enroll` (above), `run` (console mode, Ctrl+C to stop), `check` (validate the configuration), `version`. Logs go to standard error in console mode (`UNDENIA_LOG=debug`), and life-cycle and tampering events go to the Application event log (source `Undenia Sensor`: 1000 started, 1001 stopping, 1002 stopped, 1010 capture mode, 1100 error, 1200 tampering reported by the driver, 1300 degraded protection).

## Configuration

`%ProgramData%\Undenia\config.toml`: the sections of the core (`[upload]`, `[buffer]`, `[chain]`, `[agents]`, `[capture]`, `[sdk]` limits, `[metrics]`), plus:

```toml
[windows]
etw_session = "Undenia-Sensor"
key_protection = "auto"          # "tpm", "dpapi"
pipe_name = '\\.\pipe\undenia-sdk'
pipe_allowed_sids = ["S-1-5-11"] # Authenticated Users; SYSTEM and Administrators always allowed
driver = true                    # use the minifilter if a test-signed build is installed
driver_required = false          # development only: refuse to start without it
process_details = true
max_open_files = 65536
udp_window_secs = 60
etw_buffer_kib = 256
```

Windows defaults: state in `%ProgramData%\Undenia\state`, protected paths `%ProgramData%\Undenia\` and `%ProgramFiles%\Undenia\`. `sdk.socket` and `sdk.group` do not apply (use `windows.pipe_*`).

The SDK pipe accepts one JSON object per line, in the formats of the core (`sensor/core/src/sdk.rs`: the envelope of the Undenia SDKs or the local form), and answers `{"ok":true}` or `{"ok":false,"error":…}`.

## Permissions and protection

| Asset | Protection |
| --- | --- |
| Service | LocalSystem with a service SID and a restricted privilege list; protected service DACL (administrators can stop it, not reconfigure it through the SCM); automatic restart on failure, including error exits; preshutdown handling so that the final checkpoint is signed; every stop recorded in the chain (`sensor.stopped` with `service_stop`, `system_shutdown`…) and in the event log |
| Signing key and buffer key | 32-byte secrets wrapped by a non-exportable **TPM 2.0** RSA key (Microsoft Platform Crypto Provider, RSA-OAEP-SHA256) or, without a TPM, **DPAPI machine scope**; a per-purpose label is bound to each blob; files under `state\keys` with a SYSTEM-only protected DACL, checked before every read (a file readable by anyone else is refused, not repaired); unwrapped only in the service's memory, wiped on drop |
| Local buffer | Encrypted by the core; SYSTEM-only DACL |
| Folders | Protected DACLs (no inheritance from `%ProgramData%`); reparse points (links, junctions) refused |
| SDK pipe | Protected DACL (no `FILE_CREATE_PIPE_INSTANCE` for clients), remote clients rejected, network logons denied, first-instance flag against name squatting; sender identified by the kernel (`GetNamedPipeClientProcessId`) and its token; bounded lines, connections and rate |
| Files, registry keys and process | ETW only: ACLs and the service DACL above (they stop standard users, not administrators). With the optional minifilter: see [`windows-driver`](../windows-driver/README.md) |

**Why a TPM-wrapped Ed25519 key rather than a TPM key?** The evidence format requires Ed25519 (SPEC §2); TPM 2.0 chips do not implement it. Wrapping keeps the seed unusable outside this machine and this TPM; the price is that the seed lives in the service's memory while it runs. The [`keystore`](src/keystore.rs) abstraction lets a provider that signs Ed25519 in hardware replace it later.

## Threat covered

- An agent running as a standard user: cannot read the keys, the buffer or the configuration, cannot stop or reconfigure the service, cannot impersonate another process on the SDK pipe, cannot hide its processes, file writes or connections from the kernel providers.
- An agent running as administrator (misconfiguration), in the released ETW-only mode: can stop, kill or reconfigure the service and change its files. Changes it makes to protected paths are recorded as long as the service runs; a stop is recorded (`sensor.stopped`) or, if the process is killed, visible on the platform as missing heartbeats and an unclean restart (`sensor.gap` with `crash`). Run agents without administrator rights.
- With the optional minifilter (development builds): such an agent cannot modify or delete the sensor's files, kill or suspend the service, or change the service and driver registry keys; its attempts are recorded. It can still stop the service through the SCM, which is recorded.

## Limits

- ETW is asynchronous: events are observed, not blocked. A process that runs for a very short time may be gone before its command line is read (`argv` then holds only the image path). `cwd` is not reported.
- ETW real-time sessions can lose events under extreme load; losses of the sensor's own queue are recorded as `sensor.gap`.
- An administrator can stop or uninstall the sensor or disable ETW providers; this is visible (stop event, gaps, heartbeats) but not preventable. Protected Process Light is not available outside the Microsoft Virus Initiative.
- In ETW-only mode, tampering by processes that are not agents is not recorded, and nothing is prevented beyond what ACLs enforce.
- DNS names are not resolved (`dst_host` absent).
- The `uid` of `process.exec` is the relative id of the user's SID, not the full SID.

## Development

The platform-independent logic (ETW decoding with simulated events, path translation, command-line splitting, configuration, key file format, security descriptors, driver protocol, capture mode detection and supervision, SDK envelope) is tested on every OS:

```sh
cargo test -p undenia-sensor-windows
cargo clippy -p undenia-sensor-windows --all-targets --target x86_64-pc-windows-gnu -- -D warnings
```

The Windows bindings (`src/windows/`) are the only code with `unsafe`; each block states why it is sound.
