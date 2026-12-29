# Undenia connector for Haystack

[![Tested with Haystack 2.30.0 to latest](https://img.shields.io/badge/tested%20with%20Haystack-2.30.0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#haystack) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-haystack.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-haystack.yml?query=event%3Aschedule)

`undenia-haystack` records what your [Haystack](https://haystack.deepset.ai) pipelines and agents do as [Undenia](https://undenia.com) evidence. You add one line where your application starts; pipelines, components and tools don't change.

| In Haystack | Undenia events |
| --- | --- |
| A generator run, in a pipeline or an agent | `llm.request` + `llm.response` |
| A tool call of an agent or a `ToolInvoker` | `mcp.call` + `mcp.result`, with `status: "error"` when the tool fails |
| A human confirmation of a tool call (Haystack 3.1 and newer) | `approval.decided` |

The events go to the local Undenia sensor or to the Undenia gateway, which chain and sign them. The connector never signs anything.

> Status: alpha, tracked in [#78](https://github.com/undenia/undenia/issues/78). Design: [`design/0031-haystack-connector.md`](../../design/0031-haystack-connector.md).

## Install

```bash
pip install undenia-haystack
```

Python 3.11 to 3.13, Haystack 2.30 or newer (`haystack-ai`, 2.x and 3.x). CI tests 2.30.0, the newest 2.x, 3.0.0, the locked version, and the newest release every week.

## Use

```python
import undenia_haystack
from haystack import Pipeline

tracer = undenia_haystack.enable()

pipeline = Pipeline(metadata={"name": "travel-desk"})  # the agent recorded by Undenia
...
tracer.close()  # before a short script ends: sends what is still queued
```

```bash
export UNDENIA_ENDPOINT=unix:///run/undenia/sdk.sock   # or https://gateway.example.com
export UNDENIA_TOKEN=...                               # gateway token, gateway only
```

[`examples/quickstart.py`](examples/quickstart.py) is a complete agent, run in CI.

### With another tracer

Haystack has one tracer at a time. `enable()` keeps the one already in place: OpenTelemetry, Datadog or your own goes on receiving every span. Call `enable()` **after** it is set up. A `LangfuseConnector` sets its own tracer when it is created, so create it first.

To choose the tracer yourself: `tracing.enable_tracing(UndeniaTracer(wrapped=my_tracer))`.

## Configuration

`enable()` takes these options; left out, they are read from the environment.

| Setting | Option | Environment | Default |
| --- | --- | --- | --- |
| Where events go | `endpoint` | `UNDENIA_ENDPOINT` | local sensor socket or pipe |
| Gateway bearer token | `token` | `UNDENIA_TOKEN` | none |
| Where the agent's name comes from | `agent_from` | `UNDENIA_HAYSTACK_AGENT_FROM` | `pipeline,component` |
| Agent id when there is no name | `default_agent_id` | `UNDENIA_HAYSTACK_DEFAULT_AGENT` | `haystack` |
| Strict mode | `strict` | `UNDENIA_HAYSTACK_STRICT` | off |
| Called with each connector error | `on_error` | none | none |

`UNDENIA_CA_FILE`, `UNDENIA_CLIENT_CERT` and `UNDENIA_CLIENT_KEY`, and the other client options (`timeout`, `queue_size`), work as in the [Python SDK](../../sdks/python/README.md).

**Agent name.** The name in the pipeline's metadata (`Pipeline(metadata={"name": ...})`), else the name of the component that runs the agent or the generator, else `default_agent_id`.

## Strict mode

With `strict=True`, each model call and tool call is declared before it runs. If Undenia does not accept the declaration, `UndeniaStrictModeError` is raised and the call does not run. Inside an agent, Haystack wraps the error in its `PipelineRuntimeError` (`__cause__` is the original).

The declaration is sent from the calling thread and waits for at most `timeout` seconds (2 by default). In an async application it holds the event loop for that time.

## What leaves the process

Only hashes. Messages, replies, tool arguments and results become SHA-256 values. The events also carry:

- the names of the pipeline, component and tool, and the class of the generator and of the tool;
- the model's name, the provider when the generator's class tells it, the token counts and the finish reason;
- for a tool of `mcp-haystack`, the host of its MCP server or the file name of its command, never the path, query, credentials or arguments;
- times, status, and the class name of an exception. Never its message.

`HAYSTACK_CONTENT_TRACING_ENABLED` is not needed. Leave it off unless your other tracer needs it: it sends the content in clear to that tracer.

The connector never breaks a pipeline. Events go into a bounded in-memory queue, and a background thread sends them. Errors are counted (`tracer.stats`) and never raised. If the queue is full, the newest event is dropped and counted; the total is chained in the following events as `connector_dropped`.

## Trust model, in plain words

Your application is a witness. Its events are *declared*: Undenia chains and signs them on arrival, so nobody can change or remove them afterwards, but someone who controls the application could leave calls out or make some up. To have the model calls seen by an independent party too, point the generators at `undenia-gateway` (`api_base_url`).

## Limits

- Only what Haystack traces is seen. A generator used inside another component (a ranker, an extractor, an evaluator) is recorded with recent releases only; a generator or a tool that your own code calls directly is not.
- The model's name comes with the reply: a call that fails is recorded with `model: "unknown"`. In Haystack 3.x an agent's span does not name its generator either, so `provider` is `unknown` there.
- With Haystack 2.x, the tool calls of one step share the start and end times of their `ToolInvoker`. If it raises, all of them are recorded as errors.
- A confirmation strategy that never asks (`NeverAskPolicy`) also answers "confirm": it is recorded as approved by that strategy. Haystack does not say whether a person was asked.
- Embedders and retrievers are not recorded.

## Development

```bash
uv sync
uv run pytest
uv run mypy
uvx ruff@0.17.6 check . && uvx ruff@0.17.6 format --check .
```

The tests run real pipelines and agents against a small fake of the OpenAI API on loopback: no network, no key. `uv run python -m tests.fixtures.capture` records the spans of the installed Haystack again after an upgrade.

End to end, with the connector declaring to `undenia-gateway` and the exported chain checked by both verifiers:

```bash
cargo build -p undenia-gateway -p undenia-verify   # from the repository root
uv sync
uv run python e2e/run.py --bin-dir ../../target/debug
```

## License

Apache-2.0. See [LICENSE](LICENSE).
