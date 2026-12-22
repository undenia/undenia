---
title: LlamaIndex
description: Record every LLM call and tool call of LlamaIndex agents, workflows and query engines.
---

The `llama-index-instrumentation-undenia` connector records what [LlamaIndex](https://github.com/run-llama/llama_index) agents and applications do. It plugs into LlamaIndex's own instrumentation module: no change to your agents, workflows or query engines. Each LLM call (chat or completion, streamed or not) becomes an `llm.request` and an `llm.response` event. Each tool call (function tools, query engine tools, MCP tools, agent handoffs) becomes an `mcp.call` and an `mcp.result` event, with `server` set to `llamaindex:local`. The events go to the local sensor or to `undenia-gateway`, which chain and sign them. Only hashes of messages, prompts, answers, tool arguments and results leave your process.

## Install

Next to LlamaIndex, in the same Python environment:

```bash
pip install llama-index-instrumentation-undenia
```

Python 3.11 or newer, `llama-index-core` 0.13 or newer (below 0.15). The package does not install LlamaIndex itself, so it never changes your LlamaIndex version.

## Enable it

One line, before your agents run:

```python
import undenia_llamaindex

undenia_llamaindex.enable()

agent = FunctionAgent(name="contract_review", tools=[...], llm=OpenAI(model="gpt-4.1"))
await agent.run(user_msg="Can we terminate the contract early?")
```

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # or unix:///run/undenia/sdk.sock
export UNDENIA_TOKEN=<gateway token>
```

`enable()` attaches the connector to LlamaIndex's root dispatcher, so it sees every agent (`FunctionAgent`, `ReActAgent`, `AgentWorkflow`), your own workflows, query and chat engines, and direct `llm.chat()` or `tool.call()`. `disable()` detaches it. To configure it in code, create an `UndeniaRecorder(endpoint, token=...)` and call `recorder.attach()`.

## Which agent is recorded

The gateway or the sensor attributes each event to your process or to its gateway token. The connector also records the agent behind it as `declared_agent_id`, from the first source that has a value:

1. the name you give a block of calls with `undenia_agent("contract-review")`;
2. the LlamaIndex agent running the call: `FunctionAgent(name=...)`, or the current agent of an `AgentWorkflow`, which changes at each handoff;
3. the class name of your workflow.

Otherwise the agent is `llamaindex` (`UNDENIA_LLAMAINDEX_DEFAULT_AGENT` changes it). Each event also carries the workflow class, the agent name and the workflow run id.

## What is recorded

- LLM calls: the provider (`openai`, `anthropic`...), the model, token counts, the provider's response id, whether the call was streamed, the duration, and the hashes of the messages and of the answer. A failed call is recorded with the exception class, never its message.
- Tool calls: the tool name, the server, the model's tool call id, the duration, and the hashes of the arguments and of the result. A tool that failed is recorded with `error` or `tool_status: "error"`.

For tools loaded from an MCP server, `with_mcp_server(tools, "contracts")` records the server name instead of `llamaindex:local`.

A failure of Undenia never blocks or slows LlamaIndex. Events that could not be sent are counted, and the count is chained in the next events (`connector_dropped`).

## Limits

- There is no strict mode: LlamaIndex ignores the errors of its handlers, so the connector cannot stop a call that Undenia did not record.
- Retrievals, embeddings and reranking are not recorded yet (there is no event kind for them); the LLM calls they lead to are.
- Hashes of short or guessable content can be guessed by trying candidates. Keep this in mind before sharing an export.

## Strongest setup

The connector makes your application a witness: someone who controls it could leave calls out. To also record what really left for the model provider, signed by construction, point your LLM's `api_base` at `undenia-gateway`. The declared `response_id` matches the gateway's `upstream_response_id`.
