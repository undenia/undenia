# OpenLLMetry (Traceloop) → Undenia

[![Tested with Traceloop SDK 0.56.1 to latest](https://img.shields.io/badge/tested%20with%20Traceloop%20SDK-0.56.1%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#openllmetry) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-openllmetry.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-openllmetry.yml?query=event%3Aschedule)

Records the model calls and tool calls that [OpenLLMetry](https://github.com/traceloop/openllmetry) (the Traceloop SDK and its instrumentations) already traces, as tamper-evident evidence. OpenLLMetry exports its spans to the [OTLP receiver](../otel/README.md) of `undenia-gateway`, which turns each model call into `llm.request` + `llm.response` and each tool call into `mcp.call` + `mcp.result`, hashes the content at reception, chains and signs the events.

There is **no package to install**: a few lines of configuration. Guide: [docs.undenia.com, OpenLLMetry](https://docs.undenia.com/latest/en/guides/openllmetry/). Design: [0029](../../design/0029-openllmetry.md).

| | Supported | Tested |
| --- | --- | --- |
| Traceloop SDK (`traceloop-sdk`) | 0.56.1 and later, below 1 | 0.56.1, 0.64.2, latest |
| Instrumentations captured and replayed by the receiver's tests | OpenAI, Anthropic, LangChain / LangGraph, MCP (mcp 1.x) | 0.64.2 (OpenAI also 0.56.1 and 0.53.4) |

## Setup

```python
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from traceloop.sdk import Traceloop
from traceloop.sdk.decorators import agent, tool

Traceloop.init(
    app_name="invoice-service",
    # Endpoint, token header, timeout and compression from OTEL_EXPORTER_OTLP_TRACES_*.
    exporter=OTLPSpanExporter(),
)


@tool(name="lookup_invoice")
def lookup_invoice(customer: str) -> str: ...


@agent(name="invoice_agent")  # names the agent on every span below it
def answer(question: str) -> str: ...
```

```bash
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<gateway token>"   # never in the URL
export OTEL_EXPORTER_OTLP_TRACES_COMPRESSION=gzip
export OTEL_EXPORTER_OTLP_TRACES_TIMEOUT=5
export ANTHROPIC_OPEN_TELEMETRY=false   # anthropic 1.14+: or every call is recorded twice
```

Pass `exporter=` rather than `api_endpoint=`: Traceloop appends `/v1/traces` to `api_endpoint`, which is not the receiver's path, and the explicit exporter also keeps Traceloop's metrics and logs exporters off (the receiver takes traces). See [`examples/invoice_agent.py`](examples/invoice_agent.py).

What leaves the process: OpenLLMetry's spans, content included unless `TRACELOOP_TRACE_CONTENT=false`, over TLS to the gateway, which keeps only SHA-256 hashes of prompts, answers, tool arguments and results. The events are attributed to the gateway token; the agent named in the spans is kept as `declared_agent_id`. The trust model, what is recorded, the gaps (tool arguments and results of `@tool` spans are not hashed yet, MCP tool spans are not recognized) and the limits are in the guide.

## Contents

| Path | What |
| --- | --- |
| `examples/invoice_agent.py` | the smallest recorded app (OpenAI client, one `@tool`, `@agent`) |
| `e2e/app.py` | the four cases the tests use: tool call, streamed call, failed model call, failed tool call |
| `e2e/fake_provider.py` | an OpenAI-compatible provider on loopback (no network, no key) |
| `e2e/run.py` | end to end: model calls through the gateway's LLM proxy, spans to its receiver, export verified with `undenia-verify` and `undenia-verify-py` |
| `tests/` | mapping checks on the captured fixtures, gateway replay with recomputed hashes, live run, failure isolation, no-leak property test |
| [`gateway/tests/otlp/capture/`](../../gateway/tests/otlp/capture/README.md) | the capture harness: `apps/openllmetry_*_app.py` and `capture.py --group openllmetry` write `gateway/tests/fixtures/otlp/openllmetry-*`, replayed by `gateway/tests/otlp_openllmetry.rs` |

## Development

```bash
cd integrations/openllmetry
uv sync --locked
uv run --no-sync pytest                      # gateway tests skip without the binaries
cargo build -p undenia-gateway -p undenia-verify   # from the repository root
UNDENIA_BIN_DIR=../../target/debug uv run --no-sync pytest -m gateway --no-cov
uv run --no-sync python e2e/run.py --bin-dir ../../target/debug
cargo test -p undenia-gateway --test otlp_openllmetry              # Rust replay of the fixtures
(cd ../../gateway/tests/otlp/capture && uv run --locked python capture.py --group openllmetry)   # refresh
```

Lint: `uvx ruff@0.17.6 check . && uvx ruff@0.17.6 format --check . && uv run mypy`.

## License

Apache-2.0.
