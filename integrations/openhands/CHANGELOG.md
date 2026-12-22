# Changelog

All notable changes to `openhands-undenia` are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the package uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Strict mode (`instrument(strict=True)`, `UNDENIA_OPENHANDS_STRICT`, `UNDENIA_OPENHANDS_STRICT_TIMEOUT`): each action is declared with `send_now()` before it runs and blocked through OpenHands' `PreToolUse` blocking path (`ConversationState.block_action`) when Undenia does not accept it; `finish` and `think` are not gated (#110).
- MCP tools carry their real server: `server` is the server's name in the agent's MCP configuration, `tool` the tool's name on that server, and `agent_tool` the name OpenHands showed when it differs (`<server>_<tool>`); `openhands:runtime` when the server cannot be told (#110).
- Tool calls of ACP agents (`ACPToolCallEvent`), declared once finished as `mcp.call` + `mcp.result` with `server` = `openhands:acp`, `tool` = the ACP tool kind and the title hashed (#110).
- `ConversationCallback.attach(conversation)` for callbacks passed by hand.
- Docker Compose example of the OpenHands GUI with its model and MCP calls through `undenia-gateway`, run in CI with a real GUI and sandbox (#110).

- `instrument()`, `instrument_from_env()` and `uninstrument()`: record every OpenHands conversation of the process (#60).
- Actions (`ActionEvent`) declared as `mcp.call` and observations (`ObservationEvent`, `AgentErrorEvent`, `UserRejectObservation`) as `mcp.result`, with `server` = `openhands:runtime`, the tool name, the action and observation types, the exit code of shell commands, and hashes of arguments and outputs.
- Model calls declared as `llm.request` / `llm.response` through `undenia-litellm`, with the conversation as the claimed agent.
- Agent identity: the conversation id and the agent class, or a fixed agent id.
- `Recorder.for_conversation()` for conversations created without the automatic callback.
- `openhands_undenia.auto` for the agent server's `--import-modules`, and `python -m openhands_undenia.agent_server`.
- `connector_dropped`: the number of events this process could not send, chained in the following events.
- End-to-end check through `undenia-gateway`, CI on OpenHands 1.60.0, 1.73.1 and the latest release (weekly), release workflow for PyPI.
