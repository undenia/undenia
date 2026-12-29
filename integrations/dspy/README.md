# Undenia connector for DSPy

[![Tested with DSPy 3.0.0 to latest](https://img.shields.io/badge/tested%20with%20DSPy-3.0.0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#dspy) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-dspy.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-dspy.yml?query=event%3Aschedule)

`dspy-undenia` records what your [DSPy](https://dspy.ai) programs do as [Undenia](https://undenia.com) evidence. You add one line where your application starts; modules, signatures and tools don't change.

| In DSPy | Undenia events |
| --- | --- |
| A call to a language model (`dspy.LM`), from any module or from your code | `llm.request` + `llm.response`, with `cached: true` when the answer comes from DSPy's cache |
| A call to a `dspy.Tool`, by `dspy.ReAct` or by your code | `mcp.call` + `mcp.result`, with `status: "error"` when the tool fails |
| A tool called from code that runs in a DSPy interpreter (recent releases) | the same |

The events go to the local Undenia sensor or to the Undenia gateway, which chain and sign them. The connector never signs anything.

> Status: alpha, tracked in [#82](https://github.com/undenia/undenia/issues/82). Design: [`design/0032-dspy-connector.md`](../../design/0032-dspy-connector.md).

## Install

```bash
pip install dspy-undenia
```

Python 3.11 to 3.13, DSPy 3.0 or newer. CI tests 3.0.0, the newest 3.4, the locked version, and the newest release every week.

## Use

```python
import dspy
import dspy_undenia

dspy_undenia.enable()
dspy.configure(lm=dspy.LM("openai/gpt-5-mini"))
...
dspy_undenia.disable()  # before a short script ends: sends what is still queued
```

```bash
export UNDENIA_ENDPOINT=unix:///run/undenia/sdk.sock   # or https://gateway.example.com
export UNDENIA_TOKEN=...                               # gateway token, gateway only
```

[`examples/quickstart.py`](examples/quickstart.py) is a complete agent, run in CI.

### With other callbacks

`enable()` keeps the callbacks already set. With DSPy releases that have no `register_callback` (3.4 and older), a later `dspy.configure(callbacks=[...])` replaces the list: call `enable()` after it, or add the callback yourself:

```python
from dspy_undenia import UndeniaCallback

dspy.configure(callbacks=[UndeniaCallback(), my_callback])
```

### With the LiteLLM connector

DSPy 3.4 and older call the providers through LiteLLM. If `undenia-litellm` is on in the same process, each model call would be recorded twice. Keep one of the two for the models: `dspy_undenia.enable(models=False)` records the tools only.

## Configuration

`enable()` takes these options; left out, they are read from the environment.

| Setting | Option | Environment | Default |
| --- | --- | --- | --- |
| Where events go | `endpoint` | `UNDENIA_ENDPOINT` | local sensor socket or pipe |
| Gateway bearer token | `token` | `UNDENIA_TOKEN` | none |
| One name for every program | `agent_id` | `UNDENIA_DSPY_AGENT_ID` | the program's class |
| Record the model calls | `models` | none | `True` |
| Called with each connector error | `on_error` | none | none |

`UNDENIA_CA_FILE`, `UNDENIA_CLIENT_CERT` and `UNDENIA_CLIENT_KEY`, and the other client options (`timeout`, `queue_size`), work as in the [Python SDK](../../sdks/python/README.md).

**Agent name.** The class of the outermost module that runs (`TravelDesk`, `ReAct`), else `dspy` for a call made outside a module.

## No strict mode

DSPy catches every exception that a callback raises, so this connector cannot stop a call. When a model call must not happen without evidence, send it through `undenia-gateway` (`dspy.LM(..., api_base=...)`).

## What leaves the process

Only hashes. Prompts, answers, tool arguments and results become SHA-256 values. The events also carry:

- the class of the module and of the tool, and the tool's name;
- the model's name, the provider, the host of `api_base` (never its path, query or credentials), the token counts and the finish reason;
- times, status, and the class name of an exception. Never its message.

API keys and connection settings are left out of the hashed request too.

The connector never breaks a program. Events go into a bounded in-memory queue, and a background thread sends them. Errors are counted (`callback.stats`) and never raised. If the queue is full, the newest event is dropped and counted; the total is chained in the following events as `connector_dropped`.

## Trust model, in plain words

Your application is a witness. Its events are *declared*: Undenia chains and signs them on arrival, so nobody can change or remove them afterwards, but someone who controls the application could leave calls out or make some up. To have the model calls seen by an independent party too, point `dspy.LM` at `undenia-gateway`.

## Limits

- The model that answered and the token counts come from the history DSPy keeps on each `LM`. With `disable_history=True` the event can have the requested model only, and no token count.
- Older releases do not say that an answer comes from the cache: the connector sees it because DSPy empties its token usage.
- With DSPy 3.5, `api` can be `auto`: DSPy chooses the provider's API itself and does not tell which one.
- DSPy keeps no address for the tools it makes from an MCP session: they are recorded on the server `mcp:unknown`.
- `finish` or `submit`, the tool that ends a `dspy.ReAct` loop, is recorded like the others.
- Embedders and retrievers are not recorded.

## Development

```bash
uv sync
uv run pytest
uv run mypy
uvx ruff@0.17.6 check . && uvx ruff@0.17.6 format --check .
```

The tests run real programs against a small fake of the OpenAI API on loopback: no network, no key. `uv run python -m tests.fixtures.capture` records the calls of the installed DSPy again after an upgrade.

End to end, with the connector declaring to `undenia-gateway` and the exported chain checked by both verifiers:

```bash
cargo build -p undenia-gateway -p undenia-verify   # from the repository root
uv sync
uv run python e2e/run.py --bin-dir ../../target/debug
```

## License

Apache-2.0. See [LICENSE](LICENSE).
