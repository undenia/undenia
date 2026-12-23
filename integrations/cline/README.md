# @undenia/cline-hooks

[![Tested with Cline CLI 3.0.3 to latest](https://img.shields.io/badge/tested%20with%20Cline%20CLI-3.0.3%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#cline) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-cline.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-cline.yml?query=event%3Aschedule)

Cline hooks that record every tool call of your [Cline](https://github.com/cline/cline) agent as [Undenia](https://undenia.com) evidence: commands, file reads and edits, and MCP tools that do not go through the gateway. Only SHA-256 hashes of arguments and results leave your machine. The local Undenia sensor or `undenia-gateway` chains and signs the events; the hooks never sign anything.

Together with `undenia-gateway` as Cline's model provider and in front of its MCP servers, you get the whole picture:

| Cline | Undenia event | Recorded by |
| --- | --- | --- |
| model call (streamed or not, failed included) | `llm.request` / `llm.response` | `undenia-gateway` (observed, signed by the gateway) |
| MCP call | `mcp.call` / `mcp.result` | `undenia-gateway` (observed) |
| built-in tool (`run_commands`, `editor`, `execute_command`, `write_to_file`...) | `mcp.call` / `mcp.result`, `server: cline:local` | these hooks (declared) |

## Install

Node.js 20.19 or newer.

```bash
npm install --global @undenia/cline-hooks
undenia-cline-hooks install --endpoint https://gateway.example.com --token-file ~/.config/undenia/token
undenia-cline-hooks check --gateway https://gateway.example.com
```

`install` writes a `PostToolUse` hook file in `<Documents>/Cline/Hooks/` (your Documents folder as Cline for VS Code finds it: `xdg-user-dir DOCUMENTS` on Linux, "My Documents" on Windows; on a usual desktop that is `~/Documents/Cline/Hooks/`, which Cline CLI 3.x reads too; when they differ, `install` says so and Cline CLI users add `--hooks-dir ~/.cline/hooks`) and its configuration in `~/.config/undenia/cline-hooks.json`. Restart Cline. Options:

| Option | Default | Meaning |
| --- | --- | --- |
| `--endpoint` | `UNDENIA_ENDPOINT`, then the local sensor | `https://<gateway>`, `unix://<socket>` or `pipe://<name>` |
| `--token-file` | `UNDENIA_TOKEN` in Cline's environment | gateway token file, mode 600 (Cline for VS Code is usually started without your shell's variables: use a file) |
| `--agent-id` | `cline` | claimed agent id (kept as `declared_agent_id`; the gateway attributes events to the token) |
| `--mode` | `post` | `pre-and-post`: also a `PreToolUse` hook that declares each call **before** it runs |
| `--strict` | off | stop the task when a call cannot be recorded (see below) |
| `--project DIR` | | install in `<DIR>/.clinerules/hooks` instead (one workspace; the files hold paths of this machine: keep them out of the repository) |
| `--hooks-dir DIR` | `<Documents>/Cline/Hooks` | any other hooks directory, such as `~/.cline/hooks` or the one given to `cline --hooks-dir` |
| `--timeout-ms` | `2000` | how long one send may take (one retry) |
| `--mcp-settings FILE` | the `cline_mcp_settings.json` files found | MCP servers already routed through the gateway are not declared twice (`--record-routed` to declare them anyway) |

`uninstall` removes the hook files it wrote (never someone else's) and the configuration.

Cline runs one hook file per name and directory: if you already have a `PostToolUse` there, `install` refuses (use `--project`, `--hooks-dir`, or `--force` to replace it).

Tested with Cline CLI 3.0.3, 3.0.77 and the latest release every week, and Cline CLI 2.18.0, which bundles the core of Cline for VS Code (same hook format; the VS Code extension has no headless mode to test it directly).

## Model calls and MCP through undenia-gateway

The hooks see tool calls, not what Cline sends to the model. Point Cline's provider at the gateway, with the agent's gateway token as API key; the gateway records every model call, signed with its own key, and keeps the provider key off the laptop.

Cline CLI:

```bash
cline auth -p openai -k "$UNDENIA_TOKEN" -b https://gateway.example.com/openai/v1 -m <model>
```

Cline for VS Code: API Provider **OpenAI Compatible**, Base URL `https://gateway.example.com/openai/v1`, API Key = the gateway token.

MCP servers: let the gateway print Cline's entry, then paste it in `cline_mcp_settings.json` (Cline panel → MCP Servers → Configure; Cline CLI: `~/.cline/data/settings/cline_mcp_settings.json`):

```bash
undenia-gateway mcp-config --client cline --server filesystem --gateway https://gateway.example.com \
  --token-file ~/.config/undenia/token -- npx -y @modelcontextprotocol/server-filesystem ~/work
```

Cline does not expand variables in that file: use `--token-file` for stdio servers. `undenia-cline-hooks check --gateway <url>` reports MCP servers and a Cline CLI provider that bypass the gateway.

## What is recorded

`mcp.call`: `server: "cline:local"`, `tool` (Cline's tool name), `mcp_server` / `mcp_tool` for an MCP tool, `call_id` (the model's tool call id; derived, with `call_id_derived: true`, for Cline for VS Code, which gives none), `args_sha256`, `args_form` (`input` or `parameters`), `task_id`, `cline_agent_id`, `parent_agent_id`, `root_session_id`, `iteration`, `workspace_sha256`, `model_provider` / `model` (VS Code), `via: {"name": "cline", "version": ...}`.

`mcp.result`: the same, plus `result_sha256`, `result_form`, `status` (`ok` / `error`), `error` (`tool_error`, `item_failed`, `command_failed`), `error_sha256`, `exit_code` (one command), `failed_items` / `items`, `duration_ms`.

Never sent: arguments, outputs, error texts, paths, the prompt, the `userId` Cline passes (a login name or a machine id), git remotes.

## Failure behaviour

Cline waits for its hooks (up to 30 s in VS Code, 120 s in Cline CLI). The hook always answers `{"cancel":false}` and exits 0: a broken configuration, a bad payload or an unreachable Undenia never break the task. Sending is bounded (`--timeout-ms`, one retry). A lost event is written, without content, to `~/.local/state/undenia/cline-hooks.log` and counted; the count is chained in the next events as `connector_dropped`.

With `--strict`, the `PreToolUse` hook sends the `mcp.call` and waits for Undenia to accept it; if it does not in time, the hook answers `{"cancel": true}` and **Cline stops the task** before the tool runs (a Cline hook cannot skip a single call).

## Trust model, in plain words

The gateway's events (model and MCP calls) are observed and signed by the gateway: Cline cannot change them. The hooks' events are declared by a program running as you: someone who controls your account can turn the hooks off (Cline's hooks setting, or by removing the files) or send false events. Undenia chains, signs and attributes them to the gateway token and marks them as declared, so a reader knows what they are worth.

Not covered: tools that run no hook (`attempt_completion` in Cline for VS Code), Cline's own task history on your disk (prompts in clear), and in Cline for VS Code 4.x the result of tools with structured output, which Cline passes to hooks as the text `[object Object]` (its hash then proves little).

## Windows

The hook files are `PreToolUse.ps1` / `PostToolUse.ps1`. Cline for VS Code runs them with `-ExecutionPolicy Bypass`; Cline CLI does not: if your execution policy blocks local scripts, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.

## Development

```bash
(cd ../../sdks/typescript && pnpm install && pnpm build)
pnpm install && pnpm build && pnpm check
CLINE_BIN=$(npm root -g)/cline/bin/cline pnpm test:integration
CLINE_BIN=... node e2e/run.mjs --bin-dir ../../target/debug --fixtures test/fixtures
```

Design: [`design/0024-cline-connector.md`](../../design/0024-cline-connector.md). Licence: Apache-2.0.
