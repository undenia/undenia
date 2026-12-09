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
