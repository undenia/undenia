// SPDX-License-Identifier: Apache-2.0

//! Error type shared by the whole crate.

use thiserror::Error;

/// Every way an input can fail to conform to the evidence format.
///
/// Messages never echo more than a short, sanitized excerpt of the input.
#[derive(Debug, Clone, PartialEq, Eq, Error)]
#[non_exhaustive]
pub enum FormatError {
    /// The bytes are not valid JSON, or the JSON does not have the required shape.
    #[error("invalid JSON: {0}")]
    Json(String),
    /// An object contains the same member name twice.
    #[error("duplicate member name in object")]
    DuplicateKey,
    /// A number is not an integer (fractions, exponents and `-0` are not allowed).
    #[error("number is not an integer; encode non-integer values as strings")]
    NonIntegerNumber,
    /// An integer is outside ±(2^53−1).
    #[error("integer outside ±(2^53-1)")]
    IntegerOutOfRange,
    /// JSON nesting is deeper than [`crate::MAX_DEPTH`].
    #[error("JSON nesting deeper than {max} levels")]
    TooDeep {
        /// The limit.
        max: usize,
    },
    /// An encoded object is larger than allowed.
    #[error("{what} is {size} bytes, more than the {max} bytes allowed")]
    TooLarge {
        /// What was measured.
        what: &'static str,
        /// Measured size in bytes.
        size: usize,
        /// The limit in bytes.
        max: usize,
    },
    /// A member has an invalid value.
    #[error("invalid `{field}`: {reason}")]
    InvalidField {
        /// Member name (dotted path for nested members).
        field: &'static str,
        /// Human-readable reason.
        reason: &'static str,
    },
    /// The line is neither an event nor a checkpoint.
    #[error("unknown line type")]
    UnknownLineType,
    /// The chain cannot be extended (sequence exhausted).
    #[error("sequence number overflow")]
    SeqOverflow,
    /// A cryptographic signature did not verify.
    #[error("signature verification failed")]
    BadSignature,
    /// A public key is not a valid Ed25519 point.
    #[error("invalid Ed25519 public key")]
    BadPublicKey,
}

impl FormatError {
    pub(crate) fn field(field: &'static str, reason: &'static str) -> Self {
        Self::InvalidField { field, reason }
    }
}

/// Convenience alias.
pub type Result<T, E = FormatError> = core::result::Result<T, E>;

/// Truncates `s` to at most `max` bytes on a char boundary and replaces control
/// characters, so that untrusted text can be printed safely on a terminal.
pub fn sanitize_for_display(s: &str, max: usize) -> String {
    let mut out = String::with_capacity(s.len().min(max) + 3);
    for c in s.chars() {
        if out.len() >= max {
            out.push('…');
            break;
        }
        if c.is_control()
            || matches!(c, '\u{200e}' | '\u{200f}' | '\u{202a}'..='\u{202e}' | '\u{2066}'..='\u{2069}')
        {
            out.push_str(&format!("\\u{{{:x}}}", c as u32));
        } else {
            out.push(c);
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sanitize_strips_controls_and_truncates() {
        assert_eq!(sanitize_for_display("a\u{1b}[31mb", 100), "a\\u{1b}[31mb");
        assert_eq!(sanitize_for_display("abcdef", 3), "abc…");
        assert_eq!(sanitize_for_display("x\u{202e}y", 100), "x\\u{202e}y");
    }
}
