// SPDX-License-Identifier: Apache-2.0

//! OTLP logs: GenAI content emitted as log events, hashed at reception and
//! attached to the `llm.*` (or `mcp.*`) events of the span they belong to.
//!
//! Several instrumentations send prompts and completions as log events
//! (`gen_ai.user.message`, `gen_ai.choice`,
//! `gen_ai.client.inference.operation.details`...), linked to their span by
//! trace and span id, instead of putting them on the span. The receiver:
//!
//! 1. reduces every GenAI log record to a SHA-256 **at reception**: the
//!    record's body and attributes are never kept, only `(span key, input or
//!    output, digest, time)` in a bounded buffer with a time to live;
//! 2. when the span arrives, takes the digests of its records and folds them
//!    into the hash of the matching event: `body_sha256` of `llm.request`
//!    (input records) and `llm.response` (output records), `args_sha256` /
//!    `result_sha256` of a tool call. The folded hash is the SHA-256 of the
//!    canonical JSON `{"span": <the span's own content hash, or null>,
//!    "logs": [<record digests in time order>]}`; `<part>_log_records` says
//!    how many records were folded and `<part>_missing` is dropped;
//! 3. because the two OTLP pipelines export independently, a model-call or
//!    tool-call span that lacks content and has no record yet is held for a
//!    short wait (`otlp.logs_wait_ms`) when its token has sent GenAI logs
//!    within `otlp.logs_ttl_secs`, so that records exported after it are
//!    still attached. Held spans are already mapped (content reduced to
//!    hashes) and bounded in number; when full, the oldest is recorded.
//!
//! A record digest is the SHA-256 of the canonical JSON `{"name": <event
//! name>, "attributes": {...}, "body": <body or null>}`: for a content event
//! (named in the GenAI table) every attribute but `event.name` and the body;
//! for any other record, only its content attributes
//! (`gen_ai.input.messages`...) and no body.
//!
//! Codex CLI's `codex.tool_result` record (its `event.name` attribute; the
//! record's own event name is a source location) gives two digests: the
//! input one of `{"name": "codex.tool_result", "attributes": {"arguments":
//! ...}, "body": null}` and the output one of the same with `output` (a
//! preview Codex cuts at `otel.tool_result.max_bytes`; when it was cut,
//! `output_truncated` is true and the result gets `result_truncated`). Its
//! other attributes are dropped. The record is emitted in the span that
//! carries the `codex.tool_result` span event, which the trace mapping
//! records as the tool call ([`super::tables::CODEX`]).

use std::collections::{HashMap, VecDeque};
use std::time::{Duration, Instant};

use serde_json::{json, Value};
use undenia_format::Kind;

use super::mapping::{self, AgentKey, SpanEvents, SpanKey};
use super::proto::{ExportLogsServiceRequest, KeyValue, LogRecord};
use super::tables::{Content, CODEX, CODEX_TOOL_RESULT, GEN_AI};
use super::value::{kv_object, to_json};
use super::ContentPolicy;
use crate::declared::Declared;
use crate::token::AgentIdentity;
use crate::util::sha256_b64;

/// Side of a call a log record belongs to.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Part {
    /// Prompt, instructions, messages sent, tool arguments.
    Input,
    /// Completion, choice, tool result.
    Output,
}

/// What is kept of one log record: never its content.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct LogDigest {
    /// Input or output.
    pub part: Part,
    /// Record time (`time_unix_nano`, else `observed_time_unix_nano`).
    pub time: u64,
    /// Order of reception, to keep a stable order at equal times.
    pub seq: u64,
    /// SHA-256 (base64url) of the record's content.
    pub sha256: String,
    /// The content was cut before it was hashed (Codex's output preview).
    pub truncated: bool,
}

/// Event name of a record: `event_name`, else the `event.name` attribute.
pub fn event_name(r: &LogRecord) -> Option<String> {
    if !r.event_name.is_empty() {
        return Some(r.event_name.clone());
    }
    r.attributes
        .iter()
        .find(|kv| kv.key == "event.name")
        .and_then(|kv| kv.value.as_ref())
        .and_then(super::value::label)
}

fn input() -> [Content; 2] {
    [GEN_AI.request, GEN_AI.args]
}

fn output() -> [Content; 2] {
    [GEN_AI.response, GEN_AI.result]
}

fn digest(name: &str, attrs: &[KeyValue], body: Value) -> String {
    let v = json!({"name": name, "attributes": kv_object(attrs), "body": body});
    sha256_b64(&undenia_format::jcs::to_vec(&v))
}

fn attr<'a>(r: &'a LogRecord, key: &str) -> Option<&'a KeyValue> {
    r.attributes.iter().find(|kv| kv.key == key)
}

fn event_name_attr(r: &LogRecord) -> Option<String> {
    attr(r, "event.name")
        .and_then(|kv| kv.value.as_ref())
        .and_then(super::value::label)
}

/// Whether a record is Codex CLI's `codex.tool_result`.
pub fn is_codex_tool_result(r: &LogRecord) -> bool {
    event_name_attr(r).is_some_and(|n| n == CODEX_TOOL_RESULT)
}

/// Whether a record is one of Codex CLI's events (`codex.*`). Codex sends
/// some (`codex.conversation_starts`, `codex.user_prompt`...) before its
/// first tool call ends: they mark its token as one that sends logs, so that
/// its tool-call spans wait for their `codex.tool_result` records.
pub fn is_codex_record(r: &LogRecord) -> bool {
    event_name_attr(r).is_some_and(|n| n.starts_with("codex."))
}

/// Whether a Codex `codex.tool_result` record's output preview was cut.
pub fn codex_output_truncated(r: &LogRecord) -> bool {
    attr(r, "output_truncated")
        .and_then(|kv| kv.value.as_ref())
        .and_then(super::value::label)
        .is_some_and(|v| v.eq_ignore_ascii_case("true"))
}

fn codex_digests(r: &LogRecord) -> Vec<(Part, String)> {
    let mut out = Vec::new();
    for (part, c) in [(Part::Input, CODEX.args), (Part::Output, CODEX.result)] {
        let attrs: Vec<KeyValue> = r
            .attributes
            .iter()
            .filter(|kv| c.matches(&kv.key))
            .cloned()
            .collect();
        if !attrs.is_empty() {
            out.push((part, digest(CODEX_TOOL_RESULT, &attrs, Value::Null)));
        }
    }
    out
}

/// Digests of one record, per part (`None`: not GenAI content).
pub fn digests(r: &LogRecord) -> Vec<(Part, String)> {
    if is_codex_tool_result(r) {
        return codex_digests(r);
    }
    let name = event_name(r).unwrap_or_default();
    let whole = |cs: [Content; 2]| cs.iter().any(|c| c.events.contains(&name.as_str()));
    if whole(input()) || whole(output()) {
        let part = if whole(input()) {
            Part::Input
        } else {
            Part::Output
        };
        let attrs: Vec<KeyValue> = r
            .attributes
            .iter()
            .filter(|kv| kv.key != "event.name")
            .cloned()
            .collect();
        let body = r.body.as_ref().map(to_json).unwrap_or(Value::Null);
        return vec![(part, digest(&name, &attrs, body))];
    }
    let mut out = Vec::new();
    for (part, cs) in [(Part::Input, input()), (Part::Output, output())] {
        let attrs: Vec<KeyValue> = r
            .attributes
            .iter()
            .filter(|kv| cs.iter().any(|c| c.matches(&kv.key)))
            .cloned()
            .collect();
        if !attrs.is_empty() {
            out.push((part, digest(&name, &attrs, Value::Null)));
        }
    }
    out
}

/// Bounded buffer of record digests waiting for their span.
#[derive(Debug)]
pub struct LogBuffer {
    map: HashMap<SpanKey, Vec<LogDigest>>,
    /// One entry per digest pushed, oldest first: `(when, key, seq)`.
    order: VecDeque<(Instant, SpanKey, u64)>,
    len: usize,
    cap: usize,
    ttl: Duration,
    seq: u64,
    /// Agents that sent GenAI log records, and when last.
    active: HashMap<AgentKey, Instant>,
    /// Digests dropped (time to live or capacity) before their span came.
    pub dropped: u64,
}

impl LogBuffer {
    /// At most `cap` digests, each kept at most `ttl`.
    pub fn new(cap: usize, ttl: Duration) -> Self {
        Self {
            map: HashMap::new(),
            order: VecDeque::new(),
            len: 0,
            cap: cap.max(1),
            ttl,
            seq: 0,
            active: HashMap::new(),
            dropped: 0,
        }
    }

    /// Digests held.
    pub fn len(&self) -> usize {
        self.len
    }

    /// Whether no digest is held.
    pub fn is_empty(&self) -> bool {
        self.len == 0
    }

    fn remove_entry(&mut self, key: &SpanKey, seq: u64) {
        if let Some(v) = self.map.get_mut(key) {
            if let Some(i) = v.iter().position(|d| d.seq == seq) {
                v.remove(i);
                self.len -= 1;
                self.dropped += 1;
            }
            if v.is_empty() {
                self.map.remove(key);
            }
        }
    }

    /// Drops what is older than the time to live.
    pub fn expire(&mut self, now: Instant) {
        while let Some((t, k, s)) = self.order.front().copied() {
            if now.saturating_duration_since(t) < self.ttl {
                break;
            }
            self.order.pop_front();
            self.remove_entry(&k, s);
        }
        let ttl = self.ttl;
        self.active
            .retain(|_, t| now.saturating_duration_since(*t) < ttl);
    }

    /// Adds one digest for the span `key` (the oldest one goes when full).
    pub fn push(&mut self, key: SpanKey, part: Part, time: u64, sha256: String, now: Instant) {
        self.push_digest(key, part, time, sha256, false, now);
    }

    /// [`Self::push`], saying whether the hashed content was cut.
    pub fn push_digest(
        &mut self,
        key: SpanKey,
        part: Part,
        time: u64,
        sha256: String,
        truncated: bool,
        now: Instant,
    ) {
        self.expire(now);
        while self.order.len() >= self.cap {
            if let Some((_, k, s)) = self.order.pop_front() {
                self.remove_entry(&k, s);
            }
        }
        self.seq += 1;
        let seq = self.seq;
        self.order.push_back((now, key, seq));
        self.map.entry(key).or_default().push(LogDigest {
            part,
            time,
            seq,
            sha256,
            truncated,
        });
        self.len += 1;
    }

    /// Takes every digest of the span `key`.
    pub fn take(&mut self, key: &SpanKey, now: Instant) -> Vec<LogDigest> {
        self.expire(now);
        let v = self.map.remove(key).unwrap_or_default();
        self.len -= v.len();
        v
    }

    /// Notes that `agent` sends GenAI log records.
    pub fn mark_active(&mut self, agent: AgentKey, now: Instant) {
        if self.active.len() >= crate::ratelimit::MAX_KEYS && !self.active.contains_key(&agent) {
            self.expire(now);
            if self.active.len() >= crate::ratelimit::MAX_KEYS {
                return;
            }
        }
        self.active.insert(agent, now);
    }

    /// Whether `agent` sent GenAI log records within the time to live.
    pub fn is_active(&self, agent: &AgentKey, now: Instant) -> bool {
        self.active
            .get(agent)
            .is_some_and(|t| now.saturating_duration_since(*t) < self.ttl)
    }
}

/// A mapped span waiting for log records.
#[derive(Debug)]
pub struct Held {
    /// When it must be recorded.
    pub due: Instant,
    /// The token's agent.
    pub agent: AgentIdentity,
    /// Its agent key.
    pub agent_key: AgentKey,
    /// Its events (content already reduced to hashes).
    pub span: SpanEvents,
    /// Digests already taken for it.
    pub logs: Vec<LogDigest>,
}

/// Logs state of the receiver: buffered digests and held spans.
#[derive(Debug)]
pub struct LogState {
    /// Digests waiting for their span.
    pub buffer: LogBuffer,
    /// Spans waiting for their log records, oldest first.
    pub held: VecDeque<Held>,
    /// Most spans held.
    pub max_held: usize,
    /// How long a span is held.
    pub wait: Duration,
}

impl LogState {
    /// A state with these bounds.
    pub fn new(cap: usize, ttl: Duration, max_held: usize, wait: Duration) -> Self {
        Self {
            buffer: LogBuffer::new(cap, ttl),
            held: VecDeque::new(),
            max_held: max_held.max(1),
            wait,
        }
    }

    /// Held spans that are due at `now` (all of them with `all`), with
    /// their digests taken from the buffer.
    pub fn due(&mut self, now: Instant, all: bool) -> Vec<Held> {
        let mut out = Vec::new();
        while self.held.front().is_some_and(|h| all || h.due <= now) {
            if let Some(mut h) = self.held.pop_front() {
                let more = self.buffer.take(&h.span.log_key, now);
                h.logs.extend(more);
                out.push(h);
            }
        }
        out
    }

    /// Holds a span; returns the oldest held span when full, to be
    /// recorded now.
    pub fn hold(&mut self, h: Held) -> Option<Held> {
        self.held.push_back(h);
        if self.held.len() > self.max_held {
            let mut old = self.held.pop_front()?;
            let more = self.buffer.take(&old.span.log_key, Instant::now());
            old.logs.extend(more);
            return Some(old);
        }
        None
    }
}

/// Hashes of an event that log records can give: `(part, member prefix)`.
/// `mcp.result` repeats the arguments hash of its `mcp.call`.
fn parts_of(kind: &Kind) -> &'static [(Part, &'static str)] {
    match kind {
        Kind::LlmRequest => &[(Part::Input, "body")],
        Kind::LlmResponse => &[(Part::Output, "body")],
        Kind::McpCall => &[(Part::Input, "args")],
        Kind::McpResult => &[(Part::Input, "args"), (Part::Output, "result")],
        _ => &[],
    }
}

/// Whether an event still lacks content that log records could give.
pub fn needs_logs(events: &[Declared], logs: &[LogDigest]) -> bool {
    events.iter().any(|e| {
        parts_of(&e.kind).iter().any(|(part, prefix)| {
            e.data.get(&format!("{prefix}_missing")) == Some(&Value::Bool(true))
                && !logs.iter().any(|d| d.part == *part)
        })
    })
}

/// The hash of a span's content folded with its log records.
pub fn folded_hash(span_hash: Option<&str>, digests: &[&str]) -> String {
    let v = json!({"span": span_hash, "logs": digests});
    sha256_b64(&undenia_format::jcs::to_vec(&v))
}

/// Folds the digests into the events' hashes; returns the digests used.
pub fn attach(events: &mut [Declared], mut logs: Vec<LogDigest>) -> usize {
    logs.sort_by_key(|d| (d.time, d.seq));
    let parts: Vec<Part> = events
        .iter()
        .flat_map(|e| parts_of(&e.kind).iter().map(|(p, _)| *p))
        .collect();
    let used = logs.iter().filter(|d| parts.contains(&d.part)).count();
    for e in events.iter_mut() {
        for &(part, prefix) in parts_of(&e.kind) {
            fold(e, &logs, part, prefix);
        }
    }
    used
}

/// Folds the digests of `part` into the `<prefix>_*` members of `e`.
fn fold(e: &mut Declared, logs: &[LogDigest], part: Part, prefix: &str) {
    let mine: Vec<&str> = logs
        .iter()
        .filter(|d| d.part == part)
        .map(|d| d.sha256.as_str())
        .collect();
    if mine.is_empty() {
        return;
    }
    let missing_key = format!("{prefix}_missing");
    let sha_key = format!("{prefix}_sha256");
    let span_hash = if e.data.get(&missing_key) == Some(&Value::Bool(true)) {
        None
    } else {
        e.data
            .get(&sha_key)
            .and_then(Value::as_str)
            .map(str::to_owned)
    };
    e.data
        .insert(sha_key, json!(folded_hash(span_hash.as_deref(), &mine)));
    e.data.remove(&missing_key);
    e.data
        .insert(format!("{prefix}_log_records"), json!(mine.len()));
    if logs.iter().any(|d| d.part == part && d.truncated) {
        e.data.insert(format!("{prefix}_truncated"), json!(true));
    }
}

/// Outcome of one logs request.
#[derive(Debug, Default, PartialEq, Eq)]
pub struct LogsMapped {
    /// Records in the request.
    pub received: usize,
    /// GenAI records buffered (as digests).
    pub buffered: usize,
    /// Records that are not GenAI content, or not linked to a span.
    pub ignored: usize,
    /// Records refused (content in clear with `otlp.content: reject`).
    pub rejected: usize,
}

/// Number of records in a request.
pub fn record_count(req: &ExportLogsServiceRequest) -> usize {
    req.resource_logs
        .iter()
        .flat_map(|r| &r.scope_logs)
        .map(|s| s.log_records.len())
        .sum()
}

/// Reduces every GenAI record of a request to digests in `buf`.
pub fn map_logs(
    req: &ExportLogsServiceRequest,
    agent: &AgentKey,
    policy: ContentPolicy,
    buf: &mut LogBuffer,
    now: Instant,
) -> LogsMapped {
    let mut out = LogsMapped::default();
    let mut any = false;
    for rl in &req.resource_logs {
        for sl in &rl.scope_logs {
            for r in &sl.log_records {
                out.received += 1;
                let d = digests(r);
                if d.is_empty() {
                    out.ignored += 1;
                    any |= is_codex_record(r) && policy != ContentPolicy::Reject;
                    continue;
                }
                if policy == ContentPolicy::Reject {
                    out.rejected += 1;
                    continue;
                }
                let Some(key) = mapping::log_key(agent, &r.trace_id, &r.span_id) else {
                    out.ignored += 1;
                    continue;
                };
                let time = if r.time_unix_nano > 0 {
                    r.time_unix_nano
                } else {
                    r.observed_time_unix_nano
                };
                let cut = is_codex_tool_result(r) && codex_output_truncated(r);
                for (part, sha) in d {
                    buf.push_digest(key, part, time, sha, cut && part == Part::Output, now);
                }
                out.buffered += 1;
                any = true;
            }
        }
    }
    if any {
        buf.mark_active(*agent, now);
    }
    out
}
