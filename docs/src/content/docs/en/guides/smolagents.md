---
title: smolagents (Hugging Face)
description: Record every model call and tool call of smolagents agents by sending their OpenTelemetry spans to undenia-gateway.
---

The OpenInference instrumentation of [smolagents](https://huggingface.co/docs/smolagents) describes each model call and each tool call of an agent with OpenTelemetry spans. Send those spans to `undenia-gateway`'s [OpenTelemetry receiver](/en/guides/otel/): each model call becomes an `llm.request` and an `llm.response` event, each tool call an `mcp.call` and an `mcp.result` event, chained and signed by the gateway. Prompts, answers, tool arguments and results are reduced to SHA-256 hashes when they reach the gateway.

There is no Undenia package to install: a few lines of configuration are enough. Tested with smolagents 1.24.0 and 1.26.2.

## Setup

Issue a gateway token for the application (`undenia-gateway token --agent <id>`), then:

```bash
pip install "smolagents[openai]" openinference-instrumentation-smolagents \
  opentelemetry-sdk opentelemetry-exporter-otlp-proto-http
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<gateway token>"
export OTEL_EXPORTER_OTLP_TRACES_COMPRESSION=gzip
export OTEL_EXPORTER_OTLP_TRACES_TIMEOUT=5
export OTEL_SERVICE_NAME=invoice-agent   # names the application
```

```python
from openinference.instrumentation.smolagents import SmolagentsInstrumentor
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

provider = TracerProvider()
provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
SmolagentsInstrumentor().instrument(tracer_provider=provider)
```

Run this once, before you create your agents, and call `provider.shutdown()` before the process ends: it sends the spans still in the queue. A complete example is in [`examples/invoice_agent.py`](https://github.com/undenia/undenia/blob/main/integrations/smolagents/examples/invoice_agent.py).

## What is recorded

| smolagents span | Undenia events |
| --- | --- |
| model call, streamed or not | `llm.request` + `llm.response`: model, provider, token counts, hashes of the request and of the answer |
| tool call | `mcp.call` + `mcp.result` on the server `<service name>:local`: tool, hashes of the arguments and of the result |
| failed model or tool call | the same, with the exception type in `error`, never its message in clear |
| agent run and step | none: context |

## Which agent is recorded

The gateway attributes every event to its token. smolagents writes the name of an agent only in the title of its span, so the connector keeps the service name (`OTEL_SERVICE_NAME`) in `declared_agent_id`. Give each application its own service name and token.

## Content

The spans carry the prompts and answers in clear, over TLS, to the gateway, which hashes them and drops the text. Use `https`, and put the token in the header, never in the URL. If the content must not leave the process, set `OPENINFERENCE_HIDE_INPUTS=true` and `OPENINFERENCE_HIDE_OUTPUTS=true`: the calls are still recorded, but their hashes no longer cover the real content.

## Undenia outages

The spans leave from a background thread. A gateway that is slow, down or refusing the token does not slow or break the agent: spans are dropped when the queue is full.

## Limits

- The application reports its own calls and could leave some out. To record what really left for the provider, also send the model calls through the gateway (`api_base` = `https://gateway.example.com/openai/v1`) and [prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).
- A failed model call does not name its model: it is recorded with `model: unknown`.
- `final_answer`, the tool that ends a run, is recorded like the others.
- What a `CodeAgent` runs in its Python code is recorded only when it calls a tool.
- The model's tool call id is not on the tool span: `call_id` is the id of the span.
