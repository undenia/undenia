---
title: Pydantic AI
description: Record every model call and tool call of your Pydantic AI agents from the framework's own OpenTelemetry spans.
---

[Pydantic AI](https://github.com/pydantic/pydantic-ai) already describes every model call and every tool call with OpenTelemetry spans that follow the GenAI conventions. Send those spans to `undenia-gateway`'s [OpenTelemetry receiver](/en/guides/otel/): each model call becomes an `llm.request` and an `llm.response` event, each tool call an `mcp.call` and an `mcp.result` event, chained and signed by the gateway. Prompts, answers, tool arguments and results are reduced to SHA-256 hashes when they reach the gateway.

Nothing to install on the Undenia side beyond the gateway. The optional `undenia-pydantic-ai` package sets the exporter up in one call and names the agent on every span, which Pydantic AI 1.0 to 1.73 does not do.

Tested with Pydantic AI 1.0.0, 1.107.12 and 2.83.0 (supported: 1.0 and later, below 3) and OpenTelemetry Python 1.35 and later.

## Option 1: OpenTelemetry only

Issue a gateway token for the application (`undenia-gateway token --agent <id>`), then:

```bash
pip install "pydantic-ai-slim[openai]" opentelemetry-sdk opentelemetry-exporter-otlp-proto-http
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<gateway token>"
export OTEL_EXPORTER_OTLP_TRACES_COMPRESSION=gzip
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

agent = Agent("openai:gpt-5", name="invoice_agent")
```

Give each agent a `name`: it becomes `declared_agent_id`. Use OpenTelemetry 1.35 or later: older OTLP exporters retry for up to 64 seconds whatever the timeout, which can hold your application at exit when the gateway is down.

## Option 2: the helper package

```bash
pip install undenia-pydantic-ai
export UNDENIA_ENDPOINT=https://gateway.example.com
export UNDENIA_TOKEN=<gateway token>
```

```python
import undenia_pydantic_ai

undenia_pydantic_ai.instrument(service_name="invoice-app", service_version="1.4.0")
```

`instrument()` creates a tracer provider of its own (always-on sampling, not set as the global provider), exports to `<UNDENIA_ENDPOINT>/v1/otlp/traces` with the token in the `Authorization` header, in gzip-compressed batches from a background thread, with a bounded queue and a bounded timeout, and calls `Agent.instrument_all()` with content capture on. It also copies the agent name of each run onto every span started inside it, so the calls keep their agent even when they are exported before the run span. `UNDENIA_CA_FILE`, `UNDENIA_CLIENT_CERT` and `UNDENIA_CLIENT_KEY` are read as in the Python SDK. It refuses a token in the URL and plain `http` to anything but a loopback address (pass `allow_insecure_http=True` on a private network). `instrument().stats()` returns the number of spans exported and lost.

To keep your own OpenTelemetry setup, add the span processor only, before your exporter:

```python
from undenia_pydantic_ai import AgentNameProcessor

provider.add_span_processor(AgentNameProcessor())
```

## With Logfire

[Logfire](https://logfire.pydantic.dev) configures OpenTelemetry for Pydantic AI. With the exporter variables of option 1 set, it also exports to the gateway:

```python
import logfire
from undenia_pydantic_ai import AgentNameProcessor

logfire.configure(
    send_to_logfire=False,  # or True to send to Logfire as well
    service_name="invoice-app",
    scrubbing=False,
    additional_span_processors=[AgentNameProcessor()],  # optional, see above
)
logfire.instrument_pydantic_ai()
```

Logfire scrubs values that look sensitive (a tool result containing `password` becomes `[Scrubbed due to 'password']`) before export, so the gateway hashes the scrubbed text and the hash no longer proves the original content. Turn scrubbing off for spans sent to Undenia: the gateway keeps only the hash anyway. Logfire also sets `service.version` to the current Git commit by default; it becomes the `via` version.

## Content capture

Pydantic AI puts prompts, answers, tool arguments and results on its spans by default (`include_content=True`), unlike most OpenTelemetry instrumentations. Keep it on: the gateway hashes the content and drops the clear text at reception, so `body_sha256`, `args_sha256` and `result_sha256` let you prove later which exact content was exchanged. With `include_content=False`, events still record who called which model or tool, when, with how many tokens and with what outcome, and carry `body_missing` / `args_missing` / `result_missing`. If content must never reach the gateway, set `otlp.content: reject` on the gateway and `include_content=False` in Pydantic AI.

The content travels in clear to the gateway, over TLS: use `https` and give the gateway token only to this application. The hash covers Pydantic AI's serialization of the content (the JSON of `gen_ai.input.messages`, the tool's arguments as Pydantic AI wrote them), which changes between releases. To check a hash, keep the span (or rebuild the attribute exactly) and compute it as the [receiver documents](/en/guides/otel/#content-capture):

```python
from undenia.client import content_sha256

content_sha256({"attributes": {"gen_ai.tool.call.arguments": arguments_json}, "events": []})
```

Binary content (images, documents) is left out by the helper (`include_binary_content=False`) to keep the requests small.

## What is recorded

| Pydantic AI span | Undenia events | Notes |
| --- | --- | --- |
| `chat <model>` | `llm.request` + `llm.response` | `provider`, `model`, `tokens_in`, `tokens_out`, `response_id`, `finish_reasons`, `conversation_id` (from `gen_ai.conversation.id`); `body_sha256` of `gen_ai.input.messages`, `gen_ai.system_instructions` and `gen_ai.tool.definitions` (request) and of `gen_ai.output.messages` (response). Streamed calls are recorded the same way. |
| `execute_tool <tool>` (2.x, or `running tool` in 1.x) | `mcp.call` + `mcp.result` | `tool`, `call_id`, `server` = `<service.name>:local`; `args_sha256` of `gen_ai.tool.call.arguments` (or `tool_arguments`), `result_sha256` of `gen_ai.tool.call.result` (or `tool_response`) |
| `invoke_agent <agent>` / `agent run` | none | names the agent of its calls |
| failed model or tool call | `error` | the exception type (`RuntimeError`, `pydantic_ai.exceptions.ModelHTTPError`...), and `error_message_sha256` when the span has a status message. The message itself is not recorded. |

The final result, the run's whole message history (`pydantic_ai.all_messages`), the model request parameters, stack traces and every other attribute are dropped.

## Which agent is recorded

The events are attributed to the gateway token, never to anything in the spans. The agent named by Pydantic AI (`Agent(name=...)`, `gen_ai.agent.name`) is kept as `declared_agent_id`. Pydantic AI 1.74 and later puts the agent name on every span. Before that, only the run span carries it, and calls exported before their run span (runs longer than one export batch, 5 seconds by default) are named after `service.name`; Pydantic AI 1.0 names its run span `agent_name` only, which the receiver reads on spans of the `pydantic-ai` scope, for the calls exported with their run span. The helper's `AgentNameProcessor` fixes both cases whatever the export order.

## Strongest setup

Spans are what the application reports. To also record what really left for the provider, signed by the gateway, route the model calls through the gateway's LLM proxy too (`OPENAI_BASE_URL=https://gateway.example.com/openai/v1`, the gateway token as API key). Keep provider keys off the application host and block direct egress to providers, as described in the gateway's [Prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass) section: an application that skips the exporter, or calls a provider directly, is then still visible.

## Failure behaviour

Spans leave from a background thread. A gateway that is down, slow or refusing the token never breaks or blocks the agent: the batch processor drops spans when its queue is full and the exporter gives up after its timeout. The end-to-end test runs the agent with the gateway down and with a refused token, and checks that it completes without delay.

## Limits

- Spans arrive when they end; the application can leave spans out. Sampling gives incomplete evidence: keep the default always-on sampler.
- **`FallbackModel` in Pydantic AI 2.x**: each failed attempt is a `model request attempt` child span of the answering `chat` span. The receiver records it as a failed model call of its own (it was billed), and records the answering call too. Pydantic AI 1.x records only the answering call.
- A failed model call carries no input messages in Pydantic AI: its `llm.request` has `body_missing: true`.
- Pydantic AI's older data format (`InstrumentationSettings(version=1)`, 1.x only) puts the messages in an `events` attribute, and `event_mode="logs"` in log records: the receiver reads neither, so the messages are not covered by `body_sha256` (tool arguments and results still are). Keep the default format.
- The helper's `instrument()` creates its own tracer provider: spans of other instrumentations (HTTP clients, databases) do not go to the gateway unless you pass `tracer_provider=`.
