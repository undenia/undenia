# Undenia connector for OpenHands

[![Tested with OpenHands software agent SDK 1.60.0 to latest](https://img.shields.io/badge/tested%20with%20OpenHands%20software%20agent%20SDK-1.60.0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#openhands) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-openhands.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-openhands.yml?query=event%3Aschedule)

`openhands-undenia` records what [OpenHands](https://github.com/OpenHands/OpenHands) agents do as [Undenia](https://undenia.com) evidence: every action (shell commands, file edits, browsing, MCP tools), every observation and every model call. It hooks into the OpenHands software agent SDK (`openhands-sdk`) from the outside. You don't fork OpenHands or change your agents.

| OpenHands activity | Undenia events |
| --- | --- |
| model call (through LiteLLM), streamed or not | `llm.request` + `llm.response`, recorded by [`undenia-litellm`](../litellm/README.md) |
| action (`ActionEvent`: terminal, file editor, browser, MCP tool, finish...) | `mcp.call`, `server` = `openhands:runtime`, `tool` = the tool name |
| observation (`ObservationEvent`) | `mcp.result`, with `error: "tool_error"` when the tool failed, and the exit code of shell commands |
| tool call that could not run (`AgentErrorEvent`) | `mcp.result` with `error: "agent_error"` |
| action rejected by a person or a hook (`UserRejectObservation`) | `mcp.result` with `error: "rejected"` |

The events go to the local Undenia sensor or to the Undenia gateway, which chain and sign them. OpenHands never signs anything.

> Status: alpha, tracked in [#60](https://github.com/undenia/undenia/issues/60). Design: [`design/0011-openhands-connector.md`](../../design/0011-openhands-connector.md).

## Install

Next to OpenHands, in the same Python environment:

```bash
pip install openhands-undenia
```

Python 3.12 or newer, `openhands-sdk` 1.60 or newer (below 2). The package does not install OpenHands itself. CI tests OpenHands 1.60.0, 1.73.1 on Python 3.12 and 3.13, and the newest release every week.

## Use it with the software agent SDK

```python
import openhands_undenia

openhands_undenia.instrument()  # before creating conversations

# ... then use OpenHands as usual:
conversation = Conversation(agent=agent, workspace="/path/to/repo")
conversation.send_message("Fix the failing test")
conversation.run()
```

`instrument()` registers the LiteLLM logger (model calls) and adds the recorder's callback to every `LocalConversation` created afterwards (actions and observations). Events go to `UNDENIA_ENDPOINT` (the local sensor socket by default) with `UNDENIA_TOKEN` when you use the gateway.

Without the automatic callback, attach it yourself:

```python
recorder = openhands_undenia.instrument(auto_attach=False)
conversation_id = uuid.uuid4()
conversation = Conversation(
    agent=agent,
    workspace=".",
    conversation_id=conversation_id,
    callbacks=[recorder.for_conversation(conversation_id, agent)],
)
```

## Use it with the agent server

The OpenHands agent server runs conversations in its own process. Its `--import-modules` option loads the connector at startup, configured from the environment:

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com UNDENIA_TOKEN=<gateway token>
python -m openhands.agent_server --import-modules openhands_undenia.auto --port 8000
```

`python -m openhands_undenia.agent_server [options]` does the same: it calls `instrument_from_env()`, then runs `python -m openhands.agent_server`. The OpenHands GUI application (`openhands-ai`) pins an older LiteLLM than `undenia-litellm` supports: there, record model calls with `undenia-gateway` (point the model's base URL at it) and actions with the agent server above.

## Configuration

| Setting | `instrument(...)` | Environment (`instrument_from_env`) | Default |
| --- | --- | --- | --- |
| Where events go | `endpoint` | `UNDENIA_ENDPOINT` | local sensor socket or pipe |
| Gateway bearer token | `token` | `UNDENIA_TOKEN` | none |
| Claimed agent id | `agent_id` | `UNDENIA_OPENHANDS_AGENT_ID` | the conversation id |
| Record model calls | `record_llm` | `UNDENIA_OPENHANDS_LLM` | on |
| Attach to every conversation | `auto_attach` | `UNDENIA_OPENHANDS_AUTO_ATTACH` | on |
| Clients kept in memory (one per agent) | `max_clients` | none | 256 |
| Called with a short message on each internal error | `on_error` | none | none |

Other keyword arguments go to the SDK `Client` (`queue_size`, `timeout`, `transport`...). `UNDENIA_CA_FILE`, `UNDENIA_CLIENT_CERT` and `UNDENIA_CLIENT_KEY` work as in the [Python SDK](../../sdks/python/README.md). `recorder.stats`, `recorder.llm_logger.stats`, `recorder.flush()` and `uninstrument()` are there for monitoring and shutdown.

## Which agent is recorded

The sensor or the gateway attributes every event to the OpenHands process (or to its gateway token). The connector names the agent behind it as `declared_agent_id`: the conversation id, with the agent class in the agent name (`OpenHands Agent`), or the fixed `agent_id` you set. Model calls and tool calls of one conversation carry the same agent: OpenHands passes the conversation id with every model call (its LLM call context, and the `x-litellm-session-id` header), and the connector reads it there. Sub-agents get their own conversation id.

## What leaves the OpenHands process

Only hashes and labels. Action arguments (commands, file contents, URLs, MCP arguments), observations (command output, file contents, pages), error texts, rejection reasons, prompts and model answers become SHA-256 values of their canonical JSON form. The events also carry:

- the tool name, the action and observation types, the tool call id, the event ids, the conversation id and the agent class;
- the security risk the model gave the action (`LOW`, `MEDIUM`, `HIGH`), the id of the model response that asked for it, start and end times and duration;
- for shell commands, the exit code and whether the command timed out;
- for model calls, what `undenia-litellm` records (provider, model, token counts, API host, error class and code).

The agent's thoughts, reasoning, summaries and the LLM replay are never even read.

The connector never breaks or slows OpenHands. Events go into a bounded in-memory queue, and a background thread sends them. Errors are counted (`recorder.stats`) and never raised into OpenHands. If the queue is full, the newest event is dropped and counted; the total is chained in the following events as `connector_dropped`.

## Trust model, in plain words

The OpenHands process is a witness. Its events are *declared*. Undenia chains and signs them on arrival, so nobody can change or remove them afterwards. Someone who controls the machine running the agent could still leave actions out or make some up. For model calls that are signed by construction, route the model through [`undenia-gateway`](../../gateway/README.md): it records what really left for the provider, and this connector records which conversation asked and what the agent did with the answer.

## Limits

- No strict mode: an action runs even when Undenia cannot record it. A blocking mode would use OpenHands' `PreToolUse` hooks; it is left for later.
- The MCP server of an MCP tool is not known to the conversation events: `tool` is the tool name and `tool_kind` is `mcp`.
- `RemoteConversation` (a client talking to an agent server) is not instrumented on the client side: instrument the agent server.
- Agents run through the Agent Client Protocol (`ACPToolCallEvent`) are not mapped yet.

## Development

```bash
uv sync
uv pip install "openhands-sdk==1.73.1" "openhands-tools==1.73.1"   # not in uv.lock, see the design
uv run --no-sync pytest
uv run --no-sync mypy
uvx ruff check . && uvx ruff format --check .
```

The tests run real OpenHands conversations, with real tools and a real stdio MCP server, against a local fake model provider: no network, no API key. The terminal tests need `tmux`. `tests/fixtures/events.json` holds real OpenHands events, content replaced; regenerate it with `uv run --no-sync python -m tests.fixtures.capture`.

End to end, with model calls routed through `undenia-gateway` and the exported chain checked by both verifiers:

```bash
cargo build -p undenia-gateway -p undenia-verify   # from the repository root
uv run --no-sync python e2e/run.py --bin-dir ../../target/debug
```

## License

Apache-2.0. See [LICENSE](LICENSE).
