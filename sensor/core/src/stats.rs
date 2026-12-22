// SPDX-License-Identifier: Apache-2.0

//! Counters shared between the sensor's tasks, exported as `sensor.health`
//! events and, optionally, in the Prometheus text format.

use std::fmt::Write as _;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::RwLock;

/// Value of [`Stats::acked_seq`] and [`Stats::head_seq`] when unknown.
pub const NONE: u64 = u64::MAX;

macro_rules! counters {
    ($($(#[$m:meta])* $name:ident : $kind:literal,)*) => {
        /// Shared counters. All fields are monotonic counters unless noted.
        #[derive(Debug)]
        pub struct Stats {
            $($(#[$m])* pub $name: AtomicU64,)*
            /// Capture mode reported by the platform layer (for example
            /// `"etw"` or `"etw+minifilter"` on Windows); `None` when the
            /// platform does not report one. Set through
            /// [`Stats::set_capture_mode`].
            capture_mode: RwLock<Option<String>>,
        }

        impl Default for Stats {
            fn default() -> Self {
                Self { $($name: AtomicU64::new(0),)* capture_mode: RwLock::new(None) }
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
                if let Some(mode) = self.capture_mode() {
                    // Info-style gauge: the label carries the value. Modes are
                    // validated by `valid_capture_mode`, so no escaping is needed.
                    let _ = writeln!(out, "# TYPE undenia_sensor_capture_mode gauge");
                    let _ = writeln!(out, "undenia_sensor_capture_mode{{mode=\"{mode}\"}} 1");
                }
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
    /// 1 while the capture mode in force can miss events without recording
    /// a `sensor.gap` (best effort, e.g. macOS `userspace`), else 0 (gauge).
    capture_best_effort: "gauge",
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
            "capture_mode": self.capture_mode(),
            "completeness": if Self::get(&self.capture_best_effort) == 1 {
                "best_effort"
            } else {
                "exhaustive"
            },
        })
        .to_string()
    }

    /// Current capture mode, if the platform layer reports one.
    pub fn capture_mode(&self) -> Option<String> {
        match self.capture_mode.read() {
            Ok(g) => g.clone(),
            Err(p) => p.into_inner().clone(),
        }
    }

    /// Records the capture mode. Invalid values (see [`valid_capture_mode`])
    /// are ignored.
    pub fn set_capture_mode(&self, mode: Option<&str>) {
        if mode.is_some_and(|m| !valid_capture_mode(m)) {
            return;
        }
        let v = mode.map(str::to_owned);
        match self.capture_mode.write() {
            Ok(mut g) => *g = v,
            Err(p) => *p.into_inner() = v,
        }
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

/// Largest capture mode name.
pub const MAX_CAPTURE_MODE_LEN: usize = 32;

/// A capture mode name is 1 to [`MAX_CAPTURE_MODE_LEN`] characters among
/// `a-z`, `0-9`, `+`, `-` and `_` (it is used as a Prometheus label value).
pub fn valid_capture_mode(mode: &str) -> bool {
    !mode.is_empty()
        && mode.len() <= MAX_CAPTURE_MODE_LEN
        && mode.bytes().all(|b| {
            b.is_ascii_lowercase() || b.is_ascii_digit() || matches!(b, b'+' | b'-' | b'_')
        })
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

    #[test]
    fn capture_mode() {
        let s = Stats::new();
        assert_eq!(s.capture_mode(), None);
        assert!(!s.render_prometheus().contains("capture_mode"));
        assert!(s.status_json(1).contains("\"capture_mode\":null"));
        s.set_capture_mode(Some("etw+minifilter"));
        assert!(s
            .render_prometheus()
            .contains("undenia_sensor_capture_mode{mode=\"etw+minifilter\"} 1\n"));
        assert!(s
            .status_json(1)
            .contains("\"capture_mode\":\"etw+minifilter\""));
        // Invalid values are ignored.
        s.set_capture_mode(Some("etw\"} 1\nx"));
        s.set_capture_mode(Some(""));
        s.set_capture_mode(Some(&"a".repeat(MAX_CAPTURE_MODE_LEN + 1)));
        assert_eq!(s.capture_mode().as_deref(), Some("etw+minifilter"));
        s.set_capture_mode(Some("etw"));
        assert_eq!(s.capture_mode().as_deref(), Some("etw"));
        s.set_capture_mode(None);
        assert_eq!(s.capture_mode(), None);
    }
}
