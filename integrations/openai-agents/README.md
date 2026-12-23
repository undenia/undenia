# Undenia connector for the OpenAI Agents SDK

[![Tested with OpenAI Agents SDK 0.17.0 to latest](https://img.shields.io/badge/tested%20with%20OpenAI%20Agents%20SDK-0.17.0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#openai-agents-sdk) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-openai-agents.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-openai-agents.yml?query=event%3Aschedule)

`openai-agents-undenia` is a tracing processor for the [OpenAI Agents SDK](https://github.com/openai/openai-agents-python). It records every model call, tool call, MCP call, handoff and guardrail of your agents as [Undenia](https://undenia.com) evidence. You add a few lines at startup; your agents don't change.

The JavaScript/TypeScript version, `@undenia/openai-agents`, is in [`js/`](js/).

| Agents SDK span | Undenia events |
| --- | --- |
| generation (Chat Completions, LiteLLM models), response (Responses API), transcription, speech | `llm.request` + `llm.response` |
| function tool | `mcp.call` + `mcp.result`, server `openai-agents:local` |
| MCP tool, MCP tool listing | `mcp.call` + `mcp.result`, server = the MCP server's name |
| handoff | `handoff_from` / `handoff_to` on the next events |
| guardrail | `guardrails` on the next events; a tripwire also gives `approval.decided` (`denied`) |
| agent | names the agent of the events inside it |

The events go to the local Undenia sensor or to the Undenia gateway, which chain and sign them. The connector never signs anything.

> Status: alpha, tracked in [#55](https://github.com/undenia/undenia/issues/55). Design: [`design/0006-openai-agents-connector.md`](../../design/0006-openai-agents-connector.md).

## Install

```bash
pip install openai-agents-undenia
```

Python 3.11 or newer, `openai-agents` 0.17 or newer. CI tests 0.17.0, the locked version on Python 3.11 and 3.13, and the newest release every week.

## Use

```python
from agents import add_trace_processor
from openai_agents_undenia import UndeniaTracingProcessor

add_trace_processor(UndeniaTracingProcessor())
```

or, configured from the environment:

```python
import openai_agents_undenia

openai_agents_undenia.install()  # next to the SDK's other processors
openai_agents_undenia.install(exclusive=True)  # instead of them (no export to the OpenAI dashboard)
```

```bash
export UNDENIA_ENDPOINT=unix:///run/undenia/sdk.sock   # or https://gateway.example.com
export UNDENIA_TOKEN=...                               # gateway token, gateway only
```

[`examples/quickstart.py`](examples/quickstart.py) is a complete example, run in CI.

## Configuration

| Setting | `UndeniaTracingProcessor(...)` | Environment (`install()`, `processor_from_env()`) | Default |
| --- | --- | --- | --- |
| Where events go | `endpoint` | `UNDENIA_ENDPOINT` | local sensor socket or pipe |
| Gateway bearer token | `token` | `UNDENIA_TOKEN` | none |
| How to name the agent | `agent_from` | `UNDENIA_OPENAI_AGENTS_AGENT_FROM` (comma-separated) | `agent,workflow` |
| Agent id when no source matches | `default_agent_id` | `UNDENIA_OPENAI_AGENTS_DEFAULT_AGENT` | `openai-agents` |
| Declare guardrail tripwires as `approval.decided` | `guardrail_approvals` | none | `True` |
| Clients kept in memory (one per agent) | `max_clients` | none | 256 |
| Called with a short message on each internal error | `on_error` | none | none |
| Strict mode (see below) | `strict` | `UNDENIA_OPENAI_AGENTS_STRICT` (`true`) | off |
| How long strict mode waits for Undenia, in seconds | `strict_timeout` | `UNDENIA_OPENAI_AGENTS_STRICT_TIMEOUT` | 2 |

Other keyword arguments go to the SDK `Client`, for example `queue_size` and `timeout`. `UNDENIA_CA_FILE`, `UNDENIA_CLIENT_CERT` and `UNDENIA_CLIENT_KEY` work as in the [Python SDK](../../sdks/python/README.md).

The sensor or the gateway attributes every event to your process (or to its gateway token). The connector records the agent it ran in as `declared_agent_id`: the name of the enclosing agent (`Agent(name=...)`), else the workflow name (`RunConfig(workflow_name=...)`), else `openai-agents`.

## What leaves your process

Only hashes. Prompts, messages, model responses, tool arguments and results, MCP results and audio become SHA-256 values. The events also carry:

- the API (`responses`, `chat_completions`, `transcription`, `speech`), the provider, the model, the response id, token counts, start and end times;
- the host of the model's base URL, never its path or query;
- the trace id, span ids and workflow name; agent names in handoffs and guardrail names;
- for failures, the SDK's error label (`Error getting response`, `Error running tool`, …) or just `error`, never the error message.

Nothing else is copied: not the model settings, tool definitions, trace metadata, group id or error details.

With `RunConfig(trace_include_sensitive_data=False)`, the SDK never gives the content to processors. The events then carry `content_withheld: true` and the hash of empty bytes, and still record the call, the model, the tokens and the outcome.

The connector never breaks or slows your agents. Events go into a bounded in-memory queue, and a background thread sends them. Errors are counted (`processor.stats`) and never raised. If the queue is full, the newest event is dropped and counted; the total is chained in the following events as `connector_dropped`.

## Strict mode (Python)

By default, nothing the connector does can stop a call. In strict mode, a model call or a tool call that Undenia cannot record does not run. Pass the processor's run hooks to every run:

```python
processor = openai_agents_undenia.install(strict=True)  # or UNDENIA_OPENAI_AGENTS_STRICT=true
result = await Runner.run(agent, "...", hooks=processor.run_hooks())
# your own RunHooks too: hooks=processor.run_hooks(my_hooks)
```

Before each model call (`on_llm_start`) and each tool call (`on_tool_start`), the hooks declare the request half (`llm.request`, `mcp.call`, with `declared_before_call: true`) with `send_now` and wait at most `strict_timeout` seconds. If Undenia does not accept it, they raise `UndeniaStrictModeError` and the Agents SDK ends the run before the call. When the call's span ends, the processor declares only the response half, with the request's id: no call is recorded twice. `processor.stats` counts `strict_declared` and `strict_refused`. When the processor is not strict, the hooks only pass calls on. Agents used as tools need the hooks too: `agent.as_tool(..., hooks=processor.run_hooks())`. The JavaScript connector has a strict mode too, built on a model wrapper because the JavaScript SDK does not await its run hooks: see [`js/README.md`](js/README.md#strict-mode).

## Overhead

`bench/overhead.py` replays a recorded run through the processor: about 0.4 to 0.6 ms per model or tool span at the median on a shared 2-vCPU container (Python 3.13), spent hashing the content on the agent's thread. The sending happens on a background thread.

## Trust model, in plain words

Your application is a witness. Its events are *declared*: Undenia chains and signs them on arrival, so nobody can change or remove them afterwards, but someone who controls the application could leave calls out or make some up. For evidence that is signed by construction, also point the agents' OpenAI client at [`undenia-gateway`](../../gateway/README.md) (`base_url="https://<gateway>/openai/v1"`, the gateway token as API key). The gateway then records what really left for the provider, and this connector records which agent, tool, handoff and guardrail were involved.

## Limits

- Hosted tools run by OpenAI (web search, file search, code interpreter) have no tool span: they are covered by the hash of the model response only.
- With sensitive data off, Responses API events carry `model: "unknown"`: the model is only in the response, which the SDK then withholds.
- Strict mode needs the run hooks on each `Runner.run`; a run started without them is recorded but not gated. A tracing processor alone cannot refuse a call.
- Some older Python SDK versions (0.17, for example) do not mark failed Chat Completions calls on their span: the response then has `response_missing: true` instead of `error`.

## Development

```bash
uv sync
uv run pytest
uv run mypy
uvx ruff@0.17.6 check . && uvx ruff@0.17.6 format --check .
```

The tests run the real Agents SDK against a fake OpenAI provider on loopback, with real function tools and a real MCP server over stdio: no network, no API key. `uv run python tests/fixtures/capture.py` records the span fixtures again after an SDK upgrade.

End to end, with agents routed through `undenia-gateway` and the exported chain checked by both verifiers:

```bash
cargo build -p undenia-gateway -p undenia-verify   # from the repository root
uv sync
uv run python e2e/run.py --bin-dir ../../target/debug
# with the JavaScript connector too (after `pnpm install && pnpm build` in js/ and in sdks/typescript)
uv run python e2e/run.py --bin-dir ../../target/debug --js
```

## License

Apache-2.0. See [LICENSE](LICENSE).
