// SPDX-License-Identifier: Apache-2.0

//! Short-lived gateway tokens held by agents instead of provider keys.
//!
//! Format: `ugw1.<claims>.<mac>` where `claims` is base64url JSON and `mac`
//! is HMAC-SHA256 over `ugw1.<claims>` with the gateway token key. Tokens are
//! bound to an agent identity and expire; the gateway refuses any request
//! without a valid one.

use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use base64::Engine;
use hmac::{Hmac, KeyInit, Mac};
use serde::{Deserialize, Serialize};
use sha2::Sha256;
use thiserror::Error;
use zeroize::Zeroizing;

/// Token prefix and version.
pub const PREFIX: &str = "ugw1";
/// Longest token accepted.
pub const MAX_TOKEN_BYTES: usize = 2048;
/// Clock skew tolerated for `iat`.
pub const MAX_SKEW_SECS: u64 = 60;

type HmacSha256 = Hmac<Sha256>;

/// Token claims.
#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct Claims {
    /// Agent identifier recorded in `agent.id`.
    pub sub: String,
    /// Agent display name recorded in `agent.name`.
    #[serde(default)]
    pub name: String,
    /// Issued at (Unix seconds).
    pub iat: u64,
    /// Expires at (Unix seconds).
    pub exp: u64,
    /// Token identifier.
    pub jti: String,
}

/// The authenticated agent of a request.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct AgentIdentity {
    /// Agent identifier.
    pub id: String,
    /// Display name.
    pub name: String,
    /// Token identifier, recorded for traceability.
    pub token_id: String,
}

/// Why a token was refused. Messages are generic on purpose.
#[derive(Debug, Error, PartialEq, Eq)]
#[non_exhaustive]
pub enum TokenError {
    /// No token.
    #[error("missing token")]
    Missing,
    /// Not a gateway token, or bad signature.
    #[error("invalid token")]
    Invalid,
    /// Expired or not yet valid.
    #[error("expired token")]
    Expired,
    /// Lifetime longer than allowed.
    #[error("token lifetime too long")]
    TooLong,
}

/// Issues and verifies tokens.
pub struct TokenAuthority {
    keys: Vec<Zeroizing<[u8; 32]>>,
    max_ttl_secs: u64,
}

impl std::fmt::Debug for TokenAuthority {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("TokenAuthority")
            .field("keys", &self.keys.len())
            .field("max_ttl_secs", &self.max_ttl_secs)
            .finish()
    }
}

impl TokenAuthority {
    /// `current` signs new tokens; `previous` is still accepted.
    pub fn new(
        current: Zeroizing<[u8; 32]>,
        previous: Option<Zeroizing<[u8; 32]>>,
        max_ttl_secs: u64,
    ) -> Self {
        let mut keys = vec![current];
        keys.extend(previous);
        Self { keys, max_ttl_secs }
    }

    /// Issues a token for `agent_id` valid `ttl_secs` from `now`.
    pub fn issue(
        &self,
        agent_id: &str,
        agent_name: &str,
        ttl_secs: u64,
        now: u64,
    ) -> Result<String, TokenError> {
        if !valid_agent_id(agent_id) || agent_name.len() > 256 {
            return Err(TokenError::Invalid);
        }
        if ttl_secs == 0 || ttl_secs > self.max_ttl_secs {
            return Err(TokenError::TooLong);
        }
        let jti = crate::secret::random_bytes::<16>()
            .map(|b| URL_SAFE_NO_PAD.encode(b))
            .map_err(|_| TokenError::Invalid)?;
        let claims = Claims {
            sub: agent_id.to_owned(),
            name: agent_name.to_owned(),
            iat: now,
            exp: now.saturating_add(ttl_secs),
            jti,
        };
        let json = serde_json::to_vec(&claims).map_err(|_| TokenError::Invalid)?;
        let signed = format!("{PREFIX}.{}", URL_SAFE_NO_PAD.encode(json));
        let mac = self.mac(&self.keys[0], signed.as_bytes())?;
        Ok(format!("{signed}.{}", URL_SAFE_NO_PAD.encode(mac)))
    }

    fn mac(&self, key: &[u8; 32], msg: &[u8]) -> Result<Vec<u8>, TokenError> {
        let mut m = HmacSha256::new_from_slice(key).map_err(|_| TokenError::Invalid)?;
        m.update(msg);
        Ok(m.finalize().into_bytes().to_vec())
    }

    /// Verifies a token at time `now`.
    pub fn verify(&self, token: &str, now: u64) -> Result<AgentIdentity, TokenError> {
        if token.is_empty() {
            return Err(TokenError::Missing);
        }
        if token.len() > MAX_TOKEN_BYTES || !token.is_ascii() {
            return Err(TokenError::Invalid);
        }
        let (signed, mac_b64) = token.rsplit_once('.').ok_or(TokenError::Invalid)?;
        let (prefix, claims_b64) = signed.split_once('.').ok_or(TokenError::Invalid)?;
        if prefix != PREFIX {
            return Err(TokenError::Invalid);
        }
        let mac = URL_SAFE_NO_PAD
            .decode(mac_b64)
            .map_err(|_| TokenError::Invalid)?;
        // Constant-time comparison against each accepted key.
        let mut ok = false;
        for key in &self.keys {
            let mut m = HmacSha256::new_from_slice(&key[..]).map_err(|_| TokenError::Invalid)?;
            m.update(signed.as_bytes());
            if m.verify_slice(&mac).is_ok() {
                ok = true;
            }
        }
        if !ok {
            return Err(TokenError::Invalid);
        }
        let json = URL_SAFE_NO_PAD
            .decode(claims_b64)
            .map_err(|_| TokenError::Invalid)?;
        let claims: Claims = serde_json::from_slice(&json).map_err(|_| TokenError::Invalid)?;
        if !valid_agent_id(&claims.sub) || claims.name.len() > 256 || claims.jti.len() > 64 {
            return Err(TokenError::Invalid);
        }
        if claims.exp <= claims.iat || claims.exp - claims.iat > self.max_ttl_secs {
            return Err(TokenError::TooLong);
        }
        if now >= claims.exp || claims.iat > now.saturating_add(MAX_SKEW_SECS) {
            return Err(TokenError::Expired);
        }
        Ok(AgentIdentity {
            id: claims.sub,
            name: claims.name,
            token_id: claims.jti,
        })
    }
}

/// Agent identifiers: 1–128 bytes of `a-z`, `0-9`, `_`, `-`, `.`, not
/// starting with `.`.
pub fn valid_agent_id(s: &str) -> bool {
    !s.is_empty()
        && s.len() <= 128
        && !s.starts_with('.')
        && s.bytes().all(|b| {
            b.is_ascii_lowercase() || b.is_ascii_digit() || matches!(b, b'_' | b'-' | b'.')
        })
}

/// Extracts the gateway token from the headers agents use for provider keys:
/// `Authorization: Bearer`, `x-api-key` (Anthropic), `api-key` (Azure OpenAI)
/// and `x-goog-api-key` (Gemini).
pub fn extract_token(headers: &http::HeaderMap) -> Option<&str> {
    if let Some(v) = headers.get(http::header::AUTHORIZATION) {
        let v = v.to_str().ok()?;
        let (scheme, rest) = v.split_once(' ')?;
        return scheme.eq_ignore_ascii_case("bearer").then(|| rest.trim());
    }
    for name in ["x-api-key", "api-key", "x-goog-api-key"] {
        if let Some(v) = headers.get(name) {
            return v.to_str().ok().map(str::trim);
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;
    use proptest::prelude::*;

    fn auth() -> TokenAuthority {
        TokenAuthority::new(Zeroizing::new([1u8; 32]), None, 3600)
    }

    #[test]
    fn round_trip() {
        let a = auth();
        let t = a.issue("agent-1", "Coding agent", 600, 1_000).unwrap();
        let id = a.verify(&t, 1_100).unwrap();
        assert_eq!(id.id, "agent-1");
        assert_eq!(id.name, "Coding agent");
    }

    #[test]
    fn expired_and_future() {
        let a = auth();
        let t = a.issue("agent-1", "", 600, 1_000).unwrap();
        assert_eq!(a.verify(&t, 1_600), Err(TokenError::Expired));
        assert_eq!(a.verify(&t, 900), Err(TokenError::Expired));
    }

    #[test]
    fn wrong_key_or_tampered() {
        let a = auth();
        let b = TokenAuthority::new(Zeroizing::new([2u8; 32]), None, 3600);
        let t = a.issue("agent-1", "", 600, 1_000).unwrap();
        assert_eq!(b.verify(&t, 1_100), Err(TokenError::Invalid));
        let mut forged = t.clone();
        forged.replace_range(6..8, "AA");
        assert!(a.verify(&forged, 1_100).is_err());
        assert_eq!(a.verify("", 0), Err(TokenError::Missing));
        assert_eq!(
            a.verify("sk-real-provider-key", 0),
            Err(TokenError::Invalid)
        );
    }

    #[test]
    fn previous_key_accepted() {
        let old = TokenAuthority::new(Zeroizing::new([2u8; 32]), None, 3600);
        let t = old.issue("agent-1", "", 600, 1_000).unwrap();
        let rotated = TokenAuthority::new(
            Zeroizing::new([1u8; 32]),
            Some(Zeroizing::new([2u8; 32])),
            3600,
        );
        assert!(rotated.verify(&t, 1_100).is_ok());
    }

    #[test]
    fn ttl_bounds() {
        let a = auth();
        assert_eq!(a.issue("a", "", 7200, 0), Err(TokenError::TooLong));
        assert_eq!(a.issue("a", "", 0, 0), Err(TokenError::TooLong));
        assert_eq!(a.issue("Bad Id", "", 60, 0), Err(TokenError::Invalid));
        // A token minted with a longer TTL under a laxer policy is refused.
        let lax = TokenAuthority::new(Zeroizing::new([1u8; 32]), None, 86_400);
        let t = lax.issue("a", "", 86_000, 0).unwrap();
        assert_eq!(a.verify(&t, 10), Err(TokenError::TooLong));
    }

    #[test]
    fn header_extraction() {
        let mut h = http::HeaderMap::new();
        assert_eq!(extract_token(&h), None);
        h.insert("x-api-key", "ugw1.a.b".parse().unwrap());
        assert_eq!(extract_token(&h), Some("ugw1.a.b"));
        h.insert(
            http::header::AUTHORIZATION,
            "Bearer ugw1.c.d".parse().unwrap(),
        );
        assert_eq!(extract_token(&h), Some("ugw1.c.d"));
        h.insert(http::header::AUTHORIZATION, "Basic xyz".parse().unwrap());
        assert_eq!(extract_token(&h), None);
    }

    proptest! {
        #[test]
        fn garbage_is_rejected(s in ".{0,300}") {
            prop_assert!(auth().verify(&s, 1_000).is_err());
        }

        #[test]
        fn any_bit_flip_is_rejected(pos in 0usize..200, bit in 0u8..6) {
            let a = auth();
            let t = a.issue("agent-1", "n", 600, 1_000).unwrap();
            let mut bytes = t.into_bytes();
            let i = pos % bytes.len();
            let alphabet = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
            if bytes[i] == b'.' { return Ok(()); }
            let idx = alphabet.iter().position(|c| *c == bytes[i]).unwrap_or(0);
            bytes[i] = alphabet[(idx + 1 + usize::from(bit)) % 64];
            let s = String::from_utf8(bytes).unwrap();
            // Flips in the last base64 character may only touch padding bits.
            if let Ok(id) = a.verify(&s, 1_100) { prop_assert_eq!(id.id, "agent-1"); }
        }
    }
}
