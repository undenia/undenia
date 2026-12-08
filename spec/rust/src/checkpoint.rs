// SPDX-License-Identifier: Apache-2.0

//! Signed checkpoints (§5).

use ed25519_dalek::{Signature, Signer, SigningKey};
use serde::{Deserialize, Deserializer, Serialize, Serializer};
use serde_json::{Map, Value};

use crate::bytes::{Hash256, PublicKey, SignatureBytes};
use crate::error::{FormatError, Result};
use crate::event::{check_seq, check_version, domain_hash, take_string, take_u64, FORMAT_VERSION};
use crate::ids::{Timestamp, Uuid7};
use crate::jcs;

/// Domain-separation prefix of checkpoint signatures.
pub const CHECKPOINT_DOMAIN: &[u8] = b"undenia/v1/checkpoint";

/// Domain-separation prefix of Merkle anchor leaves (§8).
pub const ANCHOR_LEAF_DOMAIN: &[u8] = b"undenia/v1/anchor-leaf";

/// Value of the `type` member of a checkpoint.
pub const CHECKPOINT_TYPE: &str = "checkpoint";

/// A signed statement by a sensor that its chain head at `seq` is `head`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Checkpoint {
    /// Format version, always [`FORMAT_VERSION`].
    pub v: u64,
    /// Sensor whose chain is signed.
    pub sensor: Uuid7,
    /// Sequence number of the signed head.
    pub seq: u64,
    /// Entry hash of the event at `seq`.
    pub head: Hash256,
    /// Signing time (informational).
    pub time: Timestamp,
    /// Ed25519 public key of the signer.
    pub key: PublicKey,
    /// Ed25519 signature over [`Checkpoint::signing_message`].
    pub sig: SignatureBytes,
}

/// Something that holds a sensor's Ed25519 key and signs checkpoint
/// messages with it, without necessarily exposing the secret key: a TPM,
/// a Secure Enclave, an OS keystore, a remote signer.
///
/// Implemented for [`SigningKey`] (key in memory).
pub trait CheckpointSigner {
    /// Error of the signing backend. It must accept format errors, as
    /// [`Checkpoint::sign_with`] also validates the checkpoint.
    type Error: From<FormatError>;

    /// The public key that verifies the signatures.
    fn public_key(&self) -> core::result::Result<PublicKey, Self::Error>;

    /// Signs `message` with pure Ed25519 (RFC 8032, no prehash).
    fn sign_message(&self, message: &[u8]) -> core::result::Result<SignatureBytes, Self::Error>;
}

impl CheckpointSigner for SigningKey {
    type Error = FormatError;

    fn public_key(&self) -> Result<PublicKey> {
        Ok(PublicKey::from(&self.verifying_key()))
    }

    fn sign_message(&self, message: &[u8]) -> Result<SignatureBytes> {
        Ok(SignatureBytes(self.sign(message).to_bytes()))
    }
}

/// A checkpoint whose signature is still to be made, for signers that are
/// not a [`CheckpointSigner`] (for example an asynchronous or remote one).
///
/// Give [`UnsignedCheckpoint::signing_message`] to the signer, then attach
/// the signature with [`UnsignedCheckpoint::with_signature`], which verifies
/// it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct UnsignedCheckpoint(Checkpoint);

impl UnsignedCheckpoint {
    /// Validates the members of a checkpoint signed by `key`.
    pub fn new(
        sensor: Uuid7,
        seq: u64,
        head: Hash256,
        time: Timestamp,
        key: PublicKey,
    ) -> Result<Self> {
        check_seq(seq)?;
        key.to_verifying_key()?;
        Ok(Self(Checkpoint {
            v: FORMAT_VERSION,
            sensor,
            seq,
            head,
            time,
            key,
            sig: SignatureBytes([0u8; 64]),
        }))
    }

    /// The message to sign: `"undenia/v1/checkpoint" || 0x00 || JCS(checkpoint without "sig")`.
    pub fn signing_message(&self) -> Vec<u8> {
        self.0.signing_message()
    }

    /// Attaches `sig` and verifies it strictly against the checkpoint's key,
    /// so a faulty signer can never produce a checkpoint that does not verify.
    pub fn with_signature(self, sig: SignatureBytes) -> Result<Checkpoint> {
        let mut cp = self.0;
        cp.sig = sig;
        cp.verify_signature()?;
        Ok(cp)
    }
}

impl Checkpoint {
    /// Signs the head of a chain with a key in memory.
    pub fn sign(
        sensor: Uuid7,
        seq: u64,
        head: Hash256,
        time: Timestamp,
        signing_key: &SigningKey,
    ) -> Result<Self> {
        check_seq(seq)?;
        let mut cp = Self {
            v: FORMAT_VERSION,
            sensor,
            seq,
            head,
            time,
            key: PublicKey::from(&signing_key.verifying_key()),
            sig: SignatureBytes([0u8; 64]),
        };
        let sig = signing_key.sign(&cp.signing_message());
        cp.sig = SignatureBytes(sig.to_bytes());
        Ok(cp)
    }

    /// Signs the head of a chain through a [`CheckpointSigner`], and verifies
    /// the signature before returning the checkpoint.
    pub fn sign_with<S: CheckpointSigner + ?Sized>(
        sensor: Uuid7,
        seq: u64,
        head: Hash256,
        time: Timestamp,
        signer: &S,
    ) -> core::result::Result<Self, S::Error> {
        let unsigned = UnsignedCheckpoint::new(sensor, seq, head, time, signer.public_key()?)?;
        let sig = signer.sign_message(&unsigned.signing_message())?;
        Ok(unsigned.with_signature(sig)?)
    }

    /// The checkpoint as JSON, without `sig`.
    pub fn unsigned_value(&self) -> Value {
        let mut m = Map::new();
        m.insert("v".into(), Value::from(self.v));
        m.insert("type".into(), Value::String(CHECKPOINT_TYPE.into()));
        m.insert("sensor".into(), Value::String(self.sensor.to_string()));
        m.insert("seq".into(), Value::from(self.seq));
        m.insert("head".into(), Value::String(self.head.to_b64()));
        m.insert("time".into(), Value::String(self.time.to_string()));
        m.insert("key".into(), Value::String(self.key.to_b64()));
        Value::Object(m)
    }

    /// The complete checkpoint as JSON.
    pub fn to_value(&self) -> Value {
        let mut v = self.unsigned_value();
        if let Value::Object(m) = &mut v {
            m.insert("sig".into(), Value::String(self.sig.to_b64()));
        }
        v
    }

    /// RFC 8785 canonical form, including `sig`.
    pub fn to_jcs(&self) -> Vec<u8> {
        jcs::to_vec(&self.to_value())
    }

    /// `"undenia/v1/checkpoint" || 0x00 || JCS(checkpoint without "sig")`.
    pub fn signing_message(&self) -> Vec<u8> {
        let body = jcs::to_vec(&self.unsigned_value());
        let mut msg = Vec::with_capacity(CHECKPOINT_DOMAIN.len() + 1 + body.len());
        msg.extend_from_slice(CHECKPOINT_DOMAIN);
        msg.push(0);
        msg.extend_from_slice(&body);
        msg
    }

    /// Verifies the signature against the embedded `key` (strict RFC 8032
    /// verification; small-order keys and non-canonical signatures rejected).
    ///
    /// This does not decide whether `key` is trusted for `sensor`: see
    /// [`crate::verify::Verifier`].
    pub fn verify_signature(&self) -> Result<()> {
        verify_detached(&self.key, &self.signing_message(), &self.sig)
    }

    /// Leaf of the anchoring Merkle tree (§8):
    /// `SHA-256("undenia/v1/anchor-leaf" || 0x00 || JCS(checkpoint))`, `sig` included.
    pub fn anchor_leaf(&self) -> Hash256 {
        domain_hash(ANCHOR_LEAF_DOMAIN, &self.to_jcs())
    }

    /// Parses and validates one untrusted JSON line.
    pub fn parse(line: &[u8]) -> Result<Self> {
        Self::from_value(crate::json::parse_strict(line)?)
    }

    /// Validates a JSON value already parsed with [`crate::json::parse_strict`].
    pub fn from_value(v: Value) -> Result<Self> {
        let Value::Object(mut m) = v else {
            return Err(FormatError::Json("checkpoint must be a JSON object".into()));
        };
        let v = take_u64(&mut m, "v", "v")?;
        check_version(v)?;
        if take_string(&mut m, "type", "type")? != CHECKPOINT_TYPE {
            return Err(FormatError::UnknownLineType);
        }
        let sensor = Uuid7::parse(&take_string(&mut m, "sensor", "sensor")?, "sensor")?;
        let seq = take_u64(&mut m, "seq", "seq")?;
        let head = Hash256::from_b64(&take_string(&mut m, "head", "head")?)
            .map_err(|_| FormatError::field("head", "must be base64url of 32 bytes"))?;
        let time = Timestamp::parse(&take_string(&mut m, "time", "time")?, "time")?;
        let key = PublicKey::from_b64(&take_string(&mut m, "key", "key")?)?;
        let sig = SignatureBytes::from_b64(&take_string(&mut m, "sig", "sig")?)?;
        if !m.is_empty() {
            return Err(FormatError::field("checkpoint", "unknown top-level member"));
        }
        Ok(Self {
            v,
            sensor,
            seq,
            head,
            time,
            key,
            sig,
        })
    }
}

/// Strict Ed25519 verification of `sig` over `msg` by `key`.
pub fn verify_detached(key: &PublicKey, msg: &[u8], sig: &SignatureBytes) -> Result<()> {
    let vk = key.to_verifying_key()?;
    let sig = Signature::from_bytes(&sig.0);
    vk.verify_strict(msg, &sig)
        .map_err(|_| FormatError::BadSignature)
}

impl Serialize for Checkpoint {
    fn serialize<S: Serializer>(&self, s: S) -> core::result::Result<S::Ok, S::Error> {
        self.to_value().serialize(s)
    }
}

impl<'de> Deserialize<'de> for Checkpoint {
    fn deserialize<D: Deserializer<'de>>(d: D) -> core::result::Result<Self, D::Error> {
        let v = Value::deserialize(d)?;
        crate::json::check_value(&v).map_err(serde::de::Error::custom)?;
        Checkpoint::from_value(v).map_err(serde::de::Error::custom)
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used)]
    use super::*;
    use serde_json::json;

    fn key() -> SigningKey {
        SigningKey::from_bytes(&[7u8; 32])
    }

    fn cp() -> Checkpoint {
        Checkpoint::sign(
            Uuid7::from_parts(5, [5; 10]),
            41,
            Hash256([3; 32]),
            Timestamp::from_unix_nanos(1).unwrap(),
            &key(),
        )
        .unwrap()
    }

    #[test]
    fn sign_verify_roundtrip() {
        let c = cp();
        c.verify_signature().unwrap();
        let back = Checkpoint::parse(&c.to_jcs()).unwrap();
        assert_eq!(back, c);
        back.verify_signature().unwrap();
        let via: Checkpoint = serde_json::from_slice(&c.to_jcs()).unwrap();
        assert_eq!(via, c);
        assert_eq!(serde_json::to_vec(&c).unwrap(), c.to_jcs());
        assert!(c.signing_message().starts_with(b"undenia/v1/checkpoint\0{"));
        assert_ne!(c.anchor_leaf(), Hash256::ZERO);
    }

    /// A signer that only exposes signatures, like a hardware key.
    struct Opaque {
        key: SigningKey,
        corrupt: bool,
    }

    impl CheckpointSigner for Opaque {
        type Error = FormatError;
        fn public_key(&self) -> Result<PublicKey> {
            Ok(PublicKey::from(&self.key.verifying_key()))
        }
        fn sign_message(&self, message: &[u8]) -> Result<SignatureBytes> {
            let mut sig = self.key.sign(message).to_bytes();
            if self.corrupt {
                sig[0] ^= 1;
            }
            Ok(SignatureBytes(sig))
        }
    }

    #[test]
    fn sign_with_matches_sign() {
        let c = cp();
        let opaque = Opaque {
            key: key(),
            corrupt: false,
        };
        let a = Checkpoint::sign_with(c.sensor, c.seq, c.head, c.time, &opaque).unwrap();
        assert_eq!(a, c);
        let b = Checkpoint::sign_with(c.sensor, c.seq, c.head, c.time, &key()).unwrap();
        assert_eq!(b, c);
        let dynamic: &dyn CheckpointSigner<Error = FormatError> = &opaque;
        let d = Checkpoint::sign_with(c.sensor, c.seq, c.head, c.time, dynamic).unwrap();
        assert_eq!(d, c);
    }

    #[test]
    fn sign_with_rejects_bad_signers_and_members() {
        let c = cp();
        let bad = Opaque {
            key: key(),
            corrupt: true,
        };
        assert_eq!(
            Checkpoint::sign_with(c.sensor, c.seq, c.head, c.time, &bad),
            Err(FormatError::BadSignature)
        );
        assert!(Checkpoint::sign_with(c.sensor, 1 << 53, c.head, c.time, &key()).is_err());
    }

    #[test]
    fn unsigned_then_signature() {
        let c = cp();
        let u = UnsignedCheckpoint::new(c.sensor, c.seq, c.head, c.time, c.key).unwrap();
        assert_eq!(u.signing_message(), c.signing_message());
        let sig = SignatureBytes(key().sign(&u.signing_message()).to_bytes());
        assert_eq!(u.clone().with_signature(sig).unwrap(), c);
        // A signature by another key, or over another message, is refused.
        let other = SigningKey::from_bytes(&[8u8; 32]);
        let wrong = SignatureBytes(other.sign(&u.signing_message()).to_bytes());
        assert_eq!(
            u.clone().with_signature(wrong),
            Err(FormatError::BadSignature)
        );
        let wrong = SignatureBytes(key().sign(b"something else").to_bytes());
        assert!(u.with_signature(wrong).is_err());
        assert!(UnsignedCheckpoint::new(c.sensor, 1 << 53, c.head, c.time, c.key).is_err());
        // Small-order keys are rejected up front.
        let identity = PublicKey({
            let mut b = [0u8; 32];
            b[0] = 1;
            b
        });
        assert!(UnsignedCheckpoint::new(c.sensor, c.seq, c.head, c.time, identity).is_err());
    }

    #[test]
    fn tamper_detected() {
        let mut c = cp();
        c.seq = 40;
        assert_eq!(c.verify_signature(), Err(FormatError::BadSignature));
        let mut c = cp();
        c.head.0[0] ^= 1;
        assert!(c.verify_signature().is_err());
        let mut c = cp();
        c.time = Timestamp::from_unix_nanos(2).unwrap();
        assert!(c.verify_signature().is_err());
        let mut c = cp();
        c.key = PublicKey::from(&SigningKey::from_bytes(&[8u8; 32]).verifying_key());
        assert!(c.verify_signature().is_err());
        let mut c = cp();
        c.sig.0[63] ^= 0x10;
        assert!(c.verify_signature().is_err());
        assert!(Checkpoint::sign(c.sensor, 1 << 53, c.head, c.time, &key()).is_err());
    }

    #[test]
    fn rejects_bad_members() {
        let good = cp().to_value();
        let mutate = |f: &dyn Fn(&mut Map<String, Value>)| {
            let mut v = good.clone();
            if let Value::Object(m) = &mut v {
                f(m);
            }
            Checkpoint::from_value(v)
        };
        assert!(mutate(&|m| {
            m.insert("x".into(), json!(1));
        })
        .is_err());
        assert_eq!(
            mutate(&|m| {
                m.insert("type".into(), json!("anchor"));
            }),
            Err(FormatError::UnknownLineType)
        );
        for k in ["v", "type", "sensor", "seq", "head", "time", "key", "sig"] {
            assert!(mutate(&|m| {
                m.remove(k);
            })
            .is_err());
        }
        assert!(mutate(&|m| {
            m.insert("v".into(), json!(2));
        })
        .is_err());
        assert!(mutate(&|m| {
            m.insert("head".into(), json!("AA"));
        })
        .is_err());
        assert!(Checkpoint::from_value(json!(1)).is_err());
    }
}
