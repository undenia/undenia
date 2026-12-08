// SPDX-License-Identifier: Apache-2.0

//! Counters shared between the sensor's tasks, exported as `sensor.health`
//! events and, optionally, in the Prometheus text format.

use std::fmt::Write as _;
use std::sync::atomic::{AtomicU64, Ordering};

/// Value of [`Stats::acked_seq`] and [`Stats::head_seq`] when unknown.
pub const NONE: u64 = u64::MAX;

macro_rules! counters {
    ($($(#[$m:meta])* $name:ident : $kind:literal,)*) => {
        /// Shared counters. All fields are monotonic counters unless noted.
        #[derive(Debug)]
        pub struct Stats {
            $($(#[$m])* pub $name: AtomicU64,)*
        }

        impl Default for Stats {
            fn default() -> Self {
                Self { $($name: AtomicU64::new(0),)* }
            }
        }

        impl Stats {
            /// Renders the Prometheus text exposition format.
            pub fn render_prometheus(&self) -> String {
                let mut out = String::new();
                $(
                    let v = self.$name.load(Ordering::Relaxed);
                    if v != NONE {
                        let _ = writeln!(out, "# TYPE undenia_sensor_{} {}", stringify!($name), $kind);
                        let _ = writeln!(out, "undenia_sensor_{} {}", stringify!($name), v);
                    }
                )*
                out
            }
        }
    };
}

counters! {
    /// Observations received from capture layers.
    observed: "counter",
    /// Observations attributed to an agent and chained.
    recorded: "counter",
    /// Observations dropped by the agent filter.
    filtered: "counter",
    /// Observations lost before chaining (queue or buffer full, kernel ring
    /// buffer overflow).
    lost: "counter",
    /// `sensor.gap` events written.
    gaps: "counter",
    /// Checkpoints signed.
    checkpoints: "counter",
    /// Tampering attempts recorded.
    tamper: "counter",
    /// Batches sent.
    batches_sent: "counter",
    /// Upload errors (connection, timeout, protocol).
    upload_errors: "counter",
    /// Highest acknowledged position (gauge).
    acked_seq: "gauge",
    /// Newest chained position (gauge).
    head_seq: "gauge",
    /// Buffer size on disk in bytes (gauge).
    buffer_bytes: "gauge",
    /// Agent processes currently tracked (gauge).
    tracked_processes: "gauge",
    /// SDK messages accepted.
    sdk_accepted: "counter",
    /// SDK messages rejected.
    sdk_rejected: "counter",
    /// Upload lag in milliseconds (gauge).
    send_lag_ms: "gauge",
    /// Last pipeline housekeeping, Unix milliseconds (gauge, liveness).
    last_tick_ms: "gauge",
}

impl Stats {
    /// New counters with unknown positions.
    pub fn new() -> Self {
        let s = Self::default();
        s.acked_seq.store(NONE, Ordering::Relaxed);
        s.head_seq.store(NONE, Ordering::Relaxed);
        s
    }

    /// Liveness: the pipeline ran its housekeeping in the last `max_ms`.
    pub fn is_live(&self, now_ms: u64, max_ms: u64) -> bool {
        let t = Self::get(&self.last_tick_ms);
        t != 0 && now_ms.saturating_sub(t) <= max_ms
    }

    /// Readiness: live, and the chain has started.
    pub fn is_ready(&self, now_ms: u64, max_ms: u64) -> bool {
        self.is_live(now_ms, max_ms) && Self::get(&self.head_seq) != NONE
    }

    /// Status document written for `undenia-sensor health`.
    pub fn status_json(&self, now_ms: u64) -> String {
        let opt = |c: &AtomicU64| {
            let v = Self::get(c);
            if v == NONE {
                serde_json::Value::Null
            } else {
                serde_json::Value::from(v)
            }
        };
        serde_json::json!({
            "time_ms": now_ms,
            "last_tick_ms": Self::get(&self.last_tick_ms),
            "head_seq": opt(&self.head_seq),
            "acked_seq": opt(&self.acked_seq),
            "buffer_bytes": Self::get(&self.buffer_bytes),
            "lost": Self::get(&self.lost),
            "upload_errors": Self::get(&self.upload_errors),
        })
        .to_string()
    }

    /// Adds to a counter.
    pub fn add(c: &AtomicU64, n: u64) {
        c.fetch_add(n, Ordering::Relaxed);
    }

    /// Reads a counter.
    pub fn get(c: &AtomicU64) -> u64 {
        c.load(Ordering::Relaxed)
    }

    /// Sets a gauge.
    pub fn set(c: &AtomicU64, v: u64) {
        c.store(v, Ordering::Relaxed);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn prometheus() {
        let s = Stats::new();
        Stats::add(&s.recorded, 3);
        let t = s.render_prometheus();
        assert!(t.contains("undenia_sensor_recorded 3\n"));
        assert!(t.contains("# TYPE undenia_sensor_recorded counter\n"));
        assert!(!t.contains("acked_seq"));
        Stats::set(&s.acked_seq, 7);
        assert!(s
            .render_prometheus()
            .contains("undenia_sensor_acked_seq 7\n"));
    }
}
