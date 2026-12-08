// SPDX-License-Identifier: Apache-2.0

//! Events (§3), event kinds (§6) and entry hashes (§4).

use core::fmt;
use serde::{Deserialize, Deserializer, Serialize, Serializer};
use serde_json::{Map, Value};
use sha2::{Digest, Sha256};

use crate::bytes::Hash256;
use crate::error::{FormatError, Result};
use crate::ids::{Timestamp, Uuid7};
use crate::jcs;
use crate::json::{check_value_at, MAX_SAFE_INTEGER};

/// The only format version defined by this crate.
pub const FORMAT_VERSION: u64 = 1;

/// Domain-separation prefix of entry hashes.
pub const ENTRY_DOMAIN: &[u8] = b"undenia/v1/entry";

/// Maximum size of the JCS form of an event or checkpoint (1 MiB).
pub const MAX_EVENT_BYTES: usize = 1 << 20;

/// Maximum length of `kind`, in bytes.
pub const MAX_KIND_BYTES: usize = 64;

/// Maximum length of `agent.id`, in bytes.
pub const MAX_AGENT_ID_BYTES: usize = 256;

/// Maximum length of `agent.name`, in bytes.
pub const MAX_AGENT_NAME_BYTES: usize = 1024;

/// Length above which producers should truncate `data` strings (64 KiB).
pub const DATA_STRING_SOFT_LIMIT: usize = 64 * 1024;

/// Members of an event, in the order used by [`Event::to_value`] (JCS sorts anyway).
pub const EVENT_MEMBERS: [&str; 9] = [
    "v", "id", "sensor", "seq", "time", "kind", "agent", "data", "prev",
];

/// Computes `SHA-256(prefix || 0x00 || payload)`.
pub fn domain_hash(prefix: &[u8], payload: &[u8]) -> Hash256 {
    let mut h = Sha256::new();
    h.update(prefix);
    h.update([0u8]);
    h.update(payload);
    Hash256(h.finalize().into())
}

macro_rules! kinds {
    ($($variant:ident => $name:literal,)*) => {
        /// An event type (§6). Unknown kinds are carried as [`Kind::Other`].
        #[derive(Clone, PartialEq, Eq, Hash, PartialOrd, Ord)]
        #[non_exhaustive]
        pub enum Kind {
            $(
                #[doc = concat!("`", $name, "`")]
                $variant,
            )*
            /// A kind not defined in this revision of the format. Build it with
            /// [`Kind::parse`] so that known names map to their own variant.
            Other(String),
        }

        impl Kind {
            /// Every kind defined in this revision.
            pub const KNOWN: &'static [&'static str] = &[$($name,)*];

            /// The kind's name.
            pub fn as_str(&self) -> &str {
                match self {
                    $(Kind::$variant => $name,)*
                    Kind::Other(s) => s,
                }
            }

            fn known(s: &str) -> Option<Self> {
                match s {
                    $($name => Some(Kind::$variant),)*
                    _ => None,
                }
            }
        }
    };
}

kinds! {
    ProcessExec => "process.exec",
    ProcessExit => "process.exit",
    FileOpen => "file.open",
    FileWrite => "file.write",
    FileDelete => "file.delete",
    FileRename => "file.rename",
    NetConnect => "net.connect",
    LlmRequest => "llm.request",
    LlmResponse => "llm.response",
    McpCall => "mcp.call",
    McpResult => "mcp.result",
    ApprovalRequested => "approval.requested",
    ApprovalDecided => "approval.decided",
    SensorStarted => "sensor.started",
    SensorStopped => "sensor.stopped",
    SensorKeyRotated => "sensor.key_rotated",
    SensorGap => "sensor.gap",
    SensorHealth => "sensor.health",
}

impl Kind {
    /// Parses a kind name: 1–64 bytes, dot-separated non-empty segments of
    /// `a-z`, `0-9`, `_` and `-`.
    pub fn parse(s: &str) -> Result<Self> {
        if let Some(k) = Self::known(s) {
            return Ok(k);
        }
        if s.is_empty() || s.len() > MAX_KIND_BYTES {
            return Err(FormatError::field("kind", "must be 1 to 64 bytes"));
        }
        let ok = s.split('.').all(|seg| {
            !seg.is_empty()
                && seg
                    .bytes()
                    .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_' || b == b'-')
        });
        if !ok {
            return Err(FormatError::field(
                "kind",
                "must be dot-separated segments of a-z, 0-9, '_' and '-'",
            ));
        }
        Ok(Kind::Other(s.to_owned()))
    }

    /// Whether this kind is defined in this revision of the format.
    pub fn is_known(&self) -> bool {
        !matches!(self, Kind::Other(_))
    }
}

impl fmt::Display for Kind {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

impl fmt::Debug for Kind {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "Kind({})", self.as_str())
    }
}

impl Serialize for Kind {
    fn serialize<S: Serializer>(&self, s: S) -> core::result::Result<S::Ok, S::Error> {
        s.serialize_str(self.as_str())
    }
}

impl<'de> Deserialize<'de> for Kind {
    fn deserialize<D: Deserializer<'de>>(d: D) -> core::result::Result<Self, D::Error> {
        let s = <std::borrow::Cow<'de, str>>::deserialize(d)?;
        Kind::parse(&s).map_err(serde::de::Error::custom)
    }
}

/// The agent an event is attributed to.
#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub struct Agent {
    /// Stable identifier of the agent (1–256 bytes).
    pub id: String,
    /// Display name (0–1024 bytes, may be empty).
    pub name: String,
}

impl Agent {
    /// Builds an agent.
    pub fn new(id: impl Into<String>, name: impl Into<String>) -> Self {
        Self {
            id: id.into(),
            name: name.into(),
        }
    }

    fn validate(&self) -> Result<()> {
        if self.id.is_empty() || self.id.len() > MAX_AGENT_ID_BYTES {
            return Err(FormatError::field("agent.id", "must be 1 to 256 bytes"));
        }
        if self.name.len() > MAX_AGENT_NAME_BYTES {
            return Err(FormatError::field(
                "agent.name",
                "must be at most 1024 bytes",
            ));
        }
        Ok(())
    }

    fn to_value(&self) -> Value {
        let mut m = Map::new();
        m.insert("id".into(), Value::String(self.id.clone()));
        m.insert("name".into(), Value::String(self.name.clone()));
        Value::Object(m)
    }

    fn from_value(v: Value) -> Result<Self> {
        let Value::Object(mut m) = v else {
            return Err(FormatError::field("agent", "must be an object"));
        };
        let id = take_string(&mut m, "id", "agent.id")?;
        let name = take_string(&mut m, "name", "agent.name")?;
        if !m.is_empty() {
            return Err(FormatError::field("agent", "unknown member"));
        }
        let a = Self { id, name };
        a.validate()?;
        Ok(a)
    }
}

/// An event (§3). Build new events with [`crate::ChainWriter`]; read
/// untrusted ones with [`Event::parse`].
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Event {
    /// Format version, always [`FORMAT_VERSION`].
    pub v: u64,
    /// UUID v7 of the event.
    pub id: Uuid7,
    /// UUID v7 of the sensor that recorded it.
    pub sensor: Uuid7,
    /// Position in the sensor's chain.
    pub seq: u64,
    /// Observation time (informational).
    pub time: Timestamp,
    /// Event type.
    pub kind: Kind,
    /// Agent the event is attributed to.
    pub agent: Agent,
    /// Kind-specific payload; unknown members are preserved.
    pub data: Map<String, Value>,
    /// Entry hash of the previous event, or zero for `seq = 0`.
    pub prev: Hash256,
}

pub(crate) fn take(m: &mut Map<String, Value>, key: &str, field: &'static str) -> Result<Value> {
    m.remove(key)
        .ok_or(FormatError::field(field, "missing member"))
}

pub(crate) fn take_string(
    m: &mut Map<String, Value>,
    key: &str,
    field: &'static str,
) -> Result<String> {
    match take(m, key, field)? {
        Value::String(s) => Ok(s),
        _ => Err(FormatError::field(field, "must be a string")),
    }
}

pub(crate) fn take_u64(m: &mut Map<String, Value>, key: &str, field: &'static str) -> Result<u64> {
    match take(m, key, field)? {
        Value::Number(n) => match n.as_u64() {
            Some(u) if u <= MAX_SAFE_INTEGER => Ok(u),
            _ => Err(FormatError::field(
                field,
                "must be an integer in 0..=2^53-1",
            )),
        },
        _ => Err(FormatError::field(field, "must be an integer")),
    }
}

pub(crate) fn check_version(v: u64) -> Result<()> {
    if v != FORMAT_VERSION {
        return Err(FormatError::field("v", "unsupported format version"));
    }
    Ok(())
}

pub(crate) fn check_seq(seq: u64) -> Result<()> {
    if seq > MAX_SAFE_INTEGER {
        return Err(FormatError::field("seq", "must be at most 2^53-1"));
    }
    Ok(())
}

impl Event {
    /// Parses and validates one untrusted JSON line (strict: see [`crate::json`]).
    pub fn parse(line: &[u8]) -> Result<Self> {
        Self::from_value(crate::json::parse_strict(line)?)
    }

    /// Validates a JSON value already parsed with [`crate::json::parse_strict`].
    pub fn from_value(v: Value) -> Result<Self> {
        let Value::Object(mut m) = v else {
            return Err(FormatError::Json("event must be a JSON object".into()));
        };
        let v = take_u64(&mut m, "v", "v")?;
        let id = Uuid7::parse(&take_string(&mut m, "id", "id")?, "id")?;
        let sensor = Uuid7::parse(&take_string(&mut m, "sensor", "sensor")?, "sensor")?;
        let seq = take_u64(&mut m, "seq", "seq")?;
        let time = Timestamp::parse(&take_string(&mut m, "time", "time")?, "time")?;
        let kind = Kind::parse(&take_string(&mut m, "kind", "kind")?)?;
        let agent = Agent::from_value(take(&mut m, "agent", "agent")?)?;
        let data = match take(&mut m, "data", "data")? {
            Value::Object(d) => d,
            _ => return Err(FormatError::field("data", "must be an object")),
        };
        let prev = Hash256::from_b64(&take_string(&mut m, "prev", "prev")?)
            .map_err(|_| FormatError::field("prev", "must be base64url of 32 bytes"))?;
        if !m.is_empty() {
            return Err(FormatError::field("event", "unknown top-level member"));
        }
        let e = Self {
            v,
            id,
            sensor,
            seq,
            time,
            kind,
            agent,
            data,
            prev,
        };
        e.validate()?;
        Ok(e)
    }

    /// Checks every rule of §3 that the type system does not enforce, including
    /// the size limit of the canonical form.
    pub fn validate(&self) -> Result<()> {
        check_version(self.v)?;
        check_seq(self.seq)?;
        self.agent.validate()?;
        for (_, x) in self.data.iter() {
            check_value_at(x, 2)?;
        }
        let size = self.to_jcs().len();
        if size > MAX_EVENT_BYTES {
            return Err(FormatError::TooLarge {
                what: "event",
                size,
                max: MAX_EVENT_BYTES,
            });
        }
        Ok(())
    }

    /// The JSON value of the event.
    pub fn to_value(&self) -> Value {
        let mut m = Map::new();
        m.insert("v".into(), Value::from(self.v));
        m.insert("id".into(), Value::String(self.id.to_string()));
        m.insert("sensor".into(), Value::String(self.sensor.to_string()));
        m.insert("seq".into(), Value::from(self.seq));
        m.insert("time".into(), Value::String(self.time.to_string()));
        m.insert("kind".into(), Value::String(self.kind.as_str().to_owned()));
        m.insert("agent".into(), self.agent.to_value());
        m.insert("data".into(), Value::Object(self.data.clone()));
        m.insert("prev".into(), Value::String(self.prev.to_b64()));
        Value::Object(m)
    }

    /// The RFC 8785 canonical form (also the recommended export line).
    pub fn to_jcs(&self) -> Vec<u8> {
        jcs::to_vec(&self.to_value())
    }

    /// `entry_hash(e) = SHA-256("undenia/v1/entry" || 0x00 || JCS(e))` (§4).
    pub fn entry_hash(&self) -> Hash256 {
        domain_hash(ENTRY_DOMAIN, &self.to_jcs())
    }
}

impl Serialize for Event {
    fn serialize<S: Serializer>(&self, s: S) -> core::result::Result<S::Ok, S::Error> {
        self.to_value().serialize(s)
    }
}

impl<'de> Deserialize<'de> for Event {
    /// Validates like [`Event::from_value`]. Prefer [`Event::parse`] for
    /// untrusted bytes: it also rejects duplicate member names.
    fn deserialize<D: Deserializer<'de>>(d: D) -> core::result::Result<Self, D::Error> {
        let v = Value::deserialize(d)?;
        crate::json::check_value(&v).map_err(serde::de::Error::custom)?;
        Event::from_value(v).map_err(serde::de::Error::custom)
    }
}

/// The parts of an event chosen by its producer; [`crate::ChainWriter`] adds
/// `v`, `sensor`, `seq` and `prev`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct EventDraft {
    /// UUID v7 of the event.
    pub id: Uuid7,
    /// Observation time.
    pub time: Timestamp,
    /// Event type.
    pub kind: Kind,
    /// Agent the event is attributed to.
    pub agent: Agent,
    /// Payload.
    pub data: Map<String, Value>,
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used)]
    use super::*;
    use serde_json::json;

    fn sample() -> Event {
        Event {
            v: 1,
            id: Uuid7::from_parts(1, [1; 10]),
            sensor: Uuid7::from_parts(2, [2; 10]),
            seq: 0,
            time: Timestamp::from_unix_nanos(0).unwrap(),
            kind: Kind::ProcessExit,
            agent: Agent::new("agent-1", ""),
            data: json!({"pid": 42, "code": 0}).as_object().unwrap().clone(),
            prev: Hash256::ZERO,
        }
    }

    #[test]
    fn roundtrip() {
        let e = sample();
        let line = e.to_jcs();
        let back = Event::parse(&line).unwrap();
        assert_eq!(back, e);
        assert_eq!(back.entry_hash(), e.entry_hash());
        let via_serde: Event = serde_json::from_slice(&line).unwrap();
        assert_eq!(via_serde, e);
        assert_eq!(serde_json::to_vec(&e).unwrap().len(), line.len());
    }

    #[test]
    fn domain_separated_hash() {
        let e = sample();
        let plain: [u8; 32] = Sha256::digest(e.to_jcs()).into();
        assert_ne!(e.entry_hash().0, plain);
        assert_eq!(
            e.entry_hash(),
            domain_hash(b"undenia/v1/entry", &e.to_jcs())
        );
    }

    fn with(f: impl FnOnce(&mut Map<String, Value>)) -> Result<Event> {
        let mut v = sample().to_value();
        if let Value::Object(m) = &mut v {
            f(m);
        }
        Event::from_value(v)
    }

    #[test]
    fn rejects_invalid_members() {
        assert!(with(|m| {
            m.insert("extra".into(), json!(1));
        })
        .is_err());
        for k in EVENT_MEMBERS {
            assert!(
                with(|m| {
                    m.remove(k);
                })
                .is_err(),
                "{k}"
            );
        }
        let bad: &[(&str, Value)] = &[
            ("v", json!(2)),
            ("v", json!("1")),
            ("seq", json!(-1)),
            ("seq", json!(9007199254740992u64)),
            ("seq", json!("0")),
            ("id", json!(1)),
            ("id", json!("0193a1b2-c3d4-4fff-bfff-ffffffffffff")),
            ("sensor", json!("x")),
            ("time", json!("2026-12-08T16:21:00Z")),
            ("kind", json!("")),
            ("kind", json!("Process.Exec")),
            ("kind", json!("a..b")),
            ("kind", json!("x".repeat(65))),
            ("kind", json!(1)),
            ("agent", json!({"id": "a"})),
            ("agent", json!({"id": "a", "name": "", "x": 1})),
            ("agent", json!({"id": "", "name": ""})),
            ("agent", json!({"id": "a", "name": 1})),
            ("agent", json!({"id": "a".repeat(257), "name": ""})),
            ("agent", json!({"id": "a", "name": "n".repeat(1025)})),
            ("agent", json!("a")),
            ("data", json!([])),
            ("data", json!({"x": 1.5})),
            ("prev", json!("AAAA")),
            ("prev", json!(0)),
        ];
        for (k, v) in bad {
            assert!(
                with(|m| {
                    m.insert((*k).into(), v.clone());
                })
                .is_err(),
                "{k}={v}"
            );
        }
        assert!(Event::from_value(json!([])).is_err());
        assert!(Event::parse(b"{").is_err());
    }

    #[test]
    fn size_limit() {
        let mut e = sample();
        e.data
            .insert("big".into(), Value::String("x".repeat(MAX_EVENT_BYTES)));
        assert!(matches!(e.validate(), Err(FormatError::TooLarge { .. })));
    }

    #[test]
    fn kinds() {
        for k in Kind::KNOWN {
            let p = Kind::parse(k).unwrap();
            assert!(p.is_known());
            assert_eq!(p.as_str(), *k);
            assert_eq!(p.to_string(), *k);
        }
        let o = Kind::parse("vendor.custom-event_2").unwrap();
        assert!(!o.is_known());
        assert_eq!(format!("{o:?}"), "Kind(vendor.custom-event_2)");
        let j = serde_json::to_string(&o).unwrap();
        assert_eq!(serde_json::from_str::<Kind>(&j).unwrap(), o);
        assert!(serde_json::from_str::<Kind>("\"A\"").is_err());
        assert!(Kind::parse(".a").is_err());
    }

    #[test]
    fn unknown_data_members_preserved() {
        let mut e = sample();
        e.data
            .insert("future_field".into(), json!({"nested": [1, "two", null]}));
        let back = Event::parse(&e.to_jcs()).unwrap();
        assert_eq!(back.data.get("future_field"), e.data.get("future_field"));
        assert_eq!(back.entry_hash(), e.entry_hash());
    }
}
