# Changelog

All notable changes to this project are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Connectors in `integrations/`: LiteLLM, LangChain / LangGraph, CrewAI, OpenAI Agents SDK, OpenClaw, Hermes Agent, OpenCode, OpenHands, and a tested Goose setup; each with a design document, tests, an end-to-end run through `undenia-gateway`, CI with a weekly canary, and a guide in English, French and Spanish.
- Documentation: the Guides menu is generated from its folder, so a new guide needs no menu change.
- Repository structure, governance and contribution guidelines.
- Evidence format draft 3 (`spec/SPEC.md`) and its reference implementation, the `undenia-format` crate. Draft 3 adds the `sensor.tamper` kind, the ingestion semantics (hello, acknowledgements, retransmission, fork), `BatchAck.has_stored` and HTTPS enrolment.
- `undenia-format`: `CheckpointSigner`, `Checkpoint::sign_with`, `ChainWriter::checkpoint_with` and `UnsignedCheckpoint`, to sign checkpoints with a key that never enters the process (TPM, Secure Enclave, OS keystore); the signature is verified before the checkpoint is returned.
- Verification: keys files version 2 with validity periods (`retired_key`), signed range removed between segments reported as tampered (`unexplained_deletion`), platform receipts (`receipts.jsonl`, `undenia-verify --receipts --platform-key`).
- `undenia-sensor enroll`: obtains the mTLS client certificate with a single-use token and a proof of possession of the signing key (vector `spec/vectors/enroll-proof.json`).
- Test vectors for every implementation of the format (`spec/vectors/`).
- `undenia-verify`, the offline verifier, and its WebAssembly build.
- Windows sensor: the `undenia-filter` minifilter is optional. The service detects it once at start and otherwise runs with ETW alone, without error or retry loop; if the driver goes away while it runs, it switches to ETW alone, records the change and makes a single reconnection attempt. The capture mode (`etw` or `etw+minifilter`) is reported in `sensor.started`, `sensor.stopped`, `sensor.health`, the status file and the Prometheus metric `undenia_sensor_capture_mode` (SPEC §6: optional `capture_mode`, `previous_capture_mode`, `capture_mode_reason`).
- `CODE_SIGNING.md` and an optional SignPath signing step for the Windows release files.
- macOS sensor: user-space capture mode (`capture_mode = "userspace"`): a launchd daemon that samples the process table with libproc, kqueue and FSEvents, without any restricted entitlement. At start it detects once whether the Endpoint Security extension is enabled and running (`systemextensionsctl`, capture lock) and otherwise captures in user space, without error or retry loop. `undenia-sensor probe` prints the mode and what it captures.
- Evidence format: optional `data.completeness` (`"best_effort"`, `"exhaustive"`, SPEC §6). Events from a capture that can miss events without recording a `sensor.gap` carry `"best_effort"`; `undenia-format`, `undenia-verify` (CLI and WebAssembly) and the Python and TypeScript SDKs count them per sensor (`best_effort_events`) and report the informative finding `best_effort_capture` (severity `info`), which changes neither the status nor the exit code. New vector `valid-best-effort-capture.jsonl`. Metric `undenia_sensor_capture_best_effort`.
- `@undenia/ui`: `PartialCaptureBadge`, `isBestEffortEvent`, `countBestEffort`; `EventTimeline` and `ChainStatus` show a "partial capture" badge (en, fr, es).
- macOS release: package build without extension, Developer ID signing, notarization and stapling in the release workflow, enabled by the variable `APPLE_SIGNING_ENABLED`.
- `undenia-gateway`: OpenTelemetry GenAI receiver (`POST /v1/otlp/traces`, OTLP/HTTP protobuf and JSON). Spans of model and tool calls (GenAI semantic conventions, OpenInference, Vercel AI SDK) become declared `llm.*` and `mcp.*` events, content hashed at reception (#51, `design/0002-otel-receiver.md`).

### Changed

- The macOS package installs the user-space sensor only. The Endpoint Security extension stays in the repository and is still compiled by CI, but is no longer packaged until Apple grants the entitlement; `packaging/pkg/check-no-extension.sh` fails a build or a release that contains a system extension.
- The Windows MSI and the release workflow contain user-mode files only: the minifilter driver is no longer packaged (no EV certificate yet). It is still built, analyzed and test-signed in CI, and can be installed on test machines with `sensor/windows-driver/dev/install-test-driver.ps1`.
