# 0038 — Letta: setup through undenia-gateway

- Status: Draft
- Authors: The Undenia Authors
- Discussion: #83 (connector roadmap RFC #19)

## Summary

Letta agents keep a memory across conversations. Letta Code, the current product, runs them on the user's machine and lets the user choose the model endpoint and the MCP servers. Pointed at `undenia-gateway`, every model call and MCP tool call is observed, chained and signed by the gateway. The connector is **two commands**, tested with the real Letta Code. No code, no package.

## Motivation

An agent that remembers acts on what it learned months ago. Teams want to prove which model was asked and which tool was called, whatever the agent recalls.

## Design

### Settled questions (#83)

| Question | Answer |
| --- | --- |
| Which Letta? | **Letta Code** (npm `@letta-ai/letta-code`, PyPI `letta`), which the `letta` package on PyPI installs now. The issue described the former server |
| Releases | **0.34.129**; oldest supported **0.32.0**. With 0.31.0, calls to MCP tools fail; 0.30.0 does not connect to the gateway. New releases come out almost every day, so the weekly run on the latest one matters |
| Model calls | `letta connect openai-compatible --base-url <gateway>/openai/v1`, with a gateway token as the key |
| MCP calls | `/mcp add --transport http <name> <gateway>/mcp/<name> --auth-env UNDENIA_GATEWAY_TOKEN`. The agent calls the tools with `letta mcp call`, from its shell |
| Where do agents run? | `letta backend local`. With the `cloud` backend, Letta's servers call the models: the gateway sees nothing |
| Where is the token? | For the models, in clear in `~/.letta/lc-local-backend/providers/auth.json` (mode 600). For MCP, in the environment only |
| Can the gateway be avoided? | Yes: another provider or server is one command away. The network must block the providers |

### What is recorded

| Letta does | Undenia events |
| --- | --- |
| a model call | `llm.request` + `llm.response`, observed, with token counts |
| the list of models, read at start | the same, with `endpoint: /v1/models` and no model |
| a call the provider refuses | the same, with its HTTP status |
| an MCP tool call | `mcp.call` + `mcp.result`, observed |
| a built-in tool (shell, files, memory) | none: it runs on the user's machine. The Undenia sensor records processes and files |

### Trust model

Observed evidence: the gateway signs what went through it. The user controls Letta's configuration, so the setup proves the calls that were made through the gateway, not that there were no others.

### Failure behaviour

If the gateway is down or refuses the token, the run fails and the call does not happen.

## Security considerations

- The gateway keeps hashes only. A property test runs Letta Code on generated prompts, arguments and answers and looks for them in the export.
- The memory and the conversations of the agents stay in clear in `~/.letta`.
- `LETTA_CODE_TELEM=0` turns Letta's usage statistics off.

## Alternatives

- **Letta's mods and hooks**: they would declare built-in tools, but their interface changes with the releases.

## Open questions

- None.
