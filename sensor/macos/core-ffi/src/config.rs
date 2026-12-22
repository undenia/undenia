// SPDX-License-Identifier: Apache-2.0

//! macOS defaults of the configuration.
//!
//! The sensor reads `/Library/Application Support/Undenia/config.toml` (core
//! sections only). macOS-specific settings of the extension (Secure Enclave
//! requirement, muted paths) are managed preferences of the domain
//! `com.undenia.sensor`, deployed by MDM, and read on the Swift side.

use std::path::Path;

use undenia_sensor_core::config::Config;

use crate::error::{MacError, Result};

/// Data folder.
pub const DATA_DIR: &str = "/Library/Application Support/Undenia";
/// Default configuration file.
pub const CONFIG_FILE: &str = "/Library/Application Support/Undenia/config.toml";
/// State folder (sensor id, buffer, keys).
pub const STATE_DIR: &str = "/Library/Application Support/Undenia/state";
/// SDK socket.
pub const SDK_SOCKET: &str = "/var/run/undenia/sdk.sock";
/// Host application.
pub const APP_DIR: &str = "/Applications/Undenia.app/";
/// Maximum size of the configuration file.
pub const MAX_CONFIG_BYTES: u64 = 1024 * 1024;

fn table<'a>(t: &'a mut toml::Table, key: &str) -> Result<&'a mut toml::Table> {
    match t
        .entry(key)
        .or_insert_with(|| toml::Value::Table(toml::Table::new()))
    {
        toml::Value::Table(x) => Ok(x),
        _ => Err(MacError::Config(format!("[{key}] must be a table"))),
    }
}

/// Parses the configuration with the macOS defaults.
pub fn parse(text: &str) -> Result<Config> {
    let mut t: toml::Table = text
        .parse()
        .map_err(|e: toml::de::Error| MacError::Config(e.to_string()))?;
    table(&mut t, "sensor")?
        .entry("state_dir")
        .or_insert_with(|| toml::Value::String(STATE_DIR.into()));
    table(&mut t, "sdk")?
        .entry("socket")
        .or_insert_with(|| toml::Value::String(SDK_SOCKET.into()));
    let capture = table(&mut t, "capture")?;
    capture.entry("protected_paths").or_insert_with(|| {
        toml::Value::Array(vec![
            toml::Value::String(format!("{DATA_DIR}/")),
            toml::Value::String(APP_DIR.into()),
            toml::Value::String("/Library/LaunchDaemons/com.undenia.".into()),
        ])
    });
    capture.entry("exclude_path_prefixes").or_insert_with(|| {
        toml::Value::Array(
            [
                "/dev/null",
                "/dev/tty",
                "/dev/urandom",
                "/dev/random",
                "/dev/dtracehelper",
            ]
            .iter()
            .map(|s| toml::Value::String((*s).into()))
            .collect(),
        )
    });
    let c: Config = toml::Value::Table(t)
        .try_into()
        .map_err(|e: toml::de::Error| MacError::Config(e.to_string()))?;
    c.validate()?;
    Ok(c)
}

/// Reads and parses a configuration file.
pub fn load(path: &Path) -> Result<Config> {
    use std::io::Read;
    let f = std::fs::File::open(path)
        .map_err(|e| MacError::Config(format!("opening {}: {e}", path.display())))?;
    let mut text = String::new();
    f.take(MAX_CONFIG_BYTES + 1)
        .read_to_string(&mut text)
        .map_err(|e| MacError::Config(format!("reading {}: {e}", path.display())))?;
    if text.len() as u64 > MAX_CONFIG_BYTES {
        return Err(MacError::Config("configuration file too large".into()));
    }
    parse(&text)
}

/// `[platform]` settings of the user-space daemon.
///
/// ```toml
/// [platform]
/// endpoint_security = "auto"        # "auto" (use the extension when it runs) or "off"
/// endpoint_security_wait_secs = 20  # grace period for an enabled extension to start
/// poll_interval_ms = 500            # process table sample interval
/// kqueue = true                     # exit status and immediate samples on fork/exec
/// fsevents = true                   # immediate descriptor samples on file changes
/// ```
#[derive(Clone, Debug, serde::Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields, default)]
pub struct MacSettings {
    /// `"auto"` or `"off"`.
    pub endpoint_security: String,
    /// Grace period for an enabled extension (0 to 300 s).
    pub endpoint_security_wait_secs: u64,
    /// Sample interval (100 ms to 60 s).
    pub poll_interval_ms: u64,
    /// Use kqueue on agent processes.
    pub kqueue: bool,
    /// Use FSEvents on agent working directories.
    pub fsevents: bool,
}

impl Default for MacSettings {
    fn default() -> Self {
        Self {
            endpoint_security: "auto".into(),
            endpoint_security_wait_secs: 20,
            poll_interval_ms: 500,
            kqueue: true,
            fsevents: true,
        }
    }
}

impl MacSettings {
    /// Reads and validates the `[platform]` table.
    pub fn from_table(t: &toml::Table) -> Result<Self> {
        let s: MacSettings = toml::Value::Table(t.clone())
            .try_into()
            .map_err(|e: toml::de::Error| MacError::Config(format!("[platform]: {e}")))?;
        if !matches!(s.endpoint_security.as_str(), "auto" | "off") {
            return Err(MacError::Config(
                "[platform] endpoint_security must be \"auto\" or \"off\"".into(),
            ));
        }
        if s.endpoint_security_wait_secs > 300 {
            return Err(MacError::Config(
                "[platform] endpoint_security_wait_secs must be at most 300".into(),
            ));
        }
        if !(100..=60_000).contains(&s.poll_interval_ms) {
            return Err(MacError::Config(
                "[platform] poll_interval_ms must be between 100 and 60000".into(),
            ));
        }
        Ok(s)
    }

    /// Detection settings.
    pub fn startup(&self) -> crate::capture_mode::StartupOptions {
        crate::capture_mode::StartupOptions {
            policy: if self.endpoint_security == "off" {
                crate::capture_mode::Policy::Off
            } else {
                crate::capture_mode::Policy::Auto
            },
            wait: std::time::Duration::from_secs(self.endpoint_security_wait_secs),
            poll: std::time::Duration::from_millis(500),
        }
    }
}

// The macOS paths (/Library/..., /var/run/...) are not absolute on Windows,
// where this crate is only built for the workspace checks.
#[cfg(all(test, unix))]
mod tests {
    use super::*;

    #[test]
    fn macos_defaults() {
        let c = parse("[upload]\nmode = \"none\"\n").unwrap();
        assert_eq!(c.sensor.state_dir, Path::new(STATE_DIR));
        assert_eq!(c.sdk.socket, Path::new(SDK_SOCKET));
        assert!(c.capture.protected_paths.iter().any(|p| p == APP_DIR));
        assert!(c
            .capture
            .exclude_path_prefixes
            .iter()
            .any(|p| p == "/dev/null"));
    }

    #[test]
    fn platform_settings() {
        let c = parse("[upload]\nmode = \"none\"\n").unwrap();
        let m = MacSettings::from_table(&c.platform).unwrap();
        assert_eq!(m, MacSettings::default());
        assert_eq!(m.startup().policy, crate::capture_mode::Policy::Auto);
        let c = parse("[upload]\nmode = \"none\"\n[platform]\nendpoint_security = \"off\"\npoll_interval_ms = 250\nfsevents = false\n").unwrap();
        let m = MacSettings::from_table(&c.platform).unwrap();
        assert_eq!(m.poll_interval_ms, 250);
        assert!(!m.fsevents);
        assert_eq!(m.startup().policy, crate::capture_mode::Policy::Off);
        for bad in [
            "endpoint_security = \"on\"",
            "endpoint_security_wait_secs = 301",
            "poll_interval_ms = 10",
            "poll_interval_ms = 60001",
            "unknown = 1",
        ] {
            let c = parse(&format!("[upload]\nmode = \"none\"\n[platform]\n{bad}\n")).unwrap();
            assert!(MacSettings::from_table(&c.platform).is_err(), "{bad}");
        }
    }

    #[test]
    fn overrides_and_errors() {
        let c = parse("[upload]\nmode = \"none\"\n[sensor]\nstate_dir = \"/tmp/s\"\n[capture]\nprotected_paths = []\n").unwrap();
        assert_eq!(c.sensor.state_dir, Path::new("/tmp/s"));
        assert!(c.capture.protected_paths.is_empty());
        for bad in [
            "sensor = 1",
            "[upload]\nmode = \"platform\"\n",
            "[nope]\n",
            "x",
        ] {
            assert!(parse(bad).is_err(), "{bad}");
        }
    }
}
