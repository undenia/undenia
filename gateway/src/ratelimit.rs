// SPDX-License-Identifier: Apache-2.0

//! Per-agent token bucket rate limiting.

use std::collections::HashMap;
use std::sync::Mutex;
use std::time::Instant;

/// Most agents tracked at once; idle buckets are evicted beyond this.
pub const MAX_KEYS: usize = 100_000;

#[derive(Clone, Copy, Debug)]
struct Bucket {
    tokens: f64,
    last: Instant,
}

/// A token bucket per key.
#[derive(Debug)]
pub struct RateLimiter {
    per_sec: f64,
    burst: f64,
    buckets: Mutex<HashMap<String, Bucket>>,
}

impl RateLimiter {
    /// `per_minute` sustained requests and `burst` requests at once.
    pub fn new(per_minute: u32, burst: u32) -> Self {
        Self {
            per_sec: f64::from(per_minute) / 60.0,
            burst: f64::from(burst.max(1)),
            buckets: Mutex::new(HashMap::new()),
        }
    }

    /// Takes one token for `key` at `now`; false when the limit is exceeded.
    pub fn check_at(&self, key: &str, now: Instant) -> bool {
        let mut map = self.buckets.lock().unwrap_or_else(|e| e.into_inner());
        if map.len() >= MAX_KEYS && !map.contains_key(key) {
            let full_after = self.burst / self.per_sec.max(f64::MIN_POSITIVE);
            map.retain(|_, b| now.duration_since(b.last).as_secs_f64() < full_after);
            if map.len() >= MAX_KEYS {
                return false;
            }
        }
        let b = map.entry(key.to_owned()).or_insert(Bucket {
            tokens: self.burst,
            last: now,
        });
        let elapsed = now.saturating_duration_since(b.last).as_secs_f64();
        b.tokens = (b.tokens + elapsed * self.per_sec).min(self.burst);
        b.last = now;
        if b.tokens >= 1.0 {
            b.tokens -= 1.0;
            true
        } else {
            false
        }
    }

    /// Takes one token for `key` now.
    pub fn check(&self, key: &str) -> bool {
        self.check_at(key, Instant::now())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Duration;

    #[test]
    fn burst_then_refill() {
        let r = RateLimiter::new(60, 3);
        let t = Instant::now();
        assert!(r.check_at("a", t));
        assert!(r.check_at("a", t));
        assert!(r.check_at("a", t));
        assert!(!r.check_at("a", t));
        assert!(r.check_at("b", t), "keys are independent");
        assert!(r.check_at("a", t + Duration::from_secs(1)));
        assert!(!r.check_at("a", t + Duration::from_secs(1)));
    }
}
