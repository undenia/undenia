# Undenia connector for LangChain and LangGraph

[![Tested with LangChain 1.0.0 to latest](https://img.shields.io/badge/tested%20with%20LangChain-1.0.0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#langchain-and-langgraph) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-langchain.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-langchain.yml?query=event%3Aschedule)

`langchain-undenia` records every chat model call and every tool call of your [LangChain](https://github.com/langchain-ai/langchain) chains and agents and your [LangGraph](https://github.com/langchain-ai/langgraph) graphs as [Undenia](https://undenia.com) evidence. It is a LangChain callback handler: you add it to the config of a run, or turn it on once for the whole process. Your graphs, models and tools don't change.

Each call becomes two declared events (SPEC §6):

| LangChain run | Undenia events |
| --- | --- |
| chat model or LLM, streaming or not | `llm.request` (when the run starts) + `llm.response` (when it ends) |
| tool (local function, built-in tool, MCP tool through `langchain-mcp-adapters`) | `mcp.call` + `mcp.result` |
| any of them failing | the same pair, the second carrying `error` (the exception class) |

The events go to the local Undenia sensor or to the Undenia gateway. The sensor or the gateway chains and signs them. LangChain never signs anything.

The TypeScript package for LangChain.js and LangGraph.js, `@undenia/langchain`, is in [`js/`](js/).

> Status: alpha, tracked in [#53](https://github.com/undenia/undenia/issues/53). Design: [`design/0004-langchain-connector.md`](../../design/0004-langchain-connector.md).

## Install

```bash
pip install langchain-undenia
```

Python 3.11 or newer, `langchain-core` 1.0 or newer (LangGraph 1.0 or newer if you use it). CI tests langchain-core 1.0.0 with LangGraph 1.0.0, the locked versions on Python 3.11 and 3.13, and the newest releases every week.

## Use it

One line in LangGraph:

```python
from langchain_undenia import undenia_config

graph.invoke(inputs, config=undenia_config("billing-agent"))
```

Or pass the handler yourself, to any runnable (chat model, chain, agent, graph):

```python
from langchain_undenia import UndeniaCallbackHandler

handler = UndeniaCallbackHandler()  # UNDENIA_ENDPOINT, else the local sensor
chain.invoke(inputs, config={"callbacks": [handler]})
```

Or record every LangChain run of the process, without touching the code that runs them:

```python
import langchain_undenia

langchain_undenia.enable()
```

`undenia_config()` and `enable()` use one process-wide handler configured from the environment (`UNDENIA_ENDPOINT`, `UNDENIA_TOKEN` and the variables below). The SDK sends what is left in the queue when the process exits (for 1 s at most); a short script can call `langchain_undenia.default_handler().flush()` at the end to be sure.

## MCP tools

Tools loaded with `langchain-mcp-adapters` don't say which MCP server they come from. Load them through the connector to record the server name:

```python
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_undenia import get_mcp_tools

tools = await get_mcp_tools(MultiServerMCPClient({...}))  # instead of client.get_tools()
```

or mark tools yourself with `with_mcp_server(tools, "filesystem")`. Other tools are recorded with `server` set to `langchain:local`.

## Configuration

| Setting | `UndeniaCallbackHandler(...)` | Environment (`default_handler()`) | Default |
| --- | --- | --- | --- |
| Where events go | first argument: endpoint, or an SDK `Client` | `UNDENIA_ENDPOINT` | local sensor socket or pipe |
| Gateway bearer token | `token` | `UNDENIA_TOKEN` | none |
| How to name the agent | `agent_from` | `UNDENIA_LANGCHAIN_AGENT_FROM` (comma-separated) | `metadata,graph,run_name` |
| Agent id when no source matches | `default_agent_id` | `UNDENIA_LANGCHAIN_DEFAULT_AGENT` | `langchain` |
| Refuse calls that cannot be recorded | `strict` | `UNDENIA_LANGCHAIN_STRICT` | off |
| Clients kept in memory (one per agent) | `max_clients` | none | 256 |
| Called with a short message on each internal error | `on_error` | none | none |

Other keyword arguments go to the SDK `Client`, for example `queue_size`, `timeout` and `transport`. The `UNDENIA_CA_FILE`, `UNDENIA_CLIENT_CERT` and `UNDENIA_CLIENT_KEY` variables work as in the [Python SDK](../../sdks/python/README.md).

The sensor or the gateway attributes every event to the process that sent it (or to its gateway token) and records the agent named by the connector as `declared_agent_id`. Agent sources, the first non-empty one wins:

| Source | Comes from |
| --- | --- |
| `metadata` | `metadata["undenia_agent_id"]` of the run (and `undenia_agent_name`), set by `undenia_config("…")` or `config={"metadata": {...}}`; every child run inherits it |
| `graph` | the name of the innermost LangGraph graph (`builder.compile(name="…")`, `create_agent(name="…")`), unless it is LangGraph's default `LangGraph` |
| `node` | the LangGraph node. Opt-in: in a ReAct graph it alternates between `agent` and `tools` |
| `run_name` | the run name given with `run_name=` or `.with_config(run_name=…)` |

If you pass an SDK `Client` instead of an endpoint, every event is declared under that client's agent.

## What leaves the process

Only hashes. Messages, prompts, generations, tool arguments and tool results become SHA-256 values. The events also carry:

- provider (`ls_provider`) and model, the LangChain run id (`request_id` / `call_id`) and its parent (`parent_id`), the model's tool call id, token counts, a `stream` flag, the duration;
- the LangGraph graph, node and step, and a hash of the thread id (`thread_sha256`), never the thread id itself;
- the provider's response id when it gave one, to match the gateway's own record of the call;
- for failures, the exception class, never its message or traceback.

Nothing else is copied: no tags, no metadata as a whole, no keys, no headers.

What exactly is hashed, so that anyone holding the content can recompute a hash: a message is reduced to `{"type", "content"}` plus `name`, `tool_calls` (`name`, `args`, `id`) and `tool_call_id` when present; a request is the list of its messages (or the prompt string of a text LLM); a response is the generated message (or text). A string is hashed as its UTF-8 bytes, anything else as the RFC 8785 canonical JSON. The TypeScript package hashes the same conversation to the same values.

The connector never breaks or slows a call. Events go into a bounded in-memory queue and a background thread sends them. Errors are counted (`handler.stats`) and never raised into LangChain. If the queue is full, the newest event is dropped and counted; the total is chained in the following events as `connector_dropped`.

## Strict mode

`strict=True` (or `UNDENIA_LANGCHAIN_STRICT=true`) declares each model and tool call before it starts and waits until the sensor or the gateway accepts it. If that fails, the handler raises `UndeniaUnavailableError` and the call is not made: the model is not called, the tool does not run. The start event carries `declared_before_call: true`; the end event is declared after the call as usual. The wait is at most the SDK client's `timeout` (2 s by default), in the thread or event loop that runs the call.

## Trust model, in plain words

Your application is a witness. Its events are *declared*: Undenia chains and signs them on arrival, so nobody can change or remove them afterwards, but someone who controls the application could leave calls out or make some up. If you need evidence that is signed by construction, also send model traffic through [`undenia-gateway`](../../gateway/README.md): it records what really left for the provider with its own key, and this connector adds which graph, node and tool asked for it. The end-to-end test runs exactly that.

## Example

[`examples/quickstart.py`](examples/quickstart.py) runs a small LangGraph agent with a fake model, offline. CI runs it against a Unix socket like the sensor's.

## Development

```bash
uv sync
uv run pytest
uv run mypy
uvx ruff@0.17.6 check . && uvx ruff@0.17.6 format --check .
```

The tests run a real LangChain and LangGraph with fake chat models, real tools and a real MCP server over stdio: no network and no API key. `tests/capture.py` records the callback arguments used as fixtures.

End to end, with a LangGraph agent using `ChatOpenAI` through `undenia-gateway`, a fake provider and the exported chain checked by both verifiers:

```bash
cargo build -p undenia-gateway -p undenia-verify   # from the repository root
uv sync --all-groups
uv run --no-sync python e2e/run.py --bin-dir ../../target/debug          # add --js for LangGraph.js
```

## License

Apache-2.0. See [LICENSE](LICENSE).
