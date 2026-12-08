// SPDX-License-Identifier: Apache-2.0

//! Platform receipts (§7, `receipts.jsonl`).
//!
//! A receipt is the platform's signed statement of what it durably stored for
//! one sensor: the last event (`last_seq`, `head`) and the last checkpoint
//! (`last_cp_seq`). Checkpoints let anyone check that what is present is
//! authentic; receipts let a verifier detect that an export was cut: an export
//! that ends before a receipt the platform signed is tampered, even when it
//! ends exactly at a checkpoint.

use ed25519_dalek::{Signer, SigningKey};
use serde_json::{Map, Value};

use crate::bytes::{Hash256, PublicKey, SignatureBytes};
use crate::checkpoint::verify_detached;
use crate::error::{FormatError, Result};
use crate::event::{check_seq, check_version, take_string, take_u64, FORMAT_VERSION};
use crate::ids::{Timestamp, Uuid7};
use crate::jcs;
use crate::json::{parse_strict, MAX_LINE_BYTES};

/// Domain-separation prefix of receipt signatures.
pub const RECEIPT_DOMAIN: &[u8] = b"undenia/v1/receipt";

/// Value of the `type` member of a receipt.
pub const RECEIPT_TYPE: &str = "receipt";

/// Most receipts read from one file.
pub const MAX_RECEIPTS: usize = 1 << 20;

/// A platform receipt.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Receipt {
    /// Format version, always [`FORMAT_VERSION`].
    pub v: u64,
    /// Sensor the receipt is about.
    pub sensor: Uuid7,
    /// Highest `seq` stored for the sensor.
    pub last_seq: u64,
    /// Highest `seq` of a stored, valid checkpoint (`<= last_seq`).
    pub last_cp_seq: u64,
    /// Entry hash of the event at `last_seq`.
    pub head: Hash256,
    /// Signing time (informational).
    pub time: Timestamp,
    /// Ed25519 public key of the platform.
    pub key: PublicKey,
    /// Signature over [`Receipt::signing_message`].
    pub sig: SignatureBytes,
}

impl Receipt {
    /// Signs a receipt with the platform key.
    pub fn sign(
        sensor: Uuid7,
        last_seq: u64,
        last_cp_seq: u64,
        head: Hash256,
        time: Timestamp,
        platform_key: &SigningKey,
    ) -> Result<Self> {
        check_seq(last_seq)?;
        check_seq(last_cp_seq)?;
        if last_cp_seq > last_seq {
            return Err(FormatError::field(
                "last_cp_seq",
                "must not exceed last_seq",
            ));
        }
        let mut r = Self {
            v: FORMAT_VERSION,
            sensor,
            last_seq,
            last_cp_seq,
            head,
            time,
            key: PublicKey::from(&platform_key.verifying_key()),
            sig: SignatureBytes([0u8; 64]),
        };
        r.sig = SignatureBytes(platform_key.sign(&r.signing_message()).to_bytes());
        Ok(r)
    }

    /// The receipt as JSON, without `sig`.
    pub fn unsigned_value(&self) -> Value {
        let mut m = Map::new();
        m.insert("v".into(), Value::from(self.v));
        m.insert("type".into(), Value::String(RECEIPT_TYPE.into()));
        m.insert("sensor".into(), Value::String(self.sensor.to_string()));
        m.insert("last_seq".into(), Value::from(self.last_seq));
        m.insert("last_cp_seq".into(), Value::from(self.last_cp_seq));
        m.insert("head".into(), Value::String(self.head.to_b64()));
        m.insert("time".into(), Value::String(self.time.to_string()));
        m.insert("key".into(), Value::String(self.key.to_b64()));
        Value::Object(m)
    }

    /// RFC 8785 canonical form, including `sig`.
    pub fn to_jcs(&self) -> Vec<u8> {
        let mut v = self.unsigned_value();
        if let Value::Object(m) = &mut v {
            m.insert("sig".into(), Value::String(self.sig.to_b64()));
        }
        jcs::to_vec(&v)
    }

    /// `"undenia/v1/receipt" || 0x00 || JCS(receipt without "sig")`.
    pub fn signing_message(&self) -> Vec<u8> {
        let body = jcs::to_vec(&self.unsigned_value());
        let mut msg = Vec::with_capacity(RECEIPT_DOMAIN.len() + 1 + body.len());
        msg.extend_from_slice(RECEIPT_DOMAIN);
        msg.push(0);
        msg.extend_from_slice(&body);
        msg
    }

    /// Checks that the receipt is signed by `platform_key` (strict Ed25519).
    pub fn verify(&self, platform_key: &PublicKey) -> Result<()> {
        if &self.key != platform_key {
            return Err(FormatError::BadSignature);
        }
        verify_detached(&self.key, &self.signing_message(), &self.sig)
    }

    /// Parses one untrusted line.
    pub fn parse(line: &[u8]) -> Result<Self> {
        let Value::Object(mut m) = parse_strict(line)? else {
            return Err(FormatError::Json("receipt must be a JSON object".into()));
        };
        let v = take_u64(&mut m, "v", "v")?;
        check_version(v)?;
        if take_string(&mut m, "type", "type")? != RECEIPT_TYPE {
            return Err(FormatError::UnknownLineType);
        }
        let sensor = Uuid7::parse(&take_string(&mut m, "sensor", "sensor")?, "sensor")?;
        let last_seq = take_u64(&mut m, "last_seq", "seq")?;
        let last_cp_seq = take_u64(&mut m, "last_cp_seq", "seq")?;
        check_seq(last_seq)?;
        check_seq(last_cp_seq)?;
        if last_cp_seq > last_seq {
            return Err(FormatError::field(
                "last_cp_seq",
                "must not exceed last_seq",
            ));
        }
        let head = Hash256::from_b64(&take_string(&mut m, "head", "head")?)
            .map_err(|_| FormatError::field("head", "must be base64url of 32 bytes"))?;
        let time = Timestamp::parse(&take_string(&mut m, "time", "time")?, "time")?;
        let key = PublicKey::from_b64(&take_string(&mut m, "key", "key")?)?;
        let sig = SignatureBytes::from_b64(&take_string(&mut m, "sig", "sig")?)?;
        if !m.is_empty() {
            return Err(FormatError::field("receipt", "unknown top-level member"));
        }
        Ok(Self {
            v,
            sensor,
            last_seq,
            last_cp_seq,
            head,
            time,
            key,
            sig,
        })
    }
}

/// Receipts read from a `receipts.jsonl` file, with the platform key that
/// must have signed them.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Receipts {
    /// The pinned platform key.
    pub platform_key: PublicKey,
    /// Receipts in file order, with their line number; `Err` holds why a
    /// line is not a valid receipt.
    pub lines: Vec<(u64, std::result::Result<Receipt, String>)>,
}

impl Receipts {
    /// Reads a receipts file. A line that does not parse is kept as an error
    /// (reported as `bad_receipt`); only a file that is too large or has too
    /// many lines is refused.
    pub fn from_jsonl(bytes: &[u8], platform_key: PublicKey) -> Result<Self> {
        platform_key.to_verifying_key()?;
        let mut lines = Vec::new();
        for (i, raw) in bytes.split(|b| *b == b'\n').enumerate() {
            let raw = raw.strip_suffix(b"\r").unwrap_or(raw);
            if raw.iter().all(u8::is_ascii_whitespace) {
                continue;
            }
            if lines.len() >= MAX_RECEIPTS {
                return Err(FormatError::field("receipts", "too many receipts"));
            }
            let n = i as u64 + 1;
            let r = if raw.len() > MAX_LINE_BYTES {
                Err("line too long".to_owned())
            } else {
                Receipt::parse(raw)
                    .and_then(|r| r.verify(&platform_key).map(|()| r))
                    .map_err(|e| e.to_string())
            };
            lines.push((n, r));
        }
        Ok(Self {
            platform_key,
            lines,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn receipt(key: &SigningKey) -> Receipt {
        Receipt::sign(
            Uuid7::from_parts(5, [5; 10]),
            9,
            9,
            Hash256([3; 32]),
            Timestamp::from_unix_nanos(1).unwrap(),
            key,
        )
        .unwrap()
    }

    #[test]
    fn sign_parse_verify() {
        let k = SigningKey::from_bytes(&[4; 32]);
        let r = receipt(&k);
        let back = Receipt::parse(&r.to_jcs()).unwrap();
        assert_eq!(back, r);
        let pk = PublicKey::from(&k.verifying_key());
        back.verify(&pk).unwrap();
        assert!(r.signing_message().starts_with(b"undenia/v1/receipt\0{"));
        // Another platform key, or any change, is refused.
        let other = PublicKey::from(&SigningKey::from_bytes(&[5; 32]).verifying_key());
        assert!(back.verify(&other).is_err());
        let mut m = back.clone();
        m.last_seq = 8;
        assert!(m.verify(&pk).is_err());
        assert!(Receipt::sign(r.sensor, 3, 4, r.head, r.time, &k).is_err());
        let mut v: Value = serde_json::from_slice(&r.to_jcs()).unwrap();
        v["x"] = Value::from(1);
        assert!(Receipt::parse(&serde_json::to_vec(&v).unwrap()).is_err());
    }

    #[test]
    fn file_keeps_bad_lines_as_errors() {
        let k = SigningKey::from_bytes(&[4; 32]);
        let pk = PublicKey::from(&k.verifying_key());
        let mut file = receipt(&k).to_jcs();
        file.extend_from_slice(b"\n\n{\"v\":1}\n");
        file.extend(receipt(&SigningKey::from_bytes(&[6; 32])).to_jcs());
        let rs = Receipts::from_jsonl(&file, pk).unwrap();
        assert_eq!(rs.lines.len(), 3);
        assert!(rs.lines[0].1.is_ok());
        assert_eq!(rs.lines[1].0, 3);
        assert!(rs.lines[1].1.is_err() && rs.lines[2].1.is_err());
    }
}
