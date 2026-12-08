// SPDX-License-Identifier: Apache-2.0

//! Payloads of the events that the verifier interprets: `sensor.key_rotated`
//! and `sensor.gap` (§6).

use ed25519_dalek::{Signer, SigningKey};
use serde_json::{Map, Value};

use crate::bytes::{PublicKey, SignatureBytes};
use crate::checkpoint::verify_detached;
use crate::error::{FormatError, Result};
use crate::event::{take_string, take_u64, Event, Kind};
use crate::ids::Uuid7;
use crate::jcs;

/// Domain-separation prefix of key rotation signatures.
pub const KEY_ROTATION_DOMAIN: &[u8] = b"undenia/v1/key-rotation";

/// Maximum length of `sensor.gap` `reason`, in bytes.
pub const MAX_GAP_REASON_BYTES: usize = 1024;

/// The `data` of a `sensor.key_rotated` event: the old key authorizes the new one.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct KeyRotation {
    /// Key in force before the rotation.
    pub old_key: PublicKey,
    /// Key in force from the rotation event onwards.
    pub new_key: PublicKey,
    /// Signature by `old_key` over [`KeyRotation::message`].
    pub sig_by_old: SignatureBytes,
}

impl KeyRotation {
    /// `"undenia/v1/key-rotation" || 0x00 || JCS({"new_key","old_key","sensor"})`.
    pub fn message(sensor: &Uuid7, old_key: &PublicKey, new_key: &PublicKey) -> Vec<u8> {
        let mut m = Map::new();
        m.insert("sensor".into(), Value::String(sensor.to_string()));
        m.insert("old_key".into(), Value::String(old_key.to_b64()));
        m.insert("new_key".into(), Value::String(new_key.to_b64()));
        let body = jcs::to_vec(&Value::Object(m));
        let mut msg = Vec::with_capacity(KEY_ROTATION_DOMAIN.len() + 1 + body.len());
        msg.extend_from_slice(KEY_ROTATION_DOMAIN);
        msg.push(0);
        msg.extend_from_slice(&body);
        msg
    }

    /// Authorizes `new_key` with the old signing key.
    pub fn sign(sensor: &Uuid7, old: &SigningKey, new_key: PublicKey) -> Self {
        let old_key = PublicKey::from(&old.verifying_key());
        let sig = old.sign(&Self::message(sensor, &old_key, &new_key));
        Self {
            old_key,
            new_key,
            sig_by_old: SignatureBytes(sig.to_bytes()),
        }
    }

    /// Verifies `sig_by_old` and that the new key is a valid, different key.
    pub fn verify(&self, sensor: &Uuid7) -> Result<()> {
        if self.old_key == self.new_key {
            return Err(FormatError::field(
                "data.new_key",
                "must differ from old_key",
            ));
        }
        self.new_key.to_verifying_key()?;
        verify_detached(
            &self.old_key,
            &Self::message(sensor, &self.old_key, &self.new_key),
            &self.sig_by_old,
        )
    }

    /// Reads the payload of a `sensor.key_rotated` event (extra members allowed).
    pub fn from_data(data: &Map<String, Value>) -> Result<Self> {
        let mut m = data.clone();
        let old_key = PublicKey::from_b64(&take_string(&mut m, "old_key", "data.old_key")?)?;
        let new_key = PublicKey::from_b64(&take_string(&mut m, "new_key", "data.new_key")?)?;
        let sig_by_old =
            SignatureBytes::from_b64(&take_string(&mut m, "sig_by_old", "data.sig_by_old")?)?;
        Ok(Self {
            old_key,
            new_key,
            sig_by_old,
        })
    }

    /// The event payload.
    pub fn to_data(&self) -> Map<String, Value> {
        let mut m = Map::new();
        m.insert("old_key".into(), Value::String(self.old_key.to_b64()));
        m.insert("new_key".into(), Value::String(self.new_key.to_b64()));
        m.insert("sig_by_old".into(), Value::String(self.sig_by_old.to_b64()));
        m
    }
}

/// The `data` of a `sensor.gap` event: events the sensor itself lost.
///
/// `from_seq..=to_seq` are the chain positions of the lost events. Events lost
/// before they received a position are declared with
/// `from_seq = to_seq = seq of the sensor.gap event` (see SPEC §6).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct DeclaredGap {
    /// First lost position.
    pub from_seq: u64,
    /// Last lost position (inclusive).
    pub to_seq: u64,
    /// Why the events were lost (e.g. `buffer_overflow`, `crash`).
    pub reason: String,
}

impl DeclaredGap {
    /// Reads and checks the payload of a `sensor.gap` event.
    pub fn from_event(e: &Event) -> Result<Self> {
        if e.kind != Kind::SensorGap {
            return Err(FormatError::field("kind", "not a sensor.gap event"));
        }
        let mut m = e.data.clone();
        let from_seq = take_u64(&mut m, "from_seq", "data.from_seq")?;
        let to_seq = take_u64(&mut m, "to_seq", "data.to_seq")?;
        let reason = take_string(&mut m, "reason", "data.reason")?;
        if from_seq > to_seq {
            return Err(FormatError::field("data.from_seq", "must be <= to_seq"));
        }
        if to_seq > e.seq {
            return Err(FormatError::field(
                "data.to_seq",
                "must be <= the gap event's seq",
            ));
        }
        if reason.len() > MAX_GAP_REASON_BYTES {
            return Err(FormatError::field(
                "data.reason",
                "must be at most 1024 bytes",
            ));
        }
        Ok(Self {
            from_seq,
            to_seq,
            reason,
        })
    }

    /// The event payload.
    pub fn to_data(&self) -> Map<String, Value> {
        let mut m = Map::new();
        m.insert("from_seq".into(), Value::from(self.from_seq));
        m.insert("to_seq".into(), Value::from(self.to_seq));
        m.insert("reason".into(), Value::String(self.reason.clone()));
        m
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used)]
    use super::*;
    use crate::bytes::Hash256;
    use crate::event::Agent;
    use crate::ids::Timestamp;

    #[test]
    fn rotation_roundtrip() {
        let sensor = Uuid7::from_parts(1, [0; 10]);
        let old = SigningKey::from_bytes(&[1; 32]);
        let new = PublicKey::from(&SigningKey::from_bytes(&[2; 32]).verifying_key());
        let r = KeyRotation::sign(&sensor, &old, new);
        r.verify(&sensor).unwrap();
        let back = KeyRotation::from_data(&r.to_data()).unwrap();
        assert_eq!(back, r);
        // bound to the sensor
        assert!(r.verify(&Uuid7::from_parts(2, [0; 10])).is_err());
        // bound to the new key
        let mut bad = r.clone();
        bad.new_key = PublicKey::from(&SigningKey::from_bytes(&[3; 32]).verifying_key());
        assert!(bad.verify(&sensor).is_err());
        let same = KeyRotation::sign(&sensor, &old, r.old_key);
        assert!(same.verify(&sensor).is_err());
        assert!(KeyRotation::from_data(&Map::new()).is_err());
    }

    fn gap_event(seq: u64, data: Map<String, Value>) -> Event {
        Event {
            v: 1,
            id: Uuid7::from_parts(1, [1; 10]),
            sensor: Uuid7::from_parts(2, [2; 10]),
            seq,
            time: Timestamp::from_unix_nanos(0).unwrap(),
            kind: Kind::SensorGap,
            agent: Agent::new("a", ""),
            data,
            prev: Hash256::ZERO,
        }
    }

    #[test]
    fn gap_rules() {
        let g = DeclaredGap {
            from_seq: 3,
            to_seq: 5,
            reason: "buffer_overflow".into(),
        };
        assert_eq!(
            DeclaredGap::from_event(&gap_event(9, g.to_data())).unwrap(),
            g
        );
        assert!(DeclaredGap::from_event(&gap_event(4, g.to_data())).is_err());
        let inv = DeclaredGap {
            from_seq: 6,
            to_seq: 5,
            reason: String::new(),
        };
        assert!(DeclaredGap::from_event(&gap_event(9, inv.to_data())).is_err());
        let long = DeclaredGap {
            from_seq: 1,
            to_seq: 1,
            reason: "r".repeat(1025),
        };
        assert!(DeclaredGap::from_event(&gap_event(9, long.to_data())).is_err());
        let mut e = gap_event(9, g.to_data());
        e.kind = Kind::SensorHealth;
        assert!(DeclaredGap::from_event(&e).is_err());
    }
}
