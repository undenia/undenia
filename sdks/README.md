# SDKs and agent hooks

Libraries and hooks that let agent frameworks emit declared actions (what the agent says it does). Declared events are cross-checked against what the sensor observes.

## Layout

- `python/` — Python 3.10+ SDK (`uv`, Pydantic)
- `typescript/` — TypeScript SDK (Node 20+)
- Hooks for Claude Code, Claude Agent SDK, OpenAI Agents SDK, LangChain, CrewAI
- Follows the OpenTelemetry GenAI semantic conventions

## Notes

SDK events are marked as *declared*: they never carry the same weight as sensor events.

Status: not started. See the [roadmap](../ROADMAP.md).
