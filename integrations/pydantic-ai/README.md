# Undenia for Pydantic AI

[![Tested with Pydantic AI 1.0.0 to latest](https://img.shields.io/badge/tested%20with%20Pydantic%20AI-1.0.0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#pydantic-ai) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-pydantic-ai.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-pydantic-ai.yml?query=event%3Aschedule)

[Pydantic AI](https://github.com/pydantic/pydantic-ai) already describes every
model call and tool call with OpenTelemetry GenAI spans. Send them to
`undenia-gateway`'s OTLP receiver (`POST /v1/otlp/traces`) and each model call
becomes `llm.request` + `llm.response`, each tool call `mcp.call` +
`mcp.result`: declared events, chained and signed by the gateway, attributed
to the gateway token, with prompts, answers, tool arguments and results
reduced to SHA-256 at reception.

No package is required. This folder holds:

- `undenia-pydantic-ai`, an optional helper (`src/`): one call to set the
  exporter up, and `AgentNameProcessor`, which names the agent on every span
  (Pydantic AI 1.0 to 1.73 only names it on the run span);
- the example apps, the end-to-end check through a real gateway, the fixtures
  captured from Pydantic AI 1.0.0, 1.107.12 and 2.83.0, and the tests.

User guide (setup, Logfire, what is recorded, limits):
[`docs/.../guides/pydantic-ai.md`](../../docs/src/content/docs/en/guides/pydantic-ai.md),
also in [French](../../docs/src/content/docs/fr/guides/pydantic-ai.md) and
[Spanish](../../docs/src/content/docs/es/guides/pydantic-ai.md). Design:
[`design/0018-pydantic-ai.md`](../../design/0018-pydantic-ai.md).

## Quick start

Without the helper (standard OpenTelemetry only):

```bash
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<gateway token>"
export OTEL_SERVICE_NAME=invoice-app
```

```python
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from pydantic_ai import Agent

provider = TracerProvider()
provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(timeout=5)))
trace.set_tracer_provider(provider)
Agent.instrument_all()
```

With the helper:

```bash
pip install undenia-pydantic-ai
export UNDENIA_ENDPOINT=https://gateway.example.com UNDENIA_TOKEN=<gateway token>
```

```python
import undenia_pydantic_ai

undenia_pydantic_ai.instrument(service_name="invoice-app")
```

Keep Pydantic AI's content capture on (the default): the gateway needs the
content to hash it, and drops the clear text at reception.

## What is in this folder

| Path | Purpose |
| --- | --- |
| `src/undenia_pydantic_ai/` | `instrument()`, `AgentNameProcessor`, `CountingExporter` |
| `examples/plain_otel.py`, `examples/with_helper.py` | Minimal apps: one agent, one tool, OTLP exporter to the gateway with the token header (run by the end-to-end check) |
| `e2e/app.py` | Every case the receiver must map: tool call, streamed call, failed model call, failed tool call, fallback model |
| `e2e/fake_provider.py` | Fake OpenAI-compatible provider on loopback |
| `e2e/harness.py` | A real `undenia-gateway` on loopback: tokens, export, both verifiers |
| `e2e/run.py` | End-to-end check: model calls through the gateway's LLM proxy, spans to its OTLP receiver, with and without the helper; the gateway down or refusing the token; export verified with `undenia-verify` and `undenia-verify-py`; hashes, agent names and leaks checked |
| `fixtures/capture.py` | Captures the OTLP requests of `e2e/app.py` into `tests/fixtures/<version>/` |
| `tests/` | Unit tests of the helper, mapping checks on the fixtures, integration tests with a real Pydantic AI and the fake provider, failure isolation, and (with the gateway binaries) fixture replay, live runs and a property test that no content reaches the chain |

## Run

```bash
cargo build -p undenia-gateway -p undenia-verify      # from the repository root
cd integrations/pydantic-ai
uv sync --locked
uv run --no-sync pytest                                # gateway tests need the binaries
uv run --no-sync python e2e/run.py --bin-dir ../../target/debug
```

Lint and types: `uvx ruff@0.17.6 check . && uvx ruff@0.17.6 format --check . && uv run --no-sync mypy`.

## Refresh the fixtures

```bash
uv run --no-sync python fixtures/capture.py --out tests/fixtures/2.83.0
uv run --no-sync --with 'pydantic-ai-slim[openai]==1.107.12' \
  python fixtures/capture.py --out tests/fixtures/1.107.12
uv run --no-sync --with 'pydantic-ai-slim[openai]==1.0.0' \
  --with opentelemetry-sdk==1.37.0 --with opentelemetry-api==1.37.0 \
  --with opentelemetry-exporter-otlp-proto-http==1.37.0 \
  python fixtures/capture.py --out tests/fixtures/1.0.0
```

Each request holds one span (`SimpleSpanProcessor`). Prompts, answers,
arguments and results are placeholder marks, stack traces are replaced; no
real provider and no real key are used.

## License

Apache-2.0.
