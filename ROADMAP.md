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
- [ ] Connectors to agent frameworks and AI gateways: LiteLLM first ([#42](https://github.com/undenia/undenia/issues/42)), then the list in [#92](https://github.com/undenia/undenia/issues/92)
- [ ] OpenTelemetry GenAI receiver in the gateway ([#51](https://github.com/undenia/undenia/issues/51))

## 0.3 — hardening

- [ ] TPM and Secure Enclave keys
- [ ] Reproducible builds and SLSA provenance
- [ ] Fuzzing of the parser and verifier
- [ ] First external security audit

## Later

- Hardware attestation of the sensor
- IDE extensions
- Foundation membership
