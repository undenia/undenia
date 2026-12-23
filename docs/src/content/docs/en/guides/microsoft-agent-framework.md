---
title: Microsoft Agent Framework
description: Record every model call and tool call of your Microsoft Agent Framework agents, in Python and .NET, from the framework's own OpenTelemetry spans.
---

[Microsoft Agent Framework](https://github.com/microsoft/agent-framework) already describes every model call and every tool call with OpenTelemetry spans that follow the GenAI conventions, in Python and in .NET. Send those spans to `undenia-gateway`'s [OpenTelemetry receiver](/en/guides/otel/): each model call becomes an `llm.request` and an `llm.response` event, each tool call an `mcp.call` and an `mcp.result` event, chained and signed by the gateway. Prompts, answers, tool arguments and results are reduced to SHA-256 hashes when they reach the gateway.

Nothing to install on the Undenia side beyond the gateway. The optional `undenia-agent-framework` Python package sets everything up in one call and names the agent on every model and tool span, which Agent Framework only does on the agent span.

Tested with Agent Framework for Python 1.0.0 and 1.29.0 (supported: 1.0 and later, below 2), OpenTelemetry Python 1.39 and later, and Agent Framework for .NET (`Microsoft.Agents.AI`) 1.29.0 with OpenTelemetry .NET 1.22.

## Python, option 1: Agent Framework's own setup

Issue a gateway token for the application (`undenia-gateway token --agent <id>`), then:

```bash
pip install agent-framework-core agent-framework-openai opentelemetry-sdk opentelemetry-exporter-otlp-proto-http
export OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer <gateway token>"
export ENABLE_SENSITIVE_DATA=true
export OTEL_SERVICE_NAME=invoice-app
```

```python
from agent_framework import Agent
from agent_framework.observability import configure_otel_providers

configure_otel_providers()

agent = Agent(client=client, name="invoice_agent", id="invoice-agent-1", tools=[...])
```

Three details matter:

- **Write the header with a plain space**, `Bearer <token>`, not `Bearer%20<token>`. `configure_otel_providers()` reads `OTEL_EXPORTER_OTLP_*_HEADERS` itself and does not decode `%20`, so the gateway receives `Bearer%20…` and refuses the token (the standard OpenTelemetry SDK accepts both forms).
- **Use the signal-specific `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`**, and `http/protobuf`: Agent Framework's default protocol is gRPC, and a base `OTEL_EXPORTER_OTLP_ENDPOINT` would send to `/v1/traces`, which is not the gateway's route. Metrics and logs are not needed.
- **`ENABLE_SENSITIVE_DATA=true`** is what puts prompts, answers, tool arguments and results on the spans (see [content capture](#content-capture)). It is off by default.

Give each agent an `id` and a `name`: they become `declared_agent_id` and `declared_agent_name`. With your own OpenTelemetry setup instead of `configure_otel_providers()` (Azure Monitor, an OTLP exporter you build), call `enable_instrumentation(enable_sensitive_data=True)` from `agent_framework.observability` after it.

## Python, option 2: the helper package

```bash
pip install undenia-agent-framework
export UNDENIA_ENDPOINT=https://gateway.example.com
export UNDENIA_TOKEN=<gateway token>
```

```python
import undenia_agent_framework

undenia_agent_framework.instrument(service_name="invoice-app", service_version="1.4.0")
```

`instrument()` exports to `<UNDENIA_ENDPOINT>/v1/otlp/traces` with the token in the `Authorization` header, in gzip-compressed batches from a background thread, with a bounded queue and a bounded timeout. Agent Framework writes to the global tracer provider: when one is already set (by `configure_otel_providers()`, `configure_azure_monitor()` or your own code), the helper adds its processors to it and your other exporters keep working; otherwise it creates one (always-on sampling) and sets it. It then turns Agent Framework's instrumentation on with sensitive data, and keeps the latest GenAI conventions even when `OTEL_SEMCONV_STABILITY_OPT_IN` is set for other libraries (Agent Framework's setting only; the environment is not changed). It also copies the agent's id and name onto every model and tool span, so the calls keep their agent even when they are exported before the agent span. `UNDENIA_CA_FILE`, `UNDENIA_CLIENT_CERT` and `UNDENIA_CLIENT_KEY` are read as in the Python SDK. It refuses a token in the URL and plain `http` to anything but a loopback address (pass `allow_insecure_http=True` on a private network). `instrument().stats()` returns the number of spans exported and lost.

To keep your own OpenTelemetry setup entirely, add the span processor only:

```python
from undenia_agent_framework import AgentIdentityProcessor, enable_agent_framework

provider.add_span_processor(AgentIdentityProcessor())
enable_agent_framework()  # instrumentation and sensitive data on, latest conventions
```

## .NET

Agent Framework for .NET emits the same spans through `UseOpenTelemetry` on the chat client and on the agent. Add the OpenTelemetry SDK and its OTLP exporter (`OpenTelemetry`, `OpenTelemetry.Exporter.OpenTelemetryProtocol`) and give the exporter the gateway's full traces URL and the token in code:

```csharp
using Microsoft.Agents.AI;
using Microsoft.Extensions.AI;
using OpenTelemetry;
using OpenTelemetry.Exporter;
using OpenTelemetry.Resources;
using OpenTelemetry.Trace;

const string SourceName = "InvoiceApp";

using var tracerProvider = Sdk.CreateTracerProviderBuilder()
    .SetResourceBuilder(ResourceBuilder.CreateDefault().AddService("invoice-app", serviceVersion: "1.4.0"))
    .AddSource(SourceName)
    .AddOtlpExporter(o =>
    {
        o.Endpoint = new Uri("https://gateway.example.com/v1/otlp/traces");
        o.Protocol = OtlpExportProtocol.HttpProtobuf;
        o.Headers = "Authorization=Bearer " + Environment.GetEnvironmentVariable("UNDENIA_TOKEN");
    })
    .Build();

IChatClient chatClient = openAIClient.GetResponsesClient().AsIChatClient("gpt-5")
    .AsBuilder()
    .UseOpenTelemetry(sourceName: SourceName, configure: c => c.EnableSensitiveData = true)
    .Build();

AIAgent agent = new ChatClientAgent(chatClient, new ChatClientAgentOptions
{
    Id = "invoice-agent-1",
    Name = "invoice_agent",
    ChatOptions = new ChatOptions { Instructions = "...", Tools = [/* AIFunctionFactory.Create(...) */] },
})
    .AsBuilder()
    .UseOpenTelemetry(sourceName: SourceName, configure: c => c.EnableSensitiveData = true)
    .Build();
```

Set the exporter in code: the .NET OTLP exporter configured this way does not read `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` or `OTEL_EXPORTER_OTLP_TRACES_HEADERS`, and appends `/v1/traces` to `OTEL_EXPORTER_OTLP_ENDPOINT`, which is not the gateway's route. Instrument the chat client (model calls, and tool calls through the function-invoking client) and the agent (agent span with its id and name). The same `sourceName` must be given to `AddSource`. A complete app is in [`integrations/microsoft-agent-framework/dotnet/`](https://github.com/undenia/undenia/tree/main/integrations/microsoft-agent-framework/dotnet); CI runs it through a real gateway. There is no .NET helper: .NET model and tool spans are children of the agent span and are exported together with it in short runs, but in runs longer than one export batch (5 seconds by default) their claimed agent falls back to `service.name`, as in Python without the helper.

## Content capture

Agent Framework leaves content off its spans by default, in Python (`enable_sensitive_data`, `ENABLE_SENSITIVE_DATA`) and in .NET (`EnableSensitiveData`). Turn it on for the spans sent to Undenia: the gateway hashes the content and drops the clear text at reception, so `body_sha256`, `args_sha256` and `result_sha256` let you prove later which exact content was exchanged. Agent Framework's documentation warns against sensitive data in production because most backends store it; the Undenia gateway does not. With it off, events still record who called which model or tool, when, with how many tokens and with what outcome, and carry `body_missing` / `args_missing` / `result_missing`. If content must never reach the gateway, set `otlp.content: reject` on the gateway and leave sensitive data off.

**Keep the latest GenAI conventions** (Python 1.15 and later). Agent Framework uses them by default, but as soon as `OTEL_SEMCONV_STABILITY_OPT_IN` is set without `gen_ai_latest_experimental` (for example `http` for another instrumentation), it falls back to the v1.36 baseline: messages leave as OTLP log events instead of span attributes, and tool arguments and results are not emitted at all. Every event then carries `*_missing`. Add `gen_ai_latest_experimental` to the variable, or use the helper, which does it for Agent Framework.

The content travels in clear to the gateway, over TLS: use `https` and give the gateway token only to this application. The hash covers Agent Framework's serialization of the content (the JSON of `gen_ai.input.messages`, the tool's arguments as Agent Framework wrote them), which differs between Python and .NET and can change between releases. To check a hash, keep the span (or rebuild the attribute exactly) and compute it as the [receiver documents](/en/guides/otel/#content-capture):

```python
from undenia.client import content_sha256

content_sha256({"attributes": {"gen_ai.tool.call.arguments": arguments_json}, "events": []})
```

## What is recorded

| Agent Framework span | Undenia events | Notes |
| --- | --- | --- |
| `chat <model>` | `llm.request` + `llm.response` | `provider`, `model`, `tokens_in`, `tokens_out`, `response_id`, `finish_reasons`, `conversation_id` (the previous response id of a Responses API run); `body_sha256` of `gen_ai.input.messages`, `gen_ai.system_instructions` and `gen_ai.tool.definitions` (request) and of `gen_ai.output.messages` (response). Streamed calls, the Responses and the Chat Completions clients are recorded the same way. |
| `execute_tool <tool>` | `mcp.call` + `mcp.result` | `tool`, `call_id` (the model's tool call id), `server` = `<service.name>:local`; `args_sha256` of `gen_ai.tool.call.arguments`, `result_sha256` of `gen_ai.tool.call.result` |
| `invoke_agent <agent>` | none | names the agent of its calls (`gen_ai.agent.id`, `gen_ai.agent.name`); its token totals are not counted twice |
| failed model or tool call | `error` | the exception type (`ChatClientException`, `RuntimeError`, `System.ClientModel.ClientResultException`...), and `error_message_sha256` when the span has a status message. The message itself is not recorded. |

The agent's whole conversation, tool definitions on the agent span, request parameters, stack traces, `server.address` and every other attribute are dropped.

## Which agent is recorded

The events are attributed to the gateway token, never to anything in the spans. The agent named by Agent Framework (`gen_ai.agent.id`, else `gen_ai.agent.name`) is kept as `declared_agent_id`. Agent Framework puts it on the `invoke_agent` span only, which ends last. The receiver finds it on the ancestor when both arrive in the same OTLP request; calls exported before their agent span (runs longer than one export batch) are named after `service.name`. The helper's `AgentIdentityProcessor` copies the identity onto every span when it starts, which fixes it whatever the export order.

## Strongest setup

Spans are what the application reports. To also record what really left for the provider, signed by the gateway, route the model calls through the gateway's LLM proxy too (`base_url=https://gateway.example.com/openai/v1` on the OpenAI client, the gateway token as API key). Keep provider keys off the application host and block direct egress to providers, as described in the gateway's [Prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass) section: an application that skips the exporter, or calls a provider directly, is then still visible.

## Failure behaviour

Spans leave from a background thread. A gateway that is down, slow or refusing the token never breaks or blocks the agent: the batch processor drops spans when its queue is full and the exporter gives up after its timeout. The end-to-end test runs the agent (Python with each setup, and .NET) with the gateway down, with a refused token and with a `Bearer%20` header, and checks that it completes without delay.

## Limits

- Spans arrive when they end; the application can leave spans out. Sampling gives incomplete evidence: keep the default always-on sampler.
- **Streamed runs in Agent Framework for Python 1.0.0 to 1.2.1**: the spans of a streamed run have no parent, so nothing links their calls to the agent (`declared_agent_id` falls back to `service.name`, even with the helper). Fixed in 1.2.2.
- Agent Framework for Python 1.0 to 1.5 has instrumentation off by default: `configure_otel_providers()`, `enable_instrumentation()` or the helper turns it on.
- In .NET, a failed tool call carries the result `"null"`: its `mcp.result` has the hash of `"null"` instead of `result_missing` (its `error` is set).
- With the v1.36 baseline conventions, the receiver can attach the messages from Agent Framework's log events (export logs to `/v1/otlp/logs` too) once the token has sent logs, but tool arguments and results are never emitted: keep the latest conventions.
- Agent Framework's own token totals on `invoke_agent` spans are not recorded; each model call carries its own.
