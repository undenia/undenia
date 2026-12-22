# Changelog

All notable changes to `crewai-undenia` are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `UndeniaListener`, a CrewAI event listener that declares `llm.request` / `llm.response` for every model call and `mcp.call` / `mcp.result` for every tool use (local tools as `crewai:local`, MCP tools with their server) of every agent, on behalf of `<crew name>/<agent role>` (#54).
- `import crewai_undenia.listener`: one listener configured from `UNDENIA_ENDPOINT`, `UNDENIA_TOKEN`, `UNDENIA_CREWAI_DEFAULT_AGENT` and `UNDENIA_CREWAI_LLM_EVENTS`.
- Start and end events paired by CrewAI's call ids and declared together, duplicate failure events dropped, unfinished calls declared at exit.
- No double recording with `undenia-litellm`: model calls that CrewAI routes through LiteLLM are left to it when its logger is active (`llm_events="auto"`).
- `connector_dropped`: the number of events this process could not send, chained in the following events.
- `llm_events`, `tool_events` and `resolve_agent`, the mapping without CrewAI.
- Strict mode (#109): `UndeniaListener(strict=True, strict_timeout=2.0)` or `UNDENIA_CREWAI_STRICT` / `UNDENIA_CREWAI_STRICT_TIMEOUT`. CrewAI `before_llm_call` / `before_tool_call` hooks declare each call before it runs and block it when Undenia does not accept the declaration in time; the listener then declares only the response half, so no call is recorded twice.
- Supports CrewAI 1.10 to 1.x; end-to-end check through `undenia-gateway`; release workflow for PyPI.
