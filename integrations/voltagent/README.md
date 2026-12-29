# VoltAgent → Undenia

[![Tested with VoltAgent 2.0.0 to latest](https://img.shields.io/badge/tested%20with%20VoltAgent-2.0.0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#voltagent) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-voltagent.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-voltagent.yml?query=event%3Aschedule)

Records every model call and tool call of [VoltAgent](https://voltagent.dev) agents, sub-agents included, as tamper-evident evidence, from the telemetry of the AI SDK that VoltAgent runs on. The spans go to the [OTLP receiver](../otel/README.md) of `undenia-gateway`, which turns each model call into `llm.request` + `llm.response` and each tool call into `mcp.call` + `mcp.result`, hashes the content at reception, chains and signs the events.

There is **no package to install**: one file to copy. Guide: [docs.undenia.com, VoltAgent](https://docs.undenia.com/latest/en/guides/voltagent/). Design: [0035](../../design/0035-voltagent.md).

| | Supported | Tested |
| --- | --- | --- |
| VoltAgent (`@voltagent/core`) | 2.0 and later, below 3 | 2.0.0, 2.11.1, latest |

## Setup

Copy [`typescript/examples/undenia.ts`](typescript/examples/undenia.ts) into your project and use `RecordedAgent` where you used `Agent`:

```ts
import { flush, RecordedAgent } from './undenia.ts'

const agent = new RecordedAgent({ name: 'invoice_agent', instructions: '...', model, tools })
```

```bash
npm install @opentelemetry/exporter-trace-otlp-proto @opentelemetry/resources @opentelemetry/sdk-trace-base
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<gateway token>"   # never in the URL
export OTEL_SERVICE_NAME=invoice-app
```

What leaves the process: the spans, content included, over TLS to the gateway, which keeps only SHA-256 hashes of prompts, answers, tool arguments and results. The events are attributed to the gateway token. What is recorded, the trust model and the limits are in the guide.

## Contents

| Path | What |
| --- | --- |
| `typescript/examples/undenia.ts` | the file to copy |
| `typescript/examples/invoice-agent.ts` | the smallest recorded agent (one tool) |
| `typescript/app.ts` | the cases the tests use: tool call, streamed run, failed model call, failed tool call, structured answer, sub-agent |
| `typescript/test/` | `RecordedAgent` stays a VoltAgent agent: same answers, same hooks |
| `e2e/fake_provider.py` | an OpenAI-compatible provider on loopback (no network, no key) |
| `e2e/run.py` | end to end: model calls through the gateway's LLM proxy, spans to its receiver, export verified with `undenia-verify` and `undenia-verify-py` |
| `fixtures/capture.py` | captures the real OTLP requests into `tests/fixtures/` (placeholder content only) |
| `tests/` | mapping checks on the fixtures and a live run, gateway replay, failure isolation, no-leak property test |

## Development

```bash
cd integrations/voltagent
uv sync --locked && (cd typescript && pnpm install --frozen-lockfile)
(cd typescript && pnpm typecheck && pnpm lint && pnpm test)
uv run --no-sync pytest                      # gateway tests skip without the binaries
cargo build -p undenia-gateway -p undenia-verify   # from the repository root
UNDENIA_BIN_DIR=../../target/debug uv run --no-sync pytest -m gateway
uv run --no-sync python e2e/run.py --bin-dir ../../target/debug
uv run --no-sync python fixtures/capture.py 2.11.1 2.0.0   # refresh
```

Lint: `uvx ruff@0.17.6 check . && uvx ruff@0.17.6 format --check . && uv run mypy`.

VoltAgent pulls in every model provider it knows. The `overrides` of `typescript/package.json` keep out of the tests what they do not use and should not install: old releases with a known vulnerability (`zod`, `uuid`, `@opentelemetry/core`), and packages whose license is not permissive (SAP's provider, `json-schema`, `json-schema-typed`, replaced by type definitions). They have no effect on your own installation.

## License

Apache-2.0.
