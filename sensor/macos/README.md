# macOS sensor

Part of the [Undenia sensor](../README.md). Two capture modes write the same evidence chain ([SPEC](../../spec/SPEC.md)):

| Capture mode (`capture_mode`) | What runs | Status |
| --- | --- | --- |
| `userspace` | `undenia-sensor`, a launchd daemon (Rust) that samples the process table with public interfaces only: libproc, `sysctl`, kqueue, FSEvents. **No restricted entitlement**, no system extension. | **Released** (`Undenia-Sensor-<version>.pkg`) |
| `endpoint-security` | The Endpoint Security system extension (Swift) described [below](#endpoint-security-extension-not-shipped), with the Rust core inside it. | Kept in this repository and built by CI, **not shipped**: it needs the `com.apple.developer.endpoint-security.client` entitlement, which Apple grants on request |

The user-space capture is **best effort**: it can miss activity without being able to count what it missed. Every event it produces carries `"completeness": "best_effort"` (SPEC §6), so that the verifier (`best_effort_capture` finding, `best_effort_events` per sensor) and the consoles ("partial capture" badge) never present it as a complete record.

## User-space capture (released)

### Start-up: which mode?

At start, once, the daemon decides ([`capture_mode.rs`](core-ffi/src/capture_mode.rs)):

1. `[platform] endpoint_security = "off"` → user space.
2. `systemextensionsctl list` (no entitlement needed): the extension `com.undenia.sensor.extension` is not listed, waits for approval or is not `[activated enabled]` → user space, at once.
3. Enabled: the daemon waits up to `endpoint_security_wait_secs` (default 20 s, checked every 500 ms) for the extension's core to take the **capture lock** (`flock` on `state/capture.lock`). Taken → the extension captures: the daemon exits with status 0 without touching the state folder, and launchd does not restart it (`KeepAlive` = `SuccessfulExit: false`). Not taken (extension blocked, Full Disk Access missing, entitlement refused) → user space.
4. Before starting the chain the daemon takes the capture lock itself; the extension's core takes it too. Only one process can write the chain.

No error, no retry loop. The mode is in `sensor.started`, `sensor.stopped` and every `sensor.health` (`capture_mode`, `completeness`), in the status file (`state/buffer/health.json`) and in the Prometheus metrics `undenia_sensor_capture_mode{mode="userspace"} 1` and `undenia_sensor_capture_best_effort 1`. `undenia-sensor probe` prints the decision, its reason and the table below as JSON.

### Sources

The choice is recorded in the handbook (ADR 0026). Code: [`userspace.rs`](core-ffi/src/userspace.rs) (logic, tested on every platform), [`macos/`](core-ffi/src/macos) (the only module with `unsafe`, every block with a `// SAFETY:` comment).

| Source | Used for | Limits |
| --- | --- | --- |
| `proc_listallpids`, `PROC_PIDTBSDINFO`, `proc_pidpath`, sampled every `poll_interval_ms` (default 500) | process starts and ends, pid reuse (start time), exec in place (new executable) | a process that starts and ends between two samples is missed; a child whose parent ended first is reparented to launchd and loses its attribution |
| `sysctl(KERN_PROCARGS2)`, `PROC_PIDVNODEPATHINFO` | arguments, working directory | read after the start; root needed for other users' processes |
| kqueue `EVFILT_PROC` on agent processes (`NOTE_EXIT`, `NOTE_EXITSTATUS`, `NOTE_FORK`, `NOTE_EXEC`) | exit status at once; immediate sample on fork and exec | only for processes already seen; macOS has no `NOTE_TRACK` |
| `PROC_PIDLISTFDS`, `PROC_PIDFDVNODEPATHINFO`, `PROC_PIDFDSOCKETINFO` on agent processes | files open (`file.open`; `file.write` when opened for writing), TCP and connected UDP sockets (`net.connect`) | only what is open at a sample; deletes and renames are invisible; accepted connections look like outgoing ones |
| FSEvents on the agents' working directories | triggers an immediate descriptor sample | FSEvents has no process id: it never produces an event by itself |
| Unified log (`OSLogStore`, `log stream`) | not used | free-text messages whose format Apple does not guarantee, private data redacted, nothing that libproc does not already give; see the ADR |

Only agent processes are recorded: a mirror of the core's process tracker drops everything else before the queue.

### What is captured

| SPEC §6 | `userspace` | `endpoint-security` adds |
| --- | --- | --- |
| `process.exec` | sampled; short-lived processes missed | every exec, synchronously |
| `process.exit` | agent processes seen by a sample, with the exit status (kqueue) | every exit |
| `file.open`, `file.write` | files held open by an agent at a sample | every open, write, create, truncate |
| `file.delete`, `file.rename` | **not captured** | yes |
| `net.connect` | sockets open at a sample | nothing (no network event in Endpoint Security; a Network Extension is planned) |
| `llm.*`, `mcp.*`, `approval.*` | yes, SDK socket `/var/run/undenia/sdk.sock` | — |
| `sensor.tamper` (file) | a protected file held open for writing by an agent at a sample, after the fact | denied (`AUTH`) and recorded for any process |
| `sensor.tamper` (signal) | **not captured** | denied and recorded |
| Losses | **not countable** (every event is `best_effort`) | `sensor.gap` |

### Rights to grant

| Right | Needed? | Why | How |
| --- | --- | --- | --- |
| Administrator password at installation | Yes | the package installs a root launchd daemon | `sudo installer -pkg …` or the Installer app |
| Run as root | Yes (launchd does it) | arguments, working directory and descriptors of other users' processes | `/Library/LaunchDaemons/com.undenia.sensor.plist` |
| Allow in the Background | Yes, keep it on | macOS 13+ lists the daemon in *System Settings > General > Login Items & Extensions > Allow in the Background*; turning it off stops the sensor (seen as missing heartbeats) | MDM: [`MDM/undenia-background-items.mobileconfig`](MDM/undenia-background-items.mobileconfig) makes it non-removable |
| Full Disk Access | Recommended | without it, FSEvents does not report changes in folders protected by macOS privacy controls (Desktop, Documents, Downloads, iCloud Drive, removable volumes…): fewer immediate samples there; the periodic sampling is not affected | *System Settings > Privacy & Security > Full Disk Access*: add `/Library/Application Support/Undenia/bin/undenia-sensor`; MDM: [`MDM/undenia-daemon-pppc.mobileconfig`](MDM/undenia-daemon-pppc.mobileconfig) (signed builds only) |
| System extension approval, Endpoint Security entitlement | **No** | the extension is not shipped | — |
| Accessibility, Screen Recording, Input Monitoring | No | never used | — |

### Install, operate, remove

```sh
sudo installer -pkg Undenia-Sensor-<version>.pkg -target /
sudo "/Library/Application Support/Undenia/bin/undenia-sensor" probe     # capture mode and reason
sudo "/Library/Application Support/Undenia/bin/undenia-sensor" health    # liveness
sudo "/Library/Application Support/Undenia/bin/undenia-sensor" enroll --url https://<platform or server> --token-file -
                                                                          # then set [upload] mode = "platform" or "community"
sudo launchctl print system/com.undenia.sensor
sudo "/Library/Application Support/Undenia/bin/uninstall.sh"            # keeps the data folder
```

Configuration: `/Library/Application Support/Undenia/config.toml` (core sections, and `[platform]`: `endpoint_security` = `"auto"`/`"off"`, `endpoint_security_wait_secs`, `poll_interval_ms`, `kqueue`, `fsevents`). Logs: `/Library/Logs/Undenia/sensor.log`. Keys: `state/keys` (root-only files, `0600`); the Secure Enclave protection described below belongs to the extension.

### Threat covered, and not

- An agent running as the user cannot read or change the sensor's state, keys or buffer (root-only), nor stop the launchd job.
- An agent running as root (sudo) can stop the daemon or change its files; this is recorded only if a sample sees it (`sensor.tamper`, missing heartbeats, `sensor.stopped`), never prevented. Run agents **without** administrator rights.
- The capture is partial by nature: absence of an event is not proof of absence of activity.

## Endpoint Security extension (not shipped)

The extension and its host app stay in this repository and are compiled by CI (Rust static library, Swift package with XCTest, unsigned app and extension bundles) so that they remain current, but **no installer ships them** until Apple grants the entitlement. When it runs, it reports `capture_mode = "endpoint-security"`, takes the capture lock, and the user-space daemon defers to it. The rest of this section describes it.

### Architecture

```
Undenia.app (host, sandboxed)            com.undenia.sensor.extension (root, launched by the system)
  OSSystemExtensionRequest  ───────────▶   Swift: ESSensor ── observer client (NOTIFY)
  activate / update / deactivate                           └─ guardian client (AUTH, protected targets only)
                                             │ Observation (JSON, bounded)
                                             ▼
                                           Rust core (static library, C ABI): pre-filter, agent attribution,
                                           hash chain, Ed25519 checkpoints, encrypted buffer, upload, SDK socket
```

**Choice: the core runs inside the extension (static library), not in a separate daemon reached over XPC.**

- *Safest*: the system extension is the most protected process macOS gives a third party: signed with a Developer ID, notarized, approved by the user or MDM (and non-removable with MDM), launched and restarted by the system, bundle under SIP in `/Library/SystemExtensions`, signals from other processes denied by our own `AUTH_SIGNAL` handler. A separate root daemon would be easier to kill or replace, and the XPC channel between the two would need authentication on both ends (audit tokens, code signing requirements); every observation would cross it.
- *Simplest*: one process, one boundary — a C interface of seven functions ([`core-ffi/src/ffi.rs`](core-ffi/src/ffi.rs), [`undenia_sensor.h`](Sources/CUndeniaSensor/include/undenia_sensor.h)) with documented safety contracts. Observations cross it as small JSON objects so that no struct layout is shared between Swift and Rust; the Rust side validates and bounds them like any untrusted input.
- The Rust crate `undenia-sensor-macos` ([`core-ffi`](core-ffi)) is the macOS sensor built on the shared core; it compiles for `aarch64-apple-darwin` and `x86_64-apple-darwin` and is merged into a universal library by `make rust`.

| Directory | Content |
| --- | --- |
| `core-ffi/` | Rust: the user-space daemon (`src/main.rs`, `userspace.rs`, `capture_mode.rs`, `capture_lock.rs`, `macos/`) and the bridge of the extension (observation decoding, agent pre-filter, macOS defaults, C interface); unit tests run on any OS, live tests on macOS |
| `Sources/UndeniaCore/` | Swift logic without system dependencies: observation encoding, protection policy, sealed secrets, settings, activation state, `KERN_PROCARGS2` parser |
| `Sources/UndeniaEndpointSecurity/` | Endpoint Security clients, Rust bridge, start-up process scan |
| `Sources/CUndeniaSensor/` | C header and module map of the Rust library |
| `App/Extension/` | Extension entry point, entitlements |
| `App/Host/` | Host app (SwiftUI, en/fr/es string catalog), entitlements |
| `Tests/UndeniaCoreTests/` | XCTest suites |
| `MDM/` | Example configuration profiles |
| `project.yml` | Xcode project (XcodeGen) for the app and extension bundles |

### What is captured

| SPEC §6 event | Endpoint Security source |
| --- | --- |
| `process.exec` | `NOTIFY_EXEC` (path, argv, cwd, real uid), plus a start-up scan of running processes (`preexisting`) |
| `process.exit` | `NOTIFY_EXIT` (exit status) |
| (attribution) | `NOTIFY_FORK` |
| `file.open` / `file.write` | `NOTIFY_OPEN` (write when opened with `FWRITE`, `O_APPEND` or `O_TRUNC`), `NOTIFY_CLOSE` with `modified`, `NOTIFY_CREATE`, `NOTIFY_TRUNCATE`, `NOTIFY_LINK` |
| `file.delete`, `file.rename` | `NOTIFY_UNLINK`, `NOTIFY_RENAME` |
| `llm.*`, `mcp.*`, `approval.*` | SDKs through the Unix socket `/var/run/undenia/sdk.sock` served by the core |
| `sensor.tamper` | Denied `AUTH` attempts by agents, and every denied signal |
| `sensor.gap` | Endpoint Security sequence-number gaps (dropped messages) and core queue overflows |

`NOTIFY_WRITE` is not subscribed: it fires for every `write(2)` and would cost far more than `CLOSE`+`modified`, which reports each modified file once per open. Only agent sessions are recorded: file events of other processes are dropped by the Rust pre-filter before the queue.

`net.connect` is **not captured on macOS yet**: Endpoint Security has no event for outgoing network connections. It needs a Network Extension content filter (`NEFilterDataProvider`), planned as a second system extension; the observation schema already supports it.

### Self-protection (`AUTH` events)

The guardian client uses **inverted target-path muting** (macOS 13): it only receives `AUTH` events whose target is under a protected prefix, so no latency is added to the rest of the system.

| Target | Denied for every process except the extension |
| --- | --- |
| `/Library/Application Support/Undenia/` (configuration, state, keys, buffer) | open for writing (`AUTH_OPEN` flags), create, unlink, rename (source or destination), link, truncate, mode/owner/flags/ACL/extended attribute changes, exchangedata, clone |
| `/Applications/Undenia.app/` | same, except Apple's package installers (`com.apple.installd`, `com.apple.system_installd`, platform binaries) for upgrades |
| The extension process | `AUTH_SIGNAL` from anyone but launchd (deactivation, replacement, shutdown) and itself |

Every denial is written to the unified log (`subsystem com.undenia.sensor`) and submitted to the core; signals are recorded as `sensor.tamper` whoever sent them; file attempts are recorded when the process belongs to an agent session.

### Keys

The sensor signs with **Ed25519** (SPEC §2), which the Secure Enclave does not implement. The 32-byte signing seed and the buffer key are therefore **sealed to a Secure Enclave P-256 key** (ephemeral ECDH, HKDF-SHA256, AES-256-GCM, purpose-bound label; [`SealedSecret.swift`](Sources/UndeniaCore/SealedSecret.swift)). The Secure Enclave key's `dataRepresentation` and the sealed blobs are root-only files (`0600`, directory `0700`, no symlinks, checked before use) under `state/keys`; they are useless on another Mac. The seeds are unwrapped into the extension's memory at start, copied into the core and wiped. On Macs without a Secure Enclave (VMs), a software key is used and reported as degraded; MDM can require the Secure Enclave (`RequireSecureEnclave`). The abstraction (`WrappingKeyProvider`) lets a Keychain- or hardware-signing provider replace it later.

### Installation and permissions

1. Deploy with MDM, **before** the package, the profiles of [`MDM/`](MDM) (replace the example Team ID):
   - `undenia-system-extension.mobileconfig` — system extension policy: allows `com.undenia.sensor.extension` (type `EndpointSecurityExtension`) and makes it non-removable;
   - `undenia-pppc.mobileconfig` — PPPC: Full Disk Access (`SystemPolicyAllFiles`) for the extension, pinned to its code requirement (Endpoint Security clients need it);
   - `undenia-settings.mobileconfig` — optional settings (domain `com.undenia.sensor`).
2. Install the app bundle (no package ships it today). The app asks the system to activate the extension. Without MDM, approve it in *System Settings > General > Login Items & Extensions* and grant Full Disk Access.
3. The extension starts at boot before other processes (`NSEndpointSecurityEarlyBoot`).

Entitlements:

| Bundle | Entitlement |
| --- | --- |
| Extension `com.undenia.sensor.extension` | `com.apple.developer.endpoint-security.client` (granted by Apple on request) |
| App `com.undenia.sensor` | `com.apple.developer.system-extension.install`, App Sandbox |

Configuration: `/Library/Application Support/Undenia/config.toml` (core sections; macOS defaults for the state folder, SDK socket and protected paths).

### Threat covered

- An agent running as the user or as root (sudo) cannot modify, delete or rename the sensor's configuration, keys, buffer or app bundle, cannot kill or suspend the extension with signals, and cannot hide its processes and file activity from Endpoint Security.
- Stopping the sensor requires deactivating the system extension (user confirmation, or impossible when MDM marks it non-removable) or disabling SIP: visible as `sensor.stopped` and missing heartbeats on the platform.

### Limits

- No network capture until the Network Extension is added (see above).
- Endpoint Security drops messages under extreme load; drops are recorded as `sensor.gap`.
- A root process can still unload the extension when SIP is disabled, or from Recovery; that leaves a gap.
- File attempts by non-agent processes are logged in the unified log; the evidence chain records them only for agents (signals are recorded for everyone).
- `uid` is the real uid of the process.

## Development

```sh
cargo test -p undenia-sensor-macos                       # any OS: logic, simulated Mac, fallback
cargo test -p undenia-sensor-macos --test macos_live     # macOS: libproc, kqueue, FSEvents, daemon end to end
cargo clippy -p undenia-sensor-macos --all-targets --target aarch64-apple-darwin -- -D warnings
make -C sensor/macos daemon                              # universal user-space binary
packaging/pkg/build.sh sensor/macos/build/daemon/undenia-sensor 0.1.0 build/pkg
cd sensor/macos && make rust && swift test               # extension: Rust static library, XCTest
make project && open Undenia.xcodeproj                   # extension: app and extension bundles
```

Running the extension needs SIP-enabled test Macs with the entitlement-bearing provisioning profiles, or a test Mac with `systemextensionsctl developer on` and SIP disabled (development only).
