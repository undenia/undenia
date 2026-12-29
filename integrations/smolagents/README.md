# smolagents (Hugging Face) → Undenia

[![Tested with smolagents 1.24.0 to latest](https://img.shields.io/badge/tested%20with%20smolagents-1.24.0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#smolagents) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-smolagents.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-smolagents.yml?query=event%3Aschedule)

Records every model call and tool call of [smolagents](https://huggingface.co/docs/smolagents) agents as tamper-evident evidence, from the spans of their OpenInference instrumentation. The spans go to the [OTLP receiver](../otel/README.md) of `undenia-gateway`, which turns each model call into `llm.request` + `llm.response` and each tool call into `mcp.call` + `mcp.result`, hashes the content at reception, chains and signs the events.

There is **no package to install**: a few lines of configuration. Guide: [docs.undenia.com, smolagents](https://docs.undenia.com/latest/en/guides/smolagents/). Design: [0033](../../design/0033-smolagents.md).

| | Supported | Tested |
| --- | --- | --- |
| smolagents (`smolagents`) | 1.24 and later, below 2 | 1.24.0, 1.26.2, latest |
| Instrumentation (`openinference-instrumentation-smolagents`) | 0.1.33 and later | 0.1.33, 0.1.57, latest |

## Setup

```python
from openinference.instrumentation.smolagents import SmolagentsInstrumentor
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

provider = TracerProvider()
provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
SmolagentsInstrumentor().instrument(tracer_provider=provider)
```

```bash
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<gateway token>"   # never in the URL
export OTEL_SERVICE_NAME=invoice-agent
```

What leaves the process: the spans, content included, over TLS to the gateway, which keeps only SHA-256 hashes of prompts, answers, tool arguments and results. The events are attributed to the gateway token. What is recorded, the trust model and the limits are in the guide.

## Contents

| Path | What |
| --- | --- |
| `examples/invoice_agent.py` | the smallest recorded agent (one tool) |
| `e2e/app.py` | the four cases the tests use: tool call, streamed call, failed model call, failed tool call |
| `e2e/fake_provider.py` | an OpenAI-compatible provider on loopback (no network, no key) |
| `e2e/run.py` | end to end: model calls through the gateway's LLM proxy, spans to its receiver, export verified with `undenia-verify` and `undenia-verify-py` |
| `fixtures/capture.py` | captures the real OTLP requests into `tests/fixtures/` (placeholder content only) |
| `tests/` | mapping checks on the fixtures, gateway replay, live run, failure isolation, no-leak property test |

## Development

```bash
cd integrations/smolagents
uv sync --locked && uv pip install smolagents==1.26.2   # kept out of uv.lock, see pyproject.toml
uv run --no-sync pytest                      # gateway tests skip without the binaries
cargo build -p undenia-gateway -p undenia-verify   # from the repository root
UNDENIA_BIN_DIR=../../target/debug uv run --no-sync pytest -m gateway --no-cov
uv run --no-sync python e2e/run.py --bin-dir ../../target/debug
uv run --no-sync python fixtures/capture.py 1.26.2:0.1.57 1.24.0:0.1.33   # refresh
```

Lint: `uvx ruff@0.17.6 check . && uvx ruff@0.17.6 format --check . && uv run mypy`.

## License

Apache-2.0.
