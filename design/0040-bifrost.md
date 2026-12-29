# 0040 — Bifrost: setup through its OpenTelemetry plugin

- Status: Draft
- Authors: The Undenia Authors
- Discussion: #90 (connector roadmap RFC #19)

## Summary

Bifrost is a gateway in front of model providers and MCP servers. Its built-in OpenTelemetry plugin describes each call with GenAI spans. Sent to `undenia-gateway`'s OTLP receiver, they become `llm.*` and `mcp.*` events. The connector is a **block of Bifrost configuration** plus a small mapping table in the receiver. No Go plugin.

## Motivation

A team that already routes its agents through Bifrost has one place to add evidence, without touching the agents.

## Design

### Settled questions (#90)

| Question | Answer |
| --- | --- |
| Native Go plugin, or OpenTelemetry? | OpenTelemetry. The spans hold the model, tokens, messages, tool name, arguments, result and virtual key |
| Go SDK for declared events? | Not needed here |
| Releases | 2.10.0; oldest supported 2.0.0. In 1.6, streamed answers are missing from the spans |
| Agent identity | The virtual key: `bifrost.virtual_key.id` and `bifrost.virtual_key.name`. Its value is not in the spans |
| Streamed answers | In the spans only while Bifrost's log plugin runs (`enable_logging: true`), even with `disable_content_logging: true` |
| TLS | The plugin skips certificate checks unless `insecure` is `false`. The shipped block sets it |

### Mapping

One table, `BIFROST`, is the GenAI table (0002) with these differences. It applies to GenAI spans that carry one of Bifrost's own attributes; other spans are read as before.

| Bifrost | Undenia events |
| --- | --- |
| `chat …` span | `llm.request` + `llm.response` |
| `mcp.…` tool span | `mcp.call` + `mcp.result`; `server` = `bifrost.mcp.client.name` (2.2 and later, else `mcp`) |
| `bifrost.virtual_key.id`, `.name` | `declared_agent_id`, `declared_agent_name`; without a key, the service name |
| `bifrost.mcp.tool.is_error` (2.2 and later) | `status: error`, `error: tool_failed` |
| span of the HTTP request received | nothing. It names a model too, so a request refused by Bifrost was read as a model call before this table |

`mcp_method` is now kept whenever a span has `mcp.method.name`, also when a table names the server.

### Trust model

Declared evidence: Bifrost reports what it did, under one gateway token. To have model calls observed, point the provider's `base_url` at `undenia-gateway`.

### Failure behaviour

Spans leave after the answer. A receiver that is down or refuses the token does not slow or break calls; the spans are lost.

## Security considerations

- Content travels in clear, over TLS, to the gateway, which keeps hashes. A property test sends generated texts through the real Bifrost and looks for them in the export.
- The example keeps content out of Bifrost's own log database.

## Alternatives

- **A native Go plugin**: must be built against each Bifrost release, for nothing the spans lack.

## Open questions

- None.
