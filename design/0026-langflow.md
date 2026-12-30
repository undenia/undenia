# 0026 — Langflow: gateway proxies and the Phoenix tracer

- Status: Accepted
- Authors: The Undenia Authors
- Discussion: #73 (connector roadmap RFC #19); depends on the OpenTelemetry receiver (#51, design 0002)

## Summary

Langflow needs no Undenia package. A team points three things it already configures at `undenia-gateway`: the **model provider** (Langflow's OpenAI provider: base URL and key), so every model call of every flow goes through the gateway's LLM proxy; the **MCP servers** (Settings → MCP Servers: URL and bearer header), so every MCP tool call goes through the gateway's MCP proxy; and Langflow's built-in **Arize Phoenix tracer** (four environment variables), whose OpenInference spans reach the gateway's OpenTelemetry receiver and record what the proxies cannot see: Langflow's built-in tools (calculator, URL, API request...), custom components used as tools, and each run's model calls as Langflow saw them. The first two produce **observed** evidence, signed by construction; the third **declared** events, with content hashed at reception. This design records what was tested against real Langflow releases running headless (`langflow run --backend-only`) with a fake provider and a fake MCP server, settles the questions of #73, and lists the gaps.

## Motivation

Teams building visual agents in Langflow want to prove afterwards what their flows did, on whose behalf, with which inputs and outputs, without changing how they build flows. Langflow already exposes the three seams: a provider base URL, MCP servers by URL, and a tracing service with eight backends. What was missing is a tested setup, the guarantee that it never breaks or slows a flow, and the list of what each seam records.

## Design

### Settled questions (#73)

| Question | Answer |
| --- | --- |
| Releases | Latest **1.14.1** (15 December 2026); oldest supported **1.13.3** (17 November 2026), the first release whose Phoenix tracer gives each run its own LangChain callback bound to the run's tracer provider (langflow-ai/langflow#15555). Before it, the tracer instruments LangChain process-wide once per run and uninstruments it at the end of each run, so concurrent flows lose or misroute their model and tool spans. Supported range `langflow>=1.13.3,<2`, Python 3.11 to 3.14 (Langflow's own range). The gateway and MCP proxies work with older releases too; only the tracer part needs 1.13.3. |
| Do maintainers accept new tracers? | **Yes, as pull requests to Langflow.** The tracer list is fixed in `langflow/services/tracing/service.py` (`start_tracers` calls one initializer per backend; there is no entry point or plugin hook), and it has grown through vendor contributions: LangSmith, LangWatch, Langfuse, Arize Phoenix, Opik, Traceloop, Openlayer, plus Langflow's native tracer. Each has an "integrations" page in Langflow's docs. An `UndeniaTracer` is therefore an upstream pull request, which this repository cannot open (phase 4, for a maintainer). It is **not needed** for the evidence: the Phoenix tracer already emits every span such a tracer would map, the receiver maps OpenInference, and the proxies record model and MCP calls with stronger (observed) evidence. See [Alternatives](#alternatives) for when it would be worth it. |
| Tool calls that are not MCP calls | Declared as `mcp.call` / `mcp.result` with `server = <service.name>:local`, as the receiver does for every OpenInference `TOOL` span (design 0002, design 0012): Langflow's calculator is `evaluate_expression` on `langflow-accounting:local`. No new kind is needed, so no SPEC change. MCP tools appear twice: observed by the MCP proxy (`server = <name>`) and declared by the tracer (`server = <service>:local`). |
| Agent identity | The **gateway token**: every event, observed or declared, is attributed to the token's agent. One token per Langflow deployment (or per team) is the setup; per-flow identity needs per-flow tokens (global variables of different Langflow users, or one Langflow per team). The flow's name is only on the run span (`langflow.flow_name`), which the receiver does not read, so `declared_agent_id` is the service name (gap 2). |

### What leaves Langflow, and where

| Seam | Setup | What the gateway records | Kind of evidence |
| --- | --- | --- | --- |
| OpenAI provider (Agent, Language Model and other components that pick a model from the provider list; tested) and the OpenAI component's own "OpenAI API Base" field (same proxy, not tested here) | `OPENAI_BASE_URL=<gateway>/openai/v1`, `OPENAI_API_KEY=<gateway token>` (environment, or Settings → Model Providers) | `llm.request` / `llm.response` for every model call, streamed or not, failed ones with the provider's status | observed, signed |
| MCP servers (MCP Tools component, agents' MCP tools) | URL `<gateway>/mcp/<name>`, header `Authorization: Bearer <token>` (Settings → MCP Servers, or `examples/configure.py`) | `mcp.call` / `mcp.result` with policy (allow, deny, approval), `tool_error` for a failing tool | observed, signed |
| Phoenix tracer | `PHOENIX_COLLECTOR_ENDPOINT=<gateway>/v1/otlp/traces#`, `PHOENIX_API_KEY=<token>`, `ARIZE_PHOENIX_BATCH=true`, `OTEL_SERVICE_NAME=<deployment>` | `llm.*` per LangChain model call (provider, model, tokens, finish reason, hashes); `mcp.*` per tool call, built-in and MCP, on `<service>:local`; errors with the exception type | declared, content hashed at reception |

Other providers (Anthropic, Google, Ollama...) are configured the same way where Langflow offers a base URL; this design tests OpenAI, the one every Langflow install has, and the gateway's Anthropic and generic routes are covered by its own tests.

### Captured spans (fixtures)

`fixtures/capture.py` starts the installed Langflow headless with its Phoenix tracer pointed at a capture server (default simple processor: one request per span), the OpenAI provider at `e2e/fake_provider.py` and the `records` MCP server at `e2e/fake_mcp.py`, and runs the five cases of `e2e/cases.py` through Langflow's public API (`POST /api/v1/run/<flow>`): a model call (Language Model component), a streamed model call (same flow, `?stream=true`, so the model call streams), a failed model call (provider answers 400), an agent calling an MCP tool and then the built-in calculator, and an agent whose MCP tool fails. The 64 requests are scrubbed with the receiver harness's scrubber into `tests/fixtures/langflow-1.14.1/`.

| Span | Attributes the receiver reads | Notes |
| --- | --- | --- |
| LangChain model call (`ChatOpenAI`, `Language Model`), kind `LLM` | `llm.provider` / `llm.system` (`openai`), `llm.model_name`, `llm.token_count.*`, `llm.finish_reason`; content in `input.value`, `llm.input_messages.*`, `llm.invocation_parameters`, `output.value`, `llm.output_messages.*` | streamed call identical (tokens included); failed call: status ERROR, `exception` event, an empty generation as output |
| LangChain tool call, kind `TOOL` | `tool.name`, content in `input.value` / `output.value` | no `tool_call.id`: `call_id` is the span id; failed MCP tool: status ERROR, `ValueError`, no output |
| Langflow component run (`Agent (AgentComponent-…)`, `Chat Input (…)`, `MCP Tools (…)`), with `vertex_id` | kind in lower case: `chain`, `agent`, `llm` | `llm` for the Language Model component (gap 1) |
| run (`Langflow`) | `session.id`, `langflow.flow_name`, `langflow.flow_id`, kind `chain` | context only |

`tests/test_fixtures.py` checks each of these on the capture; `tests/test_gateway.py` replays it through a real gateway and checks every event: twelve model calls (nine LangChain calls, three component runs), five tool calls, `body_sha256` / `args_sha256` / `result_sha256` equal to the hash recomputed from the fixture's attributes with the receiver's documented rule (`tests/spans.py`), errors, tokens, `server = fixture-app:local`, nothing in clear, export intact with both verifiers.

### Findings that shape the setup

1. **The tracer appends `/v1/traces` to its endpoint**, and the receiver listens on `/v1/otlp/traces`. A trailing `#` makes the suffix a URL fragment, which HTTP clients never send: `PHOENIX_COLLECTOR_ENDPOINT=https://gateway/v1/otlp/traces#` reaches exactly `/v1/otlp/traces` (tested: the fake endpoint asserts the path). A receiver alias for `/v1/otlp/v1/traces` would remove the trick (coordinator follow-up). Traceloop's tracer has the same suffix and the same workaround.
2. **Without `ARIZE_PHOENIX_BATCH=true` the tracer exports every span in the flow's path** (simple processor; component spans end in Langflow's tracing worker on the server's event loop). Measured: a receiver answering in 3 s adds more than 3 s to every run, and blocks the event loop meanwhile. With batch export, runs keep their time with the same receiver, with 401, 429, 500 and 503 answers and with the receiver down. The setting also keeps the tracer under the gateway's per-token rate limit (burst 60, 600 per minute, shared with the LLM and MCP proxies): one agent run is about 16 spans, sent one request each without it. The guide makes the setting mandatory.
3. **Langflow checks a new provider key with one model call** (`max_tokens=1`, prompt `test`, a model of Langflow's choosing) to the provider's base URL when the key is stored through the API or the UI. The base URL must be stored first; that call goes through the gateway and is recorded like any other. A key read from Langflow's environment is not checked.
4. **Langflow guards credentialed URLs**: provider and MCP URLs on private or loopback addresses need `LANGFLOW_SSRF_ALLOWED_HOSTS`; a provider key taken from Langflow's environment is only sent to `api.openai.com` or a host in `LANGFLOW_PROVIDER_CREDENTIAL_ALLOWED_HOSTS` (with `http://` in front for a plain-HTTP host, which Langflow otherwise refuses for keys from its environment). The guide lists both; the end-to-end check runs the documented environment over TLS.
5. **Spans still queued when Langflow stops are lost** (the tracer provider is not flushed on shutdown; the batch delay is 5 s by default). The observed events of the proxies are not affected.

### Gaps

1. **Receiver: Langflow's component spans of kind `llm` read as model calls.** Langflow's tracer writes its component spans' OpenInference kind in lower case (`llm`, `agent`, `chain`, `tool`); the receiver upper-cases the kind, so each Language Model component run gives a second `llm.request` / `llm.response` pair with `model = unknown`, whose hashes cover the component's inputs and outputs (API key masked by Langflow). The LangChain span under it carries the real call. Proposed fix (receiver, coordinator follow-up): treat OpenInference spans carrying Langflow's `vertex_id` attribute as context. Until then the duplicates are recognisable (`model = unknown`, `convention = openinference`) and harmless to the chain.
2. **Receiver: no agent name from Langflow spans.** The flow's name and id are only on the run span (`langflow.flow_name`, `langflow.flow_id`), which ends last and usually leaves in a later batch than the calls. Events carry the token's agent and `declared_agent_id = <service.name>`. A receiver rule naming descendants from `langflow.flow_name` would only work within one request; per-flow tokens are the reliable way.
3. **Endpoint suffix** (finding 1): fixed by the `#`, cleaner with a receiver alias.
4. **The validation call** (finding 3) is recorded as a normal model call.
5. **Langflow 1.13.3 and later only for the tracer**; older releases misroute spans of concurrent flows.

### Setup (what the guide documents)

Environment of the Langflow server (`examples/langflow.env`):

```sh
OPENAI_API_KEY=<gateway token>
OPENAI_BASE_URL=https://gateway.example.com/openai/v1
LANGFLOW_PROVIDER_CREDENTIAL_ALLOWED_HOSTS=gateway.example.com
PHOENIX_COLLECTOR_ENDPOINT=https://gateway.example.com/v1/otlp/traces#
PHOENIX_API_KEY=<gateway token>
ARIZE_PHOENIX_BATCH=true
OTEL_SERVICE_NAME=langflow-accounting
```

and the MCP servers, once, in Settings → MCP Servers (URL `https://gateway.example.com/mcp/<name>`, header `Authorization: Bearer <gateway token>`) or with `examples/configure.py --mcp <name>` (which can also store the provider with `--openai`).

### Packaging

No package. `integrations/langflow/` holds the example environment and `configure.py`, the flows and cases, the fixture capture, the tests and the end-to-end check, in a private uv project (`package = false`). Langflow is not in the lock: it pulls about 460 distributions, some under licenses outside the repository's allow list (grandalf: GPL-2.0 or EPL-1.0; UPL-1.0; Unlicense). The tests and CI install it next to the locked environment (`uv pip install langflow==<release>`). No release workflow.

### Trust model

Unchanged. Model and MCP calls are **observed** by the gateway, which holds the provider key and the MCP servers' credentials; Langflow only holds a gateway token. Spans are **declared**: the receiver attributes them to the token, keeps the claimed agent as `declared_agent_id`, writes `via = {service.name}` and never trusts `source` from a client. Langflow (or anyone holding the token) can omit or invent spans; it cannot alter what is chained, and the observed events of the same calls are there to compare. Content travels in clear to the gateway inside TLS and is hashed at reception; teams that refuse that set `otlp.content: reject` (Langflow's tracer has no switch to stop capturing content, so its spans are then refused) and keep the proxies' observed evidence.

### Failure behaviour

- **Proxies**: the gateway is in the call path by design (fail closed: an event that cannot be recorded refuses the call). A gateway outage stops model and MCP calls, as an outage of the provider would. This is the point of the proxies; teams that cannot accept it use the tracer alone (declared evidence only).
- **Tracer**: with batch export, spans leave from the batch processor's thread; a slow (3 s), refusing (401, 429), failing (500, 503) or unreachable receiver never fails or slows a run (`tests/test_failure_isolation.py`, `e2e/run.py` with the receiver down). Exporter errors are logged by OpenTelemetry and counted nowhere in Langflow.

## Security considerations

- Langflow holds a short-lived gateway token, never a provider key or an MCP server credential. Tokens rotate with `undenia-gateway token`; global variables and MCP server configurations are encrypted in Langflow's database.
- The token is sent in `Authorization` headers only, never in a URL (`configure.py` reads it from a file or the environment, never from the command line).
- Content reaches the gateway in clear inside TLS; nothing is stored or logged in clear. Tested: a Hypothesis property test runs a real Langflow agent with generated prompts, answers and tool arguments through a real gateway, and none appears in the export; the end-to-end check does the same with fixed canaries, the system prompt, the MCP tool's result and error, the gateway token and the provider key; the fixture replay checks the placeholders and error messages.
- Exception messages (the failed tool's message holds a canary) are not copied: only the exception type and `error_message_sha256`.
- Fixtures hold only placeholder content (tested: no canary, key, path, host name or `Bearer`).

## Alternatives

- **An upstream `UndeniaTracer`** (`BaseTracer` whose `get_langchain_callback` returns `langchain-undenia`'s handler, plus component spans): hashes in-process, so content never leaves Langflow even inside TLS, and names the flow on every event. Costs a Langflow pull request and its maintenance, and duplicates what the Phoenix tracer and the receiver already do. Deferred: worth proposing (phase 4) if teams require in-process hashing; the design and the `langchain-undenia` mapping (design 0004) are ready for it.
- **Traceloop's tracer** (OpenLLMetry, `TRACELOOP_BASE_URL` / `TRACELOOP_API_KEY`): also mapped by the receiver (tested live: model calls and tool calls, `via = Langflow`). Rejected as the documented path: Langflow initialises it with `disable_batch=True` (every span exported in the flow's path, with no switch), it instruments OpenAI and other SDKs process-wide, and it also exports metrics unless `TRACELOOP_METRICS_ENABLED=false`.
- **Langflow's own OpenTelemetry export** (`OTEL_EXPORTER_OTLP_*`): exports application telemetry only (HTTP requests, flow runs), deliberately without prompts, completions or tool spans. Useful for operations, not evidence.
- **`langchain-undenia` injected without a tracer** (a LangChain configure hook loaded through a custom components path): works only by side effect of an import, breaks silently when Langflow changes how it builds callbacks. Rejected.

## Validation

- Unit and mapping tests on the capture; gateway replay with recomputed hashes and both verifiers; `configure.py` against a fake Langflow API and a real one; live Langflow through the gateway (API setup, five cases, Hypothesis property test); failure isolation with batch and simple export; coverage 91 % of the setup code (example, flows, cases, Langflow driver). ruff, mypy strict clean.
- `e2e/run.py`: the documented environment over TLS (model calls through the LLM proxy, MCP through the MCP proxy, spans to the receiver), MCP server registered by `configure.py`, then a second Langflow with the receiver unreachable; export verified with `undenia-verify` and `undenia-verify-py`. Run locally with Langflow 1.14.1 and 1.13.3.
- CI `integrations-langflow.yml`: lowest (1.13.3), locked (1.14.1) and latest Langflow; end-to-end on all three; weekly re-capture of the latest release compared with the committed attribute sets; an issue opened when the weekly run fails.

## Open questions

- Gap 1 receiver fix: treat spans with `vertex_id` as context (preferred), or keep the component pairs?
- Should the receiver accept `/v1/otlp/v1/traces` as an alias, so that tracers that append `/v1/traces` need no `#`?
- Phase 4 (a discussion with Langflow's maintainers, a link in their observability docs, and possibly an `UndeniaTracer` pull request) is for a maintainer.
