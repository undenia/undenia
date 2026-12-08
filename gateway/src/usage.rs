// SPDX-License-Identifier: Apache-2.0

//! Extraction of model name and token usage from provider requests and
//! responses, including Server-Sent Events streams parsed incrementally.
//!
//! Supported shapes (all optional, unknown shapes yield zeros):
//! - OpenAI Chat Completions: `usage.prompt_tokens`, `usage.completion_tokens`
//!   (in the last chunk when streaming with `stream_options.include_usage`);
//! - OpenAI Responses: `usage.input_tokens`, `usage.output_tokens`, nested in
//!   `response` for `response.completed` stream events;
//! - Anthropic Messages: `usage.input_tokens`, `usage.output_tokens`, nested
//!   in `message` for `message_start` and at top level for `message_delta`.

use serde::Deserialize;
use serde_json::Value;

/// Longest SSE line kept; longer lines are skipped.
pub const MAX_SSE_LINE: usize = 1 << 20;
/// Longest model name kept.
pub const MAX_MODEL_BYTES: usize = 256;

/// Fields of interest in a request body.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct RequestInfo {
    /// Requested model.
    pub model: String,
    /// Whether streaming was requested.
    pub stream: bool,
}

/// Reads `model` and `stream` from a JSON request body.
pub fn request_info(body: &[u8]) -> RequestInfo {
    #[derive(Deserialize)]
    struct R {
        #[serde(default)]
        model: Option<Value>,
        #[serde(default)]
        stream: Option<Value>,
    }
    match serde_json::from_slice::<R>(body) {
        Ok(r) => RequestInfo {
            model: r
                .model
                .as_ref()
                .and_then(Value::as_str)
                .map(clean_model)
                .unwrap_or_default(),
            stream: r.stream.as_ref().and_then(Value::as_bool).unwrap_or(false),
        },
        Err(_) => RequestInfo::default(),
    }
}

fn clean_model(s: &str) -> String {
    crate::util::sanitize(
        crate::util::truncate_utf8(s, MAX_MODEL_BYTES),
        MAX_MODEL_BYTES,
    )
}

/// Usage collected from a response.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Usage {
    /// Model reported by the provider.
    pub model: String,
    /// Provider response identifier.
    pub response_id: String,
    /// Input tokens.
    pub tokens_in: u64,
    /// Output tokens.
    pub tokens_out: u64,
}

impl Usage {
    /// Updates from one JSON object (a full response or one stream event).
    pub fn absorb(&mut self, v: &Value) {
        let Some(obj) = v.as_object() else { return };
        for container in [Some(v), obj.get("message"), obj.get("response")]
            .into_iter()
            .flatten()
        {
            if let Some(u) = container.get("usage") {
                let input = num(u, "input_tokens").or_else(|| num(u, "prompt_tokens"));
                let output = num(u, "output_tokens").or_else(|| num(u, "completion_tokens"));
                if let Some(i) = input {
                    self.tokens_in = self.tokens_in.max(i);
                }
                if let Some(o) = output {
                    self.tokens_out = self.tokens_out.max(o);
                }
            }
            if self.model.is_empty() {
                if let Some(m) = container.get("model").and_then(Value::as_str) {
                    self.model = clean_model(m);
                }
            }
            if self.response_id.is_empty() {
                if let Some(id) = container.get("id").and_then(Value::as_str) {
                    self.response_id = crate::util::sanitize(id, 128);
                }
            }
        }
    }
}

fn num(v: &Value, k: &str) -> Option<u64> {
    v.get(k)
        .and_then(Value::as_u64)
        .map(|n| n.min(undenia_format::MAX_SAFE_INTEGER))
}

/// Parses a complete (non-streamed) JSON response.
pub fn response_usage(body: &[u8]) -> Usage {
    let mut u = Usage::default();
    if let Ok(v) = serde_json::from_slice::<Value>(body) {
        u.absorb(&v);
    }
    u
}

/// Incremental parser for `text/event-stream` bodies. Feed it chunks in any
/// split; it only looks at `data:` lines holding JSON.
#[derive(Debug, Default)]
pub struct SseUsage {
    line: Vec<u8>,
    skipping: bool,
    /// Usage found so far.
    pub usage: Usage,
    /// Events seen.
    pub events: u64,
}

impl SseUsage {
    /// Consumes a chunk.
    pub fn feed(&mut self, mut chunk: &[u8]) {
        while !chunk.is_empty() {
            match chunk.iter().position(|b| *b == b'\n') {
                Some(pos) => {
                    self.push(&chunk[..pos]);
                    self.end_line();
                    chunk = &chunk[pos + 1..];
                }
                None => {
                    self.push(chunk);
                    chunk = &[];
                }
            }
        }
    }

    /// Processes a last line without trailing newline.
    pub fn finish(&mut self) {
        if !self.line.is_empty() || self.skipping {
            self.end_line();
        }
    }

    fn push(&mut self, part: &[u8]) {
        if self.skipping {
            return;
        }
        if self.line.len() + part.len() > MAX_SSE_LINE {
            self.skipping = true;
            self.line.clear();
            return;
        }
        self.line.extend_from_slice(part);
    }

    fn end_line(&mut self) {
        if self.skipping {
            self.skipping = false;
            self.line.clear();
            return;
        }
        let mut line = std::mem::take(&mut self.line);
        if line.last() == Some(&b'\r') {
            line.pop();
        }
        if let Some(rest) = line.strip_prefix(b"data:") {
            let data = rest.strip_prefix(b" ").unwrap_or(rest);
            if data.first() == Some(&b'{') {
                if let Ok(v) = serde_json::from_slice::<Value>(data) {
                    self.events += 1;
                    self.usage.absorb(&v);
                }
            }
        }
        line.clear();
        self.line = line;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use proptest::prelude::*;

    const OPENAI_CHAT_SSE: &str = "data: {\"id\":\"chatcmpl-1\",\"object\":\"chat.completion.chunk\",\"model\":\"gpt-4o-2024-08-06\",\"choices\":[{\"index\":0,\"delta\":{\"content\":\"Hi\"}}]}\n\n\
data: {\"id\":\"chatcmpl-1\",\"object\":\"chat.completion.chunk\",\"model\":\"gpt-4o-2024-08-06\",\"choices\":[],\"usage\":{\"prompt_tokens\":12,\"completion_tokens\":3,\"total_tokens\":15}}\n\n\
data: [DONE]\n\n";

    const ANTHROPIC_SSE: &str = "event: message_start\r\n\
data: {\"type\":\"message_start\",\"message\":{\"id\":\"msg_1\",\"model\":\"claude-sonnet-4-5\",\"usage\":{\"input_tokens\":25,\"output_tokens\":1}}}\r\n\r\n\
event: content_block_delta\r\n\
data: {\"type\":\"content_block_delta\",\"index\":0,\"delta\":{\"type\":\"text_delta\",\"text\":\"Hello\"}}\r\n\r\n\
event: message_delta\r\n\
data: {\"type\":\"message_delta\",\"delta\":{\"stop_reason\":\"end_turn\"},\"usage\":{\"output_tokens\":15}}\r\n\r\n\
event: message_stop\r\n\
data: {\"type\":\"message_stop\"}\r\n\r\n";

    const RESPONSES_SSE: &str = "event: response.created\n\
data: {\"type\":\"response.created\",\"response\":{\"id\":\"resp_1\",\"model\":\"gpt-5\"}}\n\n\
event: response.completed\n\
data: {\"type\":\"response.completed\",\"response\":{\"id\":\"resp_1\",\"model\":\"gpt-5\",\"usage\":{\"input_tokens\":40,\"output_tokens\":7}}}\n\n";

    fn parse_all(s: &str) -> Usage {
        let mut p = SseUsage::default();
        p.feed(s.as_bytes());
        p.finish();
        p.usage
    }

    #[test]
    fn openai_chat_stream() {
        let u = parse_all(OPENAI_CHAT_SSE);
        assert_eq!((u.tokens_in, u.tokens_out), (12, 3));
        assert_eq!(u.model, "gpt-4o-2024-08-06");
        assert_eq!(u.response_id, "chatcmpl-1");
    }

    #[test]
    fn anthropic_stream() {
        let u = parse_all(ANTHROPIC_SSE);
        assert_eq!((u.tokens_in, u.tokens_out), (25, 15));
        assert_eq!(u.model, "claude-sonnet-4-5");
        assert_eq!(u.response_id, "msg_1");
    }

    #[test]
    fn responses_stream() {
        let u = parse_all(RESPONSES_SSE);
        assert_eq!((u.tokens_in, u.tokens_out), (40, 7));
        assert_eq!(u.model, "gpt-5");
    }

    #[test]
    fn full_responses() {
        let u = response_usage(br#"{"id":"chatcmpl-9","model":"gpt-4o","usage":{"prompt_tokens":5,"completion_tokens":2}}"#);
        assert_eq!((u.tokens_in, u.tokens_out), (5, 2));
        let u = response_usage(br#"{"id":"msg_9","type":"message","model":"claude-opus-4-1","usage":{"input_tokens":8,"output_tokens":4}}"#);
        assert_eq!(
            (u.tokens_in, u.tokens_out, u.model.as_str()),
            (8, 4, "claude-opus-4-1")
        );
        assert_eq!(response_usage(b"not json"), Usage::default());
    }

    #[test]
    fn request_fields() {
        let r = request_info(br#"{"model":"gpt-4o","stream":true,"messages":[]}"#);
        assert_eq!(
            r,
            RequestInfo {
                model: "gpt-4o".into(),
                stream: true
            }
        );
        assert_eq!(request_info(b"{}"), RequestInfo::default());
        assert_eq!(request_info(br#"{"model":42}"#), RequestInfo::default());
        let long = format!(r#"{{"model":"{}"}}"#, "m".repeat(1000));
        assert_eq!(request_info(long.as_bytes()).model.len(), MAX_MODEL_BYTES);
    }

    #[test]
    fn overlong_line_is_skipped() {
        let mut p = SseUsage::default();
        p.feed(b"data: {\"usage\":{\"input_tokens\":");
        p.feed(&vec![b'1'; MAX_SSE_LINE + 10]);
        p.feed(b"}}\ndata: {\"usage\":{\"input_tokens\":2}}\n");
        assert_eq!(p.usage.tokens_in, 2);
    }

    proptest! {
        #[test]
        fn chunking_does_not_change_result(splits in proptest::collection::vec(0usize..2000, 0..20)) {
            for stream in [OPENAI_CHAT_SSE, ANTHROPIC_SSE, RESPONSES_SSE] {
                let bytes = stream.as_bytes();
                let mut cuts: Vec<usize> = splits.iter().map(|s| s % (bytes.len() + 1)).collect();
                cuts.sort_unstable();
                let mut p = SseUsage::default();
                let mut prev = 0;
                for c in cuts {
                    p.feed(&bytes[prev..c]);
                    prev = c;
                }
                p.feed(&bytes[prev..]);
                p.finish();
                prop_assert_eq!(p.usage, parse_all(stream));
            }
        }

        #[test]
        fn arbitrary_bytes_never_panic(chunks in proptest::collection::vec(proptest::collection::vec(any::<u8>(), 0..256), 0..16)) {
            let mut p = SseUsage::default();
            for c in &chunks { p.feed(c); }
            p.finish();
            let _ = response_usage(&chunks.concat());
            let _ = request_info(&chunks.concat());
        }

        #[test]
        fn token_counts_are_safe_integers(n in any::<u64>()) {
            let body = format!(r#"{{"usage":{{"input_tokens":{n},"output_tokens":{n}}}}}"#);
            let u = response_usage(body.as_bytes());
            prop_assert!(u.tokens_in <= undenia_format::MAX_SAFE_INTEGER);
        }
    }
}
