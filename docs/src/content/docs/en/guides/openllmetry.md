---
title: OpenLLMetry (Traceloop)
description: Record the model calls and tool calls that OpenLLMetry already traces (OpenAI, Anthropic, LangChain, MCP and more) by sending its spans to undenia-gateway.
---

[OpenLLMetry](https://github.com/traceloop/openllmetry) (the Traceloop SDK and its instrumentations) already describes the model calls of dozens of libraries with OpenTelemetry spans. Send those spans to `undenia-gateway`'s [OpenTelemetry receiver](/en/guides/otel/): each model call becomes an `llm.request` and an `llm.response` event, each tool call an `mcp.call` and an `mcp.result` event, chained and signed by the gateway. Prompts, answers, tool arguments and results are reduced to SHA-256 hashes when they reach the gateway.

Nothing to install on the Undenia side beyond the gateway: no package, a few lines of configuration.

Tested with the Traceloop SDK 0.56.1 and 0.64.2 (supported: 0.56.1 and later, below 1) and OpenTelemetry Python 1.45 and 1.46. The OpenAI, Anthropic, LangChain / LangGraph and MCP instrumentations are captured from real runs and replayed by the receiver's tests.

## Setup

Issue a gateway token for the application (`undenia-gateway token --agent <id>`), then:

```bash
pip install traceloop-sdk
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<gateway token>"
export OTEL_EXPORTER_OTLP_TRACES_COMPRESSION=gzip
export OTEL_EXPORTER_OTLP_TRACES_TIMEOUT=5   # seconds
```

```python
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from traceloop.sdk import Traceloop
from traceloop.sdk.decorators import agent, tool

Traceloop.init(
    app_name="invoice-service",       # becomes service.name
    exporter=OTLPSpanExporter(),      # endpoint and token from the variables above
)

@tool(name="lookup_invoice")
def lookup_invoice(customer: str) -> str:
    ...

@agent(name="invoice_agent")
def answer(question: str) -> str:
    ...  # OpenAI, Anthropic, LangChain... calls, traced by OpenLLMetry
```

Pass `exporter=` rather than `api_endpoint=`. Traceloop appends `/v1/traces` to `api_endpoint`, which is not the receiver's path (`/v1/otlp/traces`), and with an explicit exporter Traceloop keeps its metrics and logs exporters off: the receiver takes traces only. `Traceloop.init()` exports from a batch processor in the background (keep the default `disable_batch=False`) and sends what is still queued when the process exits.

A complete example is in [`integrations/openllmetry/examples/invoice_agent.py`](https://github.com/undenia/undenia/blob/main/integrations/openllmetry/examples/invoice_agent.py).

### Anthropic

The Anthropic Python library 1.14 and later traces its own calls when OpenTelemetry is set up, without content, next to OpenLLMetry's spans: every call would be recorded twice. Turn the library's spans off:

```bash
export ANTHROPIC_OPEN_TELEMETRY=false
```

or `anthropic.Anthropic(open_telemetry=False)`.

## Name the agent

`@agent(name="invoice_agent")` copies `gen_ai.agent.name` onto every span created inside the decorated function, model and tool calls included. The receiver keeps it as `declared_agent_id` and `declared_agent_name`. Without it, the calls are named after `service.name` (`app_name`).

LangGraph agents are named by OpenLLMetry's LangChain instrumentation (the graph's `name`), but the `gen_ai.agent.id` it writes is the id of the run, a new value every time: `declared_agent_name` is stable, `declared_agent_id` is not. The events are attributed to the gateway token in any case.

## Content capture

OpenLLMetry puts prompts, answers, tool arguments and results on its spans by default. The gateway hashes the content and drops the clear text at reception, so `body_sha256`, `args_sha256` and `result_sha256` let you prove later which exact content was exchanged.

If content must not leave the process even inside TLS, set `TRACELOOP_TRACE_CONTENT=false` (or `Traceloop.init(trace_content=False)`): the calls are still recorded, with `body_missing` / `args_missing` instead of hashes. Use the gateway's LLM proxy (below) to record what really left for the provider.

Keep the default `use_attributes=True`. With `use_attributes=False`, OpenLLMetry sends the content as OpenTelemetry log events through an event logger that `Traceloop.init()` does not configure, so nothing would be hashed.

The content travels in clear to the gateway, over TLS: use `https`, put the token in the header (never in the URL), and give the gateway token only to this application. The hash covers OpenLLMetry's serialization of the content (`gen_ai.input.messages`, `gen_ai.output.messages`...), which can change between releases. To check a hash, keep the span and compute it as the [receiver documents](/en/guides/otel/#content-capture).

## What is recorded

| OpenLLMetry span | Undenia events | Notes |
| --- | --- | --- |
| model call (`openai.chat`, `anthropic.chat`, `ChatOpenAI.chat`...) | `llm.request` + `llm.response` | `provider`, `model`, `response_id`, `tokens_in`, `tokens_out`, `finish_reasons`; `body_sha256` of the request messages, system prompt and tool definitions (request) and of the answer (response). Streamed calls are recorded the same way. Releases before 0.55 (flattened `gen_ai.prompt.N.*` attributes) are read too. |
| `@tool` span (`<name>.tool`) | `mcp.call` + `mcp.result` | `tool`, `call_id` (the span id), `server` = `<service.name>:local`; see the limits for the hashes |
| LangChain / LangGraph tool (`execute_tool <tool>`) | `mcp.call` + `mcp.result` | as above, with `args_sha256` and `result_sha256` |
| `@agent`, `@workflow`, `@task`, LangGraph nodes | none | context; they name the agent of the calls below them |
| failed model or tool call | `error` | the exception type (`BadRequestError`, `RuntimeError`...) and `error_message_sha256`. The message itself is not recorded. |

Every other attribute (request URLs, LangGraph metadata, association properties) is dropped.

## Strongest setup

Spans are what the application reports. To also record what really left for the provider, signed by the gateway, route the model calls through the gateway's LLM proxy too (`base_url` = `https://gateway.example.com/openai/v1`, the gateway token as API key). Keep provider keys off the application host and block direct egress to providers, as described in the gateway's [Prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass) section: an application that skips the exporter, or calls a provider directly, is then still visible.

## Failure behaviour

Spans leave from Traceloop's batch processor in a background thread. A gateway that is down, slow or refusing the token never breaks or blocks the application: the processor drops spans when its queue is full and the exporter gives up after its timeout. The tests time the application against a slow, failing, refusing and unreachable gateway, and with a full queue, and check that it is not slowed.

## Limits

- **Tool arguments and results of `@tool` spans are not hashed yet.** OpenLLMetry keeps them in `traceloop.entity.input` / `traceloop.entity.output`, which the receiver does not read today: the tool call is recorded (name, outcome, timing, agent) with `args_missing` and `result_missing`. LangChain tool calls are hashed.
- **MCP tool calls are not recorded from OpenLLMetry's spans.** Its MCP instrumentation does not name the tool in a form the receiver recognizes, and on `mcp` 2.x it does not start. The model calls around them are recorded. Route MCP servers through the gateway's MCP proxy to record their calls.
- No tool span carries the model's tool call id: `call_id` is the span id.
- Traceloop SDK releases before 0.56.1 do not name the tool on `@tool` spans (those calls are not recorded), and releases before 0.64.1 need `opentelemetry-sdk` below 1.46.
- OpenLLMetry's Anthropic instrumentation counts one output token too many on streamed calls.
- Spans arrive when they end; the application can leave spans out. Sampling gives incomplete evidence: keep the default always-on sampler.
- A failed model call has no answer: `body_missing: true` on its `llm.response`.
- Tested in Python. OpenLLMetry for JavaScript (`@traceloop/node-server-sdk`) emits the same conventions but is not covered by these tests yet.
