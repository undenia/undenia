// SPDX-License-Identifier: Apache-2.0

//! Fixed-size binary values carried in JSON as base64url without padding.

use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use base64::Engine as _;
use core::fmt;
use serde::{de, Deserialize, Deserializer, Serialize, Serializer};

use crate::error::{FormatError, Result};

/// Encodes bytes as base64url without padding (RFC 4648 §5).
pub fn b64_encode(bytes: &[u8]) -> String {
    URL_SAFE_NO_PAD.encode(bytes)
}

/// Decodes strict base64url without padding into exactly `N` bytes.
///
/// Padding, the standard alphabet, whitespace and non-zero trailing bits are
/// rejected, so every value has exactly one accepted encoding.
pub fn b64_decode_fixed<const N: usize>(s: &str, field: &'static str) -> Result<[u8; N]> {
    // Exact expected length: ceil(N * 4 / 3) without padding.
    let expected = (N * 4).div_ceil(3);
    if s.len() != expected {
        return Err(FormatError::field(field, "wrong base64url length"));
    }
    let v = URL_SAFE_NO_PAD
        .decode(s)
        .map_err(|_| FormatError::field(field, "not canonical base64url without padding"))?;
    v.try_into()
        .map_err(|_| FormatError::field(field, "wrong decoded length"))
}

macro_rules! fixed_bytes {
    ($(#[$m:meta])* $name:ident, $n:expr, $field:expr) => {
        $(#[$m])*
        #[derive(Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
        pub struct $name(pub [u8; $n]);

        impl $name {
            /// Length in bytes.
            pub const LEN: usize = $n;

            /// Parses the base64url (no padding) form.
            pub fn from_b64(s: &str) -> Result<Self> {
                b64_decode_fixed::<$n>(s, $field).map(Self)
            }

            /// Returns the base64url (no padding) form.
            pub fn to_b64(&self) -> String {
                b64_encode(&self.0)
            }

            /// Returns the raw bytes.
            pub fn as_bytes(&self) -> &[u8; $n] {
                &self.0
            }
        }

        impl From<[u8; $n]> for $name {
            fn from(b: [u8; $n]) -> Self {
                Self(b)
            }
        }

        impl AsRef<[u8]> for $name {
            fn as_ref(&self) -> &[u8] {
                &self.0
            }
        }

        impl fmt::Debug for $name {
            fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
                write!(f, "{}({})", stringify!($name), self.to_b64())
            }
        }

        impl fmt::Display for $name {
            fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
                f.write_str(&self.to_b64())
            }
        }

        impl Serialize for $name {
            fn serialize<S: Serializer>(&self, s: S) -> core::result::Result<S::Ok, S::Error> {
                s.serialize_str(&self.to_b64())
            }
        }

        impl<'de> Deserialize<'de> for $name {
            fn deserialize<D: Deserializer<'de>>(d: D) -> core::result::Result<Self, D::Error> {
                let s = <std::borrow::Cow<'de, str>>::deserialize(d)?;
                Self::from_b64(&s).map_err(de::Error::custom)
            }
        }
    };
}

fixed_bytes!(
    /// A SHA-256 digest (entry hash, chain head, Merkle node).
    Hash256,
    32,
    "hash"
);

fixed_bytes!(
    /// An Ed25519 public key (32 bytes).
    PublicKey,
    32,
    "key"
);

fixed_bytes!(
    /// An Ed25519 signature (64 bytes).
    SignatureBytes,
    64,
    "sig"
);

impl Hash256 {
    /// 32 zero bytes: the `prev` of the event at `seq = 0`.
    pub const ZERO: Self = Self([0u8; 32]);

    /// Lowercase hexadecimal form (for display and test vectors).
    pub fn to_hex(&self) -> String {
        let mut s = String::with_capacity(64);
        for b in self.0 {
            s.push(char::from(HEX[usize::from(b >> 4)]));
            s.push(char::from(HEX[usize::from(b & 0x0f)]));
        }
        s
    }
}

const HEX: &[u8; 16] = b"0123456789abcdef";

impl PublicKey {
    /// Converts to an `ed25519-dalek` verifying key, rejecting invalid points.
    pub fn to_verifying_key(&self) -> Result<ed25519_dalek::VerifyingKey> {
        let vk = ed25519_dalek::VerifyingKey::from_bytes(&self.0)
            .map_err(|_| FormatError::BadPublicKey)?;
        // Small-order keys allow trivially forgeable signatures.
        if vk.is_weak() {
            return Err(FormatError::BadPublicKey);
        }
        Ok(vk)
    }
}

impl From<&ed25519_dalek::VerifyingKey> for PublicKey {
    fn from(vk: &ed25519_dalek::VerifyingKey) -> Self {
        Self(vk.to_bytes())
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used)]
    use super::*;

    #[test]
    fn roundtrip_and_strictness() {
        let h = Hash256([7u8; 32]);
        let s = h.to_b64();
        assert_eq!(s.len(), 43);
        assert_eq!(Hash256::from_b64(&s).unwrap(), h);
        // padding rejected
        assert!(Hash256::from_b64(&format!("{s}=")).is_err());
        // non-zero trailing bits rejected: last char of 32 bytes carries 2 unused bits
        let mut bad = s.clone();
        bad.pop();
        bad.push('D'); // 'D' = 3 → low bits set
        assert!(Hash256::from_b64(&bad).is_err());
        // standard alphabet rejected
        let std = "+".repeat(43);
        assert!(Hash256::from_b64(&std).is_err());
        assert!(Hash256::from_b64("").is_err());
        assert_eq!(
            Hash256::ZERO.to_b64(),
            "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
        );
        assert_eq!(&Hash256([0xab; 32]).to_hex()[..4], "abab");
        let sig = SignatureBytes([1u8; 64]);
        assert_eq!(SignatureBytes::from_b64(&sig.to_b64()).unwrap(), sig);
        assert!(format!("{sig:?}").starts_with("SignatureBytes("));
        assert_eq!(format!("{h}"), s);
    }

    #[test]
    fn weak_keys_rejected() {
        // The identity point is a small-order point.
        let mut id = [0u8; 32];
        id[0] = 1;
        assert!(PublicKey(id).to_verifying_key().is_err());
    }

    #[test]
    fn serde_roundtrip() {
        let h = Hash256([9u8; 32]);
        let j = serde_json::to_string(&h).unwrap();
        let back: Hash256 = serde_json::from_str(&j).unwrap();
        assert_eq!(back, h);
        assert!(serde_json::from_str::<Hash256>("\"abc\"").is_err());
    }
}
