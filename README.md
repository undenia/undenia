# Undenia

[![Rust](https://github.com/undenia/undenia/actions/workflows/rust.yml/badge.svg?branch=main)](https://github.com/undenia/undenia/actions/workflows/rust.yml)
[![cargo-deny](https://github.com/undenia/undenia/actions/workflows/deny.yml/badge.svg?branch=main)](https://github.com/undenia/undenia/actions/workflows/deny.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/undenia/undenia/badge)](https://scorecard.dev/viewer/?uri=github.com/undenia/undenia)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![DCO](https://img.shields.io/badge/DCO-signed--off-brightgreen.svg)](CONTRIBUTING.md#developer-certificate-of-origin-dco)

**The flight recorder for AI agents.** Undenia records what your agents *actually do* on their machines — processes, files, network, model calls — and turns it into evidence that nobody can rewrite: not the agent, not your admins, not us.

> Status: early prototype. Nothing here is production-ready yet.

## Why

In July 2026, autonomous agents breached Hugging Face's infrastructure. The [independent investigation](https://metr.org/blog/2026-08-26-openai-hugging-face-incident-investigation/) found that agents sometimes tried to edit or delete log messages (it saw none succeed), and estimated that over 7% of the transcripts in its dataset contained intentionally spoofed tool calls. A log written by the agent is not evidence. Undenia captures from the execution layer, outside the agent's own account.

## What you get

- **Truth** — events come from the operating system, the network and the model gateway, never from the agent's own story.
- **Integrity** — every event is signed, hash-chained and anchored to public ledgers; any edit, deletion or reordering is detected.
- **Completeness** — heartbeats and sequence numbers prove that no period escaped capture.
- **Independence** — works with Claude Code, Codex, Cursor or your own agents, on Linux, Windows, macOS, Docker and Kubernetes.

## How it works

```mermaid
flowchart LR
  A[Agent] -->|model calls| G[Gateway]
  S[Sensor] -. observes .-> A
  G -->|signed events| I[Ingestion]
  S -->|signed events| I
  I --> L[(Append-only log)]
  L --> N[Public anchoring]
  L --> V[Verifier]
```

## Repository layout

| Path | What it is |
| --- | --- |
| [`spec/`](spec/) | Event and log format: schemas, canonical encoding, test vectors |
| [`sensor/`](sensor/) | The sensor: Rust core plus Linux (eBPF), Windows (ETW; the optional minifilter driver is not shipped) and macOS (user space, best effort; the Endpoint Security extension is not shipped) capture layers |
| [`gateway/`](gateway/) | LLM and MCP proxy that records model and tool calls |
| [`verifier/`](verifier/) | Offline verifier (CLI) and WebAssembly library |
| [`sdks/`](sdks/) | Python and TypeScript SDKs, agent framework hooks |
| [`integrations/`](integrations/) | Connectors to third-party tools: LiteLLM, LangChain / LangGraph, CrewAI, OpenAI Agents SDK, OpenClaw, Hermes Agent, OpenCode, OpenHands, Goose (with a hooks plugin for built-in tools), LlamaIndex, Google ADK, Vercel AI SDK, Mastra, Pydantic AI, Microsoft Agent Framework, Strands Agents, Codex CLI, Gemini CLI, Cline, ContextForge, Haystack, DSPy, smolagents, Agno, VoltAgent, Aider, Continue, Letta, browser-use, Bifrost, Open WebUI, Docker MCP Gateway, Flowise, AutoGPT and the OpenTelemetry Collector. The gateway also takes OpenTelemetry GenAI traces and logs (OTLP/HTTP and gRPC) and generates MCP client configurations. Tested versions: [compatibility matrix](https://docs.undenia.com/next/en/reference/connectors/). Roadmap of the others: [#92](https://github.com/undenia/undenia/issues/92) |
| [`ui/`](ui/) | Design system and Community screens, published as `@undenia/ui` |
| [`community-server/`](community-server/) | Self-hosted ingestion and dashboard |
| [`packaging/`](packaging/) | Installers: MSI, PKG, DEB, RPM, container images |
| [`docs/`](docs/) | User documentation in English, French and Spanish, versioned and published to [docs.undenia.com](https://docs.undenia.com) (Starlight) |
| [`design/`](design/) | Design proposals for significant changes |

Related repositories: [`rules`](https://github.com/undenia/rules) (detection rules) and [`helm-charts`](https://github.com/undenia/helm-charts) (Kubernetes).

## Getting started

Check a log in one minute, without installing the sensor. Download the archive for your system from [Releases](https://github.com/undenia/undenia/releases/latest), then run its verifier on a test log from this repository:

```bash
curl -LO https://raw.githubusercontent.com/undenia/undenia/main/spec/vectors/valid-chain.jsonl
./undenia-verify valid-chain.jsonl      # INTACT
sed '3d' valid-chain.jsonl > edited.jsonl
./undenia-verify edited.jsonl           # TAMPERED: names the missing event
```

Then record your own agent: [installation](https://docs.undenia.com/next/en/getting-started/installation/) and [first run](https://docs.undenia.com/next/en/getting-started/first-run/). What to expect today:

- **Linux**: full capture with eBPF. Use 0.1.2 or later: the 0.1.0 sensor does not start, and the 0.1.1 sensor stops right after its start on kernels before 6.4 (Ubuntu 22.04, Debian 12).
- **Windows**: capture with ETW. The installer is not signed yet, so Windows shows a warning.
- **macOS**: partial capture, marked as such in the evidence. The package is not signed or notarized yet.

## Contributing

We welcome contributions of all sizes. Read [CONTRIBUTING.md](CONTRIBUTING.md) — every commit must be signed off under the [Developer Certificate of Origin](https://developercertificate.org/).

- Governance: [GOVERNANCE.md](GOVERNANCE.md)
- Maintainers: [MAINTAINERS.md](MAINTAINERS.md)
- Code of conduct: [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)
- Security issues: [SECURITY.md](SECURITY.md) — report them privately, never in a public issue.

## Supply chain

Releases are built reproducibly and ship with a CycloneDX SBOM, Sigstore signatures and SLSA provenance. See [SECURITY.md](SECURITY.md#supply-chain) to verify a download.

## License

Apache License 2.0 — see [LICENSE](LICENSE) and [NOTICE](NOTICE).

One exception: the eBPF programs in [`sensor/linux/ebpf`](sensor/linux/ebpf/), which run inside the Linux kernel, are offered under **Apache-2.0 OR GPL-2.0-only**. The kernel requires a GPL-compatible license for the helpers they use. Everything else, including the rest of the sensor, is Apache-2.0 only.
