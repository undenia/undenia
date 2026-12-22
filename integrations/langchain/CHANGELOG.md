# Changelog

All notable changes to `langchain-undenia` are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses [Semantic Versioning](https://semver.org/). The TypeScript package has its own changelog in [`js/CHANGELOG.md`](js/CHANGELOG.md).

## [Unreleased]

### Added

- `UndeniaCallbackHandler`, a LangChain callback handler that declares `llm.request` / `llm.response` for every chat model and LLM run and `mcp.call` / `mcp.result` for every tool run, paired by run id, streaming included (#53).
- Agent identity from `metadata["undenia_agent_id"]`, the LangGraph graph name, the node (opt-in) or the run name; LangGraph graph, node, step and a hash of the thread id on every event.
- `undenia_config()`, a `RunnableConfig` with the handler for one-line use in LangGraph; `enable()` / `disable()` to record every run of the process; `default_handler()` and `handler_from_env()`.
- `with_mcp_server()` and `get_mcp_tools()` to record the MCP server of tools loaded with `langchain-mcp-adapters`; other tools use `server` = `langchain:local`.
- Strict mode (`strict=True`): each call is declared before it starts, and `UndeniaUnavailableError` stops it when Undenia does not accept the declaration.
- `connector_dropped`: the number of events this process could not send, chained in the following events.
- Fixtures recorded from LangChain (`tests/capture.py`), parity vectors shared with the TypeScript package, an end-to-end script through `undenia-gateway`, a runnable example and a release workflow for PyPI.
