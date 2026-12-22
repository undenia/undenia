# Undenia connector for Hermes Agent

[![Tested with Hermes Agent 0.16.0 to 0.19.0, main](https://img.shields.io/badge/tested%20with%20Hermes%20Agent-0.16.0%20to%200.19.0%2C%20main-informational)](https://docs.undenia.com/latest/en/reference/connectors/#hermes-agent) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-hermes.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-hermes.yml?query=event%3Aschedule)

`hermes-undenia` is a [Hermes Agent](https://github.com/NousResearch/hermes-agent) plugin that records every model call and every tool call of the agent as [Undenia](https://undenia.com) evidence. You don't change how you use Hermes: you install the plugin and enable it.

Each call becomes two declared events (SPEC §6):

| Hermes hook | Undenia events |
| --- | --- |
| `pre_api_request` / `post_api_request` (every provider attempt of the agent loop, streamed or not) | `llm.request` + `llm.response` |
| `api_request_error` (a failed provider attempt) | `llm.request` + `llm.response` with `error` and `error_code` |
| `pre_auxiliary_call` / `post_auxiliary_call` (titling, compression, vision and other side calls, Hermes 1.x) | `llm.request` + `llm.response` with `auxiliary: true` |
| `pre_tool_call` / `post_tool_call` (built-in, plugin and MCP tools) | `mcp.call` + `mcp.result` |

The events go to the local Undenia sensor or to the Undenia gateway. The sensor or the gateway chains and signs them. Hermes never signs anything.

> Status: alpha, tracked in [#57](https://github.com/undenia/undenia/issues/57). Design: [`design/0008-hermes-connector.md`](../../design/0008-hermes-connector.md).

## Install

Hermes Agent 0.16 or newer. Hermes 1.x installs plugins with its own package manager; Hermes 0.16 to 0.19 (the releases on PyPI) use entry points.

**Hermes 1.x** (shell installer, Desktop, Docker):

```bash
hermes plugins install undenia/undenia/integrations/hermes/plugin --enable
```

Hermes installs the `hermes-undenia` package from PyPI into its environment. Pin a commit with `--ref <full commit sha>` for a reproducible install.

**Hermes installed with pip or uv** (0.16 to 0.19, or your own environment):

```bash
pip install hermes-undenia      # in the environment that runs Hermes
hermes plugins enable undenia
```

Then tell the plugin where to send the events, in `~/.hermes/.env` (or the profile's `.env`):

```bash
UNDENIA_ENDPOINT=unix:///run/undenia/sdk.sock    # the local sensor, or https://gateway.example.com
UNDENIA_TOKEN=...                                # gateway token, with the gateway only
```

Restart Hermes (`hermes gateway restart` on Hermes 1.x) so that the plugin is loaded.

## Configuration

Environment variables, read once when Hermes loads the plugin:

| Variable | Meaning | Default |
| --- | --- | --- |
| `UNDENIA_ENDPOINT` | Where events go | local sensor socket or pipe |
| `UNDENIA_TOKEN` | Gateway bearer token | none |
| `UNDENIA_HERMES_AGENT_ID` | Agent id for every profile | the Hermes profile name |
| `UNDENIA_HERMES_DEFAULT_AGENT` | Agent id of the default profile | `hermes` |
| `UNDENIA_HERMES_AUXILIARY` | Record auxiliary model calls | `true` |
| `UNDENIA_HERMES_STRICT` | Block tool calls that cannot be recorded | `false` |
| `UNDENIA_HERMES_STRICT_TIMEOUT` | How long strict mode waits for Undenia, in seconds | 2 |

The `UNDENIA_CA_FILE`, `UNDENIA_CLIENT_CERT` and `UNDENIA_CLIENT_KEY` variables work as in the [Python SDK](../../sdks/python/README.md). In code, `hermes_undenia.UndeniaPlugin(...)` takes the same settings plus `on_error` (called with a short message on each internal error) and the SDK `Client` options (`queue_size`, `timeout`, ...).

**Which agent is recorded.** The sensor or the gateway attributes every event to the Hermes process (or to its gateway token) and keeps the agent named by the plugin as `declared_agent_id`. The plugin names the agent after the Hermes profile (`hermes -p coder` → `coder`). The default profile is recorded as `hermes`. A gateway that serves several profiles gets one agent per profile.

**Tools.** Tool calls are declared as `mcp.call` / `mcp.result`. An MCP tool (`mcp__<server>__<tool>`) keeps its server and tool names. A built-in or plugin tool gets `server: "hermes:local"`, the tool name and its Hermes toolset (`toolset: "file"`).

## What leaves the Hermes process

Only hashes. The request body, the response, the tool arguments and the tool result become SHA-256 values of their canonical JSON form. The events also carry these fields:

- provider, model, API mode, host of the provider's base URL (never its path or query), Hermes session, turn and request ids, platform (`cli`, `telegram`, ...);
- token counts, finish reason, number of tool calls asked by the model, start and end times, duration;
- for tools: server, tool, toolset, Hermes' status (`ok`, `error`, `blocked`, `cancelled`, `timeout`) and error type;
- for failures: the error class, the HTTP status and Hermes' classification (`rate_limit`, `format_error`, ...), never the error message.

Nothing else is copied. That rules out the system prompt, the user's messages, chat ids, user names, API keys and model parameters.

The plugin never breaks or slows Hermes. Events go into a bounded in-memory queue, and a background thread sends them. Errors are counted (`get_plugin().stats`) and never raised into Hermes. If the queue is full, the newest event is dropped and counted. The total is chained in the following events as `connector_dropped`, so a reader of the chain knows that something is missing.

## Strict mode

With `UNDENIA_HERMES_STRICT=true`, the plugin declares each tool call before it runs, with `declared_before_call: true`, and waits until the sensor or the gateway accepts it. If that fails or takes longer than `UNDENIA_HERMES_STRICT_TIMEOUT` seconds, the tool call is blocked: Hermes returns the plugin's message to the model instead of running the tool. Hermes lets a `pre_tool_call` hook block a tool, so strict mode covers tools only. Model calls cannot be refused from a Hermes hook: to refuse a model call that cannot be recorded, point Hermes at `undenia-gateway`, which refuses calls it cannot record (next section).

## Strongest setup: undenia-gateway in front of the provider

Hermes works with any OpenAI-compatible endpoint, so `undenia-gateway` can sit between Hermes and the provider. The gateway then records what really left for the provider, signed with its own key, and fails closed. In `~/.hermes/config.yaml`:

```yaml
model:
  provider: custom
  base_url: https://gateway.example.com/openai/v1   # the gateway's OpenAI upstream
  default: gpt-4o
  api_key: <gateway token>                          # the provider key stays on the gateway
```

Keep the plugin as well: it adds the tool calls, the Hermes profile and the session and turn ids, which the gateway does not see.

## Trust model, in plain words

Hermes is a witness. Its events are *declared*. Undenia chains and signs them on arrival, so nobody can change or remove them afterwards. Someone who controls the Hermes host could still leave calls out or make some up. The gateway setup above closes that gap for model calls.

## Limits

- Strict mode covers tool calls. Model calls need the gateway setup to be refused.
- Auxiliary model calls (titling, compression, vision, ...) are recorded from Hermes 1.x, which has the hooks. Before that, only the gateway sees them.
- Not tested yet with `plugins.isolation: host` (plugins in a separate process); the hooks are the same there.
- The plugin only knows what Hermes reports through its hooks. Shell commands run by the terminal tool are recorded as one tool call: what they do is for the Undenia sensor to observe.

## Development

```bash
uv sync
uv pip install hermes-agent==0.19.0   # kept out of uv.lock; without it the integration tests are skipped
uv run --no-sync pytest
uv run --no-sync mypy
uv run --no-sync ruff check . && uv run --no-sync ruff format --check .
```

The tests run a real Hermes Agent (`hermes chat -q`, headless) against a fake OpenAI-compatible provider (`tests/fake_provider.py`), so they need no network or API key. `tests/fixtures/` holds hook arguments captured from Hermes 0.16.0, 0.19.0 and 1.0.6 with their content replaced; `tests/fixtures/capture.py` captures them again.

End to end, with Hermes routing through `undenia-gateway` and the exported chain checked by both verifiers:

```bash
cargo build -p undenia-gateway -p undenia-verify   # from the repository root
uv sync
uv pip install hermes-agent==0.19.0
uv run --no-sync python e2e/run.py --bin-dir ../../target/debug
```

To test Hermes 1.x, install it from Git (`uv pip install -e <hermes-agent checkout>`, Python 3.14) in a virtual environment with `-e ../../sdks/python -e .`, and run the same commands with that environment's Python.

## License

Apache-2.0. See [LICENSE](LICENSE).
