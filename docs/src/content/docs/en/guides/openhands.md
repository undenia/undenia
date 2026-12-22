---
title: OpenHands
description: Record every action, observation and model call of OpenHands coding agents.
---

The `openhands-undenia` connector records what [OpenHands](https://github.com/OpenHands/OpenHands) agents do. It hooks into the OpenHands software agent SDK from the outside: no fork, no change to your agents. Each action (shell command, file edit, browser step, MCP tool) becomes an `mcp.call` event and its observation an `mcp.result` event. `server` is the MCP server for an MCP tool, and `openhands:runtime` for the other tools. Each model call becomes an `llm.request` and an `llm.response` event, through the [LiteLLM connector](/en/guides/litellm/). The events go to the local sensor or to `undenia-gateway`, which chain and sign them. Only hashes of commands, file contents, outputs, prompts and answers leave the OpenHands process.

## Install

Next to OpenHands, in the same Python environment:

```bash
pip install openhands-undenia
```

Python 3.12 or newer, `openhands-sdk` 1.60 or newer. The package does not install OpenHands itself.

## Software agent SDK

```python
import openhands_undenia

openhands_undenia.instrument()  # before creating conversations

conversation = Conversation(agent=agent, workspace="/path/to/repo")
conversation.send_message("Fix the failing test")
conversation.run()
```

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # or unix:///run/undenia/sdk.sock
export UNDENIA_TOKEN=<gateway token>
```

## Agent server

The agent server loads the connector with its own `--import-modules` option:

```bash
python -m openhands.agent_server --import-modules openhands_undenia.auto --port 8000
```

`UNDENIA_OPENHANDS_AGENT_ID` sets a fixed agent id, `UNDENIA_OPENHANDS_LLM=false` leaves model calls out, `UNDENIA_OPENHANDS_STRICT=true` turns strict mode on.

## Strict mode

With `UNDENIA_OPENHANDS_STRICT=true` (or `instrument(strict=True)`), the connector declares each action before it runs and waits until the sensor or the gateway accepts it, for at most `UNDENIA_OPENHANDS_STRICT_TIMEOUT` seconds (default 2). If that fails, the action does not run. OpenHands blocks it the same way it blocks an action refused by a `PreToolUse` hook: the model gets a refusal message instead of a result, and the connector records an `mcp.result` with `error: "rejected"` and `rejection_source: "hook"`. The declared call carries `declared_before_call: true` and is sent once.

- `finish` and `think` are not gated: they act on nothing outside the conversation.
- An action that a `PreToolUse` hook of yours has already blocked is recorded without waiting.
- When you attach the callback yourself (`auto_attach=False`), call `callback.attach(conversation)` once the conversation exists: strict mode needs it to block an action.
- Model calls are not gated by the connector. To refuse model calls that cannot be recorded, route the model through `undenia-gateway`.

## OpenHands GUI

The GUI (`openhands-ai`, the `docker.openhands.dev/openhands/openhands` image) runs each conversation in a sandbox started from its own agent-server image, with an SDK and a LiteLLM older than the connector supports. Record it with `undenia-gateway` instead:

- Settings → LLM → Advanced: base URL `http://host.docker.internal:8787/openai/v1`, API key = a gateway token, model with the `openai/` prefix;
- Settings → MCP: remote servers at `http://host.docker.internal:8787/mcp/<name>`, declared in the gateway configuration, with the gateway token as bearer.

The gateway records every model call and every MCP tool call of the GUI's conversations, attributed to the token. The [Docker Compose example](https://github.com/undenia/undenia/tree/main/integrations/openhands/examples/compose) sets this up (`configure.sh` stores the settings through the GUI's REST API), and CI runs it with a real GUI and a real sandbox. Shell commands and file edits inside the sandbox do not cross the gateway: run the Undenia sensor on the Docker host to observe them.

## Which agent is recorded

The gateway or the sensor attributes each event to the OpenHands process or to its gateway token. The connector also records the agent behind it as `declared_agent_id`: the conversation id, with the agent class in the agent name. Model calls and actions of one conversation carry the same agent.

## What is recorded

- Actions: the tool name, the action type, the tool call id, the risk the model gave the action, the id of the model response that asked for it, and the hash of the arguments.
- MCP tools: `server` is the server's name in the agent's MCP configuration and `tool` the tool's own name on that server, as `undenia-gateway` records them. When OpenHands shows the tool under another name (`<server>_<tool>` when the agent has several servers), that name is in `agent_tool`. When the server cannot be told, `server` stays `openhands:runtime`.
- Agents run through the Agent Client Protocol (`ACPAgent`: Claude Code, Codex, Gemini CLI...): each tool call becomes one `mcp.call` and one `mcp.result`, with `server` = `openhands:acp` and `tool` = the ACP tool kind (`execute`, `read`, `edit`...), declared once the call has finished (completed or failed). The title the ACP server gives the call is hashed. These calls already run in the ACP server's process, so strict mode cannot block them.
- Observations: the observation type, whether the tool failed, the exit code of shell commands, the duration, and the hash of the output. A tool call that could not run or that a person rejected is recorded with `error` set to `agent_error` or `rejected`.
- Model calls: what the LiteLLM connector records (provider, model, token counts, errors).

The agent's thoughts and reasoning are never read. Outside strict mode, a failure of Undenia never blocks or slows the agent. Events that could not be sent are counted, and the count is chained in the next events (`connector_dropped`).

## Strongest setup

The connector makes the OpenHands process a witness: someone who controls the machine running the agent could leave actions out. To also record what really left for the model provider, signed by construction, point the model's base URL at `undenia-gateway`.

## Limits

- Strict mode covers actions, not model calls (use the gateway) nor ACP tool calls (they run in the ACP server).
- The GUI is recorded through the gateway only: its model and MCP calls, not the actions run inside its sandboxes.
