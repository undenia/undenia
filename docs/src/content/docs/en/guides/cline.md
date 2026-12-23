---
title: Cline
description: Record every tool call of the Cline coding agent with its hooks, and its model and MCP calls through undenia-gateway.
---

[Cline](https://github.com/cline/cline) runs in VS Code and, headless, as Cline CLI. Its model calls and MCP calls can go through `undenia-gateway`, which records them, signed with its own key. Its built-in tools (commands, file reads and edits) run inside Cline: the `@undenia/cline-hooks` package installs Cline hooks that declare each of them as an `mcp.call` and an `mcp.result` event. Only hashes of tool arguments and results leave the machine.

| Cline | Undenia event | Recorded by |
| --- | --- | --- |
| model call | `llm.request` / `llm.response` | `undenia-gateway` (observed) |
| MCP call | `mcp.call` / `mcp.result` | `undenia-gateway` (observed) |
| built-in tool | `mcp.call` / `mcp.result`, `server: cline:local` | the hooks (declared) |

## Install the hooks

Node.js 20.19 or newer.

```bash
npm install --global @undenia/cline-hooks
undenia-cline-hooks install --endpoint https://gateway.example.com --token-file ~/.config/undenia/token
undenia-cline-hooks check --gateway https://gateway.example.com
```

`install` writes a `PostToolUse` hook file in `<Documents>/Cline/Hooks/` (your Documents folder as Cline for VS Code finds it; on a usual desktop `~/Documents/Cline/Hooks/`, which Cline CLI reads too: when they differ, `install` says so and Cline CLI needs `--hooks-dir ~/.cline/hooks`), and its configuration in `~/.config/undenia/cline-hooks.json`. Restart Cline. The token stays in its file (mode 600) or in `UNDENIA_TOKEN`: it is never written in the hook files. Cline for VS Code is usually started without your shell's variables, so prefer `--token-file` there.

Useful options: `--mode pre-and-post` (also declare each call before it runs), `--strict`, `--project DIR` (one workspace: `<DIR>/.clinerules/hooks`), `--hooks-dir DIR` (another folder, for example `~/.cline/hooks`), `--agent-id`. `undenia-cline-hooks uninstall` removes them.

Tested with Cline CLI 3.0.3, 3.0.77 and the latest release every week, and with Cline CLI 2.18.0, which bundles the core of Cline for VS Code and gives its hook format.

## Model calls and MCP servers

Point Cline's provider at the gateway, with the gateway token as API key. The gateway records every model call, and the provider key never reaches the laptop.

```bash
# Cline CLI
cline auth -p openai -k "$UNDENIA_TOKEN" -b https://gateway.example.com/openai/v1 -m <model>
```

In Cline for VS Code, choose the **OpenAI Compatible** provider, with Base URL `https://gateway.example.com/openai/v1` and the gateway token as API key.

For MCP servers, let the gateway print Cline's entry and paste it in `cline_mcp_settings.json` (Cline panel → MCP Servers → Configure; Cline CLI: `~/.cline/data/settings/cline_mcp_settings.json`). See [MCP clients](/en/guides/mcp-clients/).

```bash
undenia-gateway mcp-config --client cline --server filesystem --gateway https://gateway.example.com \
  --token-file ~/.config/undenia/token -- npx -y @modelcontextprotocol/server-filesystem ~/work
```

The hooks skip MCP servers that already go through the gateway, so nothing is recorded twice. `undenia-cline-hooks check --gateway <url>` lists the MCP servers and the Cline CLI provider that bypass the gateway.

## Which agent is recorded

The gateway attributes each event to the gateway token that sent it: give each Cline installation its own token. The hooks claim the agent id of `--agent-id` (default `cline`), kept as `declared_agent_id`, and add Cline's task id, agent id, parent agent (subagents) and the hash of the workspace path.

## Strict mode

With `--strict`, a `PreToolUse` hook sends each `mcp.call` before the tool runs and waits for Undenia to accept it. If Undenia does not accept it in time, Cline stops the task before the tool runs: a Cline hook can stop a task, not skip a single call. In the default mode, a failure of Undenia never breaks or slows Cline: the hook always lets the call go on, sending is bounded (2 s, one retry), and lost events are logged without content and counted in the next events (`connector_dropped`).

## What leaves Cline

The tool name, the MCP server and tool names, the call id, Cline's task and agent ids, the iteration, the exit code of a command, the number of failed items, the duration, and SHA-256 hashes of the arguments, of the result, of an error text and of the workspace path. Never a command, a file name or content, an output, an error text, a prompt, the user id Cline passes to hooks, or a git remote.

## Trust model

What the gateway records (model and MCP calls) is observed and signed by the gateway: Cline cannot change it. What the hooks record is declared by a program running as the Cline user: someone who controls that account can turn the hooks off or send false events. Undenia chains, signs and attributes these events to the gateway token and marks them as declared.

## Limits

- Tools that run no hook are not recorded: `attempt_completion` in Cline for VS Code.
- Cline for VS Code 4.x passes the result of tools with structured output to hooks as the text `[object Object]`: its hash then proves little. Cline CLI 3.x passes the real output.
- Cline keeps its own task history, prompts included, on the machine.
- On Windows, Cline CLI runs `.ps1` hooks without `-ExecutionPolicy Bypass`: allow local scripts with `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.
