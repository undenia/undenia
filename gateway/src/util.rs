// SPDX-License-Identifier: Apache-2.0

//! Small helpers shared by the modules.

use std::time::{SystemTime, UNIX_EPOCH};

use sha2::{Digest, Sha256};
use undenia_format::bytes::b64_encode;
use undenia_format::{Timestamp, Uuid7};

/// Current time in nanoseconds since the Unix epoch.
pub fn now_nanos() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| u64::try_from(d.as_nanos()).unwrap_or(u64::MAX))
        .unwrap_or(0)
}

/// Current time in seconds since the Unix epoch.
pub fn now_secs() -> u64 {
    now_nanos() / 1_000_000_000
}

/// Current time as an event timestamp (`None` only after year 2554).
pub fn now_timestamp() -> Option<Timestamp> {
    Timestamp::from_unix_nanos(now_nanos())
}

/// A fresh UUID v7. Falls back to a time-only identifier if the operating
/// system random source fails (uniqueness then relies on the caller).
pub fn new_uuid7() -> Uuid7 {
    let rand = crate::secret::random_bytes::<10>().unwrap_or([0u8; 10]);
    Uuid7::from_parts(now_nanos() / 1_000_000, rand)
}

/// SHA-256 encoded as base64url without padding.
pub fn sha256_b64(bytes: &[u8]) -> String {
    b64_encode(&Sha256::digest(bytes))
}

/// Keeps printable ASCII only and truncates, for logs and error messages.
pub fn sanitize(s: &str, max: usize) -> String {
    s.chars()
        .take(max)
        .map(|c| {
            if c.is_ascii_graphic() || c == ' ' {
                c
            } else {
                '?'
            }
        })
        .collect()
}

/// Truncates a string to at most `max` bytes on a character boundary.
pub fn truncate_utf8(s: &str, max: usize) -> &str {
    if s.len() <= max {
        return s;
    }
    let mut end = max;
    while end > 0 && !s.is_char_boundary(end) {
        end -= 1;
    }
    &s[..end]
}

#[cfg(test)]
mod tests {
    use super::*;
    use proptest::prelude::*;

    #[test]
    fn sha_is_base64url() {
        assert_eq!(sha256_b64(b"").len(), 43);
    }

    #[test]
    fn uuid_is_v7() {
        let u = new_uuid7().to_string();
        assert_eq!(&u[14..15], "7");
    }

    proptest! {
        #[test]
        fn truncate_is_boundary_safe(s in ".{0,64}", max in 0usize..80) {
            let t = truncate_utf8(&s, max);
            prop_assert!(t.len() <= max);
            prop_assert!(s.starts_with(t));
        }

        #[test]
        fn sanitize_is_printable(s in ".{0,64}") {
            prop_assert!(sanitize(&s, 32).chars().all(|c| c.is_ascii_graphic() || c == ' '));
        }
    }
}
