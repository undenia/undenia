# 0013 — Agent interaction kinds: handoffs, guardrails, retrievals, A2A

- Status: Draft
- Authors: The Undenia Authors
- Discussion: user story #114; open questions of designs [0004](0004-langchain-connector.md) (retrievers) and [0006](0006-openai-agents-connector.md) (handoffs, guardrails), of designs 0005 (CrewAI, #97) and 0014 (LlamaIndex, #132), still in review, and RFC #19 (connectors). Depends on [0012](0012-tool-kinds.md) for the mechanism.

## Summary

Multi-agent systems make decisions that the current kinds do not capture:

- one agent hands the conversation to another;
- an automated guardrail lets an input through or stops it;
- a retriever picks the documents the model will read;
- an agent calls a remote agent over the A2A protocol.

This design looks at each one in the real APIs of LangGraph, the OpenAI Agents SDK, CrewAI, LlamaIndex, LangChain and the A2A specification, and proposes a decision per kind:

| Candidate | Decision | Why, in one line |
| --- | --- | --- |
| `agent.handoff` | **Add** | Every framework has it. Today it is either invisible or a member on the next event, and lost when no event follows. |
| `guardrail.checked` | **Add** | Says which automated check let something through or stopped it. Today only a triggered OpenAI guardrail is recorded, as a pseudo-approval. |
| `retrieval.query` / `retrieval.result` | **Add** | Answers "which documents influenced this answer", with per-document hashes. A single `result_sha256` cannot answer it. |
| `a2a.call` / `a2a.result` | **Defer** | A2A 1.0 interactions are long-lived tasks with streaming and push notifications, and a declared call/result pair fits them badly. The strong option is for `undenia-gateway` to observe A2A traffic, as it does for MCP. In the meantime, an A2A delegation is an `agent.handoff` with `mode: "remote"`. |
| agent / crew / task lifecycle (`agent.started`, ...) | **Drop** | Noise. The same facts can be derived from the events of the run and from `declared_agent_id`. |
| memory writes (CrewAI `MemorySave*`) | **Defer** | Real, but rare in the connectors' hosts so far. Memory **reads** are retrievals (`data_source: "memory"`). |

All new kinds are **declared**, and use the mechanism of design 0012 unchanged:

- each kind is added by exact name to the sensor's and the gateway's allow-lists;
- the receivers list them in their declared-kind discovery (`hello` line, `GET /v1/declared`), and SDKs never send a kind their receiver does not list;
- content leaves the process only as SHA-256 (`content_sha256`);
- the producer is named in `via`, and never in `source`;
- the claimed agent is kept as `data.declared_agent_id`.

The format version stays `v: 1` (SPEC §10), and verifiers need no change.

## Motivation

The log should answer three questions that come up in every review of a multi-agent incident:

1. **Who was in charge when it happened?** In a swarm or supervisor graph, the agent that ran a tool is one of several, chosen by the previous agent. The sensor and the gateway attribute events to a process or a token, and every agent of a LangGraph graph shares both. `declared_agent_id` names the agent on each event, but nothing records the **decision** to change agent: who handed off to whom, and when.
2. **Which checks ran, and what did they decide?** Guardrails are the controls an organisation points to when it says that its agent "cannot" do something (EU AI Act Art. 9 and 14, ISO/IEC 42001 controls). A log that only shows the checks that **failed** cannot prove that the check ran on the inputs that went through.
3. **What did the agent read?** For document agents (contracts, filings, policies), what the retriever returned matters as much as what the model answered. Today a retrieval is either invisible (LangChain and LlamaIndex retrievers have callbacks, but nothing is recorded) or folded into one tool `result_sha256`, which proves that the result was this exact list but cannot say which documents it held.

What connectors do today:

| Connector | Handoffs | Guardrails | Retrievals |
| --- | --- | --- | --- |
| OpenAI Agents SDK (0006) | `handoff_from` / `handoff_to` added to the next pair of events of the trace | names in `guardrails` / `guardrail_triggered` on the next pair; a triggered one is also `approval.decided` (`approver: "guardrail:<name>"`, `decision: "denied"`, `automated: true`) | n/a (hosted file search is inside the response) |
| LangChain / LangGraph (0004) | the handoff tool's `mcp.call` (`transfer_to_<agent>`, `langchain:local`) | — (middleware is not visible to callbacks) | not recorded (open question) |
| CrewAI (#97) | the delegation tool's `mcp.call` (`Delegate work to coworker`) | not recorded | not recorded |
| LlamaIndex (#132) | the `handoff` tool's `mcp.call` | — | not recorded (open question) |

## Design

### Common rules for every new kind

- **Declared, attributed, hashed.** These events are reported by SDKs. The sensor or the gateway chains and signs them, attributes them to the sending process or token, keeps the claimed agent as `data.declared_agent_id`, and sets `source: "declared"`. Connectors write `via: {"name", "version"}` and never `source`. Prompts, documents, guardrail inputs and outputs, and handoff payloads leave the process only as `content_sha256`, with the `*_form` member of 0012 (`text`, `json`, `bytes`).
- **Labels, not messages.** Free-text members (names, reasons, errors) are at most 256 bytes and are taken from configuration (agent names, guardrail names, retriever class names), never from model output or user input.
- **Links.** `call_id` ties together the events of one operation. `parent_call_id` (optional) points to the `tool.call` or `llm.request` the operation ran inside. For example, a handoff made through a `transfer_to_x` tool points to that tool's `call_id`, and a retriever wrapped as a tool points to its tool call.
- **Exact allow-list entries** in `sensor/core/src/sdk.rs` and `gateway/src/declared.rs`, listed by discovery (0012 §5, §7).
- **Fallback when the receiver does not list the kind.** Unlike `tool.*`, these kinds have no legacy twin, so nothing is rewritten into another kind. A connector keeps its current behaviour (members on the next event, the handoff tool's `mcp.*` pair, `approval.decided` for a triggered guardrail) and counts what it could not send in `kinds_unsupported` on the client's stats.

### `agent.handoff` — add

**What the frameworks do.**

- **OpenAI Agents SDK** (Python 0.29, JS equivalent): `handoff()` builds a `Handoff`, exposed to the model as a tool named `transfer_to_<agent_name>` by default (`tool_name_override`, `on_handoff`, `input_type`, `input_filter`, `is_enabled`, `nest_handoff_history`). The run records a `HandoffSpanData(from_agent, to_agent)` span and a `HandoffOutputItem(source_agent, target_agent)`. Control moves to the target agent, and it does not come back.
- **LangGraph** (`langgraph-swarm` 0.1, `langgraph-supervisor` 0.0.31): `create_handoff_tool(agent_name=…)` makes a tool `transfer_to_<agent>` whose result is `Command(goto=agent_name, graph=Command.PARENT, update={"messages": […], "active_agent": agent_name})`. The tool carries `metadata["__handoff_destination"] = agent_name`. The supervisor also writes a handoff **back** (`__is_handoff_back` in the message metadata) when a worker returns control.
- **CrewAI** (1.x): delegation is a tool, `Delegate work to coworker` (arguments `task`, `context`, `coworker`) or `Ask question to coworker`. The coworker runs and its answer comes back as the tool result: control returns to the delegating agent.
- **LlamaIndex** (`AgentWorkflow`, core 0.14): a `handoff(ctx, to_agent, reason)` tool sets `next_agent` in the workflow store. A refused handoff (unknown agent, not in `can_handoff_to`) returns a string and raises nothing.
- **Google ADK** (#131): `transfer_to_agent` and `AgentTool` (agent as a tool).

So two shapes exist: **transfer** (control moves, as in OpenAI, swarm, LlamaIndex and ADK `transfer_to_agent`) and **delegate** (call and return, as in CrewAI, agents as tools, supervisor workers). A remote delegation over A2A is a third, `remote`.

**Event.** One event, declared when the framework commits the handoff (OpenAI span end, LangGraph `Command` returned, LlamaIndex `next_agent` set, CrewAI delegation tool start):

| Member | Presence | Rule |
| --- | --- | --- |
| `from_agent` | MUST | The agent handing off (≤ 256 bytes). Also the event's claimed agent (`declared_agent_id`). |
| `to_agent` | MUST | The agent receiving control or the task (≤ 256 bytes), as named in the host's configuration. |
| `mode` | MUST | `transfer`, `delegate`, `return` (control comes back: supervisor handoff back, end of a CrewAI delegation) or `remote` (A2A, see below). |
| `call_id` | MUST | Identifies the handoff. For `delegate`, the matching `return` carries the same `call_id`. |
| `parent_call_id` | SHOULD | The `call_id` of the `tool.call` that carried the handoff (`transfer_to_x`, `Delegate work to coworker`), when there is one. |
| `input_sha256` | MAY | Hash of what was passed to the receiving agent: the filtered history (`HandoffInputData` after `input_filter`), the CrewAI `task` + `context`, the LlamaIndex `reason`. |
| `accepted` | MAY | `false` when the host refused the handoff (LlamaIndex unknown agent, `is_enabled` false). |

Fields are only names and hashes. `to_agent` is a **claim**: the receiving agent runs in the same process (or behind the same token), and nothing in Undenia authenticates it separately. The event records the decision to hand off, not proof of who the receiver is.

**Example (OpenAI Agents SDK, triage → billing):**

```json
{"kind": "agent.handoff", "data": {"from_agent": "Triage", "to_agent": "Billing", "mode": "transfer",
  "call_id": "span_5f2c…", "parent_call_id": "span_5f2b…", "input_sha256": "<43 chars>", "input_form": "json",
  "trace_id": "trace_…", "via": {"name": "openai-agents", "version": "0.29.0"}}}
```

**Value / cost.** It is cheap (one small event per handoff, no content), every framework exposes it, and it removes the "members on the next event" workaround of 0006, which loses the handoff when the run stops right after it. **Add.**

### `guardrail.checked` — add

**What the frameworks do.**

- **OpenAI Agents SDK**:
  - input guardrails (`@input_guardrail`, `run_in_parallel` default `True`) and output guardrails (`@output_guardrail`) return `GuardrailFunctionOutput(output_info, tripwire_triggered)`. A triggered one raises `InputGuardrailTripwireTriggered` / `OutputGuardrailTripwireTriggered`.
  - tool guardrails (`@tool_input_guardrail`, `@tool_output_guardrail`) return `ToolGuardrailFunctionOutput` with a behaviour `allow`, `reject_content` (the tool is skipped and a message goes to the model) or `raise_exception`.
  - every one runs in a `GuardrailSpanData(name, triggered)` span. Tool guardrails are named `Tool input (<name>)` / `Tool output (<name>)`.
- **CrewAI** task guardrails: `LLMGuardrailStartedEvent` (`guardrail_type`: `function`, `llm`, `hallucination`, `decision`; `guardrail_name`; `retry_count`) and `LLMGuardrailCompletedEvent` (`success`, `result`, `error`, `retry_count`). A failure re-runs the task up to `guardrail_max_retries`. Warning: the started event's `guardrail` member holds the guardrail's **source code** (`inspect.getsource`) or its description. A connector must never copy it; `guardrail_name` and `guardrail_type` are enough.
- **LangChain 1.x** agent middleware: `PIIMiddleware(strategy="block" | "redact" | "mask" | "hash")`, `ToolCallLimitMiddleware(exit_behavior="continue" | "error" | "end")`. Middleware decisions do not go through callbacks, so the 0004 handler cannot see them. Recording them needs an Undenia middleware (a follow-up of the LangChain connector). `HumanInTheLoopMiddleware` decisions (`approve`, `edit`, `reject`, `respond`) are human approvals, which belong in `approval.*`.

**Event.** One event per check, declared when the check ends:

| Member | Presence | Rule |
| --- | --- | --- |
| `guardrail` | MUST | The guardrail's name from configuration (≤ 256 bytes). |
| `stage` | MUST | `input`, `output`, `tool_input`, `tool_output`, `task_output`, or another short label. |
| `decision` | MUST | `allowed`, `blocked` (the run or the action stopped), `rejected` (the action was replaced, the run goes on: `reject_content`, PII `redact`/`mask`), `retry` (CrewAI re-runs the task) or `error` (the check itself failed). |
| `call_id` | MUST | Identifies the check. |
| `target_call_id` | SHOULD | The `tool.call`, `llm.request` or `agent.handoff` that was checked, when known. |
| `guardrail_type` | MAY | `function`, `llm`, `moderation`, `pii`, `hallucination`, `decision`, ... (≤ 64 bytes, open set). |
| `subject_sha256` | MAY | Hash of what was checked (the input, the output, the tool arguments). |
| `info_sha256` | MAY | Hash of the guardrail's own output (`output_info`, CrewAI `result`). |
| `retry_count` | MAY | Integer. |
| `error` | MAY | Label only, as in 0012. |

**Relation to `approval.*`.** `approval.*` stays for decisions made by a person or by a policy engine that waits for one (the gateway's `require_approval`, OpenCode's permission prompt, LangChain's human-in-the-loop). `guardrail.checked` is for automated checks. Once a receiver lists `guardrail.checked`, the OpenAI Agents connector stops writing `approval.decided` for triggered guardrails (0006). On older receivers it keeps doing so.

**Volume.** Guardrails run on every turn. One small event per check costs about as much as one `tool.result`. Connectors may offer `guardrails="triggered"` to record only non-`allowed` decisions, but the default records every check, since proving that a check ran is the point.

**Example (CrewAI task guardrail that sends the task back once, then passes):**

```json
{"kind": "guardrail.checked", "data": {"guardrail": "validate_summary", "guardrail_type": "function", "stage": "task_output",
  "decision": "retry", "retry_count": 0, "call_id": "…", "subject_sha256": "<43 chars>", "info_sha256": "<43 chars>",
  "task_id": "…", "via": {"name": "crewai", "version": "1.15.54"}}}
{"kind": "guardrail.checked", "data": {"guardrail": "validate_summary", "guardrail_type": "function", "stage": "task_output",
  "decision": "allowed", "retry_count": 1, "call_id": "…", "…": "…"}}
```

**Add.**

### `retrieval.query` / `retrieval.result` — add

**What the frameworks do.**

- **LangChain** (`langchain-core` 1.9): `BaseRetriever` reports `on_retriever_start(serialized, query, *, run_id, parent_run_id, tags, metadata)`, `on_retriever_end(documents: Sequence[Document], *, run_id, parent_run_id)` and `on_retriever_error(error, …)`. A `Document` has `id` (optional), `page_content` and `metadata` (often `source`, a path or URL). Retrievers describe themselves through `ls_retriever_name`, `ls_vector_store_provider`, `ls_embedding_provider` and `ls_embedding_model`.
- **LlamaIndex** (core 0.14): the instrumentation events `RetrievalStartEvent(str_or_query_bundle)` and `RetrievalEndEvent(str_or_query_bundle, nodes: List[NodeWithScore])`. Each `NodeWithScore` has `node.node_id`, `node.ref_doc_id`, a content hash `node.hash` and a float `score`.
- **CrewAI**: knowledge sources emit `KnowledgeRetrievalStartedEvent` and `KnowledgeRetrievalCompletedEvent(query, retrieved_knowledge: str)`. The retrieved knowledge is one concatenated string, with no document ids. Memory emits `MemoryQueryCompletedEvent(query, results, limit, score_threshold, query_time_ms)`.
- **OpenTelemetry GenAI**: `gen_ai.operation.name = "retrieval"` with `gen_ai.data_source.id`, `gen_ai.retrieval.query.text` and `gen_ai.retrieval.documents` (attribute names as in `opentelemetry-semantic-conventions` 0.67b2; the conventions now live in the separate GenAI repository).

**Events.**

`retrieval.query`:

| Member | Presence | Rule |
| --- | --- | --- |
| `retriever` | MUST | The retriever's name (`ls_retriever_name`, class name, knowledge source name; ≤ 256 bytes). |
| `call_id` | MUST | Ties the result to the query (LangChain `run_id`, LlamaIndex span id). |
| `query_sha256` | MUST | Hash of the query (a string, or the JSON of a query bundle). |
| `data_source` | MAY | The index, collection or vector store (`gen_ai.data_source.id`, `ls_vector_store_provider`). Names only, never a connection URL. `memory` for agent memory. |
| `top_k` | MAY | Integer. |
| `parent_call_id` | MAY | The tool call or chain step the retrieval ran in. |

`retrieval.result`:

| Member | Presence | Rule |
| --- | --- | --- |
| `retriever`, `call_id`, `query_sha256` | MUST | As on the query. |
| `documents` | MUST | Array of at most 100 objects, in the order returned: `{"id_sha256", "content_sha256", "score"}`. `id_sha256` is the hash of the document's id (`Document.id`, else `metadata["source"]`; `node_id`; absent when there is none). `content_sha256` is the hash of the text the model will read (`page_content`, node text). `score` is a **string** (SPEC §3: no floats), for example `"0.8731"`, absent when unknown. |
| `document_count` | MUST | Total number of documents returned, even beyond 100. |
| `documents_sha256` | MUST | Hash of the JCS of the full list of `{id_sha256, content_sha256, score}` objects, so that a truncated list still commits to all of them. |
| `is_error`, `error` | MUST / MAY | As in 0012. |

**Why document ids are hashed by default.** "Which documents" is the point of the kind, but ids are often paths or titles (`contracts/acme-nda-2026.pdf`, a customer name) and would put personal or confidential data into signed, undeletable evidence. A hashed id still lets an auditor who holds the corpus prove which document was returned. Recording ids in clear is a connector option (`record_document_ids=True`), off by default, documented as "the ids become part of the evidence and cannot be erased".

**Why not `tool.*`.** Retrievers often run outside any tool (a chain step, a query engine). When they do run as a tool, the tool's single `result_sha256` commits to the whole formatted result but not to the individual documents. The two coexist: a retriever tool produces a `tool.call` / `tool.result` pair and, inside it, a `retrieval.*` pair whose `parent_call_id` is the tool call. CrewAI's knowledge events give one string, so the CrewAI connector can only produce `document_count: 1` with the hash of that string. That is still useful, but weaker; it is stated in its docs.

**Size.** 100 entries of about 150 bytes is about 15 KB, well under the 64 KiB string limit and the 1 MiB event limit (SPEC §3).

**Add.**

### `a2a.call` / `a2a.result` — defer

**What the protocol is.** A2A 1.0.0 (`a2a-protocol.org`; Python `a2a-sdk` 1.4.1, checked):

- the service methods are `SendMessage`, `SendStreamingMessage`, `GetTask`, `ListTasks`, `CancelTask`, `SubscribeToTask`, push notification configuration methods (`Create…`, `Get…`, `List…`, `DeleteTaskPushNotificationConfig`) and `GetExtendedAgentCard`. Version 0.3 used `message/send`, `message/stream` and so on; the SDK still ships a `compat/v0_3` layer;
- a `Task` has `id`, `context_id`, `status` (`state`, `message`, `timestamp`), `artifacts`, `history` and `metadata`. The task states are `WORKING`, `INPUT_REQUIRED`, `AUTH_REQUIRED`, `COMPLETED`, `FAILED`, `CANCELED` and `REJECTED` (each prefixed `TASK_STATE_`);
- a `Message` has `message_id`, `context_id`, `task_id`, `role`, `parts`, `metadata`, `extensions` and `reference_task_ids`;
- an `AgentCard` has `name`, `supported_interfaces` (URL, protocol binding, protocol version), `provider`, `version`, `skills`, `security_schemes` and `signatures` (`AgentCardSignature`: JWS `protected`, `signature`, `header`).
- client libraries expose `ClientCallInterceptor.before(BeforeArgs(input, method, agent_card, context))` / `after(AfterArgs(result, method, agent_card, …))`. Servers implement `AgentExecutor.execute(context, event_queue)` and `cancel`.
- **CrewAI** 1.x already speaks A2A and emits rich events: `A2ADelegationStartedEvent(endpoint, task_description, agent_id, context_id, is_multiturn, turn_number, a2a_agent_name, agent_card, protocol_version, provider, skill_id, …)`, `A2ADelegationCompletedEvent(status, result, error, …)`, `A2AMessageSentEvent`, `A2AResponseReceivedEvent`, and `A2AServerTask{Started,Completed,Failed,Canceled}Event(task_id, context_id, …)`.

**Why defer.** One A2A interaction is a task that can last minutes, stream updates, ask for more input (`INPUT_REQUIRED`), be resumed by another call (`SubscribeToTask`) or finish through a push notification to a third endpoint. A declared `a2a.call` / `a2a.result` pair would either cut this into misleading pairs or need a task state machine in every connector. Also, the two ends of an A2A call are often two organisations, and the valuable evidence is what crossed the boundary. That is best **observed** by `undenia-gateway` as an A2A proxy, the way it observes MCP today (`gateway/src/mcp/`). The events would then be signed by construction and could check the remote agent card's JWS signature. That is a gateway feature with its own design, not a declared kind.

**In the meantime.** A connector that sees an A2A delegation (CrewAI's `A2ADelegation*` events, ADK's remote agents, an a2a-sdk client interceptor) declares an `agent.handoff` with `mode: "remote"`, `to_agent` = the agent card's `name`, and the extras `protocol: "a2a"`, `endpoint_host` (host only, never path, query or credentials), `context_id`, `task_id` and `skill_id`. The final `mode: "return"` carries `task_state` (`completed`, `failed`, …) and `result_sha256`. Nothing in the format has to change later: a future observed `a2a.*` family can sit next to these declared handoffs.

**Defer**, and open a gateway story "A2A proxy (observed)" when a user asks for it.

### Lifecycle events — drop

CrewAI emits `CrewKickoffStarted/Completed`, `TaskStarted/Completed`, `AgentExecutionStarted/Completed`, flow and plan events. LangGraph and LlamaIndex have node and step spans. Recording them would multiply events without answering a question that the existing kinds, `declared_agent_id` and the new kinds above leave open. Connectors may keep correlation members (`task_id`, `crew`, `trace_id`) on their events. **Drop.**

### Memory writes — defer

CrewAI's `MemorySaveStartedEvent` / `MemorySaveCompletedEvent` say what an agent chose to remember, which can matter (a poisoned memory). Only CrewAI exposes it among the current connectors. Memory **reads** are covered by `retrieval.*` with `data_source: "memory"`. **Defer** until a second framework or a user asks.

### SPEC §6 wording proposal (for the accepted kinds)

> | `agent.handoff` | `from_agent`, `to_agent`, `mode` (`transfer`, `delegate`, `return`, `remote`), `call_id` |
> | `guardrail.checked` | `guardrail`, `stage`, `decision` (`allowed`, `blocked`, `rejected`, `retry`, `error`), `call_id` |
> | `retrieval.query` / `retrieval.result` | `retriever`, `call_id`, `query_sha256`; result: `documents` (≤ 100 × `{id_sha256, content_sha256, score}`), `document_count`, `documents_sha256`, `is_error` |
>
> These kinds are declared by SDKs; their names and labels come from the host's configuration, never from model output, and all content is referenced by SHA-256 as for `tool.*`.

Each accepted kind gets its own SPEC change, vector and allow-list entry in its implementation story, so that kinds can ship independently.

### Follow-up stories (after the maintainers' decision)

One story per accepted kind, modelled on #113: SPEC row and vector, allow-list and discovery entry, SDK helper (`client.agent_handoff(...)`, `client.guardrail_checked(...)`, `client.retrieval_query(...)` / `retrieval_result(...)`), then the connectors:

- `agent.handoff`: OpenAI Agents (replaces `handoff_from` / `handoff_to`), LangGraph (handoff tools), CrewAI (delegation), LlamaIndex (`handoff` tool), Google ADK;
- `guardrail.checked`: OpenAI Agents (all guardrails, replaces the `approval.decided` workaround), CrewAI (task guardrails), a LangChain middleware;
- `retrieval.*`: LangChain / LangGraph (retriever callbacks), LlamaIndex (`Retrieval*Event`), CrewAI (knowledge and memory queries), OTLP receiver (`retrieval` operation).

## Security considerations

- **Trust model unchanged.** Every new kind is a claim made by the application, signed by the sensor or the gateway as received. A connector can say that a guardrail ran when it did not. As for every declared event, the evidence proves what the application stated, when, and from which process or token, not that the statement is true. The strong evidence remains what the sensor and the gateway observe.
- **Confidentiality.** Retrieval is where confidential data is densest. Queries, document text and document ids are hashed by default. Clear ids are an explicit opt-in with a warning, because signed evidence cannot be erased (SPEC §6: content is kept out of the chain precisely so that it can be deleted). Guardrail definitions (CrewAI's `getsource`) are never copied.
- **Guessable hashes.** A short query or a known document can be confirmed by hashing candidates. This is the same exposure as `args_sha256` today. For retrieval it is a feature for auditors, who can prove which known document was read.
- **Allow-list growth.** Each kind is added by exact name after review, so the receivers' attack surface grows only by the members they already sanitise.
- **Handoff and A2A identity.** `to_agent` and an A2A agent card name are claims. The deferred gateway A2A proxy would be the place to verify agent card signatures.

## Alternatives

- **Keep the workarounds** (members on the next event, `approval.decided` for guardrails, handoff tools as tool calls). They need no format change, but the evidence is lost when the run stops (often exactly when a guardrail fires), and they overload `approval.*` with automated decisions. Rejected.
- **Use `tool.*` for everything** (handoff tools, guardrails as tools, retrievers as tools). Some of these really are tools. But a tool call cannot say who received control, what a check decided, or which documents were returned without parsing content, which never leaves the process. Kept only as the **carrier** (`parent_call_id`), not as the record.
- **One generic `agent.event` kind with a `type` member.** One allow-list entry, but no schema per type, and readers would have to look inside `data` for the basic meaning. Rejected for the same reason as `declared.*` in 0012.
- **Declared `a2a.*` now**, mapped from CrewAI's events. It would be quick for one framework, but it would define a protocol-specific family from one implementation before the observed option is designed. Rejected for now (deferred).
- **Clear document ids by default.** Better readability, but personal data would sit in undeletable evidence. Rejected; opt-in instead.

## Open questions

- `guardrail.checked` default volume: every check (proposed) or only non-`allowed` decisions?
- Should `retrieval.result` allow more than 100 documents (re-rankers sometimes return 1,000 candidates), or is `documents_sha256` plus the first 100 enough?
- Should `agent.handoff` with `mode: "remote"` require `endpoint_host`, or is the agent card name enough?
- Should memory writes join `retrieval.*` as a `retrieval.stored` kind, or wait for a `memory.*` design?
- For the deferred A2A proxy: should it verify agent card JWS signatures and record the outcome, and against which trust anchors?
