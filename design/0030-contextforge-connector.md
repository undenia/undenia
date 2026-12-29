# 0030 — ContextForge connector

- Status: Draft
- Authors: The Undenia Authors
- Discussion: the pull request that adds this file (user story #76)

## Summary

`contextforge-undenia` is a plugin for [ContextForge](https://github.com/IBM/mcp-context-forge) (IBM, Apache-2.0), an MCP gateway that federates MCP servers and exposes REST, gRPC and A2A services as tools. `UndeniaPlugin` implements ContextForge's `tool_pre_invoke` and `tool_post_invoke` hooks and turns every tool invocation into Undenia **declared** events, `mcp.call` and `mcp.result` (SPEC §6), sent to the local sensor or to `undenia-gateway` through the Python SDK. ContextForge becomes a witness: it never signs anything. An optional strict mode refuses the calls that Undenia does not accept.

## Motivation

Companies use ContextForge as the single door between their agents and their tools. That is a good place for evidence: one entry in the gateway's configuration covers every agent and every tool, whatever framework the agents use, and an agent cannot hide a call that goes through the gateway.

## Design

### Versions investigated

| ContextForge | Released | Plugin framework | Notes |
| --- | --- | --- | --- |
| 1.0.0 to 1.0.6 | before August 2026 | `mcpgateway.plugins.framework`, in the gateway | not supported: another import path and other mode names |
| **1.0.7** | 5 August 2026 | `cpex` 0.1.2 | **lowest supported**: first release on the external `cpex` package |
| **1.1.4** | 22 December 2026 | `cpex` 0.1.5 | newest, **locked in `uv.lock`** |

Both supported points were run in front of a small MCP server on loopback. The hook payloads of a successful call and of a failed one were captured in `integrations/contextforge/tests/fixtures/`; `tests/fixtures/capture.py` captures them again.

**Settle: plugin API stability.** The two hooks have the same names, payloads (`name`, `args`, `headers`; `name`, `result`) and context members in both releases. Three details matter:

- `payload.args` and `payload.result` are copy-on-write dictionaries. `json.dumps` and Pydantic see them as **empty**; the mapping reads them through `items()`, and a test holds this.
- `global_context.user` is a mapping with the user's profile, or a string in some paths.
- URLs in the metadata are Pydantic objects, not strings.

**Settle: plugin catalogue.** ContextForge loads any importable class named in `kind`; a plugin needs no registration. A proposal to its catalogue is phase 4 of the story.

### Hooks

| ContextForge | Fires | Use |
| --- | --- | --- |
| `tool_pre_invoke` | before each attempt to run a tool, after access control | `mcp.call`; in strict mode, the blocking decision |
| `tool_post_invoke` | after the tool answered; also after a timeout or an exception, with a result whose `isError` is true | `mcp.result` |

**Pairing.** ContextForge gives each plugin a private context that lasts from the first hook to the second. The plugin puts there the `call_id` it generates (`cf-<uuid4>`), the arguments' hash and the start time. A retry is a new call with its own pair of events. After a timeout ContextForge can run the second hook twice: the result is recorded once. A result without a call is recorded with `call_missing: true`.

**Order.** The recommended priority is the last one, so that the recorded arguments are those sent to the tool after the other plugins (redaction, rewriting), and the recorded result the one returned to the agent. The cost: a call that another plugin refuses before is not recorded. It did not run.

**Dry run.** `preview` runs only the hooks of plugins tagged `preview_safe`; the documentation says not to tag this one.

### Mapping

| Undenia `data` member | Source |
| --- | --- |
| `server` | MCP tools: `mcp:<host[:port]>` of the federated server's URL, as in the other connectors, never its path, query or credentials. Other tools: `contextforge:local` |
| `server_name` | the federated server's name in ContextForge (its slug) |
| `tool`, `gateway_tool` | the tool's own name (`original_name`), and the name ContextForge gives it (`<server>-<tool>`) |
| `tool_type` | `mcp`, `rest`, `grpc`, `a2a`; anything else becomes `unknown` |
| `call_id` | generated, the same in both events |
| `args_sha256` | SHA-256 of the JCS form of the arguments (`{}` when there are none) |
| `result_sha256` | SHA-256 of the JCS form of the result, without the members that ContextForge leaves empty (`structuredContent`, `_meta`, `annotations`), so that the hash does not depend on the release |
| `status`, `error`, `error_code` | `ok`, `error` with `tool_error` and the HTTP status code when ContextForge gives one, or `blocked` (strict refusal). Never an error message |
| `duration_ms` | time between the two hooks |
| `user_sha256`, `request_sha256` | SHA-256 of the user (an e-mail address) and of the correlation id, which the client can choose |
| `team_id`, `server_id` | ContextForge's random ids, when set |
| `via` | `{"name": "contextforge", "version": <version>}` |
| `connector_dropped` | number of events lost so far, when not zero |

### Agent identity

The sensor or the gateway attributes each event to the ContextForge process or to its gateway token. The plugin names one agent, `contextforge` by default (`agent_id`), kept as `declared_agent_id`: ContextForge knows its callers as users, not as agents, and says who called in `user_sha256`. One agent id per user would put personal identifiers in clear.

### Failure behaviour

As in the other connectors: the hooks only queue events, any exception inside the plugin is caught and counted, and nothing changes the call or its result. `shutdown()`, which ContextForge calls when it stops, sends the queue.

**Strict mode.** `tool_pre_invoke` sends the `mcp.call` at once (`declared_before_call: true`) from a worker thread and waits at most `strict_timeout`. If Undenia does not accept it, the hook returns a violation, `UNDENIA_NOT_RECORDED`, and ContextForge refuses the call. ContextForge runs no post hook then, so the plugin queues both the refused call (`strict_refused: true`) and a result with `status: "blocked"`: the chain shows the refusal if Undenia comes back.

Two ContextForge settings could defeat strict mode in silence:

- a mode other than `sequential` or `concurrent` ignores refusals: the plugin refuses to load with `strict` in such a mode;
- a plugin that does not load is skipped by default. The documentation asks for `PLUGINS_FAIL_ON_PLUGIN_ERROR=true`, which stops ContextForge instead (the same setting in the YAML file has no effect in 1.0.7 and 1.1.4), and an unknown setting (a mistyped `strict`) is a loading error.

### Packaging

PyPI package `contextforge-undenia` (Apache-2.0, Python 3.12 and 3.13), installed in ContextForge's environment and named in `plugins/config.yaml`. Release: tag `integration-contextforge-v<version>`, trusted publishing.

### Tests

Mapping and plugin tests on the captured fixtures; a property test that no content reaches an event; integration tests that start a real ContextForge with the example configuration (recorded calls, strict refusal, Undenia down, plugin that cannot load); an end-to-end script through `undenia-gateway`, checked with both verifiers. CI runs 1.0.7, the locked version on Python 3.12 and 3.13, and the newest release weekly.

## Security considerations

- The trust model does not change: ContextForge declares, the sensor or the gateway chains and signs. Someone who controls the ContextForge host can omit or invent declared events, not change what is chained.
- Nothing leaves in clear but the labels listed above. The hooks also receive the request headers and the federated server's credentials: the plugin never reads them.
- In strict mode an Undenia outage stops every tool call until Undenia is back. That is the purpose of the mode.

## Alternatives

- **OpenTelemetry**: ContextForge exports spans of its tool calls, which the gateway's receiver could record, but they can carry content and cannot refuse a call.
- **An external plugin server** (cpex can call plugins over MCP or gRPC): one more service to run, and ContextForge's failure settings would decide whether evidence is optional.
- **`undenia-gateway` in front of or behind ContextForge**: it proxies MCP too and signs what it observes itself. Both can be combined; the plugin adds the tool's real server and the user.

## Open questions

- Prompt and resource hooks (`prompt_post_fetch`, `resource_post_fetch`): SPEC §6 has no kind for them.
- `tool.*` kinds (design 0012) for the REST, gRPC and A2A tools.
