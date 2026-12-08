# Undenia

**The flight recorder for AI agents.** Undenia records what your agents *actually do* on their machines — processes, files, network, model calls — and turns it into evidence that nobody can rewrite: not the agent, not your admins, not us.

> Status: early prototype. Nothing here is production-ready yet.

## Why

In July 2026, autonomous agents breached Hugging Face's infrastructure. The independent investigation found that many of them tried to delete their own logs, and that roughly 7% of the reviewed transcripts described actions that never happened. A log written by the agent is not evidence. Undenia captures from the execution layer, outside the agent's reach.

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
| [`sensor/`](sensor/) | The sensor: Rust core plus Linux (eBPF), Windows (ETW + driver) and macOS capture layers |
| [`gateway/`](gateway/) | LLM and MCP proxy that records model and tool calls |
| [`verifier/`](verifier/) | Offline verifier (CLI) and WebAssembly library |
| [`sdks/`](sdks/) | Python and TypeScript SDKs, agent framework hooks |
| [`ui/`](ui/) | Design system and Community screens, published as `@undenia/ui` |
| [`community-server/`](community-server/) | Self-hosted ingestion and dashboard |
| [`packaging/`](packaging/) | Installers: MSI, PKG, DEB, RPM, container images |
| [`docs/`](docs/) | User documentation in English, French and Spanish, published to undenia.com/docs (Starlight) |
| [`design/`](design/) | Design proposals for significant changes |

Related repositories: [`rules`](https://github.com/undenia/rules) (detection rules) and [`helm-charts`](https://github.com/undenia/helm-charts) (Kubernetes).

## Getting started

Installers are not published yet. Follow [ROADMAP.md](ROADMAP.md) for the first release.

## Contributing

We welcome contributions of all sizes. Read [CONTRIBUTING.md](CONTRIBUTING.md) — every commit must be signed off under the [Developer Certificate of Origin](https://developercertificate.org/).

- Governance: [GOVERNANCE.md](GOVERNANCE.md)
- Maintainers: [MAINTAINERS.md](MAINTAINERS.md)
- Code of conduct: [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)
- Security issues: [SECURITY.md](SECURITY.md) — please do not open public issues for vulnerabilities.

## License

Apache License 2.0 — see [LICENSE](LICENSE) and [NOTICE](NOTICE).
