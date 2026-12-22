# 0005 — CrewAI connector

- Status: Draft
- Authors: The Undenia Authors
- Discussion: the pull request of #54 (connector roadmap RFC #19)

## Summary

`crewai-undenia` is a Python package that subscribes to the event bus of [CrewAI](https://github.com/crewAIInc/crewAI) (`crewai.events`) and turns every model call and every tool use of every agent in a crew into Undenia **declared** events: `llm.request` / `llm.response` and `mcp.call` / `mcp.result` (SPEC §6), claimed on behalf of the agent `<crew name>/<agent role>`. The events go to the local sensor or to `undenia-gateway` through the existing Python SDK `Client`, which hashes every body before it leaves the process. CrewAI becomes a witness. It never signs anything.

## Motivation

CrewAI is widely used for business automations in which several agents, each with a role, call models and tools on someone's behalf. Teams need to show afterwards which agent of which crew did what, when, and with which inputs and outputs (by hash). The model traffic alone (what `undenia-gateway` or `undenia-litellm` see) does not say which agent of a crew asked, and does not see local tools at all. The event bus has both.

## Design

### Supported versions

Investigation (phase 0) on CrewAI 1.0.0 to 1.15.54, the latest release on 22 December 2026:

| CrewAI | `call_id` on LLM events | `started_event_id` on end events |
| --- | --- | --- |
| 1.0 – 1.9 | no | no |
| 1.10.0 (27 February 2026) – 1.15.54 | yes | yes |

The package supports **CrewAI ≥ 1.10, < 2**. Before 1.10 the only way to pair a start with its end would be a counter per agent and task, which breaks because CrewAI runs handlers in a thread pool (see below), and 1.10 is ten months old. CI tests 1.10.0, the locked version on Python 3.11 and 3.13, and the newest release every week. Python ≥ 3.11 and < 3.14 (CrewAI does not support 3.14).

The events recorded from both ends of the range, with the fake provider's test texts as content, are the unit-test fixtures (`integrations/crewai/tests/fixtures/`, refreshed by `tests/fixtures/capture.py`): a model call with a tool call, the same streamed, a failed model call (HTTP 400), a failed tool, and a model call routed through LiteLLM.

### Trust model

- The connector, like any SDK caller, **declares**. Its events are chained and signed by the sensor or the gateway that receives them, and stay marked as declared. The sensor attributes them to the CrewAI process, the gateway to the agent of the token; the agent the connector names is kept as `data.declared_agent_id`.
- Someone who controls the CrewAI process can omit calls or invent declared events. They cannot change or remove events already chained.
- Teams that need model-call evidence that is signed by construction point CrewAI's `LLM(base_url=...)` at `undenia-gateway`: the gateway records what really left for the provider, with its own key, and the connector adds which crew agent asked, and the tool uses, which the gateway never sees.

### Hooks

The connector is a `BaseEventListener`. `import crewai_undenia.listener` builds one from environment variables and registers it once per process (Python imports a module once); `UndeniaListener(...)` registers an explicitly configured one.

| CrewAI event | Use |
| --- | --- |
| `LLMCallStartedEvent` | start of a model call, paired by `call_id` |
| `LLMCallCompletedEvent`, `LLMCallFailedEvent` | end of the call → `llm.request` + `llm.response` |
| `ToolUsageStartedEvent` | start of a tool use, paired by its `event_id` |
| `ToolUsageFinishedEvent`, `ToolUsageErrorEvent` | end, paired by `started_event_id` → `mcp.call` + `mcp.result` |
| `CrewKickoffStartedEvent` | crew name of each agent, explicit task names, MCP tools of the agents |
| `MCPToolExecutionStartedEvent` | MCP server of a tool, when it could not be found on the tool object |

Handlers are bound methods taking `(source, event)`: CrewAI 1.14+ passes its runtime state as a third argument to handlers that accept three.

**Pairing.** CrewAI runs synchronous handlers in a thread pool, so the handler of an end event can run before the handler of its start, and the handlers of two events of one call can run at the same time. Both events of a pair are therefore declared together, once both halves are known, start first: the chain then always shows a request before its response. The real times are carried in `started_at` and `ended_at` (the CrewAI event timestamps, UTC). An end whose start was not seen within 30 s is declared alone (`request_missing` / `call_missing`); a start still open when the listener closes (at interpreter exit, or `close()`) is declared with `unfinished: true`; at most 4,096 halves wait at a time. CrewAI emits `LLMCallFailedEvent` twice for each failed call (the provider class and the agent loop both report it): the second one is dropped and counted (`duplicates_skipped`). Streaming chunks are ignored: the completed event carries the assembled response.

The two events of a pair are always adjacent in the queue of their agent's client. The order *between* pairs is not guaranteed: two calls that end at nearly the same moment (a model call and the tool call it asked for) may reach the chain in either order, because their handlers run concurrently, and events of different agents go through different SDK clients (one per agent id). `started_at` and `ended_at` give the real order. Reordering would need a delay buffer, which is not worth it for a few milliseconds.

### Mapping

Model calls:

| Undenia `data` member | Source |
| --- | --- |
| `provider` | `provider` of the CrewAI LLM object that emitted the event (`openai`, `anthropic`…), else `"unknown"` |
| `model` | `model` of the event (as CrewAI sends it: `gpt-4o` for native providers, `openai/gpt-4o` through LiteLLM) |
| `request_id` | `call_id` (CrewAI's id of the call, the same on the start and end events) |
| `body_sha256` (request) | SHA-256 of the JCS form of the `messages` of the start event; `request_missing: true` and the hash of empty bytes when there are none |
| `tools_sha256` (request) | SHA-256 of the tool definitions offered to the model, when there are some |
| `body_sha256` (response) | SHA-256 of the JCS form of `response`; empty bytes on failure |
| `tokens_in`, `tokens_out` | `usage.prompt_tokens` / `input_tokens`, `usage.completion_tokens` / `output_tokens` (CrewAI ≥ 1.13; 0 before) |
| `stream`, `call_type`, `finish_reason`, `response_id` | same names in the events, when present |
| `api_host` | host of the LLM object's `base_url`, never its path or query |
| `error`, `error_code`, `error_sha256` | see *Errors* |

Tool uses:

| Undenia `data` member | Source |
| --- | --- |
| `server` | `crewai:local` for local tools; for CrewAI's MCP tools (`MCPNativeTool`, `MCPToolWrapper`), a label of the MCP server: the host of a URL, or the file names of the first two words of a stdio command line (`python server.py`) |
| `tool` | `tool_name` of the event; for MCP tools, the tool's name on the MCP server |
| `call_id` | `event_id` of `ToolUsageStartedEvent` (= `started_event_id` of its end) |
| `args_sha256` | SHA-256 of the JCS form of `tool_args`. CrewAI passes them as a JSON string at start and as a dict at the end: a string holding a JSON object is parsed first, so both events of a pair carry the same hash |
| `result_sha256` | SHA-256 of `output` (UTF-8 for a string, JCS otherwise); `result_missing: true` and the hash of empty bytes when there is no output |
| `from_cache`, `run_attempts` | same names in the events |
| `error` | see *Errors*; `ToolFailure` when the tool returned but reported that it failed (`failure`, in CrewAI 1.15 releases from mid-2026) |

Every event also carries `crewai_agent_id` and `task_id` (CrewAI's UUIDs), `task` (see *Agent identity*) and `via: {"name": "crewai", "version": <CrewAI version>}`. Not `source`: the sensor and the gateway reserve that member.

**Errors.** CrewAI gives errors as text, which may quote a prompt or a tool result. Only three things are kept: `error`, the class name when the text starts with one that looks like an exception class (`RuntimeError(...)`, `openai.BadRequestError: ...`, a name ending in `Error`, `Exception`, `Failure`, `Timeout`, `Denied`, `Refused` or `Exit`), `LLMCallDenied` for calls refused by a CrewAI hook, else `"Error"`; `error_code`, the HTTP status when the text has `Error code: NNN` or `status NNN`; and `error_sha256`, the hash of the whole text, so that it can be proved later without being disclosed.

Nothing else from the events is copied. In particular never messages, responses, tool arguments or results, the agent's goal or backstory, the task description, sampling parameters, fingerprints, or the LLM's API key or full base URL.

### Agent identity

The claimed `agent.id` is `<crew name>/<agent role>` (`agent.name` is the role). The crew name comes from `CrewKickoffStartedEvent` (whose source is the crew: every agent of the crew, manager included, is mapped to its name by CrewAI agent id), or from the `agent` object some tool events carry. An agent outside any crew (`Agent.kickoff()`), or one whose crew was not seen, is `<default>/<role>` with the default `crewai` (`UNDENIA_CREWAI_DEFAULT_AGENT`). No role at all: the default alone. Values are cut to the SPEC limits (256 bytes for the id, 1,024 for the name).

`task` is the task's **explicit** `name`, from the crew. CrewAI's events carry `task_name`, but that is the task description when the task has no name: it is prompt content, so it is never copied. `task_id` is always there.

One SDK `Client` is kept per agent id, at most 256 (least recently used one flushed and closed in a background thread), as in the LiteLLM connector.

### Double recording with `undenia-litellm`

CrewAI calls OpenAI, Anthropic, Gemini, Azure and Bedrock with their own SDKs, and other providers through LiteLLM (optional extra `crewai[litellm]`), or every provider when `LLM(is_litellm=True)`. When the `undenia-litellm` logger is also active in the process, a model call routed through LiteLLM would be recorded twice.

Findings: CrewAI replaces `litellm.callbacks` with its own list each time it builds an LLM and before each agent call (`LLM.set_callbacks`), so a logger put there is silently dropped; a logger in `litellm.success_callback` / `failure_callback` survives. A check made once at start-up would therefore be wrong in both directions.

Decision: `llm_events` setting (`UNDENIA_CREWAI_LLM_EVENTS`):

- `auto` (default): for each model call, if the emitting LLM object routes through LiteLLM (`is_litellm`) **and** an `undenia_litellm` logger is in one of LiteLLM's callback lists at that moment, the connector leaves the call to `undenia-litellm` (counted in `llm_calls_left_to_litellm`) and still records the tool uses; otherwise it records the call.
- `always`: record every model call (for example when `undenia-litellm` runs on a separate LiteLLM proxy: two processes, two vantage points, not a duplicate).
- `never`: tool uses only (model calls are covered elsewhere, for example by `undenia-gateway`).

In `auto`, model calls left to `undenia-litellm` are claimed by that connector's agent (key alias, team…), not by `<crew>/<role>`. The documentation says so; a team that wants the crew agent on model calls removes the logger from the CrewAI process or sets `always`.

### Tool uses as `mcp.*`

Local tools (functions, CrewAI tools) are declared as `mcp.call` / `mcp.result` with `server = "crewai:local"`, as the SDK's `trace_tool` does for local functions, because the sensor and the gateway accept only `llm.*`, `mcp.*` and `approval.*` from SDKs. MCP tools keep their server label, so a reader can tell them apart. A dedicated `tool.*` kind would read better, but needs a SPEC change first: see *Open questions*. CrewAI's lower-level `MCPToolExecution*` events describe the same calls as the tool-use events, so they are not recorded again; the started one is only used to learn the server of a tool.

### Failure behaviour

Default mode is the SDK's: `emit` only enqueues; the queue is bounded; a full queue drops the newest event and counts it. Every handler catches everything: errors go to `on_error` and to `stats`, never to CrewAI (CrewAI would only print them, but they are not even raised). The number of events the process could not send is chained in each following event as `connector_dropped`. The handlers run in CrewAI's handler thread pool, not on the agent's thread; they cost about 0.3 ms per model call (p50, two handlers, memory transport) and never wait for the network.

CrewAI's event handlers run after the fact in a thread pool and cannot refuse a call: strict mode (below) uses CrewAI's call hooks for that.

`listener.flush()` waits for CrewAI's pending handlers (`crewai_event_bus.flush`) and the SDK queues; `listener.close()` also declares the halves still waiting and is registered with `atexit`. `disable()` / `enable()` stop and restart recording (CrewAI 1.10 has no way to unregister a handler).

### Strict mode

Added by #109.

**Extension point.** CrewAI's global `before_llm_call` and `before_tool_call` hooks (`crewai.hooks.register_before_llm_call_hook`, `register_before_tool_call_hook`), present in 1.10.0 and 1.15.54. Verified in both: a hook that returns `False` blocks the call; a hook that *raises* is caught by CrewAI and the call goes ahead (fail-open), so the connector's hooks never raise and return `False` on any refusal or internal error. Agent executors copy the global hook list when they are created (one per task execution), so the listener must exist before the crew runs. `UndeniaListener(strict=True)` registers the two hooks; `disable()` unregisters them and `enable()` registers them again.

**What is blocked.** Model calls made by agents (the executor runs the hooks before `LLM.call`) and direct `LLM.call(...)` (CrewAI runs the hooks inside the call, before the provider request). Tool uses in both of CrewAI's paths: native function calling (the hook runs after `ToolUsageStartedEvent`, before the tool) and the ReAct text format (the hook runs before the tool usage starts). MCP tools are tools like any other. Model calls this connector does not record are not gated: those left to `undenia-litellm` (`llm_events="auto"` with its logger active) and all of them with `llm_events="never"`; LiteLLM's proxy strict mode covers that case.

**Error raised.** CrewAI's own, unchanged: a blocked model call raises `LLMCallBlockedError` (a `ValueError`, "LLM call blocked by before_llm_call hook"; a plain `ValueError` with the same message in 1.10), which ends the crew (verified: no request reaches the provider). A blocked tool is not run and the agent gets CrewAI's message "Tool execution blocked by hook. Tool: <name>" as the tool result; its next model call is then gated too. The connector counts `strict_declared` and `strict_refused` and logs "Undenia could not record this call (strict mode): the call was not sent." on the `crewai_undenia` logger. Raising CrewAI's `HookAborted` would give a clearer message in recent versions, but it is not in 1.10 and older seams swallow it: returning `False` is the one mechanism that fails closed in every supported version.

**Timeout.** `strict_timeout` seconds (default 2, at most 60). `send_now` runs in a daemon thread and the hook waits for it at most that long, so a hung transport only costs that thread. Configuration: `UndeniaListener(strict=True, strict_timeout=...)` or `UNDENIA_CREWAI_STRICT=true` and `UNDENIA_CREWAI_STRICT_TIMEOUT`, read by `import crewai_undenia.listener`, the same scheme as `UNDENIA_LITELLM_STRICT`.

**No double recording.** The hook declares the request half (`llm.request` / `mcp.call`, `declared_before_call: true`) with `send_now` under a fresh token used as `request_id` / `call_id`, and sets that token in a context variable. CrewAI dispatches each event to its handlers with a copy of the emitting context (`contextvars.copy_context()`, verified in both versions), so the handlers see the token of the hook that ran just before in the same context. When the pair is declared, the listener takes the token seen with the *end* event (always emitted after the hook; the start event precedes the hook in the native tool path and in direct `LLM.call`), and declares only the response half, with the token as id, CrewAI's own call id as `crewai_call_id`, and for model calls `request_body_sha256`, the hash of the messages CrewAI actually sent (hooks registered later may change them). Each token is taken once. For direct `LLM.call` the hook also sees CrewAI's call id (set while the call runs) and binds it to the token; it also uses it to declare once when a version runs the hooks twice for one call (executor, then `LLM.call`).

**Limits.** A declaration that reaches Undenia after the timeout leaves a request whose call was refused. A call that a hook registered after this one blocks leaves a declared request without a response. In the native tool path, the start and end events of a tool that strict mode blocked are still recorded after the fact, as a pair whose result is CrewAI's "blocked" message.

### Packaging

- Distribution `crewai-undenia`, module `crewai_undenia`, in `integrations/crewai/`, Apache-2.0, typed.
- Dependencies: `undenia` and `crewai>=1.10,<2`. CrewAI pulls about a hundred packages (LanceDB, Qdrant client, OpenTelemetry, MCP…); their licences in `uv.lock` are all in the repository's allow list (checked with PyPI metadata). LiteLLM and `undenia-litellm` are installed in CI only, for the double-recording tests.
- Release: tag `integration-crewai-v<version>`, PyPI trusted publishing with attestations (`release-integration-crewai.yml`).
- Configuration: `UNDENIA_ENDPOINT`, `UNDENIA_TOKEN` (and the SDK's `UNDENIA_CA_FILE`…), `UNDENIA_CREWAI_DEFAULT_AGENT`, `UNDENIA_CREWAI_LLM_EVENTS`.

## Security considerations

- No new signer and no change to the format: existing declared kinds only. Only the sensor or the gateway sign.
- Confidentiality: messages, responses, tool arguments, results and error texts are hashed in the CrewAI process. Tests assert that none of them, nor the backstory, the task description, an email in the backstory or the API key, appears in any emitted event: on recorded events, on real crews (local tool, MCP tool, failures, streaming) and with property-based tests. The task description is excluded even though CrewAI puts it in `task_name`.
- Hashes of short or guessable content can be brute-forced; this is true of every declared event and the documentation repeats it.
- Identity: crew names and roles are chosen by whoever writes the crew, so they are claims, recorded as `declared_agent_id`, never as the attributed agent.
- MCP server labels drop URL paths and queries and stdio arguments after the first, which may hold tokens.
- Supply chain: CrewAI has a large dependency tree. The lock file is audited (`pip-audit`), CI installs from it, and the connector reads only event attributes and a few attributes of the emitting objects (`provider`, `base_url`, `is_litellm`, the crew's agents and tasks, MCP tool names).

## Alternatives

- **CrewAI's OpenTelemetry instrumentation**: spans carry prompts and outputs in clear, and an OTel receiver is a separate roadmap item.
- **`undenia-litellm` alone**: sees only calls routed through LiteLLM (not CrewAI's native OpenAI, Anthropic, Gemini… clients), no tool use, and no crew agent.
- **`undenia-gateway` alone**: signed by construction, but no crew agent and no local tools. Recommended together with the connector.
- **Wrapping tools and LLMs** (decorators): more invasive for users and misses tools CrewAI adds itself (MCP, delegation).

## Validation

`integrations/crewai/e2e/run.py` runs a real CrewAI application (`e2e/crew_app.py`: one import line enables the connector) on loopback: a fake OpenAI provider, `undenia-gateway` in front of it, three crews (a local tool, an MCP stdio server, a failing model) whose model calls go through the gateway and whose events the connector declares to the same gateway. The export verifies as intact with `undenia-verify` and `undenia-verify-py`; it holds the gateway's observed `llm.*` events and the connector's declared pairs in order, attributed to the application's gateway token with `<crew>/<role>` as `declared_agent_id`; no prompt, answer, tool argument or result, provider key or token appears in it. Two more runs check strict mode: with Undenia unreachable the crew is refused and no request reaches the provider; with Undenia reachable each call is declared before it runs and recorded once, request before response.

## Open questions

- Approval of this document by a maintainer: the implementation was written in the same pull request, so the design can still change before release.
- Should local tools get a `tool.call` / `tool.result` kind (SPEC change) instead of `mcp.*` with `server = "crewai:local"`?
- Record crew, task and agent lifecycle events (kickoff, task completed, delegation)? They would need a declared kind the sensor and the gateway accept.
- Listing in CrewAI's documentation (observability section): to be asked in CrewAI's GitHub Discussions by a maintainer (phase 4).
