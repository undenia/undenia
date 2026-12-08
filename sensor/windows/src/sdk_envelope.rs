// SPDX-License-Identifier: Apache-2.0

//! Messages received on the SDK named pipe.
//!
//! Two forms are accepted, one JSON object per line:
//!
//! - the envelope written by the Undenia SDKs (Python, TypeScript):
//!   `{"v":1,"type":"declared","id":…,"time":…,"kind":…,"agent":{"id":…,"name":…},"data":{…},"sdk":{…}}`;
//! - the core's local form: `{"kind":…,"data":{…},"agent_name":…}`.
//!
//! Both end up in `undenia_sensor_core::sdk::parse_message`, which enforces
//! the allowed kinds (`llm.*`, `mcp.*`, `approval.*`) and the SPEC §3 rules.
//! The identity of the sender comes from the pipe (client process id), never
//! from the message: `agent` is only a display hint, and `id`/`time` from the
//! SDK are informational (the sensor stamps its own).

use serde_json::{Map, Value};
use undenia_sensor_core::model::{AppEvent, PeerCred};
use undenia_sensor_core::SensorError;

/// Members allowed in the SDK envelope.
const ENVELOPE_MEMBERS: &[&str] = &["v", "type", "id", "time", "kind", "agent", "data", "sdk"];

/// Parses one line from the pipe.
pub fn parse_line(line: &[u8], peer: PeerCred) -> Result<AppEvent, SensorError> {
    let bad = |m: &str| SensorError::AppEvent(m.into());
    let v: Value = serde_json::from_slice(line).map_err(|_| bad("not a JSON object"))?;
    let Value::Object(mut m) = v else {
        return Err(bad("not a JSON object"));
    };
    if !m.contains_key("type") {
        return undenia_sensor_core::sdk::parse_message(line, peer);
    }
    if let Some(k) = m.keys().find(|k| !ENVELOPE_MEMBERS.contains(&k.as_str())) {
        return Err(SensorError::AppEvent(format!("unknown member {k:?}")));
    }
    if m.get("v") != Some(&Value::from(1)) {
        return Err(bad("unsupported envelope version"));
    }
    if m.get("type").and_then(Value::as_str) != Some("declared") {
        return Err(bad("unsupported envelope type"));
    }
    let agent_name = match m.remove("agent") {
        Some(Value::Object(a)) => {
            let pick = |k: &str| a.get(k).and_then(Value::as_str).filter(|s| !s.is_empty());
            pick("name").or_else(|| pick("id")).map(str::to_owned)
        }
        Some(Value::Null) | None => None,
        Some(_) => return Err(bad("agent must be an object")),
    };
    let mut core = Map::new();
    if let Some(k) = m.remove("kind") {
        core.insert("kind".into(), k);
    }
    if let Some(d) = m.remove("data") {
        core.insert("data".into(), d);
    }
    if let Some(n) = agent_name {
        core.insert("agent_name".into(), Value::String(n));
    }
    let bytes = serde_json::to_vec(&Value::Object(core)).map_err(|_| bad("re-encoding"))?;
    undenia_sensor_core::sdk::parse_message(&bytes, peer)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn peer() -> PeerCred {
        PeerCred {
            pid: Some(7),
            uid: 1001,
            gid: 0,
        }
    }

    #[test]
    fn sdk_envelope() {
        let line = br#"{"agent":{"id":"bot","name":"Bot"},"data":{"model":"m","tokens_in":3},"id":"0190a000-0000-7000-8000-000000000000","kind":"llm.request","sdk":{"name":"undenia-python","version":"0.1.0"},"time":"2026-12-08T16:21:00.000000000Z","type":"declared","v":1}"#;
        let e = parse_line(line, peer()).unwrap();
        assert_eq!(e.kind.as_str(), "llm.request");
        assert_eq!(e.agent_name.as_deref(), Some("Bot"));
        assert_eq!(e.data["tokens_in"], Value::from(3));
        assert_eq!(e.peer, peer());
        let line = br#"{"v":1,"type":"declared","kind":"mcp.call","agent":{"id":"x","name":""},"data":{}}"#;
        assert_eq!(
            parse_line(line, peer()).unwrap().agent_name.as_deref(),
            Some("x")
        );
    }

    #[test]
    fn core_form() {
        let e = parse_line(
            br#"{"kind":"approval.decided","data":{"decision":"yes"}}"#,
            peer(),
        )
        .unwrap();
        assert_eq!(e.kind.as_str(), "approval.decided");
    }

    #[test]
    fn refusals() {
        for bad in [
            &br#"{"v":2,"type":"declared","kind":"llm.request","data":{}}"#[..],
            br#"{"v":1,"type":"checkpoint","kind":"llm.request","data":{}}"#,
            br#"{"v":1,"type":"declared","kind":"process.exec","data":{}}"#,
            br#"{"v":1,"type":"declared","kind":"llm.request","data":{},"extra":1}"#,
            br#"{"v":1,"type":"declared","kind":"llm.request","agent":"x","data":{}}"#,
            br#"{"v":1,"type":"declared","data":{}}"#,
            b"[]",
            b"{",
        ] {
            assert!(
                parse_line(bad, peer()).is_err(),
                "{}",
                String::from_utf8_lossy(bad)
            );
        }
    }
}
