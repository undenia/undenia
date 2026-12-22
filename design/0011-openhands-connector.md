# 0011 — OpenHands connector

- Status: Draft
- Authors: The Undenia Authors
- Discussion: parent user story #60; follow-ups #110 (strict mode, MCP server names, ACP, GUI)

## Summary

`openhands-undenia` is a Python package that records what [OpenHands](https://github.com/OpenHands/OpenHands) agents do as Undenia **declared** events, without forking OpenHands. It plugs into the OpenHands software agent SDK (`openhands-sdk`, the engine of OpenHands V1, also used by its agent server) in two places:

- the conversation **event callbacks**: each `ActionEvent` (terminal command, file edit, browser step, MCP tool, finish...) becomes an `mcp.call`, and each observation (`ObservationEvent`, `AgentErrorEvent`, `UserRejectObservation`) becomes the matching `mcp.result`, with `server` = the MCP server of an MCP tool, else `openhands:runtime`; the tool calls of ACP agents (`ACPToolCallEvent`) become one pair each, with `server` = `openhands:acp`; with strict mode on, the same callback declares each action before it runs and blocks it when Undenia does not accept it;
- **LiteLLM**, through which OpenHands sends every model call: the connector registers `undenia_litellm.UndeniaLogger` (the LiteLLM connector, design 0001), so each model call becomes `llm.request` / `llm.response`.

Both kinds of events name the OpenHands conversation as the claimed agent. Only hashes of arguments, outputs, prompts and answers leave the process.

## Motivation

OpenHands runs autonomous coding agents on real repositories: it runs shell commands, edits files and browses on behalf of a team. Teams that use it need to prove afterwards, to an auditor, a customer or themselves, what an agent did, when, for which conversation, and with which inputs and outputs (by hash). The connector is P1 in the connector shortlist (RFC #19).

## Design

### Versions and architecture (investigation)

Verified against `openhands-sdk`, `openhands-tools` and `openhands-agent-server` 1.73.1 (22 December 2026) and 1.60.0 (5 November 2026):

- The story was written against the OpenHands V0 runtime (`CmdRunAction`, `FileEditAction`, `BrowseURLAction`, an `EventStream`). OpenHands V1 replaced it with the software agent SDK: one `ActionEvent` class carries a typed `action` (`TerminalAction`, `FileEditorAction`, `BrowserNavigateAction`, MCP actions, `FinishAction`...), and one `ObservationEvent` carries the typed `observation`. The mapping follows the V1 model; V0 (`openhands-ai` < 1) is not supported.
- `LocalConversation(callbacks=[...])` calls each callback with every event, synchronously, in the conversation's thread. The agent server builds its conversations the same way (`EventService`), in process.
- Model calls go through `litellm.completion` / `litellm.responses` (module functions), so the global `litellm.callbacks` list applies. OpenHands does not reset it (only `lmnr`'s optional instrumentation would, when Laminar is configured).
- Each model call of a conversation runs inside `llm_call_context_scope(LLMCallContext(session_id=<conversation id>))` (a context variable) and carries the header `x-litellm-session-id: <conversation id>`. LiteLLM runs its sync logging callbacks in a thread with a copy of the caller's context, so the callback sees the conversation id.
- Lowest supported release: **1.60.0**. Older releases either require a LiteLLM older than `undenia-litellm` accepts (< 1.100) or resolve to a LiteLLM they are not compatible with. 1.45.0 was tried and does not import with LiteLLM ≥ 1.100. The SDK publishes a release every few days; CI tests 1.60.0, 1.73.1 and the latest release weekly.

Fixtures: `integrations/openhands/tests/fixtures/events.json` holds events of a real conversation (custom tool, failed tool, unknown tool, MCP tool succeeding and failing, terminal with exit codes 0 and 1, file editor, finish), content replaced by `tests/fixtures/capture.py`. Model calls (normal, streamed, failed) are exercised live in the integration tests against a fake provider, and their payloads are those of design 0001.

### Settled points of the story

**Where to register the LiteLLM callback without forking.** In the OpenHands process, by appending the logger to `litellm.callbacks` (`instrument()`). For the agent server, OpenHands' own `--import-modules` option imports `openhands_undenia.auto`, which calls `instrument_from_env()`; `python -m openhands_undenia.agent_server` is an equivalent launcher. The OpenHands GUI application (`openhands-ai` 1.11) pins LiteLLM 1.84.1, which `undenia-litellm` does not support: there, model calls are recorded by `undenia-gateway` on the model path and actions by an instrumented agent server.

**Event stream API stability.** The pieces used are public and stable across 1.60–1.73: `Conversation(callbacks=...)`, the event classes and their `model_dump(mode="json")` form (`kind` discriminator, `id`, `timestamp`, `tool_name`, `tool_call_id`, `action`, `action_id`, `observation`). Two less public pieces are used defensively: the `callbacks` parameter of `LocalConversation.__init__` (wrapped to add the callback automatically; the manual path does not need it) and `openhands.sdk.llm.call_context.resolve_llm_call_context` (falls back to the `x-litellm-session-id` header, then to the default agent). The mapping reads only a fixed list of members (`EVENT_FIELDS`) and tolerates missing ones. The weekly canary against the latest release catches breaking changes and opens an issue.

**Tool calls that are not MCP calls.** All actions, MCP or not, are declared as `mcp.call` / `mcp.result` with `server` = `openhands:runtime` (the issue's choice; equivalent to `<tool>:local` for tools run by the OpenHands runtime). `tool_kind` says whether the tool is an MCP tool (`mcp`) or an OpenHands tool (`builtin`). A dedicated `tool.*` kind would need a SPEC change first; nothing here requires one.

### Mapping

`mcp.call`, from an `ActionEvent`:

| `data` member | Source |
| --- | --- |
| `server` | the MCP server's name for an MCP tool whose server is known (see "MCP server names" below), else `"openhands:runtime"` |
| `tool` | `tool_name`; for an MCP tool whose server is known, the tool's name on that server |
| `agent_tool` | `tool_name`, when it differs from `tool` (`<server>_<tool>`) |
| `declared_before_call` | `true` when strict mode declared the action before it ran |
| `call_id` | `tool_call_id` (the model's tool call id) |
| `event_id` | event `id` |
| `action_type` | `action.kind` (`TerminalAction`, `FileEditorAction`, `MCPToolAction`...) |
| `tool_kind` | `mcp` for MCP tools (`MCP*Action`, `MCPToolObservation`), else `builtin` |
| `args_sha256` | SHA-256 of the JCS form of `action` (what was run); when the model asked for a tool that could not run (`action` is null), of the raw `tool_call.arguments`, with `executable: false` |
| `security_risk` | `LOW`, `MEDIUM`, `HIGH` or `UNKNOWN`, the model's assessment |
| `llm_response_id` | the id of the model response that asked for the action (links to `llm.response.response_id`) |
| `started_at` | event `timestamp` |

`mcp.result`, from the observation that follows:

| Event | `data` |
| --- | --- |
| `ObservationEvent` | `result_sha256` of the JCS form of `observation`; `observation_type`; `error: "tool_error"` when `observation.is_error`; `exit_code` and `timed_out` when the observation has them (terminal) |
| `AgentErrorEvent` | `result_sha256` of the error text; `error: "agent_error"`; `cancelled` |
| `UserRejectObservation` | `result_sha256` of the rejection reason; `error: "rejected"`; `rejection_source` |

Both carry `server`, `tool`, `call_id`, `event_id`, `conversation_id`, `agent_class`, `tool_kind` and `via: {"name": "openhands", "version": <openhands-sdk version>}`. A result also carries `action_id`, `ended_at`, and, when the recorder saw the action, the action's `args_sha256` and `duration_ms` (pairing by action event id, else by tool call id, scoped by conversation, bounded to 4,096 pending actions). A non-zero exit code is not an error: OpenHands reports it to the model as a normal observation, and so does the connector.

Never copied: thoughts, reasoning content, thinking blocks, the LLM chat replay, action summaries, observation contents, file paths, commands, URLs, error and rejection texts. The recorder serializes only the members in the mapping (`model_dump(include=EVENT_FIELDS)`), so the large and sensitive members are not even read. Other events (messages, system prompt, state updates, condensation, hooks, streaming deltas) are ignored: model inputs and outputs are already covered by the `llm.*` events.

Model calls: as in design 0001, through `undenia-litellm`, unchanged. The connector subclasses `UndeniaLogger` only to add `undenia_agent_id` to a shallow copy of LiteLLM's kwargs before the parent records them (agent source `request_metadata`).

### Agent identity

As for every connector, the sensor or the gateway attributes each event to the sending process or gateway token, and keeps the claimed agent as `data.declared_agent_id`. The claimed agent is:

- `agent.id`: the conversation id (a UUID chosen by OpenHands or the caller), or the fixed `agent_id` given to `instrument()` (`UNDENIA_OPENHANDS_AGENT_ID`), or `openhands` when no conversation is known;
- `agent.name`: `OpenHands <agent class>` (for example `OpenHands Agent`).

Model calls get the same agent: the logger reads the conversation id from OpenHands' LLM call context, else from the `x-litellm-session-id` header. Sub-agents (delegation) run in child conversations with their own id. The conversation id and the agent class are also in `data` of the tool events, so a fixed agent id keeps conversations apart.

### Failure behaviour

Same as design 0001: `Client.emit` only enqueues into a bounded queue; a background thread sends; a full queue drops the newest event and counts it; every exception inside the recorder, the logger or the constructor wrapper is caught, counted (`recorder.stats`, `recorder.llm_logger.stats`) and passed to `on_error` (itself guarded). The number of events the process could not send is chained in the next events as `connector_dropped`. The callback runs in the conversation thread but does no I/O: the tests record 400 events in under two seconds while the transport takes 5 seconds per batch, and run a whole conversation with Undenia unreachable within 3 seconds of the same conversation without the connector.

Strict mode (#110) is the exception, by design: see below.

### Follow-ups (#110)

Verified against `openhands-sdk` 1.73.1 and 1.60.0 (sources of both), and, for the GUI, `openhands-ai` 1.10.0 and 1.11.0 (the last GUI image published is 1.10, July 2026; OpenHands now points new installs to Agent Canvas).

**Strict mode through `PreToolUse` (settled: yes).** OpenHands' `PreToolUse` hooks are external commands (`HookType.COMMAND`, plus LLM-evaluated `prompt` and `agent` hooks), run by `HookEventProcessor.on_event` when the `ActionEvent` is emitted, before the agent executes the batch. A hook blocks an action by calling `ConversationState.block_action(action_id, reason)`; `_ActionBatch.prepare` pops blocked actions and `emit` turns each into a `UserRejectObservation(rejection_source="hook")` sent to the model. The hook processor then calls the conversation's callbacks, ours included, under the state lock and still before execution. The connector uses that same blocking path from its callback instead of an external hook command:

- an external command would start a Python process per tool call, would not share the recorder's client (a second, separately attributed stream), and receives neither the event id nor the tool call id (only `tool_name` and `tool_input`), so its declaration could not be paired with the result or deduplicated;
- in process, `UNDENIA_OPENHANDS_STRICT=true` makes the callback declare the `mcp.call` with `Client.send_now()` (in a worker thread, bounded by `UNDENIA_OPENHANDS_STRICT_TIMEOUT`, default 2 s) and, when it is not accepted, call `state.block_action(event.id, STRICT_REFUSAL)`. The declaration carries `declared_before_call: true` and is not queued again ("records once"). The `UserRejectObservation` that follows is recorded through the queue as `error: "rejected"`, `rejection_source: "hook"`;
- not gated: `finish` and `think` (`strict_exempt`; they act on nothing outside the conversation, and a blocked `finish` makes the agent loop until its iteration limit, as a first test run showed), actions already blocked by a user's hook (`state.blocked_actions`), and model tool calls that cannot run (`action` is null);
- a callback passed by hand needs `callback.attach(conversation)` to reach the state; without it strict mode cannot block, counts `strict_unenforced` and reports the error;
- model calls are not gated by the connector (the LiteLLM logger runs after the call): `undenia-gateway` is the strict path for them. ACP tool calls run inside the ACP server and cannot be gated.

**MCP server names (settled: yes, when known).** OpenHands names MCP tools by their own name when the agent has one MCP server, and `<server>_<tool>` when it has several (1.60 and 1.73: `_start_runtime_mcp_server` / `MCPToolDefinition.with_server_prefix`); `MCPToolExecutor.server_tool_name` keeps the name the server knows. The recorder reads, at each MCP event, the server names of the conversation's `agent.mcp_config` (the server map, or the `{"mcpServers": ...}` form of older releases) and, when the agent has started its tools, the tool's `server_tool_name` from `agent.tools_map`. `mcp_route()` (pure, tested on all cases) then gives `(server, tool)`: the executor's name settles prefixes; without it, a single server owns every MCP tool and several servers are matched by the longest `<server>_` prefix. When nothing matches, `server` stays `openhands:runtime`. `server` and `tool` then match what `undenia-gateway` records when the same server sits behind it; `agent_tool` keeps the name the model used. A result takes the route of its action.

**`ACPToolCallEvent` (settled: map the final state).** `ACPAgent` runs an ACP server (Claude Code, Codex, Gemini CLI...) as a subprocess and emits an `ACPToolCallEvent` at each `ToolCallStart` / `ToolCallProgress`, reusing the `tool_call_id`; consumers are told to keep the last one. The connector keeps the first event's time and, at the final status (`completed` or `failed`; OpenHands also closes calls left open with one of them), declares one `mcp.call` and one `mcp.result`, deduplicated per conversation and call id: `server` = `openhands:acp`, `tool` = the ACP tool kind (`execute`, `read`, `edit`, `fetch`...; the title is free text holding commands and paths, so it is hashed as `title_sha256`), `tool_kind` = `acp`, `args_sha256` of `raw_input`, `result_sha256` of `{raw_output, content}`, `acp_status`, `error: "tool_error"` when failed, `started_at`, `ended_at`, `duration_ms`. Fixture: `tests/fixtures/acp_events.json`, captured from a real `ACPAgent` talking to `tests/acp_server.py`.

**The GUI (settled: through `undenia-gateway`).** The GUI's app server starts, for each conversation, a sandbox container from `ghcr.io/openhands/agent-server:<bundled>-python` (SDK 1.33 for GUI 1.10, 1.34 for 1.11) on Docker's default network, with `host.docker.internal` mapped to the host. Both the SDK and the app's LiteLLM (1.84.1) are below what this package and `undenia-litellm` support, and the image cannot load extra modules without being rebuilt. The supported route: the LLM base URL set to the gateway's OpenAI route (`http://host.docker.internal:8787/openai/v1`) with a gateway token as API key, and remote MCP servers declared in the gateway (`mcp.servers`) and set in the GUI at `http://host.docker.internal:8787/mcp/<name>` with the token as bearer. `integrations/openhands/examples/compose/` sets it up (`configure.sh` stores the settings through `POST /api/v1/settings`, `agent_settings_diff`); its CI job starts a conversation through `POST /api/v1/app-conversations`, with a fake provider and a Streamable HTTP MCP server in the gateway's network namespace, and checks that the export verifies and holds the model calls and the `notes`/`echo` MCP pair attributed to the GUI's token, with no content in clear. The same REST sequence was run locally against `openhands-ai` 1.11.0 with its process sandbox before CI. Not covered there: actions run inside the sandbox (shell, files), which never cross the gateway (the Undenia sensor on the Docker host observes them).

### Packaging

- Distribution `openhands-undenia`, module `openhands_undenia`, in `integrations/openhands/`, Apache-2.0, Python ≥ 3.12 (OpenHands' own floor).
- Runtime dependencies: `undenia` and `undenia-litellm`. **`openhands-sdk` is not declared**: the connector is installed next to OpenHands, and `openhands-sdk` pulls packages under licenses this repository keeps out of its lock files (`lmnr-claude-code-proxy`, proprietary, through `lmnr`; `email-validator`, Unlicense; `pillow`, MIT-CMU; and `func-timeout`, LGPL-3.0, through `openhands-tools`). CI installs OpenHands next to the locked environment (lowest, tested, latest), as the LiteLLM end-to-end job does for `litellm[proxy]`. The supported range (`openhands-sdk>=1.60,<2`) is documented and tested.
- Entry points: `instrument()` / `instrument_from_env()` / `uninstrument()`, `Recorder.for_conversation()` for manual attachment, `openhands_undenia.auto` (import to instrument), `python -m openhands_undenia.agent_server`.
- Release: `.github/workflows/release-integration-openhands.yml`, PyPI trusted publishing, tag `integration-openhands-v*`. `undenia-litellm` must be on PyPI first.

## Security considerations

- No new signer and no format change: existing declared kinds only. Only the sensor or the gateway sign.
- Confidentiality: arguments, outputs, error texts, prompts and answers are hashed in the OpenHands process. A property test feeds random secrets into every content field of the recorded events and asserts that none appears in what is sent; the integration tests and the end-to-end export check that prompts, command output, file contents, MCP results, the final answer, keys, the gateway token and the workspace path are absent.
- Hashes of short or guessable content (a command like `ls`, an exit message) can be brute-forced. This is true of every declared event; the documentation says it.
- Identity: the conversation id is chosen by OpenHands (or the caller) and is a claim, kept as `declared_agent_id`; attribution comes from the process or the gateway token.
- Wrapping `LocalConversation.__init__` changes OpenHands' behaviour only by adding one callback; `uninstrument()` restores the original. A failure in the wrapper falls back to the original call.
- Supply chain: the package adds no dependency beyond the Undenia SDK and `undenia-litellm` (and LiteLLM, already a dependency of OpenHands). The LiteLLM release excluded by `undenia-litellm` (1.107.0) stays excluded.

## Alternatives

- **Agent server webhooks**: the agent server can post events to an HTTP URL. That sends full events, content included, out of the process. Rejected.
- **OpenTelemetry (Laminar) spans**: OpenHands traces with `lmnr`; spans carry prompts and outputs, and need a collector. Kept for a later generic OTel receiver.
- **Hooks (`PreToolUse` / `PostToolUse`) as the recorder**: run shell commands per tool call, configured per project, and do not see the event or tool call ids. Callbacks are simpler and complete; strict mode reuses the hooks' blocking path (`block_action`) from the callback (see Follow-ups).
- **Strict mode as an external `PreToolUse` command**: rejected for the reasons above (a process per call, no pairing, a second stream). Users who need a hook-only setup can still write one against the gateway.
- **GUI: a rebuilt agent-server image with the connector**: possible with `AGENT_SERVER_IMAGE_REPOSITORY`/`TAG`, but the bundled SDK is older than the connector's floor; the gateway route needs no rebuild.
- **`undenia-gateway` only**: records model traffic signed by construction, but not what the agent did with the answers (commands, edits). Recommended in addition.
- **Code in the OpenHands repository**: larger reach, but we would not control releases. A documentation page or plugin listing is asked for instead (phase 4).

## Validation

- Unit tests on the recorded fixtures (`tests/test_mapping.py`, `tests/test_recorder.py`), including the no-leak property test and failure isolation (Undenia down, slow, broken client factory, broken `on_error`).
- Integration tests with the real SDK (`tests/test_integration.py`): a local fake OpenAI-compatible provider plays tool calls; a real custom tool writes into a temporary workspace; a real stdio MCP server answers; unknown tool, failing tool, streamed model calls, failed model call, two conversations in parallel, manual attachment, `uninstrument`.
- `tests/test_tools.py` runs the real terminal and file editor of `openhands-tools` in a temporary workspace (exit codes 0 and 3).
- `tests/test_agent_server.py` starts the real agent server with `--import-modules openhands_undenia.auto` and checks the events of a conversation started through its REST API.
- `e2e/run.py`: model calls through `undenia-gateway`, events declared to the same gateway over TLS, strict mode on; the export verifies as intact with `undenia-verify` and `undenia-verify-py`, holds four declared model call pairs, four action/observation pairs (`server` `notes` for the MCP tool, `openhands:runtime` for the others; terminal, file editor and MCP tool declared once each before they ran), all attributed to the runner's gateway token with the conversation as `declared_agent_id`, the gateway's own observed `llm.*` events, and none of the content.
- `tests/test_followups.py` (#110): strict mode with the gateway down (the action does not run, the model gets the refusal), slow (blocked after the timeout) and up (runs, declared once), with a user's `PreToolUse` hook that already blocked the action; MCP server names with two servers (prefixed tools); a real `ACPAgent` conversation, alone and two in parallel.
- The GUI's Docker Compose example in CI (`compose` job), as described above.

## Open questions

- Settled by #110: the MCP server name (recovered when known), `ACPToolCallEvent` (final state mapped), strict mode (through the `PreToolUse` blocking path). See Follow-ups.
- Agent Canvas, OpenHands' newer local distribution, bundles its own agent server: whether its release is recent enough to load `openhands_undenia.auto` is to be checked when a user asks for it.
- A strict mode for ACP tool calls would need the ACP permission requests (`session/request_permission`), which OpenHands answers itself today.
