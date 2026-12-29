# Undenia connector for ContextForge

[![Tested with ContextForge 1.0.7 to latest](https://img.shields.io/badge/tested%20with%20ContextForge-1.0.7%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#contextforge) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-contextforge.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-contextforge.yml?query=event%3Aschedule)

`contextforge-undenia` is a plugin for [ContextForge](https://github.com/IBM/mcp-context-forge), IBM's open-source MCP gateway (`mcp-contextforge-gateway`). It records every tool invocation that goes through the gateway as [Undenia](https://undenia.com) evidence. You add one entry to the gateway's plugin configuration; agents and MCP servers don't change.

| ContextForge hook | Undenia events |
| --- | --- |
| `tool_pre_invoke` | `mcp.call` |
| `tool_post_invoke` | `mcp.result`, with `status: "error"` for a failed call, a timeout or an exception |

The events go to the local Undenia sensor or to the Undenia gateway, which chain and sign them. The connector never signs anything.

> Status: alpha, tracked in [#76](https://github.com/undenia/undenia/issues/76). Design: [`design/0030-contextforge-connector.md`](../../design/0030-contextforge-connector.md).

## Install

In the Python environment that runs ContextForge:

```bash
pip install contextforge-undenia
```

Python 3.12 or 3.13, ContextForge 1.0.7 or newer (1.x). CI tests 1.0.7, the locked version on Python 3.12 and 3.13, and the newest release every week.

## Use

Add the plugin to your `plugins/config.yaml` ([complete file](examples/plugins.yaml), run in CI):

```yaml
plugins:
  - name: Undenia
    kind: contextforge_undenia.UndeniaPlugin
    hooks: [tool_pre_invoke, tool_post_invoke]
    mode: sequential
    priority: 1000
```

```bash
export PLUGINS_ENABLED=true
export PLUGINS_CONFIG_FILE=plugins/config.yaml
export UNDENIA_ENDPOINT=unix:///run/undenia/sdk.sock   # or https://gateway.example.com
export UNDENIA_TOKEN=...                               # gateway token, gateway only
```

Give it the highest `priority` number, so that it runs after the other plugins: what is recorded is then what is really sent to the tool and returned to the agent. A call that another plugin refuses first is not run, and not recorded.

## Configuration

Settings go under `config:` in the plugin's entry. Left out, they are read from the environment. An unknown setting stops the plugin from loading.

| Setting | `config:` | Environment | Default |
| --- | --- | --- | --- |
| Where events go | `endpoint` | `UNDENIA_ENDPOINT` | local sensor socket or pipe |
| Gateway bearer token | `token` | `UNDENIA_TOKEN` | none |
| Agent id of this ContextForge | `agent_id` | `UNDENIA_CONTEXTFORGE_AGENT_ID` | `contextforge` |
| Its display name | `agent_name` | none | `ContextForge gateway` |
| Strict mode | `strict` | `UNDENIA_CONTEXTFORGE_STRICT` | off |
| How long strict mode waits for Undenia (seconds, at most 25) | `strict_timeout` | `UNDENIA_CONTEXTFORGE_STRICT_TIMEOUT` | 2 |
| Events kept in memory | `queue_size` | none | 1000 |
| Network timeout (seconds) | `timeout` | none | 2 |

Prefer the environment for the token. `UNDENIA_CA_FILE`, `UNDENIA_CLIENT_CERT` and `UNDENIA_CLIENT_KEY` work as in the [Python SDK](../../sdks/python/README.md).

## Strict mode

With `strict: true`, each call is declared before it runs. If Undenia does not accept the declaration within `strict_timeout`, ContextForge refuses the call with the violation code `UNDENIA_NOT_RECORDED`, and the tool is never reached. The mode must be `sequential`: ContextForge ignores refusals in the others, and the plugin does not load.

Also set this variable, or ContextForge starts **without** the plugin when it cannot load it, and calls go through unrecorded:

```bash
export PLUGINS_FAIL_ON_PLUGIN_ERROR=true
```

ContextForge reads it from the environment only: `fail_on_plugin_error` in the YAML file has no effect in the releases tested.

## What leaves the gateway

Only hashes. Tool arguments and results become SHA-256 values. The events also carry:

- the tool's name, its name in ContextForge, its type (`mcp`, `rest`, `grpc`, `a2a`), and for a federated MCP server its host and its name in ContextForge, never the path, query or credentials of its URL;
- the SHA-256 of the user (an e-mail address in ContextForge) and of the correlation id, never the values;
- the team id and server id of ContextForge, which are random;
- the status, the HTTP status code of a failed call when ContextForge gives one, and the duration. Never an error message.

The connector never breaks or slows ContextForge. Events go into a bounded in-memory queue, and a background thread sends them. Errors are counted (`plugin.stats`) and never raised. If the queue is full, the newest event is dropped and counted; the total is chained in the following events as `connector_dropped`. In the default mode the plugin never changes a call or a result.

## Trust model, in plain words

ContextForge is a witness. Its events are *declared*: Undenia chains and signs them on arrival, so nobody can change or remove them afterwards, but someone who controls the ContextForge host could leave calls out or make some up. ContextForge sits between the agents and the tools, so an agent cannot hide a call that goes through it.

## Limits

- Tool invocations only: prompts and resources read through ContextForge are not recorded.
- Calls that reach an MCP server without going through ContextForge are not seen.
- ContextForge's dry-run (`preview`) runs only the plugins tagged `preview_safe`. Don't add that tag to this one: a preview would be recorded as a call.
- A tool renamed or changed by another plugin is recorded as ContextForge finally sends it.

## Development

```bash
uv sync
uv run pytest
uv run mypy
uvx ruff@0.17.6 check . && uvx ruff@0.17.6 format --check .
```

The integration tests run a real ContextForge (SQLite, loopback) in front of a small MCP server: no network, no key. `uv run python -m tests.fixtures.capture tests/fixtures/contextforge-<version>.json` records the hook fixtures again after an upgrade.

End to end, with the plugin declaring to `undenia-gateway` and the exported chain checked by both verifiers:

```bash
cargo build -p undenia-gateway -p undenia-verify   # from the repository root
uv sync
uv run python e2e/run.py --bin-dir ../../target/debug
```

## License

Apache-2.0. See [LICENSE](LICENSE).
