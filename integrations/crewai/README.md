# Undenia connector for CrewAI

[![Tested with CrewAI 1.10.0 to latest](https://img.shields.io/badge/tested%20with%20CrewAI-1.10.0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#crewai) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-crewai.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-crewai.yml?query=event%3Aschedule)

`crewai-undenia` records every model call and every tool use of every agent in a [CrewAI](https://github.com/crewAIInc/crewAI) crew as [Undenia](https://undenia.com) evidence. You add one import; you don't change your agents, tools or crews.

Each call becomes two declared events (SPEC §6), claimed on behalf of the agent `<crew name>/<agent role>`:

| CrewAI activity | Undenia events |
| --- | --- |
| model call of an agent (native OpenAI, Anthropic, Gemini… clients or LiteLLM), streaming or not | `llm.request` + `llm.response` |
| tool use: local tool (`server` = `crewai:local`) or MCP tool (`server` = the MCP server) | `mcp.call` + `mcp.result` |
| any of them failing | the same pair, the second carrying `error`, `error_code` and the hash of the error text |

The events go to the local Undenia sensor or to the Undenia gateway. The sensor or the gateway chains and signs them. CrewAI never signs anything.

> Status: alpha, tracked in [#54](https://github.com/undenia/undenia/issues/54). Design: [`design/0005-crewai-connector.md`](../../design/0005-crewai-connector.md).

## Install

```bash
pip install crewai-undenia
```

Python 3.11 to 3.13, CrewAI 1.10 or newer (the first release whose events carry call ids). CI tests CrewAI 1.10.0, the locked version on Python 3.11 and 3.13, and the newest release every week.

## Enable it

```python
import crewai_undenia.listener  # noqa: F401  (registers the listener, configured from the environment)

from crewai import Agent, Crew, Task

crew = Crew(name="billing", agents=[...], tasks=[...])
crew.kickoff()
```

```bash
export UNDENIA_ENDPOINT=unix:///run/undenia/sdk.sock   # or https://gateway.example.com
export UNDENIA_TOKEN=<gateway token>                   # with the gateway
python my_crew.py
```

Or, configured in code (create one listener per process: each one records every call):

```python
from crewai_undenia import UndeniaListener

listener = UndeniaListener(default_agent_id="my-app", on_error=print)
...
listener.flush()  # wait until the events are sent (also done at exit)
print(listener.stats)  # calls recorded, events sent, dropped, errors
```

## Configuration

| Setting | `UndeniaListener(...)` | Environment (`crewai_undenia.listener`) | Default |
| --- | --- | --- | --- |
| Where events go | `endpoint` | `UNDENIA_ENDPOINT` | local sensor socket or pipe |
| Gateway bearer token | `token` | `UNDENIA_TOKEN` | none |
| Prefix of agents outside a crew | `default_agent_id` | `UNDENIA_CREWAI_DEFAULT_AGENT` | `crewai` |
| Model calls routed through LiteLLM (see below) | `llm_events` | `UNDENIA_CREWAI_LLM_EVENTS` (`auto`, `always`, `never`) | `auto` |
| Clients kept in memory (one per agent) | `max_clients` | none | 256 |
| Called with a short message on each internal error | `on_error` | none | none |
| Strict mode (see below) | `strict` | `UNDENIA_CREWAI_STRICT` (`true`) | off |
| How long strict mode waits for Undenia, in seconds | `strict_timeout` | `UNDENIA_CREWAI_STRICT_TIMEOUT` | 2 |

Other keyword arguments go to the SDK `Client`, for example `queue_size`, `timeout` and `transport`. The `UNDENIA_CA_FILE`, `UNDENIA_CLIENT_CERT` and `UNDENIA_CLIENT_KEY` variables work as in the [Python SDK](../../sdks/python/README.md).

## Strict mode

By default, nothing the connector does can stop a call. With `UNDENIA_CREWAI_STRICT=true` (or `UndeniaListener(strict=True)`), a model call or a tool use that Undenia cannot record does not run. The listener registers CrewAI `before_llm_call` and `before_tool_call` hooks that declare the request half (`llm.request`, `mcp.call`, with `declared_before_call: true`) with `send_now`, waiting at most `UNDENIA_CREWAI_STRICT_TIMEOUT` seconds (default 2). If Undenia does not accept it, the hook blocks the call:

- a model call raises CrewAI's `LLMCallBlockedError` (a `ValueError`), which ends the crew before anything reaches the provider;
- a tool is not run; the agent gets "Tool execution blocked by hook" as its result, and its next model call is gated too.

When the call ends, the listener declares only the response half, with the request's id: no call is recorded twice. `listener.stats` counts `strict_declared` and `strict_refused`.

## Which agent is recorded

The sensor or the gateway attributes every event to the CrewAI process (or to its gateway token), and records the agent named by the connector as `declared_agent_id`: `<crew name>/<agent role>`, for example `billing/Researcher`. Give your crews a `name` (CrewAI's default is `crew`). An agent run outside a crew (`Agent.kickoff()`) is `crewai/<role>`. Each event also carries CrewAI's agent and task ids (`crewai_agent_id`, `task_id`) and the task's `name` as `task`. A task without a name has no `task`: CrewAI would otherwise report its description, which is prompt content.

## What leaves the CrewAI process

Only hashes. Messages, answers, tool definitions, tool arguments, tool results and error texts become SHA-256 values (of their canonical JSON form, or of the UTF-8 text). The events also carry:

- provider, model, CrewAI's call id, token counts (CrewAI ≥ 1.13), stream flag, finish reason, the provider's response id, start and end times;
- the host of the model API, never its path or query;
- the tool name and, for MCP tools, a label of the server: the host of its URL, or the file names of its command and first argument (later arguments can hold tokens);
- for failures, the error class (when the text starts with one) and the HTTP status, never the error text;
- the crew, role and task names, and CrewAI's agent and task ids.

Nothing else is copied: not the agent's goal or backstory, the task description, sampling parameters or the API key.

The connector never breaks or slows a crew. CrewAI runs event handlers in its own thread pool; the connector's handlers take about 0.3 ms per model call (p50) and never wait for the network. Events go into a bounded in-memory queue sent by a background thread. Errors are counted (`listener.stats`) and never raised into CrewAI. If the queue is full, the newest event is dropped and counted. The total is chained in the following events as `connector_dropped`, so a reader of the chain knows that something is missing.

Both events of a call are declared together, adjacent, when the call ends (CrewAI may run the handler of the end before the one of the start). Two calls that end at nearly the same moment may reach the chain in either order: `started_at` and `ended_at` give the real order. A call still open when the process exits is declared with `unfinished: true`; a call still running when the process is killed is lost.

## With undenia-litellm

CrewAI sends some model calls through LiteLLM (providers without a native client, or `LLM(is_litellm=True)`). If the `undenia-litellm` logger is also active in the process, those calls would be recorded twice. With `llm_events="auto"` (default), the connector checks at each call: when the call goes through LiteLLM and an `undenia-litellm` logger is registered, it leaves the call to `undenia-litellm` (`stats.llm_calls_left_to_litellm`) and still records the tool uses. `always` records every model call (with the crew agent), `never` records tool uses only.

CrewAI replaces `litellm.callbacks` before each call, so a logger registered there is dropped: register it in `litellm.success_callback` and `litellm.failure_callback` to keep it.

## Trust model, in plain words

CrewAI is a witness. Its events are *declared*. Undenia chains and signs them on arrival, so nobody can change or remove them afterwards. Someone who controls the CrewAI host could still leave calls out or make some up. If you need evidence that is signed by construction, also point your crews' models at [`undenia-gateway`](../../gateway/README.md) (`LLM(base_url="https://gateway.example.com/openai/v1", api_key=<gateway token>)`). The gateway then records what really left for the provider, and this connector records which crew agent asked for it, plus the tool uses that the gateway never sees.

## Limits

- Strict mode needs the listener to exist before the crew runs (CrewAI copies its hooks into each agent executor), and does not gate model calls left to `undenia-litellm` or not recorded (`llm_events="never"`).
- Only what CrewAI's events report is recorded: a tool run outside CrewAI's tool machinery is not.
- Crew, task and agent lifecycle events (kickoff, delegation, task output) are not recorded.

## Development

```bash
uv sync
uv run pytest            # unit tests on recorded events, real crews against a fake provider
uv run mypy
uvx ruff@0.17.6 check . && uvx ruff@0.17.6 format --check .
uv run python e2e/run.py --bin-dir ../../target/debug   # after cargo build -p undenia-gateway -p undenia-verify
```

The tests run real CrewAI crews against a local fake OpenAI-compatible provider and a local MCP server, so they need no network or API key. `tests/fixtures/capture.py` refreshes the recorded events. The double-recording tests need LiteLLM and `undenia-litellm` (`uv pip install litellm ../litellm`); they are skipped otherwise.
