// SPDX-License-Identifier: Apache-2.0

//! One mapping table per span convention. Each table says how to classify a
//! span and which attributes give each event member. Content (messages,
//! prompts, completions, tool arguments and results) is only ever hashed;
//! every attribute not named here is dropped.
//!
//! Conventions, tried in this order on each span:
//!
//! 1. [`VERCEL_AI`]: Vercel AI SDK legacy telemetry (`ai.*`, spans with
//!    `ai.operationId`). The SDK's newer `OpenTelemetry` integration emits
//!    GenAI semantic conventions and falls under [`GEN_AI`].
//! 2. [`OPENINFERENCE`]: OpenInference (`openinference.span.kind`), used by
//!    the Arize instrumentations, smolagents and Agno.
//! 3. [`GEMINI_CLI`]: Gemini CLI's own spans (`gen_ai.agent.name =
//!    "gemini-cli"`), whose operation names (`llm_call`, `tool_call`) and
//!    call id key (`gen_ai.tool.call_id`) are its own. Tried before
//!    [`GEN_AI`], which would detect them too and classify them as context.
//! 4. [`BIFROST`]: [`GEN_AI`] with the attributes Bifrost adds for the
//!    virtual key, the MCP server and a failed tool.
//! 5. [`AGENTGATEWAY`]: [`GEN_AI`] on the spans of the `agentgateway` scope,
//!    with its MCP target and its failed calls.
//! 6. [`GEN_AI`]: OpenTelemetry GenAI semantic conventions, from semconv
//!    1.26 (`gen_ai.system`, prompt and completion events) through 1.37+
//!    (`gen_ai.provider.name`, `gen_ai.input.messages`) and the standalone
//!    `semantic-conventions-genai` releases, plus the flattened
//!    `gen_ai.prompt.N.*` / `gen_ai.completion.N.*` and `llm.request.type`
//!    attributes of OpenLLMetry, and its tool spans
//!    (`traceloop.span.kind = "tool"`).
//!
//! [`CODEX`] (Codex CLI) is not in that list: its tool calls are recognized
//! by a span event (see [`codex_tool_event`]), not by span attributes.

use super::proto::{any_value::Value as V, Span, SpanEvent};
use super::value::Attrs;

/// How a span is used.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Class {
    /// A model call (`llm.request` + `llm.response`), with its operation.
    Llm(String),
    /// A tool call (`mcp.call` + `mcp.result`).
    Tool,
    /// No event of its own (agent invocation, workflow, step...); its agent
    /// attributes name the agent of its descendants.
    Context,
}

/// An attribute key pattern.
#[derive(Clone, Copy, Debug)]
pub enum Pattern {
    /// This exact key.
    Exact(&'static str),
    /// Every key starting with this prefix.
    Prefix(&'static str),
    /// Every key starting with the first and ending with the second string.
    PrefixSuffix(&'static str, &'static str),
}

impl Pattern {
    /// Whether `key` matches.
    pub fn matches(&self, key: &str) -> bool {
        match self {
            Self::Exact(e) => key == *e,
            Self::Prefix(p) => key.starts_with(p),
            Self::PrefixSuffix(p, s) => {
                key.len() >= p.len() + s.len() && key.starts_with(p) && key.ends_with(s)
            }
        }
    }
}

/// Where one piece of content is found.
#[derive(Clone, Copy, Debug)]
pub struct Content {
    /// Span or span-event attributes holding it.
    pub attrs: &'static [Pattern],
    /// Span events whose every attribute is part of it.
    pub events: &'static [&'static str],
}

impl Content {
    /// Whether the attribute `key` belongs to this content.
    pub fn matches(&self, key: &str) -> bool {
        self.attrs.iter().any(|p| p.matches(key))
    }
}

/// A mapping table.
#[derive(Debug)]
pub struct Table {
    /// Value of `data.convention`.
    pub convention: &'static str,
    /// Whether the span follows this convention.
    pub detect: fn(&Attrs<'_>) -> bool,
    /// Class of a span that follows it (`None`: no event, no agent).
    pub classify: fn(&Attrs<'_>) -> Option<Class>,
    /// `provider`.
    pub provider: &'static [&'static str],
    /// `provider` when the span has none of [`Self::provider`].
    pub default_provider: &'static str,
    /// `model` (the model that answered, else the one requested).
    pub model: &'static [&'static str],
    /// `request_model`, kept when it differs from `model`.
    pub request_model: &'static [&'static str],
    /// `tokens_in`.
    pub tokens_in: &'static [&'static str],
    /// `tokens_out`.
    pub tokens_out: &'static [&'static str],
    /// `response_id`.
    pub response_id: &'static [&'static str],
    /// `finish_reasons`.
    pub finish_reasons: &'static [&'static str],
    /// `conversation_id`.
    pub conversation_id: &'static [&'static str],
    /// `declared_agent_id`.
    pub agent_id: &'static [&'static str],
    /// `declared_agent_name`.
    pub agent_name: &'static [&'static str],
    /// Agent name of a span that has none of `agent_id` / `agent_name`
    /// (convention-specific rules, such as OpenInference's `graph.node.id`
    /// on `AGENT` spans).
    pub agent_fallback: fn(&Attrs<'_>) -> Option<String>,
    /// `tool`.
    pub tool_name: &'static [&'static str],
    /// `call_id` (else the span id).
    pub tool_call_id: &'static [&'static str],
    /// `tool_type`.
    pub tool_type: &'static [&'static str],
    /// Hashed into `body_sha256` of `llm.request`.
    pub request: Content,
    /// Hashed into `body_sha256` of `llm.response`.
    pub response: Content,
    /// Hashed into `args_sha256`.
    pub args: Content,
    /// Hashed into `result_sha256`.
    pub result: Content,
    /// Hashed into `args_sha256` of a tool call whose span has none of
    /// [`Self::args`] (an older release of a framework that reports the
    /// call only as messages): never consulted when [`Self::args`] matches,
    /// so the hashes of spans that carry it never change.
    pub args_fallback: Content,
    /// Hashed into `result_sha256` of such a tool call when its span has
    /// none of [`Self::result`] either.
    pub result_fallback: Content,
    /// Attributes marking a model-call span that is one failed attempt of a
    /// call, recorded beside the span of that call (Pydantic AI's fallback
    /// attempts): it is recorded on its own and never makes its parent a
    /// wrapper (see [`super::mapping`]).
    pub attempt_markers: &'static [&'static str],
    /// `server` of a tool call, when the convention names it (else the MCP
    /// server address, else `<service.name>:local`).
    pub tool_server: fn(&Attrs<'_>) -> Option<String>,
    /// Outcome of a tool call reported without an error span status:
    /// `Some(false)` when it failed.
    pub tool_outcome: fn(&Attrs<'_>) -> Option<bool>,
    /// `error` of a model call that failed without an error span status.
    pub llm_error: fn(&Attrs<'_>) -> Option<String>,
    /// The content of its calls only ever comes in log records: a span
    /// without content waits for them (`otlp.logs_wait_ms`) even when its
    /// token has sent no log record yet.
    pub content_in_logs: bool,
}

fn no_agent_fallback(_: &Attrs<'_>) -> Option<String> {
    None
}

fn no_tool_server(_: &Attrs<'_>) -> Option<String> {
    None
}

fn no_tool_outcome(_: &Attrs<'_>) -> Option<bool> {
    None
}

fn no_llm_error(_: &Attrs<'_>) -> Option<String> {
    None
}

/// Name of the agent of a span from scope-specific attributes, for spans
/// that no table names: Pydantic AI 1.0 names its `agent run` span only with
/// `agent_name` (read on spans of the `pydantic-ai` scope only, where the
/// key is known to mean the agent).
pub fn scope_agent_name(scope: Option<&str>, a: &Attrs<'_>) -> Option<String> {
    match scope {
        Some("pydantic-ai") => a.label(&["agent_name"]),
        _ => None,
    }
}

/// Whether `gen_ai.agent.id` is the identifier of a run, new each time, in the
/// spans of this scope (OpenLLMetry's LangChain instrumentation): the agent is
/// then known by its name only.
pub fn agent_id_is_a_run(scope: Option<&str>) -> bool {
    scope == Some("opentelemetry.instrumentation.langchain")
}

/// Tables in the order they are tried.
pub const TABLES: &[&Table] = &[&VERCEL_AI, &OPENINFERENCE, &GEMINI_CLI, &BIFROST, &GEN_AI];

/// The table that applies to a span of `scope`, if any.
pub fn table_for(scope: Option<&str>, attrs: &Attrs<'_>) -> Option<&'static Table> {
    let table = TABLES.iter().copied().find(|t| (t.detect)(attrs))?;
    if scope == Some(AGENTGATEWAY_SCOPE) && std::ptr::eq(table, &GEN_AI) {
        return Some(&AGENTGATEWAY);
    }
    Some(table)
}

/// Whether a span is a `tools/call` request of the MCP Python SDK (2.x), which
/// names the tool in the name of the span and carries no content. The span of
/// a framework that runs the tool says more: it is the one recorded when both
/// are there (see [`super::mapping`]).
pub fn is_bare_mcp_call(scope: Option<&str>, span: &Span, a: &Attrs<'_>) -> bool {
    scope == Some("mcp-python-sdk")
        && span.kind == SPAN_KIND_CLIENT
        && !a.has("gen_ai.tool.name")
        && a.label(&["mcp.method.name"]).as_deref() == Some(MCP_TOOL_CALL)
}

/// Tool named by a span called `... tools/call <tool>` (MCP semantic
/// conventions).
pub fn tool_in_span_name(span: &Span) -> Option<String> {
    let (_, tool) = span.name.split_once(MCP_TOOL_CALL)?;
    let tool = tool.trim();
    (!tool.is_empty()).then(|| super::value::cut(tool, super::value::MAX_LABEL_BYTES).to_owned())
}

/// MCP method of a tool call.
const MCP_TOOL_CALL: &str = "tools/call";

/// `SpanKind` of a client span in OTLP.
const SPAN_KIND_CLIENT: i32 = 3;

// --- OpenTelemetry GenAI semantic conventions ------------------------------

const GEN_AI_INFERENCE: &[&str] = &["chat", "text_completion", "generate_content", "embeddings"];

fn gen_ai_detect(a: &Attrs<'_>) -> bool {
    [
        "gen_ai.operation.name",
        "gen_ai.provider.name",
        "gen_ai.system",
        "llm.request.type",
        "gen_ai.agent.id",
        "gen_ai.agent.name",
        "gen_ai.tool.name",
        "traceloop.span.kind",
    ]
    .iter()
    .any(|k| a.has(k))
}

fn gen_ai_classify(a: &Attrs<'_>) -> Option<Class> {
    if let Some(op) = a.label(&["gen_ai.operation.name"]) {
        if GEN_AI_INFERENCE.contains(&op.as_str()) {
            return Some(Class::Llm(op));
        }
        if op == "execute_tool" {
            return Some(Class::Tool);
        }
        return Some(Class::Context);
    }
    // OpenLLMetry and semconv before `gen_ai.operation.name` (1.26).
    if let Some(t) = a.label(&["llm.request.type"]) {
        let op = match t.as_str() {
            "chat" => "chat",
            "completion" => "text_completion",
            "embedding" => "embeddings",
            _ => return Some(Class::Context),
        };
        return Some(Class::Llm(op.into()));
    }
    if a.has("gen_ai.tool.name") || a.label(&["traceloop.span.kind"]).as_deref() == Some("tool") {
        return Some(Class::Tool);
    }
    if a.has("gen_ai.request.model") || a.has("gen_ai.response.model") {
        return Some(Class::Llm("chat".into()));
    }
    Some(Class::Context)
}

/// OpenTelemetry GenAI semantic conventions (and OpenLLMetry).
pub const GEN_AI: Table = Table {
    convention: "gen_ai",
    detect: gen_ai_detect,
    classify: gen_ai_classify,
    provider: &["gen_ai.provider.name", "gen_ai.system"],
    default_provider: "unknown",
    model: &["gen_ai.response.model", "gen_ai.request.model"],
    request_model: &["gen_ai.request.model"],
    tokens_in: &["gen_ai.usage.input_tokens", "gen_ai.usage.prompt_tokens"],
    tokens_out: &[
        "gen_ai.usage.output_tokens",
        "gen_ai.usage.completion_tokens",
    ],
    response_id: &["gen_ai.response.id"],
    finish_reasons: &["gen_ai.response.finish_reasons"],
    conversation_id: &["gen_ai.conversation.id"],
    agent_id: &["gen_ai.agent.id"],
    agent_name: &["gen_ai.agent.name"],
    agent_fallback: no_agent_fallback,
    // `traceloop.*`: OpenLLMetry's `@tool` functions before 0.56, its MCP
    // instrumentation, and LangChain's tool call id.
    tool_name: &["gen_ai.tool.name", "traceloop.entity.name"],
    tool_call_id: &[
        "gen_ai.tool.call.id",
        "traceloop.association.properties.lc_tool_call_id",
    ],
    tool_type: &["gen_ai.tool.type"],
    request: Content {
        attrs: &[
            Pattern::Exact("gen_ai.input.messages"),
            Pattern::Exact("gen_ai.system_instructions"),
            Pattern::Exact("gen_ai.tool.definitions"),
            Pattern::Exact("gen_ai.prompt"),
            Pattern::Prefix("gen_ai.prompt."),
            Pattern::Prefix("llm.request.functions."),
            Pattern::Exact("gen_ai.embeddings.input"),
        ],
        events: &[
            "gen_ai.content.prompt",
            "gen_ai.system.message",
            "gen_ai.user.message",
            "gen_ai.assistant.message",
            "gen_ai.tool.message",
        ],
    },
    response: Content {
        attrs: &[
            Pattern::Exact("gen_ai.output.messages"),
            Pattern::Exact("gen_ai.completion"),
            Pattern::Prefix("gen_ai.completion."),
        ],
        events: &["gen_ai.content.completion", "gen_ai.choice"],
    },
    // `tool_arguments` and `tool_response`: Pydantic AI's names on its
    // `execute_tool` spans (1.x). Events: Strands Agents (default
    // conventions) puts the tool input in a `gen_ai.tool.message` event and
    // its output in a `gen_ai.choice` event of the `execute_tool` span.
    args: Content {
        attrs: &[
            Pattern::Exact("gen_ai.tool.call.arguments"),
            Pattern::Exact("tool_arguments"),
        ],
        events: &["gen_ai.tool.message"],
    },
    result: Content {
        attrs: &[
            Pattern::Exact("gen_ai.tool.call.result"),
            Pattern::Exact("tool_response"),
        ],
        events: &["gen_ai.choice"],
    },
    // Pydantic AI 2.x: a `model request attempt <model>` child of the
    // `chat` span per failed attempt of a `FallbackModel` (request model,
    // provider, no operation name). Pydantic AI opens it only once the
    // attempt has failed; the `chat` span describes the attempt that
    // answered.
    // Strands Agents (Python before 1.51) with `gen_ai_latest_experimental`
    // reports a tool's input and output only as messages, in
    // `gen_ai.client.inference.operation.details` events of the
    // `execute_tool` span (matched by attribute key, so the event is hashed
    // with only that attribute).
    // OpenLLMetry's `@tool` functions and MCP instrumentation: the input and
    // output of the tool in `traceloop.entity.*`.
    args_fallback: Content {
        attrs: &[
            Pattern::Exact("gen_ai.input.messages"),
            Pattern::Exact("traceloop.entity.input"),
        ],
        events: &[],
    },
    result_fallback: Content {
        attrs: &[
            Pattern::Exact("gen_ai.output.messages"),
            Pattern::Exact("traceloop.entity.output"),
        ],
        events: &[],
    },
    attempt_markers: &["pydantic_ai.model_request.attempt"],
    tool_server: no_tool_server,
    tool_outcome: no_tool_outcome,
    llm_error: no_llm_error,
    content_in_logs: false,
};

// --- OpenInference -----------------------------------------------------------

fn oi_detect(a: &Attrs<'_>) -> bool {
    a.has("openinference.span.kind")
}

fn oi_classify(a: &Attrs<'_>) -> Option<Class> {
    let kind = a.label(&["openinference.span.kind"])?.to_ascii_uppercase();
    Some(match kind.as_str() {
        "LLM" => Class::Llm("chat".into()),
        "EMBEDDING" => Class::Llm("embeddings".into()),
        "TOOL" => Class::Tool,
        _ => Class::Context,
    })
}

/// CrewAI (OpenInference instrumentation) names its `AGENT` spans only with
/// `graph.node.id` (the agent's role). Read on `AGENT` spans only: other
/// spans may carry the id of a graph node that is not an agent.
fn oi_agent_fallback(a: &Attrs<'_>) -> Option<String> {
    let kind = a.label(&["openinference.span.kind"])?;
    if kind.eq_ignore_ascii_case("AGENT") {
        a.label(&["graph.node.id"])
    } else {
        None
    }
}

/// OpenInference semantic conventions.
pub const OPENINFERENCE: Table = Table {
    convention: "openinference",
    detect: oi_detect,
    classify: oi_classify,
    provider: &["llm.provider", "llm.system"],
    default_provider: "unknown",
    model: &["llm.model_name", "embedding.model_name"],
    request_model: &[],
    tokens_in: &["llm.token_count.prompt"],
    tokens_out: &["llm.token_count.completion"],
    response_id: &[],
    finish_reasons: &["llm.finish_reason"],
    conversation_id: &["session.id"],
    agent_id: &[],
    agent_name: &["agent.name"],
    agent_fallback: oi_agent_fallback,
    tool_name: &["tool.name", "tool_call.function.name"],
    tool_call_id: &["tool_call.id"],
    tool_type: &[],
    request: Content {
        attrs: &[
            Pattern::Exact("input.value"),
            Pattern::Prefix("llm.input_messages."),
            Pattern::Prefix("llm.prompts."),
            Pattern::Prefix("llm.prompt_template."),
            Pattern::Prefix("llm.tools."),
            Pattern::Exact("llm.invocation_parameters"),
            Pattern::PrefixSuffix("embedding.embeddings.", ".embedding.text"),
        ],
        events: &[],
    },
    response: Content {
        attrs: &[
            Pattern::Exact("output.value"),
            Pattern::Prefix("llm.output_messages."),
            Pattern::Prefix("llm.function_call"),
            Pattern::PrefixSuffix("embedding.embeddings.", ".embedding.vector"),
        ],
        events: &[],
    },
    args: Content {
        attrs: &[
            Pattern::Exact("input.value"),
            Pattern::Exact("tool_call.function.arguments"),
        ],
        events: &[],
    },
    result: Content {
        attrs: &[Pattern::Exact("output.value")],
        events: &[],
    },
    args_fallback: Content {
        attrs: &[],
        events: &[],
    },
    result_fallback: Content {
        attrs: &[],
        events: &[],
    },
    attempt_markers: &[],
    tool_server: no_tool_server,
    tool_outcome: no_tool_outcome,
    llm_error: no_llm_error,
    content_in_logs: false,
};

// --- Vercel AI SDK (legacy `ai.*` telemetry) ---------------------------------

fn vercel_detect(a: &Attrs<'_>) -> bool {
    a.has("ai.operationId")
}

fn vercel_classify(a: &Attrs<'_>) -> Option<Class> {
    let op = a.label(&["ai.operationId"])?;
    Some(match op.as_str() {
        "ai.generateText.doGenerate"
        | "ai.streamText.doStream"
        | "ai.generateObject.doGenerate"
        | "ai.streamObject.doStream" => Class::Llm("chat".into()),
        "ai.embed.doEmbed" | "ai.embedMany.doEmbed" => Class::Llm("embeddings".into()),
        "ai.toolCall" => Class::Tool,
        _ => Class::Context,
    })
}

/// Vercel AI SDK `ai.*` telemetry.
pub const VERCEL_AI: Table = Table {
    convention: "vercel_ai",
    detect: vercel_detect,
    classify: vercel_classify,
    provider: &["ai.model.provider", "gen_ai.system", "gen_ai.provider.name"],
    default_provider: "unknown",
    model: &["ai.response.model", "gen_ai.response.model", "ai.model.id"],
    request_model: &["ai.model.id", "gen_ai.request.model"],
    tokens_in: &[
        "ai.usage.inputTokens",
        "ai.usage.promptTokens",
        "ai.usage.tokens",
        "gen_ai.usage.input_tokens",
    ],
    tokens_out: &[
        "ai.usage.outputTokens",
        "ai.usage.completionTokens",
        "gen_ai.usage.output_tokens",
    ],
    response_id: &["ai.response.id", "gen_ai.response.id"],
    finish_reasons: &["ai.response.finishReason", "gen_ai.response.finish_reasons"],
    conversation_id: &[],
    agent_id: &[],
    agent_name: &["ai.telemetry.functionId"],
    agent_fallback: no_agent_fallback,
    tool_name: &["ai.toolCall.name"],
    tool_call_id: &["ai.toolCall.id"],
    tool_type: &[],
    request: Content {
        attrs: &[
            Pattern::Exact("ai.prompt"),
            Pattern::Prefix("ai.prompt."),
            Pattern::Exact("ai.value"),
            Pattern::Exact("ai.values"),
            Pattern::Exact("ai.schema"),
        ],
        events: &[],
    },
    response: Content {
        attrs: &[
            Pattern::Exact("ai.response.text"),
            Pattern::Exact("ai.response.toolCalls"),
            Pattern::Exact("ai.response.object"),
            Pattern::Exact("ai.response.reasoning"),
            Pattern::Exact("ai.embedding"),
            Pattern::Exact("ai.embeddings"),
        ],
        events: &[],
    },
    args: Content {
        attrs: &[
            Pattern::Exact("ai.toolCall.args"),
            Pattern::Exact("ai.toolCall.input"),
        ],
        events: &[],
    },
    result: Content {
        attrs: &[
            Pattern::Exact("ai.toolCall.result"),
            Pattern::Exact("ai.toolCall.output"),
        ],
        events: &[],
    },
    args_fallback: Content {
        attrs: &[],
        events: &[],
    },
    result_fallback: Content {
        attrs: &[],
        events: &[],
    },
    attempt_markers: &[],
    tool_server: no_tool_server,
    tool_outcome: no_tool_outcome,
    llm_error: no_llm_error,
    content_in_logs: false,
};

// --- Gemini CLI ----------------------------------------------------------------

/// `gen_ai.agent.name` of every span Gemini CLI opens (its `service.name`).
/// A constant outside `gemini_detect`: `integrations/otel-collector` reads
/// the attribute keys from the bodies of the `*_detect` functions.
pub const GEMINI_CLI_AGENT: &str = "gemini-cli";

/// Prefix of the tools of an MCP server in Gemini CLI (`mcp_<server>_<tool>`).
const GEMINI_MCP_PREFIX: &str = "mcp_";

fn gemini_detect(a: &Attrs<'_>) -> bool {
    a.label(&["gen_ai.agent.name"]).as_deref() == Some(GEMINI_CLI_AGENT)
}

/// `llm_call` is a model call and `tool_call` a tool call, provided the span
/// names the model or the tool (Gemini CLI writes them only with
/// `telemetry.traces = true`). MCP tools (`mcp_<server>_<tool>`) give no
/// event: their calls go through the gateway, which observes them.
fn gemini_classify(a: &Attrs<'_>) -> Option<Class> {
    match a.label(&["gen_ai.operation.name"]).as_deref() {
        Some("llm_call") if a.has("gen_ai.request.model") => {
            Some(Class::Llm("generate_content".into()))
        }
        Some("tool_call") => match a.label(&["gen_ai.tool.name"]) {
            Some(t) if !t.starts_with(GEMINI_MCP_PREFIX) => Some(Class::Tool),
            _ => Some(Class::Context),
        },
        _ => Some(Class::Context),
    }
}

fn gemini_tool_server(_: &Attrs<'_>) -> Option<String> {
    Some(format!("{GEMINI_CLI_AGENT}:local"))
}

/// Gemini CLI (`@google/gemini-cli`) spans. Content attributes are set only
/// with `telemetry.logPrompts` on: the request (`args`) and the completed
/// call (`result`) of a tool call, the contents sent and the candidates of a
/// model call; `gen_ai.system_instructions` and `gen_ai.tool.definitions`
/// are on every `llm_call` span.
pub const GEMINI_CLI: Table = Table {
    convention: "gemini_cli",
    detect: gemini_detect,
    classify: gemini_classify,
    provider: &["gen_ai.provider.name", "gen_ai.system"],
    default_provider: "gemini",
    model: &["gen_ai.response.model", "gen_ai.request.model"],
    request_model: &["gen_ai.request.model"],
    tokens_in: &["gen_ai.usage.input_tokens"],
    tokens_out: &["gen_ai.usage.output_tokens"],
    response_id: &["gen_ai.response.id"],
    finish_reasons: &["gen_ai.response.finish_reasons"],
    conversation_id: &["gen_ai.conversation.id"],
    agent_id: &["gen_ai.agent.id"],
    agent_name: &["gen_ai.agent.name"],
    agent_fallback: no_agent_fallback,
    tool_name: &["gen_ai.tool.name"],
    tool_call_id: &["gen_ai.tool.call_id", "gen_ai.tool.call.id"],
    tool_type: &["gen_ai.tool.type"],
    request: Content {
        attrs: &[
            Pattern::Exact("gen_ai.input.messages"),
            Pattern::Exact("gen_ai.system_instructions"),
            Pattern::Exact("gen_ai.tool.definitions"),
        ],
        events: &[],
    },
    response: Content {
        attrs: &[Pattern::Exact("gen_ai.output.messages")],
        events: &[],
    },
    args: Content {
        attrs: &[Pattern::Exact("gen_ai.input.messages")],
        events: &[],
    },
    result: Content {
        attrs: &[Pattern::Exact("gen_ai.output.messages")],
        events: &[],
    },
    args_fallback: Content {
        attrs: &[],
        events: &[],
    },
    result_fallback: Content {
        attrs: &[],
        events: &[],
    },
    attempt_markers: &[],
    tool_server: gemini_tool_server,
    tool_outcome: no_tool_outcome,
    llm_error: no_llm_error,
    content_in_logs: false,
};

// --- Bifrost -------------------------------------------------------------------

/// Attributes that tell Bifrost's spans from other GenAI spans: one of them
/// is on every HTTP request and model-call span, and on tool-call spans made
/// with a virtual key. (A constant outside `bifrost_detect`, as
/// [`GEMINI_CLI_AGENT`].)
const BIFROST_KEYS: &[&str] = &[
    "bifrost.provider.name",
    "bifrost.request.id",
    "bifrost.virtual_key.id",
    "bifrost.mcp.client.name",
    "bifrost.mcp.tool.duration_ms",
];

fn bifrost_detect(a: &Attrs<'_>) -> bool {
    gen_ai_detect(a) && BIFROST_KEYS.iter().any(|k| a.has(k))
}

/// Bifrost's span of the HTTP request it received names the model and the
/// provider too, without an operation: it is not a model call (a request
/// refused by a virtual key never reaches a provider).
fn bifrost_classify(a: &Attrs<'_>) -> Option<Class> {
    if a.has("gen_ai.operation.name") {
        gen_ai_classify(a)
    } else {
        Some(Class::Context)
    }
}

fn bifrost_tool_server(a: &Attrs<'_>) -> Option<String> {
    a.label(&["bifrost.mcp.client.name"])
}

/// Bifrost marks a tool that answered `isError`, and says nothing otherwise.
fn bifrost_tool_outcome(a: &Attrs<'_>) -> Option<bool> {
    let failed = a.get("bifrost.mcp.tool.is_error")?.value.as_ref()? == &V::BoolValue(true);
    failed.then_some(false)
}

/// Bifrost (`maximhq/bifrost`, OpenTelemetry plugin, `genai_extension`): GenAI
/// conventions, with the virtual key of the caller as the claimed agent. The
/// key's identifier and name are read, never its value, which Bifrost does not
/// export.
pub const BIFROST: Table = Table {
    detect: bifrost_detect,
    classify: bifrost_classify,
    agent_id: &["gen_ai.agent.id", "bifrost.virtual_key.id"],
    agent_name: &["gen_ai.agent.name", "bifrost.virtual_key.name"],
    tool_server: bifrost_tool_server,
    tool_outcome: bifrost_tool_outcome,
    ..GEN_AI
};

// --- agentgateway ----------------------------------------------------------------

/// Instrumentation scope of agentgateway's spans.
const AGENTGATEWAY_SCOPE: &str = "agentgateway";

/// agentgateway opens a client span for each request it makes upstream, under
/// the span of the request it received. From 1.5 the one of an MCP call names
/// the tool too, without the content: the received request is the call.
fn agentgateway_classify(a: &Attrs<'_>) -> Option<Class> {
    if a.has("agentgateway.outbound.kind") {
        Some(Class::Context)
    } else {
        gen_ai_classify(a)
    }
}

fn agentgateway_tool_server(a: &Attrs<'_>) -> Option<String> {
    a.label(&["mcp.target"])
}

/// A tool call failed when the MCP server answered a JSON-RPC error or a
/// result with `isError` (known when the content is exported). agentgateway
/// says nothing otherwise.
fn agentgateway_tool_outcome(a: &Attrs<'_>) -> Option<bool> {
    if a.has("mcp.error.code") {
        return Some(false);
    }
    let Some(V::StringValue(result)) = a.get("gen_ai.tool.call.result")?.value.as_ref() else {
        return None;
    };
    let result: serde_json::Value = serde_json::from_str(result).ok()?;
    (result.get("isError") == Some(&serde_json::Value::Bool(true))).then_some(false)
}

/// Before 1.6, a model call that the provider failed has its HTTP status only.
fn agentgateway_llm_error(a: &Attrs<'_>) -> Option<String> {
    a.count(&["http.response.status_code", "http.status"])
        .filter(|status| (500..600).contains(status))
        .map(|status| status.to_string())
}

/// agentgateway (Linux Foundation): GenAI conventions, on the spans of its own
/// scope. Not in [`TABLES`]: chosen by the scope (see [`table_for`]).
pub const AGENTGATEWAY: Table = Table {
    classify: agentgateway_classify,
    tool_server: agentgateway_tool_server,
    tool_outcome: agentgateway_tool_outcome,
    llm_error: agentgateway_llm_error,
    ..GEN_AI
};

// --- Codex CLI -----------------------------------------------------------------

/// `event.name` of the event Codex emits when a tool call ends: as a span
/// event (names, sizes, `success`) and as a log record (with `arguments`
/// and an `output` preview in clear).
pub const CODEX_TOOL_RESULT: &str = "codex.tool_result";

/// Prefix of the tool namespace of an MCP server in Codex.
const CODEX_MCP_PREFIX: &str = "mcp__";

/// The `codex.tool_result` event of a span, if any.
///
/// Codex (0.170 and later) runs each tool call in a dispatch span named
/// after the tool (`tool_name`, `call_id`, `codex.tool.phase = "dispatch"`)
/// whose child `dispatch_tool_call_with_state` span carries the
/// `codex.tool_result` event; the log record of the same name is emitted in
/// that child span. The event's OpenTelemetry name is the source location
/// (`event otel/src/tool_result.rs:54`), so it is found by its `event.name`
/// attribute.
pub fn codex_tool_event(span: &Span) -> Option<&SpanEvent> {
    span.events.iter().find(|e| {
        let a = Attrs::new(&e.attributes);
        a.label(&["event.name"]).as_deref() == Some(CODEX_TOOL_RESULT) && a.has("call_id")
    })
}

/// Whether event attributes are those of `codex.tool_result`. (Not named
/// `*_detect`: the span attributes the tables detect are listed by
/// `integrations/otel-collector`, and Codex is detected by a span event.)
fn codex_is_tool_result(a: &Attrs<'_>) -> bool {
    a.label(&["event.name"]).as_deref() == Some(CODEX_TOOL_RESULT)
}

fn codex_classify(a: &Attrs<'_>) -> Option<Class> {
    codex_is_tool_result(a).then_some(Class::Tool)
}

/// `codex:local` for a built-in tool (shell, file edits...), the MCP server
/// for an MCP tool (namespace `mcp__<server>`).
fn codex_tool_server(a: &Attrs<'_>) -> Option<String> {
    let mcp = a
        .label(&["tool_namespace"])
        .and_then(|ns| ns.strip_prefix(CODEX_MCP_PREFIX).map(str::to_owned))
        .filter(|s| !s.is_empty());
    Some(mcp.unwrap_or_else(|| "codex:local".to_owned()))
}

fn codex_tool_outcome(a: &Attrs<'_>) -> Option<bool> {
    match a.label(&["success"])?.to_ascii_lowercase().as_str() {
        "true" => Some(true),
        "false" => Some(false),
        _ => None,
    }
}

/// Codex CLI: read on the attributes of the `codex.tool_result` span event.
pub const CODEX: Table = Table {
    convention: "codex",
    detect: codex_is_tool_result,
    classify: codex_classify,
    provider: &[],
    default_provider: "unknown",
    model: &[],
    request_model: &[],
    tokens_in: &[],
    tokens_out: &[],
    response_id: &[],
    finish_reasons: &[],
    conversation_id: &["conversation.id"],
    agent_id: &[],
    agent_name: &[],
    agent_fallback: no_agent_fallback,
    tool_name: &["tool_name"],
    tool_call_id: &["call_id"],
    tool_type: &["tool_origin"],
    request: Content {
        attrs: &[],
        events: &[],
    },
    response: Content {
        attrs: &[],
        events: &[],
    },
    // Only the log record holds them (see `super::logs`); listed so that a
    // span that one day carries them hashes them too.
    args: Content {
        attrs: &[Pattern::Exact("arguments")],
        events: &[],
    },
    result: Content {
        attrs: &[Pattern::Exact("output")],
        events: &[],
    },
    args_fallback: Content {
        attrs: &[],
        events: &[],
    },
    result_fallback: Content {
        attrs: &[],
        events: &[],
    },
    attempt_markers: &[],
    tool_server: codex_tool_server,
    tool_outcome: codex_tool_outcome,
    llm_error: no_llm_error,
    // Codex's trace export never carries arguments or outputs, and its log
    // export can leave after the spans (exported as soon as 512 are ready).
    content_in_logs: true,
};

/// Content that no table hashes: the input and output of LangGraph's tasks in
/// OpenLLMetry.
const OTHER_CONTENT_KEYS: &[&str] = &["gen_ai.task.input", "gen_ai.task.output"];

/// Every content pattern of every table, used by `content: reject`.
pub fn is_content_key(key: &str) -> bool {
    OTHER_CONTENT_KEYS.contains(&key)
        || TABLES.iter().any(|t| {
            [t.request, t.response, t.args, t.result]
                .iter()
                .chain([&t.args_fallback, &t.result_fallback])
                .any(|c| c.matches(key))
        })
}

/// Every content event name of every table.
pub fn is_content_event(name: &str) -> bool {
    TABLES.iter().any(|t| {
        [t.request, t.response, t.args, t.result]
            .iter()
            .chain([&t.args_fallback, &t.result_fallback])
            .any(|c| c.events.contains(&name))
    })
}
