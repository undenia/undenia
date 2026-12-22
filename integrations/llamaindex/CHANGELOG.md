# Changelog

All notable changes to `llama-index-instrumentation-undenia` are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `UndeniaRecorder`, a LlamaIndex event handler and span handler that declare `llm.request` / `llm.response` for every chat and completion call (paired by span id, streaming and failures included) and `mcp.call` / `mcp.result` for every tool call (`BaseTool` spans), for agents, workflows, query engines and direct calls (#62).
- Agent identity from the `undenia_agent_id` instrument tag, the LlamaIndex agent running (the current agent of an `AgentWorkflow`, handoffs included) or the workflow class; workflow class, agent name, run id, parent span id and the model's tool call id on every event.
- `enable()` / `disable()` to record every LlamaIndex call of the process in one line, `undenia_agent()` to name the agent of a block, `with_mcp_server()` to name the MCP server of tools, `default_recorder()` and `recorder_from_env()`.
- Calls of an LLM to itself (`achat` → `chat`, `astream_chat` → `stream_chat`) and of a tool adapter to the tool it wraps are declared once.
- `connector_dropped`: the number of events this process could not send, chained in the following events.
- Fixtures recorded from LlamaIndex (`tests/capture.py`), an end-to-end script through `undenia-gateway`, a runnable example and a release workflow for PyPI.
