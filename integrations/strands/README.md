# Strands Agents (AWS) → Undenia

[![Tested with Strands Agents (Python) 1.36.0 to latest](https://img.shields.io/badge/tested%20with%20Strands%20Agents%20%28Python%29-1.36.0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#strands-agents) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-strands.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-strands.yml?query=event%3Aschedule)

Records every model call and tool call of [Strands Agents](https://strandsagents.com) agents, in Python and TypeScript, as tamper-evident evidence, from the framework's own OpenTelemetry spans. Strands exports its spans to the [OTLP receiver](../otel/README.md) of `undenia-gateway`, which turns each model call into `llm.request` + `llm.response` and each tool call into `mcp.call` + `mcp.result`, hashes the content at reception, chains and signs the events.

There is **no package to install**: a few lines of configuration. Guide: [docs.undenia.com, Strands Agents](https://docs.undenia.com/latest/en/guides/strands/). Design: [0022](../../design/0022-strands-agents.md).

| | Supported | Tested |
| --- | --- | --- |
| Strands Agents for Python (`strands-agents`) | 1.36 and later, below 2 | 1.36.0, 1.70.0, latest |
| Strands Agents for TypeScript (`@strands-agents/sdk`) | 1.20 and later, below 2 | 1.20.0, 1.29.0, latest |

## Setup (Python)

```python
from opentelemetry.exporter.otlp.proto.http import Compression
from strands import Agent
from strands.telemetry import StrandsTelemetry

telemetry = StrandsTelemetry().setup_otlp_exporter(
    endpoint="https://gateway.example.com/v1/otlp/traces",
    headers={"Authorization": f"Bearer {token}"},  # a gateway token, never in the URL
    compression=Compression.Gzip,
    timeout=5,
)
agent = Agent(
    model=...,
    name="invoice_agent",
    tools=[...],
    # Copied by Strands to every span of the agent: names it on each call.
    trace_attributes={"gen_ai.agent.id": "invoice-agent-1", "gen_ai.agent.name": "invoice_agent"},
)
```

Set `OTEL_SERVICE_NAME` to your application's name, and call `telemetry.tracer_provider.shutdown()` before exiting. TypeScript: `setupTracer({ exporters: { otlp: true } })` with the standard `OTEL_EXPORTER_OTLP_TRACES_*` variables and `traceAttributes`; see [`typescript/examples/invoice-agent.ts`](typescript/examples/invoice-agent.ts).

What leaves the process: Strands' spans, content included (Strands always captures it), over TLS to the gateway, which keeps only SHA-256 hashes of prompts, answers, tool arguments and results. The events are attributed to the gateway token; the agent named in the spans is kept as `declared_agent_id`. The trust model, the content settings, what is recorded and the limits are in the guide.

## Contents

| Path | What |
| --- | --- |
| `examples/invoice_agent.py` | the smallest recorded Python app (one agent, one tool) |
| `typescript/examples/invoice-agent.ts` | the same in TypeScript (`node invoice-agent.ts`, Node.js 22.18+) |
| `e2e/app.py`, `typescript/app.ts` | the four cases the tests use: tool call, streamed call, failed model call, failed tool call |
| `e2e/fake_provider.py` | an OpenAI-compatible provider on loopback (no network, no key) |
| `e2e/run.py` | end to end: model calls through the gateway's LLM proxy, spans to its receiver, export verified with `undenia-verify` and `undenia-verify-py` |
| `fixtures/capture.py` | captures Strands' real OTLP requests into `tests/fixtures/` (scrubbed: placeholder content only) |
| `tests/` | mapping checks on the fixtures, gateway replay, live runs, failure isolation, no-leak property test |

## Development

```bash
cd integrations/strands
uv sync --locked
(cd typescript && npm ci)
uv run --no-sync pytest                      # gateway tests skip without the binaries
cargo build -p undenia-gateway -p undenia-verify   # from the repository root
UNDENIA_BIN_DIR=../../target/debug uv run --no-sync pytest -m gateway --no-cov
uv run --no-sync python e2e/run.py --bin-dir ../../target/debug --require-ts
uv run --no-sync python fixtures/capture.py py:1.70.0 py:1.36.0 ts:1.29.0 ts:1.20.0   # refresh fixtures
```

Lint: `uvx ruff@0.17.6 check . && uvx ruff@0.17.6 format --check . && uv run mypy`, and `npm run typecheck && npm run lint` in `typescript/`.

## License

Apache-2.0.
