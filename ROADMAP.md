# Roadmap

This is the public roadmap of the open source project. Dates are indicative.

## 0.1 — first working prototype

The repository goes public when this milestone works end to end.

- [ ] Event format v0 in `spec/`
- [ ] Sensor on Linux, Windows and macOS: processes, files, network, secret access
- [ ] Automatic detection of Claude Code and Codex
- [ ] Hash chain, sensor signatures, offline verifier
- [ ] OpenTimestamps anchoring
- [ ] Self-hosted community server with a local dashboard
- [ ] Demo: an agent asked to erase its traces fails, and the verifier shows it

## 0.2 — gateway and cross-checking

- [ ] LLM and MCP gateway
- [ ] Cross-checking what the agent says against what the sensor saw
- [ ] Docker and Kubernetes (Helm chart, DaemonSet)
- [ ] Community detection rules
- [ ] Connectors, priority 1: LiteLLM, LangChain / LangGraph, CrewAI, OpenAI Agents SDK, OpenClaw, Hermes Agent, OpenCode, OpenHands, Goose; first releases on PyPI and npm
- [ ] OpenTelemetry GenAI receiver in the gateway ([#51](https://github.com/undenia/undenia/issues/51)) and MCP client configurations ([#52](https://github.com/undenia/undenia/issues/52))
- [ ] Connectors, priorities 2 and 3 ([#92](https://github.com/undenia/undenia/issues/92))

## 0.3 — hardening

- [ ] TPM and Secure Enclave keys
- [ ] Reproducible builds and SLSA provenance
- [ ] Fuzzing of the parser and verifier
- [ ] First external security audit

## Later

- Hardware attestation of the sensor
- IDE extensions
- Foundation membership
