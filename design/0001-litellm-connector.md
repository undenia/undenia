# 0001 — LiteLLM connector

- Status: Draft
- Authors: The Undenia Authors
- Discussion: #43 (parent user story #42)

## Summary

`undenia-litellm` is a Python package that plugs into [LiteLLM](https://github.com/BerriAI/litellm), through its callback interface (`CustomLogger`), and turns every model call and every MCP tool call that LiteLLM handles into Undenia **declared** events: `llm.request` / `llm.response` and `mcp.call` / `mcp.result` (SPEC §6). The events go to the local sensor or to the gateway through the existing Python SDK `Client`, which hashes every body before it leaves the process. LiteLLM becomes a witness. It never signs anything.

## Motivation

Many teams route all their model traffic through a LiteLLM proxy (virtual keys, budgets, fallbacks). One connector there records the calls of every agent behind it, whatever framework the agent uses, without touching agent code. It is the first connector chosen in RFC #19.

## Design

### Trust model

- LiteLLM, like any SDK caller, **declares**. Its events are chained and signed by the sensor or the gateway that receives them, and stay marked as declared (`"type": "declared"` on the wire, SDK name in `sdk`). They are cross-checked with what the sensor observes, never trusted on their own.
- Someone who controls the LiteLLM host can omit calls or invent declared events. They cannot change or remove events already chained: the chain and the checkpoints are produced elsewhere.
- Teams that need evidence that is signed by construction keep `undenia-gateway` on the path (`agent → LiteLLM → undenia-gateway → provider`): the gateway records what really left for the provider, with its own key, and the connector adds who asked (virtual key, team). The documentation says this in plain words.

### Hooks

| LiteLLM hook | Use |
| --- | --- |
| `log_success_event` / `async_log_success_event` | One `llm.request` + `llm.response` pair (or `mcp.call` + `mcp.result`) per logical call, built from `kwargs["standard_logging_object"]` |
| `log_failure_event` / `async_log_failure_event` | Same pair, the response carrying `error` (class name) and `error_code` only |
| `async_pre_call_hook` | Strict mode only (#46): `llm.request` before the call, refusal if it cannot be recorded |

Both events of a pair are emitted at the end of the call, so the `time` of the declared envelope is the time LiteLLM reported the call. The real start and end are carried in `data.started_at` and `data.ended_at` (SPEC §3 time format). A call id already seen is skipped, so a call reported by both the sync and the async hook is recorded once. Streaming chunks (`log_stream_event`) are ignored: the success hook receives the assembled response.

Retries and fallbacks: one pair per logical call. `data.trace_id` links calls of one request; per-attempt evidence can be added later with the deployment hooks if users ask for it.

### Mapping

| Undenia `data` member | Source |
| --- | --- |
| `provider` | `custom_llm_provider` of the payload, else of the call's `litellm_params`, else `"unknown"` |
| `model` | `model` (the model sent to the provider) |
| `request_id` | LiteLLM's call id: payload `litellm_call_id`, else `kwargs["litellm_call_id"]`, else payload `id`. The payload `id` is often the provider's response id, which a provider or a cache can repeat. |
| `response_id` | payload `id`, when it differs from `request_id` |
| `body_sha256` (request) | SHA-256 of the JCS form of the request input: `kwargs["input"]`, else `kwargs["prompt"]`, else `kwargs["messages"]`, else the payload `messages`. `input` and `prompt` come first because LiteLLM also fills `messages` from them for embeddings, text completions and the Responses API. The original kwargs are preferred because the payload copy may already be redacted when LiteLLM's `turn_off_message_logging` is on. |
| `body_sha256` (response) | SHA-256 of the JCS form of the response object as JSON (`model_dump(mode="json")` for LiteLLM objects), else the payload `response`; empty bytes on failure |
| `tokens_in`, `tokens_out` | `prompt_tokens`, `completion_tokens` |
| `call_type`, `stream`, `cache_hit`, `model_group`, `trace_id` | same names in the payload, when present |
| `api_host` | host of `api_base` only: path and query can hold keys |
| `started_at`, `ended_at` | `startTime`, `endTime` |
| `error`, `error_code` | `error_information.error_class` (else the exception class), `error_information.error_code`. Never `error_message` or `traceback`: they may quote user content. |
| `via` | `{"name": "litellm", "version": <litellm version>}`. Not `source`: the sensor and the gateway reserve that member and set it to `"declared"`. |

MCP tool calls (`call_type` `call_mcp_tool`, or `metadata.mcp_tool_call_metadata` present):

| Undenia `data` member | Source |
| --- | --- |
| `server` | `mcp_server_name`, else the part of `namespaced_tool_name` before the first `-` or `/`, else `"unknown"` |
| `tool` | `name` |
| `call_id` | LiteLLM's call id, as `request_id` above |
| `args_sha256` | SHA-256 of the JCS form of `arguments` |
| `result_sha256` | SHA-256 of the JCS form of `result`; when LiteLLM gives no result, `result_missing: true` is added and the hash is that of empty bytes |

Nothing else from the payload is copied. In particular never `messages`, `response`, `model_parameters`, `hidden_params`, `metadata` as a whole, headers, `requester_ip_address`, `user_agent`, emails or the virtual key.

### Agent identity

The sensor and the gateway never trust the agent an SDK names: they attribute each declared event to the process that sent it (sensor) or to the agent of the gateway token (gateway), and keep the claimed agent id as `data.declared_agent_id`. On a shared proxy, every event is therefore attributed to the LiteLLM proxy itself, and the agent behind it (virtual key, team) is recorded as a claim of the proxy in `declared_agent_id`. This is the right reading: the proxy is the witness and vouches for which key made the call.

The claimed `agent.id` is chosen from an ordered list of sources, first non-empty wins; `agent.name` is the same value unless a better label exists (the key alias):

| Source name | Payload field |
| --- | --- |
| `key_alias` | `metadata.user_api_key_alias` |
| `team_alias` | `metadata.user_api_key_team_alias` |
| `team_id` | `metadata.user_api_key_team_id` |
| `user_id` | `metadata.user_api_key_user_id`, except LiteLLM's placeholder `default_user_id` (master key) |
| `end_user` | `end_user` |
| `key_hash` | `metadata.user_api_key_hash` (opt-in: a stable pseudonym, still personal data under the GDPR) |
| `request_metadata` | `metadata.requester_metadata.undenia_agent_id`, or `undenia_agent_id` in the call's `metadata` (opt-in: chosen by the caller, so it must not be trusted on a shared proxy) |

Default order: `key_alias`, `team_alias`, `user_id`, `end_user`, then the configured default agent id (`litellm` if not set). Values are cut to the SPEC limits (256 bytes for the id, 1,024 for the name).

One SDK `Client` is kept per agent id, at most 256; the least recently used one is flushed and closed in a background thread when the limit is reached.

### Failure behaviour

Default mode is the SDK's: `emit` only enqueues; the queue is bounded; a full queue drops the newest event and counts it; nothing raised inside the connector reaches LiteLLM (errors go to `on_error` and to the counters). The number of events the process could not send is chained in each following event as `connector_dropped`. A connector-specific kind would have been clearer, but the sensor and the gateway accept only `llm.*`, `mcp.*` and `approval.*` from SDKs.

Strict mode (#46, proxy only) is the only way to make a call depend on Undenia. `async_pre_call_hook` declares `llm.request` before LiteLLM routes the call, with `declared_before_call: true`, using the SDK's `Client.send_now()` (one attempt, no queue). If the transport does not accept it within `strict_timeout` (default 2 s), the hook raises HTTP 503 and the call never reaches the provider. The hook makes sure the request carries a `litellm_call_id`, so the response declared after the call has the same `request_id`, and the logger skips the request it already declared. At that point LiteLLM has not chosen a deployment yet, so the early request names the model group, and the provider is `litellm-proxy`. The response carries the real model and provider. MCP tool calls and SDK calls have no hook that can refuse them, so they stay recorded after the fact.

### Packaging

- Distribution `undenia-litellm`, module `undenia_litellm`, in `integrations/litellm/`, Apache-2.0, Python ≥ 3.11 (Python 3.10 reached its end of life in October 2026, and several dependencies of LiteLLM no longer ship fixes for it). It keeps the core SDK at one runtime dependency.
- Dependencies: `undenia` and `litellm>=1.100,!=1.107.0,<2`. Version 1.107.0 is excluded because it was the compromised release of 21 October 2026. CI tests the lowest and the latest allowed versions, and a weekly job catches new LiteLLM releases (#47).
- Proxy configuration: `litellm_settings: callbacks: undenia_litellm.proxy_handler_instance`. The instance is configured from environment variables (`UNDENIA_ENDPOINT`, `UNDENIA_TOKEN`, `UNDENIA_LITELLM_AGENT_FROM`, `UNDENIA_LITELLM_DEFAULT_AGENT`).

## Security considerations

- No new signer and no change to the format: the connector uses existing declared kinds. Only the sensor or the gateway sign.
- Confidentiality: bodies, arguments and results are hashed in the LiteLLM process. A test asserts that no string from the request, the response, the arguments or the result appears in any emitted event.
- Hashes of short or guessable content (a yes/no answer) can be brute-forced. This is already true of every declared event, and the bodies themselves are only stored by the gateway, encrypted. The documentation repeats it.
- Identity: on a shared proxy, only identities set by LiteLLM's own authentication (virtual key, team, user) are used by default. A caller-chosen agent id is opt-in.
- Supply chain: LiteLLM had a compromised release (1.107.0). The connector excludes it, CI installs from a lock file with hashes, and the connector reads nothing from LiteLLM beyond the logging payload and the kwargs of the call.

## Alternatives

- **OpenTelemetry**: LiteLLM can export OTel spans, and an OTel receiver is on the roadmap. It would give less control over what leaves the process (spans may carry prompts) and no strict mode. Kept for a later, generic receiver.
- **Generic HTTP callback (`generic_api`)**: no code to ship, but the full payload, prompts included, would leave LiteLLM in clear.
- **Code inside LiteLLM's repository**: larger reach, but we would not control releases; a documentation page in LiteLLM pointing to our package is asked for instead (#49).

## Validation

`integrations/litellm/e2e/run.py` runs the whole chain on loopback: a fake OpenAI provider, `undenia-gateway` in front of it, a real LiteLLM proxy routing to the gateway with this connector declaring to the same gateway. The gateway's export verifies as intact with `undenia-verify` and `undenia-verify-py`; it holds the gateway's observed `llm.*` events and the connector's declared pairs, attributed to the proxy's gateway token, with the end user as `declared_agent_id`; no prompt, answer, provider key, master key or token appears in it.

## Open questions

- Should failed attempts during retries be recorded too (`logs_every_failed_attempt`)?
- Should the request hash use the payload messages when LiteLLM's redaction is off, to match what LiteLLM stores in its own logs?
