# 0043 — Flowise: setup through undenia-gateway

- Status: Draft
- Authors: The Undenia Authors
- Discussion: #87 (connector roadmap RFC #19)

## Summary

Flowise is a visual builder of agents. Its model nodes have a base path and its Custom MCP node has an address and headers, so both can go through `undenia-gateway`, which observes, chains and signs every call. The connector is a **configuration**, tested with Flowise's official image. No code, no package.

## Motivation

Teams run Flowise themselves, often for customers, and need evidence of what their flows did.

## Design

### Settled questions (#87)

| Question | Answer |
| --- | --- |
| Releases | 3.1.4; oldest supported 3.1.0. Older releases were not tried |
| OpenAI models | **Base Path** of the node, or `OPENAI_BASE_URL` for every node without one. The credential holds the gateway token |
| Anthropic models | `ANTHROPIC_BASE_URL`: the node has no base path |
| MCP tools | Custom MCP node, with the token in a runtime variable |
| Private addresses | Flowise refuses MCP servers on private addresses by default (`HTTP_SECURITY_CHECK`). The guide says how to allow the gateway |
| Analytics provider in Flowise | Not proposed. It would only declare what the gateway observes. It is worth asking for if users want the calls of Flowise's own tools |
| License | Flowise has commercial parts. None of its code is copied, and tests use the official image |

### What is recorded

| Flowise does | Undenia events |
| --- | --- |
| a model call | `llm.request` + `llm.response`, observed |
| an MCP tool call | `mcp.call` + `mcp.result`, observed |
| one of its own tools or nodes | none |

### Trust model

Observed evidence. One gateway token per Flowise installation gives the agent; the gateway does not know which flow made a call.

### Failure behaviour

If the gateway is down or refuses the token, the flow gives no answer.

## Security considerations

- The gateway keeps hashes only. A property test asks generated questions, which come back in the arguments, results and answers, and looks for them in the export.
- Allowing private addresses in Flowise removes its protection against requests to the internal network. The guide keeps the other private ranges refused.

## Alternatives

- **An analytics provider in Flowise**: see above.
- **One token per flow**: possible today, with one credential per flow.

## Open questions

- None.
