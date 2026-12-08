// SPDX-License-Identifier: Apache-2.0

//! Identifiers and clocks.

use std::time::{SystemTime, UNIX_EPOCH};

use undenia_format::{Timestamp, Uuid7};

use crate::error::{Result, SensorError};

/// A fresh UUID v7 from the system clock and the OS random source.
pub fn new_uuid7() -> Result<Uuid7> {
    let mut rand = [0u8; 10];
    getrandom::fill(&mut rand).map_err(|e| SensorError::Random(e.to_string()))?;
    Ok(Uuid7::from_parts(unix_ms(), rand))
}

/// A fresh UUID v7 as a string, or a time-based fallback if the random
/// source fails (only used for session labels, never for keys).
pub fn session_id() -> String {
    match new_uuid7() {
        Ok(u) => u.to_string(),
        Err(_) => Uuid7::from_parts(unix_ms(), [0; 10]).to_string(),
    }
}

/// Milliseconds since the Unix epoch (0 if the clock is before 1970).
pub fn unix_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

/// Current wall-clock time as an event timestamp.
pub fn now() -> Timestamp {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos().min(u128::from(u64::MAX)) as u64)
        .unwrap_or(0);
    Timestamp::from_unix_nanos(nanos)
        .or_else(|| Timestamp::from_unix_nanos(0))
        .unwrap_or_else(epoch)
}

fn epoch() -> Timestamp {
    // `from_unix_nanos(0)` cannot fail; this keeps the function total.
    #[allow(clippy::unwrap_used)]
    Timestamp::from_unix_nanos(0).unwrap()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn uuids_are_unique() {
        let a = new_uuid7().unwrap();
        let b = new_uuid7().unwrap();
        assert_ne!(a, b);
        assert!(a.unix_ms() > 1_700_000_000_000);
        assert_ne!(session_id(), session_id());
        assert!(now().unix_nanos().unwrap() > 0);
    }
}
