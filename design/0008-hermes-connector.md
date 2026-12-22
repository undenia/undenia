# 0008 — Hermes Agent connector

- Status: Draft
- Authors: The Undenia Authors
- Discussion: the pull request that adds this file (user story #57)

## Summary

`hermes-undenia` is a Python plugin for [Hermes Agent](https://github.com/NousResearch/hermes-agent) (Nous Research, MIT). It registers on Hermes' plugin hooks and turns every model call and every tool call of the agent into Undenia **declared** events: `llm.request` / `llm.response` and `mcp.call` / `mcp.result` (SPEC §6). The events go to the local sensor or to the gateway through the existing Python SDK `Client`, which hashes every body before it leaves the process. Hermes becomes a witness. It never signs anything. A strict mode blocks tool calls that cannot be recorded. Model calls that must not happen unrecorded go through `undenia-gateway`, which Hermes can use as an OpenAI-compatible endpoint.

## Motivation

Hermes Agent is a popular autonomous agent that acts on its user's behalf from a terminal, a desktop app and many messaging platforms (Telegram, Discord, Slack, WhatsApp, ...). Its users need to show afterwards what the agent did: which model it asked, which tools it ran, with which inputs and outputs. One plugin covers every surface, because all of them run the same agent loop and fire the same plugin hooks.

## Design

### Versions investigated

| Hermes Agent | Where | Python | Notes |
| --- | --- | --- | --- |
| 0.13.0 – 0.15.2 | PyPI | 3.11 – 3.13 | `pre/post_api_request`, `pre/post_tool_call`, but no `api_request_error`: failed model calls are invisible |
| **0.16.0** | PyPI | 3.11 – 3.13 | **lowest supported**: first release with `api_request_error` |
| **0.19.0** | PyPI | 3.11 – 3.13 | last release on PyPI; the locked version in `uv.lock` |
| 0.20 – 0.21.5 (tags `v2026.7.30` … `v2026.9.24`) | Git only | 3.11 – 3.14 | Hermes stopped publishing wheels: `setup.py` refuses to build one |
| **1.0.6** (main, `9d3cb1c5`, 22 December 2026) | Git only | 3.14 | newest; adds `on_tool_start`, `pre/post_auxiliary_call`, `conversation_id`; sessions run in a background gateway process; plugins live in an environment built by Hermes' package manager (PM) |

All three supported points were run headless (`hermes chat -Q -q <prompt>`) against a fake OpenAI-compatible provider. The hook arguments of five scenarios (model call, streamed model call that asks for a tool, failed model call, tool call, failed tool call) were captured and stored, with their content replaced, in `integrations/hermes/tests/fixtures/hermes-{0.16.0,0.19.0,1.0.6}.json` (`tests/fixtures/capture.py` captures them again). Hermes always streams from the provider when it can; the hooks receive the assembled response, so streamed and non-streamed calls look the same.

### Which Hermes surface

Hermes has four hook systems. Only the plugin hooks see model requests, responses and tool calls in every surface:

| Surface | Sees | Decision |
| --- | --- | --- |
| Plugin hooks (`ctx.register_hook`, Python, in process) | model requests and responses per provider attempt, failures, tool arguments and results, in the CLI, TUI, Desktop, messaging gateway and cron | **used** |
| Gateway event hooks (`~/.hermes/hooks/<name>/HOOK.yaml` + `handler.py`) | lifecycle events (`agent:start`, `agent:step`, commands) of the messaging gateway only; no request or response bodies; never loaded by the CLI | not used |
| Shell hooks (`hooks:` in `config.yaml`) | the same events as plugin hooks, as JSON on a subprocess's stdin | not used: one process per event is slow, and the JSON carries the raw content to another program |
| Outbound webhooks (`hooks.outbound`) | lifecycle events pushed over HTTP | not used: the payload would leave the process before hashing |

### Hooks

| Hermes hook | Fires | Use |
| --- | --- | --- |
| `pre_api_request` | before each provider attempt of the agent loop | `llm.request` |
| `post_api_request` | after a normalized provider response (streamed or not) | `llm.response` |
| `api_request_error` | after each failed provider attempt (0.16+) | `llm.response` with `error` |
| `pre_auxiliary_call` / `post_auxiliary_call` | side calls: session titles, compression, vision, mixture of agents, plugin side questions (1.x) | `llm.request` / `llm.response` with `auxiliary: true`, `aux_task` |
| `pre_tool_call` | before every tool call, built-in, plugin or MCP; can block it | `mcp.call`; in strict mode, the blocking decision |
| `post_tool_call` | after every tool call: success, error, blocked, cancelled, timeout | `mcp.result` |

The plugin registers only the hooks the running Hermes lists in `hermes_cli.plugins.VALID_HOOKS`, so one package covers 0.16 to 1.x.

**Settle: which plugin hook gives tool arguments and results?** `pre_tool_call` gives the tool name, the arguments (`args`, a dict) and the model's `tool_call_id`; `post_tool_call` gives the same plus `result` (always a string, usually JSON), `status`, `error_type`, `error_message`, `duration_ms` and, on a stop or deadline, `cancellation`. `on_tool_start` (1.x) sees only approved calls and the final arguments; it is not used, so that a call blocked by another plugin still has its `mcp.call`, and its `mcp.result` says `status: "blocked"`.

**Settle: is a hook blocking (for a strict mode)?** `pre_tool_call` is: a `{"action": "block", "message": ...}` return stops the tool and gives the message to the model. Hermes also treats a `pre_tool_call` callback that raises or runs longer than `plugins.hook_callback_timeout` (30 s) as a block: the plugin's `pre_tool_call` therefore never raises and never waits in the default mode. The model hooks (`pre_api_request` and the others) are observers: Hermes ignores their return value and swallows their exceptions, so no plugin can refuse a model call. Strict mode for model calls is the gateway setup below.

### Mapping

Model calls (`pre_api_request`, `post_api_request`, `api_request_error`, and the auxiliary hooks):

| Undenia `data` member | Source |
| --- | --- |
| `provider` | `provider` (Hermes' provider id: `openrouter`, `anthropic`, `custom`, ...), else `"unknown"` |
| `model` | `model` |
| `request_id` | `api_request_id` (`<session>:<task>:<turn>:api:<n>`, one per agent-loop request), else `<turn>:api:<api_call_count>` |
| `body_sha256` (request) | SHA-256 of the JCS form of `request.body` (the request body Hermes sends, with the client objects removed and secrets redacted by Hermes), else of `request_messages` |
| `body_sha256` (response) | SHA-256 of the JCS form of the `response` envelope (model, finish reason, assistant message with its tool calls, usage), else of `assistant_message`; empty bytes on failure |
| `tokens_in`, `tokens_out` | `usage.input_tokens` / `usage.output_tokens` (else `prompt_tokens` / `completion_tokens`); 0 in `llm.request` |
| `cache_read_tokens`, `cache_write_tokens`, `reasoning_tokens` | same names in `usage`, when not zero |
| `api_mode`, `api_call_count`, `retry_count`, `message_count`, `tool_count`, `approx_input_tokens`, `finish_reason`, `response_model` (when it differs), `tool_call_count` | same names (counts and labels only) |
| `api_host` | host and port of `base_url`; never its path or query |
| `session_id`, `turn_id`, `task_id`, `platform` | same names: opaque Hermes ids and the surface (`cli`, `telegram`, `local`, ...) |
| `started_at`, `ended_at`, `duration_ms` | `started_at`, `ended_at`, `api_duration` |
| `error`, `error_code`, `error_reason`, `retryable` | `error.type` (exception class), `status_code`, `reason` (Hermes' classification: `rate_limit`, `format_error`, ...), `retryable`. Never `error.message`, which can quote the prompt or the provider's answer |
| `auxiliary`, `aux_task` | auxiliary hooks only |
| `via` | `{"name": "hermes-agent", "version": <hermes-agent version>}`. Not `source`, which the sensor and the gateway reserve |

Never copied: `user_message`, `system_prompt`, `conversation_history`, `request_messages`, `assistant_message`, `middleware_trace`, `moa_references`, headers, keys.

Tool calls (`pre_tool_call`, `post_tool_call`):

| Undenia `data` member | Source |
| --- | --- |
| `server`, `tool` | `mcp__<server>__<tool>` names (MCP tools, toolset `mcp-<server>`) are split into server and tool; every other tool gets `server: "hermes:local"` and its own name |
| `toolset` | the tool's toolset in Hermes' registry (`file`, `terminal`, `web`, `mcp-github`, ...), when known |
| `call_id` | `tool_call_id` (the model's id); for calls made outside a model turn, `<turn or session>:<tool>:<first 16 characters of args_sha256>`, computed the same way by both hooks |
| `args_sha256` | SHA-256 of the JCS form of `args` |
| `result_sha256` | SHA-256 of `result` (UTF-8); when there is none, `result_missing: true` and the hash of empty bytes |
| `status`, `error` | Hermes' `status`; when it is not `ok`, `error` is `error_type` (else the status). Never `error_message` |
| `duration_ms`, `cancellation_issuer`, `cancellation_phase` | same names |
| `api_request_id`, `session_id`, `turn_id`, `task_id` | link the tool call to the model request that asked for it |

**Settle: tool calls that are not MCP calls.** They are declared as `mcp.call` / `mcp.result` with `server: "hermes:local"` (the `<tool>:local` convention of the SDK's `trace_tool`) and the Hermes toolset in `toolset`. A dedicated `tool.*` kind would need a SPEC change first; it is listed under open questions.

### Agent identity

The sensor or the gateway attributes each event to the Hermes process or to its gateway token, and keeps the agent named by the plugin as `data.declared_agent_id`. The plugin names the agent after the Hermes profile, read at each event with `hermes_cli.profiles.get_active_profile_name()` (the function behind `ctx.profile_name`): `hermes -p coder` is `coder`. The default profile and an unrecognised `HERMES_HOME` (`default`, `custom`) are recorded as `hermes` (`UNDENIA_HERMES_DEFAULT_AGENT`). `UNDENIA_HERMES_AGENT_ID` overrides the name for every profile. The agent name is `Hermes Agent (<profile>)`. A Hermes 1.x gateway serves every profile of a home in one process: the plugin keeps one SDK client per agent (at most 64, least recently used closed first), so each profile gets its own agent.

### Failure behaviour

Same as the LiteLLM connector. Every hook builds the event and hands it to `Client.emit()`, a bounded in-memory queue drained by a background thread: a hook never waits for the network. Any exception inside the plugin is caught, counted (`stats.errors`, `stats.last_error`) and passed to an optional `on_error`; it never reaches Hermes. The number of events lost so far (queue full, delivery failed, rejected) is chained in the next events as `connector_dropped`. In Hermes 1.x the plugin runs in the long-lived gateway process; in older releases the SDK flushes at interpreter exit (one second at most).

**Strict mode** (`UNDENIA_HERMES_STRICT=true`, `strict_timeout` 2 s by default, at most 25 s to stay under Hermes' 30 s hook timeout): `pre_tool_call` sends the `mcp.call` with `Client.send_now()`, marked `declared_before_call: true`, from a small worker pool, and waits at most `strict_timeout`. If the sensor or the gateway does not accept it, the hook returns a `block` directive with a message that says why. The tool does not run; the model reads the message. `mcp.result` and the model events stay in the queue as usual.

### Strongest setup: the gateway in front of the provider

Hermes works with any OpenAI-compatible endpoint (`model.provider: custom`, `model.base_url`), so `undenia-gateway` can sit between Hermes and the provider: the gateway holds the provider key, records each request and response with its own key and refuses a call it cannot record. That is the strict mode for model calls, and the only one: a plugin cannot refuse a model call. The plugin stays useful next to it: it adds the tool calls, the profile, and the session and turn ids. The end-to-end check runs exactly this setup.

### Packaging and installation

- PyPI package `hermes-undenia` (Apache-2.0, depends only on `undenia`). It does **not** depend on `hermes-agent`: it runs inside Hermes' environment, whose packages Hermes pins exactly.
- Entry point `hermes_agent.plugins: undenia = hermes_undenia`, for Hermes installed with pip or uv (0.16 – 0.19, Nix, custom environments): `pip install hermes-undenia` then `hermes plugins enable undenia`.
- A directory plugin in `integrations/hermes/plugin/` (`plugin.yaml`, a two-line `__init__.py`, and a `pyproject.toml` whose only dependency is `hermes-undenia`) for Hermes 1.x, where plugins live in an environment built by Hermes' package manager, which does not see packages installed next to Hermes: `hermes plugins install undenia/undenia/integrations/hermes/plugin --enable`. Hermes reads the `pyproject.toml` and installs `hermes-undenia` from PyPI. This path works once the package is published.
- Configuration through `UNDENIA_*` environment variables, which Hermes loads from `~/.hermes/.env`.
- Release: tag `integration-hermes-v<version>` publishes with PyPI trusted publishing (`.github/workflows/release-integration-hermes.yml`); the tag must match `_version.py` and `plugin/plugin.yaml`.
- A proposal to `NousResearch/hermes-official-plugins` (or the Hermes plugin catalog) is left to the maintainers (phase 4). Hermes' contribution policy keeps third-party product integrations in standalone repositories, so the catalog is the likely route.

### Tests

- Unit tests of the mapping on the captured fixtures of 0.16.0, 0.19.0 and 1.0.6.
- Plugin tests: hook registration per Hermes version, delivery, one agent per profile, client eviction, `connector_dropped`, errors contained (broken client factory, broken `on_error`, unencodable arguments), a transport that hangs does not slow the hooks, strict mode (accepted, refused, timeout, connector error, concurrency).
- A Hypothesis property test: random prompt, answer, tool argument, result and error strings never appear in the emitted events.
- Integration tests with a real Hermes, headless, and a fake OpenAI-compatible provider (no network, no key): a tool turn declared in order with the profile as agent and no content in the events; a failed model call; Undenia down does not break Hermes; strict mode blocks a `write_file` call when Undenia is down (the file is not written) and lets it run when Undenia accepts it.
- End to end (`e2e/run.py`): Hermes → `undenia-gateway` → fake provider, the plugin declaring to the same gateway over TLS, then a strict run with Undenia unreachable; the export verifies as intact with `undenia-verify` and `undenia-verify-py`, and no prompt, answer, file content, path or key appears in it.
- CI: Hermes 0.16.0 (Python 3.11), the locked 0.19.0 (Python 3.11 and 3.13), Hermes from Git main (Python 3.14) for the tests and the end-to-end check; weekly run that opens an issue on failure.

## Security considerations

- The trust model does not change: the plugin declares, the sensor or the gateway chains and signs. Someone who controls the Hermes host can omit events or invent declared ones, but cannot alter what is already chained. The gateway setup records model calls independently of Hermes.
- Nothing leaves the process in clear but labels, counts, times and opaque Hermes ids (listed above). Error messages, which can quote prompts or provider answers, are never copied: only the exception class, the HTTP status and Hermes' classification.
- `platform` and the Hermes session id are kept: they tell where the agent acted. Messaging chat ids and user names are not in the hooks the plugin reads and are never copied.
- The plugin imports only the SDK and, lazily, two Hermes functions (the profile name and the tool registry). It registers no tool, command or middleware, and asks for no Hermes capability.
- In strict mode, an Undenia outage blocks every tool call until Undenia is back. That is the purpose of the mode; the default mode never blocks.

## Alternatives

- **Gateway only** (no plugin): records model calls signed by construction, but not the tool calls, which never leave Hermes, nor the profile. Recommended together with the plugin, not instead of it.
- **Gateway event hooks, shell hooks, outbound webhooks**: see "Which Hermes surface".
- **`llm_http_response`** (1.x): sees only response headers. Not useful for evidence.
- **`on_tool_start` instead of `pre_tool_call`**: fail-open by design, but misses blocked calls and does not exist before 1.x. `pre_tool_call` is needed for strict mode anyway.
- **Plugin middleware** (request and execution middleware, registered from `register(ctx)`): execution middleware wraps the actual model call and could refuse it, which would give strict mode for model calls without the gateway. Middleware changes what Hermes does rather than observing it, and its contract differs between releases; left as an open question.

## Open questions

- A `tool.call` / `tool.result` kind for tools that are not MCP calls (SPEC change), instead of `server: "hermes:local"`.
- Strict mode for model calls with Hermes execution middleware, if maintainers want it without the gateway.
- Testing under `plugins.isolation: host` (plugins in a separate process).
- Whether to propose the plugin to the Hermes plugin catalog or `NousResearch/hermes-official-plugins` (phase 4, through the project's discussions).
