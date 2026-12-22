// SPDX-License-Identifier: Apache-2.0

//! OTLP/JSON decoding (`Content-Type: application/json`).
//!
//! The OTLP specification maps the protobuf messages to JSON with three
//! differences from the standard protobuf JSON mapping, all handled here:
//! trace and span identifiers are hexadecimal strings (not base64), enum
//! values are integers (names are accepted too), and field names are
//! lowerCamelCase (snake_case is accepted too). 64-bit integers may be
//! numbers or strings.
//!
//! Structural errors fail the whole request. A malformed identifier only
//! empties that identifier, so that the span is counted as rejected later.

use base64::Engine;
use serde_json::{Map, Value};

use super::proto::{
    any_value, AnyValue, ArrayValue, ExportLogsServiceRequest, ExportTraceServiceRequest,
    InstrumentationScope, KeyValue, KeyValueList, LogRecord, Resource, ResourceLogs, ResourceSpans,
    ScopeLogs, ScopeSpans, Span, SpanEvent, Status,
};

/// Deepest `AnyValue` nesting accepted.
pub const MAX_VALUE_DEPTH: usize = 32;

type R<T> = Result<T, String>;

/// Decodes an OTLP/JSON `ExportTraceServiceRequest`.
pub fn decode(body: &[u8]) -> R<ExportTraceServiceRequest> {
    let v: Value = serde_json::from_slice(body).map_err(|_| "body is not valid JSON".to_owned())?;
    let root = obj(&v, "request")?;
    let mut out = ExportTraceServiceRequest::default();
    for rs in arr(root, "resourceSpans", "resource_spans")? {
        out.resource_spans.push(resource_spans(rs)?);
    }
    Ok(out)
}

/// Decodes an OTLP/JSON `ExportLogsServiceRequest`.
pub fn decode_logs(body: &[u8]) -> R<ExportLogsServiceRequest> {
    let v: Value = serde_json::from_slice(body).map_err(|_| "body is not valid JSON".to_owned())?;
    let root = obj(&v, "request")?;
    let mut out = ExportLogsServiceRequest::default();
    for rl in arr(root, "resourceLogs", "resource_logs")? {
        out.resource_logs.push(resource_logs(rl)?);
    }
    Ok(out)
}

fn resource_logs(v: &Value) -> R<ResourceLogs> {
    let m = obj(v, "resourceLogs[]")?;
    let resource = match field(m, "resource", "resource") {
        None => None,
        Some(r) => Some(Resource {
            attributes: attributes(obj(r, "resource")?)?,
        }),
    };
    let mut scope_logs = Vec::new();
    for sl in arr(m, "scopeLogs", "scope_logs")? {
        let sm = obj(sl, "scopeLogs[]")?;
        let scope = match field(sm, "scope", "scope") {
            None => None,
            Some(s) => {
                let s = obj(s, "scope")?;
                Some(InstrumentationScope {
                    name: string(s, "name", "name")?,
                    version: string(s, "version", "version")?,
                })
            }
        };
        let mut log_records = Vec::new();
        for r in arr(sm, "logRecords", "log_records")? {
            log_records.push(log_record(r)?);
        }
        scope_logs.push(ScopeLogs {
            scope,
            log_records,
            schema_url: string(sm, "schemaUrl", "schema_url")?,
        });
    }
    Ok(ResourceLogs {
        resource,
        scope_logs,
        schema_url: string(m, "schemaUrl", "schema_url")?,
    })
}

fn log_record(v: &Value) -> R<LogRecord> {
    let m = obj(v, "logRecord")?;
    let body = match field(m, "body", "body") {
        None => None,
        Some(b) => Some(any(b, 0)?),
    };
    Ok(LogRecord {
        time_unix_nano: uint64(m, "timeUnixNano", "time_unix_nano")?,
        observed_time_unix_nano: uint64(m, "observedTimeUnixNano", "observed_time_unix_nano")?,
        body,
        attributes: attributes(m)?,
        trace_id: hex_id(m, "traceId", "trace_id"),
        span_id: hex_id(m, "spanId", "span_id"),
        event_name: string(m, "eventName", "event_name")?,
    })
}

fn obj<'a>(v: &'a Value, what: &str) -> R<&'a Map<String, Value>> {
    v.as_object()
        .ok_or_else(|| format!("{what} must be an object"))
}

fn field<'a>(m: &'a Map<String, Value>, camel: &str, snake: &str) -> Option<&'a Value> {
    m.get(camel)
        .or_else(|| m.get(snake))
        .filter(|v| !v.is_null())
}

fn arr<'a>(m: &'a Map<String, Value>, camel: &str, snake: &str) -> R<&'a [Value]> {
    match field(m, camel, snake) {
        None => Ok(&[]),
        Some(Value::Array(a)) => Ok(a),
        Some(_) => Err(format!("{camel} must be an array")),
    }
}

fn string(m: &Map<String, Value>, camel: &str, snake: &str) -> R<String> {
    match field(m, camel, snake) {
        None => Ok(String::new()),
        Some(Value::String(s)) => Ok(s.clone()),
        Some(_) => Err(format!("{camel} must be a string")),
    }
}

/// A 64-bit unsigned integer written as a number or a decimal string.
fn uint64(m: &Map<String, Value>, camel: &str, snake: &str) -> R<u64> {
    match field(m, camel, snake) {
        None => Ok(0),
        Some(Value::Number(n)) => n.as_u64().ok_or_else(|| format!("{camel} is not a u64")),
        Some(Value::String(s)) => s.parse().map_err(|_| format!("{camel} is not a u64")),
        Some(_) => Err(format!("{camel} must be an integer")),
    }
}

fn int64(v: &Value) -> R<i64> {
    match v {
        Value::Number(n) => n
            .as_i64()
            .ok_or_else(|| "intValue is not an i64".to_owned()),
        Value::String(s) => s.parse().map_err(|_| "intValue is not an i64".to_owned()),
        _ => Err("intValue must be an integer".into()),
    }
}

/// An enum written as an integer or by its name (`STATUS_CODE_ERROR`).
fn enum_value(m: &Map<String, Value>, camel: &str, names: &[&str]) -> R<i32> {
    match m.get(camel) {
        None | Some(Value::Null) => Ok(0),
        Some(Value::Number(n)) => n
            .as_i64()
            .and_then(|x| i32::try_from(x).ok())
            .ok_or_else(|| format!("{camel} is not an enum value")),
        Some(Value::String(s)) => Ok(names
            .iter()
            .position(|n| n == s)
            .and_then(|i| i32::try_from(i).ok())
            .unwrap_or(0)),
        Some(_) => Err(format!("{camel} must be an enum value")),
    }
}

/// Hexadecimal identifier; anything malformed gives an empty identifier.
fn hex_id(m: &Map<String, Value>, camel: &str, snake: &str) -> Vec<u8> {
    let Some(Value::String(s)) = field(m, camel, snake) else {
        return Vec::new();
    };
    decode_hex(s).unwrap_or_default()
}

/// Decodes lowercase or uppercase hexadecimal.
pub fn decode_hex(s: &str) -> Option<Vec<u8>> {
    if !s.len().is_multiple_of(2) {
        return None;
    }
    s.as_bytes()
        .chunks(2)
        .map(|p| {
            let hi = char::from(p[0]).to_digit(16)?;
            let lo = char::from(p[1]).to_digit(16)?;
            u8::try_from(hi * 16 + lo).ok()
        })
        .collect()
}

fn resource_spans(v: &Value) -> R<ResourceSpans> {
    let m = obj(v, "resourceSpans[]")?;
    let resource = match field(m, "resource", "resource") {
        None => None,
        Some(r) => Some(Resource {
            attributes: attributes(obj(r, "resource")?)?,
        }),
    };
    let mut scope_spans = Vec::new();
    for ss in arr(m, "scopeSpans", "scope_spans")? {
        scope_spans.push(scope(ss)?);
    }
    Ok(ResourceSpans {
        resource,
        scope_spans,
        schema_url: string(m, "schemaUrl", "schema_url")?,
    })
}

fn scope(v: &Value) -> R<ScopeSpans> {
    let m = obj(v, "scopeSpans[]")?;
    let scope = match field(m, "scope", "scope") {
        None => None,
        Some(s) => {
            let s = obj(s, "scope")?;
            Some(InstrumentationScope {
                name: string(s, "name", "name")?,
                version: string(s, "version", "version")?,
            })
        }
    };
    let mut spans = Vec::new();
    for s in arr(m, "spans", "spans")? {
        spans.push(span(s)?);
    }
    Ok(ScopeSpans {
        scope,
        spans,
        schema_url: string(m, "schemaUrl", "schema_url")?,
    })
}

const SPAN_KINDS: &[&str] = &[
    "SPAN_KIND_UNSPECIFIED",
    "SPAN_KIND_INTERNAL",
    "SPAN_KIND_SERVER",
    "SPAN_KIND_CLIENT",
    "SPAN_KIND_PRODUCER",
    "SPAN_KIND_CONSUMER",
];
const STATUS_CODES: &[&str] = &["STATUS_CODE_UNSET", "STATUS_CODE_OK", "STATUS_CODE_ERROR"];

fn span(v: &Value) -> R<Span> {
    let m = obj(v, "span")?;
    let mut events = Vec::new();
    for e in arr(m, "events", "events")? {
        let e = obj(e, "event")?;
        events.push(SpanEvent {
            time_unix_nano: uint64(e, "timeUnixNano", "time_unix_nano")?,
            name: string(e, "name", "name")?,
            attributes: attributes(e)?,
        });
    }
    let status = match field(m, "status", "status") {
        None => None,
        Some(s) => {
            let s = obj(s, "status")?;
            Some(Status {
                message: string(s, "message", "message")?,
                code: enum_value(s, "code", STATUS_CODES)?,
            })
        }
    };
    Ok(Span {
        trace_id: hex_id(m, "traceId", "trace_id"),
        span_id: hex_id(m, "spanId", "span_id"),
        parent_span_id: hex_id(m, "parentSpanId", "parent_span_id"),
        name: string(m, "name", "name")?,
        kind: enum_value(m, "kind", SPAN_KINDS)?,
        start_time_unix_nano: uint64(m, "startTimeUnixNano", "start_time_unix_nano")?,
        end_time_unix_nano: uint64(m, "endTimeUnixNano", "end_time_unix_nano")?,
        attributes: attributes(m)?,
        events,
        status,
    })
}

fn attributes(m: &Map<String, Value>) -> R<Vec<KeyValue>> {
    arr(m, "attributes", "attributes")?
        .iter()
        .map(|kv| key_value(kv, 0))
        .collect()
}

fn key_value(v: &Value, depth: usize) -> R<KeyValue> {
    let m = obj(v, "attribute")?;
    let key = match m.get("key") {
        Some(Value::String(k)) => k.clone(),
        _ => return Err("attribute key must be a string".into()),
    };
    let value = match m.get("value") {
        None | Some(Value::Null) => None,
        Some(v) => Some(any(v, depth)?),
    };
    Ok(KeyValue { key, value })
}

fn any(v: &Value, depth: usize) -> R<AnyValue> {
    if depth > MAX_VALUE_DEPTH {
        return Err("attribute value nested too deeply".into());
    }
    let m = obj(v, "attribute value")?;
    use any_value::Value as V;
    let value = if let Some(s) = field(m, "stringValue", "string_value") {
        Some(V::StringValue(
            s.as_str().ok_or("stringValue must be a string")?.to_owned(),
        ))
    } else if let Some(b) = field(m, "boolValue", "bool_value") {
        Some(V::BoolValue(b.as_bool().ok_or("boolValue must be a bool")?))
    } else if let Some(i) = field(m, "intValue", "int_value") {
        Some(V::IntValue(int64(i)?))
    } else if let Some(d) = field(m, "doubleValue", "double_value") {
        let x = match d {
            Value::Number(n) => n.as_f64().ok_or("doubleValue is not a number")?,
            // Non-finite doubles are written as strings in protobuf JSON.
            Value::String(s) => match s.as_str() {
                "NaN" => f64::NAN,
                "Infinity" => f64::INFINITY,
                "-Infinity" => f64::NEG_INFINITY,
                other => other.parse().map_err(|_| "doubleValue is not a number")?,
            },
            _ => return Err("doubleValue must be a number".into()),
        };
        Some(V::DoubleValue(x))
    } else if let Some(a) = field(m, "arrayValue", "array_value") {
        let a = obj(a, "arrayValue")?;
        let values = arr(a, "values", "values")?
            .iter()
            .map(|x| any(x, depth + 1))
            .collect::<R<Vec<_>>>()?;
        Some(V::ArrayValue(ArrayValue { values }))
    } else if let Some(l) = field(m, "kvlistValue", "kvlist_value") {
        let l = obj(l, "kvlistValue")?;
        let values = arr(l, "values", "values")?
            .iter()
            .map(|x| key_value(x, depth + 1))
            .collect::<R<Vec<_>>>()?;
        Some(V::KvlistValue(KeyValueList { values }))
    } else if let Some(b) = field(m, "bytesValue", "bytes_value") {
        let s = b.as_str().ok_or("bytesValue must be a string")?;
        let bytes = base64::engine::general_purpose::STANDARD
            .decode(s)
            .map_err(|_| "bytesValue is not base64")?;
        Some(V::BytesValue(bytes))
    } else {
        None
    };
    Ok(AnyValue { value })
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn decodes_camel_case_request() {
        let body = json!({"resourceSpans": [{
            "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "app"}}]},
            "scopeSpans": [{
                "scope": {"name": "s", "version": "1"},
                "schemaUrl": "https://opentelemetry.io/schemas/1.37.0",
                "spans": [{
                    "traceId": "5B8EFFF798038103D269B633813FC60C",
                    "spanId": "eee19b7ec3c1b174", "parentSpanId": "",
                    "name": "chat gpt-4o", "kind": 3,
                    "startTimeUnixNano": "1544712660000000000", "endTimeUnixNano": 1544712661000000000u64,
                    "attributes": [
                        {"key": "i", "value": {"intValue": "9007199254740993"}},
                        {"key": "d", "value": {"doubleValue": "NaN"}},
                        {"key": "b", "value": {"bytesValue": "AAE="}},
                        {"key": "a", "value": {"arrayValue": {"values": [{"boolValue": true}, {}]}}},
                        {"key": "k", "value": {"kvlistValue": {"values": [{"key": "x", "value": {"intValue": 1}}]}}},
                        {"key": "n"}
                    ],
                    "events": [{"timeUnixNano": "1", "name": "e", "attributes": []}],
                    "status": {"code": "STATUS_CODE_ERROR", "message": "m"}
                }]
            }]
        }]});
        let r = decode(&serde_json::to_vec(&body).unwrap()).unwrap();
        let s = &r.resource_spans[0].scope_spans[0].spans[0];
        assert_eq!(s.trace_id.len(), 16);
        assert_eq!(s.span_id.len(), 8);
        assert!(s.parent_span_id.is_empty());
        assert_eq!(s.kind, 3);
        assert_eq!(s.end_time_unix_nano, 1_544_712_661_000_000_000);
        assert_eq!(s.status.as_ref().unwrap().code, 2);
        assert_eq!(s.attributes.len(), 6);
        assert_eq!(
            s.attributes[0].value.as_ref().unwrap().value,
            Some(any_value::Value::IntValue(9_007_199_254_740_993))
        );
        assert!(s.attributes[5].value.is_none());
    }

    #[test]
    fn snake_case_and_bad_ids() {
        let body = br#"{"resource_spans":[{"scope_spans":[{"spans":[{"trace_id":"zz","span_id":"abc","kind":"SPAN_KIND_CLIENT"}]}]}]}"#;
        let r = decode(body).unwrap();
        let s = &r.resource_spans[0].scope_spans[0].spans[0];
        assert!(s.trace_id.is_empty());
        assert!(s.span_id.is_empty());
        assert_eq!(s.kind, 3);
    }

    #[test]
    fn rejects_structural_errors() {
        for bad in [
            &b"not json"[..],
            b"[]",
            br#"{"resourceSpans":{}}"#,
            br#"{"resourceSpans":[{"scopeSpans":[{"spans":[{"name":1}]}]}]}"#,
            br#"{"resourceSpans":[{"scopeSpans":[{"spans":[{"attributes":[{"key":1}]}]}]}]}"#,
            br#"{"resourceSpans":[{"scopeSpans":[{"spans":[{"attributes":[{"key":"a","value":{"intValue":1.5}}]}]}]}]}"#,
            br#"{"resourceSpans":[{"scopeSpans":[{"spans":[{"startTimeUnixNano":-1}]}]}]}"#,
            br#"{"resourceSpans":[{"scopeSpans":[{"spans":[{"attributes":[{"key":"a","value":{"bytesValue":"!"}}]}]}]}]}"#,
        ] {
            assert!(decode(bad).is_err(), "{}", String::from_utf8_lossy(bad));
        }
    }

    #[test]
    fn rejects_deep_values() {
        let mut v = json!({"stringValue": "x"});
        for _ in 0..(MAX_VALUE_DEPTH + 2) {
            v = json!({"arrayValue": {"values": [v]}});
        }
        let body = json!({"resourceSpans": [{"scopeSpans": [{"spans": [{"attributes": [{"key": "a", "value": v}]}]}]}]});
        assert!(decode(&serde_json::to_vec(&body).unwrap()).is_err());
    }

    #[test]
    fn hex() {
        assert_eq!(decode_hex("0aFF"), Some(vec![10, 255]));
        assert_eq!(decode_hex("0"), None);
        assert_eq!(decode_hex("zz"), None);
        assert_eq!(decode_hex("é0"), None);
    }
}
