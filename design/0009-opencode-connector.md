# 0009 — OpenCode connector

- Status: Draft
- Authors: The Undenia Authors
- Discussion: pull request for #58 (connector shortlist: RFC #19)

## Summary

`opencode-undenia` is an npm package that plugs into [OpenCode](https://github.com/anomalyco/opencode) through its plugin interface (`@opencode-ai/plugin`) and turns every tool call of the coding agent (shell, file reads and edits, MCP tools, custom tools, subagents) into Undenia **declared** events `mcp.call` / `mcp.result`, and every permission prompt into `approval.requested` / `approval.decided` (SPEC §6). The events go to the local sensor or to `undenia-gateway` through the TypeScript SDK (`@undenia/sdk/node`), after every argument and output has been reduced to SHA-256. Model calls are recorded by `undenia-gateway` when OpenCode's provider points at it. The plugin never signs anything.

## Motivation

OpenCode is the most used open-source coding agent, and it runs shell commands and edits files on developers' machines. Teams that let it act on their code want to show afterwards what it ran, on whose behalf, with which inputs and outputs (by hash), without changing how developers work. A few lines of `opencode.json` are enough.

## Versions

- Tested: OpenCode **1.19.6** (latest release on npm on 22 December 2026; `@opencode-ai/plugin` 1.19.6). The fixtures were captured from it.
- Lowest supported: OpenCode **1.15.0** (15 May 2026). It is the oldest release whose plugin API has everything the connector reads (plugin options, `tool.execute.after` with `args`, `chat.message` with `sessionID`), and the integration tests pass on it unchanged. Older releases are not supported.
- CI runs the integration tests on 1.15.0, 1.19.6 and the latest release, and weekly (#58).
- OpenCode's documentation already describes a next plugin system (`@opencode/plugin`, `Plugin.define`, "OpenCode 1" plugins with a migration guide). It is not released on npm yet. The weekly canary will catch it; a port is an open question.

## Phase 0 findings (verified on 1.19.6, and on 1.15.0 by the integration tests)

Payloads were captured with a probe plugin (`test/support/probe-plugin.mjs`, `test/support/capture.mjs`) running real `opencode run --format json` sessions against a fake OpenAI-compatible provider and a fake MCP server; they are stored, content replaced by markers, in `integrations/opencode/test/fixtures/opencode-1.19.6.json`.

| Hook or event | Fires | Payload used |
| --- | --- | --- |
| `tool.execute.before` | before every tool call, built-in, custom and MCP, also in subagents | `tool`, `sessionID`, `callID`, `output.args` |
| `tool.execute.after` | after a tool call that **returned**; not called when the tool throws (missing file, permission rejected) | `output.output` (text the model sees), `output.metadata.exit`, `output.metadata.truncated`; MCP tools return `{content: [...]}` instead |
| `event` `message.part.updated` (tool part) | `pending` → `running` → `completed` or `error` | terminal state: `input`, `output` or `error`, `time.start`/`end` |
| `event` `session.created` / `session.updated` | each session, subagent sessions with `parentID` | `id`, `parentID`, `version` (OpenCode version) |
| `event` `message.updated` (user message), `chat.message`, `chat.params` | each turn | agent name (`build`, `plan`, `general`…); `chat.params` also fires for hidden agents (`title`, `summary`, `compaction`), which are ignored |
| `permission.ask` hook | **not called** by 1.19.6 | kept for older releases |
| `event` `permission.asked` / `permission.replied` | each prompt and reply | `id`, `sessionID`, `permission`, `patterns`, `metadata`, `tool.callID`; `requestID`, `reply` (`once`, `always`, `reject`) |
| `dispose` | at instance disposal (newer releases) | flush |

Model calls: `chat.params` and `chat.headers` give the model, the provider and its options (including the **provider API key**: never copied) but not the messages; the streamed answer arrives as `message.part.delta` events. The hooks do not expose the request and response bodies, so the plugin cannot produce honest `llm.request` / `llm.response` events (a `body_sha256` of something else than the body would mislead a verifier). Model calls are recorded by `undenia-gateway`, observed and signed by it.

### Settle: subagent coverage (anomalyco/opencode#5894)

Covered. The issue reported that `tool.execute.before` did not fire for subagents spawned by the `task` tool. Its last public state (stored copy of September 2026) shows maintainers unable to reproduce it, one comment saying the hooks do fire for the subagent's tools and that the `batch` tool called tools without the hooks; no fix was linked. On 1.19.6 and 1.15.0 the integration test `subagents (task tool, anomalyco/opencode#5894)` shows `tool.execute.before` and `after` firing for the subagent's `bash` call, in the child session, whose `parentID` is the build agent's session. As a safety net for any code path that skips the hooks (such as the old `batch` tool), a finished tool part whose `callID` was never seen by `tool.execute.before` is declared from the event, `mcp.call` and `mcp.result`, marked `declared_from: "event"`. Strict mode cannot block such a call; the documentation says so. (Read-only check; nothing was posted on the OpenCode repository.)

### Settle: do plugin hooks see MCP tool calls?

Yes. MCP tools go through `tool.execute.before` / `after` like built-in tools, named `<server>_<tool>` with both parts sanitized (`[^A-Za-z0-9_-]` → `_`). The `config` hook gives the configured MCP server names; the connector splits the tool name on the longest configured server name that prefixes it: `server` = the MCP server name, `tool` = the MCP tool name. Without a match the tool is declared as local.

### Settle: non-MCP tool calls

Declared as `mcp.call` / `mcp.result` with `server` = `opencode:local`, as the SDK's `traceTool` and the LiteLLM connector do. No SPEC change is needed. A dedicated `tool.*` kind would read better for shell commands, but it needs a SPEC change and gateway/sensor support first; it is listed as an open question.

## Design

### Trust model

- The plugin runs inside OpenCode, on the developer's machine: it **declares**. Its events are chained and signed by the sensor or the gateway that receives them, stay marked as declared, and are attributed to the sending process (sensor) or to the gateway token's agent (gateway). The claimed agent id is kept as `data.declared_agent_id`.
- Someone who controls the machine can disable the plugin, omit calls or invent declared events. They cannot change or remove events already chained.
- For evidence that does not depend on the laptop: model calls through `undenia-gateway` (observed, signed by construction, provider key kept off the laptop), and the local sensor, which observes the processes and files of the agent by itself. The documentation says this in plain words.

### Mapping

`mcp.call` (from `tool.execute.before`):

| `data` member | Source |
| --- | --- |
| `server` | `opencode:local`, or the MCP server name (see above) |
| `tool` | `input.tool` (MCP prefix removed) |
| `call_id` | `input.callID` |
| `args_sha256` | SHA-256 of the JCS form of `output.args` |
| `session_id` | `input.sessionID` |
| `opencode_agent` | agent of the session (`build`, `plan`, `general`…), when known |
| `parent_session_id` | parent session for subagent sessions |
| `via` | `{"name": "opencode", "version": <OpenCode version from the session info>}`; never `source` |
| `declared_before_call` | `true`, strict mode only: Undenia accepted it before the tool ran |
| `declared_from` | `"event"` when built from a tool part event (hooks bypassed) |
| `connector_dropped` | number of events this process could not send so far, when not zero |

`mcp.result` (from `tool.execute.after`, or from the tool part event when the tool failed or bypassed the hooks): the same members, plus

| `data` member | Source |
| --- | --- |
| `result_sha256` | SHA-256 of `output.output` when it is a string (the text the model receives), else of the JCS form of the hook output (MCP `{content: [...]}`); for a failed tool, SHA-256 of the error message |
| `exit_code` | `output.metadata.exit` (shell), when an integer |
| `output_truncated` | `output.metadata.truncated`, when a boolean |
| `error` | `"tool_error"` when the tool failed. Never the message: it quotes paths and content. |
| `started_at`, `ended_at` | tool part `time.start` / `time.end` (SPEC §3 format), event-built results only |

`approval.requested` / `approval.decided` (from `permission.asked` / `permission.ask`, `permission.replied`):

| `data` member | Source |
| --- | --- |
| `request_id` | permission id |
| `action` | `opencode.permission.<type>` (`bash`, `edit`, `webfetch`…) |
| `approver` | `""` when requested; the configured `approver` (default `local-user`) when decided. OpenCode does not say who answered. |
| `decision` | `pending`; then `approved` (`once`), `approved_always` (`always`), `rejected` (`reject`) |
| `call_id` | the tool call the prompt is about |
| `details_sha256` | SHA-256 of the JCS form of `{title, pattern(s), metadata}`: they quote the command or the path |

Nothing else is copied. In particular never the provider options (API key), the prompt and message parts, the tool output, titles, file paths, metadata as a whole, or error messages.

### Agent identity

The claimed `agent.id` is `<prefix>/<agent>` (default prefix `opencode`, option `agentId`, `UNDENIA_OPENCODE_AGENT`), e.g. `opencode/build`, `opencode/plan`, `opencode/general` (subagent), or the prefix alone when the agent is not known yet. `agent.name` is `OpenCode (<agent>)`. The agent of a session comes from the user messages (`message.updated`, `chat.message`) and `chat.params`, ignoring hidden agents. One SDK client is kept per claimed id, at most 32 (then the prefix's client is used); clients are never evicted, so no queued event is lost.

### Failure behaviour

Default mode: `emit` only enqueues (SDK bounded queue, batches, retries with jittered backoff); every hook catches everything, counts it and passes a short message (never content) to the optional `onError`; the host tool always proceeds. `session.idle` triggers a background flush, `dispose` a flush and close. A misconfiguration (invalid option, a token in `opencode.json`) disables the plugin with one line on stderr; OpenCode keeps working. The number of events that could not be sent is chained in the next events as `connector_dropped` (the gateway and sensor accept only `llm.*`, `mcp.*`, `approval.*` from SDKs, so no dedicated kind).

Strict mode (`strict: true`, `UNDENIA_OPENCODE_STRICT=true`): `tool.execute.before` sends the `mcp.call` at once, outside the queue (one attempt, bounded by `strictTimeout`, default 2 s). If the transport does not accept it, the hook throws `StrictModeError`; OpenCode turns it into the tool's error, the tool does not run, and its result is not declared. **Strict mode note (#108):** the `mcp.call` goes through the SDK's `Client.sendNow()` (`@undenia/sdk` 0.2.0, same contract as the Python `send_now()`): same envelope as the queued events, one attempt, aborted after `strictTimeout`. The connector no longer builds envelopes, and the separate `strictTransport` option is gone: the queue and strict mode share one transport, the timeout being enforced by `sendNow()`.

### Configuration

| Option (`opencode.json`) | Environment | Default |
| --- | --- | --- |
| `endpoint` | `UNDENIA_ENDPOINT` | local sensor |
| — (refused in `opencode.json`) | `UNDENIA_TOKEN` | none |
| `agentId` | `UNDENIA_OPENCODE_AGENT` | `opencode` |
| `strict` | `UNDENIA_OPENCODE_STRICT` | `false` |
| `strictTimeout` (seconds) | `UNDENIA_OPENCODE_STRICT_TIMEOUT` | `2` |
| `approvals` | `UNDENIA_OPENCODE_APPROVALS` | `true` |
| `approver` | — | `local-user` |

### Packaging

- npm `opencode-undenia`, `integrations/opencode/`, Apache-2.0, ESM, Node.js ≥ 20.19 (OpenCode runs plugins in Bun; the end-to-end test runs the plugin there).
- The main entry point exports the plugin function only, as default and named export of the same function (OpenCode 1.x calls every exported function; the same function is loaded once, verified). The library API is `opencode-undenia/core`.
- Runtime dependency: `@undenia/sdk` (a `file:` dependency in the monorepo, `^<sdk version>` in the published package; the release workflow checks that version exists on npm and smoke-tests the tarball with it). `@opencode-ai/plugin` is not a dependency at all: its own dependencies (`effect`, `@opencode-ai/sdk` → `cross-spawn`) carry open advisories and would enter the lock file for types only. The plugin declares the subset of the signature it uses, and CI checks it against `@opencode-ai/plugin` of each tested OpenCode release, installed outside the lock file (`compat/opencode-plugin.ts`, `pnpm typecheck:opencode`).
- Release: tag `integration-opencode-v*`, npm trusted publishing with provenance, publish job holding only `id-token: write`.

## Security considerations

- No new signer, no format change: existing declared kinds only.
- Confidentiality: arguments, outputs, errors and permission details are hashed in the OpenCode process, before the SDK (whose `sanitizeData` is a second net). A property test feeds random content through every hook and asserts none of it appears in any emitted event; the fixture replay and the end-to-end export are checked for every marker, the provider key and the gateway token.
- `chat.params` receives the provider options with the API key: the connector reads only `sessionID` and `agent` from it.
- Hashes of short or guessable content (a common command, a yes/no output) can be brute-forced; this is true of every declared event, and the documentation repeats it.
- The gateway token is read from the environment only; the plugin refuses it in `opencode.json` (often committed).
- Strict mode turns Undenia into a dependency of the agent's tools by design; it is off by default.

## Alternatives

- **Declared `llm.*` from `chat.params` + `message.updated`**: no request body available, so `body_sha256` would be wrong or meaningless. Rejected; the gateway records model calls properly.
- **OpenTelemetry**: a generic OTel receiver is on the roadmap; spans may carry content and give no strict mode. Not a substitute for hooks.
- **Reading OpenCode's session storage after the fact**: no strict mode, content on disk in clear, format not stable.
- **A custom tool wrapper**: would need every tool to be wrapped; hooks see all of them.

## Validation

- Unit tests (64) on the captured fixtures, the mapping, options, failure isolation, strict mode and a property test; coverage 98 % of lines.
- Integration tests (9) against the real `opencode` binary on 1.15.0 and 1.19.6: shell, read, missing file, MCP tool, subagent, permission prompt, strict mode up and down (the file is not written), default mode with Undenia down.
- `integrations/opencode/e2e/run.mjs`: fake provider ← `undenia-gateway` ← `opencode run` (provider `baseURL` = gateway, `apiKey` = gateway token), the plugin declaring to the same gateway over TLS. The export verifies as intact with `undenia-verify`, `undenia-verify-py` and `undenia-verify-js`; declared events are attributed to the token's agent with `declared_agent_id` = `opencode/<agent>`; the gateway's observed `llm.*` events are there; no marker, provider key or token leaks.

## Open questions

- A dedicated `tool.*` kind (or `server` naming) for non-MCP tools, which needs a SPEC change.
- Port to OpenCode's next plugin system (`@opencode/plugin`) when it ships.
- Should the plugin record who answered a permission prompt when OpenCode exposes it?
