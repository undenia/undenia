# Undenia connector for LlamaIndex

[![Tested with LlamaIndex 0.13.0 to latest](https://img.shields.io/badge/tested%20with%20LlamaIndex-0.13.0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#llamaindex) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-llamaindex.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-llamaindex.yml?query=event%3Aschedule)

`llama-index-instrumentation-undenia` records what [LlamaIndex](https://github.com/run-llama/llama_index) agents and applications do as [Undenia](https://undenia.com) evidence: every LLM call and every tool call, with only hashes of what was said. It plugs into LlamaIndex's own instrumentation module (an event handler and a span handler on the root dispatcher). You don't change your agents, workflows or query engines.

| LlamaIndex activity | Undenia events |
| --- | --- |
| chat call (`LLMChatStartEvent` / `LLMChatEndEvent`), streamed or not | `llm.request` + `llm.response`, paired by span id |
| completion call (`LLMCompletionStartEvent` / `LLMCompletionEndEvent`) | `llm.request` + `llm.response`, `call_type: "completion"` |
| failed LLM call (dropped span, or `ExceptionEvent` while streaming) | `llm.response` with `error` = the exception class |
| tool call (`BaseTool.call` / `acall` span: `FunctionTool`, `QueryEngineTool`, MCP tools, handoffs...) | `mcp.call` + `mcp.result`, `server` = `llamaindex:local` (or the MCP server you name) |
| tool that raised, or returned `ToolOutput(is_error=True)` | `mcp.result` with `error`, or `tool_status: "error"` |

It works with `FunctionAgent`, `ReActAgent`, multi-agent `AgentWorkflow`, your own `Workflow` classes, query and chat engines, and direct `llm.chat()` / `tool.call()`: they all go through the same dispatcher. The events go to the local Undenia sensor or to the Undenia gateway, which chain and sign them. LlamaIndex never signs anything.

> Status: alpha, tracked in [#62](https://github.com/undenia/undenia/issues/62). Design: [`design/0014-llamaindex-connector.md`](../../design/0014-llamaindex-connector.md).

## Install

Next to LlamaIndex, in the same Python environment:

```bash
pip install llama-index-instrumentation-undenia
```

Python 3.11 or newer, `llama-index-core` 0.13 or newer (below 0.15). The package does not install LlamaIndex itself, so it never changes your LlamaIndex version. CI tests `llama-index-core` 0.13.0 and 0.14.26 on Python 3.11 and 3.13, and the newest release every week.

## Use it

One line, before your agents run:

```python
import undenia_llamaindex

undenia_llamaindex.enable()

# ... then use LlamaIndex as usual:
agent = FunctionAgent(name="contract_review", tools=[...], llm=OpenAI(model="gpt-4.1"))
await agent.run(user_msg="Can we terminate the contract early?")
```

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # or unix:///run/undenia/sdk.sock (the default)
export UNDENIA_TOKEN=<gateway token>
```

`enable()` attaches a recorder built from the environment to LlamaIndex's root dispatcher, which every LlamaIndex module propagates to. `disable()` detaches it. To configure the recorder in code:

```python
from undenia_llamaindex import UndeniaRecorder

recorder = UndeniaRecorder("https://gateway.example.com", token=token, default_agent_id="docs-bot")
recorder.attach()  # or undenia_llamaindex.enable(recorder)
...
recorder.flush()  # before a short script exits
```

Name the agent of a block of calls, whatever runs inside it:

```python
from undenia_llamaindex import undenia_agent

with undenia_agent("contract-review", "Contract review"):
    await workflow.run(user_msg=question)
```

Name the MCP server of tools loaded from it (otherwise they are recorded with `server` = `llamaindex:local`):

```python
from llama_index.tools.mcp import BasicMCPClient, McpToolSpec
from undenia_llamaindex import with_mcp_server

tools = with_mcp_server(await McpToolSpec(BasicMCPClient(url)).to_tool_list_async(), "contracts")
```

A runnable example, offline (no API key): [`examples/quickstart.py`](examples/quickstart.py).

## Configuration

| Setting | `UndeniaRecorder(...)` | Environment (`enable()`, `recorder_from_env()`) | Default |
| --- | --- | --- | --- |
| Where events go | first argument (endpoint, or an SDK `Client`) | `UNDENIA_ENDPOINT` | local sensor socket or pipe |
| Gateway bearer token | `token` | `UNDENIA_TOKEN` | none |
| Where the agent id comes from, in order | `agent_from` | `UNDENIA_LLAMAINDEX_AGENT_FROM` (comma-separated) | `tags,agent,workflow` |
| Agent id when no source has one | `default_agent_id` | `UNDENIA_LLAMAINDEX_DEFAULT_AGENT` | `llamaindex` |
| Clients kept in memory (one per agent) | `max_clients` | none | 256 |
| Called with a short message on each internal error | `on_error` | none | none |

Other keyword arguments go to the SDK `Client` (`queue_size`, `flush_interval`, `timeout`...). `UNDENIA_CA_FILE`, `UNDENIA_CLIENT_CERT` and `UNDENIA_CLIENT_KEY` work as in the [Python SDK](../../sdks/python/README.md). `recorder.stats` counts calls, errors, unmatched ends and events sent or dropped.

## Which agent is recorded

The sensor or the gateway attributes every event to the process (or to its gateway token). The connector names the agent behind it as `declared_agent_id`, from the first of these sources that has a value:

| Source | Value |
| --- | --- |
| `tags` | the instrument tag `undenia_agent_id`, set by `undenia_agent(...)` (or `instrument_tags({"undenia_agent_id": ...})`) |
| `agent` | the name of the LlamaIndex agent running: `FunctionAgent(name=...)`, or the current agent of an `AgentWorkflow`, which changes at each handoff (not the default name `Agent`) |
| `workflow` | the class name of your workflow (`DueDiligenceWorkflow`), except the generic `Workflow` and `AgentWorkflow` |

Then `default_agent_id`. Each event also carries the workflow class (`llamaindex_workflow`), the agent name (`llamaindex_agent`) and the workflow run id (`llamaindex_run_id`) when there is one, and the parent span id (`parent_id`).

## What leaves the process

Only hashes and labels. Messages, prompts, answers, tool arguments and tool results become SHA-256 values: a string as its UTF-8 bytes, anything else as its canonical JSON (RFC 8785). A chat message is hashed by what was said (`role`, text, other blocks, tool calls), not by LlamaIndex's bookkeeping, so a streamed answer hashes like the same answer returned at once. The events also carry:

- for LLM calls: the provider (the LlamaIndex integration package, `openai`, `anthropic`...), the model, the span id as `request_id`, token counts, the provider's response id, `stream: true` for streamed calls, the duration, and the exception class of a failure (never its message);
- for tool calls: the tool name, the server, the span id as `call_id`, the model's tool call id, the duration and the exception class of a failure.

Never copied: the `model_dict` (it can hold the API base and headers), the LLM's `additional_kwargs`, instrument tags other than the agent id and the run id, exception messages.

The connector never breaks or slows LlamaIndex. Events go into a bounded in-memory queue, and a background thread sends them. Errors are counted (`recorder.stats`) and never raised into LlamaIndex. If the queue is full, the newest event is dropped and counted; the total is chained in the following events as `connector_dropped`.

## Trust model, in plain words

Your application is a witness. Its events are *declared*. Undenia chains and signs them on arrival, so nobody can change or remove them afterwards. Someone who controls the application could still leave calls out or make some up. For model calls that are signed by construction, point your LLM's base URL at [`undenia-gateway`](../../gateway/README.md): it records what really left for the provider, and this connector records which agent and workflow asked and which tools ran. The declared `response_id` matches the gateway's `upstream_response_id`.

## Limits

- No strict mode: LlamaIndex's dispatcher swallows every exception a handler raises, so the connector cannot stop a call that Undenia did not record. Use `undenia-gateway` in front of your models to make recording a condition of the call.
- Retrievals, embeddings, reranking and query-engine synthesis are not recorded: SPEC §6 has no event kind for them yet. Their LLM calls are.
- A tool that is not a LlamaIndex `BaseTool` (a plain function your own code calls) is not seen.
- An LLM class whose methods call each other (`achat` → `chat`, `astream_chat` → `stream_chat`, as `CustomLLM` does) is recorded once, as the outer call. Two concurrent calls on the same LLM object with the very same message objects would be recorded once too.
- `AgentToolCallEvent` is defined by LlamaIndex but not emitted in the supported versions (it belonged to the agents removed in 0.13); tool calls are read from tool spans instead.

## Development

```bash
uv sync
uv pip install "llama-index-core==0.14.26" "llama-index-llms-openai==0.9.1"   # not in uv.lock, see the design
uv run --no-sync pytest
uv run --no-sync mypy
uvx ruff check . && uvx ruff format --check .
```

The tests run real LlamaIndex agents and workflows with a scripted LLM: no network, no API key. `tests/fixtures/*.json` hold real LlamaIndex instrumentation payloads (LlamaIndex's OpenAI LLM against a local fake provider, content made of markers); regenerate them with `uv run --no-sync python -m tests.capture`.

End to end, with model calls routed through `undenia-gateway` and the exported chain checked by both verifiers:

```bash
cargo build -p undenia-gateway -p undenia-verify   # from the repository root
uv run --no-sync python e2e/run.py --bin-dir ../../target/debug
```

## License

Apache-2.0. See [LICENSE](LICENSE).
