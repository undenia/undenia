---
title: CrewAI
description: Record every model call and every tool use of every agent in a CrewAI crew.
---

The `crewai-undenia` connector listens to [CrewAI](https://github.com/crewAIInc/crewAI)'s event bus. Each model call of an agent becomes an `llm.request` and an `llm.response` event, and each tool use (local tool or MCP tool) an `mcp.call` and an `mcp.result` event. The events are claimed on behalf of the agent `<crew name>/<agent role>` and go to the local sensor or to `undenia-gateway`, which chain and sign them. Only hashes of messages, answers, tool arguments and results leave the CrewAI process.

## Install

```bash
pip install crewai-undenia
```

Python 3.11 to 3.13, CrewAI 1.10 or newer.

## Enable it

Add one import before your crews run:

```python
import crewai_undenia.listener  # noqa: F401

from crewai import Agent, Crew, Task

crew = Crew(name="billing", agents=[...], tasks=[...])
crew.kickoff()
```

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # or unix:///run/undenia/sdk.sock
export UNDENIA_TOKEN=<gateway token>
python my_crew.py
```

To configure it in code instead, create one listener: `from crewai_undenia import UndeniaListener` then `listener = UndeniaListener(default_agent_id="my-app")`. Create only one per process: each listener records every call.

## Which agent is recorded

The gateway or the sensor attributes each event to the CrewAI process or to its gateway token. The connector also records the crew agent as `declared_agent_id`: `billing/Researcher` for the agent whose role is `Researcher` in the crew named `billing`. Give your crews a `name`: CrewAI's default is `crew`. An agent run outside a crew is recorded as `crewai/<role>` (`UNDENIA_CREWAI_DEFAULT_AGENT` changes the prefix). The task is recorded by its `name` only, never by its description.

## What leaves the process

Only hashes of messages, answers, tool definitions, tool arguments, tool results and error messages. In clear: the provider, the model, CrewAI's call id, token counts, the tool name, the MCP server (host of its URL, or the command and its first argument), the error class and HTTP status, the host of the model API, start and end times, and the crew, role and task names.

A failure of Undenia never blocks or slows a crew. Events go into a bounded queue sent by a background thread. Events that could not be sent are counted, and the count is chained in the next events (`connector_dropped`).

## With undenia-litellm

CrewAI sends some model calls through LiteLLM. If the `undenia-litellm` logger is active in the same process, those calls would be recorded twice. By default (`UNDENIA_CREWAI_LLM_EVENTS=auto`) the connector leaves them to `undenia-litellm` and still records the tool uses. Set `always` to record every model call with the crew agent, or `never` to record tool uses only. CrewAI replaces `litellm.callbacks` before each call: register the LiteLLM logger in `litellm.success_callback` and `litellm.failure_callback` if you want it to stay.

## Strict mode

By default, a failure of Undenia never blocks or slows your crews. With `UNDENIA_CREWAI_STRICT=true`, a model call or a tool use that Undenia cannot record is refused instead of running without evidence. Before each call, the connector declares the request to Undenia and waits for it to be accepted, for at most `UNDENIA_CREWAI_STRICT_TIMEOUT` seconds (default 2). If Undenia does not accept it, a model call fails with CrewAI's `LLMCallBlockedError` and never reaches the provider, and a tool is not run (the agent is told that it was blocked). Each call is still recorded once: the request before the call, the response when it ends. Strict mode does not apply to model calls left to `undenia-litellm`.

## Strongest setup

The connector makes CrewAI a witness. Someone who controls the CrewAI host could leave calls out. To also record what really left for the provider, signed by construction, point the crews' models at `undenia-gateway` (`LLM(base_url="https://gateway.example.com/openai/v1", api_key=<gateway token>)`). The gateway records the model traffic and the connector adds which crew agent asked, plus the tool uses that the gateway never sees.

## Limits

- Strict mode does not gate model calls left to `undenia-litellm`; create the listener before the crew runs.
- Both events of a call are sent when the call ends; a call still running when the process is killed is not recorded.
- The connector only knows what CrewAI's events report. A tool run outside CrewAI's tool machinery is not recorded.
