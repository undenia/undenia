# 0028 — agentgateway setup

- Status: Draft
- Authors: The Undenia Authors
- Discussion: user story #75 (connector roadmap, RFC #19); depends on the OTLP receiver (#51, [0002](0002-otel-receiver.md)); A2A follows [0013](0013-agent-interaction-kinds.md)

## Summary

[agentgateway](https://agentgateway.dev) (Linux Foundation) is a proxy for MCP, A2A and model traffic. Teams that run it get Undenia evidence of what goes through it with configuration only, in one of two setups, both tested with the official agentgateway releases against a real `undenia-gateway`:

1. **OpenTelemetry** (default): agentgateway's `frontendPolicies.tracing` exports its request spans over OTLP/HTTP to `undenia-gateway`'s receiver (`POST /v1/otlp/traces`). Model calls become `llm.request` + `llm.response` and MCP tool calls `mcp.call` + `mcp.result`, declared events chained and signed by the gateway, attributed to the gateway token and naming the agent agentgateway authenticated as `declared_agent_id`. The request path does not change, so an Undenia outage never breaks or slows agentgateway.
2. **Chain**: agentgateway routes model and MCP traffic to `undenia-gateway`, which proxies it to the providers and MCP servers and records every call it sees (observed, signed, bodies hashed and stored encrypted), applies its MCP policy and approvals, and holds the credentials. It fails closed.

The deliverable is configuration: a tracing block (and a variant that adds content attributes for hashing), a complete example per setup and a Docker Compose example, in `integrations/agentgateway/`, with tests, an end-to-end script and a weekly canary. A2A calls are not recorded yet: they will be `agent.handoff` events (`mode: "remote"`, design 0013), not a new kind nor extras on `mcp.*`.

## Motivation

agentgateway is where some teams put policy on agent traffic: authentication, authorisation of MCP tools, rate limits, guardrails. It is also the one place that sees every MCP and model call of every agent behind it. Recording there gives evidence for all of them without touching agent code. agentgateway's own telemetry (traces, access logs, a request log database) is for operations: unsigned, mutable, holding content in clear when enabled. Undenia adds what an auditor needs: a signed, chained, hash-only record attributed to an identity.

## Design

### Settled questions (#75)

All findings below come from the real binaries (`agentgateway-linux-amd64` 1.4.1, 1.5.0, 1.6.0, 1.7.0, 1.8.1) in front of the fakes of `e2e/fakes.py`, the spans captured with `e2e/run.py --capture` (fixtures `tests/fixtures/spans/` for 1.4.1 and 1.8.1) and agentgateway's source at v1.8.1 (`crates/agentgateway/src/telemetry/{log,trc}.rs`).

| Question | Decision |
| --- | --- |
| Versions | Latest release at the time of writing: **1.8.1** (locked: documentation and Compose example). Oldest supported: **1.4.1**: the tracing policy's `filter` field first appears in 1.4; 1.3.1 refuses the file (`unknown field filter`). The chain setup also loads on 1.2/1.3 but is tested on the same range. Pins (version, binary SHA-256, image digest): `e2e/agentgateway-versions.txt`; `latest` is the highest `vX.Y.Z` tag (weekly canary). |
| What agentgateway exports | One server span per HTTP request, named after the MCP method or `METHOD /route`, with resource `service.name = agentgateway`, `service.version = <release>`, scope `agentgateway`. Model calls: GenAI semantic conventions (`gen_ai.operation.name` `chat`/`generate_content`/`embeddings`/..., `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.response.id`, `gen_ai.response.finish_reasons`, `gen_ai.usage.*`). MCP: `mcp.method.name`, `mcp.target`, `mcp.session.id`, `gen_ai.tool.name` on `tools/call`, `mcp.error.code`/`mcp.error.message` on JSON-RPC errors. A2A: `protocol = a2a`, `a2a.method`, `a2a.response.outcome`, `a2a.result.kind`, `a2a.task.state`, `a2a.context.id`. Each request span also gets client spans for its upstream calls (`agentgateway.outbound.kind`, `agentgateway.outbound.subtype` `Llm`/`Mcp`/`Http`). No content by default. |
| Does the stock receiver map it? | **Yes, with no receiver change**, through the GenAI table (0002): model-call spans → `llm.request` + `llm.response` (provider, model, response id, finish reasons, tokens, `trace_id`/`span_id`, `via = agentgateway <version>`); `tools/call` spans → `mcp.call` + `mcp.result` (`tool`, `mcp_method`, server `mcp`); `initialize`, `tools/list`, notifications and A2A spans → nothing. Streamed calls are one span with their token counts. |
| Failed calls | Model call failed by the provider (5xx): from **1.6** the span has an error status and `error.type = "500"` → `llm.response.error = "500"`, `body_missing`. **1.4 and 1.5** set no status (`http.status = 500` only): the call is recorded as answered (limit, receiver follow-up). Failed MCP tools (`isError: true` result, JSON-RPC error): agentgateway sets no span status, so the receiver records them as successful calls (limit, receiver follow-up: read `mcp.error.code`). The chain setup records them exactly (`status: tool_error`, `upstream_error`). |
| Content hashes | agentgateway exports no content, but `frontendPolicies.tracing.attributes` evaluates CEL on the finished request: `toJson(llm.prompt)`, `toJson(llm.completion)`, `toJson(mcp.tool.arguments)`, `toJson(mcp.tool.result)` put the content under the GenAI names the receiver hashes (`gen_ai.input.messages`, `gen_ai.output.messages`, `gen_ai.tool.call.arguments`, `gen_ai.tool.call.result`). `config/undenia-tracing-content.yaml` adds them; the default file does not (content would travel in clear to the gateway). Checked: `llm.request.body_sha256` is the receiver's documented hash of the prompt attribute. **Limit (≥ 1.5):** the custom attributes go on the request span only, and from 1.5 agentgateway's outbound MCP span also carries `gen_ai.tool.name`; the receiver takes the outer span for a wrapper and records the inner one, so tool calls lose their argument and result hashes (`args_missing`, `result_missing`). 1.4 has no `gen_ai.tool.name` on the outbound span and gets the hashes. The fix belongs in the receiver (follow-up below); the tests pin both behaviours by version. |
| A2A evidence: new kind or extras? | **Neither, for now.** Design 0013 deferred `a2a.*` kinds and decided that an A2A delegation is an `agent.handoff` with `mode: "remote"` (extras `protocol`, `endpoint_host`, `context_id`, `task_id`, then `mode: "return"` with `task_state` and `result_sha256`). agentgateway's A2A spans carry exactly what that needs (`a2a.method`, `a2a.context.id`, `a2a.task.state`, `a2a.response.outcome`, the route). When `agent.handoff` is in the gateway's allow-list, the receiver maps `protocol = a2a` spans with `a2a.method` `message/send` / `message/stream` / `SendMessage` to it (follow-up). Mapping A2A onto `mcp.*` extras was rejected: an A2A task is not a tool call, and it would have to be rewritten later. Until then the tracing filter does not send A2A spans and the guide says A2A is not recorded. |
| Agent identity | OTel setup: events are attributed to the gateway token (one per agentgateway deployment, `--agent agentgateway-<env>`). The calling agent is what agentgateway authenticated, sent as `gen_ai.agent.id` = `coalesce(apiKey.agent, jwt.sub, basicAuth.username, source.spiffeId)` and recorded as `declared_agent_id`; with no authentication policy the events name `agentgateway` (`service.name`). Route and backend are not in the events (the receiver keeps only its table's identifiers). Chain setup: one gateway token per agentgateway route (`backendAuth` on the MCP target or model backend), so events name the route's agent; per-agent attribution means one route (or listener) per agent, or a `backendAuth` CEL expression that picks the agent's own gateway token. |
| One tracing exporter | agentgateway has a single tracing target. Teams that already export traces elsewhere send them to an OpenTelemetry Collector and add the Undenia pipeline there (0017), instead of this block. |
| Where the files live | `integrations/agentgateway/`, like the other configuration-only setups (Goose, OpenTelemetry Collector): one folder for the files and the tests that keep them correct. No package, no release workflow. |

### OpenTelemetry setup

```
agent ──▶ agentgateway ──▶ MCP servers / A2A agents / model providers
              └── spans (OTLP/HTTP, Bearer <gateway token>) ──▶ undenia-gateway POST /v1/otlp/traces ──▶ signed chain
```

`config/undenia-tracing.yaml` is a `frontendPolicies.tracing` block (agentgateway reads one file; the user merges it, and agentgateway expands `$VARIABLES` at load):

- `host: $UNDENIA_OTLP_HOST`, `protocol: http`, `path: /v1/otlp/traces`: protobuf over HTTP, what the receiver serves on the agent listener.
- `randomSampling: true`: every request is traced (evidence is never sampled).
- `filter: has(llm.provider) || mcp.methodName == "tools/call"`: only the requests the receiver records are exported (keep semantics, evaluated after the request). A2A, `initialize`, `tools/list` and plain HTTP spans, with their client addresses and session ids, never leave agentgateway.
- `attributes.gen_ai.agent.id`: the authenticated agent (above).
- `policies.backendAuth.key: $UNDENIA_TOKEN`: `Authorization: Bearer` on the exports only, never in the URL. A missing variable stops agentgateway at startup (tested), so it never exports unauthenticated. `backendTLS: {}` for an `https` gateway.

The deprecated `config.tracing` form (`otlpEndpoint`, `headers`) also works but its header values are CEL expressions (`'"Bearer " + ...'`) and agentgateway logs a deprecation warning: not used.

### Chain setup

```
agent ──▶ agentgateway ──(gateway token per route)──▶ undenia-gateway ──(provider key / MCP credentials)──▶ providers, MCP servers
```

`examples/chain/config.yaml`: the MCP target is `$UNDENIA_GATEWAY_URL/mcp/<name>` (Streamable HTTP, the server declared in the gateway's `mcp.servers`), the model backend is agentgateway's `openAI` provider with `hostOverride: $UNDENIA_GATEWAY_HOST` and `pathPrefix: /openai/v1` (the gateway's upstream named `openai`). Both carry their route's gateway token with `backendAuth`; provider keys and MCP credentials exist only on `undenia-gateway`. Tested: plain, streamed and failed model calls; MCP `initialize`, `tools/list`, a tool that answers, one that fails (`tool_error`), a JSON-RPC error (`upstream_error`) and a tool denied by the gateway's policy (`blocked`, never reaches the MCP server, the client gets the gateway's refusal). The two gateways' MCP sessions are independent (agentgateway opens its own session to `undenia-gateway`). agentgateway adds `_meta` to MCP params but not to the arguments, so `args_sha256` is the hash of the client's arguments.

Both setups can run together (the same calls are then observed and declared); the guide recommends one.

### Mapping

| Source (agentgateway) | Undenia kind | Setup | Notes |
| --- | --- | --- | --- |
| Model call span (`gen_ai.operation.name`) | `llm.request` + `llm.response` (declared) | OTel | `body_sha256` with the content variant; error from 1.6 |
| MCP `tools/call` span (`gen_ai.tool.name`) | `mcp.call` + `mcp.result` (declared) | OTel | `server: "mcp"`, `mcp_method: "tools/call"`; no argument/result hashes from 1.5; failures not flagged |
| A2A span (`a2a.method`) | nothing yet; `agent.handoff` (`mode: remote`) once 0013 lands | OTel | filtered out today |
| Model call forwarded to `undenia-gateway` | `llm.request` + `llm.response` (observed) | Chain | full body hashes, encrypted bodies, status, stream |
| MCP call forwarded to `undenia-gateway` | `mcp.call` + `mcp.result` (observed) | Chain | policy decision, `tool_error`, `upstream_error`, `blocked` |

### Failure behaviour

- **OTel (default).** Spans are exported after the response by agentgateway's batch span processor (`OTEL_BSP_*`, 5 s schedule): Undenia is never in the request path. Tested with the real binary: gateway unreachable, a port that accepts and never answers, and a refused token: every call through agentgateway still answers in well under a second (the fakes answer at once) and nothing is recorded; calls made after the gateway comes back are recorded. Spans of a run can be lost: those buffered when agentgateway stops (its shutdown flush can time out: observed on 1.4 and 1.6), and those whose export failed past the exporter's retries. Teams that need every call recorded use the chain.
- **Chain.** `undenia-gateway` records before it answers and refuses what it cannot record; when it is down agentgateway returns an error (tested: model call `5xx`, MCP call refused, the fakes behind receive nothing). This is the strict mode: nothing bypasses the evidence.

### Packaging

Configuration only: no package, no release workflow. `integrations/agentgateway/` holds the files, a locked Python environment for the tests and the end-to-end script (not published), and `.github/workflows/integrations-agentgateway.yml` runs them on the lowest, locked and latest agentgateway (binary, official image, Compose example), weekly, opening an issue when the canary fails.

## Security considerations

- **Content.** The default tracing block sends no content: identifiers, model names, token counts, tool names and the agent name. The content variant sends prompts, answers, tool arguments and results in clear to `undenia-gateway`, which hashes them on arrival and stores nothing (property test: random prompts, tool arguments and A2A messages through the real agentgateway never appear in the export or the gateway's logs). agentgateway puts JSON-RPC error messages (`mcp.error.message`) on MCP spans; the receiver drops every attribute outside its table (tested). The chain setup gives the gateway the full bodies, as for any client of its proxy: hashes in the events, bodies stored encrypted and redacted (`recording.store_bodies`).
- **Secrets.** The gateway token is only in agentgateway's environment and in the `Authorization` header of exports or proxied calls: not in URLs, not in agentgateway's logs, not in its admin `config_dump` (all tested). Provider keys stay on agentgateway (OTel) or on `undenia-gateway` (chain). Keep agentgateway's admin listener on loopback.
- **Trust.** OTel events are declared: whoever controls agentgateway (or holds its token) can omit or invent spans; attribution is the token, the claimed agent is only `declared_agent_id`, and it is as strong as agentgateway's authentication policy (an unauthenticated route names `agentgateway`). Chain events are observed and signed by construction, attributed to the route's token.
- **Bypass.** Agentgateway records only what goes through it. Apply the gateway's "Prevent bypass" rules to agentgateway itself (egress only through it, no provider keys or MCP credentials on agent hosts); in the chain, also make `undenia-gateway` the only way from agentgateway to providers and MCP servers.
- Use `https` (`backendTLS`) between agentgateway and `undenia-gateway` outside one host: the token is a bearer secret. One token per deployment (OTel) or route (chain), short TTL, rotated by restarting agentgateway with a fresh value (agentgateway reloads its configuration file, not its environment).

## Alternatives

- **Content hashed inside agentgateway** (`sha256.encode(toJson(llm.prompt))` in the tracing attributes; agentgateway's CEL has `sha256.encode`): content would never leave agentgateway, but the receiver would then hash the hex digest, so the recorded hash is a hash of a hash, unlike every other OpenTelemetry source, and `otlp.content: reject` could no longer tell content from digests. Not shipped; listed as an open question. Teams that cannot send content in clear use the default block (no content) or the chain.
- **agentgateway's OTLP access logs** (`frontendPolicies.accessLog.otlp`) to the receiver's log endpoint: the receiver joins log records to spans (Codex CLI), but agentgateway's records carry the same attributes as its spans; spans are enough.
- **Mapping A2A to `mcp.*` with `server = a2a:<route>`**: rejected (above).
- **A dedicated receiver table for agentgateway now**: would fix the tool hashes, server name and failures, but the receiver is outside this story (another change works there); written as follow-ups with the exact rule, pinned by the fixture tests.

## Open questions

- Receiver follow-ups (coordinator): (1) for spans of scope `agentgateway`, ignore child spans with `agentgateway.outbound.kind` when looking for wrappers, so the request span (with the content hashes) is recorded; (2) take the tool `server` from `mcp.target`; (3) mark tool calls failed when `mcp.error.code` is set or the result attribute has `"isError":true`, and model calls failed on `http.status`/`http.response.status_code` ≥ 500 for 1.4/1.5; (4) once `agent.handoff` is allowed, map A2A spans to it, and drop the A2A exclusion from the tracing filter.
- Should the receiver accept content already reduced to SHA-256 by the producer (a `*_sha256` attribute convention), so that agentgateway can hash with `sha256.encode` and no content leaves it?
- Should agentgateway mark failed MCP tool calls on its span (status or `error.type`)? A question for the agentgateway maintainers (phase 4).
- Phase 4 (community): one discussion in agentgateway's channels (Discord, GitHub discussions), no individual messages.
