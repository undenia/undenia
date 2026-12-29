# 0032 — DSPy connector

- Status: Draft
- Authors: The Undenia Authors
- Discussion: the pull request that adds this file (user story #82)

## Summary

`dspy-undenia` is a callback for [DSPy](https://github.com/stanfordnlp/dspy) (MIT). `UndeniaCallback` implements `dspy.utils.callback.BaseCallback` and turns language model calls and tool calls into Undenia **declared** events, `llm.request` / `llm.response` and `mcp.call` / `mcp.result` (SPEC §6), sent to the local sensor or to `undenia-gateway` through the Python SDK. The application becomes a witness: it never signs anything.

## Motivation

A DSPy program is written as modules and signatures; the prompts are generated, and an optimizer can change them. What was really sent to the model is not in the source code. A callback sees it at each call, with one line at start-up.

## Design

### Versions investigated

| DSPy | What differs |
| --- | --- |
| **3.0.0** | **lowest supported**. Providers called through LiteLLM; provider errors are LiteLLM's |
| 3.4.1 | callbacks for code interpreters and their tool calls; errors of DSPy's own (`LMInvalidRequestError`) |
| **3.5.1** | newest, **locked in `uv.lock`**. LiteLLM is no longer a dependency; an LM can receive a request object and answer with a response object; `register_callback` |

The calls of a program, of its cached second run, of an agent, of a failed model and of a failed tool were recorded on 3.0.0 and 3.5.1 in `integrations/dspy/tests/fixtures/`; `tests/fixtures/capture.py` records them again.

**Settle: double recording with `undenia-litellm`.** Up to 3.4 a call goes through LiteLLM, whose own connector sees it too. The connector does not guess: `models=False` leaves the model calls to the other one.

**Settle: strict mode.** Not possible. DSPy logs and swallows every exception a callback raises. The documentation says so and points to the gateway.

**Settle: tools that are not MCP tools.** Declared as `mcp.call` / `mcp.result` with `server: dspy:local`, as the other connectors do. `Tool.from_mcp_tool` keeps the session in a closure, with no address: `mcp:unknown`.

### Mapping

| Undenia `data` member | Source |
| --- | --- |
| `request_id`, `call_id` | DSPy's call id |
| `trace_id`, `parent_span_id` | the outermost call's id, the calling call's id (`ACTIVE_CALL_ID`) |
| `module` | class of the module that made the call |
| `api` | the LM's `model_type` |
| `provider`, `requested_model` | the LM's model string (`openai/gpt-5-mini`); `openai-compatible` for `openai/` with another `api_base` |
| `api_host` | host of `api_base` |
| `model`, `tokens_in`, `tokens_out`, `finish_reason` | the entry of the LM's history for this call, else the response object |
| `cached` | the response's `cache_hit`, or an entry without usage |
| `body_sha256` | request: JCS form of the LM's inputs, without absent values and connection settings. Response: JCS form of its outputs |
| `server`, `tool`, `tool_type` | see above; the tool's name and class |
| `args_sha256`, `result_sha256` | JCS form of the arguments and of the tool's result |
| `status`, `error` | `ok` or `error`, and the class name of the exception. Never a message |
| `via` | `{"name": "dspy", "version": <version>}` |
| `connector_dropped` | number of events lost so far, when not zero |

**History shared by threads.** An LM's history is one list for every thread. The connector takes the entry that holds the very object it was given, not the last one, so that a call never gets the tokens of another.

**Cached answers.** They are recorded: the program used the answer. They carry no token, because no provider was called.

**A tool called from code.** The interpreter announces the call, and a `dspy.Tool` announces it again. Only the inner one is recorded then.

### Agent identity

The sensor or the gateway attributes each event to the process or to its gateway token. The connector adds a `declared_agent_id`: `agent_id` when it is set, else the class of the outermost module, else `dspy`.

### Failure behaviour

As in the other connectors: the callback only queues events, any exception inside the connector is caught and counted, and nothing changes the call or its result.

### Packaging

PyPI package `dspy-undenia` (Apache-2.0, Python 3.11 to 3.13). Release: tag `integration-dspy-v<version>`, trusted publishing.

### Tests

Mapping tests; replay of the calls recorded on both ends of the range; a property test that no content reaches an event; integration tests with real programs, sync, async and threaded, cached, failed, and with Undenia down; an end-to-end script through `undenia-gateway`, checked with both verifiers. CI runs 3.0.0, the newest 3.4, the locked version on Python 3.11 and 3.13, and the newest release weekly.

## Security considerations

- The trust model does not change: the application declares, the sensor or the gateway chains and signs. Someone who controls the application can omit or invent declared events, not change what is chained.
- Nothing leaves in clear but the labels listed above. Class names and tool names chosen by the developer are recorded as they are.

## Alternatives

- **OpenTelemetry** (OpenInference, MLflow): works through the gateway's receiver, with more packages and the content in clear in the spans.
- **`undenia-gateway` as `api_base`**: it signs what it observes itself, and can be combined with the connector, which adds the tools and the program.

## Open questions

- Retrievers and embedders: SPEC §6 has no kind for them.
- Compilation by an optimizer makes thousands of calls; a marker for them would help to tell them from production.
