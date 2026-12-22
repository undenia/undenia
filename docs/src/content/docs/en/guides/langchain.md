---
title: LangChain and LangGraph
description: Record every chat model call and tool call of LangChain chains and agents and LangGraph graphs, in Python and TypeScript.
---

The LangChain connector is a LangChain callback handler. Each chat model or LLM call becomes an `llm.request` and an `llm.response` event, and each tool call an `mcp.call` and an `mcp.result` event, whether the call runs in a chain, a prebuilt agent or a LangGraph graph. The events go to the local sensor or to `undenia-gateway`, which chain and sign them. Only hashes of messages, prompts, answers, tool arguments and results leave your application.

## Install

```bash
pip install langchain-undenia            # Python: LangChain and LangGraph
npm install @undenia/langchain           # TypeScript: LangChain.js and LangGraph.js
```

Python 3.11 or newer with `langchain-core` 1.0 or newer; Node.js 20.19 or newer with `@langchain/core` 1.x.

## Record a graph

```python
from langchain_undenia import undenia_config

graph.invoke(inputs, config=undenia_config("billing-agent"))
```

```ts
import { undeniaConfig } from "@undenia/langchain";

await graph.invoke(inputs, undeniaConfig("billing-agent"));
```

The handler reads `UNDENIA_ENDPOINT` (the local sensor by default, or `https://` for the gateway) and `UNDENIA_TOKEN`. You can also pass a handler to any runnable, `config={"callbacks": [UndeniaCallbackHandler()]}`, or, in Python, record every LangChain run of the process with `langchain_undenia.enable()`.

## Which agent is recorded

The gateway or the sensor attributes each event to your process or to its gateway token. The connector also records the agent behind the call as `declared_agent_id`: the `undenia_agent_id` set with `undenia_config()` or in the run's metadata, otherwise the name of the LangGraph graph (`compile(name=...)`), otherwise the run name. Every event also carries the LangGraph graph, node and step, and a hash of the thread id. Set `UNDENIA_LANGCHAIN_AGENT_FROM` to change the order, for example `node,graph`.

## MCP tools

Tools that come from MCP servers through `langchain-mcp-adapters` are recorded with their server name when you load them with `get_mcp_tools(client)` instead of `client.get_tools()`, or mark them with `with_mcp_server(tools, "name")` (`withMcpServer` in TypeScript). Other tools are recorded with `server` set to `langchain:local`.

## Strict mode

With `strict=True` in Python, `strict: true` in TypeScript, or `UNDENIA_LANGCHAIN_STRICT=true`, the connector declares each model and tool call before it starts (SDK `send_now()` / `sendNow()`, see [SDKs](/en/guides/sdks/)). If Undenia does not accept the declaration in time (2 seconds by default; `strictTimeoutMs` in TypeScript), the handler raises `UndeniaUnavailableError` and the call is not made: the handler sets LangChain's `raiseError` for this. In the default mode, a failure of Undenia never blocks or slows a call. Events that could not be sent are counted, and the count is chained in the next events (`connector_dropped`).

## Strongest setup

The connector makes your application a witness. Someone who controls the application could leave calls out. To also record what really left for the provider, signed by construction, point your chat models at `undenia-gateway` (for example `ChatOpenAI(base_url="https://gateway.example.com/openai/v1", api_key=<gateway token>)`). The connector records the provider's response id, so each declared response can be matched with the gateway's own record.

## Limits

- Hashes cover what was said: a message is reduced to its type, content, name and tool calls before hashing, so the same conversation gives the same hash in Python and TypeScript. Short or guessable content can be found again from its hash.
- The connector only knows what LangChain reports to callbacks. A model or tool called directly, outside LangChain, is not recorded.
- Retriever runs (RAG queries and documents) are not recorded.
- The TypeScript package has no process-wide `enable()` yet.
