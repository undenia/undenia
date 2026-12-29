---
title: Gemini CLI
description: Record every model call and every MCP tool call of Gemini CLI by routing its Gemini API calls and its MCP servers through undenia-gateway.
---

[Gemini CLI](https://github.com/google-gemini/gemini-cli) sends its model calls to the Gemini API, at an address it reads from its environment, and its tool calls to MCP servers. Point both at [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway): each model call becomes an `llm.request` and an `llm.response` event, and each MCP tool call an `mcp.call` and an `mcp.result` event, observed and signed by the gateway. Nothing is installed in Gemini CLI, no Google key is on the developer's machine, and only hashes of prompts, answers, tool arguments and results are chained.

Tested with Gemini CLI 0.70.0 (lowest supported), 0.74.1 and the latest release every week.

## Install

You need a running `undenia-gateway` with a generic upstream for the Gemini API. The gateway holds the real Google API key and sends it in the `x-goog-api-key` header:

```yaml
upstreams:
  - name: gemini
    kind: generic
    provider: google
    base_url: https://generativelanguage.googleapis.com
    api_key: { env: GEMINI_API_KEY }   # the real key, on the gateway only
    auth_header: x-goog-api-key
```

Issue one token per Gemini CLI installation:

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml \
  --agent gemini-alice-laptop --name "Gemini CLI (alice, laptop)" --ttl 86400
```

Give Gemini CLI the gateway's address and the token through its environment. Gemini CLI has no setting for the API address, only this variable; it sends `GEMINI_API_KEY` as `x-goog-api-key`, a header the gateway accepts as the agent token:

```bash
export GOOGLE_GEMINI_BASE_URL=http://127.0.0.1:8787/gemini
export GEMINI_API_KEY=<gateway token>
export UNDENIA_GATEWAY_TOKEN=$GEMINI_API_KEY   # MCP servers and telemetry
```

Then run the setup script from [`integrations/gemini-cli`](https://github.com/undenia/undenia/tree/main/integrations/gemini-cli) (standard library only), with `undenia-gateway` on the `PATH`:

```bash
python3 setup_gemini.py install --gateway http://127.0.0.1:8787 --http github
python3 setup_gemini.py check --gateway http://127.0.0.1:8787
```

`install` edits `~/.gemini/settings.json` (or the file given with `--settings`). It selects the Gemini API key authentication, wraps every stdio MCP server with `undenia-gateway mcp-stdio`, points the remote servers named with `--http` at the gateway's `/mcp/<name>` proxy and removes their credential (the entries come from `undenia-gateway mcp-config --client gemini`), turns on Gemini CLI's environment variable redaction so that the commands it runs cannot read the token, and turns off the usage statistics Gemini CLI sends to Google and the export of prompts in clear. The previous file is kept, and `restore` puts it back. `check` reads the user and system settings and the environment, exits with status 1 and lists what still bypasses the gateway.

Stdio MCP servers start only in a folder Gemini CLI trusts.

## Configuration by hand

In `~/.gemini/settings.json`:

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

Gemini CLI replaces `$VAR` and `${VAR}` with the variable's value when it loads its settings, so the file names the variable and never holds the token. `undenia-gateway mcp-config --client gemini --server <name>` prints the MCP entries. The remote server's credential stays on the gateway (`mcp.servers[].bearer`).

## Make it mandatory

Gemini CLI reads a system settings file that overrides user and project settings: `/etc/gemini-cli/settings.json` on Linux, or the path in `GEMINI_CLI_SYSTEM_SETTINGS_PATH`. It ignores the file if a directory above it is writable by other users. The [example](https://github.com/undenia/undenia/blob/main/integrations/gemini-cli/config/system-settings.json) pins the authentication (`security.auth.selectedType` and `enforcedType`), defines the routed MCP servers and allows only them (`mcp.allowed`), and sets the redaction, privacy and telemetry settings. Users can then neither sign in with Google nor start an MCP server that skips the gateway. The API address is an environment variable: set it in the environment your fleet gives developers, keep Google credentials off the machines and block direct egress to Google's APIs.

## OpenTelemetry

Gemini CLI exports traces, logs and metrics. With `telemetry.logPrompts` off, as the setup writes it, they hold names, tool names, call ids, durations, token counts and models, but no prompt, answer, command, argument or result. With `logPrompts` on, which is Gemini CLI's default once telemetry is enabled, spans and log records carry the prompt, the answer and the tool arguments and results in clear. In both cases the resource attributes hold the command line (and so a prompt given with `-p`), the user name and the host name: send this telemetry only to a collector you trust.

`install --otel` sends traces and logs to the gateway's OTLP/gRPC listener (`otlp.grpc_listen` in the gateway configuration, port 4317 on the gateway's host by default, `--otlp-endpoint` for another address), authenticated with `"otlpHeaders": {"Authorization": "Bearer ${UNDENIA_GATEWAY_TOKEN}"}`. OTLP/HTTP works too: set `"otlpProtocol": "http"` and `"otlpEndpoint": "https://<gateway>/v1/otlp"` (Gemini CLI appends `/v1/traces`, `/v1/logs` and `/v1/metrics`, which the receiver serves). Metrics are accepted and dropped.

The receiver turns each built-in tool call (`tool_call` span: shell command, file write or edit, file read...) into a declared `mcp.call` + `mcp.result` with `server` = `gemini-cli:local`, the tool name and Gemini CLI's call id, and each model call (`llm_call` span) into a declared `llm.request` + `llm.response` with the model and the token counts. With `logPrompts` off, the tool events carry names only (`args_missing`, `result_missing`); with it on, the receiver hashes the arguments and results on arrival and keeps only the hashes (the content still crosses the network in clear up to the gateway, which is why the setup keeps `logPrompts` off and `check` reports it on). MCP tools (`mcp_<server>_<tool>`) give no declared event: the gateway already observes them. These events are declared by Gemini CLI, chained and signed by the gateway, and attributed to the agent of the token that sent them.

## What is recorded

| Gemini CLI does | Event |
| --- | --- |
| a model call (`streamGenerateContent`, streamed) | `llm.request`, `llm.response` (`endpoint` with the model name, `body_sha256`, `status`) |
| a model call rejected by the provider | `llm.response` with its HTTP status |
| an MCP tool call | `mcp.call`, `mcp.result` (`args_sha256`, `result_sha256`, `status`) |
| a tool call denied by the gateway policy | `mcp.call` (`policy: deny`), `mcp.result` (`blocked`) |
| a tool call that needs a human | `approval.requested`, `approval.decided` |
| a built-in tool (shell command, file write or edit), with `--otel` | `mcp.call`, `mcp.result` declared from Gemini CLI's telemetry (`server: gemini-cli:local`, `tool`, `call_id`; argument and result hashes only with `logPrompts` on); without telemetry, its arguments and result are part of the next model request, recorded by hash |

Each event is attributed to the agent of the gateway token. The Gemini API names the model in the URL and reports token usage as `usageMetadata`: the gateway reads both for a `generic` upstream, so model calls carry `model` (the requested model, then the model version that answered), `stream` and `tokens_in` / `tokens_out` (output tokens include thinking tokens).

## Trust model, in plain words

Gemini CLI reports nothing itself: the gateway sees the calls because they go through it, and signs what it saw. Someone who controls the machine can stop using the gateway, but cannot make it sign a call that did not go through it. If the gateway is down, model calls and wrapped tool calls fail: nothing happens unrecorded. Gemini CLI retries a failed connection for a few minutes; `general.maxAttempts` and `general.retryFetchErrors: false` make it give up sooner. If the telemetry receiver is down, Gemini CLI only prints an error.

## Prevent bypass

Built-in tools (the shell, file writes and edits, `web_fetch`) run inside Gemini CLI, so the gateway cannot see them as tool calls: limit them with Gemini CLI's tool, approval and sandbox settings, which the system settings can enforce. Google sign-in, Vertex AI and Cloud Shell credentials call Google directly: `enforcedType` refuses them and `check` reports them. Extensions can bring their own MCP servers: keep `mcp.allowed` in the system settings. Keep Google keys off the machine and block direct egress to providers, as described in the gateway's [Prevent bypass](https://github.com/undenia/undenia/tree/main/gateway#prevent-bypass) section; the gateway token is useless at Google.

## Limits

- Built-in tools are recorded only with telemetry on (`--otel`, with `telemetry.traces`), as declared events; their arguments and results are hashed only with `logPrompts` on. A failed shell command (non-zero exit) is not marked as failed: Gemini CLI reports it in the tool output, not in the span status.
- Gemini CLI's own local history keeps prompts and answers in clear on the machine.
- Vertex AI and Google sign-in are not covered: only the Gemini API key authentication goes through the gateway.
- Gemini CLI 0.65 to 0.69 route model calls and stdio MCP servers, but their MCP client fails on the gateway's Streamable HTTP endpoint; releases before 0.65 cannot authenticate their telemetry.
