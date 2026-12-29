---
title: Bifrost
description: Record every model call and MCP tool call that goes through Bifrost, under the virtual key that made it, by sending its OpenTelemetry spans to undenia-gateway.
---

[Bifrost](https://github.com/maximhq/bifrost) is a gateway in front of model providers and MCP servers. Its OpenTelemetry plugin describes every call it makes. Send those spans to `undenia-gateway`'s [OpenTelemetry receiver](/en/guides/otel/): each model call becomes an `llm.request` and an `llm.response` event, each MCP tool call an `mcp.call` and an `mcp.result` event, chained and signed by the gateway. Prompts, answers, tool arguments and results are reduced to SHA-256 hashes when they reach the gateway.

There is nothing to install, and your agents do not change. Tested with the official image of Bifrost 2.0.0 and 2.10.0, and with the latest release every week. You need an `undenia-gateway` later than 0.1.1.

## Setup

Issue a gateway token for Bifrost (`undenia-gateway token --agent bifrost-prod`), and give Bifrost two variables:

```bash
export UNDENIA_OTLP_URL=https://gateway.example.com/v1/otlp/traces
export UNDENIA_AUTHORIZATION="Bearer <gateway token>"
```

Then add the plugin to Bifrost's `config.json`:

```json
{
  "plugins": [
    {
      "name": "otel",
      "enabled": true,
      "config": {
        "service_name": "bifrost",
        "collector_url": "env.UNDENIA_OTLP_URL",
        "trace_type": "genai_extension",
        "protocol": "http",
        "headers": { "Authorization": "env.UNDENIA_AUTHORIZATION" },
        "insecure": false,
        "plugin_span_filter": { "mode": "include", "plugins": [] }
      }
    }
  ]
}
```

Keep `"insecure": false`: when it is left out, Bifrost does not check the certificate of the gateway. `plugin_span_filter` leaves out the spans of Bifrost's own plugins, which Undenia does not read.

Two more settings, under `client`:

- `"enable_logging": true`. Without Bifrost's logs, the text of streamed answers is missing from its spans, and those answers are recorded without a hash. Add `"disable_content_logging": true` to keep the content out of Bifrost's own log database.
- `"enforce_auth_on_inference": true`, with one virtual key per agent. The key is what tells your agents apart in the evidence.

A complete configuration is in [`examples/config.json`](https://github.com/undenia/undenia/blob/main/integrations/bifrost/examples/config.json).

## What is recorded

| Bifrost does | Undenia events |
| --- | --- |
| a model call, streamed or not | `llm.request` + `llm.response`: provider, model, token counts, hashes of the request and of the answer |
| a failed model call | the same, with the type of the error in `error`, never its message in clear |
| an MCP tool call | `mcp.call` + `mcp.result`: tool, MCP server, hashes of the arguments and of the result |
| a tool that fails | the same, with `error: tool_failed` |

The gateway attributes every event to Bifrost's token. The identifier and the name of the virtual key are kept as `declared_agent_id` and `declared_agent_name`, never its value. A call made without a virtual key names `bifrost`.

## Undenia outages

The spans leave after the answer. A gateway that is down or refuses the token does not slow or break the calls, but the spans are lost.

## Limits

- Bifrost reports its own calls. To record what really left for the provider, also set the provider's `network_config.base_url` to `https://gateway.example.com/openai` with the gateway token as its key, and [prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).
- A request that Bifrost refuses, for example with an unknown virtual key, records nothing: no model was called.
- Before Bifrost 2.2, the name of the MCP server and the failure of a tool are not recorded.
