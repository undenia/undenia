# MCP client configurations through undenia-gateway

[![Tested with Claude Code 2.1.355, latest](https://img.shields.io/badge/tested%20with%20Claude%20Code-2.1.355%2C%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#mcp-clients) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-mcp.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-mcp.yml?query=event%3Aschedule)

One file per client, as printed by `undenia-gateway mcp-config` for two
servers:

- `filesystem`: a local stdio server
  (`npx -y @modelcontextprotocol/server-filesystem /srv/work`) wrapped by
  `undenia-gateway mcp-stdio`;
- `github`: a Streamable HTTP server declared in the gateway's `mcp.servers`
  and reached at `http://127.0.0.1:8787/mcp/github` with the gateway token.

| Client | File | Where it goes |
| --- | --- | --- |
| Claude Code | [`claude-code.json`](claude-code.json) | `.mcp.json` at the project root, or `claude mcp add-json` |
| Claude Desktop | [`claude-desktop.json`](claude-desktop.json), [`claude-desktop-connector.txt`](claude-desktop-connector.txt) | `claude_desktop_config.json` (stdio); remote servers are custom connectors |
| Codex CLI | [`codex.config.toml`](codex.config.toml) | `~/.codex/config.toml` |
| Gemini CLI | [`gemini.json`](gemini.json) | `~/.gemini/settings.json` or `.gemini/settings.json` |
| Cursor | [`cursor.json`](cursor.json) | `~/.cursor/mcp.json` or `.cursor/mcp.json` |
| VS Code (Copilot agent mode) | [`vscode.json`](vscode.json) | `.vscode/mcp.json` or the user `mcp.json` |
| GitHub Copilot (portable format) | [`copilot.json`](copilot.json) | `.mcp.json` or `~/.copilot/mcp-config.json` |
| Cline | [`cline.json`](cline.json) | `cline_mcp_settings.json` |
| Continue | [`continue.mcpServers.yaml`](continue.mcpServers.yaml) | `.continue/mcpServers/undenia-gateway.yaml` |
| Goose | [`goose.config.yaml`](goose.config.yaml) | `~/.config/goose/config.yaml` |
| OpenCode | [`opencode.json`](opencode.json) | `opencode.json` or `~/.config/opencode/opencode.json` |
| Zed | [`zed.json`](zed.json) | Zed `settings.json` |
| Windsurf | [`windsurf.json`](windsurf.json) | `~/.codeium/windsurf/mcp_config.json` |

Print the snippet for your own server instead of editing these files:

```sh
# Local stdio server: give its command after --
undenia-gateway mcp-config --client cursor --server filesystem -- npx -y @modelcontextprotocol/server-filesystem /srv/work
# Remote server declared in the gateway configuration
undenia-gateway mcp-config --client codex --server github --config /etc/undenia/gateway.yaml
```

No file contains a token: the snippets read it from `UNDENIA_GATEWAY_TOKEN`
with each client's own syntax (`${UNDENIA_GATEWAY_TOKEN}`, `${env:...}`,
`{env:...}`, `$...`, `${{ secrets.... }}`, a VS Code password input), or, for
Claude Desktop, Cline and Zed, which do not expand variables, hold the
placeholder `<gateway token>`. For those three, prefer `--token-file` with
stdio servers.

## How these files are tested

- `cargo test -p undenia-gateway --test mcp_config_snapshots`: the files and
  every variant in `gateway/tests/snapshots/mcp-config/` match the generator
  (`UPDATE_SNAPSHOTS=1` to regenerate after a deliberate change), and each
  parses with the fields its client documents.
- [`ci/check_configs.py`](ci/check_configs.py): validation against the JSON
  schemas published by Codex, Gemini CLI and OpenCode, downloaded at run time
  (weekly in CI: a client that changes its format opens an issue), and of
  [`../../server.json`](../../server.json) against the MCP registry schema.
- [`ci/e2e.py`](ci/e2e.py): for every client, the snippet is read the way the
  client reads it ([`ci/client_configs.py`](ci/client_configs.py)), the
  server is started or reached exactly as written, and tools are called with
  the MCP Python SDK through the gateway; the export is verified with both
  verifiers.
- [`ci/real_clients.py`](ci/real_clients.py): Claude Code, Codex CLI, Gemini
  CLI, OpenCode and Goose run headless against a scripted local model
  ([`ci/fake_llm.py`](ci/fake_llm.py), no account or API key) and call a tool
  through the gateway.

The workflow is [`.github/workflows/integrations-mcp.yml`](../../../.github/workflows/integrations-mcp.yml).
