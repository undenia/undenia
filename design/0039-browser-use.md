# 0039 — browser-use: setup through the OpenTelemetry receiver

- Status: Draft
- Authors: The Undenia Authors
- Discussion: #89 (connector roadmap RFC #19)

## Summary

browser-use drives a web browser with a model. Since 1.0 it runs on Pydantic AI, which describes each model call and each tool call with OpenTelemetry spans. Sent to `undenia-gateway`'s OTLP receiver, they become `llm.*` and `mcp.*` events. The connector is a **few lines of configuration**, tested with a real browser. No package, no gateway change.

## Motivation

A browser agent acts with the user's sessions: it books, buys and writes. Teams want to prove what it was asked, what it ran in the browser, and what it answered.

## Design

### Settled questions (#89)

| Question | Answer |
| --- | --- |
| Step hooks (`on_step_start`, `on_step_end`), as the issue planned | They are gone. browser-use 1.0 rejects them and points to Pydantic AI's tracing |
| Releases | 1.0.12; oldest supported 1.0.0. The 0.x releases have another architecture and are not covered |
| What is an action now? | A cell of Python: the model writes code, the tool `python` runs it against Chrome. One `mcp.call` per cell, with the hash of the code |
| Screenshots | Kept out of the spans (`include_binary_content=False`): large, and in clear until the gateway hashes them |
| The judge | From some 1.0 release on, browser-use asks the model to judge each run. These calls are recorded too |
| `uv.lock` | browser-use pins pillow, which this repository keeps out of its lock files. The workflow installs it, as for smolagents |

### Mapping

| browser-use | Undenia events |
| --- | --- |
| model call | `llm.request` + `llm.response`, declared, `declared_agent_id: agent` |
| cell of Python, tool of the application, `finish` | `mcp.call` + `mcp.result`, server `<service name>:local` |
| model calls of the judge | `llm.*`; `declared_agent_id` is `judge`, or the service name for a judge that continues the agent's conversation |
| failed model call | `error` with the exception type |

A tool that fails is not marked as failed: browser-use catches the exception and hands the message to the model as an ordinary result.

### Trust model

Declared evidence: the application reports its own calls. The model calls can also go through the gateway's proxy (`base_url`), which observes them.

### Failure behaviour

Spans leave from a background thread. A gateway that is down or refuses the token does not slow or break the agent; the spans are lost.

## Security considerations

- The spans carry tasks, code and page text in clear, over TLS, to the gateway, which keeps hashes. A property test runs the agent in a real browser on generated tasks, pages and answers and looks for them in the export.
- What a cell does inside the browser (clicks, requests) is not recorded one by one: the hash covers the code that did it.
- `ANONYMIZED_TELEMETRY=false` turns browser-use's own usage statistics off.

## Alternatives

- **The `undenia-pydantic-ai` helper**: works here too. The standard OpenTelemetry setup needs no Undenia package.

## Open questions

- None.
