# undenia-goose-hooks

[![Tested with Goose CLI (hooks plugin) 1.34.0 to latest](https://img.shields.io/badge/tested%20with%20Goose%20CLI%20%28hooks%20plugin%29-1.34.0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#goose) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-goose.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-goose.yml?query=event%3Aschedule)

Record the tools that run **inside** [Goose](https://github.com/aaif-goose/goose) (the `developer` shell and file editor, `todo`, `apps`, `extensionmanager`...) in [Undenia](https://undenia.com) evidence.

[`integrations/goose`](../goose) routes Goose's provider and MCP extensions through `undenia-gateway`, which observes and signs them. Built-in tools never leave the Goose process, so the gateway cannot see them. This package installs a Goose plugin whose `PostToolUse` / `PostToolUseFailure` hooks declare each of those calls as `mcp.call` + `mcp.result` (server `goose:local`) to the gateway or the local sensor, with **only SHA-256 hashes** of arguments, results and error texts.

Goose 1.34.0 or newer (plugin hooks). Tested with 1.34.0, 1.64.0 and the latest release every week.

## Install

```bash
pipx install undenia-goose-hooks          # or: uv tool install undenia-goose-hooks
undenia-goose-hooks install --endpoint https://gateway.example.com --agent-id goose-alice-laptop
undenia-goose-hooks check
```

Give Goose the gateway token in its environment (the same one as for the provider):

```bash
export UNDENIA_TOKEN=<gateway token>
```

or with `--token-file /path/to/token` (mode 600) for Goose Desktop, whose environment you may not control. The token is never written in the plugin.

`install` writes `~/.agents/plugins/undenia/` (`<project>/.agents/plugins/undenia/` with `--project`, `$GOOSE_PATH_ROOT/.agents/plugins/undenia/` when set), which Goose discovers on its next start:

```text
undenia/
├── plugin.json         name, version
├── hooks/hooks.json    PostToolUse, PostToolUseFailure → python -I -m undenia_goose_hooks hook
└── undenia.json        endpoint, agent id, mode, skipped extensions, Goose version
```

The hook runs with the Python interpreter that installed the package (absolute path, isolated mode), so it does not depend on Goose's `PATH` and never imports code from the project directory.

| Option | Default | Meaning |
| --- | --- | --- |
| `--endpoint` | `$UNDENIA_ENDPOINT`, else the local sensor | `https://<gateway>` or `unix:///run/undenia/sdk.sock` |
| `--agent-id`, `--agent-name` | `goose`, `Goose` | the claimed agent (kept as `data.declared_agent_id`; the gateway attributes events to its token) |
| `--mode` | `post` | `post`: call and result declared together after the tool ran; `pre-and-post`: the call is also declared before the tool runs (`declared_before_call`), so a call that hangs or crashes Goose is still in the evidence |
| `--timeout` | `2` | seconds the hook may spend sending |
| `--skip-extension` | | extensions whose tools are not declared |
| `--gateway` | | gateway URL, to recognise extensions already routed through it |
| `--record-routed` | off | also declare tools of extensions routed through the gateway |
| `--token-file`, `--log-file` | | see above / below |
| `--goose` | `goose` on `PATH` | Goose binary, for `via.version` and version notes |

Extensions that `setup_goose.py` routed through the gateway (stdio wrapped by `undenia-gateway mcp-stdio`, Streamable HTTP at `/mcp/<server>`) are detected in Goose's `config.yaml` and skipped: the gateway already records them, observed and signed. `uninstall` removes the plugin; `check` exits 1 when the hook would not record (plugin missing or disabled, interpreter gone, no token, Goose older than 1.34).

With the plugin installed, `setup_goose.py check --allow-hooks` accepts the in-process extensions it would otherwise report as bypasses.

## What is declared

| Goose hook | Undenia events |
| --- | --- |
| `PostToolUse` | `mcp.call` + `mcp.result` (`status: ok`) |
| `PostToolUseFailure` (tool error, failed or denied call) | `mcp.call` + `mcp.result` (`status: error`, `error`: `tool_error`, `call_failed` or `failed`) |
| `PreToolUse` (`--mode pre-and-post` only) | `mcp.call` (`declared_before_call: true`); the post hooks then give `mcp.result` only |

Members: `server: goose:local`, `tool` (Goose's tool name, e.g. `shell`, `write`, `todo__todo_write`), `extension` (prefix of the tool name, when there is one), `call_id` (the model's tool call id, Goose 1.48+; derived from session, tool and arguments before, with `call_id_derived: true`), `session_id`, `goose_event`, `args_sha256`, `result_sha256`, `error_sha256`, `exit_code` (shell, Goose 1.64+), `working_dir_sha256`, `via: {name: goose, version}`. Hashes are base64url SHA-256 of the RFC 8785 form of the JSON value Goose passed (UTF-8 for strings), so anyone holding the content can check them.

What Goose passes to hooks depends on its version:

| Goose | `tool_call_id` | `tool_output` / `error` |
| --- | --- | --- |
| 1.34 to 1.47 | no: ids are derived | no: `result_missing: true`, `result_sha256` of empty content |
| 1.48 to 1.63 | yes | no: `result_missing: true` |
| 1.64+ | yes | yes |

## Failure behaviour

The hook never breaks or blocks Goose: it always exits 0 and never writes to stdout (a `PreToolUse` hook that exits 2 or prints `{"decision": "block"}` would deny the call; `on_failure: allow` is written explicitly). Goose waits for post hooks, so the hook is bounded: about 0.15 s of Python start-up plus at most `--timeout` seconds to send, and `hooks.json` gives Goose a deadline slightly above that. When the event cannot be sent, the loss is written without content to `$XDG_STATE_HOME/undenia/goose-hooks.log` (rotated at 1 MiB) and counted; the count is declared as `connector_dropped` with the next events that get through.

## Trust model

These events are **declared** by a process running as the Goose user, not observed by the gateway. The gateway (or sensor) chains and signs them, attributes them to the token's agent and marks them `data.source = "declared"`; the claimed agent stays as `data.declared_agent_id`. Someone who controls the Goose machine can remove the plugin or send false declarations, but cannot alter or delete what the gateway already chained and signed. Use it as a complement to the gateway's observed events, not a replacement; `setup_goose.py install --strict` (built-in tools off) remains the strongest setup. Only hashes leave the process.

## Development

```bash
uv sync
uv run pytest
uv run mypy
uvx ruff@0.17.6 check . && uvx ruff@0.17.6 format --check .
# end to end, with a real Goose binary (see ../goose/e2e/install_goose.sh):
cargo build -p undenia-gateway -p undenia-verify
uv run --no-sync python e2e/run.py --bin-dir ../../target/debug --goose /path/to/goose
```

`e2e/run.py --fixtures tests/fixtures` regenerates the hook payload fixtures (content replaced) from a Goose binary. Design: [`design/0010-goose-connector.md`](../../design/0010-goose-connector.md).

## License

Apache-2.0. See [LICENSE](LICENSE).
