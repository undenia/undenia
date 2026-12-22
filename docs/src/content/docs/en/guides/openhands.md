---
title: OpenHands
description: Record every action, observation and model call of OpenHands coding agents.
---

The `openhands-undenia` connector records what [OpenHands](https://github.com/OpenHands/OpenHands) agents do. It hooks into the OpenHands software agent SDK from the outside: no fork, no change to your agents. Each action (shell command, file edit, browser step, MCP tool) becomes an `mcp.call` event and its observation an `mcp.result` event, with `server` set to `openhands:runtime`. Each model call becomes an `llm.request` and an `llm.response` event, through the [LiteLLM connector](/en/guides/litellm/). The events go to the local sensor or to `undenia-gateway`, which chain and sign them. Only hashes of commands, file contents, outputs, prompts and answers leave the OpenHands process.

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

`UNDENIA_OPENHANDS_AGENT_ID` sets a fixed agent id, `UNDENIA_OPENHANDS_LLM=false` leaves model calls out.

## Which agent is recorded

The gateway or the sensor attributes each event to the OpenHands process or to its gateway token. The connector also records the agent behind it as `declared_agent_id`: the conversation id, with the agent class in the agent name. Model calls and actions of one conversation carry the same agent.

## What is recorded

- Actions: the tool name, the action type, the tool call id, the risk the model gave the action, the id of the model response that asked for it, and the hash of the arguments.
- Observations: the observation type, whether the tool failed, the exit code of shell commands, the duration, and the hash of the output. A tool call that could not run or that a person rejected is recorded with `error` set to `agent_error` or `rejected`.
- Model calls: what the LiteLLM connector records (provider, model, token counts, errors).

The agent's thoughts and reasoning are never read. A failure of Undenia never blocks or slows the agent. Events that could not be sent are counted, and the count is chained in the next events (`connector_dropped`).

## Strongest setup

The connector makes the OpenHands process a witness: someone who controls the machine running the agent could leave actions out. To also record what really left for the model provider, signed by construction, point the model's base URL at `undenia-gateway`.

## Limits

- No strict mode yet: an action runs even when Undenia cannot record it.
- For MCP tools, the server name is not known: `tool` is the tool name and `tool_kind` is `mcp`.
- The OpenHands GUI application pins an older LiteLLM than the connector supports. Record its model calls with `undenia-gateway`, and its actions with an instrumented agent server.
