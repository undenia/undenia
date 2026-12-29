# 0044 — AutoGPT: setup through undenia-gateway

- Status: Draft
- Authors: The Undenia Authors
- Discussion: #86 (connector roadmap RFC #19)

## Summary

AutoGPT is a platform that runs agents made of blocks, with a chat. Its AI blocks, its chat and its MCP Tool block can all go through `undenia-gateway`, which observes, chains and signs every call. The connector is a **configuration**, tested with AutoGPT's official all-in-one image. No code, no package.

## Motivation

Teams host AutoGPT to automate work, and need evidence of what their agents did.

## Design

### Settled questions (#86)

| Question | Answer |
| --- | --- |
| Releases | 0.12.27; oldest supported 0.12.2. Before it, the MCP block refuses every private address, even a trusted one |
| AI blocks | `OPENAI_BASE_URL` and `ANTHROPIC_BASE_URL` in the environment. The API key saved in AutoGPT holds the gateway token |
| Other providers | Not covered: AutoGPT calls OpenRouter and others at fixed addresses |
| Chat | Its mode for self-hosted models (`CHAT_USE_LOCAL`), with the gateway as the server. The models of its memory must be named too, or AutoGPT asks for models of Ollama |
| MCP tools | MCP Tool block, with the gateway token. AutoGPT sends it over HTTPS only |
| A custom block that declares tool calls | Not proposed. Blocks are part of AutoGPT's own code, so users would have to build their own image |
| License | AutoGPT's platform has a source-available license. None of its code is copied, and tests use the official image |

### What is recorded

| AutoGPT does | Undenia events |
| --- | --- |
| a model call by a block, the chat, its memory or a run summary | `llm.request` + `llm.response`, observed |
| an MCP tool call | `mcp.call` + `mcp.result`, observed |
| any other block | none |

### Trust model

Observed evidence. One gateway token per AutoGPT installation gives the agent; the gateway does not know which agent of AutoGPT made a call.

### Failure behaviour

If the gateway is down or refuses the token, the block gives no answer.

## Security considerations

- The gateway keeps hashes only. A property test runs agents on generated texts, which come back in the arguments, results and answers, and looks for them in the export.
- After each run, AutoGPT sends the inputs and outputs of the run to the chat's model to sum them up. With this setup those calls go through the gateway too.
- `TRUST_ENDPOINTS_FOR_REQUESTS` lets blocks reach the gateway's private address, and only that one.

## Alternatives

- **The chat through the Claude Agent SDK**: not tried. The self-hosted mode covers the chat with one provider.
- **One token per agent**: possible today, with one API key per agent.

## Open questions

- None.
