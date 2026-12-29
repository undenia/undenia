# Roadmap

This is the public roadmap of the open source project. Dates are indicative. Each line links to its user story when one exists; stories marked `needs: maintainer` wait for an account, a decision or a review rather than code.

## 0.1 — first working prototype

The repository goes public when this milestone works end to end.

- [x] Event format v0 in `spec/`
- [x] Sensor on Linux (eBPF), Windows (ETW, user mode) and macOS (user space): processes, files, network, secret access
- [x] Automatic detection of Claude Code and Codex
- [x] Hash chain, sensor signatures, offline verifiers (Rust and Python)
- [x] OpenTimestamps anchoring
- [x] Self-hosted community server with a local dashboard
- [ ] Demo: an agent asked to erase its traces fails, and the verifier shows it
- [ ] Signed installers and first tag `v0.1.0` ([#121](https://github.com/undenia/undenia/issues/121), [#21](https://github.com/undenia/undenia/issues/21))

## 0.2 — gateway, connectors and cross-checking

### Done

- [x] LLM and MCP gateway (`undenia-gateway`), declared events from SDKs
- [x] Docker and Kubernetes (Helm chart, DaemonSet)
- [x] Community detection rules
- [x] Connectors, priority 1: LiteLLM, LangChain / LangGraph, CrewAI, OpenAI Agents SDK, OpenClaw, Hermes Agent, OpenCode, OpenHands, Goose
- [x] OpenTelemetry GenAI receiver in the gateway (OTLP/HTTP traces) and MCP client setups (Claude Code, Codex, Cursor, VS Code, Claude Desktop…)

### Now: finish and ship the priority 1 connectors

- [ ] Maintainer review: designs 0001 to 0011, close the P1 stories ([#119](https://github.com/undenia/undenia/issues/119))
- [ ] First public releases on PyPI, npm, ghcr.io, the MCP registry and ClawHub ([#118](https://github.com/undenia/undenia/issues/118), [#48](https://github.com/undenia/undenia/issues/48))
- [x] `Client.sendNow()` in the TypeScript SDK, shared by the JS connectors' strict modes ([#108](https://github.com/undenia/undenia/issues/108))
- [x] OpenTelemetry receiver tested on spans captured from LangGraph, CrewAI, OpenAI Agents, Strands and Microsoft Agent Framework ([#111](https://github.com/undenia/undenia/issues/111))
- [x] Compatibility matrix of the connectors in the docs ([#116](https://github.com/undenia/undenia/issues/116))

### Next: deeper evidence from the connectors

- [x] Strict mode for CrewAI and the OpenAI Agents SDK, Python and JavaScript ([#109](https://github.com/undenia/undenia/issues/109))
- [x] OpenHands: strict mode, real MCP server names, GUI app ([#110](https://github.com/undenia/undenia/issues/110))
- [x] Goose built-in tools through hooks ([#115](https://github.com/undenia/undenia/issues/115))
- [x] OTLP/gRPC and GenAI log events in the receiver ([#112](https://github.com/undenia/undenia/issues/112))
- [ ] `tool.call` / `tool.result` kinds for non-MCP tools: RFC drafted (design 0012), awaiting approval, then format, verifiers and connectors ([#113](https://github.com/undenia/undenia/issues/113))
- [ ] RFC: handoffs, guardrails, retrievers and A2A, drafted (design 0013), awaiting decisions ([#114](https://github.com/undenia/undenia/issues/114))
- [x] OTel receiver: Pydantic AI fallback attempts and Codex CLI tool calls ([#139](https://github.com/undenia/undenia/issues/139), [#140](https://github.com/undenia/undenia/issues/140))
- [x] OTel receiver: Strands tool content with the latest conventions ([#150](https://github.com/undenia/undenia/issues/150)); Gemini CLI telemetry and Gemini dialect ([#151](https://github.com/undenia/undenia/issues/151))
- [x] Flaky tests in the OpenAI Agents Python connector ([#145](https://github.com/undenia/undenia/issues/145))
- [ ] Cross-checking what the agent says against what the sensor saw, extended to connector events
- [ ] Community launch of each connector after its release ([#120](https://github.com/undenia/undenia/issues/120), [#49](https://github.com/undenia/undenia/issues/49))

### Then: priority 2 and 3 connectors ([#92](https://github.com/undenia/undenia/issues/92))

- [ ] OpenTelemetry family, built on the receiver: Collector ([#61](https://github.com/undenia/undenia/issues/61), done), Microsoft Agent Framework ([#63](https://github.com/undenia/undenia/issues/63), done), Pydantic AI ([#64](https://github.com/undenia/undenia/issues/64), done), Strands ([#65](https://github.com/undenia/undenia/issues/65), done), OpenLLMetry ([#77](https://github.com/undenia/undenia/issues/77), done), smolagents ([#79](https://github.com/undenia/undenia/issues/79), done), Agno ([#80](https://github.com/undenia/undenia/issues/80), done), VoltAgent ([#81](https://github.com/undenia/undenia/issues/81), done)
- [ ] Native connectors: LlamaIndex ([#62](https://github.com/undenia/undenia/issues/62), done), Google ADK ([#66](https://github.com/undenia/undenia/issues/66), done), Vercel AI SDK ([#67](https://github.com/undenia/undenia/issues/67), done), Mastra ([#68](https://github.com/undenia/undenia/issues/68), done), Cline ([#71](https://github.com/undenia/undenia/issues/71), done), n8n ([#74](https://github.com/undenia/undenia/issues/74), done), ContextForge ([#76](https://github.com/undenia/undenia/issues/76), done), Haystack ([#78](https://github.com/undenia/undenia/issues/78), done), DSPy ([#82](https://github.com/undenia/undenia/issues/82), done), Open WebUI ([#88](https://github.com/undenia/undenia/issues/88), done), browser-use ([#89](https://github.com/undenia/undenia/issues/89), done), Bifrost ([#90](https://github.com/undenia/undenia/issues/90), done), Docker MCP Gateway ([#91](https://github.com/undenia/undenia/issues/91), done)
- [ ] Gateway setups: Codex CLI ([#69](https://github.com/undenia/undenia/issues/69), done), Gemini CLI ([#70](https://github.com/undenia/undenia/issues/70), done), Dify ([#72](https://github.com/undenia/undenia/issues/72), done), Langflow ([#73](https://github.com/undenia/undenia/issues/73), done), agentgateway ([#75](https://github.com/undenia/undenia/issues/75), done), Letta ([#83](https://github.com/undenia/undenia/issues/83), done), Continue ([#84](https://github.com/undenia/undenia/issues/84), done), Aider ([#85](https://github.com/undenia/undenia/issues/85), done), AutoGPT ([#86](https://github.com/undenia/undenia/issues/86), done), Flowise ([#87](https://github.com/undenia/undenia/issues/87), done)

## 0.3 — hardening

- [x] Reproducible builds and SLSA provenance in the release workflow
- [x] Fuzzing of the event format (`spec/rust/fuzz`)
- [x] Mutation testing on the chain, signatures and verifiers ([#117](https://github.com/undenia/undenia/issues/117))
- [ ] TPM and Secure Enclave keys
- [ ] Fuzzing of the verifier and the gateway's parsers, OSS-Fuzz
- [ ] First external security audit

## Later

- macOS Endpoint Security extension ([#18](https://github.com/undenia/undenia/issues/18)) and Windows minifilter driver ([#17](https://github.com/undenia/undenia/issues/17))
- Evidence API for events from systems that are not agents ([#20](https://github.com/undenia/undenia/issues/20))
- SIEM and GRC exports ([#19](https://github.com/undenia/undenia/issues/19))
- Hardware attestation of the sensor
- IDE extensions
- Foundation membership
