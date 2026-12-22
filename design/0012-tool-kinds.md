# 0012 — Declared tool calls: `tool.call` and `tool.result`

- Status: Draft
- Authors: The Undenia Authors
- Discussion: user story #113; open questions of designs [0004](0004-langchain-connector.md), [0006](0006-openai-agents-connector.md), [0007](0007-openclaw-connector.md), [0008](0008-hermes-connector.md), [0009](0009-opencode-connector.md), [0010](0010-goose-connector.md), [0011](0011-openhands-connector.md), and of designs 0005 (CrewAI, #97), 0014 (LlamaIndex, #132) and 0015 (Google ADK, #131), which are still in review

## Summary

Add two event kinds to SPEC §6, `tool.call` and `tool.result`, for tools that run inside the agent's own process or runtime. That covers Python and TypeScript functions, shell commands, file edits, browser actions and agents called as tools. Today every connector records them as `mcp.call` / `mcp.result` with a made-up server, `server: "<tool>:local"`. The new kinds carry the same hashes (`args_sha256`, `result_sha256`). They add a small set of standard members (`is_error`, `error`, `tool_type`, `toolset`, `tool_call_id`, `args_form`, `result_form`) and drop `server`. They are **declared** kinds, like `llm.*`, `mcp.*` and `approval.*`: an SDK reports them, and the sensor or `undenia-gateway` chains them, signs them and attributes them to the sending process or gateway token.

The format version stays `v: 1`: SPEC §10 already allows new kinds, and every verifier already accepts unknown kinds. Old logs that use `<tool>:local` keep verifying unchanged. What does change: the sensor and the gateway must accept the new kinds from SDKs. They also publish which declared kinds they accept, so that SDKs only send `tool.*` to a receiver that takes it. Otherwise the SDK sends the legacy `mcp.*` form, with the same hashes, so no evidence is lost on an old receiver.

## Motivation

### What the log says today

Every P1 connector, and the gateway's own OpenTelemetry receiver, records a non-MCP tool as an MCP call to a server that does not exist:

| Producer | `server` written for a non-MCP tool | Tools concerned |
| --- | --- | --- |
| SDK `trace_tool` / `traceTool` | chosen by the caller (docs suggest `<app>:local`) | decorated functions |
| LangChain / LangGraph (0004) | `langchain:local` | `@tool` functions, `ToolNode` tools, handoff tools |
| OpenAI Agents SDK (0006) | `openai-agents:local` | function tools, agents as tools |
| OpenClaw (0007) | `openclaw:local` | built-in and plugin tools |
| Hermes (0008) | `hermes:local` (+ `toolset`) | built-in toolsets |
| OpenCode (0009) | `opencode:local` | `bash`, `edit`, `read`, `webfetch`, ... |
| OpenHands (0011) | `openhands:runtime` | sandbox actions (`TerminalAction`, `FileEditorAction`, ...) |
| OTLP receiver (0002) | `<service.name>:local` | GenAI `execute_tool` spans without MCP attributes |
| CrewAI (#97), LlamaIndex (#132), Google ADK (#131), in review | `crewai:local`, `llamaindex:local`, `google-adk:local` (+ `tool_type`) | functions, query engine tools, agent tools |
| Goose hooks (#128), in review | `goose:local` | built-in developer tools |

Every one of these designs lists a dedicated kind as an open question. The convention works, but it costs something:

1. **The kind lies.** `mcp.call` says "a call to an MCP server". For `opencode:local` / `bash` the agent ran a shell command in-process: no MCP server was involved. An auditor has to know an unwritten convention (the `:local` suffix, and `openhands:runtime`, which does not even follow it) to read the log correctly.
2. **The kind is shared with observed evidence.** `undenia-gateway`'s MCP proxy writes `mcp.call` / `mcp.result` that it **observed** on the wire. A declared local tool and an observed MCP call share a kind and differ only by `data.source = "declared"`. A reader or a rule that filters on `kind = "mcp.call"` to find "what went through the MCP proxy" gets local tools as well.
3. **`server` is free text.** Nothing stops a real MCP server from being named `files:local`. In the other direction, LangChain and LlamaIndex cannot see an MCP tool's server: unless the user marks it, the tool is recorded as `langchain:local`. A reserved suffix inside a free-text field is not a sound way to tell the two apart.
4. **The extras drift.** Connectors have each invented members for the same facts: `error` (class name) in most, `status: "blocked"` (ADK strict mode), `tool_type` (OTLP, ADK), `toolset` (Hermes), `tool_call_id` (LlamaIndex), `result_missing` and `content_withheld` (OpenAI Agents). They also hash arguments differently: the raw argument string the model produced (OpenAI Agents), or the parsed object (LangChain). A reader who holds the content cannot recompute a hash without reading the connector's code.

### Who needs it

- **Auditors and consoles**: "show me every shell command this agent ran" should be a filter on one kind and one member, not a string match on `server`.
- **Rule writers**: policies on MCP traffic (`gateway/src/mcp/guard.rs`) and future alerting rules should never match in-process tools by accident.
- **Connector authors**: one documented shape and one SDK helper instead of a convention copied into ten packages.

## Design

### 1. The kinds

`tool.call` is declared when the agent starts a tool (before it runs when the framework allows it), and `tool.result` when the tool ends, failed or not. A tool that ends without a call event (the framework only reports completion) still gets a `tool.result`, as for `mcp.result` today.

**Scope.** `tool.*` is for a tool that the agent runs in its own process or its own runtime: a function, a built-in tool of the agent host, a sandbox action, a sub-agent run as a tool. A call to an MCP server stays `mcp.call` / `mcp.result` with the real server, whether declared by an SDK or observed by the gateway. A tool that the model provider runs on its side (OpenAI web search, Gemini code execution) is not observed by any connector today. It is covered by the response hash and is out of scope here (see open questions).

Members (`data`):

| Member | Kinds | Presence | Type and rules |
| --- | --- | --- | --- |
| `tool` | both | MUST | The tool's name as the agent knows it (the function name the model called, `bash`, `transfer_to_billing`). 1 to 256 bytes. |
| `call_id` | both | MUST | Ties the result to its call. 1 to 256 bytes, unique per agent for the life of the log. The framework's id when it has one (span id, run id, `tool_use_id`), else a UUID v7 made by the producer. |
| `args_sha256` | `tool.call`: MUST; `tool.result`: SHOULD | base64url SHA-256 of the arguments (see *Hashing*). Repeated on the result so that a result can be matched even when its call was lost. |
| `result_sha256` | `tool.result` | MUST | base64url SHA-256 of what the tool returned to the agent. For a tool that raised and returned nothing: the hash of the four bytes `null` (what `content_sha256(None)` gives today). |
| `is_error` | `tool.result` | MUST | `true` when the tool failed: it raised, the framework marked its output as an error, or a policy or strict mode stopped it. `false` otherwise. |
| `error` | `tool.result` | MAY | A short **label** of the failure, at most 256 bytes: an exception class name (`TimeoutError`), a constant string that the framework writes, or `blocked` when a policy or strict mode stopped the call. Never an error message, which can quote user content. |
| `tool_type` | both | MAY | What kind of tool it is, at most 64 bytes. Values from OpenTelemetry's `gen_ai.tool.type` where they fit (`function`, `extension`, `datastore`), and `shell`, `file`, `browser`, `code`, `agent` (a sub-agent run as a tool). The set is open: readers keep unknown values and do not interpret them. |
| `toolset` | both | MAY | The group the tool belongs to in the host, at most 256 bytes: Hermes toolset, OpenAI Agents `tool_namespace`, Goose extension key. |
| `tool_call_id` | both | MAY | The model's id for the function call that asked for this tool (OpenAI `call_…`, Anthropic `toolu_…`, ADK `function_call_id`), at most 256 bytes. It links the tool call to the `llm.response` that requested it. It is an opaque random id, not content. |
| `args_form`, `result_form` | as their hash | SHOULD | How the hashed bytes were formed: `text`, `json` or `bytes` (see *Hashing*). |
| `content_withheld` | both | MAY | `true` when the host withheld the content from the connector (for example `trace_include_sensitive_data=False`); the hash is then the hash of empty bytes. |
| `via` | both | SHOULD | `{"name": <host or connector>, "version": <its version>}`, as on every declared event. |

Producers MUST NOT write `server` on a `tool.*` event. Readers ignore it if they find one. Producers MUST NOT write `source`: the sensor and the gateway reserve it, as they do for every declared kind. Other members that connectors already write (`started_at`, `ended_at`, `duration_ms`, `trace_id`, `span_id`, `result_missing`, `declared_before_call`, `strict_refused`, correlation ids) stay allowed. They are kept like any unknown `data` member (§3) and are not standardised here.

Example pair, as recorded by the gateway (attributed to the token's agent; the members the gateway adds are the last four):

```json
{"kind": "tool.call", "data": {"tool": "bash", "tool_type": "shell", "call_id": "0193f4c2-8f3e-7c1a-9b2d-5e6f7a8b9c0d",
  "tool_call_id": "call_8kX2", "args_sha256": "<43 chars>", "args_form": "json",
  "via": {"name": "opencode", "version": "1.19.6"},
  "source": "declared", "declared_agent_id": "build", "declared_time": "…", "sdk": {"name": "undenia-ts", "version": "…"}}}
{"kind": "tool.result", "data": {"tool": "bash", "tool_type": "shell", "call_id": "0193f4c2-8f3e-7c1a-9b2d-5e6f7a8b9c0d",
  "args_sha256": "<43 chars>", "args_form": "json", "result_sha256": "<43 chars>", "result_form": "text",
  "is_error": true, "error": "blocked", "via": {"name": "opencode", "version": "1.19.6"}, "source": "declared", "…": "…"}}
```

### 2. Hashing

The SDKs already hash with `content_sha256` (Python) / `contentSha256` (TypeScript). The SPEC gives the rule so that anyone who holds the content can recompute it:

- `args_sha256 = base64url( SHA-256( B ) )` where `B` is:
  - `text`: the arguments as the agent received them, when they are a string (the `arguments` string of an OpenAI function call, a shell command line), as UTF-8;
  - `json`: otherwise, the RFC 8785 canonical JSON of their JSON form (floats as JCS numbers);
  - `bytes`: raw binary arguments, as is.
- `result_sha256` follows the same rule, applied to what the tool returned to the agent: its return value or `ToolMessage` content, the error text shown to the model on failure, or `null` when there is none.
- Producers SHOULD hash the form closest to the wire (`text` when the model produced a string), and record it in `args_form` / `result_form`. This is what 0006 does, and it gives a hash that the model provider's own logs can confirm. Current SDK helpers pick the form from the value's type (string → `text`, bytes → `bytes`, anything else → `json`). They will set `args_form` / `result_form` themselves.

Verifiers never recompute these hashes (they do not have the content). The hashes chain like any other member: once signed, a hash cannot change without breaking the chain.

### 3. SPEC §6 wording proposal

Replace the `mcp.*` row and add one row in the table of §6:

> | `mcp.call` / `mcp.result` | `server`, `tool`, `call_id`, `args_sha256` (call), `result_sha256` (result) — calls to an MCP server, observed by a gateway or declared by an SDK |
> | `tool.call` / `tool.result` | `tool`, `call_id`, `args_sha256` (call), `result_sha256` and `is_error` (result) — declared calls to a tool that runs in the agent's own process or runtime; see below |

Add after the table:

> `tool.call` / `tool.result`: a tool that the agent runs itself (a function, a built-in tool of the agent host, a sandbox action, a sub-agent called as a tool), declared by an SDK. A call to an MCP server MUST be recorded as `mcp.*`, not `tool.*`, and `tool.*` events MUST NOT carry `server`. `tool` and `call_id` are 1 to 256 bytes, and `call_id` is the same on the call and its result. `args_sha256` and `result_sha256` are base64url SHA-256 of the arguments and of what the tool returned to the agent: of their UTF-8 bytes when they are text, of their RFC 8785 form when they are structured, of the bytes themselves when they are binary, and of `null` when the tool returned nothing. The optional `args_form` / `result_form` (`text`, `json` or `bytes`) say which. `is_error` is `true` when the tool failed or was stopped, and the optional `error` is a label of at most 256 bytes (an exception class name, `blocked`), never a message. Optional members: `tool_type` (for example `function`, `shell`, `file`, `browser`, `agent`; at most 64 bytes, an open set), `toolset`, `tool_call_id` (the model's id of the function call), `content_withheld`.
>
> Legacy encoding: before draft 4, SDKs recorded these calls as `mcp.call` / `mcp.result` with `server` set to `<host>:local` (or `openhands:runtime`). Such events remain valid. A producer whose receiver does not accept `tool.*` (§9 capabilities) MAY still use that encoding, and then SHOULD add `local_tool: true`. Readers SHOULD treat a declared `mcp.*` event with `local_tool: true`, or with a `server` ending in `:local`, as a `tool.*` event.

Add to §9 (Transport), after the enrolment paragraph:

> **Declared kinds.** A sensor's local SDK socket (or named pipe) and a gateway's declared-events endpoint accept only the declared kinds they list. A sensor answers the line `{"v":1,"type":"hello"}` with `{"ok":true,"declared_kinds":[…]}`. A gateway answers `GET /v1/declared` (same authentication as `POST`) with `{"v":1,"declared_kinds":[…]}`. A receiver that answers with an error (an `ok:false` line, HTTP 404 or 405) predates this list and accepts `llm.*`, `mcp.*` and `approval.*` only. An SDK MUST NOT send a kind that its receiver does not list.

Add to §11 a "Changes in draft 4" list: `tool.call` / `tool.result`; the legacy encoding; declared-kind discovery.

### 4. Event format version and compatibility

- **`v` stays `1`.** §10: "Additive changes (new kinds, new optional `data` members) do not change `v`." Nothing changes in §2 to §5, §7 or §8: the same JCS, entry hash, checkpoints and anchors. The Protobuf transport carries events as opaque JCS bytes (`EventEnvelope.event_jcs`), so `proto/` does not change either. The SPEC moves from Draft 3 to Draft 4.
- **Old logs still verify**, byte for byte: nothing is reinterpreted, and `mcp.*` with `<tool>:local` stays valid forever (the chain makes rewriting impossible anyway).

| Combination | Result |
| --- | --- |
| New verifier, old log (`<tool>:local`) | Verifies as before. |
| Old verifier, new log (`tool.*`) | Verifies: §6 already requires verifiers to accept unknown kinds (`Kind::Other` in `undenia-format`; the Python verifier only looks at `sensor.gap` and `sensor.key_rotated`). Tested by the new vector below on both. |
| New SDK, old sensor or gateway | The SDK sees that the receiver does not list `tool.*` and sends the legacy form. Same hashes, plus `local_tool: true`. |
| Old SDK, new sensor or gateway | The old SDK keeps sending `mcp.*` with `<tool>:local`; the new receiver accepts it unchanged. |
| Old console or UI, new log | `ui/src/events/describe.ts` falls into `default`: the event is listed with its kind, without a summary line. |

### 5. Why the SDK must know before it sends

Trying `tool.*` and falling back on a refusal is **not** safe with the current receivers. Checked in the code:

- **Socket and named pipe** (`UnixSocketTransport`, `NamedPipeTransport` in `sdks/python/src/undenia/client.py`, the same in TypeScript): the SDK writes the lines and closes, and never reads the sensor's answers. An old sensor answers `{"ok":false,"error":"kind not allowed from SDKs"}` (`sensor/core/src/sdk.rs`) to nobody. The event is lost and nothing is counted.
- **Gateway** (`gateway/src/declared.rs`): `parse_batch` fails on the first event with a disallowed kind, and the whole request gets HTTP 400. The SDK treats 400 as non-retryable, so **every** event of that batch is dropped (counted in `dropped_after_retries`), `llm.*` included.

The SDK therefore learns what the receiver accepts **before** it sends a new kind:

- **Gateway: `GET /v1/declared`.** It uses the same path as `POST /v1/declared`, behind the same token. The path matters: the agent listener's fallback forwards unknown paths to the model provider (`.fallback(crate::llm::handle)` in `gateway/src/server.rs`), so a new path such as `GET /v1/capabilities` sent to an old gateway would be forwarded to the provider. On an existing path with a method that has no handler, axum 0.8 answers 405 and does not call the router's fallback. So an old gateway answers 405, which means legacy, and the request never leaves the gateway. A new gateway answers `200 {"v":1,"declared_kinds":["approval.decided","approval.requested","llm.request","llm.response","mcp.call","mcp.result","tool.call","tool.result"]}`.
- **Sensor: a `hello` line.** The SDK connects, writes `{"v":1,"type":"hello"}`, and reads one answer line (timeout 1 s). An old sensor answers `{"ok":false,"error":"unsupported envelope (expected v 1, type declared)"}`, which means legacy. A new one answers `{"ok":true,"declared_kinds":[…]}`. Nothing is recorded in either case. The line counts against the connection's rate limit like any other.
- **SDK behaviour.** The SDK probes once, in its background thread, before it delivers the first batch that holds a `tool.*` event. It caches the answer for 10 minutes and probes again after a transport error, because the receiver may have been upgraded. While a probe is pending, the events wait in the bounded queue, as they wait for a slow transport today. A probe that fails or times out counts as legacy. `UNDENIA_TOOL_KINDS=auto|on|off` (default `auto`) overrides the probe, for tests and for receivers behind proxies that strip the answer. Strict modes (`Client.send_now()`) use the same cached answer, and probe synchronously when there is none.
- **Legacy downgrade.** The SDK rewrites the event at delivery time: `tool.call` → `mcp.call` and `tool.result` → `mcp.result`. It adds `server` (the connector's legacy label, `langchain:local`, `openhands:runtime`…, passed to the helper; default `<via.name>:local`) and `local_tool: true`, and keeps every other member and both hashes. The result is today's event plus one member. A reader of a mixed fleet loses nothing.

### 6. Verifier behaviour

- **No change to integrity checks, statuses, findings or exit codes.** `undenia-verify`, `undenia-verify-py` and the WebAssembly verifier already verify unknown kinds like any other event. A verifier checks that the log is authentic and complete. It does not judge what a declared event means.
- `undenia-format` adds `ToolCall => "tool.call"` and `ToolResult => "tool.result"` to `kinds!`, so `Kind::is_known()` is true for them. The Python SDK adds the names to its kind constants.
- No finding for the legacy encoding. Flagging `<tool>:local` would turn every existing log into a warning, and it says nothing about tampering.
- **Vectors** (`spec/vectors/`, generated by `spec/rust/tests/support/mod.rs`): `valid-tool-kinds.jsonl` is one sensor with `llm.request`, a `tool.call` / `tool.result` pair, a failed pair (`is_error: true`, `error: "blocked"`), a legacy `mcp.call` / `mcp.result` pair with `server: "app:local"` and `local_tool: true`, an observed `mcp.call`, and a checkpoint. Expected result: `intact` with and without keys, in every implementation. `sdks/fixtures/declared.json` gets the SDK envelopes of the same events and the `content_sha256` of each argument form, so that the Python and TypeScript helpers produce identical bytes.

### 7. Sensor and gateway allow-lists

- `sensor/core/src/sdk.rs` and `gateway/src/declared.rs` keep `ALLOWED_PREFIXES = ["llm.", "mcp.", "approval."]` and add **exact** names: `ALLOWED_KINDS = ["tool.call", "tool.result"]`. A new family is accepted kind by kind, not by prefix: `tool.anything` is still refused, and each later kind (design 0013) goes through the same review. The Windows named pipe and the macOS socket share `sensor-core`, so the change is made once.
- The same sanitising applies (string truncation, depth limit, floats to strings, reserved `source` and `declared_*`). As for `mcp.*` today, the receivers do not check the members of a declared event: it is a claim, and a missing `call_id` makes a poor claim but not a forged one. Whether to check minimum members at ingestion is left as an open question.
- Both receivers implement the discovery above. The list they return is built from the same constants, so it cannot drift from what they accept.
- **Gateway OTLP receiver** (`gateway/src/otlp/mapping.rs`): an `execute_tool` span without MCP attributes becomes `tool.call` / `tool.result`, with `tool_type` from `gen_ai.tool.type`. It no longer becomes `mcp.*` with `<service.name>:local`. The receiver is part of the gateway, so no discovery is needed. `otlp.legacy_tool_kinds: true` keeps the old mapping for one minor release, for consoles that have not been updated.
- **Gateway MCP proxy**: unchanged. It records only what it observes, as `mcp.*`.

### 8. SDK helpers

Python (`undenia.client.Client`), mirrored in TypeScript (`@undenia/sdk`, camelCase):

```python
client.tool_call(*, tool, call_id, args, tool_type=None, toolset=None,
                 tool_call_id=None, legacy_server=None, extra=None) -> bool
client.tool_result(*, tool, call_id, args, result, is_error=False, error=None,
                   tool_type=None, toolset=None, tool_call_id=None,
                   legacy_server=None, extra=None) -> bool
client.supports_kind("tool.call") -> bool | None   # None while unknown
```

- They hash with `content_sha256`, set `args_form` / `result_form`, and queue (`emit`). `send_now` variants follow the existing pattern for strict modes.
- `legacy_server` is what the downgrade writes as `server` (default `<via.name>:local`, else `<sdk name>:local`).
- `trace_tool(client, *, server=None, tool=None, tool_type="function")`: without `server`, or with a `server` ending in `:local`, it declares `tool.*` (and uses that `server` as `legacy_server`). With any other `server`, the caller says it is an MCP server, and it keeps declaring `mcp.*`. Existing callers that pass `server="myapp:local"` therefore move to `tool.*` with no code change, and fall back on old receivers.
- `error` is filled with the exception's class name by `trace_tool`, as today.

### 9. Migration from `server: <tool>:local`

Connectors replace their `mcp_call` / `mcp_result` calls for local tools with `tool_call` / `tool_result`, passing their current label as `legacy_server`. They raise their minimum SDK version to the release that has the helpers.

| Connector | `legacy_server` | `tool_type` | `toolset` / extras |
| --- | --- | --- | --- |
| LangChain / LangGraph (py, js) | `langchain:local` | `function`; `agent` for handoff tools (`__handoff_destination` metadata) | — |
| OpenAI Agents SDK (py, js) | `openai-agents:local` | `function`; `agent` for agents as tools | `tool_namespace` → `toolset` |
| OpenClaw | `openclaw:local` | `function`, `shell` for `exec` | plugin id → `toolset` |
| Hermes | `hermes:local` | from the toolset (for example `file` → `file`, the terminal toolset → `shell`) | Hermes toolset (already written) |
| OpenCode | `opencode:local` | `bash` → `shell`, `edit`/`write`/`read` → `file`, `webfetch` → `browser`, else `function` | — |
| OpenHands | `openhands:runtime` | `TerminalAction` → `shell`, `FileEditorAction` → `file`, browser tools → `browser`, else `function` | — |
| CrewAI, LlamaIndex, Google ADK (when merged) | `crewai:local`, `llamaindex:local`, `google-adk:local` | `function`; `agent` for delegation / `AgentTool` | ADK's class name moves from `tool_type` to `tool_class` |
| Goose hooks (when merged) | `goose:local` | from the tool (`developer__shell` → `shell`) | extension key → `toolset` |
| OTLP receiver | n/a (in the gateway) | `gen_ai.tool.type` | — |

Readers (UI, community server views, docs) get one rule. A non-MCP tool call is any of:

- a `tool.call`;
- a declared `mcp.call` with `local_tool: true`;
- a declared `mcp.call` whose `server` ends in `:local` or is `openhands:runtime`.

`ui/src/events/describe.ts` shows all three as "Tool: `<tool>`", and shows the first two kinds of `mcp.*` as "MCP: `<server>` / `<tool>`" only when neither condition holds.

The `:local` encoding is **deprecated, not removed**: it stays valid in format version 1, the SDK keeps producing it for old receivers, and no reader may reject it.

### 10. Rollout plan

The order matters: receivers first, then SDKs, then connectors. With discovery, any mix of versions is safe at any point, so no step blocks another.

| Step | Content | Size | Acceptance criteria of #113 covered |
| --- | --- | --- | --- |
| 1 | This design, accepted by a maintainer | — | Design approved |
| 2 | SPEC Draft 4 (§6, §9, §11), `undenia-format` kinds, `valid-tool-kinds.jsonl` and `expected.json`, SDK fixtures, Python verifier constant, `docs/…/reference/evidence-format.md` (en, fr, es) | 1 PR | Vectors pass in every implementation; old logs with `<tool>:local` still verify (existing vectors unchanged) |
| 3 | Sensor and gateway: exact allow-list, `hello` line, `GET /v1/declared`, OTLP mapping with `otlp.legacy_tool_kinds`; released as minor versions | 1 PR | — |
| 4 | Python and TypeScript SDKs: helpers, probe, cache, downgrade, `UNDENIA_TOOL_KINDS`, `trace_tool`; tests against a fake old receiver (405 / `ok:false`) and a fake new one, and a property test that the downgraded event equals today's event plus `local_tool` | 1 PR, SDK minor releases | — |
| 5 | Connectors switch, one PR each: LangChain, OpenAI Agents, OpenClaw, Hermes, OpenCode, OpenHands; CrewAI, LlamaIndex, ADK and Goose hooks once merged. Each end-to-end test runs against the gateway built from the PR (expects `tool.*`) and against the previous released gateway (expects `mcp.*` + `local_tool`) | ~10 small PRs | Connectors emit `tool.*` against a supporting server and fall back otherwise |
| 6 | UI timeline (`describe.ts`, i18n), connector docs pages, CHANGELOGs | 1 PR | — |

## Security considerations

- **Trust model unchanged.** `tool.*` events are declared: the sensor or the gateway chains and signs them, attributes them to the sending process or gateway token, keeps the claimed agent as `data.declared_agent_id` and sets `source: "declared"`. A connector could still call an MCP tool a local tool or the reverse, exactly as it could choose any `server` today. The only `mcp.*` events that are not claims remain the ones the gateway's proxy observed, and the new kind makes that boundary easier to see.
- **No new content leaves the process.** Only hashes, a tool name (already sent today), a label-only `error`, and `tool_call_id`, an opaque random id from the provider. Hashes are unsalted, so a low-entropy argument (`{"confirm": true}`) can be confirmed by guessing. That is true of `mcp.*` today and is not made worse.
- **Discovery.** `GET /v1/declared` is behind the agent token and reveals only the list of kinds. The `hello` line is never recorded, and it is rate limited with the other lines of the connection. Someone able to tamper with the answer (a local process impersonating the sensor socket, a TLS-terminating proxy) could force the legacy encoding. That loses nothing: the legacy event carries the same hashes. Such an attacker can already drop events altogether.
- **Exact names instead of a `tool.` prefix**: each new declared kind needs a code change in the receivers, so an SDK cannot invent kinds that land in signed evidence.

## Alternatives

- **Write the `<tool>:local` convention into the SPEC and stop there.** No migration at all. But it keeps the misleading kind, the shared kind with observed MCP traffic, and a reserved suffix in a free-text field (problems 1 to 3). Rejected. Its useful part survives as the documented legacy encoding.
- **`mcp.*` with a new member (`transport: "local"`).** Same objections, and every existing reader that filters on `mcp.call` keeps picking up local tools.
- **One event per tool call (`tool.exec` with both hashes).** Half the events. But strict modes need the call recorded **before** the tool runs (0004, 0015, OpenCode's `tool.execute.before`), long-running tools would show nothing until they end, and the pair mirrors `llm.*` and `mcp.*`. Rejected.
- **Accept the `tool.` prefix.** Simpler code, but any `tool.*` kind an SDK invents would be signed into evidence. Rejected for exact names.
- **A generic `declared.<anything>` kind.** No schema, so readers could rely on nothing. Rejected.
- **Bump `v` to 2.** Not needed (§10), and every verifier and stored log would have to handle two versions. Rejected.
- **Try `tool.*` and fall back on refusal.** Unsafe with the current transports (silent loss on sockets, whole-batch loss on the gateway; see §5). Rejected.
- **Compare version numbers** (the SDK reads the receiver's version and knows which release added `tool.*`). It needs a version endpoint anyway, and it breaks with forks, backports and the community server. A list of accepted kinds is direct. Rejected.
- **Let new receivers rewrite legacy `mcp.*` + `:local` into `tool.*`.** It would upgrade old SDKs for free, but the receiver would change what the application declared. Signed evidence must record the claim as made. Rejected.
- **Names**: `function.call` (too narrow for shell and browser actions), `tool.invoked` / `tool.completed` (breaks the `*.call` / `*.result` pattern of `mcp.*`). `tool.call` / `tool.result` was kept.

## Open questions

- Should the receivers check minimum members at ingestion (`tool`, `call_id`, `args_sha256`; `result_sha256` and `is_error` on results) and refuse malformed declared events? It would be the first per-kind validation for declared events.
- Should `tool_type` be a closed list in the SPEC? This design keeps it open, with suggested values.
- Is `tool_call_id` acceptable in clear? 0006 chose not to record it. It is a random provider id, but it is also a join key with the provider's logs, which is the point.
- Provider-side tools (web search, code interpreter): should the connectors that parse the response declare them as `tool.*` with `tool_type: "hosted"`, or leave them inside `llm.response`?
- How long should `otlp.legacy_tool_kinds` exist: one minor release, or until format version 2?
