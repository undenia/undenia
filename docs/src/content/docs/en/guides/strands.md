---
title: Strands Agents
description: Record every model call and tool call of your Strands Agents (AWS) agents, in Python or TypeScript, from the framework's own OpenTelemetry spans.
---

[Strands Agents](https://strandsagents.com) (AWS) already describes every model call and every tool call with OpenTelemetry spans that follow the GenAI conventions, in Python and in TypeScript. Send those spans to `undenia-gateway`'s [OpenTelemetry receiver](/en/guides/otel/): each model call becomes an `llm.request` and an `llm.response` event, each tool call an `mcp.call` and an `mcp.result` event, chained and signed by the gateway. Prompts, answers, tool arguments and results are reduced to SHA-256 hashes when they reach the gateway.

Nothing to install on the Undenia side beyond the gateway: no package, a few lines of configuration.

Tested with Strands Agents for Python 1.36.0 and 1.70.0 (supported: 1.36 and later, below 2) and for TypeScript 1.20.0 and 1.29.0 (supported: 1.20 and later, below 2), OpenTelemetry Python 1.46 and OpenTelemetry JS 2.x.

## Python

Issue a gateway token for the application (`undenia-gateway token --agent <id>`), then:

```bash
pip install "strands-agents[openai,otel]"
export OTEL_SERVICE_NAME=invoice-app
```

```python
import os

from opentelemetry.exporter.otlp.proto.http import Compression
from strands import Agent
from strands.telemetry import StrandsTelemetry

telemetry = StrandsTelemetry().setup_otlp_exporter(
    endpoint="https://gateway.example.com/v1/otlp/traces",
    headers={"Authorization": f"Bearer {os.environ['UNDENIA_TOKEN']}"},
    compression=Compression.Gzip,
    timeout=5,
)

agent = Agent(
    model=...,
    name="invoice_agent",
    tools=[...],
    trace_attributes={
        "gen_ai.agent.id": "invoice-agent-1",
        "gen_ai.agent.name": "invoice_agent",
    },
)
```

Call `telemetry.tracer_provider.shutdown()` before the process exits to send the spans still queued. Instead of the arguments, you can call `setup_otlp_exporter()` with no argument and set the standard variables:

```bash
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<gateway token>"
export OTEL_EXPORTER_OTLP_TRACES_COMPRESSION=gzip
export OTEL_EXPORTER_OTLP_TRACES_TIMEOUT=5   # seconds in OpenTelemetry Python
```

A complete example is in [`integrations/strands/examples/invoice_agent.py`](https://github.com/undenia/undenia/blob/main/integrations/strands/examples/invoice_agent.py).

## TypeScript

```bash
npm install @strands-agents/sdk openai zod @opentelemetry/api @opentelemetry/resources \
  @opentelemetry/sdk-trace-base @opentelemetry/sdk-trace-node @opentelemetry/sdk-metrics \
  @opentelemetry/exporter-trace-otlp-http @opentelemetry/exporter-metrics-otlp-http
export OTEL_SERVICE_NAME=invoice-app
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<gateway token>"
export OTEL_EXPORTER_OTLP_TRACES_TIMEOUT=5000   # milliseconds in OpenTelemetry JS
```

```typescript
import { Agent } from '@strands-agents/sdk'
import { setupTracer } from '@strands-agents/sdk/telemetry'

const provider = setupTracer({ exporters: { otlp: true } })

const agent = new Agent({
  model: ...,
  name: 'invoice_agent',
  id: 'invoice-agent-1',
  tools: [...],
  traceAttributes: { 'gen_ai.agent.id': 'invoice-agent-1', 'gen_ai.agent.name': 'invoice_agent' },
})

// before exiting: send the spans still queued, without failing when the gateway is down
await provider.shutdown().catch(() => undefined)
```

The TypeScript exporter sends OTLP/JSON, which the receiver accepts. `provider.shutdown()` rejects when the last export fails: catch it, or your application exits with an error when the gateway is down. A complete example is in [`integrations/strands/typescript/examples/invoice-agent.ts`](https://github.com/undenia/undenia/blob/main/integrations/strands/typescript/examples/invoice-agent.ts).

## Name the agent on every span

Strands names the agent only on the run span (`invoke_agent`), which ends last. Calls exported before it (any run longer than one export batch, 5 seconds by default) would carry no agent, and the receiver would name them after `service.name`. `trace_attributes` (Python) and `traceAttributes` (TypeScript) are copied by Strands to every span of the agent, model and tool calls included: put `gen_ai.agent.id` and `gen_ai.agent.name` there, as above. They become `declared_agent_id` and `declared_agent_name`.

Strands names itself (Python: `strands-agents`) or your service (TypeScript) as the provider of every model call. To record the real model provider in the declared events, add it to the same attributes: `"gen_ai.provider.name": "openai"`.

## Content capture

Strands always puts prompts, answers, tool arguments and results on its spans; there is no switch to turn it off. The gateway hashes the content and drops the clear text at reception, so `body_sha256`, `args_sha256` and `result_sha256` let you prove later which exact content was exchanged. If content must never reach the gateway, set `otlp.content: reject` on the gateway: spans with content are then refused, so nothing from Strands is recorded by the receiver (use the gateway's LLM proxy for the model calls).

Do not turn on Strands' redaction (`gen_ai_unredacted_attributes=...` in `OTEL_SEMCONV_STABILITY_OPT_IN`, Python 1.47+) for spans sent to Undenia: it replaces the content with `[REDACTED]` before export, and the gateway would hash the placeholder.

The content travels in clear to the gateway, over TLS: use `https` and give the gateway token only to this application. The hash covers Strands' serialization of the content (its span events or attributes), which can change between releases. To check a hash, keep the span and compute it as the [receiver documents](/en/guides/otel/#content-capture), for example for a tool result in the default conventions:

```python
from undenia.client import content_sha256

content_sha256({"attributes": {}, "events": [
    {"name": "gen_ai.choice", "attributes": {"message": message_json, "id": tool_call_id}},
]})
```

### Which conventions

Both modes work. Strands' default conventions are the simplest choice. With `OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_latest_experimental`, Strands for Python before 1.51 reports a tool's arguments and result only as messages (`gen_ai.input.messages` / `gen_ai.output.messages` in the `gen_ai.client.inference.operation.details` events of the tool span): the receiver hashes them as the call's `args_sha256` and `result_sha256` (with the event, as in the formula above). Python 1.51 and later and TypeScript put them in `gen_ai.tool.call.arguments` / `gen_ai.tool.call.result`, which are hashed instead.

## What is recorded

| Strands span | Undenia events | Notes |
| --- | --- | --- |
| `chat` | `llm.request` + `llm.response` | `provider`, `model` (the requested model), `tokens_in`, `tokens_out`, `finish_reasons`; `body_sha256` of the request messages and system prompt (request) and of the answer (response). Streamed calls are recorded the same way. |
| `execute_tool <tool>` | `mcp.call` + `mcp.result` | `tool`, `call_id` (the model's tool call id), `server` = `<service.name>:local`; `args_sha256` of the tool input, `result_sha256` of its output |
| `invoke_agent <agent>`, loop cycles | none | context; the run span names the agent of calls exported with it |
| failed model or tool call | `error` | the exception type (`BadRequestError`, `RuntimeError`, `ModelError`, `Error`...), and `error_message_sha256` when the span has a status message. The message itself is not recorded. |

The run's final answer and totals, tool descriptions and schemas, stack traces and every other attribute are dropped.

## Strongest setup

Spans are what the application reports. To also record what really left for the provider, signed by the gateway, route the model calls through the gateway's LLM proxy too (`base_url` / `baseURL` = `https://gateway.example.com/openai/v1`, the gateway token as API key). Keep provider keys off the application host and block direct egress to providers, as described in the gateway's [Prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass) section: an application that skips the exporter, or calls a provider directly, is then still visible.

## Failure behaviour

Spans leave from a batch processor in the background. A gateway that is down, slow or refusing the token never breaks or blocks the agent: the processor drops spans when its queue is full and the exporter gives up after its timeout. The tests time both languages against a slow, failing, refusing and unreachable gateway and check that the agent is not slowed.

Strands for Python before 1.36 flushes the exporter in the agent's thread after every span: with those releases a slow gateway slows the agent. Upgrade to 1.36 or later.

## Limits

- Spans arrive when they end; the application can leave spans out. Sampling gives incomplete evidence: keep the default always-on sampler.
- No response id and no response model: `response_id` is absent and `model` is the model requested.
- A failed tool call in the latest conventions carries no result (Strands records the failure in the span status): its `mcp.result` has `error` and `result_missing: true`. A failed model call has no answer: `body_missing: true` on its `llm.response`.
- Without `trace_attributes`, calls exported before their run span are named after `service.name` (see above).
