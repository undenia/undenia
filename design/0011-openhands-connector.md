# 0011 — OpenHands connector

- Status: Draft
- Authors: The Undenia Authors
- Discussion: parent user story #60

## Summary

`openhands-undenia` is a Python package that records what [OpenHands](https://github.com/OpenHands/OpenHands) agents do as Undenia **declared** events, without forking OpenHands. It plugs into the OpenHands software agent SDK (`openhands-sdk`, the engine of OpenHands V1, also used by its agent server) in two places:

- the conversation **event callbacks**: each `ActionEvent` (terminal command, file edit, browser step, MCP tool, finish...) becomes an `mcp.call`, and each observation (`ObservationEvent`, `AgentErrorEvent`, `UserRejectObservation`) becomes the matching `mcp.result`, with `server` = `openhands:runtime`;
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
| `server` | `"openhands:runtime"` |
| `tool` | `tool_name` |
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

No strict mode in this version: OpenHands' event callbacks cannot refuse an action cleanly. A strict mode would use the SDK's `PreToolUse` hooks (which can block an action) with `Client.send_now()`; left for a follow-up if users ask for it.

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
- **Hooks (`PreToolUse` / `PostToolUse`)**: run shell commands per tool call, configured per project, and do not see every action type the same way. Callbacks are simpler and complete; hooks remain the path to a strict mode.
- **`undenia-gateway` only**: records model traffic signed by construction, but not what the agent did with the answers (commands, edits). Recommended in addition.
- **Code in the OpenHands repository**: larger reach, but we would not control releases. A documentation page or plugin listing is asked for instead (phase 4).

## Validation

- Unit tests on the recorded fixtures (`tests/test_mapping.py`, `tests/test_recorder.py`), including the no-leak property test and failure isolation (Undenia down, slow, broken client factory, broken `on_error`).
- Integration tests with the real SDK (`tests/test_integration.py`): a local fake OpenAI-compatible provider plays tool calls; a real custom tool writes into a temporary workspace; a real stdio MCP server answers; unknown tool, failing tool, streamed model calls, failed model call, two conversations in parallel, manual attachment, `uninstrument`.
- `tests/test_tools.py` runs the real terminal and file editor of `openhands-tools` in a temporary workspace (exit codes 0 and 3).
- `tests/test_agent_server.py` starts the real agent server with `--import-modules openhands_undenia.auto` and checks the events of a conversation started through its REST API.
- `e2e/run.py`: model calls through `undenia-gateway`, events declared to the same gateway over TLS; the export verifies as intact with `undenia-verify` and `undenia-verify-py`, holds four declared model call pairs, four action/observation pairs with `server` `openhands:runtime`, all attributed to the runner's gateway token with the conversation as `declared_agent_id`, the gateway's own observed `llm.*` events, and none of the content.

## Open questions

- Should the MCP server name be recovered (from the agent's MCP configuration) and used as `server` for MCP tools, instead of `openhands:runtime`?
- Should `ACPToolCallEvent` (agents run through the Agent Client Protocol) be mapped? They are updated several times per tool call.
- Strict mode through `PreToolUse` hooks: wanted?
