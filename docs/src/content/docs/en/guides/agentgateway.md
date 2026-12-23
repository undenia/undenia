---
title: agentgateway
description: Record the model and MCP tool calls that go through agentgateway, from its OpenTelemetry spans or by chaining it in front of undenia-gateway.
---

[agentgateway](https://agentgateway.dev) (Linux Foundation) is a proxy for MCP, A2A and model traffic. It is where many teams put policy on their agents: authentication, MCP tool authorisation, rate limits, guardrails. Undenia adds the evidence: a signed, chained record of the calls that went through it, with content reduced to SHA-256 hashes. Two setups, each a few lines of agentgateway configuration:

| | OpenTelemetry (default) | Chain |
| --- | --- | --- |
| How | agentgateway sends its request spans to [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway)'s OpenTelemetry receiver | agentgateway forwards model and MCP traffic to `undenia-gateway`, which proxies it to providers and MCP servers |
| Events | declared, attributed to agentgateway's gateway token, naming the agent agentgateway authenticated | observed and signed by the gateway, attributed to the route's gateway token |
| Content hashes | model calls only, with the content variant (see Limits) | every request and response body |
| Undenia down | agentgateway keeps serving; calls in the meantime are not recorded | calls are refused (fail closed) |
| Undenia policy and approvals on MCP tools | no | yes |

Tested with the official agentgateway 1.4.1 (oldest supported), 1.8.1 and the latest release, weekly, as the release binary, as the official image and with the Docker Compose example.

## OpenTelemetry setup

Create a gateway token for agentgateway (one per deployment):

```bash
undenia-gateway token --config gateway.yaml --agent agentgateway-prod --ttl 86400
```

Merge [`undenia-tracing.yaml`](https://github.com/undenia/undenia/blob/main/integrations/agentgateway/config/undenia-tracing.yaml) into your agentgateway configuration (agentgateway reads one file):

```yaml
frontendPolicies:
  tracing:
    host: $UNDENIA_OTLP_HOST
    protocol: http
    path: /v1/otlp/traces
    randomSampling: true          # evidence is never sampled
    filter: has(llm.provider) || mcp.methodName == "tools/call"
    attributes:
      gen_ai.agent.id: coalesce(apiKey.agent, jwt.sub, basicAuth.username, source.spiffeId)
    policies:
      backendAuth:
        key: $UNDENIA_TOKEN       # Authorization: Bearer, on the exports only
      # backendTLS: {}            # undenia-gateway behind https
```

```bash
export UNDENIA_OTLP_HOST=undenia-gateway.internal:8787
export UNDENIA_TOKEN=<gateway token>
agentgateway -f config.yaml
```

agentgateway expands the variables when it loads the file, and refuses to start if one is missing. The filter exports only model calls and MCP tool calls, the two kinds of request the receiver records. `gen_ai.agent.id` names the calling agent as agentgateway authenticated it: the `agent` field of its API key's metadata, its JWT subject, its Basic Auth user or its SPIFFE id. A complete example, with an MCP server, an A2A agent, OpenAI and API keys naming the agents, is in [`examples/otel/config.yaml`](https://github.com/undenia/undenia/blob/main/integrations/agentgateway/examples/otel/config.yaml).

agentgateway has one tracing exporter. If you already send its traces to your own backend, send them to an [OpenTelemetry Collector](/en/guides/otel-collector/) and add the Undenia pipeline there instead.

### Content hashes

The block above sends no content. [`undenia-tracing-content.yaml`](https://github.com/undenia/undenia/blob/main/integrations/agentgateway/config/undenia-tracing-content.yaml) adds four attributes, evaluated by agentgateway on each finished request, so that the receiver records the SHA-256 of the prompt and answer of model calls (`body_sha256`) and of tool arguments and results (`args_sha256`, `result_sha256`):

```yaml
      gen_ai.input.messages: toJson(llm.prompt)
      gen_ai.output.messages: toJson(llm.completion)
      gen_ai.tool.call.arguments: toJson(mcp.tool.arguments)
      gen_ai.tool.call.result: toJson(mcp.tool.result)
```

The content then travels in clear to `undenia-gateway`, which hashes it on arrival and never stores or logs it. From agentgateway 1.5, tool calls are still recorded without the tool hashes (see Limits).

## Chain setup

agentgateway keeps routing, authentication and its own policies; `undenia-gateway`, behind it, records each call, applies its MCP policy and approvals, and holds the provider keys and MCP server credentials. Declare the MCP servers and providers on the gateway (`mcp.servers`, `upstreams`), create one gateway token per agentgateway route, and point the routes at the gateway ([`examples/chain/config.yaml`](https://github.com/undenia/undenia/blob/main/integrations/agentgateway/examples/chain/config.yaml)):

```yaml
binds:
- port: 3000
  listeners:
  - routes:
    - name: billing-mcp
      matches:
      - path:
          pathPrefix: /mcp
      backends:
      - mcp:
          targets:
          - name: billing
            mcp:
              host: $UNDENIA_GATEWAY_URL/mcp/billing   # the gateway's mcp.servers entry
            policies:
              backendAuth:
                key: $UNDENIA_TOKEN_MCP
    - name: models
      backends:
      - ai:
          name: openai
          provider:
            openAI: {}
          hostOverride: $UNDENIA_GATEWAY_HOST          # host:port of undenia-gateway
          pathPrefix: /openai/v1                       # the gateway's upstream named openai
          policies:
            backendAuth:
              key: $UNDENIA_TOKEN_MODELS
```

No provider key and no MCP credential is in agentgateway's configuration. A tool denied by the gateway's policy never reaches the MCP server, and the agent gets the gateway's refusal. The [Docker Compose example](https://github.com/undenia/undenia/tree/main/integrations/agentgateway/examples/compose) runs this configuration with the official agentgateway image. Behind `https`, use `https://` URLs and add `backendTLS: {}` to each backend's policies.

## What is recorded

- **OpenTelemetry**: each model call as `llm.request` + `llm.response` (provider, model, response id, finish reasons, token counts, failure from agentgateway 1.6), each MCP `tools/call` as `mcp.call` + `mcp.result` (tool name, `mcp_method`), with `trace_id`, `span_id` and `via` = `agentgateway` and its version. `initialize`, `tools/list` and A2A requests record nothing. Events are attributed to agentgateway's token; the agent named by `gen_ai.agent.id` is kept as `declared_agent_id` (without an authentication policy, `agentgateway`).
- **Chain**: what the gateway records for any client of its proxy (see the [gateway guide](https://github.com/undenia/undenia/tree/main/gateway#evidence)): request and response body hashes, status, streaming, tokens, MCP policy decision and outcome (`ok`, `tool_error`, `upstream_error`, `blocked`), attributed to the route's token.

## What leaves agentgateway

- OpenTelemetry: only the spans of model calls and MCP tool calls, to the gateway, over OTLP/HTTP: identifiers, model and tool names, token counts and the agent name. No content with the default block; with the content variant, prompts, answers, tool arguments and results, which the gateway hashes on arrival. agentgateway also puts JSON-RPC error messages (`mcp.error.message`) on MCP spans: the gateway drops every attribute it does not map.
- Chain: the calls themselves, as to any proxy. The gateway stores bodies encrypted and with secrets redacted (`recording.store_bodies`), and only hashes go in the events.
- The gateway token is only in agentgateway's environment and in the `Authorization` header: never in a URL, never in agentgateway's logs or its admin `config_dump` (tested). Keep agentgateway's admin listener on loopback, and use `https` to the gateway outside one host.

## Trust model, in plain words

With OpenTelemetry, agentgateway reports what it proxied; the gateway signs what it receives, with the time it received it, and attributes it to agentgateway's token. The agent name is a claim, as strong as agentgateway's authentication policy. Someone who controls agentgateway can leave calls out, but cannot change or remove events already chained. With the chain, the gateway records what it forwards itself: the events are evidence by construction, and the agent is the route whose token was used.

## Prevent bypass

agentgateway can only report the calls that go through it, and `undenia-gateway` only records what reaches it. Make agentgateway the only way out for agents (network egress rules, no provider keys or MCP credentials on agent hosts) and, in the chain, make the gateway the only way out for agentgateway, as described in the gateway's [Prevent bypass](https://github.com/undenia/undenia/tree/main/gateway#prevent-bypass) section. Distribute agentgateway's configuration centrally so that the tracing block cannot be removed unnoticed: an agentgateway that stops sending shows as a gap in its token's events.

## Failure behaviour

- **OpenTelemetry**: spans are exported after the response, in batches (every 5 seconds by default). A gateway that is down, does not answer or refuses the token never slows or breaks a call through agentgateway (tested with the real binary); the calls made meanwhile are not recorded. Spans still buffered when agentgateway stops can be lost.
- **Chain**: the gateway records before it answers and refuses what it cannot record. When it is down, agentgateway returns an error for the calls routed to it: nothing goes around the evidence. This is the strict mode.

## Limits

- **A2A** calls are not recorded yet. They will become `agent.handoff` events once that kind lands (design 0013); A2A has no Undenia kind of its own.
- **MCP tool hashes (OpenTelemetry)**: from agentgateway 1.5, the span of the call to the MCP server also names the tool, and the gateway records that inner span, which has no content: tool calls carry `args_missing` and `result_missing` even with the content variant. agentgateway 1.4 gets the hashes. A receiver change is planned. Use the chain for tool hashes.
- **Failed calls (OpenTelemetry)**: a tool that fails (`isError` result or JSON-RPC error) is recorded as a successful call, and before agentgateway 1.6 a model call failed by the provider is too. The chain records outcomes exactly.
- The tool `server` is `mcp`, not agentgateway's target name; routes and backends are not recorded.
- agentgateway exports to one tracing backend: combine with your own backend through an OpenTelemetry Collector.
- Gateway tokens expire: restart agentgateway with a fresh value before then (agentgateway reloads its configuration file, not its environment).
