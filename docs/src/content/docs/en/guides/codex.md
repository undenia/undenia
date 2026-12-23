---
title: Codex CLI
description: Record every model call and every MCP tool call of Codex CLI by routing its model provider and its MCP servers through undenia-gateway.
---

[Codex CLI](https://github.com/openai/codex) sends its model calls to a configurable model provider and its tool calls to MCP servers. Point both at [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway): each model call becomes an `llm.request` and an `llm.response` event, and each MCP tool call an `mcp.call` and an `mcp.result` event, observed and signed by the gateway. Nothing is installed in Codex, and only hashes of prompts, answers, tool arguments and results are chained.

Tested with Codex CLI 0.170.0 (lowest supported), 0.179.0 and the latest release every week.

## Install

You need a running `undenia-gateway` with an OpenAI-compatible upstream named `openai`, and one token per Codex installation:

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml \
  --agent codex-alice-laptop --name "Codex (alice, laptop)" --ttl 86400
```

Give the token to Codex through its environment:

```bash
export UNDENIA_TOKEN=<gateway token>          # model calls
export UNDENIA_GATEWAY_TOKEN=$UNDENIA_TOKEN   # MCP servers
```

For long sessions, a rotation job can write the token to a file instead (`undenia-gateway token ... --out ~/.config/undenia/gateway-token`); pass `--token-file` to the setup and the token is read again before each use.

Then run the setup script from [`integrations/codex`](https://github.com/undenia/undenia/tree/main/integrations/codex), with `undenia-gateway` on the `PATH`:

```bash
uv run setup_codex.py install --gateway http://127.0.0.1:8787 --http github
uv run setup_codex.py check --gateway http://127.0.0.1:8787
```

`install` edits `~/.codex/config.toml` and keeps your comments. It declares the `undenia` model provider and makes it the default, wraps every stdio MCP server with `undenia-gateway mcp-stdio`, points the Streamable HTTP servers named with `--http` at the gateway's `/mcp/<name>` proxy (the entries come from `undenia-gateway mcp-config --client codex`), hides the `UNDENIA_*` variables from the commands Codex runs, and turns off Codex's built-in metrics export to OpenAI. The previous file is kept, and `restore` puts it back. `check` exits with status 1 and lists what still bypasses the gateway.

## Configuration by hand

In `~/.codex/config.toml`:

```toml
model_provider = "undenia"

[model_providers.undenia]
name = "Undenia gateway"
base_url = "http://127.0.0.1:8787/openai/v1"
env_key = "UNDENIA_TOKEN"
wire_api = "responses"

[shell_environment_policy]
exclude = ["UNDENIA_*"]          # commands run by Codex do not see the token

[mcp_servers.filesystem]          # local server, wrapped
command = "undenia-gateway"
args = ["mcp-stdio", "--server", "filesystem", "--gateway", "http://127.0.0.1:8787",
        "--", "npx", "-y", "@modelcontextprotocol/server-filesystem@2.5.0", "/srv/project"]
env_vars = ["UNDENIA_GATEWAY_TOKEN"]

[mcp_servers.github]              # remote server, declared in the gateway's mcp.servers
url = "http://127.0.0.1:8787/mcp/github"
bearer_token_env_var = "UNDENIA_GATEWAY_TOKEN"
```

`undenia-gateway mcp-config --client codex --server <name>` prints the MCP entries. The token is never written in the file, and the remote server's credential stays on the gateway.

## Make it mandatory

Codex reads an administrator file that users cannot override: `/etc/codex/requirements.toml` on Linux and macOS, or the platform's managed configuration. The [example](https://github.com/undenia/undenia/blob/main/integrations/codex/config/requirements.toml) pins the `undenia` provider (`model_provider`, `allowed_model_providers`, `[model_providers.undenia]`) and lists the MCP servers allowed to start: local servers whose command is `undenia-gateway`, remote servers at the gateway's URL. Any other server is refused, and profiles or `-c` options cannot select another provider.

## OpenTelemetry

Codex exports two kinds of telemetry. Its **traces** hold span names, tool names, call ids, durations, token counts and sizes, but no prompt, command, argument or result. Its **log events** hold the tool arguments and the first 2 KiB of each tool output in clear.

`install --otel --token-file <file>` sends both to the gateway's receiver (`/v1/otlp/traces` and `/v1/otlp/logs`), authenticated by `undenia-gateway mcp-headers` (Codex cannot read a variable in OTel headers). The receiver turns every tool call Codex makes, built-in tools included, into an `mcp.call` and an `mcp.result` event declared by Codex:

- `server` is `codex:local` for a built-in tool (shell command, file edit...) and the MCP server's name for an MCP tool; `tool` and `call_id` are Codex's;
- `status` is `ok`, or `error` (with `error: tool_failed`) when Codex reports that the call failed;
- `args_sha256` and `result_sha256` are hashes of the `codex.tool_result` log event of the call: the receiver hashes its arguments and its output as soon as the log arrives and keeps neither. The output is Codex's preview, cut at `otel.tool_result.max_bytes` (2 KiB by default); `result_truncated: true` says when it was cut.

A tool-call span waits up to `otlp.logs_wait_ms` (2 seconds by default) for its log event, which Codex exports separately; without one, the hashes are marked missing (`args_missing`, `result_missing`). Codex's other spans and log events give no event. Send Codex's log events only to the gateway or to a collector you trust.

## What is recorded

| Codex does | Event |
| --- | --- |
| a model call (Responses API, streamed) | `llm.request`, `llm.response` (`body_sha256`, `status`, tokens) |
| a model call rejected by the provider | `llm.response` with its HTTP status |
| an MCP tool call | `mcp.call`, `mcp.result` (`args_sha256`, `result_sha256`, `status`) |
| a tool call denied by the gateway policy | `mcp.call` (`policy: deny`), `mcp.result` (`blocked`) |
| a tool call that needs a human | `approval.requested`, `approval.decided` |
| a built-in tool (shell command, file edit) | with `--otel`: `mcp.call`, `mcp.result` declared by Codex (`server: codex:local`); otherwise no event of its own, its arguments and output are part of the next model request, recorded by hash |
| any tool call, with `--otel` | also `mcp.call`, `mcp.result` declared by Codex, through the OTLP receiver (`convention: codex`) |

Each event is attributed to the agent of the gateway token. With `--otel`, an MCP tool call appears twice: observed by the gateway on its way to the server, and declared by Codex. Comparing them shows a call that did not go through the gateway.

## Trust model, in plain words

Model calls and MCP tool calls are not reported by Codex: the gateway sees them because they go through it, and signs what it saw. The tool calls from Codex's telemetry (`--otel`) are what Codex declares: signed by the gateway and attributed to the token, but not observed. Someone who controls the Codex machine can stop using the gateway, but cannot make it sign a call that did not go through it. If the gateway is down, Codex's model calls and wrapped tool calls fail: nothing happens unrecorded. Codex keeps retrying the connection; `features.unbounded_connection_retries = false` makes it stop at once. If the telemetry receiver is down, Codex only prints a warning.

## Prevent bypass

Built-in tools (the shell, which also edits files) run inside Codex, so the gateway cannot observe them: with `--otel` they are declared by Codex, and you can limit them with Codex's sandbox and approval settings. Profiles, `--oss`, `-c model_provider=...` and ChatGPT sign-in can select another provider: `check` reports profiles, and `requirements.toml` overrides all of them. Keep provider keys off the Codex machine and block direct egress to providers, as described in the gateway's [Prevent bypass](https://github.com/undenia/undenia/tree/main/gateway#prevent-bypass) section.

## Limits

- Built-in tools are recorded as individual events only with `--otel`, as declared by Codex; their output hash covers Codex's preview (2 KiB by default), not the whole output. A tool call that Codex aborts before it ends has no `codex.tool_result` event and is not recorded.
- Codex's own local history keeps prompts and answers in clear on the Codex machine.
- With an OTLP log exporter configured, Codex asks the provider for turn costs through the gateway; these exchanges are recorded with their own `endpoint`.
- Codex 0.160 routes model and MCP calls but cannot authenticate its trace export; Codex 0.140 cannot use a token file for remote MCP servers.
