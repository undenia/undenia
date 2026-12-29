// SPDX-License-Identifier: Apache-2.0

//! Turns OTLP spans into declared events, with the tables of
//! [`super::tables`].
//!
//! - A model-call span gives `llm.request` + `llm.response`; a tool-call span
//!   gives `mcp.call` + `mcp.result`; other spans give nothing.
//! - Content is reduced to SHA-256 here, at reception: the events only carry
//!   the hashes and the identifiers listed in the tables.
//! - The claimed agent is the span's own agent attributes, else those of its
//!   nearest ancestor in the same request, else the resource `service.name`.
//!   It is kept as `declared_agent_id`; the event itself is attributed to
//!   the agent of the gateway token.
//! - When a model-call (or tool-call) span has a model-call (tool-call)
//!   child, the child is the actual call and the parent is a wrapper (an SDK
//!   function around a provider request, an `execute_tool` span around an MCP
//!   client span): only the innermost one is recorded. Children end, and are
//!   exported, before their parents, so this works across requests. A
//!   failed attempt span (Pydantic AI's `model request attempt`, child of
//!   the `chat` span that answered) is the exception: it is recorded as its
//!   own model call, and its parent too. The MCP Python SDK's own span of a
//!   tool call, which has no content, is the other one: under the span of a
//!   tool call of the same request, that parent is recorded and not the child.
//! - A span already recorded (an exporter retry) is not recorded twice.

use std::collections::{HashMap, HashSet, VecDeque};

use serde_json::{json, Map, Value};

use super::proto::{ExportTraceServiceRequest, Span, STATUS_CODE_ERROR};
use super::tables::{self, Class, Content, Table};
use super::value::{cut, kv_object, Attrs, MAX_LABEL_BYTES};
use super::ContentPolicy;
use crate::declared::{parse_event, Declared};
use crate::util::sha256_b64;

/// Most ancestors walked to find a span's agent.
const MAX_ANCESTORS: usize = 64;
/// Default `service.name` of OpenTelemetry SDKs.
pub const UNKNOWN_SERVICE: &str = "unknown_service";

/// `(agent, trace id, span id, family)`: what one agent sent is never
/// matched against what another agent sent.
pub type SpanKey = [u8; 33];

/// The agent part of a [`SpanKey`].
pub type AgentKey = [u8; 8];

/// [`AgentKey`] of a gateway token's agent.
pub fn agent_key(agent_id: &str) -> AgentKey {
    use sha2::{Digest, Sha256};
    let d = Sha256::digest(agent_id.as_bytes());
    let mut k = [0u8; 8];
    k.copy_from_slice(&d[..8]);
    k
}

fn key(agent: &AgentKey, trace: &[u8], span: &[u8], family: u8) -> Option<SpanKey> {
    let mut k = [0u8; 33];
    k.get_mut(..8)?.copy_from_slice(agent);
    k.get_mut(8..24)?.copy_from_slice(trace.get(..16)?);
    k.get_mut(24..32)?.copy_from_slice(span.get(..8)?);
    k[32] = family;
    Some(k)
}

const FAMILY_RECORDED: u8 = 0;
const FAMILY_LLM: u8 = 1;
const FAMILY_TOOL: u8 = 2;
const FAMILY_LOG: u8 = 3;

/// Key joining log records to the span they were emitted in, for one agent.
pub fn log_key(agent: &AgentKey, trace: &[u8], span: &[u8]) -> Option<SpanKey> {
    if !valid_id(trace, 16) || !valid_id(span, 8) {
        return None;
    }
    key(agent, trace, span, FAMILY_LOG)
}

/// A set that forgets its oldest entries beyond a capacity.
#[derive(Debug)]
pub struct FifoSet {
    set: HashSet<SpanKey>,
    order: VecDeque<SpanKey>,
    cap: usize,
}

impl FifoSet {
    /// An empty set holding at most `cap` keys.
    pub fn new(cap: usize) -> Self {
        Self {
            set: HashSet::new(),
            order: VecDeque::new(),
            cap: cap.max(1),
        }
    }

    /// Adds `k`.
    pub fn insert(&mut self, k: SpanKey) {
        if self.set.insert(k) {
            self.order.push_back(k);
            while self.order.len() > self.cap {
                if let Some(old) = self.order.pop_front() {
                    self.set.remove(&old);
                }
            }
        }
    }

    /// Whether `k` is present.
    pub fn contains(&self, k: &SpanKey) -> bool {
        self.set.contains(k)
    }

    /// Number of keys.
    pub fn len(&self) -> usize {
        self.set.len()
    }

    /// Whether the set is empty.
    pub fn is_empty(&self) -> bool {
        self.set.is_empty()
    }
}

/// What the receiver remembers between requests (bounded).
#[derive(Debug)]
pub struct Memory {
    /// Spans known to have a model-call or tool-call child.
    pub nested: FifoSet,
    /// Spans already recorded.
    pub recorded: FifoSet,
}

impl Memory {
    /// Remembers at most `cap` spans of each sort.
    pub fn new(cap: usize) -> Self {
        Self {
            nested: FifoSet::new(cap),
            recorded: FifoSet::new(cap),
        }
    }

    /// Marks a span as recorded.
    pub fn mark_recorded(&mut self, k: SpanKey) {
        self.recorded.insert(k);
    }
}

/// The events of one span.
#[derive(Debug)]
pub struct SpanEvents {
    /// Key used to skip a retried span.
    pub key: SpanKey,
    /// Key of the log records emitted in this span ([`log_key`]).
    pub log_key: SpanKey,
    /// Its content only ever comes in log records
    /// ([`Table::content_in_logs`]).
    pub content_in_logs: bool,
    /// Events, in order.
    pub events: Vec<Declared>,
}

/// Result of mapping one request.
#[derive(Debug, Default)]
pub struct Mapped {
    /// Events to record, per span.
    pub spans: Vec<SpanEvents>,
    /// Spans in the request.
    pub received: usize,
    /// Spans refused because their identifiers are invalid.
    pub rejected_invalid: usize,
    /// Spans refused because they carry content (`content: reject`).
    pub rejected_content: usize,
    /// Spans that follow no supported convention or give no event.
    pub ignored: usize,
    /// Wrapper spans skipped in favour of their innermost child.
    pub nested: usize,
    /// Spans already recorded.
    pub duplicates: usize,
}

impl Mapped {
    /// Spans refused (reported to the exporter as `rejected_spans`).
    pub fn rejected(&self) -> usize {
        self.rejected_invalid + self.rejected_content
    }
}

struct ResCtx {
    service: String,
    service_version: Option<String>,
}

struct ScopeCtx {
    name: Option<String>,
    version: Option<String>,
    semconv: Option<String>,
}

struct Item<'a> {
    span: &'a Span,
    res: usize,
    scope: usize,
    attrs: Attrs<'a>,
    table: Option<&'static Table>,
    class: Option<Class>,
    agent: Option<(Option<String>, Option<String>)>,
    /// A failed attempt recorded beside the call that answered
    /// ([`Table::attempt_markers`]): never makes its parent a wrapper.
    attempt: bool,
    /// The MCP SDK's own span of a tool call ([`tables::is_bare_mcp_call`]):
    /// not recorded under the span of a tool call, and never makes its parent
    /// a wrapper.
    bare: bool,
}

/// Semconv version from a schema URL such as
/// `https://opentelemetry.io/schemas/1.37.0`.
pub fn semconv_version(url: &str) -> Option<String> {
    if !url.contains("/schemas/") {
        return None;
    }
    let v = url.trim_end_matches('/').rsplit('/').next()?;
    let ok = !v.is_empty()
        && v.len() <= 32
        && v.chars().all(|c| c.is_ascii_digit() || c == '.')
        && v.starts_with(|c: char| c.is_ascii_digit());
    ok.then(|| v.to_owned())
}

fn valid_id(b: &[u8], len: usize) -> bool {
    b.len() == len && b.iter().any(|x| *x != 0)
}

fn time(nanos: u64) -> Option<String> {
    if nanos == 0 {
        return None;
    }
    undenia_format::Timestamp::from_unix_nanos(nanos).map(|t| t.to_string())
}

/// SHA-256 (base64url) of the content found in a span, or `None` when the
/// span carries none of it.
///
/// The hashed value is the RFC 8785 canonical JSON of
/// `{"attributes": {<key>: <value>...}, "events": [{"name": ..., "attributes": {...}}...]}`
/// with the matching span attributes and the matching span events (in span
/// order), values in the JSON form of [`super::value::to_json`].
pub fn content_hash(span: &Span, c: &Content) -> Option<String> {
    let v = content_value(span, c)?;
    Some(sha256_b64(&undenia_format::jcs::to_vec(&v)))
}

/// The value hashed by [`content_hash`].
pub fn content_value(span: &Span, c: &Content) -> Option<Value> {
    let attrs: Vec<_> = span
        .attributes
        .iter()
        .filter(|kv| c.matches(&kv.key))
        .cloned()
        .collect();
    let mut events = Vec::new();
    for e in &span.events {
        let whole = c.events.contains(&e.name.as_str());
        let kvs: Vec<_> = e
            .attributes
            .iter()
            .filter(|kv| whole || c.matches(&kv.key))
            .cloned()
            .collect();
        if whole || !kvs.is_empty() {
            events.push(json!({"name": e.name, "attributes": kv_object(&kvs)}));
        }
    }
    if attrs.is_empty() && events.is_empty() {
        return None;
    }
    Some(json!({"attributes": kv_object(&attrs), "events": events}))
}

/// SHA-256 of nothing, used when the content was not captured.
pub fn empty_hash() -> String {
    sha256_b64(b"")
}

fn carries_content(span: &Span) -> bool {
    span.attributes
        .iter()
        .any(|kv| tables::is_content_key(&kv.key))
        || span.events.iter().any(|e| {
            tables::is_content_event(&e.name)
                || e.attributes
                    .iter()
                    .any(|kv| tables::is_content_key(&kv.key))
        })
}

/// Maps every span of a request sent by the agent `agent`.
pub fn map_request(
    req: &ExportTraceServiceRequest,
    agent: &AgentKey,
    policy: ContentPolicy,
    mem: &mut Memory,
) -> Mapped {
    let mut out = Mapped::default();
    let mut resources = Vec::new();
    let mut scopes = Vec::new();
    let mut items: Vec<Item<'_>> = Vec::new();
    for rs in &req.resource_spans {
        let rattrs = rs
            .resource
            .as_ref()
            .map(|r| Attrs::new(&r.attributes))
            .unwrap_or_default();
        resources.push(ResCtx {
            service: rattrs
                .label(&["service.name"])
                .unwrap_or_else(|| UNKNOWN_SERVICE.to_owned()),
            service_version: rattrs
                .label(&["service.version"])
                .map(|v| cut(&v, 64).to_owned()),
        });
        let res = resources.len() - 1;
        for ss in &rs.scope_spans {
            let (name, version) = match &ss.scope {
                Some(s) => (
                    (!s.name.is_empty()).then(|| cut(&s.name, MAX_LABEL_BYTES).to_owned()),
                    (!s.version.is_empty()).then(|| cut(&s.version, 64).to_owned()),
                ),
                None => (None, None),
            };
            let semconv =
                semconv_version(&ss.schema_url).or_else(|| semconv_version(&rs.schema_url));
            scopes.push(ScopeCtx {
                name,
                version,
                semconv,
            });
            let scope = scopes.len() - 1;
            for span in &ss.spans {
                out.received += 1;
                let valid = valid_id(&span.trace_id, 16)
                    && valid_id(&span.span_id, 8)
                    && (span.parent_span_id.is_empty() || span.parent_span_id.len() == 8);
                if !valid {
                    out.rejected_invalid += 1;
                    continue;
                }
                // Codex CLI: its tool calls are read on the attributes of
                // their `codex.tool_result` span event.
                let codex = tables::codex_tool_event(span);
                let attrs = Attrs::new(codex.map_or(&span.attributes, |e| &e.attributes));
                let scope_name = scopes[scope].name.as_deref();
                let table = match codex {
                    Some(_) => Some(&tables::CODEX),
                    None => tables::table_for(scope_name, &attrs),
                };
                let bare = table.is_some() && tables::is_bare_mcp_call(scope_name, span, &attrs);
                let class = if bare {
                    Some(Class::Tool)
                } else {
                    table.and_then(|t| (t.classify)(&attrs))
                };
                let agent = table
                    .and_then(|t| {
                        let id = attrs
                            .label(t.agent_id)
                            .filter(|_| !tables::agent_id_is_a_run(scope_name));
                        let name = attrs
                            .label(t.agent_name)
                            .or_else(|| id.is_none().then(|| (t.agent_fallback)(&attrs)).flatten());
                        (id.is_some() || name.is_some()).then_some((id, name))
                    })
                    .or_else(|| {
                        codex.is_none().then(|| {
                            tables::scope_agent_name(scope_name, &attrs).map(|n| (None, Some(n)))
                        })?
                    });
                let attempt = table.is_some_and(|t| {
                    span.attributes
                        .iter()
                        .any(|kv| t.attempt_markers.contains(&kv.key.as_str()))
                });
                items.push(Item {
                    span,
                    res,
                    scope,
                    attrs,
                    table,
                    class,
                    agent,
                    attempt,
                    bare,
                });
            }
        }
    }

    // Index for the agent lookup, and wrappers of model and tool calls.
    let mut index: HashMap<(&[u8], &[u8]), usize> = HashMap::with_capacity(items.len());
    for (i, it) in items.iter().enumerate() {
        index.insert((&it.span.trace_id, &it.span.span_id), i);
        let family = match it.class {
            Some(Class::Llm(_)) => FAMILY_LLM,
            Some(Class::Tool) => FAMILY_TOOL,
            _ => continue,
        };
        if it.attempt || it.bare {
            continue;
        }
        if let Some(k) = key(agent, &it.span.trace_id, &it.span.parent_span_id, family) {
            mem.nested.insert(k);
        }
    }

    for it in &items {
        let (table, family) = match (&it.class, it.table) {
            (Some(Class::Llm(_)), Some(t)) => (t, FAMILY_LLM),
            (Some(Class::Tool), Some(t)) => (t, FAMILY_TOOL),
            _ => {
                out.ignored += 1;
                continue;
            }
        };
        let (Some(rec_key), Some(nest_key), Some(lkey)) = (
            key(agent, &it.span.trace_id, &it.span.span_id, FAMILY_RECORDED),
            key(agent, &it.span.trace_id, &it.span.span_id, family),
            key(agent, &it.span.trace_id, &it.span.span_id, FAMILY_LOG),
        ) else {
            out.rejected_invalid += 1;
            continue;
        };
        if mem.recorded.contains(&rec_key) {
            out.duplicates += 1;
            continue;
        }
        if mem.nested.contains(&nest_key) || (it.bare && under_a_tool(it, &items, &index)) {
            out.nested += 1;
            continue;
        }
        if policy == ContentPolicy::Reject && carries_content(it.span) {
            out.rejected_content += 1;
            continue;
        }
        let res = &resources[it.res];
        let scope = &scopes[it.scope];
        let (agent_id, agent_name) = resolve_agent(it, &items, &index, res);
        let common = common_data(it, table, res, scope, agent_name);
        let drafts = match &it.class {
            Some(Class::Llm(op)) => llm_events(it, table, op, common),
            _ => tool_events(it, table, res, common),
        };
        let mut events = Vec::with_capacity(2);
        for (kind, data) in drafts {
            let env = json!({
                "v": 1, "type": "declared", "kind": kind,
                "agent": {"id": cut(&agent_id, MAX_LABEL_BYTES)},
                "data": Value::Object(data),
            });
            match parse_event(env) {
                Ok(d) => events.push(d),
                Err(_) => {
                    events.clear();
                    break;
                }
            }
        }
        if events.is_empty() {
            out.rejected_invalid += 1;
            continue;
        }
        out.spans.push(SpanEvents {
            key: rec_key,
            log_key: lkey,
            content_in_logs: table.content_in_logs,
            events,
        });
    }
    out
}

/// Whether an ancestor of `it` in the same request is a tool call.
fn under_a_tool(it: &Item<'_>, items: &[Item<'_>], index: &HashMap<(&[u8], &[u8]), usize>) -> bool {
    let mut cur = it;
    for _ in 0..MAX_ANCESTORS {
        match index.get(&(
            cur.span.trace_id.as_slice(),
            cur.span.parent_span_id.as_slice(),
        )) {
            Some(i) => cur = &items[*i],
            None => return false,
        }
        if cur.class == Some(Class::Tool) {
            return true;
        }
    }
    false
}

fn resolve_agent(
    it: &Item<'_>,
    items: &[Item<'_>],
    index: &HashMap<(&[u8], &[u8]), usize>,
    res: &ResCtx,
) -> (String, Option<String>) {
    let mut cur = it;
    for _ in 0..MAX_ANCESTORS {
        if let Some((id, name)) = &cur.agent {
            if let Some(id) = id.clone().or_else(|| name.clone()) {
                return (id, name.clone());
            }
        }
        if cur.span.parent_span_id.is_empty() {
            break;
        }
        match index.get(&(
            cur.span.trace_id.as_slice(),
            cur.span.parent_span_id.as_slice(),
        )) {
            Some(i) => cur = &items[*i],
            None => break,
        }
    }
    (res.service.clone(), None)
}

fn common_data(
    it: &Item<'_>,
    table: &Table,
    res: &ResCtx,
    scope: &ScopeCtx,
    agent_name: Option<String>,
) -> Map<String, Value> {
    let s = it.span;
    let mut d = Map::new();
    let mut via = Map::new();
    via.insert("name".into(), json!(res.service));
    if let Some(v) = &res.service_version {
        via.insert("version".into(), json!(v));
    }
    d.insert("via".into(), Value::Object(via));
    d.insert("convention".into(), json!(table.convention));
    if let Some(n) = &scope.name {
        let mut sc = Map::new();
        sc.insert("name".into(), json!(n));
        if let Some(v) = &scope.version {
            sc.insert("version".into(), json!(v));
        }
        d.insert("otel_scope".into(), Value::Object(sc));
    }
    if let Some(v) = &scope.semconv {
        d.insert("semconv".into(), json!(v));
    }
    d.insert("trace_id".into(), json!(crate::blob::hex(&s.trace_id)));
    d.insert("span_id".into(), json!(crate::blob::hex(&s.span_id)));
    if !s.parent_span_id.is_empty() {
        d.insert(
            "parent_span_id".into(),
            json!(crate::blob::hex(&s.parent_span_id)),
        );
    }
    if let Some(t) = time(s.start_time_unix_nano) {
        d.insert("started_at".into(), json!(t));
    }
    if let Some(t) = time(s.end_time_unix_nano) {
        d.insert("ended_at".into(), json!(t));
    }
    if let Some(c) = it.attrs.label(table.conversation_id) {
        d.insert("conversation_id".into(), json!(c));
    }
    if let Some(n) = agent_name {
        d.insert("declared_agent_name".into(), json!(n));
    }
    d
}

/// `error` (and `error_message_sha256`) when the span status is an error.
fn error_data(it: &Item<'_>) -> Map<String, Value> {
    let mut d = Map::new();
    let Some(status) = it
        .span
        .status
        .as_ref()
        .filter(|s| s.code == STATUS_CODE_ERROR)
    else {
        return d;
    };
    let from_event = || {
        it.span
            .events
            .iter()
            .filter(|e| e.name == "exception")
            .find_map(|e| Attrs::new(&e.attributes).label(&["exception.type"]))
    };
    let name = it
        .attrs
        .label(&["error.type"])
        .or_else(from_event)
        .unwrap_or_else(|| "error".to_owned());
    d.insert("error".into(), json!(name));
    if !status.message.is_empty() {
        d.insert(
            "error_message_sha256".into(),
            json!(sha256_b64(status.message.as_bytes())),
        );
    }
    d
}

fn hash_into(d: &mut Map<String, Value>, span: &Span, c: &Content, prefix: &str) {
    hash_first_into(d, span, &[c], prefix);
}

/// Like [`hash_into`] with the first of `cs` that the span carries.
fn hash_first_into(d: &mut Map<String, Value>, span: &Span, cs: &[&Content], prefix: &str) {
    match cs.iter().find_map(|c| content_hash(span, c)) {
        Some(h) => {
            d.insert(format!("{prefix}_sha256"), json!(h));
        }
        None => {
            d.insert(format!("{prefix}_sha256"), json!(empty_hash()));
            d.insert(format!("{prefix}_missing"), json!(true));
        }
    }
}

fn llm_events(
    it: &Item<'_>,
    t: &Table,
    op: &str,
    mut base: Map<String, Value>,
) -> Vec<(&'static str, Map<String, Value>)> {
    let a = &it.attrs;
    let model = a.label(t.model).unwrap_or_else(|| "unknown".into());
    if let Some(rm) = a.label(t.request_model) {
        if rm != model {
            base.insert("request_model".into(), json!(rm));
        }
    }
    base.insert("operation".into(), json!(cut(op, 64)));
    base.insert(
        "provider".into(),
        json!(a
            .label(t.provider)
            .unwrap_or_else(|| t.default_provider.into())),
    );
    base.insert("model".into(), json!(model));
    base.insert(
        "request_id".into(),
        json!(crate::blob::hex(&it.span.span_id)),
    );
    if let Some(r) = a.label(t.response_id) {
        base.insert("response_id".into(), json!(r));
    }
    let tokens_in = a.count(t.tokens_in).unwrap_or(0);
    let tokens_out = a.count(t.tokens_out).unwrap_or(0);
    base.insert("tokens_in".into(), json!(tokens_in));

    let mut req = base.clone();
    req.insert("tokens_out".into(), json!(0));
    hash_into(&mut req, it.span, &t.request, "body");

    let mut resp = base;
    resp.insert("tokens_out".into(), json!(tokens_out));
    hash_into(&mut resp, it.span, &t.response, "body");
    if let Some(f) = a.labels(t.finish_reasons) {
        resp.insert("finish_reasons".into(), json!(f));
    }
    resp.extend(error_data(it));
    if !resp.contains_key("error") {
        if let Some(e) = (t.llm_error)(a) {
            resp.insert("error".into(), json!(e));
        }
    }
    vec![("llm.request", req), ("llm.response", resp)]
}

fn tool_events(
    it: &Item<'_>,
    t: &Table,
    res: &ResCtx,
    mut base: Map<String, Value>,
) -> Vec<(&'static str, Map<String, Value>)> {
    let a = &it.attrs;
    let mcp_method = a.label(&["mcp.method.name"]);
    if let Some(m) = &mcp_method {
        base.insert("mcp_method".into(), json!(cut(m, 64)));
    }
    let server = if let Some(s) = (t.tool_server)(a) {
        s
    } else if mcp_method.is_some() {
        match (a.label(&["server.address"]), a.label(&["server.port"])) {
            (Some(h), Some(p)) => format!("{h}:{p}"),
            (Some(h), None) => h,
            _ => "mcp".to_owned(),
        }
    } else {
        format!("{}:local", res.service)
    };
    base.insert("server".into(), json!(cut(&server, MAX_LABEL_BYTES)));
    base.insert(
        "tool".into(),
        json!(a
            .label(t.tool_name)
            .or_else(|| tables::tool_in_span_name(it.span))
            .unwrap_or_else(|| "unknown".into())),
    );
    base.insert(
        "call_id".into(),
        json!(a
            .label(t.tool_call_id)
            .unwrap_or_else(|| crate::blob::hex(&it.span.span_id))),
    );
    if let Some(tt) = a.label(t.tool_type) {
        base.insert("tool_type".into(), json!(cut(&tt, 64)));
    }
    // The fallback content counts only on a span that carries none of the
    // table's own arguments: hashes of other spans never change.
    let fallback = content_value(it.span, &t.args).is_none();
    let (args, result_parts): (Vec<&Content>, Vec<&Content>) = if fallback {
        (
            vec![&t.args, &t.args_fallback],
            vec![&t.result, &t.result_fallback],
        )
    } else {
        (vec![&t.args], vec![&t.result])
    };
    hash_first_into(&mut base, it.span, &args, "args");
    let call = base.clone();
    let mut result = base;
    hash_first_into(&mut result, it.span, &result_parts, "result");
    result.extend(error_data(it));
    if let Some(ok) = (t.tool_outcome)(a) {
        let failed = !ok || result.contains_key("error");
        result.insert("status".into(), json!(if failed { "error" } else { "ok" }));
        if failed && !result.contains_key("error") {
            result.insert("error".into(), json!("tool_failed"));
        }
    }
    vec![("mcp.call", call), ("mcp.result", result)]
}
