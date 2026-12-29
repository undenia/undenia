---
title: OpenTelemetry (GenAI)
description: Record the model and tool calls described by your OpenTelemetry GenAI spans, without changing your code.
---

If your agents or frameworks already emit OpenTelemetry traces, `undenia-gateway` can turn them into evidence. Point your OTLP trace exporter (HTTP or gRPC) at the gateway: every span that describes a model call becomes an `llm.request` and an `llm.response` event, and every span that describes a tool call becomes an `mcp.call` and an `mcp.result` event. The gateway chains and signs them with its own key. Prompts, answers, tool arguments and results are reduced to SHA-256 hashes as soon as they arrive: they are never stored, logged or copied into an event.

The receiver reads three span conventions:

- the [OpenTelemetry GenAI semantic conventions](https://github.com/open-telemetry/semantic-conventions-genai) (`gen_ai.*`), from semconv 1.26 to the standalone releases, and the flattened attributes of OpenLLMetry;
- [OpenInference](https://github.com/Arize-ai/openinference) (`openinference.span.kind`, `llm.*`, `tool.*`, `input.value`, `output.value`), used by the Arize instrumentations, smolagents and Agno;
- the Vercel AI SDK's `ai.*` telemetry (`LegacyOpenTelemetry`). Its newer `OpenTelemetry` integration emits GenAI conventions.

## Enable it

The receiver ships with `undenia-gateway` and is on by default at `POST /v1/otlp/traces` (and `POST /v1/otlp/logs`, see [Content sent as log events](#content-sent-as-log-events)) on the agent listener. It accepts OTLP/HTTP with protobuf or JSON bodies, compressed with gzip or not, and OTLP/gRPC on a listener of its own when `otlp.grpc_listen` is set. Issue a gateway token for the application (`undenia-gateway token --agent <id>`), then set the standard exporter variables:

```bash
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<gateway token>"
export OTEL_EXPORTER_OTLP_TRACES_PROTOCOL=http/protobuf
export OTEL_EXPORTER_OTLP_TRACES_COMPRESSION=gzip
export OTEL_TRACES_SAMPLER=parentbased_always_on
```

The space after `Bearer` is written `%20`, as the OpenTelemetry specification requires for header values.

An exporter given only a base endpoint (`OTEL_EXPORTER_OTLP_ENDPOINT`, or a tool such as Gemini CLI that appends `/v1/traces`, `/v1/logs` and `/v1/metrics` itself) can use `https://gateway.example.com/v1/otlp`: the receiver serves `/v1/otlp/v1/traces` and `/v1/otlp/v1/logs` too. Metrics are accepted and dropped, over HTTP and gRPC, so that an exporter of every signal logs no error.

### Over gRPC

Many SDKs and collectors default to OTLP/gRPC on port 4317. Set `otlp.grpc_listen` (off by default) and the gateway serves the `TraceService` and `LogsService` export methods there, through the same code as the HTTP routes: same gateway token (`authorization: Bearer <token>` metadata), same rate limits and limits, same evidence. Requests compressed with gzip are accepted.

```yaml
otlp:
  grpc_listen: 0.0.0.0:4317
```

```bash
export OTEL_EXPORTER_OTLP_PROTOCOL=grpc
export OTEL_EXPORTER_OTLP_ENDPOINT=https://gateway.example.com:4317
export OTEL_EXPORTER_OTLP_HEADERS="authorization=Bearer%20<gateway token>"
```

Like the HTTP listener, the gRPC listener speaks cleartext (HTTP/2 without TLS): put TLS in front of it (a load balancer or proxy that forwards gRPC), or keep it on a private network. Exporters get `UNAUTHENTICATED` without a valid token, `INVALID_ARGUMENT` for a malformed or too large request (not retried) and `UNAVAILABLE` when the span budget or the recorder refuses (retried).

If your spans already go through an OpenTelemetry Collector, add the gateway as one more exporter (logs too, when your instrumentations send content as log events):

```yaml
exporters:
  otlphttp/undenia:
    traces_endpoint: https://gateway.example.com/v1/otlp/traces
    logs_endpoint: https://gateway.example.com/v1/otlp/logs
    headers:
      Authorization: "Bearer ${env:UNDENIA_TOKEN}"
  # or over gRPC, to otlp.grpc_listen (TLS terminated in front of the gateway)
  otlp/undenia:
    endpoint: gateway.example.com:4317
    headers:
      authorization: "Bearer ${env:UNDENIA_TOKEN}"
service:
  pipelines:
    traces:
      exporters: [otlphttp/undenia]
    logs:
      exporters: [otlphttp/undenia]
```

Events are then attributed to the collector's token: give each collector its own token.

Optional settings, in the gateway configuration:

```yaml
otlp:
  enabled: true                   # serve POST /v1/otlp/traces
  max_body_bytes: 4194304         # request body as received
  max_decompressed_bytes: 16777216
  max_spans_per_request: 10000
  spans_per_minute: 60000         # per token (spans and log records); beyond it, 429 and retry
  content: hash                   # or reject
  grpc_listen: 0.0.0.0:4317       # OTLP/gRPC listener, off when unset
  logs_buffer: 100000             # log record digests waiting for their span
  logs_ttl_secs: 60               # how long a digest waits for its span
  logs_wait_ms: 2000              # how long a span without content waits for its log records
  max_held_spans: 10000           # spans waiting at once; beyond it the oldest is recorded
```

## Content capture

Most instrumentations only put prompts and answers on spans when you turn content capture on (for example `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT`). With capture on, the gateway hashes the content and drops the clear text at reception, so `body_sha256`, `args_sha256` and `result_sha256` let you prove later which exact content was exchanged. With capture off, events still record who called which model or tool, when, with how many tokens and with what outcome, and carry `body_missing: true` (or `args_missing`, `result_missing`).

If content must never reach the gateway at all, set `otlp.content: reject`: spans that carry content are refused (counted in the OTLP response's `rejected_spans`), so keep capture off in your instrumentations.

To check a hash, compute it the way the gateway does: the RFC 8785 canonical JSON of `{"attributes": {<name>: <value>}, "events": [...]}` with the content attributes of the span, then SHA-256 in base64url. With the Python SDK:

```python
from undenia.client import content_sha256

content_sha256({"attributes": {"gen_ai.tool.call.arguments": arguments_json}, "events": []})
```

Integers outside ±(2^53−1) and doubles are written as strings, bytes in base64. Content found in span events is listed under `events` as `{"name": ..., "attributes": {...}}`.

## Content sent as log events

Some instrumentations send prompts and completions as OTLP **log events** linked to the span, not on the span: OpenTelemetry Python's OpenAI instrumentation with its default conventions (`gen_ai.user.message`, `gen_ai.choice`...), and others with `gen_ai.client.inference.operation.details` events. Export your logs to the gateway too (`OTEL_LOGS_EXPORTER=otlp`, endpoint `/v1/otlp/logs`, or the gRPC listener) and that content is hashed into the events of its span:

- each GenAI log record is reduced to a SHA-256 when it arrives, and only that digest is kept, with the trace and span ids, waiting for the span (bounded by `otlp.logs_buffer`, dropped after `otlp.logs_ttl_secs`). Bodies are never stored, logged or copied;
- when the span arrives, the digests of its input records (messages, instructions, tool arguments) are folded into `body_sha256` of `llm.request` (or `args_sha256` of `mcp.call`), those of its output records (choices, tool results) into `body_sha256` of `llm.response` (or `result_sha256`). `body_log_records` (`args_log_records`, `result_log_records`) says how many records were folded, and `body_missing` is dropped;
- logs and traces leave the application on separate schedules (by default every second for logs, every five seconds for spans), so a model-call or tool-call span without content, from a token that sends logs, waits up to `otlp.logs_wait_ms` for its records before being recorded. Records that arrive later are dropped.

Log records from one token are only ever joined with spans of the same token. Other log records are counted and ignored. With `otlp.content: reject`, GenAI log records are refused (`rejected_log_records`).

To check such a hash: the digest of one record is `content_sha256({"name": <event name>, "attributes": {...}, "body": <body>})`, with every attribute of the record except `event.name` (for `gen_ai.client.inference.operation.details`, only its content attributes, and `"body": null`); the folded hash is `content_sha256({"span": <the span's own content hash, or None>, "logs": [<digests in time order>]})`.

## What is recorded

| Span | Events | Recorded |
| --- | --- | --- |
| `gen_ai.operation.name` = `chat`, `text_completion`, `generate_content`, `embeddings`; OpenInference `LLM`, `EMBEDDING`; Vercel `ai.*.doGenerate`, `doStream`, `doEmbed` | `llm.request` + `llm.response` | `provider`, `model`, `request_model`, `request_id` (the span id), `response_id`, `tokens_in`, `tokens_out`, `finish_reasons`, `body_sha256` of the input and of the output, `error` and `error_message_sha256` when the span status is an error |
| `execute_tool` (also MCP client spans); OpenInference `TOOL`; Vercel `ai.toolCall` | `mcp.call` + `mcp.result` | `server` (`<service.name>:local`, or the MCP server address), `tool`, `call_id`, `tool_type`, `args_sha256`, `result_sha256`, `error` |
| `invoke_agent`, `create_agent`, workflows, steps; OpenInference `AGENT`, `CHAIN`; Vercel `ai.generateText` | none | names the agent of the spans below it |

Every event also carries `via` (`service.name` and `service.version` of the resource), `convention`, `operation`, `trace_id`, `span_id`, `parent_span_id`, `started_at`, `ended_at`, `otel_scope` (instrumentation name and version), `semconv` (from the schema URL) and `conversation_id` when present. Nothing else is copied: other attributes, span names, user identifiers, URLs and exception messages are dropped.

When a model-call span contains another model-call span (an SDK function around the provider request, an `execute_tool` span around an MCP client span), only the innermost one is recorded. A span sent twice by a retrying exporter is recorded once.

## Which agent is recorded

Each event is attributed to the agent of the gateway token, like everything the gateway records. The agent named by the spans is kept as `declared_agent_id` and `declared_agent_name`: the span's own `gen_ai.agent.id` or `gen_ai.agent.name` (OpenInference `agent.name`, or `graph.node.id` on an `AGENT` span; Vercel `ai.telemetry.functionId`), else that of its nearest ancestor in the same export, else the resource's `service.name`.

## Compatibility

Tested with OTLP requests captured from each instrumentation (`gateway/tests/fixtures/otlp/`) and, for OpenTelemetry Python, an end-to-end run.

| Source | What it sends | What Undenia records |
| --- | --- | --- |
| OpenTelemetry Python, `opentelemetry-instrumentation-openai-v2` 2.4b0 with `OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_latest_experimental` and content capture `span_only` | `chat` and `embeddings` spans (semconv 1.37), messages on spans | model calls with hashes of the messages; embeddings without content (`body_missing`) |
| Same instrumentation, default settings (semconv 1.30) | spans without content; messages go to log events | model calls without content (`body_missing`); with the logs also exported to the gateway, model calls with hashes of the log events (`body_log_records`) |
| Pydantic AI 1.107 (`Agent.instrument_all()`) | `chat`, `execute_tool` (`tool_arguments`, `tool_response`), `invoke_agent` | model and tool calls with hashes; agent from `gen_ai.agent.name` |
| OpenInference, `openinference-instrumentation-openai` 0.1.81 | `LLM`, `EMBEDDING`, `TOOL`, `AGENT` spans, flattened messages | model and tool calls with hashes |
| Vercel AI SDK 7.1, `LegacyOpenTelemetry` | `ai.generateText.doGenerate`, `ai.toolCall`, `ai.generateText` | model and tool calls with hashes; agent from `functionId` |
| Vercel AI SDK 7.1, `OpenTelemetry` | `chat`, `execute_tool`, `invoke_agent`, `step` | model and tool calls with hashes |
| OpenLLMetry 0.64 (Traceloop SDK; OpenAI, Anthropic, LangChain, MCP instrumentations), `Traceloop.init(exporter=OTLPSpanExporter())` | model-call spans with `gen_ai.input.messages` / `gen_ai.output.messages`, `@tool` and LangChain tool spans, `@agent` / workflow spans; before 0.55, flattened `gen_ai.prompt.N.*` and `llm.request.type` | model calls with hashes (also 0.53 and 0.56, `gateway/tests/otlp_openllmetry.rs`); tool calls without hashes of `@tool` arguments and results (`traceloop.entity.*` not read); MCP tool spans not recognized; see the [OpenLLMetry guide](/en/guides/openllmetry/) |

### Agent frameworks

Each framework below ran a one-tool agent against a fake model provider; its OTLP export was captured, stripped of content and replayed through the gateway (`gateway/tests/otlp_frameworks.rs`). A weekly job captures again with the latest releases and reports any change in the attributes they send.

| Framework (version tested) | How to export | Spans | What Undenia records | Known gaps |
| --- | --- | --- | --- | --- |
| LangGraph 1.3 | `openinference-instrumentation-langchain` 0.1.94 (`LangChainInstrumentor().instrument()`) | OpenInference `LLM`, `TOOL`, `CHAIN`, `AGENT` | model and tool calls with hashes | no agent name on the spans (the agent is `service.name`); no tool call id (`call_id` is the span id) |
| CrewAI 1.15 | `openinference-instrumentation-crewai` 1.1.34 plus `openinference-instrumentation-openai` for the model calls | OpenInference `LLM`, `TOOL`, `AGENT`, `CHAIN` | model and tool calls with hashes; agent from `graph.node.id` (the agent's role) | no tool call id; CrewAI's own telemetry goes to CrewAI, not to OpenTelemetry |
| OpenAI Agents SDK 0.29 | `openinference-instrumentation-openai-agents` 2.9.4 (the SDK's trace processor bridged to OpenTelemetry) | OpenInference `LLM` (Responses API), `TOOL`, `AGENT`, `CHAIN` | model and tool calls with hashes; agent from `agent.name` | no tool call id |
| Strands Agents 1.70 | native: `StrandsTelemetry().setup_otlp_exporter()` | GenAI `invoke_agent`, `execute_event_loop_cycle`, `chat`, `execute_tool`; content in span events (default) or on spans (`OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_latest_experimental`) | model and tool calls with hashes, tool call ids, agent from `gen_ai.agent.name` | `provider` is `strands-agents`, not the model provider; no response id or response model; the `agent_id` given to `Agent` is not exported |
| Microsoft Agent Framework 1.29 | native: `configure_otel_providers(enable_sensitive_data=True)` | GenAI `invoke_agent`, `chat`, `execute_tool` (semconv 1.37+) | model and tool calls with hashes, tool call ids, response ids, agent from `gen_ai.agent.id` and `gen_ai.agent.name` | none found |

Codex CLI follows none of these conventions: the receiver has a table of its own for Codex's tool calls, read from its traces and log events (captured from Codex 0.170.0 and 0.179.0, `gateway/tests/otlp_codex.rs`); see the [Codex CLI guide](/en/guides/codex/#opentelemetry). Gemini CLI has a table of its own too, for its `llm_call` and built-in `tool_call` spans; see the [Gemini CLI guide](/en/guides/gemini-cli/#opentelemetry). Bifrost follows the GenAI conventions and adds its virtual keys and MCP server names, which the receiver reads; see the [Bifrost guide](/en/guides/bifrost/).

`opentelemetry-instrumentation-openai-v2` 2.4b0 needs `opentelemetry-util-genai` below 1.0: newer releases removed a module it imports.

## Failure behaviour

The exporter runs in the background of your application: a gateway that is down, slow or refusing the token never breaks or blocks your calls. The OpenTelemetry SDK drops the batch after its timeout (`OTEL_EXPORTER_OTLP_TRACES_TIMEOUT`, 10 seconds by default). The gateway answers `429` with `Retry-After` beyond the span budget and `503` when it cannot record, so exporters retry; it answers `400` to a malformed request, `413` to one that is too large, `415` to another encoding or compression. Spans with invalid trace or span ids are counted in `rejected_spans` and the rest of the request is recorded. Over gRPC, the same outcomes are `UNAUTHENTICATED`, `INVALID_ARGUMENT` and `UNAVAILABLE`.

## Limits

- Spans are reported after the fact, when they end. The gateway records what the application reports, signed on arrival: the application can leave spans out. To also record what really left for the provider, route the model calls through the gateway's LLM proxy, as the end-to-end test does.
- **Sampling gives incomplete evidence.** A sampled-out span is never exported. Use `parentbased_always_on` (or no sampling) for traces that contain GenAI spans, and avoid tail sampling in front of the gateway.
- Exporters send children before their parents. When an `invoke_agent` span arrives in a later export than its children, the children are named after `service.name`. Keep agent runs within one export (the default batch delay is 5 seconds) or put `gen_ai.agent.name` on the child spans.
- Content sent as log events is attached only to spans of the same token, and only when the records arrive before the span or within `otlp.logs_wait_ms` after it. A token's spans start waiting once that token has sent GenAI logs: export logs at least as often as traces (the SDK defaults do). A span held for its records has already been answered: if recording fails then, the exporter cannot retry it (the failure is counted and logged).
- Content stored elsewhere and referenced by URI (`*_ref` attributes) is neither fetched nor hashed.
