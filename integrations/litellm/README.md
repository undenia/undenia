# Undenia connector for LiteLLM

[![Tested with LiteLLM 1.100.0 to latest](https://img.shields.io/badge/tested%20with%20LiteLLM-1.100.0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#litellm) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-litellm.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-litellm.yml?query=event%3Aschedule)

`undenia-litellm` records every model call and every MCP tool call that goes through [LiteLLM](https://github.com/BerriAI/litellm) as [Undenia](https://undenia.com) evidence. It works with the LiteLLM Python SDK and with the LiteLLM proxy. You don't change your agents or replace LiteLLM.

Each call becomes two declared events (SPEC §6):

| LiteLLM call | Undenia events |
| --- | --- |
| completion, responses, embedding, text completion, streaming or not | `llm.request` + `llm.response` |
| MCP tool call through LiteLLM's MCP gateway | `mcp.call` + `mcp.result` |
| any of them failing | the same pair, the second carrying `error` and `error_code` |

The events go to the local Undenia sensor or to the Undenia gateway. The sensor or the gateway chains and signs them. LiteLLM never signs anything.

> Status: alpha, tracked in [#42](https://github.com/undenia/undenia/issues/42). Design: [`design/0001-litellm-connector.md`](../../design/0001-litellm-connector.md).

## Install

```bash
pip install undenia-litellm
```

Python 3.11 or newer, LiteLLM 1.100 or newer. Version 1.107.0 is excluded: it was the compromised release of 21 October 2026. CI tests LiteLLM 1.100.0, the locked version on Python 3.11 and 3.13, and the newest release every week.

## LiteLLM proxy

```yaml
# config.yaml
litellm_settings:
  callbacks: undenia_litellm.proxy_handler_instance
```

```bash
export UNDENIA_ENDPOINT=unix:///run/undenia/sdk.sock   # or https://gateway.example.com
litellm --config config.yaml
```

## LiteLLM SDK

```python
import litellm
from undenia_litellm import UndeniaLogger

litellm.callbacks = [UndeniaLogger(default_agent_id="support-bot")]

litellm.completion(model="gpt-4o-mini", messages=[{"role": "user", "content": "Hello"}])
```

## Configuration

| Setting | `UndeniaLogger(...)` | Environment (proxy instance) | Default |
| --- | --- | --- | --- |
| Where events go | `endpoint` | `UNDENIA_ENDPOINT` | local sensor socket or pipe |
| Gateway bearer token | `token` | `UNDENIA_TOKEN` | none |
| How to name the agent | `agent_from` | `UNDENIA_LITELLM_AGENT_FROM` (comma-separated) | `key_alias,team_alias,user_id,end_user` |
| Agent id when no source matches | `default_agent_id` | `UNDENIA_LITELLM_DEFAULT_AGENT` | `litellm` |
| Clients kept in memory (one per agent) | `max_clients` | none | 256 |
| Called with a short message on each internal error | `on_error` | none | none |
| Refuse model calls that cannot be recorded (proxy) | `strict` | `UNDENIA_LITELLM_STRICT` | off |
| How long strict mode waits for Undenia, in seconds | `strict_timeout` | `UNDENIA_LITELLM_STRICT_TIMEOUT` | 2 |

Other keyword arguments go to the SDK `Client`, for example `queue_size`, `timeout` and `transport`. The `UNDENIA_CA_FILE`, `UNDENIA_CLIENT_CERT` and `UNDENIA_CLIENT_KEY` variables work as in the [Python SDK](../../sdks/python/README.md).

The sensor or the gateway attributes every event to the LiteLLM process (or to its gateway token), and records the agent named by the connector as `declared_agent_id`: the proxy vouches for which key or team made the call. Agent sources, the first non-empty one wins:

| Source | Comes from |
| --- | --- |
| `key_alias` | the alias of the LiteLLM virtual key |
| `team_alias`, `team_id` | the team of the virtual key |
| `user_id` | the LiteLLM user of the virtual key |
| `end_user` | the `user` field of the request |
| `key_hash` | the hash of the virtual key. Opt-in: it is a stable pseudonym. |
| `request_metadata` | `undenia_agent_id` in the request metadata. Opt-in: the caller chooses it, so don't trust it on a shared proxy. |

## What leaves the LiteLLM process

Only hashes. Prompts, messages, embedding inputs, responses, tool arguments and results become SHA-256 values of their canonical JSON form. The events also carry these fields:

- provider, model, model group, call type, LiteLLM call id and trace id, token counts, stream and cache-hit flags, start and end times;
- the host of the provider's API base, never its path or query;
- for failures, the error class and code, never the error message or the traceback.

Nothing else is copied. That rules out headers, the virtual key, emails, IP addresses, user agents and model parameters.

The connector never breaks or slows a LiteLLM call. Events go into a bounded in-memory queue, and a background thread sends them. Errors are counted (`logger.stats`) and never raised into LiteLLM. If the queue is full, the newest event is dropped and counted. The total is chained in the following events as `connector_dropped`, so a reader of the chain knows that something is missing.

## Strict mode

On the proxy, `UNDENIA_LITELLM_STRICT=true` makes the connector declare each model call before LiteLLM sends it, with `declared_before_call: true`, and wait until the sensor or the gateway accepts it. If that fails or takes longer than `UNDENIA_LITELLM_STRICT_TIMEOUT` seconds, the call is refused with HTTP 503 and never reaches the provider. The response is declared after the call as usual. Strict mode covers model calls only: MCP tool calls through LiteLLM's MCP gateway are recorded after the fact. With the LiteLLM SDK there is no hook that can refuse a call, so strict mode does nothing there.

## Overhead

`bench/latency.py`, 300 calls with a mocked answer, connector sending to a local Unix socket (2 vCPU container, Python 3.13, LiteLLM 1.114.2):

| | p50 | p99 |
| --- | --- | --- |
| `acompletion`, no connector | 2.72 ms | 3.52 ms |
| `acompletion`, connector (default mode) | 3.18 ms | 5.57 ms |
| Strict mode: declaration before the call | 0.34 ms | 0.61 ms |

The default mode adds about 0.5 ms per call at the median. Strict mode also adds the network round trip to the sensor or the gateway.

## Try it with Docker Compose

[`examples/compose/`](examples/compose/) runs a LiteLLM proxy with the connector and `undenia-gateway` behind TLS, on one machine.

## Trust model, in plain words

LiteLLM is a witness. Its events are *declared*. Undenia chains and signs them on arrival, so nobody can change or remove them afterwards. Someone who controls the LiteLLM host could still leave calls out or make some up. If you need evidence that is signed by construction, also put [`undenia-gateway`](../../gateway/README.md) between LiteLLM and the providers. The gateway then records what really left for the provider, and this connector records which key and team asked for it.

## Development

```bash
uv sync
uv run pytest
uv run mypy
uv run ruff check . && uv run ruff format --check .
```

The tests run a real LiteLLM with mocked or local provider answers, so they need no network or API key.

End to end, with a real LiteLLM proxy routing through `undenia-gateway` and the exported chain checked by both verifiers:

```bash
cargo build -p undenia-gateway -p undenia-verify   # from the repository root
uv sync
uv pip install "litellm[proxy]==$(uv pip show litellm | sed -n 's/^Version: //p')"
uv run --no-sync python e2e/run.py --bin-dir ../../target/debug
```

## License

Apache-2.0. See [LICENSE](LICENSE).
