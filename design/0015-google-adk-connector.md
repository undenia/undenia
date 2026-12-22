# 0015 — Google ADK connector

- Status: Draft
- Authors: The Undenia Authors
- Discussion: the pull request that adds this file (user story #66)

## Summary

`google-adk-undenia` is a Python plugin for Google's [Agent Development Kit](https://github.com/google/adk-python) (ADK, Apache-2.0). `UndeniaPlugin` subclasses ADK's `BasePlugin`; registered once on the `App` (or the `Runner`), it sees every model call and every tool call of every agent of the app and turns them into Undenia **declared** events: `llm.request` / `llm.response` and `mcp.call` / `mcp.result` (SPEC §6). The events go to the local sensor or to `undenia-gateway` through the existing Python SDK `Client`, which hashes every body before it leaves the process. ADK becomes a witness: it never signs anything. An optional strict mode refuses tool calls and model calls that Undenia does not accept.

## Motivation

ADK is Google's agent framework, used by companies that build agents on Google Cloud (Gemini, Vertex AI Agent Engine, Cloud Run). Teams that ship ADK agents need to show afterwards, to an auditor, a customer or themselves, which model each agent asked, which tools it ran, when, for which user, and with which inputs and outputs, without changing how they build agents. One plugin, a few lines on the `App`, covers every agent, sub-agent and tool of the app.

## Design

### Versions investigated

| ADK | Released | Python | Notes |
| --- | --- | --- | --- |
| 1.0 – 1.6 | May – July 2025 | 3.9+ | no plugins: only per-agent callbacks |
| 1.7.0, 1.8.0 | July 2025 | 3.9+ | `BasePlugin` and `Runner(plugins=...)`; before/after model and tool callbacks, but no error callbacks: failed calls are invisible to a plugin |
| **1.9.0** | 31 July 2025 | 3.9+ | **lowest supported**: first release with `on_model_error_callback` and `on_tool_error_callback` |
| 1.14 | September 2025 | 3.9+ | `google.adk.apps.App(plugins=...)`; `Runner(plugins=...)` deprecated later |
| **1.40.0** | 18 December 2026 | 3.10+ | newest 1.x: the 1.x line is still maintained, so CI tests it |
| 2.0 – **2.17.1** | May – 17 December 2026 | 3.10+ (3.11+ from 2.12) | newest; workflow runtime (nodes), `Context` replaces `CallbackContext`, `Runner.close()` calls `BasePlugin.close()`; **locked version in `uv.lock`** |

The three supported points were run against a fake Gemini API (`tests/fake_gemini.py`; ADK's own `Gemini` model class reaches it through `GOOGLE_GEMINI_BASE_URL`, with no Google key and no network). The callback arguments of five scenarios (model call, streamed model call that asks for a tool, failed model call, tool call, failed tool call) were captured and stored, with their content replaced, in `integrations/google-adk/tests/fixtures/adk-{1.9.0,1.40.0,2.17.1}.json`; `tests/fixtures/capture.py` captures them again.

**Settle: plugin API availability per version.** Plugins exist since 1.7.0; the error callbacks since 1.9.0. The six callbacks used keep the same keyword-only signatures from 1.9.0 to 2.17.1 (`callback_context`/`llm_request`/`llm_response`/`error`, `tool`/`tool_args`/`tool_context`/`result`/`error`). The context objects changed class (`CallbackContext` and `ToolContext` in 1.x, `Context` in 2.x) but keep `agent_name`, `invocation_id`, `function_call_id` (tools) and the private `_invocation_context` (app name, session, user, branch, run config), which the plugin reads by attribute name only. `pyproject.toml` declares `google-adk>=1.9,<3`; ADK 3 will be added after it is tested.

### Callbacks

| ADK plugin callback | Fires | Use |
| --- | --- | --- |
| `before_model_callback` | before each model call of any `LlmAgent` | `llm.request`; in strict mode, the blocking decision |
| `after_model_callback` | after each model response; in streaming mode once per chunk (`partial: true`) and once for the final, aggregated response | `llm.response` for the final response only; chunks are counted |
| `on_model_error_callback` | when the model call raises (2.x: also on cancellation, with `CancelledError`) | `llm.response` with `error` |
| `before_tool_callback` | before every tool call: function tools, agent tools, MCP tools, OpenAPI tools, ...; a returned dict replaces the call | `mcp.call`; in strict mode, the blocking decision |
| `after_tool_callback` | after a tool call, also after a call that a before-tool callback answered, or that an error callback recovered | `mcp.result` |
| `on_tool_error_callback` | when the tool raises, is not found, or is cancelled | `mcp.result` with `error` |

**Pairing.** Tool callbacks are paired by `tool_context.function_call_id` (the id of the model's function call, `adk-<uuid>` when the model gives none). A tool run outside a model turn has no such id: both callbacks then compute the same stand-in, `<invocation>:<tool>:<first 16 characters of args_sha256>`. An error that another plugin recovers is followed by `after_tool_callback`; the plugin remembers the call ids it already closed and does not record the call twice. Model callbacks carry no id: they are paired by (invocation id, branch, agent name, 2.x node path), because one agent makes one model call at a time in a branch. The plugin gives each model call a `request_id` (`adk-<uuid4>`) carried by both events. Unpaired callbacks still produce an event, marked `request_missing` or `call_missing`. Pending entries are bounded (10 000 each, oldest forgotten first).

**Plugin order.** ADK stops at the first plugin whose callback returns a value. `UndeniaPlugin` always returns `None` (except for a strict refusal), so it never hides a call from the plugins after it; it should be first in the list so that no other plugin hides calls from it. `adk web --extra_plugins` appends its plugins after those of the `App`.

### Mapping

Every event carries (labels and opaque ids only):

| Undenia `data` member | Source |
| --- | --- |
| `app_name`, `adk_agent`, `branch` | the ADK app name, the agent name, and the agent path of sub-agents |
| `invocation_id` | ADK's invocation id (`e-<uuid>`): one user message and everything it triggers |
| `session_sha256`, `user_sha256` | SHA-256 of the session id and of the user id. The application chooses them and they can be personal identifiers (an e-mail address, a phone number): only their hashes leave; whoever knows the id can check it |
| `via` | `{"name": "google-adk", "version": <google-adk version>}`. Not `source`, which the sensor and the gateway reserve |
| `connector_dropped` | number of events lost so far (queue full, delivery failed, rejected), when not zero |

Model calls:

| Undenia `data` member | Source |
| --- | --- |
| `provider` | from the model string: `gemini-*`, `gemma-*`, `models/...`, `projects/...` → `google` (`google-vertex` when `GOOGLE_GENAI_USE_VERTEXAI` is set); LiteLLM names `openai/...` → `openai`; `claude-*` → `anthropic`; else `unknown` |
| `model` | `llm_request.model` |
| `request_id` | generated per model call, the same in both events |
| `body_sha256` (request) | SHA-256 of the JCS form of `llm_request.model_dump(mode="json", exclude_none=True)`: contents, system instruction, tool declarations, generation config |
| `body_sha256` (response) | the same for the final `LlmResponse`; empty bytes on failure |
| `tokens_in`, `tokens_out` | `usage_metadata.prompt_token_count` / `candidates_token_count`; 0 in `llm.request` |
| `cache_read_tokens`, `reasoning_tokens`, `tool_use_prompt_tokens` | `cached_content_token_count`, `thoughts_token_count`, `tool_use_prompt_token_count`, when not zero |
| `message_count`, `tool_count` | number of contents and of declared tools in the request |
| `streaming` | `sse` or `bidi` when the run streams |
| `chunks` | number of streamed chunks before the final response |
| `finish_reason`, `response_model`, `tool_call_count`, `interrupted` | the finish reason, `model_version` when it differs, the number of function calls asked, ADK's interruption flag |
| `duration_ms` | time between the two callbacks |
| `error`, `error_code`, `error_status`, `cancelled` | for a raised error: the exception class, its numeric `code` and its Google API status name (`INVALID_ARGUMENT`, `RESOURCE_EXHAUSTED`, ...). For a response that carries `error_code` (a refusal for safety, a token limit): `error: "model_error"` and the code. Codes are copied only when they are known values (finish reasons, block reasons, API statuses, ADK's own codes, HTTP statuses); anything else becomes `other`. Never `error_message` or the exception message, which can quote the prompt or the answer |

Tool calls:

| Undenia `data` member | Source |
| --- | --- |
| `server` | MCP tools: `mcp:<host[:port]>` of the server URL (never its path, query or credentials), or `mcp:stdio:<command file name>` for local servers (never the directory or the arguments, which can hold paths and tokens). Every other tool: `google-adk:local` |
| `tool`, `tool_type` | the tool name and its ADK class (`FunctionTool`, `AgentTool`, `McpTool`, `RestApiTool`, ...) |
| `call_id` | the function call id (see pairing) |
| `args_sha256` | SHA-256 of the JCS form of `tool_args` |
| `result_sha256` | SHA-256 of the JCS form of `result` (a dict), or of its UTF-8 bytes; when there is none, `result_missing: true` and the hash of empty bytes |
| `status`, `error`, `cancelled` | `ok`, `error` (with the exception class), `cancelled`, or `blocked` (strict refusal) |
| `long_running`, `duration_ms` | ADK's long-running flag; time between the callbacks |

**Settle: tool calls that are not MCP calls.** Local functions, agent tools and other built-in tools are declared as `mcp.call` / `mcp.result` with `server: "google-adk:local"` (the `<tool>:local` convention of the SDK's `trace_tool`) and the ADK class in `tool_type`. Tools that Gemini runs on Google's side (`google_search`, code execution) never reach a tool callback; they show in the response hash only. A dedicated `tool.*` kind would need a SPEC change first; it is listed under open questions.

### Agent identity

The sensor or the gateway attributes each event to the ADK process or to its gateway token, and keeps the agent named by the plugin as `data.declared_agent_id`. The plugin names the agent `<app>/<agent>` (the ADK app name and the agent name), because ADK samples name almost every root agent `root_agent`: the app name keeps two apps apart. `agent_id_format` (`UNDENIA_GOOGLE_ADK_AGENT_FORMAT`, placeholders `{app}` and `{agent}`) changes the pattern, and `agent_id` (`UNDENIA_GOOGLE_ADK_AGENT_ID`) fixes one id for everything. The agent name is `Google ADK agent <agent> (app <app>)`. Sub-agents (transfers, `AgentTool`, workflow agents) get their own id. The plugin keeps one SDK client per agent id (at most 256, least recently used closed first).

### Failure behaviour

Same as the LiteLLM connector. Each callback builds the event and hands it to `Client.emit()`, a bounded in-memory queue drained by a background thread: a callback never waits for the network and never blocks ADK's event loop. Any exception inside the plugin is caught, counted (`stats.errors`, `stats.last_error`) and passed to an optional `on_error`; it never reaches ADK (ADK would otherwise wrap it and stop the run). The plugin never returns a value in the default mode, so it never changes a request, a response or a tool result. `UndeniaPlugin.close()` (called by `Runner.close()` in recent ADK releases) and `shutdown()` flush the queues; the SDK also flushes at interpreter exit (one second at most).

**Strict mode** (`strict=True`, `"tools"` or `"models"`; `UNDENIA_GOOGLE_ADK_STRICT`; `strict_timeout` 2 s by default, `UNDENIA_GOOGLE_ADK_STRICT_TIMEOUT`):

- **Settle: can `before_tool_callback` block a call?** Yes, in every supported release: a returned dict replaces the tool call and becomes the function response the model reads. In strict mode the plugin sends the `mcp.call` with `Client.send_now()` (marked `declared_before_call: true`) from a small worker pool, awaiting it without blocking the event loop, and waits at most `strict_timeout`. If Undenia does not accept it (refused, unreachable, timeout, connector error), the callback returns `{"error": "Undenia could not record this tool call (strict mode), ..."}`: the tool does not run. The refused `mcp.call` (with `strict_refused: true`) and its `mcp.result` (`status: "blocked"`) are queued as usual, so the chain shows the refusal if Undenia comes back.
- **Model calls too.** `before_model_callback` can return an `LlmResponse`, which replaces the model call (ADK then skips the after-model callbacks). In strict mode for models, the plugin sends the `llm.request` the same way and, when it is not accepted, returns `LlmResponse(error_code="UNDENIA_NOT_RECORDED", error_message=...)`: nothing reaches the provider and the agent's turn ends with that error. This gives a strict mode for model calls without the gateway, which most other connectors cannot offer.
- The results (`llm.response`, `mcp.result`) stay in the queue, as in the other connectors' strict modes.

### Strongest setup and the gateway

`undenia-gateway` proxies OpenAI- and Anthropic-style APIs and MCP servers. ADK agents that use LiteLLM models (`LiteLlm(model="openai/...")`, `"anthropic/..."`) can point them at the gateway, which then records each model call with its own key, independently of the plugin. The gateway has no Gemini (`generateContent`) upstream yet, so Gemini calls are recorded by the plugin only; a Gemini upstream kind for the gateway is a follow-up (listed in the pull request). MCP tools that ADK reaches over HTTP can go through the gateway's MCP proxy today.

### OpenTelemetry (alternative path)

ADK also emits OpenTelemetry spans (`invoke_agent`, `call_llm`, `execute_tool`, with GenAI semantic conventions), which the gateway's OTLP receiver (design 0002) can record. That path needs no code, but the span attributes carry the prompt and the response in clear unless the application turns content capture off (`ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS=false`), the receiver sees only what the spans hold, and it cannot refuse a call. The plugin is the recommended path; both can run together.

### Packaging and installation

- PyPI package `google-adk-undenia` (Apache-2.0), depends on `undenia` and `google-adk>=1.9,<3`; Python 3.11 or newer (3.10 reached its end of life in October 2026, and the dependencies ADK resolves there carry known OpenTelemetry advisories).
- Registration: `App(name=..., root_agent=..., plugins=[UndeniaPlugin()])` (ADK 1.14+), or `Runner(..., plugins=[UndeniaPlugin()])`; no code at all with `adk web --extra_plugins google_adk_undenia.UndeniaPlugin` (or `adk api_server`), the plugin reading its settings from `UNDENIA_*` variables.
- Release: tag `integration-google-adk-v<version>` publishes with PyPI trusted publishing (`.github/workflows/release-integration-google-adk.yml`); the tag must match `_version.py`.
- Java ADK (`google/adk-java`) has the same plugin model (`BasePlugin`); a Java connector on the Java SDK is a later story, as the user story says ("Python, then Java").

### Tests

- Mapping tests on the captured fixtures of 1.9.0, 1.40.0 and 2.17.1, replayed through the plugin.
- Plugin tests: one agent per ADK agent, identity options, client eviction, pairing of parallel agents, unmatched callbacks, recovered tool errors recorded once, cancellation, `connector_dropped`, errors contained (broken client factory, broken `on_error`, objects whose attributes raise), a hanging transport does not slow the callbacks, strict mode (accepted, refused, timeout, connector error, concurrency, refused events queued), environment configuration, `close()`.
- A Hypothesis property test with real ADK objects: random prompt, system instruction, answer, tool argument, result, error message, user id and session id strings never appear in the emitted events.
- Integration tests with a real ADK runner and its own `Gemini` model class against the fake Gemini API: non-streamed and streamed tool turns, failed model and tool calls, an `AgentTool` sub-agent, a real MCP server over stdio (`McpToolset`), Undenia down does not break ADK, strict mode blocks a tool and a model call when Undenia is down (the tool does not run, the provider sees nothing) and lets them run when Undenia accepts them, and the event loop keeps running while a strict declaration waits.
- The quickstart example runs in CI against a fake Unix-socket sensor.
- End to end (`e2e/run.py`): ADK with the plugin configured from `UNDENIA_*` variables declares to `undenia-gateway` over TLS with a gateway token (plain, streamed, failed, strict runs), then a strict run against an unreachable Undenia; the export verifies as intact with `undenia-verify` and `undenia-verify-py`, the events are attributed to the token with `declared_agent_id` `<app>/<agent>`, and no prompt, instruction, answer, argument, result, user id or key appears in it.
- CI: ADK 1.9.0 (Python 3.11), the newest 1.x (Python 3.11), the locked 2.17.1 (Python 3.11 and 3.13), the newest release (Python 3.13), plus the end-to-end job; weekly run that opens an issue on failure.

## Security considerations

- The trust model does not change: the plugin declares, the sensor or the gateway chains and signs. Someone who controls the ADK host can omit events or invent declared ones, but cannot alter what is already chained.
- Nothing leaves the process in clear but labels, counts, times and opaque ADK ids (listed above). Session and user ids, which the application chooses, leave as hashes only. Error messages are never copied, and error codes only when they are known values.
- Only the host of an MCP server URL and the file name of a stdio server command are recorded.
- The plugin imports only the SDK and ADK's public plugin and response classes; it reads callback contexts and never changes them. It returns a value only for a strict refusal.
- In strict mode, an Undenia outage stops every tool call (and model call, if chosen) until Undenia is back. That is the purpose of the mode; the default mode never blocks.

## Alternatives

- **Per-agent callbacks** (`before_model_callback=` on each `LlmAgent`): same arguments, but every agent and sub-agent must be wired by hand, and one forgotten agent is invisible. The plugin covers the whole app.
- **OpenTelemetry through the gateway's OTLP receiver**: see above.
- **Gateway only**: records LiteLLM-routed model calls signed by construction, but no tool call, and no Gemini call today.
- **Wrapping `BaseLlm`** (a model wrapper): sees model calls only and changes the agent definition.

## Open questions

- A `tool.call` / `tool.result` kind for tools that are not MCP calls (SPEC change), instead of `server: "google-adk:local"`.
- A Gemini upstream kind in `undenia-gateway`, so that Gemini calls are also recorded independently of the plugin.
- Live (`run_live`, bidirectional streaming) sessions: the callbacks fire per server message; the plugin declares them, but this mode is not covered by the tests yet.
- The Java ADK connector (next story), and a docs pull request to ADK's observability pages after the first release (phase 4, through the project's usual channels).
