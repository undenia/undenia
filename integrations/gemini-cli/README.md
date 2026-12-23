# Gemini CLI through undenia-gateway

[![Tested with Gemini CLI 0.70.0 to latest](https://img.shields.io/badge/tested%20with%20Gemini%20CLI-0.70.0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#gemini-cli) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-gemini-cli.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-gemini-cli.yml?query=event%3Aschedule)

Record every model call and every MCP tool call of
[Gemini CLI](https://github.com/google-gemini/gemini-cli) as signed Undenia
evidence, without changing how your team uses Gemini CLI.

There is nothing to install in Gemini CLI. It already talks to a configurable
Gemini API endpoint and to MCP servers; this folder points both at
[`undenia-gateway`](../../gateway/README.md), which forwards each call and
records it, chained and signed with its own key:

```
gemini ──(gateway token)──▶ undenia-gateway ──(Google API key)──▶ Gemini API
  │                              ▲
  ├─ stdio MCP server ─▶ undenia-gateway mcp-stdio ─▶ local MCP server
  ├─ Streamable HTTP MCP server ─▶ /mcp/<name> ─────▶ remote MCP server
  └─ OpenTelemetry traces and logs (optional) ─▶ otlp.grpc_listen
```

| File | What it is |
| --- | --- |
| [`setup_gemini.py`](setup_gemini.py) | selects the gateway, routes the MCP servers, checks for bypasses (standard library only) |
| [`config/settings.json`](config/settings.json) | an example `~/.gemini/settings.json`, as the script writes it |
| [`config/system-settings.json`](config/system-settings.json) | an administrator file that makes the routing mandatory |
| [`e2e/run.py`](e2e/run.py) | the end-to-end check run in CI with the real Gemini CLI |

Tested with Gemini CLI **0.70.0** (lowest supported), **0.74.1**, and the
latest release every week.

## Quick start

1. Run `undenia-gateway` with a **generic** upstream for the Gemini API (the
   gateway holds the real Google API key and sends it as `x-goog-api-key`),
   and issue one token per Gemini CLI installation:

   ```yaml
   upstreams:
     - name: gemini
       kind: generic
       provider: google
       base_url: https://generativelanguage.googleapis.com
       api_key: { env: GEMINI_API_KEY }   # the real key, on the gateway only
       auth_header: x-goog-api-key
   ```

   ```sh
   undenia-gateway token --config /etc/undenia/gateway.yaml \
     --agent gemini-alice-laptop --name "Gemini CLI (alice, laptop)" --ttl 86400
   ```

2. Give the gateway URL and the token to Gemini CLI, in its environment
   (Gemini CLI has no setting for the API base URL, only this variable):

   ```sh
   export GOOGLE_GEMINI_BASE_URL=http://127.0.0.1:8787/gemini
   export GEMINI_API_KEY=<gateway token>         # sent as x-goog-api-key, accepted by the gateway
   export UNDENIA_GATEWAY_TOKEN=$GEMINI_API_KEY  # MCP servers and telemetry
   ```

3. Route Gemini CLI through the gateway. `undenia-gateway` must be on the
   `PATH` (or pass `--gateway-bin`):

   ```sh
   python3 setup_gemini.py install --gateway http://127.0.0.1:8787 --http github
   python3 setup_gemini.py check --gateway http://127.0.0.1:8787
   ```

   `install` edits `~/.gemini/settings.json` (`--settings` for a project's
   `.gemini/settings.json` or the system file):

   - selects the Gemini API key authentication
     (`security.auth.selectedType = "gemini-api-key"`): with the variables
     above, every model call goes to the gateway;
   - wraps every stdio MCP server with `undenia-gateway mcp-stdio` and points
     the remote servers named with `--http` at `/mcp/<name>` (declare them in
     the gateway's `mcp.servers`, with their credential, which is removed from
     `settings.json`). The entries come from
     `undenia-gateway mcp-config --client gemini`;
   - turns on Gemini CLI's environment variable redaction
     (`security.environmentVariableRedaction.enabled`): by default the
     commands Gemini CLI runs see its whole environment, the token included;
   - turns off the usage statistics Gemini CLI sends to Google
     (`privacy.usageStatisticsEnabled = false`) and the export of prompts in
     clear (`telemetry.logPrompts = false`).

   The previous file is kept as `settings.json.undenia-backup`; `restore`
   puts it back (comments in the file are not kept: they stay in the
   backup). `check` reads the user and system settings and the environment,
   exits with status 1 and lists what still bypasses the gateway.
   `--token-file` makes the stdio wrapper read a token file kept fresh by a
   rotation job. `--dry-run` prints the file without writing it.

4. Use Gemini CLI as usual: `gemini`, or headless `gemini -p "..."`. Stdio MCP
   servers start only in a trusted folder (Gemini CLI's folder trust).

## By hand

```json
{
  "security": {
    "auth": { "selectedType": "gemini-api-key" },
    "environmentVariableRedaction": { "enabled": true, "allowed": ["UNDENIA_GATEWAY_TOKEN"] }
  },
  "privacy": { "usageStatisticsEnabled": false },
  "mcpServers": {
    "filesystem": {
      "command": "undenia-gateway",
      "args": ["mcp-stdio", "--server", "filesystem", "--gateway", "http://127.0.0.1:8787",
               "--", "npx", "-y", "@modelcontextprotocol/server-filesystem@2.5.0", "/srv/project"],
      "env": { "UNDENIA_GATEWAY_TOKEN": "$UNDENIA_GATEWAY_TOKEN" }
    },
    "github": {
      "httpUrl": "http://127.0.0.1:8787/mcp/github",
      "headers": { "Authorization": "Bearer $UNDENIA_GATEWAY_TOKEN" }
    }
  }
}
```

Gemini CLI expands `$VAR` and `${VAR}` when it loads its settings: the file
names the variable, never the token. `undenia-gateway mcp-config --client
gemini --server <name> [-- <command>...]` prints the MCP entries. The
credential of a remote server stays on the gateway (`mcp.servers[].bearer`).

## Make it mandatory: system settings

Gemini CLI reads a system settings file that overrides user and project
settings: `/etc/gemini-cli/settings.json` on Linux (or the path in
`GEMINI_CLI_SYSTEM_SETTINGS_PATH`). Gemini CLI ignores it if a directory above
it is writable by other users.
[`config/system-settings.json`](config/system-settings.json) pins the
authentication (`security.auth.selectedType` and `enforcedType`), defines the
routed MCP servers and allows only them (`mcp.allowed`), and sets the
redaction, privacy and telemetry settings. The end-to-end check runs Gemini
CLI with user settings that select Google sign-in, redefine a routed server
and add an unwrapped one; with the system file, the calls go through the
gateway and the unwrapped server is not offered to the model.

The API base URL is an environment variable: set it (and remove Google
credentials) in the environment your fleet gives developers, and block direct
egress to `generativelanguage.googleapis.com` (see
[Prevent bypass](#prevent-bypass)).

## OpenTelemetry

Gemini CLI exports OpenTelemetry **traces**, **logs** and **metrics**. What
they hold (checked on Gemini CLI 0.74.1):

- with `telemetry.logPrompts = false` (the setup's value): span and log
  names, tool names, call ids, durations, token counts, models, status. No
  prompt, answer, command, argument or result. Traces need
  `telemetry.traces = true` to carry the tool name;
- with `telemetry.logPrompts` on (**Gemini CLI's default** when telemetry is
  enabled): the prompt, the answer, the tool arguments and results, in clear,
  in spans (`gen_ai.input.messages`, `gen_ai.output.messages`) and log
  records (`prompt`, `request_text`, `response_text`, `function_args`);
- in both cases, the resource attributes hold the command line
  (`process.command_args`, which contains a prompt given with `-p`), the user
  name (`process.owner`), the host name and an installation id.

`install --otel` sends traces and logs to the gateway's **OTLP/gRPC**
listener (set `otlp.grpc_listen` in the gateway configuration; default
endpoint: the gateway's host, port 4317, `--otlp-endpoint` for another),
authenticated with the token read from the environment:

```json
"telemetry": {
  "enabled": true,
  "target": "local",
  "otlpEndpoint": "http://127.0.0.1:4317",
  "otlpProtocol": "grpc",
  "otlpHeaders": { "Authorization": "Bearer ${UNDENIA_GATEWAY_TOKEN}" },
  "traces": true,
  "logPrompts": false
}
```

OTLP/HTTP works too: `"otlpProtocol": "http"` with `"otlpEndpoint":
"https://<gateway>/v1/otlp"` (Gemini CLI appends `/v1/traces`, `/v1/logs` and
`/v1/metrics`, which the receiver serves). Metrics are accepted and dropped,
over both protocols.

The receiver maps Gemini CLI's spans (`gen_ai.agent.name = "gemini-cli"`):

| Span | Declared events | Notes |
| --- | --- | --- |
| `tool_call` of a built-in tool | `mcp.call`, `mcp.result` | `server` = `gemini-cli:local`, `tool`, `call_id` (Gemini CLI's), `conversation_id` (session id); `args_sha256` / `result_sha256` of `gen_ai.input.messages` / `gen_ai.output.messages` with `logPrompts` on, else `args_missing` / `result_missing`; `error` when the span status is an error |
| `tool_call` of an MCP tool (`mcp_<server>_<tool>`) | none | the gateway observes the call itself |
| `llm_call` | `llm.request`, `llm.response` | `provider` = `gemini`, `model`, `tokens_in`, `tokens_out`, `operation` = `generate_content`; `body_sha256` of the system instructions and tool definitions (and of the messages with `logPrompts` on) |
| other spans (`schedule_tool_calls`, `agent_call`, `user_prompt`...) | none | |

Tool and model names are on the spans only with `telemetry.traces = true`
(which `install --otel` sets); without them the spans give no event. These
events are **declared**: Gemini CLI reports them, the gateway chains and signs
them and attributes them to the token's agent (`declared_agent_id` =
`gemini-cli`, `via.name` = `gemini-cli`). A failed shell command (non-zero
exit) is not marked as failed: Gemini CLI reports it in the tool output, not
in the span status.

## What is recorded

Everything below is **observed** by the gateway and signed with its key; the
agent is the identity in the gateway token.

| Gemini CLI does | Undenia event | `data` (main fields) |
| --- | --- | --- |
| a model call (`streamGenerateContent`, streamed) | `llm.request`, `llm.response` | `endpoint` (`/v1beta/models/<model>:streamGenerateContent`), `request_id`, `body_sha256`, `status`, `outcome`, `latency_ms` |
| a rejected model call | `llm.response` | `status` (for example 400 or 429) |
| an MCP tool call | `mcp.call`, `mcp.result` | `server`, `tool`, `call_id`, `args_sha256`, `result_sha256`, `status`, `policy` |
| a tool call the policy denies | `mcp.call` (`policy: deny`), `mcp.result` (`status: blocked`) | the server never sees the call |
| a tool call that needs approval | `approval.requested`, `approval.decided` | see [MCP policy and approvals](../../gateway/README.md#mcp-policy-and-approvals) |
| a built-in tool (shell command, file write or edit, file read) | `mcp.call`, `mcp.result` **declared** from the telemetry (with `--otel`, see above) | without telemetry, its arguments and result travel in the next model request, recorded by hash |

The Gemini API names the model in the URL, not in the body, and reports
token usage as `usageMetadata`: the gateway reads both for a generic upstream
(`model` from `/models/<model>:<method>`, then the `modelVersion` that
answered; `stream` from `streamGenerateContent`; `tokens_in` =
`promptTokenCount`, `tokens_out` = `candidatesTokenCount` +
`thoughtsTokenCount`).

Only hashes of prompts, answers, tool arguments and results are chained
(`recording.store_bodies: false`, or bodies encrypted apart with secrets
redacted). The gateway token travels in the `x-goog-api-key` or
`Authorization` header and is never recorded; the documented settings put no
secret in a URL or in `settings.json`. The end-to-end check asserts that no
prompt, answer, shell command or output, file content, MCP argument or
result, provider key, upstream credential or token appears in the export,
that Gemini CLI writes the token to no file, and that the commands it runs
cannot read it.

## Trust model, in plain words

- Gemini CLI does not report anything: the gateway sees the calls because they
  go through it, and signs what it saw. Someone who controls the machine can
  stop using the gateway (use the system settings and egress rules), but
  cannot make the gateway sign a call that did not go through it.
- If the gateway is down, model calls and wrapped MCP calls fail: nothing can
  happen unrecorded. Gemini CLI retries a failed connection up to 10 times
  with backoff (a few minutes); `general.maxAttempts` and
  `general.retryFetchErrors = false` make it give up sooner.
- If the OTel receiver is down, Gemini CLI prints an export error: telemetry
  never blocks a session.
- The result of a stdio tool call is reported by the `mcp-stdio` wrapper,
  which runs as the Gemini CLI user (see the gateway's
  [limits](../../gateway/README.md#limits-and-known-gaps)).

## Prevent bypass

- Built-in tools (`run_shell_command`, `write_file`, `replace`, `read_file`,
  `web_fetch`...) run inside Gemini CLI: the gateway does not record them as
  tool calls, and `web_fetch` reaches the web from the Gemini CLI machine.
  Restrict them with Gemini CLI's own settings (`tools.core`, `tools.exclude`,
  approval mode, sandbox), enforceable in the system settings.
- Google sign-in (`oauth-personal`), Vertex AI (`GOOGLE_GENAI_USE_VERTEXAI`)
  and Cloud Shell credentials call Google directly: `enforcedType` in the
  system settings refuses them, and `check` reports them.
- Extensions can bring their own MCP servers: keep `mcp.allowed` in the
  system settings.
- Keep Google API keys and credentials (`GOOGLE_API_KEY`,
  `GOOGLE_APPLICATION_CREDENTIALS`) off the machine, and block direct egress
  to Google's APIs: see the gateway's
  [Prevent bypass](../../gateway/README.md#prevent-bypass) section. The
  gateway token is useless at Google; `check` warns when `GEMINI_API_KEY`
  looks like a Google key.
- Run `setup_gemini.py check` in your fleet tooling: it exits with status 1
  as soon as the model calls or an MCP server bypass the gateway.

## Agent identity

One gateway token per Gemini CLI installation (user and machine), with an
agent id such as `gemini-alice-laptop`. Tokens are short-lived (`--ttl`,
capped by the gateway's `auth.max_token_ttl_secs`); Gemini CLI reads
`GEMINI_API_KEY` when it starts, so a rotated token takes effect at the next
session (the stdio wrapper reads a `--token-file` before each call).

## Limits

- Built-in tools are recorded only with telemetry on (`--otel`, see
  [OpenTelemetry](#opentelemetry)), as declared events; their arguments and
  results are hashed only with `logPrompts` on. A failed shell command is not
  marked as failed (Gemini CLI keeps the span status OK).
- Gemini CLI keeps its own local history (`~/.gemini/tmp/`, chats, logs) with
  prompts in clear on the machine.
- Vertex AI and Google sign-in are not covered: only the Gemini API key
  authentication goes through the gateway.
- Older releases: 0.65 to 0.69 route model calls and stdio MCP servers, but
  their MCP client fails on the gateway's Streamable HTTP endpoint; releases
  before 0.65 cannot authenticate their telemetry (no `otlpHeaders`).

## Development

```sh
uv sync
uv run --no-sync pytest            # unit tests on recorded fixtures, coverage ≥ 90 %
uvx ruff@0.17.6 check . && uvx ruff@0.17.6 format --check . && uv run --no-sync mypy
cargo build -p undenia-gateway -p undenia-verify          # from the repository root
e2e/install_gemini.sh locked /tmp/gemini                  # or lowest, latest, a version
uv run --no-sync python e2e/run.py --bin-dir ../../target/debug \
  --gemini /tmp/gemini/node_modules/.bin/gemini
```

Gemini CLI reads a system settings file only if it and every directory above
it are owned by root: the system settings scenario writes its file as root, or
with `sudo -n` under `/etc` (removed at the end), and is skipped otherwise
(`--system-settings` makes it mandatory, as in CI). `--capture DIR` keeps what Gemini
CLI sent; `e2e/fixtures.py` turns it into the fixtures under
`tests/fixtures/`, content replaced.
