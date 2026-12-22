# Undenia connector for OpenClaw

[![Tested with OpenClaw 2026.11.1 to latest](https://img.shields.io/badge/tested%20with%20OpenClaw-2026.11.1%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#openclaw) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-openclaw.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-openclaw.yml?query=event%3Aschedule)

`@undenia/openclaw` is a native [OpenClaw](https://github.com/openclaw/openclaw) plugin. It records every model call and every tool call of your OpenClaw agents as [Undenia](https://undenia.com) evidence, so you can prove afterwards what the agents did, when, for which agent and with which inputs and outputs (by hash). You don't change how your team uses OpenClaw.

| OpenClaw hook | Undenia event |
| --- | --- |
| `llm_input` (a model attempt starts) | `llm.request` |
| `llm_output` (the attempt ends, successful or not) | `llm.response` |
| `before_tool_call` | `mcp.call` (strict mode: the call is blocked if the event is not accepted in time) |
| `after_tool_call` | `mcp.result` |

The events go to the local Undenia sensor or to `undenia-gateway`. The sensor or the gateway chains and signs them. OpenClaw never signs anything.

> Status: alpha, tracked in [#56](https://github.com/undenia/undenia/issues/56). Design: [`design/0007-openclaw-connector.md`](../../design/0007-openclaw-connector.md).

## Install

```bash
openclaw plugins install @undenia/openclaw     # from npm (or: clawhub:@undenia/openclaw)
openclaw plugins enable undenia
```

OpenClaw 2026.11.1 or newer (the oldest release line OpenClaw still supports, `extended-stable`), Node.js 24.16 or newer. CI tests 2026.11.1, the version the plugin is built against (2026.12.17) and the newest release every week.

During install, OpenClaw asks you to approve the plugin's capabilities. The plugin requests read access to conversations (`contracts.conversationAccess`), because `llm_input` and `llm_output` are conversation hooks. It only hashes what it reads. If you load the plugin from a folder (`plugins.load.paths`) instead of installing it, grant that access in the config instead: `"hooks": { "allowConversationAccess": true }` below. Without it, tool calls are still recorded, model calls are not.

## Configure

In `openclaw.json`:

```json
{
  "plugins": {
    "entries": {
      "undenia": {
        "enabled": true,
        "hooks": { "allowConversationAccess": true },
        "config": { "endpoint": "https://gateway.example.com" }
      }
    }
  }
}
```

and in the environment of the OpenClaw Gateway (or of `openclaw agent exec`):

```bash
export UNDENIA_TOKEN=<gateway token>     # from `undenia-gateway token --agent openclaw-host ...`
```

With the local sensor, nothing is needed: the default endpoint is the sensor's socket.

| Setting (`config`) | Environment | Default |
| --- | --- | --- |
| `endpoint`: `unix://PATH`, `pipe://NAME` or `https://HOST[:PORT]` | `UNDENIA_ENDPOINT` | local sensor (`unix:///run/undenia/sdk.sock` on Linux, `unix:///var/run/undenia/sdk.sock` on macOS, `pipe://undenia-sdk` on Windows) |
| `token`: gateway bearer token. Prefer the environment variable. | `UNDENIA_TOKEN` | none |
| `strict`: block tool calls that cannot be recorded | `UNDENIA_OPENCLAW_STRICT` | `false` |
| `strictTimeoutMs`: how long strict mode waits, 100 to 14000 | none | `2000` |
| `agentId`: agent id declared for every event | `UNDENIA_OPENCLAW_AGENT_ID` | the OpenClaw agent id, else the session id |
| `recordModelCalls` / `recordToolCalls` | none | `true` / `true` |
| `queueSize`: events kept in memory per agent | none | `1000` |
| `timeoutMs`: transport timeout per batch | none | 5000 (gateway), 2000 (sensor) |

`UNDENIA_CA_FILE`, `UNDENIA_CLIENT_CERT` and `UNDENIA_CLIENT_KEY` work as in the [TypeScript SDK](../../sdks/typescript/README.md) (private CA, mTLS). OpenClaw validates the settings against `openclaw.plugin.json` before loading the plugin.

## What leaves the OpenClaw process

Only hashes. The system prompt, the prompt and the history of a model attempt, the assistant's answer, tool arguments, tool results and error messages become SHA-256 values of their canonical JSON form (RFC 8785). The events also carry:

- provider, model, token counts, stop reason, harness, number of provider requests of the attempt, the provider's response id;
- for tools: the tool name, the MCP server name (for tools of MCP servers configured in OpenClaw, named `<server>__<tool>`, else `openclaw:local`), OpenClaw's tool call id, the duration;
- OpenClaw's run id and session id, the run trigger (`user`, `cron`, ...), and `via: {"name": "openclaw", "version": <OpenClaw version>}`;
- for failures: the error type and code of the provider (`server_error`, `429`...) or `tool_error`, never the message.

Nothing else is copied: no session key (it can contain a phone number or a channel id), no sender, no channel, no workspace path.

The connector never breaks or slows OpenClaw in the default mode. Events go into a bounded in-memory queue and are sent in the background; errors are counted and logged as warnings, never raised into OpenClaw. If the queue is full, the newest event is dropped and counted, and the total is chained in the following events as `connector_dropped`. The queue is flushed when the Gateway stops and before a one-shot `openclaw agent exec` exits.

## Strict mode

With `"strict": true`, the `before_tool_call` handler sends the `mcp.call` event at once and waits until the sensor or the gateway accepts it. If that fails or takes longer than `strictTimeoutMs`, the plugin returns a block decision: the tool does not run, and the model receives *"Undenia strict mode: this tool call could not be recorded as evidence, so it was blocked."* An `mcp.result` with `error: "blocked_by_undenia_strict_mode"` is queued for when Undenia is back. If the plugin cannot even reach its configuration (a bad endpoint), strict mode blocks every tool call.

The handler runs with a very low priority, after the other plugins' tool policies: a call another plugin blocks is not declared, and the connector is the last gate before the call runs. Strict mode covers tool calls. OpenClaw's model hooks only observe, so model calls are recorded but never blocked; to refuse model calls that cannot be recorded, route them through `undenia-gateway`, which fails closed.

## Overhead

`pnpm bench` (Node.js 24, 1,000 calls, connector sending to a local Unix socket, shared 2 vCPU machine):

| | p50 | p99 |
| --- | --- | --- |
| Default mode: `before_tool_call` + `after_tool_call` handlers | 0.06 ms | 2.5 ms |
| Strict mode: `before_tool_call`, declaration accepted | 0.08 ms | 1.6 ms |

Strict mode adds the round trip to the sensor or the gateway.

## Limits

- OpenClaw emits these hooks for the runtimes it owns: the embedded runtime (the default, and `openclaw agent exec`) and the CLI backends such as `claude-cli` (OpenClaw 2026.11 and 2026.12). Where a runtime does not emit a hook, nothing is recorded for it. Known gaps, from OpenClaw's documentation: native tools of nested `Agent` or `Workflow` descendants of a CLI backend reach `before_tool_call` but not `after_tool_call` (an `mcp.call` without `mcp.result`); the Codex harness relays only some native tool events; incognito sessions emit no `llm_input` / `llm_output`. Older OpenClaw documentation said that plugin hooks do not fire at all when a model runs on the delegated Claude CLI runtime: if you run such a version or runtime, route the model traffic through `undenia-gateway` so that the calls are still observed.
- One `llm.request` / `llm.response` pair per model attempt, not per HTTP request: an attempt that calls tools makes several provider requests (`provider_calls`). `undenia-gateway` records every provider request when it is on the path.
- An `mcp.call` without `mcp.result` means the call was declared but did not run or was not reported: a later plugin blocked it, a human denied the approval, OpenClaw stopped, or the runtime does not report results.
- The connector only knows what OpenClaw tells its plugins, and a plugin runs inside the OpenClaw process: someone who controls that host can leave calls out (see below).

## Trust model, in plain words

OpenClaw is a witness. Its events are *declared*. Undenia chains and signs them on arrival, attributes them to the OpenClaw process (sensor) or to its gateway token (gateway), and keeps the agent named by the plugin as `declared_agent_id`. Nobody can change or remove them afterwards. Someone who controls the OpenClaw host could still leave calls out or make some up. If you need evidence that is signed by construction, also put [`undenia-gateway`](../../gateway/README.md) between OpenClaw and the providers: the gateway records what really left for the provider, with its own key, and the plugin adds the tool calls and which agent asked.

## Try it with Docker Compose

[`examples/compose/`](examples/compose/) runs OpenClaw with the plugin and `undenia-gateway` behind TLS, on one machine.

## Development

```bash
(cd ../../sdks/typescript && pnpm install && pnpm build)   # the plugin uses the SDK of this repository
pnpm install
pnpm check                      # typecheck, lint, unit tests with coverage, build
OPENCLAW_BIN=$(command -v openclaw) pnpm test:integration   # a real OpenClaw, fake provider, no network
python3 e2e/run.py --bin-dir ../../target/debug --openclaw-bin "$(command -v openclaw)"
```

The unit tests replay hook payloads captured from real OpenClaw runs (`test/fixtures/`, content replaced by markers; see `scripts/capture-plugin/` and `scripts/scrub-fixtures.mjs`). OpenClaw itself is not a dependency of the package: the host provides `openclaw/plugin-sdk/plugin-entry` at load time, and CI installs OpenClaw separately.

Publishing: npm with provenance (`.github/workflows/release-integration-openclaw.yml`, tag `integration-openclaw-v*`) and ClawHub (`.github/workflows/release-integration-openclaw-clawhub.yml`, run by hand).

## License

Apache-2.0. See [LICENSE](LICENSE).
