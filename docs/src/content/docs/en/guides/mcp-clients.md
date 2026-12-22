---
title: MCP clients
description: Record every MCP tool call of Claude Code, Codex, Gemini CLI, Cursor, VS Code and other MCP clients through undenia-gateway.
---

`undenia-gateway` sits between your MCP client and its MCP servers. Every tool call becomes an `mcp.call` and an `mcp.result` event, signed by the gateway and attributed to the client's gateway token, and the gateway applies your tool policy (allow, deny, human approval). Only hashes of tool arguments and results go into the chain. You keep your client and its configuration file: one entry per server changes.

Two ways through the gateway:

- **Local (stdio) servers**: the client starts `undenia-gateway mcp-stdio`, which starts the real server and asks the gateway to check and record each call.
- **Remote (Streamable HTTP) servers**: you declare the server in the gateway configuration (`mcp.servers`), and the client connects to `<gateway>/mcp/<name>` with its gateway token.

## Get the configuration for your client

`undenia-gateway mcp-config` prints the entry in your client's format. Supported clients: `claude-code`, `claude-desktop`, `codex`, `gemini`, `cursor`, `vscode`, `copilot`, `cline`, `continue`, `goose`, `opencode`, `zed`, `windsurf`.

```bash
# A local server: give its command after --
undenia-gateway mcp-config --client cursor --server filesystem \
  -- npx -y @modelcontextprotocol/server-filesystem /srv/work

# A remote server declared in the gateway configuration
undenia-gateway mcp-config --client codex --server github --config /etc/undenia/gateway.yaml
```

The snippet goes to standard output; where to put it goes to standard error. Ready-made files for each client are in [`gateway/examples/mcp-clients/`](https://github.com/undenia/undenia/tree/main/gateway/examples/mcp-clients).

Each client gets one gateway token, issued for its own agent identity:

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml --agent laptop-alice --ttl 28800
export UNDENIA_GATEWAY_TOKEN=<the token>
```

The snippets never contain the token. They read `UNDENIA_GATEWAY_TOKEN` with the client's own syntax:

| Client | File | Token |
| --- | --- | --- |
| Claude Code | `.mcp.json`, or `claude mcp add-json` | `${UNDENIA_GATEWAY_TOKEN}` |
| Claude Desktop | `claude_desktop_config.json` (stdio only) | placeholder to replace, or token file |
| Codex CLI | `~/.codex/config.toml` | `env_vars`, `bearer_token_env_var` |
| Gemini CLI | `~/.gemini/settings.json` | `$UNDENIA_GATEWAY_TOKEN`, allowed in `security.environmentVariableRedaction` |
| Cursor | `~/.cursor/mcp.json` | `${env:UNDENIA_GATEWAY_TOKEN}` |
| VS Code (Copilot agent mode) | `.vscode/mcp.json` | password prompt (`${input:undenia-gateway-token}`) |
| GitHub Copilot (portable format) | `.mcp.json`, `~/.copilot/mcp-config.json` | `${UNDENIA_GATEWAY_TOKEN}` |
| Cline | `cline_mcp_settings.json` | placeholder to replace, or token file |
| Continue | `.continue/mcpServers/undenia-gateway.yaml` | `${{ secrets.UNDENIA_GATEWAY_TOKEN }}` |
| Goose | `~/.config/goose/config.yaml` | `env_keys` |
| OpenCode | `opencode.json` | `{env:UNDENIA_GATEWAY_TOKEN}` |
| Zed | `settings.json` (`context_servers`) | placeholder to replace, or token file |
| Windsurf | `~/.codeium/windsurf/mcp_config.json` | `${env:UNDENIA_GATEWAY_TOKEN}` |

A stdio entry looks like this (Claude Code):

```json
{
  "mcpServers": {
    "filesystem": {
      "type": "stdio",
      "command": "undenia-gateway",
      "args": ["mcp-stdio", "--server", "filesystem", "--gateway", "http://127.0.0.1:8787",
               "--", "npx", "-y", "@modelcontextprotocol/server-filesystem", "/srv/work"],
      "env": { "UNDENIA_GATEWAY_TOKEN": "${UNDENIA_GATEWAY_TOKEN}" }
    }
  }
}
```

and a remote entry like this (Codex CLI):

```toml
[mcp_servers.github]
url = "http://127.0.0.1:8787/mcp/github"
bearer_token_env_var = "UNDENIA_GATEWAY_TOKEN"
```

Notes per client:

- **Claude Desktop** reads only local servers from its configuration file. Its remote servers are custom connectors (Settings → Connectors) that Anthropic's cloud reaches over public HTTPS on port 443: publish the gateway behind your reverse proxy and choose the API key authentication sent as `Authorization: Bearer`. `mcp-config --client claude-desktop` prints these steps for a remote server.
- **Gemini CLI** hides from MCP servers the variables whose name contains `TOKEN`, `KEY` or `SECRET`. The snippet lists `UNDENIA_GATEWAY_TOKEN` in `security.environmentVariableRedaction.allowed`; keep it when you merge the snippet.
- **Codex CLI** passes only a few variables to stdio servers: the snippet forwards the token with `env_vars`.
- **VS Code** asks for the token once and keeps it in its secret storage. The `copilot` format is the one read by the Copilot harness and the Copilot CLI.
- **Claude Desktop, Cline and Zed** do not expand variables: replace `<gateway token>` and keep the file private, or use a token file (below) with stdio servers.
- Plain `http://` is for a gateway on the same machine. Use `https://` otherwise, and add the gateway's host name to `mcp.allowed_hosts`.

## Token rotation

Gateway tokens expire (at most `auth.max_token_ttl_secs`). For a client that runs for days, a rotation job on a host that holds the token key writes a fresh token to the client's token file, atomically and readable by its owner only:

```bash
# every 30 minutes (cron, systemd timer, Kubernetes CronJob)
undenia-gateway token --config /etc/undenia/gateway.yaml --agent laptop-alice --ttl 3600 \
  --out /home/alice/.config/undenia/gateway-token
```

Then generate the snippet with `--token-file`:

- **stdio servers, every client**: the wrapper reads the file before each call (`mcp-stdio --token-file`). A rotated token is used without restarting the client. A missing or expired token refuses the call at once.
- **Remote servers, Claude Code and Codex CLI**: the snippet sets a headers helper (`headersHelper`, `http_headers_helper`) that runs `undenia-gateway mcp-headers --token-file <path>` at each connection.
- **Remote servers, other clients**: they read the token when they connect. Restart them (or reconnect the server) after a rotation, or issue a token that lasts the working session.

`undenia-gateway token --format env` prints `UNDENIA_GATEWAY_TOKEN=<token>` for an environment file.

## What gets recorded

| Source | Event | Content |
| --- | --- | --- |
| tool call | `mcp.call` | server, tool, call identifier, `args_sha256`, policy decision |
| tool result | `mcp.result` | `result_sha256`, status (`ok`, `tool_error`, `upstream_error`, `blocked`), duration |
| approval | `approval.requested`, `approval.decided` | for tools that require one |

Arguments and results never appear in clear in the chain: the gateway stores them, with secrets redacted and encrypted, apart from the chain, or only their hash with `store_bodies: false`. The token is never recorded, never put in a URL and never in a command line.

## Trust model in plain words

The gateway records what it sees and signs it with its own key. Over Streamable HTTP, it sees the call and the result itself. With a stdio server, the wrapper runs next to the agent, as the agent's user: the gateway decides whether the call may go ahead and records it before it reaches the server, but the result it records is the one reported by the wrapper. Each event names the agent of the token that sent it, so one token per client installation tells you who did what.

## Prevent bypass

The gateway only records what goes through it. A user who edits the client configuration can start the bare server. Distribute the client configuration centrally where the client allows it (Claude Code managed MCP settings, Codex administrator requirements, VS Code and Copilot organization policies), let only the gateway reach remote MCP servers and hold their credentials, and run the Undenia sensor next to the agent. See [Prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).

## Limits

- Server-to-client MCP requests (sampling, elicitation) and server notifications are not forwarded yet.
- Remote servers are reached over one shared upstream session per server. Wrap servers that keep per-session state with `mcp-stdio` instead.
- Claude Desktop's remote connectors need a gateway reachable from the internet over HTTPS.
- The configuration formats change. Each snippet is checked every week against the schemas published by Codex, Gemini CLI and OpenCode, and real Claude Code, Codex CLI, Gemini CLI, OpenCode and Goose runs call a tool through the gateway. The other clients are tested by reading their configuration as documented.
