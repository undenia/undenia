# 0041 — Open WebUI: a filter function

- Status: Draft
- Authors: The Undenia Authors
- Discussion: #88 (connector roadmap RFC #19)

## Summary

Open WebUI is a self-hosted chat interface whose models can use tools. Administrators can add *filter functions*: a Python file, run on each message and each answer. The connector is one such file. It declares each exchange (`llm.request`, `llm.response`) and each tool call (`mcp.call`, `mcp.result`) with the Python SDK, by hash.

## Motivation

Once its tools act on systems, a chat needs the same evidence as any agent. A filter also covers what never crosses a gateway: tools written in Open WebUI itself.

## Design

### Settled questions (#88)

| Question | Answer |
| --- | --- |
| Releases | 0.14.3; oldest supported 0.11.4 |
| Where are the tool calls? | In the finished answer that `outlet` receives (`output`), with arguments, result, status and duration |
| Personal data | No user is recorded by default. The `record_user` setting adds the SHA-256 of the user's identifier |
| Agent identity | The gateway token names the installation. `agent_id` can be changed. The model of the workspace is `workspace_model` |
| License | Open WebUI's license restricts rebranding. None of its code is copied; tests install it from PyPI |

### Mapping

| Open WebUI | Undenia events |
| --- | --- |
| `inlet` | `llm.request`: base model, hash of the messages, chat |
| `request` (before each call to the provider) | counted, in `model_calls` of the answer |
| `outlet`, tool calls of the answer | `mcp.call` + `mcp.result`; `server` is `open-webui:local`, or `server:mcp:<id>` for an MCP server |
| `outlet`, answer | `llm.response`: hash, tokens, duration |

One exchange is one request and one answer, even when the model is called several times to use tools. Tokens are Open WebUI's total. Tool calls are declared when the answer ends, with their duration.

A failed exchange has a request and no answer: Open WebUI does not call `outlet`.

### Trust model

Declared evidence. The filter runs inside Open WebUI, and an administrator can turn it off. To have model calls observed, point Open WebUI's connection at `undenia-gateway`.

### Failure behaviour

A background thread sends the events. The filter never changes a message and never raises; it writes the type of its own errors to the log. Lost events are counted in the next one (`connector_dropped`).

## Security considerations

- Only hashes, model and tool names, and identifiers leave the process. Property test on generated prompts, arguments, results and answers.
- The token can be a setting, stored in Open WebUI's database, or the `UNDENIA_TOKEN` variable, which is not.

## Alternatives

- **Only the gateway's proxy**: observes model calls, but not Open WebUI's own tools.
- **Pipelines**: a second service to run.

## Open questions

- None.
