---
title: VoltAgent
description: Record every model call and tool call of VoltAgent agents by sending their OpenTelemetry spans to undenia-gateway.
---

[VoltAgent](https://voltagent.dev) runs its models through the AI SDK, whose telemetry describes each model call and each tool call with OpenTelemetry spans. Send those spans to `undenia-gateway`'s [OpenTelemetry receiver](/en/guides/otel/): each model call becomes an `llm.request` and an `llm.response` event, each tool call an `mcp.call` and an `mcp.result` event, chained and signed by the gateway. Prompts, answers, tool arguments and results are reduced to SHA-256 hashes when they reach the gateway.

There is no Undenia package to install: you copy one file. Tested with `@voltagent/core` 2.0.0 and 2.11.1.

## Setup

Issue a gateway token for the application (`undenia-gateway token --agent <id>`), then:

```bash
npm install @opentelemetry/exporter-trace-otlp-proto @opentelemetry/resources @opentelemetry/sdk-trace-base
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<gateway token>"
export OTEL_EXPORTER_OTLP_TRACES_COMPRESSION=gzip
export OTEL_SERVICE_NAME=invoice-app   # names the application
```

Copy [`undenia.ts`](https://github.com/undenia/undenia/blob/main/integrations/voltagent/typescript/examples/undenia.ts) into your project and create your agents with `RecordedAgent` instead of `Agent`. It takes the same options:

```ts
import { flush, RecordedAgent } from './undenia.ts'

const agent = new RecordedAgent({
  name: 'invoice_agent',
  instructions: 'Answer tersely.',
  model: openai('gpt-4.1-mini'),
  tools: [lookupInvoice],
})
```

Do the same for sub-agents. In a script, call `await flush()` before the process ends: it sends the spans still in the queue. A complete example is in [`invoice-agent.ts`](https://github.com/undenia/undenia/blob/main/integrations/voltagent/typescript/examples/invoice-agent.ts).

VoltAgent's own observability (console, VoltOps) does not change.

## What is recorded

| AI SDK span | Undenia events |
| --- | --- |
| model call, streamed or not | `llm.request` + `llm.response`: model, provider, token counts, hashes of the request and of the answer |
| tool call | `mcp.call` + `mcp.result` on the server `<service name>:local`: tool, call id, hashes of the arguments and of the result |
| failed model or tool call | the same, with `error`, never the message in clear |
| agent run | none: context |

When a supervisor hands over to a sub-agent, the tool call is `delegate_task`, and the sub-agent's own calls are recorded under its name.

## Which agent is recorded

The gateway attributes every event to its token. The `name` of the agent is kept in `declared_agent_id`.

## Content

The spans carry the prompts and answers in clear, over TLS, to the gateway, which hashes them and drops the text. Use `https`, and put the token in the header, never in the URL. If the content must not leave the process, add `recordInputs: false` and `recordOutputs: false` next to `isEnabled` in `undenia.ts`: the calls are still recorded, but without a hash of their content.

## Undenia outages

The spans leave in the background. A gateway that is slow, down or refusing the token does not slow or break the agents: spans are dropped when the queue is full.

## Limits

- An agent created with `Agent` is not recorded, and nothing warns you.
- The application reports its own calls and could leave some out. To record what really left for the provider, also send the model calls through the gateway (`baseURL` = `https://gateway.example.com/openai/v1`) and [prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).
- The AI SDK calls this telemetry experimental. A weekly test checks the latest VoltAgent release.
- A failed tool call does not carry the type of the exception.
