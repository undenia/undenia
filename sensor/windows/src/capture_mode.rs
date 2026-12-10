// SPDX-License-Identifier: Apache-2.0

//! Capture mode of the Windows sensor: ETW alone, or ETW with the optional
//! `undenia-filter` minifilter driver.
//!
//! The minifilter is not shipped with the release installer (it needs an EV
//! certificate and Microsoft signing). The service therefore treats it as an
//! optional add-on:
//!
//! - **At start** ([`probe_at_start`]), it tries once to connect to the
//!   driver's port. When the driver is absent, capture runs with ETW alone,
//!   without error and without any reconnection loop. Only
//!   `windows.driver_required = true` (a development setting) turns an
//!   absent driver into a start failure.
//! - **At run time** ([`DriverSupervisor`]), if the driver's port closes
//!   while the service runs (driver unloaded or removed), the service
//!   switches to ETW alone at once, records the change as a signed
//!   `sensor.health` event (`capture_mode`, `previous_capture_mode`,
//!   `capture_mode_reason`), and makes **at most one** reconnection attempt,
//!   [`RECONNECT_DELAY`] later (the case of a driver being updated). If that
//!   attempt fails, the service stays in ETW mode until it restarts.
//!
//! The logic is written against the [`DriverProbe`] trait so that it is
//! tested on every platform with a simulated driver; on Windows the probe is
//! the minifilter communication port.

use std::fmt::Display;
use std::time::Duration;

/// Delay before the single reconnection attempt after the driver went away.
pub const RECONNECT_DELAY: Duration = Duration::from_secs(30);

/// Number of reconnection attempts per service run.
pub const MAX_RECONNECT_ATTEMPTS: u32 = 1;

/// How the Windows sensor captures.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum CaptureMode {
    /// Event Tracing for Windows only (the mode of the released installer).
    Etw,
    /// ETW plus the `undenia-filter` minifilter (tamper protection and
    /// notifications for any process).
    EtwMinifilter,
}

impl CaptureMode {
    /// Value written as `capture_mode` in `sensor.started`, `sensor.health`
    /// and `sensor.stopped`, in the status file and in the Prometheus
    /// metric `undenia_sensor_capture_mode`.
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Etw => "etw",
            Self::EtwMinifilter => "etw+minifilter",
        }
    }
}

impl Display for CaptureMode {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(self.as_str())
    }
}

/// Access to the minifilter's communication port.
pub trait DriverProbe {
    /// A live connection to the driver.
    type Port;
    /// Error of a connection attempt.
    type Error: Display;

    /// Tries once to connect. `Ok(None)` means the driver is not loaded
    /// (its port does not exist): the normal case without the driver.
    fn connect(&mut self) -> Result<Option<Self::Port>, Self::Error>;
}

/// What the configuration asks for (`windows.driver`,
/// `windows.driver_required`).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct DriverPolicy {
    /// Look for the driver at start (default: yes).
    pub enabled: bool,
    /// Refuse to start without it (development only; default: no).
    pub required: bool,
}

/// Why the sensor runs with ETW alone.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum EtwOnlyReason {
    /// `windows.driver = false`.
    Disabled,
    /// The driver is not loaded (not installed, or not started).
    NotInstalled,
    /// The driver is loaded but refused or failed the connection.
    ConnectFailed(String),
}

impl EtwOnlyReason {
    /// Short code for logs and events.
    pub fn code(&self) -> &'static str {
        match self {
            Self::Disabled => "driver_disabled",
            Self::NotInstalled => "driver_not_installed",
            Self::ConnectFailed(_) => "driver_connect_failed",
        }
    }
}

/// Result of the detection at start.
#[derive(Debug)]
pub enum Startup<P> {
    /// The driver is connected.
    WithDriver(P),
    /// Capture runs with ETW alone.
    EtwOnly(EtwOnlyReason),
}

impl<P> Startup<P> {
    /// Capture mode at start.
    pub fn mode(&self) -> CaptureMode {
        match self {
            Self::WithDriver(_) => CaptureMode::EtwMinifilter,
            Self::EtwOnly(_) => CaptureMode::Etw,
        }
    }
}

/// The driver is required (`windows.driver_required = true`) but unusable.
#[derive(Clone, Debug, PartialEq, Eq, thiserror::Error)]
pub enum DriverRequiredError {
    /// The driver is not loaded.
    #[error("the undenia-filter driver is required but not running")]
    Missing,
    /// The connection failed.
    #[error("the undenia-filter driver is required but the connection failed: {0}")]
    Failed(String),
}

/// Detects the driver at start: at most one connection attempt, never a
/// loop.
pub fn probe_at_start<D: DriverProbe>(
    policy: DriverPolicy,
    probe: &mut D,
) -> Result<Startup<D::Port>, DriverRequiredError> {
    if !policy.enabled {
        return Ok(Startup::EtwOnly(EtwOnlyReason::Disabled));
    }
    match probe.connect() {
        Ok(Some(p)) => Ok(Startup::WithDriver(p)),
        Ok(None) if policy.required => Err(DriverRequiredError::Missing),
        Ok(None) => Ok(Startup::EtwOnly(EtwOnlyReason::NotInstalled)),
        Err(e) if policy.required => Err(DriverRequiredError::Failed(e.to_string())),
        Err(e) => Ok(Startup::EtwOnly(EtwOnlyReason::ConnectFailed(
            e.to_string(),
        ))),
    }
}

/// A change of capture mode, to record in the evidence chain.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ModeChange {
    /// Mode before.
    pub from: CaptureMode,
    /// Mode after.
    pub to: CaptureMode,
    /// Short code: `driver_disconnected` or `driver_reconnected`.
    pub reason: &'static str,
}

/// Reason recorded when the driver's port closes while the service runs.
pub const REASON_DISCONNECTED: &str = "driver_disconnected";
/// Reason recorded when the single reconnection attempt succeeds.
pub const REASON_RECONNECTED: &str = "driver_reconnected";

/// Outcome of the reconnection attempt.
#[derive(Debug)]
pub enum Retry<P> {
    /// Not due (or no attempt left).
    NotDue,
    /// Connected again: the caller resumes the driver connection and
    /// records the change.
    Reconnected(P, ModeChange),
    /// Still absent or failing: ETW alone until the service restarts.
    GaveUp(String),
}

/// Tracks the capture mode while the service runs. Times are monotonic
/// milliseconds supplied by the caller, so tests control the clock.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct DriverSupervisor {
    mode: CaptureMode,
    attempts_left: u32,
    retry_at_ms: Option<u64>,
}

impl DriverSupervisor {
    /// Starts in `mode`.
    pub fn new(mode: CaptureMode) -> Self {
        Self {
            mode,
            attempts_left: MAX_RECONNECT_ATTEMPTS,
            retry_at_ms: None,
        }
    }

    /// Current mode.
    pub fn mode(&self) -> CaptureMode {
        self.mode
    }

    /// When the reconnection attempt is scheduled, if it is.
    pub fn retry_at_ms(&self) -> Option<u64> {
        self.retry_at_ms
    }

    /// The driver's port closed unexpectedly at `now_ms`. Switches to ETW
    /// alone and schedules the single reconnection attempt if none was made
    /// yet. Returns the change to record, or `None` if already in ETW mode.
    pub fn on_driver_lost(&mut self, now_ms: u64) -> Option<ModeChange> {
        if self.mode == CaptureMode::Etw {
            return None;
        }
        self.mode = CaptureMode::Etw;
        if self.attempts_left > 0 {
            self.retry_at_ms = Some(now_ms.saturating_add(RECONNECT_DELAY.as_millis() as u64));
        }
        Some(ModeChange {
            from: CaptureMode::EtwMinifilter,
            to: CaptureMode::Etw,
            reason: REASON_DISCONNECTED,
        })
    }

    /// Makes the reconnection attempt if it is due at `now_ms`.
    pub fn poll<D: DriverProbe>(&mut self, probe: &mut D, now_ms: u64) -> Retry<D::Port> {
        match self.retry_at_ms {
            Some(t) if now_ms >= t && self.attempts_left > 0 => {}
            _ => return Retry::NotDue,
        }
        self.retry_at_ms = None;
        self.attempts_left -= 1;
        match probe.connect() {
            Ok(Some(p)) => {
                self.mode = CaptureMode::EtwMinifilter;
                Retry::Reconnected(
                    p,
                    ModeChange {
                        from: CaptureMode::Etw,
                        to: CaptureMode::EtwMinifilter,
                        reason: REASON_RECONNECTED,
                    },
                )
            }
            Ok(None) => Retry::GaveUp("driver not running".into()),
            Err(e) => Retry::GaveUp(e.to_string()),
        }
    }

    /// The caller could not resume a reconnected driver (for example the
    /// protected paths could not be sent): back to ETW alone, without a new
    /// attempt.
    pub fn on_resume_failed(&mut self) -> Option<ModeChange> {
        if self.mode == CaptureMode::Etw {
            return None;
        }
        self.mode = CaptureMode::Etw;
        self.retry_at_ms = None;
        Some(ModeChange {
            from: CaptureMode::EtwMinifilter,
            to: CaptureMode::Etw,
            reason: REASON_DISCONNECTED,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A simulated driver: present or not, failing or not; counts attempts.
    #[derive(Default)]
    struct FakeDriver {
        present: bool,
        fail: Option<&'static str>,
        calls: u32,
    }

    impl DriverProbe for FakeDriver {
        type Port = u32;
        type Error = &'static str;
        fn connect(&mut self) -> Result<Option<u32>, &'static str> {
            self.calls += 1;
            if let Some(e) = self.fail {
                return Err(e);
            }
            Ok(self.present.then_some(self.calls))
        }
    }

    const OPTIONAL: DriverPolicy = DriverPolicy {
        enabled: true,
        required: false,
    };
    const REQUIRED: DriverPolicy = DriverPolicy {
        enabled: true,
        required: true,
    };

    #[test]
    fn mode_names() {
        assert_eq!(CaptureMode::Etw.as_str(), "etw");
        assert_eq!(CaptureMode::EtwMinifilter.to_string(), "etw+minifilter");
        for m in [CaptureMode::Etw, CaptureMode::EtwMinifilter] {
            assert!(undenia_sensor_core::stats::valid_capture_mode(m.as_str()));
        }
    }

    #[test]
    fn absent_driver_means_etw_without_error() {
        let mut d = FakeDriver::default();
        let s = probe_at_start(OPTIONAL, &mut d).unwrap();
        assert_eq!(s.mode(), CaptureMode::Etw);
        assert!(matches!(s, Startup::EtwOnly(EtwOnlyReason::NotInstalled)));
        assert_eq!(d.calls, 1, "a single attempt, no loop");
    }

    #[test]
    fn present_driver_is_used() {
        let mut d = FakeDriver {
            present: true,
            ..FakeDriver::default()
        };
        let s = probe_at_start(OPTIONAL, &mut d).unwrap();
        assert_eq!(s.mode(), CaptureMode::EtwMinifilter);
        assert!(matches!(s, Startup::WithDriver(1)));
    }

    #[test]
    fn disabled_driver_is_not_probed() {
        let mut d = FakeDriver {
            present: true,
            ..FakeDriver::default()
        };
        let policy = DriverPolicy {
            enabled: false,
            required: true,
        };
        let s = probe_at_start(policy, &mut d).unwrap();
        assert!(matches!(s, Startup::EtwOnly(EtwOnlyReason::Disabled)));
        assert_eq!(d.calls, 0);
    }

    #[test]
    fn failing_driver_falls_back_unless_required() {
        let mut d = FakeDriver {
            present: true,
            fail: Some("access denied"),
            ..FakeDriver::default()
        };
        match probe_at_start(OPTIONAL, &mut d).unwrap() {
            Startup::EtwOnly(r) => {
                assert_eq!(r, EtwOnlyReason::ConnectFailed("access denied".into()));
                assert_eq!(r.code(), "driver_connect_failed");
            }
            Startup::WithDriver(_) => panic!("unexpected driver"),
        }
        assert_eq!(
            probe_at_start(REQUIRED, &mut d).unwrap_err(),
            DriverRequiredError::Failed("access denied".into())
        );
        let mut absent = FakeDriver::default();
        assert_eq!(
            probe_at_start(REQUIRED, &mut absent).unwrap_err(),
            DriverRequiredError::Missing
        );
    }

    #[test]
    fn etw_only_never_retries() {
        let mut d = FakeDriver::default();
        let mut s = DriverSupervisor::new(CaptureMode::Etw);
        assert_eq!(s.on_driver_lost(0), None);
        for t in [0, 30_000, 3_600_000, u64::MAX] {
            assert!(matches!(s.poll(&mut d, t), Retry::NotDue));
        }
        assert_eq!(d.calls, 0);
    }

    #[test]
    fn driver_removed_switches_to_etw_with_one_bounded_retry() {
        let mut d = FakeDriver::default();
        let mut s = DriverSupervisor::new(CaptureMode::EtwMinifilter);
        let change = s.on_driver_lost(1_000).unwrap();
        assert_eq!(change.from, CaptureMode::EtwMinifilter);
        assert_eq!(change.to, CaptureMode::Etw);
        assert_eq!(change.reason, REASON_DISCONNECTED);
        assert_eq!(s.mode(), CaptureMode::Etw);
        assert_eq!(s.retry_at_ms(), Some(31_000));
        // A second notification of the same loss records nothing.
        assert_eq!(s.on_driver_lost(1_001), None);
        // Not before the delay.
        assert!(matches!(s.poll(&mut d, 30_999), Retry::NotDue));
        assert_eq!(d.calls, 0);
        // One attempt, then never again.
        assert!(matches!(s.poll(&mut d, 31_000), Retry::GaveUp(_)));
        for t in [31_001, 61_000, u64::MAX] {
            assert!(matches!(s.poll(&mut d, t), Retry::NotDue));
        }
        assert_eq!(d.calls, 1);
        assert_eq!(s.mode(), CaptureMode::Etw);
    }

    #[test]
    fn driver_back_within_the_delay_is_reconnected_once() {
        let mut d = FakeDriver::default();
        let mut s = DriverSupervisor::new(CaptureMode::EtwMinifilter);
        s.on_driver_lost(0).unwrap();
        d.present = true; // e.g. the driver was updated
        match s.poll(&mut d, RECONNECT_DELAY.as_millis() as u64) {
            Retry::Reconnected(port, change) => {
                assert_eq!(port, 1);
                assert_eq!(change.to, CaptureMode::EtwMinifilter);
                assert_eq!(change.reason, REASON_RECONNECTED);
            }
            r => panic!("unexpected {r:?}"),
        }
        assert_eq!(s.mode(), CaptureMode::EtwMinifilter);
        // Lost again: ETW alone, and no attempt is left.
        assert!(s.on_driver_lost(100_000).is_some());
        assert_eq!(s.retry_at_ms(), None);
        assert!(matches!(s.poll(&mut d, u64::MAX), Retry::NotDue));
        assert_eq!(d.calls, 1);
    }

    #[test]
    fn resume_failure_returns_to_etw() {
        let mut d = FakeDriver {
            present: true,
            ..FakeDriver::default()
        };
        let mut s = DriverSupervisor::new(CaptureMode::EtwMinifilter);
        s.on_driver_lost(0).unwrap();
        assert!(matches!(s.poll(&mut d, u64::MAX), Retry::Reconnected(..)));
        let c = s.on_resume_failed().unwrap();
        assert_eq!(c.to, CaptureMode::Etw);
        assert_eq!(s.on_resume_failed(), None);
        assert!(matches!(s.poll(&mut d, u64::MAX), Retry::NotDue));
    }

    #[test]
    fn retry_time_saturates() {
        let mut s = DriverSupervisor::new(CaptureMode::EtwMinifilter);
        s.on_driver_lost(u64::MAX - 1).unwrap();
        assert_eq!(s.retry_at_ms(), Some(u64::MAX));
    }
}
