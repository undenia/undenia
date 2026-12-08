// SPDX-License-Identifier: Apache-2.0

//! Declared events from the SDKs (`POST /v1/declared`).
//!
//! The SDKs send `{"events":[...]}` where each event is the envelope
//! `{"v":1,"type":"declared","id","time","kind","agent":{"id","name"},"data","sdk"}`
//! (see `sdks/python/src/undenia/client.py`). As in the sensor's SDK socket,
//! only `llm.*`, `mcp.*` and `approval.*` kinds are accepted; what the agent
//! declares about itself (`id`, `time`, `agent.id`, `sdk`) is kept in `data`
//! under `declared_*` and never trusted for attribution: the event is
//! attributed to the agent of the gateway token. `data.source = "declared"`
//! tells these events apart from what the gateway observed itself.

use serde_json::{json, Map, Value};
use undenia_format::Kind;

/// Most events in one request.
pub const MAX_EVENTS: usize = 1000;
/// Kind families accepted from SDKs.
pub const ALLOWED_PREFIXES: &[&str] = &["llm.", "mcp.", "approval."];
/// Strings longer than this are truncated (SPEC §3).
pub const MAX_STRING_BYTES: usize = 64 * 1024;
/// Maximum nesting depth of `data`.
pub const MAX_DEPTH: usize = 16;

const RESERVED: &[&str] = &[
    "source",
    "declared_id",
    "declared_time",
    "declared_agent_id",
    "sdk",
];

/// One validated declared event.
#[derive(Clone, Debug, PartialEq)]
pub struct Declared {
    /// Event kind.
    pub kind: Kind,
    /// Sanitized data, with the `declared_*` members and `source`.
    pub data: Map<String, Value>,
}

/// Parses the request body. Fails on the first invalid event, with its index.
pub fn parse_batch(body: &[u8]) -> Result<Vec<Declared>, String> {
    let v: Value = serde_json::from_slice(body).map_err(|_| "body is not JSON".to_owned())?;
    let Value::Object(mut root) = v else {
        return Err("body must be an object".into());
    };
    let Some(Value::Array(events)) = root.remove("events") else {
        return Err("missing events array".into());
    };
    if !root.is_empty() {
        return Err("unknown member".into());
    }
    if events.len() > MAX_EVENTS {
        return Err(format!("at most {MAX_EVENTS} events per request"));
    }
    events
        .into_iter()
        .enumerate()
        .map(|(i, e)| parse_event(e).map_err(|m| format!("event {i}: {m}")))
        .collect()
}

fn short(v: Option<Value>, field: &str) -> Result<Option<String>, String> {
    match v {
        None | Some(Value::Null) => Ok(None),
        Some(Value::String(s)) if s.len() <= 256 => Ok(Some(s)),
        Some(_) => Err(format!("{field} must be a short string")),
    }
}

/// Parses one envelope.
pub fn parse_event(v: Value) -> Result<Declared, String> {
    let Value::Object(mut m) = v else {
        return Err("not an object".into());
    };
    match (m.remove("v"), m.remove("type")) {
        (Some(Value::Number(n)), Some(Value::String(t)))
            if n.as_u64() == Some(1) && t == "declared" => {}
        _ => return Err("unsupported envelope (expected v 1, type declared)".into()),
    }
    let mut declared = Map::new();
    declared.insert("source".into(), json!("declared"));
    if let Some(id) = short(m.remove("id"), "id")? {
        declared.insert("declared_id".into(), Value::String(id));
    }
    if let Some(t) = short(m.remove("time"), "time")? {
        declared.insert("declared_time".into(), Value::String(t));
    }
    match m.remove("agent") {
        None | Some(Value::Null) => {}
        Some(Value::Object(mut a)) => {
            if let Some(id) = short(a.remove("id"), "agent.id")? {
                declared.insert("declared_agent_id".into(), Value::String(id));
            }
        }
        Some(_) => return Err("agent must be an object".into()),
    }
    match m.remove("sdk") {
        None | Some(Value::Null) => {}
        Some(Value::Object(sdk)) => {
            let mut clean = Map::new();
            for k in ["name", "version"] {
                if let Some(v) = short(sdk.get(k).cloned(), "sdk")? {
                    clean.insert(k.into(), Value::String(v));
                }
            }
            declared.insert("sdk".into(), Value::Object(clean));
        }
        Some(_) => return Err("sdk must be an object".into()),
    }
    let kind = match m.remove("kind") {
        Some(Value::String(k)) => k,
        _ => return Err("missing kind".into()),
    };
    if !ALLOWED_PREFIXES.iter().any(|p| kind.starts_with(p)) {
        return Err("kind not allowed from SDKs".into());
    }
    let kind = Kind::parse(&kind).map_err(|_| "invalid kind".to_owned())?;
    let mut data = match m.remove("data") {
        Some(Value::Object(d)) => Value::Object(d),
        None => Value::Object(Map::new()),
        Some(_) => return Err("data must be an object".into()),
    };
    if !m.is_empty() {
        return Err("unknown member".into());
    }
    let mut truncated = false;
    sanitize(&mut data, 0, &mut truncated)?;
    let Value::Object(mut data) = data else {
        return Err("data must be an object".into());
    };
    for r in RESERVED {
        data.remove(*r);
    }
    data.extend(declared);
    if truncated {
        data.insert("truncated".into(), Value::Bool(true));
    }
    Ok(Declared { kind, data })
}

/// Applies the number and string rules of SPEC §3: integers within ±(2^53−1),
/// other numbers as strings, long strings truncated.
fn sanitize(v: &mut Value, depth: usize, truncated: &mut bool) -> Result<(), String> {
    if depth > MAX_DEPTH {
        return Err("data nested too deeply".into());
    }
    match v {
        Value::Number(n) => {
            let safe = undenia_format::MAX_SAFE_INTEGER;
            let ok = n.as_u64().is_some_and(|x| x <= safe)
                || n.as_i64().is_some_and(|x| x.unsigned_abs() <= safe);
            if !ok {
                *v = Value::String(n.to_string());
            }
        }
        Value::String(s) => {
            if s.len() > MAX_STRING_BYTES {
                let cut = crate::util::truncate_utf8(s, MAX_STRING_BYTES).len();
                s.truncate(cut);
                *truncated = true;
            }
        }
        Value::Array(a) => {
            for x in a {
                sanitize(x, depth + 1, truncated)?;
            }
        }
        Value::Object(o) => {
            for (_, x) in o.iter_mut() {
                sanitize(x, depth + 1, truncated)?;
            }
        }
        Value::Bool(_) | Value::Null => {}
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use proptest::prelude::*;

    fn envelope(kind: &str) -> Value {
        json!({
            "v": 1, "type": "declared", "id": "0190a5b2-0000-7000-8000-000000000001",
            "time": "2026-12-08T16:21:00.000000000Z", "kind": kind,
            "agent": {"id": "claimed-agent", "name": "x"},
            "data": {"provider": "openai", "model": "gpt-4o", "tokens_in": 12, "temp": 0.7,
                     "source": "observed", "big": 1u64 << 60},
            "sdk": {"name": "undenia-python", "version": "0.1.0", "extra": 1}
        })
    }

    #[test]
    fn parses_sdk_envelope() {
        let body = serde_json::to_vec(&json!({"events": [envelope("llm.request")]})).unwrap();
        let v = parse_batch(&body).unwrap();
        assert_eq!(v.len(), 1);
        let d = &v[0].data;
        assert_eq!(v[0].kind, Kind::LlmRequest);
        assert_eq!(d["source"], "declared");
        assert_eq!(d["declared_agent_id"], "claimed-agent");
        assert_eq!(d["temp"], "0.7");
        assert_eq!(d["big"], (1u64 << 60).to_string());
        assert_eq!(d["tokens_in"], 12);
        assert_eq!(
            d["sdk"],
            json!({"name": "undenia-python", "version": "0.1.0"})
        );
    }

    #[test]
    fn rejects_bad_events() {
        for bad in [
            envelope("process.exec"),
            envelope("sensor.started"),
            json!({"v": 2, "type": "declared", "kind": "llm.request"}),
            json!({"v": 1, "type": "declared", "kind": "llm.request", "extra": 1}),
            json!({"v": 1, "type": "declared", "kind": "llm.request", "data": []}),
            json!("x"),
        ] {
            let body = serde_json::to_vec(&json!({"events": [bad]})).unwrap();
            assert!(parse_batch(&body).is_err());
        }
        assert!(parse_batch(b"[]").is_err());
        assert!(parse_batch(br#"{"events":[],"x":1}"#).is_err());
        let many: Vec<Value> = (0..=MAX_EVENTS).map(|_| envelope("mcp.call")).collect();
        assert!(parse_batch(&serde_json::to_vec(&json!({"events": many})).unwrap()).is_err());
    }

    proptest! {
        #[test]
        fn arbitrary_input_never_panics(b in proptest::collection::vec(any::<u8>(), 0..512)) {
            let _ = parse_batch(&b);
        }

        #[test]
        fn accepted_data_is_chainable(n in any::<i64>(), s in ".{0,50}") {
            let mut e = envelope("mcp.result");
            e["data"] = json!({"n": n, "s": s, "nested": {"f": 1.5}});
            let d = parse_event(e).unwrap();
            prop_assert!(undenia_format::json::check_value(&Value::Object(d.data)).is_ok());
        }
    }
}
