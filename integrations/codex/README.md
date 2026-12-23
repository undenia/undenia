# Codex CLI through undenia-gateway

[![Tested with Codex CLI 0.170.0 to latest](https://img.shields.io/badge/tested%20with%20Codex%20CLI-0.170.0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#codex-cli) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-codex.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-codex.yml?query=event%3Aschedule)

Record every model call and every MCP tool call of
[Codex CLI](https://github.com/openai/codex) as signed Undenia evidence,
without changing how your team uses Codex.

There is nothing to install in Codex. Codex already talks to configurable
model providers and to MCP servers; this folder points both at
[`undenia-gateway`](../../gateway/README.md), which forwards each call and
records it, chained and signed with its own key:

```
codex ──(gateway token)──▶ undenia-gateway ──(provider key)──▶ model provider
  │                              ▲
  ├─ stdio MCP server ─▶ undenia-gateway mcp-stdio ─▶ local MCP server
  ├─ Streamable HTTP MCP server ─▶ /mcp/<name> ─────▶ remote MCP server
  └─ OpenTelemetry traces and logs (optional) ─▶ /v1/otlp/traces, /v1/otlp/logs
```

| File | What it is |
| --- | --- |
| [`setup_codex.py`](setup_codex.py) | declares the provider, routes the MCP servers, checks for bypasses |
| [`config/config.toml`](config/config.toml) | an example `~/.codex/config.toml`, as the script writes it |
| [`config/requirements.toml`](config/requirements.toml) | an administrator file that makes the routing mandatory |
| [`e2e/run.py`](e2e/run.py) | the end-to-end check run in CI with the real Codex CLI |

Tested with Codex CLI **0.170.0** (lowest supported), **0.179.0**, and the
latest release every week.

## Quick start

1. Run `undenia-gateway` with an OpenAI-compatible upstream named `openai`
   (see the [gateway quick start](../../gateway/README.md#quick-start)) and
   issue one token per Codex installation:

   ```sh
   undenia-gateway token --config /etc/undenia/gateway.yaml \
     --agent codex-alice-laptop --name "Codex (alice, laptop)" --ttl 86400
   ```

2. Give the token to Codex, in its environment:

   ```sh
   export UNDENIA_TOKEN=<gateway token>          # model calls (provider env_key)
   export UNDENIA_GATEWAY_TOKEN=$UNDENIA_TOKEN   # MCP servers
   ```

   For long sessions, use a token file kept fresh by a rotation job instead
   (`undenia-gateway token ... --out ~/.config/undenia/gateway-token`, see
   [token rotation](../../gateway/README.md#mcp-clients)) and pass
   `--token-file` below: the MCP wrapper and the headers helpers read it again
   before each use.

3. Route Codex through the gateway ([uv](https://docs.astral.sh/uv/) installs
   tomlkit for the script; `python3 setup_codex.py` works too where tomlkit is
   installed). `undenia-gateway` must be on the `PATH` (or pass
   `--gateway-bin`):

   ```sh
   uv run setup_codex.py install --gateway http://127.0.0.1:8787 --http github
   uv run setup_codex.py check --gateway http://127.0.0.1:8787
   ```

   `install` edits `~/.codex/config.toml` (or `$CODEX_HOME/config.toml`,
   `--codex-home` for another directory), keeping your comments:

   - declares the `undenia` model provider and makes it the default;
   - wraps every stdio MCP server with `undenia-gateway mcp-stdio` and points
     the Streamable HTTP servers named with `--http` at `/mcp/<name>` (declare
     them in the gateway's `mcp.servers`, with their credential). The entries
     come from `undenia-gateway mcp-config --client codex`;
   - hides `UNDENIA_*` from the commands Codex runs
     (`shell_environment_policy.exclude`): by default Codex gives its whole
     environment, secrets included, to shell commands;
   - turns off Codex's built-in metrics export to OpenAI
     (`otel.metrics_exporter = "none"`).

   The previous file is kept as `config.toml.undenia-backup`; `restore` puts
   it back. `check` exits with status 1 and lists what still bypasses the
   gateway. `--dry-run` prints the file without writing it.

4. Use Codex as usual: `codex`, `codex exec "..."`, or the IDE extension
   (which reads the same `config.toml`).

## By hand

**Model provider.** In `~/.codex/config.toml`:

```toml
model_provider = "undenia"

[model_providers.undenia]
name = "Undenia gateway"
base_url = "http://127.0.0.1:8787/openai/v1"
env_key = "UNDENIA_TOKEN"
wire_api = "responses"

[shell_environment_policy]
exclude = ["UNDENIA_*"]   # commands run by Codex do not see the token
```

**MCP servers.** Let the gateway print the entries:

```sh
undenia-gateway mcp-config --client codex --server filesystem \
  -- npx -y @modelcontextprotocol/server-filesystem@2.5.0 /srv/project
undenia-gateway mcp-config --client codex --server github --config /etc/undenia/gateway.yaml
```

```toml
[mcp_servers.filesystem]
command = "undenia-gateway"
args = ["mcp-stdio", "--server", "filesystem", "--gateway", "http://127.0.0.1:8787",
        "--", "npx", "-y", "@modelcontextprotocol/server-filesystem@2.5.0", "/srv/project"]
env_vars = ["UNDENIA_GATEWAY_TOKEN"]

[mcp_servers.github]
url = "http://127.0.0.1:8787/mcp/github"
bearer_token_env_var = "UNDENIA_GATEWAY_TOKEN"
```

The credential of the remote server stays on the gateway
(`mcp.servers[].bearer`): Codex never holds it.

## Make it mandatory: `requirements.toml`

Codex reads an administrator file that users cannot override with their own
`config.toml`, a profile or `-c`: `/etc/codex/requirements.toml` on Linux and
macOS (or the platform's managed configuration).
[`config/requirements.toml`](config/requirements.toml) pins the provider
(`model_provider`, `allowed_model_providers`, `[model_providers.undenia]`)
and lists the MCP servers allowed to start (`[mcp_servers.<name>.identity]`
with `command = "undenia-gateway"` for local servers, or the gateway URL for
remote ones): any other server is refused. The end-to-end check runs Codex
with a user `config.toml` that calls the provider directly and starts an
unwrapped server; with the requirements file, the calls go through the
gateway and the unwrapped server is not offered to the model.

## OpenTelemetry

Codex can export OpenTelemetry **traces** and **log events**. What they hold
(checked on Codex 0.179.0):

- **traces** (`[otel] trace_exporter`): span names, tool names, call ids,
  durations, token counts and sizes (`arguments_length`, `output_length`). No
  prompt, command, argument or result;
- **log events** (`[otel] exporter`): `codex.tool_result` carries the tool
  `arguments` and the first 2 KiB of its `output` **in clear**;
  `codex.user_prompt` carries the prompt when `log_user_prompt = true`.

`install --otel --token-file <file>` sends both to the gateway's receiver,
authenticated by a headers helper (Codex does not expand variables in OTel
headers, and the token must not be written in `config.toml`):

```toml
[otel]
metrics_exporter = "none"
exporter = { otlp-http = { endpoint = "http://127.0.0.1:8787/v1/otlp/logs", protocol = "binary" } }
trace_exporter = { otlp-http = { endpoint = "http://127.0.0.1:8787/v1/otlp/traces", protocol = "binary" } }
headers_helper = "undenia-gateway mcp-headers --token-file /home/alice/.config/undenia/gateway-token"
```

The receiver turns **every tool call Codex makes, built-in tools included,
into an `mcp.call` / `mcp.result` pair declared by Codex** (`convention:
codex`, [design 0002](../../design/0002-otel-receiver.md)):

- read on the `codex.tool_result` event of the span that ran the tool:
  `tool` and `call_id` as Codex names them, `server` = `codex:local` for a
  built-in tool or the MCP server for an MCP tool (namespace
  `mcp__<server>`), `tool_type` = `builtin` or `mcp`, `status` = `ok`, or
  `error` with `error: tool_failed` when Codex reports a failure;
- `args_sha256` / `result_sha256` come from the `codex.tool_result` **log
  event** of the same span: its `arguments` and `output` are hashed as soon
  as the log request is decoded and never stored or logged. The output is
  Codex's preview (`otel.tool_result.max_bytes`, 2 KiB by default);
  `result_truncated: true` says when it was cut;
- Codex exports logs and traces separately: a tool-call span waits up to
  `otlp.logs_wait_ms` (2 s by default) for its log event; without one, the
  hashes are marked `args_missing` / `result_missing`.

Codex's other spans and log events give no event. The end-to-end check
asserts that each of its five tool calls appears exactly once as such a pair,
with the documented hashes of its log event. Send Codex's log events only to
the gateway or to a collector you trust.

## What is recorded

Everything below is **observed** by the gateway and signed with its key,
except the tool calls from Codex's telemetry (`--otel`), which Codex
**declares**; the agent is always the identity in the gateway token.

| Codex does | Undenia event | `data` (main fields) |
| --- | --- | --- |
| a model call (Responses API, streamed) | `llm.request`, `llm.response` | `model`, `request_id`, `endpoint`, `body_sha256`, `stream`, `status`, `outcome`, `tokens_in`, `tokens_out`, `latency_ms` |
| a rejected model call | `llm.response` | `status` (for example 400 or 429) |
| an MCP tool call | `mcp.call`, `mcp.result` | `server`, `tool`, `call_id`, `args_sha256`, `result_sha256`, `status`, `policy` |
| a tool call the policy denies | `mcp.call` (`policy: deny`), `mcp.result` (`status: blocked`) | the server never sees the call |
| a tool call that needs approval | `approval.requested`, `approval.decided` | see [MCP policy and approvals](../../gateway/README.md#mcp-policy-and-approvals) |
| a built-in tool (shell command, file edit, image view) | with `--otel`: `mcp.call`, `mcp.result` declared by Codex; otherwise no event of its own | `server: codex:local`, `tool`, `call_id`, `args_sha256`, `result_sha256`, `status`; without `--otel`, its arguments and output travel in the next model request, recorded by hash |
| any tool call, with `--otel` | `mcp.call`, `mcp.result` declared by Codex (`source: declared`, `convention: codex`) | an MCP call is therefore both observed and declared: a declared call without its observed twin did not go through the gateway |

Only hashes of prompts, answers, tool arguments and results are chained
(`recording.store_bodies: false`, or bodies encrypted apart with secrets
redacted). The gateway token travels in an `Authorization` header and is never
recorded; the documented settings put no secret in a URL or in `config.toml`.
The end-to-end check asserts that no prompt, answer, shell command or output,
MCP argument or result, provider key, upstream credential or token appears in
the export, that Codex writes the token to no file, and that the commands
Codex runs cannot read it.

## Trust model, in plain words

- Model and MCP calls are not reported by Codex: the gateway sees them
  because they go through it, and signs what it saw. With `--otel`, the tool
  calls read from Codex's telemetry are what Codex declares (signed and
  attributed to the token, not observed). Someone who controls the Codex machine
  can stop using the gateway (use `requirements.toml` and egress rules), but
  cannot make the gateway sign a call that did not go through it.
- If the gateway is down, Codex's model calls and wrapped MCP calls fail:
  nothing can happen unrecorded. Codex keeps retrying the connection
  ("Reconnecting... waiting for network"); set
  `features.unbounded_connection_retries = false` to make it stop at once.
- If the OTel receiver is down, or the headers helper fails, Codex only
  prints a warning: telemetry never blocks a session.
- The result of a stdio tool call is reported by the `mcp-stdio` wrapper,
  which runs as the Codex user (see the gateway's
  [limits](../../gateway/README.md#limits-and-known-gaps)).

## Prevent bypass

- Built-in tools (`exec_command`, which also edits files, `view_image`...)
  run inside Codex: the gateway cannot observe them, only record what Codex
  declares about them (`--otel`). Restrict
  them with Codex's own sandbox and approval settings
  (`sandbox_mode`, `approval_policy`, also enforceable in `requirements.toml`).
- Profiles (`[profiles.*]`), `--oss`, `-c model_provider=...` and ChatGPT
  sign-in can select another provider: `check` reports profiles, and
  `requirements.toml` overrides all of them.
- Keep provider keys (`OPENAI_API_KEY`, `CODEX_API_KEY`) and remote MCP
  credentials off the Codex machine, and block direct egress to providers:
  see the gateway's [Prevent bypass](../../gateway/README.md#prevent-bypass)
  section. `check` warns when a provider key is in the environment.
- Run `setup_codex.py check` in your fleet tooling: it exits with status 1 as
  soon as the provider or an MCP server bypasses the gateway.

## Agent identity

One gateway token per Codex installation (user and machine), with an agent id
such as `codex-alice-laptop`. Tokens are short-lived (`--ttl`, capped by the
gateway's `auth.max_token_ttl_secs`); renew them with a rotation job writing
a token file.

## Limits

- Built-in tools are recorded as individual events only with `--otel`, as
  declared by Codex (see [OpenTelemetry](#opentelemetry)); the output hash
  covers Codex's preview, not the whole output. A tool call that Codex aborts
  before it ends has no `codex.tool_result` event and is not recorded.
- Codex keeps its own local history (`~/.codex/sessions`, logs) with prompts
  in clear on the Codex machine.
- When an OTLP log exporter is configured, Codex asks the provider for turn
  costs at `<base_url>/analytics/codex/turn-costs`; through the gateway, this
  is recorded as an `llm.*` exchange on that `endpoint`.
- Older releases: 0.160 routes model and MCP calls but cannot authenticate its
  trace export (no OTel headers helper); 0.140 cannot use a token file for
  HTTP MCP servers.

## Development

```sh
uv sync
uv run --no-sync pytest            # unit tests on recorded fixtures, coverage ≥ 90 %
uvx ruff@0.17.6 check . && uvx ruff@0.17.6 format --check . && uv run --no-sync mypy
cargo build -p undenia-gateway -p undenia-verify          # from the repository root
e2e/install_codex.sh locked /tmp/codex                    # or lowest, latest, a version
uv run --no-sync python e2e/run.py --bin-dir ../../target/debug \
  --codex /tmp/codex/node_modules/.bin/codex
```

`--system-requirements` also tests `/etc/codex/requirements.toml` (the script
writes that file and removes it at the end: use it in CI or in a mount
namespace). `--capture DIR` keeps what Codex sent; `e2e/fixtures.py` turns it
into the fixtures under `tests/fixtures/`, content replaced.
