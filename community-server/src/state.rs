// SPDX-License-Identifier: Apache-2.0

//! Shared application state.

use std::collections::HashMap;
use std::net::IpAddr;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use sqlx::SqlitePool;

use crate::config::Config;
use crate::ingest::Ingestor;
use crate::rules::RuleSet;
use crate::tls::SensorCa;

/// State shared by every request handler.
#[derive(Clone)]
pub struct AppState {
    /// Configuration.
    pub cfg: Arc<Config>,
    /// Database.
    pub pool: SqlitePool,
    /// Batch verification and storage.
    pub ingestor: Ingestor,
    /// Loaded detection rules (for display).
    pub rules: Arc<RuleSet>,
    /// Failed-login throttling.
    pub limiter: Arc<LoginLimiter>,
    /// CA issuing sensor client certificates, when mTLS is enabled.
    pub sensor_ca: Option<Arc<SensorCa>>,
    /// SHA-256 fingerprint of the server certificate, if TLS is on.
    pub server_cert_fingerprint: Option<String>,
    /// File holding the first-run setup token.
    pub setup_token_path: PathBuf,
}

/// The client address of a connection, added to every request.
#[derive(Clone, Copy, Debug)]
pub struct ClientAddr(pub IpAddr);

/// Window of the failed-login counter.
const WINDOW: Duration = Duration::from_secs(15 * 60);
/// Most tracked keys, to bound memory under a spraying attack.
const MAX_KEYS: usize = 100_000;

/// Counts failed logins per username and per client address.
#[derive(Debug)]
pub struct LoginLimiter {
    max: u32,
    entries: Mutex<HashMap<String, (u32, Instant)>>,
}

impl LoginLimiter {
    /// At most `max` failures per key within 15 minutes.
    pub fn new(max: u32) -> Self {
        Self {
            max,
            entries: Mutex::new(HashMap::new()),
        }
    }

    /// Whether any of `keys` is currently blocked.
    pub fn blocked(&self, keys: &[String]) -> bool {
        let Ok(map) = self.entries.lock() else {
            return true;
        };
        keys.iter().any(|k| {
            map.get(k)
                .is_some_and(|(n, since)| *n >= self.max && since.elapsed() < WINDOW)
        })
    }

    /// Records a failure for every key.
    pub fn failure(&self, keys: &[String]) {
        let Ok(mut map) = self.entries.lock() else {
            return;
        };
        if map.len() >= MAX_KEYS {
            map.retain(|_, (_, since)| since.elapsed() < WINDOW);
        }
        for k in keys {
            if map.len() >= MAX_KEYS && !map.contains_key(k) {
                continue;
            }
            let e = map.entry(k.clone()).or_insert((0, Instant::now()));
            if e.1.elapsed() >= WINDOW {
                *e = (0, Instant::now());
            }
            e.0 += 1;
        }
    }

    /// Clears the counters after a successful login.
    pub fn success(&self, keys: &[String]) {
        if let Ok(mut map) = self.entries.lock() {
            for k in keys {
                map.remove(k);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn limiter_blocks_after_max_failures() {
        let l = LoginLimiter::new(3);
        let keys = vec!["u:alice".to_string(), "ip:127.0.0.1".to_string()];
        assert!(!l.blocked(&keys));
        for _ in 0..3 {
            l.failure(&keys);
        }
        assert!(l.blocked(&keys));
        assert!(l.blocked(&["u:alice".to_string()]));
        l.success(&keys);
        assert!(!l.blocked(&keys));
    }
}
