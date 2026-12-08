// SPDX-License-Identifier: Apache-2.0

//! Secrets loaded from environment variables or files (for example files
//! rendered by an OpenBao agent). Secret values are zeroized on drop and never
//! appear in `Debug` output or logs.

use std::fmt;

use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use base64::Engine;
use serde::Deserialize;
use zeroize::Zeroizing;

use crate::error::ConfigError;

/// Maximum size of a secret read from a file.
const MAX_SECRET_FILE_BYTES: u64 = 16 * 1024;

/// Where a secret comes from: exactly one of `env` or `file`.
#[derive(Clone, Debug, Default, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct SecretRef {
    /// Name of an environment variable holding the secret.
    #[serde(default)]
    pub env: Option<String>,
    /// Path of a file holding the secret (trailing newlines are removed).
    #[serde(default)]
    pub file: Option<String>,
}

impl SecretRef {
    /// A reference to an environment variable.
    pub fn env(name: impl Into<String>) -> Self {
        Self {
            env: Some(name.into()),
            file: None,
        }
    }

    /// Human-readable name of the source, safe to log.
    pub fn name(&self) -> String {
        match (&self.env, &self.file) {
            (Some(e), _) => format!("env:{e}"),
            (None, Some(f)) => format!("file:{f}"),
            (None, None) => "<unset>".to_owned(),
        }
    }

    /// Checks that exactly one source is set.
    pub fn validate(&self, what: &str) -> Result<(), ConfigError> {
        match (&self.env, &self.file) {
            (Some(e), None) if valid_env_name(e) => Ok(()),
            (Some(_), None) => Err(ConfigError::invalid(format!(
                "{what}: invalid environment variable name"
            ))),
            (None, Some(f)) if !f.is_empty() => Ok(()),
            _ => Err(ConfigError::invalid(format!(
                "{what}: set exactly one of `env` or `file`"
            ))),
        }
    }

    /// Loads the secret as text.
    pub fn load(&self) -> Result<Secret, ConfigError> {
        let raw: Zeroizing<String> = match (&self.env, &self.file) {
            (Some(e), None) => {
                Zeroizing::new(std::env::var(e).map_err(|_| ConfigError::Secret {
                    name: self.name(),
                    reason: "not set or not UTF-8",
                })?)
            }
            (None, Some(f)) => {
                let meta = std::fs::metadata(f).map_err(|_| ConfigError::Secret {
                    name: self.name(),
                    reason: "cannot read file",
                })?;
                if meta.len() > MAX_SECRET_FILE_BYTES {
                    return Err(ConfigError::Secret {
                        name: self.name(),
                        reason: "file too large",
                    });
                }
                Zeroizing::new(std::fs::read_to_string(f).map_err(|_| ConfigError::Secret {
                    name: self.name(),
                    reason: "cannot read file",
                })?)
            }
            _ => {
                return Err(ConfigError::Secret {
                    name: self.name(),
                    reason: "no source configured",
                })
            }
        };
        let trimmed = raw.trim_end_matches(['\n', '\r']);
        if trimmed.is_empty() {
            return Err(ConfigError::Secret {
                name: self.name(),
                reason: "empty",
            });
        }
        Ok(Secret(Zeroizing::new(trimmed.to_owned())))
    }

    /// Loads a 32-byte key encoded as base64url (padding optional).
    pub fn load_key32(&self) -> Result<Zeroizing<[u8; 32]>, ConfigError> {
        let s = self.load()?;
        decode_key32(s.expose()).ok_or(ConfigError::Secret {
            name: self.name(),
            reason: "must be 32 bytes encoded as base64url",
        })
    }
}

/// Decodes a 32-byte key in base64url, with or without padding.
pub fn decode_key32(s: &str) -> Option<Zeroizing<[u8; 32]>> {
    let s = s.trim().trim_end_matches('=');
    let bytes = Zeroizing::new(URL_SAFE_NO_PAD.decode(s).ok()?);
    let mut out = Zeroizing::new([0u8; 32]);
    if bytes.len() != 32 {
        return None;
    }
    out.copy_from_slice(&bytes);
    Some(out)
}

fn valid_env_name(s: &str) -> bool {
    !s.is_empty()
        && s.len() <= 128
        && s.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
        && !s.as_bytes()[0].is_ascii_digit()
}

/// A secret value. `Debug` never shows it; memory is zeroized on drop.
#[derive(Clone)]
pub struct Secret(Zeroizing<String>);

impl Secret {
    /// Wraps a value.
    pub fn new(s: impl Into<String>) -> Self {
        Self(Zeroizing::new(s.into()))
    }

    /// The secret value. Never log it.
    pub fn expose(&self) -> &str {
        &self.0
    }
}

impl fmt::Debug for Secret {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("Secret(<redacted>)")
    }
}

/// Fills a buffer with random bytes from the operating system.
pub fn random_bytes<const N: usize>() -> Result<[u8; N], std::io::Error> {
    let mut b = [0u8; N];
    getrandom::getrandom(&mut b).map_err(std::io::Error::other)?;
    Ok(b)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn debug_never_shows_value() {
        let s = Secret::new("super-secret-value");
        assert!(!format!("{s:?}").contains("super"));
    }

    #[test]
    fn validates_sources() {
        assert!(SecretRef::env("OPENAI_API_KEY").validate("x").is_ok());
        assert!(SecretRef::env("1BAD").validate("x").is_err());
        assert!(SecretRef::env("BAD-NAME").validate("x").is_err());
        assert!(SecretRef::default().validate("x").is_err());
        let both = SecretRef {
            env: Some("A".into()),
            file: Some("/x".into()),
        };
        assert!(both.validate("x").is_err());
    }

    #[test]
    fn loads_from_file_and_trims_newline() {
        let dir = tempfile::tempdir().unwrap();
        let p = dir.path().join("k");
        std::fs::write(&p, "abc\n").unwrap();
        let r = SecretRef {
            env: None,
            file: Some(p.to_string_lossy().into_owned()),
        };
        assert_eq!(r.load().unwrap().expose(), "abc");
    }

    #[test]
    fn decodes_key32() {
        let k = URL_SAFE_NO_PAD.encode([7u8; 32]);
        assert_eq!(*decode_key32(&k).unwrap(), [7u8; 32]);
        assert!(decode_key32("short").is_none());
        let padded = base64::engine::general_purpose::URL_SAFE.encode([7u8; 32]);
        assert!(decode_key32(&padded).is_some());
    }
}
