# 0035 — VoltAgent: OpenTelemetry setup

- Status: Draft
- Authors: The Undenia Authors
- Discussion: #81 (connector roadmap RFC #19); depends on the OpenTelemetry receiver (#51, design 0002)

## Summary

VoltAgent runs its models through the AI SDK. The AI SDK's own telemetry has one span per model call and per tool call, in a form `undenia-gateway`'s receiver already reads (design 0002, Vercel AI SDK table). The connector is a **verified setup**, not a package: one file to copy, `examples/undenia.ts`, whose `RecordedAgent` replaces VoltAgent's `Agent`. No change to the gateway.

## Motivation

Teams building agents with VoltAgent want to prove afterwards what their agents did without changing how they work.

## Design

### Settled questions (#81)

| Question | Answer |
| --- | --- |
| Releases | `@voltagent/core` **2.11.1** (newest, locked); oldest supported **2.0.0**, the first on AI SDK 6 |
| Are tool results on the spans? | Yes: `ai.toolCall.result`, with the arguments in `ai.toolCall.args`. Both are hashed |
| Agent identity | The agent's `name`, passed as `functionId`: it is on every span, sub-agents included |

### Why not VoltAgent's own spans

VoltAgent's observability has spans of its own (`@voltagent/core` scope), with attribute names no convention defines (`llm.model`, `llm.messages`, `tool.name`, `input`, `output`). One `llm:generateText` span covers a whole run: every model call of the run, one token count, and no answer. The AI SDK's spans describe each call, so they are the ones recorded.

`RecordedAgent` gives the AI SDK a tracer of its own. VoltAgent's console and VoltOps keep receiving what they did, and the gateway receives nothing it would ignore.

### What `undenia.ts` does

1. Creates a tracer provider with the standard OTLP/HTTP exporter and a batch processor, configured by the usual `OTEL_*` variables.
2. `RecordedAgent` passes `experimental_telemetry` (`isEnabled`, `functionId`, `tracer`) to `generateText`, `streamText`, `generateObject` and `streamObject`. An agent called by a supervisor goes through the same methods, so a sub-agent is recorded when it is a `RecordedAgent` too.
3. Marks failed tool calls. VoltAgent catches what a tool throws and gives it to the model as a result: the AI SDK sees a success. An `onToolEnd` hook notes the id of the failed call, and the span processor sets the span's status before it leaves. The application's own hooks still run.

### Captured spans

`fixtures/capture.py` runs `typescript/app.ts` on both ends of the range (tool call, streamed run, failed model call, failed tool call, structured answer, supervisor with a sub-agent). The attributes are the same on both. The requests are scrubbed and stored in `integrations/voltagent/tests/fixtures/`.

| Span | Attributes read | Undenia events |
| --- | --- | --- |
| `ai.generateText.doGenerate`, `ai.streamText.doStream`, `ai.generateObject.doGenerate`, `ai.streamObject.doStream` | `ai.response.model`, `ai.model.provider`, `ai.usage.*`, `ai.response.id`, `ai.prompt.*`, `ai.response.*` | `llm.request` + `llm.response` |
| `ai.toolCall` | `ai.toolCall.name`, `.id`, `.args`, `.result` | `mcp.call` + `mcp.result`, `server: <service name>:local` |
| `ai.generateText`, `ai.streamText`... | none | none, context |

### Gaps

1. **An agent built with `Agent` is not recorded.** Nothing warns about it.
2. **`experimental_telemetry` is experimental in the AI SDK** and VoltAgent only passes it on: a release of either could stop. The weekly run of the workflow would fail.
3. **A failed tool call has `error: error`**, without the exception's type: VoltAgent replaced the exception by a result, whose hash is recorded.
4. **Handing over to a sub-agent is a tool call** named `delegate_task`, as VoltAgent does it.

### Trust model

Unchanged from design 0002. The application declares; the gateway attributes every event to its token. The application can omit or invent spans; it cannot alter what is chained. For evidence of what really reached the provider, the model calls also go through the gateway's LLM proxy; the end-to-end check does both.

### Failure behaviour

Spans leave from OpenTelemetry's batch processor (bounded queue). `tests/test_failure_isolation.py` times the agents against a slow, refusing, failing and unreachable gateway and with a full queue: they are not slowed. `flush()` never throws.

## Security considerations

- Content reaches the gateway in clear inside TLS; nothing is stored in clear. A property test runs an agent on generated prompts, answers, arguments and results and looks for them in the export.
- The gateway token goes in a header, never in the URL.

## Alternatives

- **A table for VoltAgent's own spans in the gateway**: a gateway change for less evidence (see above).
- **An npm package** holding `undenia.ts`: a package to maintain for about a hundred lines. To reconsider if users ask.
- **Asking the application to pass `experimental_telemetry` on each call**: easily forgotten, and impossible for sub-agents.

## Open questions

- None.
