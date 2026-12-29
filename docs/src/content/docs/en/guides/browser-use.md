---
title: browser-use
description: Record every model call of a browser-use agent, and every piece of code it runs in the browser, by sending its OpenTelemetry spans to undenia-gateway.
---

[browser-use](https://github.com/browser-use/browser-use) lets a model drive a web browser by writing Python. It runs on Pydantic AI, which describes each model call and each tool call with OpenTelemetry spans. Send those spans to `undenia-gateway`'s [OpenTelemetry receiver](/en/guides/otel/): each model call becomes an `llm.request` and an `llm.response` event, each piece of code run in the browser an `mcp.call` and an `mcp.result` event, chained and signed by the gateway. Tasks, code, page text and answers are reduced to SHA-256 hashes when they reach the gateway.

There is no Undenia package to install: a few lines of configuration are enough. Tested in a real browser with browser-use 1.0.0 and 1.0.12, and with the latest release every week. The 0.x releases are not covered.

## Setup

Issue a gateway token for the application (`undenia-gateway token --agent <id>`), then:

```bash
pip install browser-use opentelemetry-sdk opentelemetry-exporter-otlp-proto-http
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<gateway token>"
export OTEL_EXPORTER_OTLP_TRACES_COMPRESSION=gzip
export OTEL_EXPORTER_OTLP_TRACES_TIMEOUT=5
export OTEL_SERVICE_NAME=invoice-browser   # names the application
```

```python
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from pydantic_ai import Agent as PydanticAgent
from pydantic_ai.models.instrumented import InstrumentationSettings

provider = TracerProvider()
provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
PydanticAgent.instrument_all(
    InstrumentationSettings(tracer_provider=provider, include_binary_content=False)
)
```

Run this once, before your first agent, and call `provider.shutdown()` before the process ends: it sends the spans still in the queue. `include_binary_content=False` keeps screenshots out of the spans. A complete example is in [`examples/check_invoice.py`](https://github.com/undenia/undenia/blob/main/integrations/browser-use/examples/check_invoice.py).

## What is recorded

| browser-use does | Undenia events |
| --- | --- |
| a model call | `llm.request` + `llm.response`: model, provider, token counts, hashes of the request and of the answer |
| a piece of code run in the browser | `mcp.call` + `mcp.result`, tool `python`: hashes of the code and of its output |
| a tool of your application, or `finish` | the same, with the name of the tool |
| the judge that reads each run | its model calls, like the others |
| a failed model call | the same, with the exception type in `error`, never its message in clear |

The gateway attributes every event to its token. `declared_agent_id` is `agent` for the browser agent and `judge` for the judge, or the name of the application when browser-use does not say. Give each application its own service name and token.

## Undenia outages

The spans leave from a background thread. A gateway that is slow, down or refusing the token does not slow or break the agent, but the spans are lost.

## Limits

- The application reports its own calls and could leave some out. To record what really left for the provider, also send the model calls through the gateway (`ChatOpenAI(..., base_url="https://gateway.example.com/openai/v1")`) and [prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).
- Clicks and page loads are not recorded one by one: the evidence is the hash of the code that made them.
- A tool that fails is not marked as failed: browser-use hands the error to the model as an ordinary result.
- browser-use sends usage statistics to its authors. Set `ANONYMIZED_TELEMETRY=false` to turn them off.
