// SPDX-License-Identifier: Apache-2.0

//! Capture mode of the macOS sensor: user space, or Endpoint Security.
//!
//! The Endpoint Security system extension needs the restricted entitlement
//! `com.apple.developer.endpoint-security.client`, which Apple grants on
//! request. Until it is granted the extension is not shipped, and the
//! sensor runs as a launchd daemon that captures in **user space** with
//! public interfaces only (libproc, kqueue, FSEvents; see
//! [`crate::userspace`]).
//!
//! At start the daemon decides once ([`probe_at_start`]), without error and
//! without any retry loop:
//!
//! - when the extension is installed, enabled and its core holds the
//!   capture lock ([`crate::capture_lock`]), the extension captures with
//!   Endpoint Security ([`CaptureMode::EndpointSecurity`]) and the daemon
//!   exits successfully without touching the evidence chain;
//! - otherwise the daemon captures in user space
//!   ([`CaptureMode::Userspace`]) and says why ([`UserspaceReason`]).
//!
//! An enabled extension gets a bounded grace period to start its core (it
//! may still be starting at boot): [`StartupOptions::wait`], checked every
//! [`StartupOptions::poll`]. The logic is written against the
//! [`EndpointSecurityProbe`] trait and tested on every platform; on macOS the
//! probe reads `systemextensionsctl list` and the capture lock.

use std::fmt::Display;
use std::time::Duration;

/// Bundle identifier of the Endpoint Security system extension.
pub const EXTENSION_BUNDLE_ID: &str = "com.undenia.sensor.extension";

/// Capture modes whose events carry `"completeness": "best_effort"`
/// (SPEC §6): they can miss events without recording a `sensor.gap`.
pub const BEST_EFFORT_MODES: &[&str] = &["userspace"];

/// How the macOS sensor captures.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum CaptureMode {
    /// Public user-space interfaces (libproc, kqueue, FSEvents), no
    /// restricted entitlement. Best effort: see `sensor/macos/README.md`.
    Userspace,
    /// The Endpoint Security system extension (not shipped until Apple
    /// grants the entitlement).
    EndpointSecurity,
}

impl CaptureMode {
    /// Value written as `capture_mode` in `sensor.started`, `sensor.health`
    /// and `sensor.stopped`, in the status file and in the Prometheus
    /// metric `undenia_sensor_capture_mode`.
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Userspace => "userspace",
            Self::EndpointSecurity => "endpoint-security",
        }
    }

    /// Whether events captured in this mode are best effort.
    pub fn best_effort(self) -> bool {
        BEST_EFFORT_MODES.contains(&self.as_str())
    }
}

impl Display for CaptureMode {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(self.as_str())
    }
}

/// State of the extension as reported by `systemextensionsctl list`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum ExtensionState {
    /// No line for the extension.
    NotInstalled,
    /// Activated, waiting for the user's approval in System Settings.
    AwaitingApproval,
    /// Listed, but not `[activated enabled]` (the state is given).
    NotEnabled(String),
    /// `[activated enabled]`.
    Enabled,
}

/// Parses the output of `systemextensionsctl list` for `bundle_id`.
///
/// Lines look like
/// `*\t*\tTEAMID\tcom.undenia.sensor.extension (0.1.0/1)\tUndenia\t[activated enabled]`.
/// Several lines may exist for one bundle (an old version waiting to be
/// removed): the extension is enabled when any of them is
/// `[activated enabled]`.
pub fn parse_systemextensionsctl(output: &str, bundle_id: &str) -> ExtensionState {
    let mut listed = None;
    let mut waiting = false;
    for line in output.lines().take(10_000) {
        let Some(at) = line.find(bundle_id) else {
            continue;
        };
        // The bundle id must be a whole field, followed by " (version)".
        let after = &line[at + bundle_id.len()..];
        if !(after.starts_with(' ') || after.starts_with('\t') || after.is_empty()) {
            continue;
        }
        let before = line[..at].chars().last();
        if before.is_some_and(|c| !c.is_whitespace()) {
            continue;
        }
        let state = line
            .rfind('[')
            .and_then(|a| line[a + 1..].find(']').map(|b| &line[a + 1..a + 1 + b]))
            .unwrap_or("")
            .trim()
            .to_owned();
        if state == "activated enabled" {
            return ExtensionState::Enabled;
        }
        if state.contains("waiting for user") {
            waiting = true;
        }
        listed.get_or_insert(state);
    }
    match (waiting, listed) {
        (true, _) => ExtensionState::AwaitingApproval,
        (false, Some(s)) => {
            ExtensionState::NotEnabled(s.chars().filter(|c| !c.is_control()).take(64).collect())
        }
        (false, None) => ExtensionState::NotInstalled,
    }
}

/// What the daemon can learn about the Endpoint Security extension.
pub trait EndpointSecurityProbe {
    /// State of the extension (`systemextensionsctl list` on macOS). An
    /// error means the state could not be read.
    fn extension_state(&mut self) -> Result<ExtensionState, String>;

    /// Whether another process (the extension's core) holds the capture
    /// lock of the state folder.
    fn capture_held_elsewhere(&mut self) -> bool;
}

/// `[platform] endpoint_security`: whether to look for the extension.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Policy {
    /// Use the extension when it is enabled and running (default).
    Auto,
    /// Never: always capture in user space.
    Off,
}

/// Settings of the detection at start.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct StartupOptions {
    /// What the configuration asks for.
    pub policy: Policy,
    /// How long an enabled extension may take to start its core.
    pub wait: Duration,
    /// Interval between checks of the capture lock during `wait`.
    pub poll: Duration,
}

impl Default for StartupOptions {
    fn default() -> Self {
        Self {
            policy: Policy::Auto,
            wait: Duration::from_secs(20),
            poll: Duration::from_millis(500),
        }
    }
}

/// Why the sensor captures in user space.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum UserspaceReason {
    /// `[platform] endpoint_security = "off"`.
    Disabled,
    /// The extension is not installed (the released package does not ship
    /// it).
    NotInstalled,
    /// The extension waits for the user's approval.
    AwaitingApproval,
    /// The extension is installed but not enabled (state given).
    NotEnabled(String),
    /// The extension is enabled but its core did not start within the grace
    /// period (for example Full Disk Access is missing, or the entitlement
    /// was refused).
    NotRunning,
    /// `systemextensionsctl` could not be run or read.
    ProbeFailed(String),
}

impl UserspaceReason {
    /// Short code for logs, events (`capture_mode_reason`) and `probe`.
    pub fn code(&self) -> &'static str {
        match self {
            Self::Disabled => "endpoint_security_disabled",
            Self::NotInstalled => "endpoint_security_not_installed",
            Self::AwaitingApproval => "endpoint_security_not_approved",
            Self::NotEnabled(_) => "endpoint_security_not_enabled",
            Self::NotRunning => "endpoint_security_not_running",
            Self::ProbeFailed(_) => "endpoint_security_probe_failed",
        }
    }
}

/// Result of the detection at start.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Startup {
    /// The extension captures with Endpoint Security: the daemon must not
    /// capture (it would start a second chain on the same state).
    EndpointSecurity,
    /// The daemon captures in user space.
    Userspace(UserspaceReason),
}

impl Startup {
    /// Capture mode on this machine.
    pub fn mode(&self) -> CaptureMode {
        match self {
            Self::EndpointSecurity => CaptureMode::EndpointSecurity,
            Self::Userspace(_) => CaptureMode::Userspace,
        }
    }

    /// Short reason code (`"endpoint_security_running"` when the extension
    /// captures).
    pub fn reason(&self) -> &'static str {
        match self {
            Self::EndpointSecurity => "endpoint_security_running",
            Self::Userspace(r) => r.code(),
        }
    }
}

/// Detects, once, whether the Endpoint Security extension captures on this
/// machine. Never fails and never loops: at most
/// `wait / poll + 1` checks of the capture lock when the extension is
/// enabled, a single `systemextensionsctl` run otherwise.
pub fn probe_at_start<P: EndpointSecurityProbe>(
    probe: &mut P,
    opts: StartupOptions,
    sleep: &mut dyn FnMut(Duration),
) -> Startup {
    if opts.policy == Policy::Off {
        return Startup::Userspace(UserspaceReason::Disabled);
    }
    match probe.extension_state() {
        Err(e) => Startup::Userspace(UserspaceReason::ProbeFailed(
            e.chars().filter(|c| !c.is_control()).take(200).collect(),
        )),
        Ok(ExtensionState::NotInstalled) => Startup::Userspace(UserspaceReason::NotInstalled),
        Ok(ExtensionState::AwaitingApproval) => {
            Startup::Userspace(UserspaceReason::AwaitingApproval)
        }
        Ok(ExtensionState::NotEnabled(s)) => Startup::Userspace(UserspaceReason::NotEnabled(s)),
        Ok(ExtensionState::Enabled) => {
            let poll = opts.poll.max(Duration::from_millis(10));
            let checks = opts.wait.as_millis() / poll.as_millis() + 1;
            for i in 0..checks {
                if probe.capture_held_elsewhere() {
                    return Startup::EndpointSecurity;
                }
                if i + 1 < checks {
                    sleep(poll);
                }
            }
            Startup::Userspace(UserspaceReason::NotRunning)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const LISTED: &str = "2 extension(s)\n--- com.apple.system_extension.endpoint_security\nenabled\tactive\tteamID\tbundleID (version)\tname\t[state]\n\t\tABCDE12345\tcom.undenia.sensor.extension (0.0.9/1)\tUndenia Sensor\t[terminated waiting to uninstall on reboot]\n*\t*\tABCDE12345\tcom.undenia.sensor.extension (0.1.0/2)\tUndenia Sensor\t[activated enabled]\n";

    struct Fake {
        state: Result<ExtensionState, String>,
        held_after: Option<usize>,
        checks: usize,
    }

    impl EndpointSecurityProbe for Fake {
        fn extension_state(&mut self) -> Result<ExtensionState, String> {
            self.state.clone()
        }
        fn capture_held_elsewhere(&mut self) -> bool {
            self.checks += 1;
            self.held_after.is_some_and(|n| self.checks > n)
        }
    }

    fn fake(state: Result<ExtensionState, String>, held_after: Option<usize>) -> Fake {
        Fake {
            state,
            held_after,
            checks: 0,
        }
    }

    fn opts() -> StartupOptions {
        StartupOptions {
            policy: Policy::Auto,
            wait: Duration::from_secs(2),
            poll: Duration::from_millis(500),
        }
    }

    #[test]
    fn names() {
        assert_eq!(CaptureMode::Userspace.as_str(), "userspace");
        assert_eq!(
            CaptureMode::EndpointSecurity.to_string(),
            "endpoint-security"
        );
        assert!(CaptureMode::Userspace.best_effort());
        assert!(!CaptureMode::EndpointSecurity.best_effort());
        for m in [CaptureMode::Userspace, CaptureMode::EndpointSecurity] {
            assert!(undenia_sensor_core::stats::valid_capture_mode(m.as_str()));
        }
    }

    #[test]
    fn parses_systemextensionsctl() {
        let id = EXTENSION_BUNDLE_ID;
        assert_eq!(
            parse_systemextensionsctl(LISTED, id),
            ExtensionState::Enabled
        );
        assert_eq!(
            parse_systemextensionsctl("0 extension(s)\n", id),
            ExtensionState::NotInstalled
        );
        assert_eq!(
            parse_systemextensionsctl("", id),
            ExtensionState::NotInstalled
        );
        let waiting =
            "*\t\tT\tcom.undenia.sensor.extension (0.1.0/2)\tU\t[activated waiting for user]\n";
        assert_eq!(
            parse_systemextensionsctl(waiting, id),
            ExtensionState::AwaitingApproval
        );
        let disabled = "\t\tT\tcom.undenia.sensor.extension (0.1.0/2)\tU\t[activated disabled]\n";
        assert_eq!(
            parse_systemextensionsctl(disabled, id),
            ExtensionState::NotEnabled("activated disabled".into())
        );
        // Another bundle whose id contains ours is not ours.
        let other = "*\t*\tT\tcom.undenia.sensor.extension2 (1/1)\tX\t[activated enabled]\n*\t*\tT\txcom.undenia.sensor.extension (1/1)\tX\t[activated enabled]\n";
        assert_eq!(
            parse_systemextensionsctl(other, id),
            ExtensionState::NotInstalled
        );
        // No brackets: listed with an empty state.
        assert_eq!(
            parse_systemextensionsctl("com.undenia.sensor.extension (1/1)\n", id),
            ExtensionState::NotEnabled(String::new())
        );
    }

    #[test]
    fn extension_absent_means_userspace_without_waiting() {
        let mut slept = Vec::new();
        for (state, want) in [
            (
                Ok(ExtensionState::NotInstalled),
                UserspaceReason::NotInstalled,
            ),
            (
                Ok(ExtensionState::AwaitingApproval),
                UserspaceReason::AwaitingApproval,
            ),
            (
                Ok(ExtensionState::NotEnabled("activated disabled".into())),
                UserspaceReason::NotEnabled("activated disabled".into()),
            ),
            (
                Err("systemextensionsctl: not found\n".into()),
                UserspaceReason::ProbeFailed("systemextensionsctl: not found".into()),
            ),
        ] {
            let mut p = fake(state, Some(0));
            let s = probe_at_start(&mut p, opts(), &mut |d| slept.push(d));
            assert_eq!(s, Startup::Userspace(want));
            assert_eq!(s.mode(), CaptureMode::Userspace);
            assert_eq!(p.checks, 0);
        }
        assert!(slept.is_empty());
    }

    #[test]
    fn running_extension_takes_over() {
        let mut slept = Vec::new();
        let mut p = fake(Ok(ExtensionState::Enabled), Some(2));
        let s = probe_at_start(&mut p, opts(), &mut |d| slept.push(d));
        assert_eq!(s, Startup::EndpointSecurity);
        assert_eq!(s.mode(), CaptureMode::EndpointSecurity);
        assert_eq!(s.reason(), "endpoint_security_running");
        assert_eq!(p.checks, 3);
        assert_eq!(slept.len(), 2);
    }

    #[test]
    fn enabled_but_not_running_is_bounded() {
        let mut slept = Vec::new();
        let mut p = fake(Ok(ExtensionState::Enabled), None);
        let s = probe_at_start(&mut p, opts(), &mut |d| slept.push(d));
        assert_eq!(s, Startup::Userspace(UserspaceReason::NotRunning));
        assert_eq!(s.reason(), "endpoint_security_not_running");
        // 2 s / 500 ms + 1 checks, one sleep between each.
        assert_eq!(p.checks, 5);
        assert_eq!(slept, vec![Duration::from_millis(500); 4]);
        // A zero poll interval cannot turn into a busy loop.
        let mut p = fake(Ok(ExtensionState::Enabled), None);
        let o = StartupOptions {
            poll: Duration::ZERO,
            wait: Duration::from_millis(100),
            ..opts()
        };
        probe_at_start(&mut p, o, &mut |_| {});
        assert_eq!(p.checks, 11);
    }

    #[test]
    fn policy_off_never_probes() {
        let mut p = fake(Ok(ExtensionState::Enabled), Some(0));
        let o = StartupOptions {
            policy: Policy::Off,
            ..opts()
        };
        let s = probe_at_start(&mut p, o, &mut |_| {});
        assert_eq!(s, Startup::Userspace(UserspaceReason::Disabled));
        assert_eq!(s.reason(), "endpoint_security_disabled");
        assert_eq!(p.checks, 0);
    }
}
