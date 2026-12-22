# 0007 — OpenClaw connector

- Status: Draft
- Authors: The Undenia Authors
- Discussion: #104 (user story #56, connector roadmap RFC #19)

## Summary

`@undenia/openclaw` is a native [OpenClaw](https://github.com/openclaw/openclaw) plugin (id `undenia`) written in TypeScript on top of `@undenia/sdk/node`. It registers typed plugin hooks with `api.on(...)` and turns every model attempt and every tool call of an OpenClaw agent into Undenia **declared** events: `llm.request` / `llm.response` and `mcp.call` / `mcp.result` (SPEC §6). The events go to the local sensor or to `undenia-gateway`, which chain and sign them. An optional strict mode blocks a tool call when its `mcp.call` cannot be recorded in time. The plugin is published on npm and prepared for ClawHub.

## Motivation

OpenClaw agents run shell commands, edit files and call MCP servers with the rights of the user who runs them. Teams need to prove afterwards what an agent did, when, for which agent and with which inputs and outputs. Signed audit plugins for OpenClaw already exist, which shows the need; Undenia adds an independent signer (the sensor or the gateway, never the agent host), independent verifiers and a platform to keep the evidence.

## Design

### Versions investigated

| Version | Why | Node.js |
| --- | --- | --- |
| 2026.12.17 | `latest` dist-tag on 2026-12-22, the version the plugin is built against (`openclaw.build.openclawVersion`) | ≥ 24.16 |
| 2026.11.1 | first release of the oldest month OpenClaw still supports (`extended-stable` = 2026.11.x, "trailing supported-month" channel) | ≥ 24.16 |

The plugin declares `openclaw.compat.pluginApi` and `openclaw.install.minHostVersion` `>=2026.11.1`; a 2026.11.1 host was checked to refuse a higher floor ("plugin requires plugin API >=…, skipping discovery"), so the floor is enforced by OpenClaw itself. Every field the connector reads was checked against both versions: the type declarations (`dist/config-contracts-*.d.ts`), the bundled docs (`docs/plugins/hooks/*.md`, `docs/plugins/manifest*.md`) and real runs.

Real payloads were captured with a capture plugin (`integrations/openclaw/scripts/capture-plugin/`) during `openclaw agent exec` runs against a fake OpenAI-compatible provider, for both versions: a model attempt with a tool call (the provider stream is always used: OpenClaw requests `stream: true` with `stream_options.include_usage` for `openai-completions`), a failing provider (HTTP 500, retried by OpenClaw), and a failing tool (file not found). They are stored with every piece of content replaced by a unique marker (`scripts/scrub-fixtures.mjs`) in `test/fixtures/`.

### Hooks and mapping

| OpenClaw hook (kind) | Undenia event | When |
| --- | --- | --- |
| `llm_input` (observe) | `llm.request` | a model attempt starts (system prompt, prompt and history are final) |
| `llm_output` (observe) | `llm.response` | the attempt ends, successfully or not |
| `model_call_ended` (observe) | none; counted as `provider_calls` on the next `llm.response` | each provider request of the attempt |
| `before_tool_call` (modify / gate) | `mcp.call` | before the tool runs; strict mode may block |
| `after_tool_call` (observe) | `mcp.result` | after the tool ran |
| `gateway_stop`, `api.lifecycle.onDispose`, process `beforeExit` | none | flush and close |

`llm_input` / `llm_output` fire once per **model attempt**, not per HTTP request: an attempt that calls tools makes several provider requests (two in the captured run, before and after the tool call), each announced by `model_call_started` / `model_call_ended`, which carry metadata only. OpenClaw retries a failed attempt as a new attempt with the same run id: each retry gets its own pair. The plugin pairs request and response with `request_id = <runId>:<n>`, `n` counting `llm_input` per run (bounded map of 4,096 runs).

`llm.request`:

| `data` member | Source |
| --- | --- |
| `provider`, `model` | event `provider` / `model`, else context `modelProviderId` / `modelId`, else `"unknown"` |
| `request_id` | `<runId>:<attempt>` (a UUIDv7 when OpenClaw gives no run id) |
| `body_sha256` | SHA-256 of the JCS form of `{"systemPrompt", "prompt", "historyMessages"}` (missing members as `null` / `[]`) |
| `tokens_in`, `tokens_out` | `0` (known only at the end) |
| `images`, `tools_offered` | `imagesCount`; number of tool definitions offered to the model. The definitions themselves are not hashed: they are large (about 290 KB with the default tools) and not conversation content. |

`llm.response`:

| `data` member | Source |
| --- | --- |
| `provider`, `model`, `request_id` | as above (falls back to `lastAssistant.provider` / `model`) |
| `body_sha256` | SHA-256 of the JCS form of `{"assistantTexts", "lastAssistant"}` |
| `tokens_in`, `tokens_out`, `tokens_cache_read`, `tokens_cache_write` | `usage.input`, `usage.output`, `usage.cacheRead`, `usage.cacheWrite` of the event, else of `lastAssistant.usage` |
| `provider_calls` | number of `model_call_ended` of the run since its last `llm_input` |
| `harness`, `stop_reason`, `response_id` | `harnessId`; `lastAssistant.stopReason`; `lastAssistant.responseId` (the provider's id) |
| `error`, `error_code` | when `stopReason` is `"error"` (or an error type or code is present): `lastAssistant.errorType` (else `"model_error"`) and `errorCode` cut to 32 bytes; `tokens_out` is then 0. Never `errorMessage` or `errorBody`: they can quote content. |

`mcp.call` / `mcp.result`:

| `data` member | Source |
| --- | --- |
| `server`, `tool` | OpenClaw exposes the tools of a configured MCP server as `<server>__<tool>`. When the prefix is a server of the host config (`mcp.servers`), `server` is that name and `tool` the rest. Every other tool (built-in tools such as `read`, `write`, `exec`, plugin tools) is `server: "openclaw:local"`, `tool: <toolName>`. |
| `call_id` | `toolCallId` of the event (else of the context, else a UUIDv7) |
| `args_sha256` | `mcp.call`: SHA-256 of `params` as the model proposed them. `mcp.result`: of `params` as they ran, after any rewrite by another plugin's `before_tool_call`. Comparing both shows a rewrite. |
| `result_sha256` | SHA-256 of `result`; when OpenClaw gives no result, `result_missing: true` and the hash of empty bytes |
| `duration_ms`, `tool_kind` | `durationMs`; `toolKind` (`code_mode_exec`) |
| `error`, `error_sha256` | when `error` is present: `"tool_error"` and the SHA-256 of the message. OpenClaw documents that `result` and `error` are both optional and that their absence is not proof of success, so the plugin records what it got and never infers success. |

Common members: `run_id`, `session_id` (OpenClaw's run and session UUIDs), `trigger` (`user`, `cron`, `heartbeat`...), `via: {"name": "openclaw", "version": api.runtime.version}`, and `connector_dropped` when events were lost earlier. Never `source` (reserved by the sensor and the gateway), never `sessionKey` (it can hold a phone number or a channel id), sender, channel, account, workspace path or requester.

**Settle — tools that are not MCP calls.** Built-in and plugin tools are declared as `mcp.call` / `mcp.result` with `server = "openclaw:local"`, as the SDK's `traceTool` already does for local functions. A dedicated `tool.*` kind would be clearer but needs a SPEC change first (the sensor and the gateway accept only `llm.*`, `mcp.*` and `approval.*` from SDKs); it is listed under open questions.

### Agent identity

The sensor and the gateway attribute every declared event to the sending process (sensor) or to the gateway token (gateway), and keep the claimed agent id as `data.declared_agent_id`. The plugin claims, in order: the configured `agentId` (or `UNDENIA_OPENCLAW_AGENT_ID`), the OpenClaw agent id of the hook context (`ctx.agentId`, `main` by default), the session id, then `openclaw`. Ids are cut to 256 bytes. One SDK `Client` is kept per claimed agent (at most 64, least recently used flushed and closed), all sharing one transport.

### Runtime modes and hooks

**Settle — which runtime modes fire which hooks.** Verified in the 2026.11.1 and 2026.12.17 sources and docs:

| Runtime | `llm_input` / `llm_output` | `before_tool_call` | `after_tool_call` |
| --- | --- | --- | --- |
| Embedded (default; `openclaw agent exec`; `openclaw agent --local`; Gateway turns) | yes (checked by the integration tests) | yes | yes |
| CLI backends (`claude-cli`, Gemini CLI...: "delegated" runtimes) | yes (`cli-runner` calls `runAgentHarnessLlmInputHook` / `…OutputHook`) | yes, also for native Claude tools | yes, except native tools of nested `Agent` / `Workflow` descendants (documented gap) |
| Codex app-server harness | through the harness relay | relayed native tools, with narrower rewrite rules | relayed |
| Incognito sessions | no (by design) | yes | yes |

The user story repeats an older statement of OpenClaw's documentation: plugin hooks do not fire when a model runs on the delegated Claude CLI runtime. It no longer holds for the versions supported here, but the limitation stays documented: wherever a runtime does not emit a hook, nothing is recorded for it, and the remedy is to route model traffic through `undenia-gateway`, which observes it independently. An `mcp.call` without `mcp.result` is documented as "declared, not reported as run".

`llm_input`, `llm_output` and the other conversation hooks need conversation access for non-bundled plugins. The manifest declares `contracts.conversationAccess: ["read"]`, so the access is part of the capability review at install; a plugin loaded from `plugins.load.paths` needs `plugins.entries.undenia.hooks.allowConversationAccess: true`. Without it, OpenClaw drops the model-hook registrations and the tool hooks still work (integration test).

OpenClaw may register a plugin more than once (a `discovery` pass and the runtime pass; in `agent exec` 2026.12.17 the events reach the `discovery` registration). The plugin therefore registers its hooks in every pass and starts nothing until the first event arrives (the `beforeExit` flush is installed lazily).

### Strict mode

**Strict mode note (#108).** The plugin no longer builds envelopes: strict declarations go through `Client.sendNow()` of the agent's SDK client, which shares its encoder with `emit()`, aborts the transport when `strictTimeoutMs` expires, and counts the outcome in the client's counters (`sent`, `rejected`, `droppedAfterRetries`), which `connector_dropped` already sums.

**Settle — strict mode and the ordering of `before_tool_call`.** OpenClaw runs, in order: bundled trusted tool policies, installed-plugin trusted tool policies (`api.registerTrustedToolPolicy`, which needs `contracts.trustedToolPolicies` and an explicit enable), then ordinary `before_tool_call` handlers by decreasing priority. `block: true` is terminal; `requireApproval` from one handler does not stop later handlers from blocking; each handler receives an isolated copy of the original parameters.

The plugin registers an **ordinary** handler with priority `-10000`, so it runs last:

- a call blocked by a trusted policy or by another plugin is never declared (it never ran);
- a call that other gates let through is declared; in strict mode the plugin is the last gate before the call runs, and blocks it if the declaration is not accepted;
- the trusted tier was not used: it is meant for host policy, needs extra install-time contracts, and would declare calls that a later ordinary hook still blocks.

In strict mode the handler sends the `mcp.call` at once with the SDK's `Client.sendNow()` (one attempt, no queue; `@undenia/sdk` 0.2.0, #108) and waits at most `strictTimeoutMs` (default 2,000 ms, at most 14,000 ms). If the transport does not accept it in time, the handler returns `{ block: true, blockReason }` and queues an `mcp.result` with `error: "blocked_by_undenia_strict_mode"`, which reaches Undenia if it comes back. OpenClaw's default budget for `before_tool_call` is 15 s and an error or timeout there blocks the call, so strict mode stays fail-closed even if an operator lowers the budget in `hooks.timeouts`. The plugin asks for `strictTimeoutMs + 1000`. If the plugin cannot build a transport at all (bad endpoint), strict mode registers a handler that blocks every tool call.

A declaration accepted by the sensor or the gateway is the same promise as `undenia-gateway`'s fail-closed mode. A call can still be declared and then not run (a later approval is denied), which shows as an `mcp.call` without `mcp.result`. Strict mode covers tool calls only: `llm_input` and `llm_output` are observation hooks. OpenClaw has a gate before model submission (`before_agent_run`) but not on every runner, and blocking a whole turn because evidence is late is a larger product decision; model calls that must not happen unrecorded go through `undenia-gateway`.

Latency (`pnpm bench`, Node.js 24, local Unix socket, shared 2 vCPU machine, 1,000 calls): default mode, both tool handlers, p50 0.06 ms / p99 2.5 ms; strict mode, `before_tool_call` with the declaration accepted, p50 0.08 ms / p99 1.6 ms.

### Failure behaviour

Default mode is the SDK's: `emit` only enqueues; the queue is bounded per agent (default 1,000); a full queue drops the newest event and counts it; batches are sent in the background with timeouts and bounded retries. Every handler catches its own errors: nothing raised inside the connector reaches OpenClaw; errors are counted, logged as plugin warnings and passed to the internal `onError`. Hook payloads are never mutated. Values that are not JSON (cycles, functions, class instances, getters that throw, `NaN`) are normalised before hashing instead of failing. The number of events the process could not send is chained in each following event as `connector_dropped`.

A one-shot `openclaw agent exec` exits soon after the run: the plugin starts sending at the end of each model attempt (`llm_output`), and flushes on the process `beforeExit` event, on `gateway_stop` and on plugin disposal.

### Configuration

`plugins.entries.undenia.config`, validated by OpenClaw against the manifest's `configSchema` before the plugin loads, and again by the plugin (same schema, unit-tested): `endpoint`, `token`, `strict`, `strictTimeoutMs`, `agentId`, `recordModelCalls`, `recordToolCalls`, `queueSize`, `timeoutMs`. Environment fallbacks: `UNDENIA_ENDPOINT`, `UNDENIA_TOKEN`, `UNDENIA_OPENCLAW_STRICT`, `UNDENIA_OPENCLAW_AGENT_ID`, plus the SDK's `UNDENIA_CA_FILE`, `UNDENIA_CLIENT_CERT`, `UNDENIA_CLIENT_KEY`. An invalid configuration records nothing and logs why.

### Packaging

- npm `@undenia/openclaw`, ESM, Node.js ≥ 24.16 (OpenClaw's own floor), one runtime dependency: `@undenia/sdk`. In the repository the SDK is linked (`pnpm.overrides`, `link:../../sdks/typescript`); the published package depends on `@undenia/sdk` `^0.1.0` from npm.
- `openclaw` is **not** a dependency: the host provides `openclaw/plugin-sdk/plugin-entry` at load time (the plugin ships a minimal type declaration for it), and OpenClaw's own dependency tree (≈ 360 packages, 365 MB) stays out of the lock file. CI installs OpenClaw separately with `--ignore-scripts`.
- `package.json#openclaw`: `extensions: ["./dist/index.js"]`, `compat.pluginApi` and `install.minHostVersion` `>=2026.11.1`, `install.npmSpec` and `install.clawhubSpec`, `build.openclawVersion`, `release.publishToClawHub`.
- ClawHub: `clawhub package validate` passes (Plugin Inspector: 0 breakages, 0 warnings) and `clawhub package publish --dry-run` resolves `@undenia/openclaw` 0.1.0, family `code-plugin`. A manually dispatched workflow calls ClawHub's reusable `package-publish` workflow (pinned by SHA) with `source_path: integrations/openclaw`, dry run by default. The first publish and the trusted-publisher setup need a maintainer account.
- npm: `release-integration-openclaw.yml` on tags `integration-openclaw-v*`, trusted publishing with provenance, the publish job only holding `id-token: write`.

## Security considerations

- No new signer and no format change: existing declared kinds only. The plugin never signs; the sensor or the gateway do.
- Confidentiality: prompts, histories, answers, tool arguments, results and error messages are hashed in the OpenClaw process. A property test feeds random content through every hook and asserts that none of it appears in any byte sent; the fixtures test does the same with real captured payloads, and the end-to-end test checks the gateway's export.
- Hashes of short or guessable content can be brute-forced; this is true of every declared event and is repeated in the documentation.
- The plugin runs inside the OpenClaw Gateway process with that process's rights, like every native plugin. It asks for conversation read access because the model hooks require it; it does not request prompt modification, model-request rewriting or trusted tool policies.
- Identity: the claimed agent comes from OpenClaw's own context (`agentId`), never from message content. The session key, which can identify a person, is not copied.
- Trust: someone who controls the OpenClaw host can omit calls or invent declared events, but cannot change or remove events already chained. The documentation recommends `undenia-gateway` on the model path for evidence signed by construction.
- Supply chain: OpenClaw is not in the lock file; CI installs exact versions with `--ignore-scripts`. The release workflow publishes a tarball built in a job without OIDC.

## Alternatives

- **OpenTelemetry export of OpenClaw (`diagnostics-otel`)**: spans can carry content and give no strict mode; kept for a later generic OTel receiver.
- **Trusted tool policy for strict mode**: runs earlier than every ordinary hook, but needs extra install contracts and would declare calls that later hooks block (see above).
- **One event pair per provider request (`model_call_started` / `model_call_ended`)**: these hooks carry no content, so the events could not carry the body hashes SPEC §6 asks for. They are used to count requests instead; `undenia-gateway` records each request when it is on the path.
- **Depending on OpenClaw's type declarations**: they are huge and change every week; structural types for the few fields read, checked against two versions and real payloads, are sturdier.

## Validation

- Unit tests replay the captured payloads of both versions; a property test (fast-check) and failure-isolation tests (Undenia down, hanging, full queue, odd payloads, throwing callbacks) cover the guarantees; coverage ≥ 90 % (≈ 99 % lines).
- Integration tests run the plugin in a real OpenClaw (`openclaw agent exec`, embedded runtime, headless) against a fake OpenAI-compatible provider and a fake sensor: a turn with a tool call, a failing provider, Undenia down in default mode (the turn and the tool are unaffected), strict mode with Undenia up (the `write` tool runs) and down (the file is not written and the model receives the block reason), and no conversation access. They pass on 2026.11.1 and 2026.12.17.
- `integrations/openclaw/e2e/run.py` routes OpenClaw's model calls through `undenia-gateway` and the declared events to the same gateway behind TLS; the export verifies as intact with `undenia-verify` and `undenia-verify-py`, holds the gateway's observed `llm.*` events and the plugin's declared events attributed to the gateway token with `declared_agent_id = main`, and contains no prompt, answer, file content, provider key or token. Strict mode blocks the tool when the endpoint is down.

## Open questions

- Should non-MCP tools get a dedicated `tool.call` / `tool.result` kind? Needs a SPEC change (sensor, gateway, verifiers).
- Should strict mode also gate model turns with `before_agent_run` where the runner supports it?
- Should human approvals requested by other plugins (`requireApproval`) be declared as `approval.*`? OpenClaw does not expose other plugins' approval outcomes to this plugin today.
