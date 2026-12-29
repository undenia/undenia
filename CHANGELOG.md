# Changelog

All notable changes to this project are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.2] - 2026-12-30

### Added

- Connector: ContextForge, IBM's MCP gateway (`contextforge-undenia`), with a strict mode that refuses a tool call whose evidence is not accepted (design 0030, #76).
- Connector: Haystack pipelines and agents (`undenia-haystack`), a tracer that records generator runs, tool calls and human confirmations, with a strict mode (design 0031, #78).
- Connector: DSPy programs (`dspy-undenia`), a callback that records language model calls, tool calls and answers taken from DSPy's cache (design 0032, #82).
- Verified OpenTelemetry setups for smolagents (design 0033, #79) and Agno (design 0034, #80): their OpenInference spans, sent to the gateway's receiver.
- Verified setup for VoltAgent (design 0035, #81): one file to copy sends the AI SDK spans of its agents, sub-agents included, to the gateway's receiver.
- Verified setup for Aider (design 0036, #85): a configuration file sends its model calls through the gateway.
- Verified setup for Continue (design 0037, #84): a configuration file sends its model calls and MCP tool calls through the gateway.
- Verified setup for Letta (design 0038, #83): two commands send the model calls and MCP tool calls of Letta Code agents through the gateway.
- Verified setup for browser-use (design 0039, #89): its OpenTelemetry spans go to the gateway's receiver.
- Verified setup for Bifrost (design 0040, #90): its OpenTelemetry spans go to the gateway's receiver, which reads its virtual keys, MCP server names and failed tools.
- Open WebUI filter function (design 0041, #88): one file that declares each exchange and each tool call, by hash.
- Verified setup for Docker MCP Gateway (design 0042, #91): `undenia-gateway` in front of it, over HTTP or stdio.
- Verified setup for Flowise (design 0043, #87): model calls and MCP servers through `undenia-gateway`.
- Verified setup for AutoGPT (design 0044, #86): AI blocks, chat and MCP Tool block through `undenia-gateway`.

### Fixed

- Linux sensor: it stopped right after its start on kernels before 6.4 (such as 5.15 on Ubuntu 22.04 and 6.1 on Debian 12), and could not follow any agent before 5.19 where eBPF is refused to unprivileged users. On those last kernels it now keeps `CAP_BPF`.
- Linux sensor: what an agent does in its first instants, before the sensor recognizes it, is recorded, and declared by a `sensor.gap` when it cannot be (design 0045, #189).
- OpenTelemetry receiver, agentgateway: tool calls keep their argument and result hashes from agentgateway 1.5, name their MCP target as `server`, and failed calls are flagged (#159).
- OpenTelemetry receiver, OpenLLMetry: `@tool` arguments and results are hashed, MCP tool calls are recorded, LangChain tool calls keep the model's tool call id, and LangGraph's run id is no longer taken for the agent's identity. The Collector filter keeps the new spans: update `undenia.yaml` if you copied it (#159).

## [0.1.1] - 2026-12-29

### Added

- DEB and RPM packages of the Linux sensor in the releases (x86_64 and arm64; Debian 12, Ubuntu 22.04, RHEL 9, Fedora and later), built from the same binary as the archive, installed on six distributions and tested with a live capture in CI (`packaging/linux/build.sh`).
- Container images `ghcr.io/undenia/sensor`, `gateway` and `community-server` in the releases (x86-64 and ARM64), assembled from the binaries of the archives, reproducible, signed with Cosign, with their SBOM and covered by the SLSA provenance (`packaging/container/`).
- Windows sensor: `undenia-sensor.exe enroll`, with the same options as on Linux and macOS. An administrator's command asks the running service, which holds the signing key, over a pipe reserved to SYSTEM and Administrators.
- Connectors and setups: Microsoft Agent Framework (Python helper and .NET), Strands Agents (Python and TypeScript), Gemini CLI, and Cline hooks (`@undenia/cline-hooks`) (designs 0021 to 0024, #63, #65, #70, #71).
- OpenAI Agents SDK JavaScript strict mode, through a model wrapper (#109).
- OpenTelemetry receiver: Codex CLI tool calls from its spans and logs; Pydantic AI fallback attempts no longer hide the answering call; Pydantic AI 1.0 `agent_name` (#139, #140).
- Connectors and setups: LlamaIndex, Google ADK, Vercel AI SDK, Mastra, Pydantic AI, Codex CLI, OpenTelemetry Collector, and `undenia-goose-hooks` for Goose's built-in tools (designs 0014 to 0020, #62, #66, #67, #68, #64, #69, #61, #115).
- Strict modes (a call is refused when its evidence is not accepted): CrewAI, OpenAI Agents SDK (Python), OpenHands (tool actions), LangChain JS, Google ADK; OpenClaw and OpenCode now use the SDK (#109, #110, #108).
- `undenia` (Python SDK) 0.2.0: first release with `Client.send_now()`. The Python connectors now require `undenia>=0.2.0`: with 0.1.0 their strict modes refused every call.
- `@undenia/sdk` 0.2.0: `Client.sendNow()`, the TypeScript counterpart of Python's `send_now()` (#108).
- OpenHands: real MCP server names, ACP tool calls, and the GUI app through `undenia-gateway` (#110).
- `undenia-gateway` OpenTelemetry receiver: fixtures captured from LangGraph, CrewAI, OpenAI Agents SDK, Strands and Microsoft Agent Framework, with a weekly re-capture canary; optional OTLP/gRPC listener (`otlp.grpc_listen`) and `/v1/otlp/logs`, GenAI log events hashed into the matching events (#111, #112).
- Connector compatibility matrix: one `compat.json` per connector, checked against the workflows in CI, and a generated reference page in three languages (#116).
- Mutation testing of the chain, signatures and verifiers (cargo-mutants, Stryker), weekly and on pull requests touching them (#117).
- RFCs 0012 (`tool.*` kinds) and 0013 (agent interaction kinds), for maintainer review (#113, #114).
- Connectors in `integrations/`: LiteLLM, LangChain / LangGraph, CrewAI, OpenAI Agents SDK, OpenClaw, Hermes Agent, OpenCode, OpenHands, and a tested Goose setup; each with a design document, tests, an end-to-end run through `undenia-gateway`, CI with a weekly canary, and a guide in English, French and Spanish.
- Documentation: the Guides menu is generated from its folder, so a new guide needs no menu change.
- `undenia-gateway`: OpenTelemetry GenAI receiver (`POST /v1/otlp/traces`, OTLP/HTTP protobuf and JSON). Spans of model and tool calls (GenAI semantic conventions, OpenInference, Vercel AI SDK) become declared `llm.*` and `mcp.*` events, content hashed at reception (#51, `design/0002-otel-receiver.md`).

### Changed

- `@undenia/ui` depends on `react-intl` 13 (was 12). An application that calls `react-intl` itself next to the package must move to 13 too, so that both share one context.
- Dependencies: RustCrypto generation (hmac 0.13, aes-gcm 0.11, sha2 0.11), getrandom 0.4, toml 0.9, base64 0.23, utoipa 6, tower-http 0.7, yaml-rust2 0.13, aya 0.16, TypeScript 7; no test vector changed.

### Fixed

- Linux sensor: on Linux 6.19 and later (Ubuntu's 7.0 kernels, for instance), file operations and exec arguments were recorded on one CPU only and lost without a `sensor.gap` on the others. The sensor now opens the perf events that these kernels need on every CPU.
- Releases: the Linux sensor of `v0.1.0` was built without its eBPF programs and stopped at start (`eBPF object /usr/lib/undenia/undenia-sensor.bpf.o: No such file or directory`). They are now embedded, built with a pinned toolchain, and covered by the reproducibility check.
- Linux service: the systemd unit set `NoNewPrivileges=yes`, which left the sensor without `CAP_SETUID`, so it stopped at start with `setresuid: Operation not permitted`. The sensor sets `no_new_privs` itself when it drops its privileges.
- Releases: `undenia-server` embeds the dashboard. In `v0.1.0`, it served a page saying that the interface was not built.
- Releases: each archive contains the sensor of its own system only. The Linux and Windows sensors have the same file name, and building both could put the wrong one in an archive.
- Windows sensor: `pubkey` works for an administrator while the service runs (the key file is readable by SYSTEM only).

## [0.1.0] - 2026-12-21

### Added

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

### Changed

- The macOS package installs the user-space sensor only. The Endpoint Security extension stays in the repository and is still compiled by CI, but is no longer packaged until Apple grants the entitlement; `packaging/pkg/check-no-extension.sh` fails a build or a release that contains a system extension.
- The Windows MSI and the release workflow contain user-mode files only: the minifilter driver is no longer packaged (no EV certificate yet). It is still built, analyzed and test-signed in CI, and can be installed on test machines with `sensor/windows-driver/dev/install-test-driver.ps1`.
