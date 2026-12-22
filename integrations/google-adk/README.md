# Undenia connector for Google ADK

[![Tested with Google ADK 1.9.0 to latest](https://img.shields.io/badge/tested%20with%20Google%20ADK-1.9.0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#google-adk) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-google-adk.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-google-adk.yml?query=event%3Aschedule)

`google-adk-undenia` is a plugin for Google's [Agent Development Kit](https://github.com/google/adk-python) (ADK). It records every model call and every tool call of your agents as [Undenia](https://undenia.com) evidence. You add one plugin to your app; your agents don't change.

| ADK plugin callback | Undenia events |
| --- | --- |
| `before_model_callback`, `after_model_callback` (final response; streamed chunks are counted) | `llm.request` + `llm.response` |
| `on_model_error_callback` | `llm.response` with `error` |
| `before_tool_callback`, `after_tool_callback` | `mcp.call` + `mcp.result`: server `google-adk:local` for function, agent and OpenAPI tools, `mcp:<host>` or `mcp:stdio:<command>` for MCP tools |
| `on_tool_error_callback` | `mcp.result` with `error` |

The events go to the local Undenia sensor or to the Undenia gateway, which chain and sign them. The connector never signs anything.

> Status: alpha, tracked in [#66](https://github.com/undenia/undenia/issues/66). Design: [`design/0015-google-adk-connector.md`](../../design/0015-google-adk-connector.md).

## Install

```bash
pip install google-adk-undenia
```

Python 3.11 or newer, `google-adk` 1.9 or newer (1.x and 2.x). CI tests 1.9.0, the newest 1.x, the locked 2.x version on Python 3.11 and 3.13, and the newest release every week.

## Use

Register the plugin on your app, first in the list:

```python
from google.adk.apps import App
from google_adk_undenia import UndeniaPlugin

app = App(name="support", root_agent=root_agent, plugins=[UndeniaPlugin()])
```

On ADK releases before 1.14, give it to the runner: `Runner(..., plugins=[UndeniaPlugin()])`. With `adk web` or `adk api_server`, no code is needed:

```bash
adk web --extra_plugins google_adk_undenia.UndeniaPlugin
```

```bash
export UNDENIA_ENDPOINT=unix:///run/undenia/sdk.sock   # or https://gateway.example.com
export UNDENIA_TOKEN=...                               # gateway token, gateway only
```

[`examples/quickstart.py`](examples/quickstart.py) is a complete example, run in CI.

One plugin covers every agent of the app: sub-agents, agents used as tools, workflow agents. ADK stops at the first plugin whose callback returns a value, so put `UndeniaPlugin` first: it never returns one (except to refuse a call in strict mode), so the plugins after it still see everything.

## Configuration

| Setting | `UndeniaPlugin(...)` | Environment | Default |
| --- | --- | --- | --- |
| Where events go | `endpoint` | `UNDENIA_ENDPOINT` | local sensor socket or pipe |
| Gateway bearer token | `token` | `UNDENIA_TOKEN` | none |
| Agent id pattern (`{app}`, `{agent}`) | `agent_id_format` | `UNDENIA_GOOGLE_ADK_AGENT_FORMAT` | `{app}/{agent}` |
| One fixed agent id for everything | `agent_id` | `UNDENIA_GOOGLE_ADK_AGENT_ID` | none |
| Strict mode: `tools`, `models`, `all` (or `True`) | `strict` | `UNDENIA_GOOGLE_ADK_STRICT` | off |
| How long strict mode waits for Undenia (seconds) | `strict_timeout` | `UNDENIA_GOOGLE_ADK_STRICT_TIMEOUT` | 2 |
| Plugin name in ADK | `name` | none | `undenia` |
| Clients kept in memory (one per agent) | `max_clients` | none | 256 |
| Called with a short message on each internal error | `on_error` | none | none |

Other keyword arguments go to the SDK `Client`, for example `queue_size` and `timeout`. `UNDENIA_CA_FILE`, `UNDENIA_CLIENT_CERT` and `UNDENIA_CLIENT_KEY` work as in the [Python SDK](../../sdks/python/README.md).

The sensor or the gateway attributes every event to your process (or to its gateway token). The connector records the ADK agent that made the call as `declared_agent_id`: `<app name>/<agent name>` by default.

## Strict mode

With `strict="tools"`, each tool call is declared before it runs, and it does not run if Undenia does not accept the declaration within `strict_timeout`: the model gets `{"error": "Undenia could not record this tool call (strict mode), ..."}` as the tool's result. With `strict="models"`, each model call is declared first in the same way and, if Undenia does not accept it, the call never reaches the provider: the agent's turn ends with an `LlmResponse` whose `error_code` is `UNDENIA_NOT_RECORDED`. `strict=True` (or `all`) does both. The declaration is sent from a worker thread: the event loop keeps running while it waits.

## What leaves your process

Only hashes. Prompts, system instructions, model responses, tool arguments and results become SHA-256 values. The events also carry:

- the provider (from the model name), the model, token counts (input, output, cached, reasoning), the finish reason, the number of messages, declared tools and tool calls, the streaming mode and number of chunks, durations;
- the ADK app name, agent name, branch and invocation id; the tool name and ADK tool class;
- the SHA-256 of the session id and of the user id, never the ids: applications often use an e-mail address or a phone number there;
- for MCP tools, the host of the server URL or the file name of the server command, never the path, query, arguments or credentials;
- for failures, the exception class, the numeric code and the Google API status name (`INVALID_ARGUMENT`, ...), or a known error code of the response (`SAFETY`, `MAX_TOKENS`, ...), never an error message.

The connector never breaks or slows your agents. Events go into a bounded in-memory queue, and a background thread sends them. Errors are counted (`plugin.stats`) and never raised. If the queue is full, the newest event is dropped and counted; the total is chained in the following events as `connector_dropped`. In the default mode the plugin never changes a request, a response or a tool result.

## Trust model, in plain words

Your application is a witness. Its events are *declared*: Undenia chains and signs them on arrival, so nobody can change or remove them afterwards, but someone who controls the application could leave calls out or make some up. For model calls signed by construction, route LiteLLM models (`LiteLlm(model="openai/...")`) through [`undenia-gateway`](../../gateway/README.md), which records what really leaves for the provider; this connector adds the agent, the tools and the session.

## Limits

- Tools that Gemini runs on Google's side (Google Search grounding, code execution) never reach a tool callback: they are covered by the hash of the model response only.
- `undenia-gateway` cannot proxy the Gemini API yet, so Gemini calls are recorded by this plugin only.
- Live sessions (`runner.run_live()`, bidirectional streaming) are declared but not covered by the tests yet.
- A plugin placed before this one that answers a callback (a cache, a guard) hides that call from it.
- Python only for now; a Java ADK connector is a separate story.

## Development

```bash
uv sync
uv run pytest
uv run mypy
uvx ruff@0.17.6 check . && uvx ruff@0.17.6 format --check .
```

The tests run a real ADK, with its own Gemini model class, against a fake Gemini API on loopback, with real function tools, an agent tool and a real MCP server over stdio: no network, no Google key. `uv run python tests/fixtures/capture.py --out tests/fixtures/adk-<version>.json` records the callback fixtures again after an ADK upgrade.

End to end, with the plugin declaring to `undenia-gateway` and the exported chain checked by both verifiers:

```bash
cargo build -p undenia-gateway -p undenia-verify   # from the repository root
uv sync
uv run python e2e/run.py --bin-dir ../../target/debug
```

## License

Apache-2.0. See [LICENSE](LICENSE).
