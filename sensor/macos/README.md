# macOS sensor (Endpoint Security system extension)

Part of the [Undenia sensor](../README.md). A system extension that observes AI agents with Apple's **Endpoint Security** framework, protects itself with Endpoint Security `AUTH` events, and runs the shared Rust core ([`sensor/core`](../core)) **in its own process** to chain, sign, buffer and upload the events ([SPEC](../../spec/SPEC.md)).

## Architecture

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
| `core-ffi/` | Rust bridge: observation decoding, agent pre-filter, macOS defaults, C interface; unit tests run on any OS |
| `Sources/UndeniaCore/` | Swift logic without system dependencies: observation encoding, protection policy, sealed secrets, settings, activation state, `KERN_PROCARGS2` parser |
| `Sources/UndeniaEndpointSecurity/` | Endpoint Security clients, Rust bridge, start-up process scan |
| `Sources/CUndeniaSensor/` | C header and module map of the Rust library |
| `App/Extension/` | Extension entry point, entitlements |
| `App/Host/` | Host app (SwiftUI, en/fr/es string catalog), entitlements |
| `Tests/UndeniaCoreTests/` | XCTest suites |
| `MDM/` | Example configuration profiles |
| `project.yml` | Xcode project (XcodeGen) for the app and extension bundles |

## What is captured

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

## Self-protection (`AUTH` events)

The guardian client uses **inverted target-path muting** (macOS 13): it only receives `AUTH` events whose target is under a protected prefix, so no latency is added to the rest of the system.

| Target | Denied for every process except the extension |
| --- | --- |
| `/Library/Application Support/Undenia/` (configuration, state, keys, buffer) | open for writing (`AUTH_OPEN` flags), create, unlink, rename (source or destination), link, truncate, mode/owner/flags/ACL/extended attribute changes, exchangedata, clone |
| `/Applications/Undenia.app/` | same, except Apple's package installers (`com.apple.installd`, `com.apple.system_installd`, platform binaries) for upgrades |
| The extension process | `AUTH_SIGNAL` from anyone but launchd (deactivation, replacement, shutdown) and itself |

Every denial is written to the unified log (`subsystem com.undenia.sensor`) and submitted to the core; signals are recorded as `sensor.tamper` whoever sent them; file attempts are recorded when the process belongs to an agent session.

## Keys

The sensor signs with **Ed25519** (SPEC §2), which the Secure Enclave does not implement. The 32-byte signing seed and the buffer key are therefore **sealed to a Secure Enclave P-256 key** (ephemeral ECDH, HKDF-SHA256, AES-256-GCM, purpose-bound label; [`SealedSecret.swift`](Sources/UndeniaCore/SealedSecret.swift)). The Secure Enclave key's `dataRepresentation` and the sealed blobs are root-only files (`0600`, directory `0700`, no symlinks, checked before use) under `state/keys`; they are useless on another Mac. The seeds are unwrapped into the extension's memory at start, copied into the core and wiped. On Macs without a Secure Enclave (VMs), a software key is used and reported as degraded; MDM can require the Secure Enclave (`RequireSecureEnclave`). The abstraction (`WrappingKeyProvider`) lets a Keychain- or hardware-signing provider replace it later.

## Installation and permissions

1. Deploy with MDM, **before** the package, the profiles of [`MDM/`](MDM) (replace the example Team ID):
   - `undenia-system-extension.mobileconfig` — system extension policy: allows `com.undenia.sensor.extension` (type `EndpointSecurityExtension`) and makes it non-removable;
   - `undenia-pppc.mobileconfig` — PPPC: Full Disk Access (`SystemPolicyAllFiles`) for the extension, pinned to its code requirement (Endpoint Security clients need it);
   - `undenia-settings.mobileconfig` — optional settings (domain `com.undenia.sensor`).
2. Install the package ([`packaging/pkg`](../../packaging/pkg/README.md)). Its postinstall asks the app to activate the extension. Without MDM, approve it in *System Settings > General > Login Items & Extensions* and grant Full Disk Access.
3. The extension starts at boot before other processes (`NSEndpointSecurityEarlyBoot`).

Entitlements:

| Bundle | Entitlement |
| --- | --- |
| Extension `com.undenia.sensor.extension` | `com.apple.developer.endpoint-security.client` (granted by Apple on request) |
| App `com.undenia.sensor` | `com.apple.developer.system-extension.install`, App Sandbox |

Configuration: `/Library/Application Support/Undenia/config.toml` (core sections; macOS defaults for the state folder, SDK socket and protected paths).

## Threat covered

- An agent running as the user or as root (sudo) cannot modify, delete or rename the sensor's configuration, keys, buffer or app bundle, cannot kill or suspend the extension with signals, and cannot hide its processes and file activity from Endpoint Security.
- Stopping the sensor requires deactivating the system extension (user confirmation, or impossible when MDM marks it non-removable) or disabling SIP: visible as `sensor.stopped` and missing heartbeats on the platform.

## Limits

- No network capture until the Network Extension is added (see above).
- Endpoint Security drops messages under extreme load; drops are recorded as `sensor.gap`.
- A root process can still unload the extension when SIP is disabled, or from Recovery; that leaves a gap.
- File attempts by non-agent processes are logged in the unified log; the evidence chain records them only for agents (signals are recorded for everyone).
- `uid` is the real uid of the process.

## Development

```sh
cargo test -p undenia-sensor-macos                       # any OS
cargo check -p undenia-sensor-macos --target aarch64-apple-darwin
cd sensor/macos && make rust && swift test               # macOS (Xcode 15+)
make project && open Undenia.xcodeproj                   # app and extension bundles
```

Running the extension needs SIP-enabled test Macs with the entitlement-bearing provisioning profiles, or a test Mac with `systemextensionsctl developer on` and SIP disabled (development only).
