// SPDX-License-Identifier: Apache-2.0

//! `[platform]` section of the sensor configuration on Linux.
//!
//! ```toml
//! [platform]
//! user = "undenia"                                    # "" keeps the current user
//! bpf_object = "/usr/lib/undenia/undenia-sensor.bpf.o" # when not embedded
//! ring_buffer_bytes = 8388608
//! ```

use std::path::PathBuf;

use serde::Deserialize;

/// Linux settings.
#[derive(Clone, Debug, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields, default)]
pub struct LinuxSettings {
    /// Unprivileged user to switch to after loading (when started as root).
    pub user: String,
    /// eBPF object to load when the binary does not embed one.
    pub bpf_object: PathBuf,
    /// Size of the kernel ring buffer (power of two, 1 to 256 MiB).
    pub ring_buffer_bytes: u32,
}

impl Default for LinuxSettings {
    fn default() -> Self {
        Self {
            user: "undenia".into(),
            bpf_object: PathBuf::from("/usr/lib/undenia/undenia-sensor.bpf.o"),
            ring_buffer_bytes: 8 * 1024 * 1024,
        }
    }
}

impl LinuxSettings {
    /// Reads and validates the `[platform]` table.
    pub fn from_table(t: &toml::Table) -> Result<Self, String> {
        let s: LinuxSettings = t
            .clone()
            .try_into()
            .map_err(|e: toml::de::Error| format!("[platform]: {e}"))?;
        let r = s.ring_buffer_bytes;
        if !(1 << 20..=256 << 20).contains(&r) || !r.is_power_of_two() {
            return Err(
                "[platform] ring_buffer_bytes must be a power of two between 1 MiB and 256 MiB"
                    .into(),
            );
        }
        if !s.bpf_object.is_absolute() {
            return Err("[platform] bpf_object must be absolute".into());
        }
        if s.user.len() > 32 || s.user.contains(':') || s.user.contains('/') {
            return Err("[platform] user is not a valid user name".into());
        }
        Ok(s)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    // The defaults are Linux paths, which are not absolute on Windows.
    #[cfg(unix)]
    #[test]
    fn defaults_and_validation() {
        assert_eq!(
            LinuxSettings::from_table(&toml::Table::new()).unwrap(),
            LinuxSettings::default()
        );
        let t: toml::Table = toml::from_str("ring_buffer_bytes = 3000000").unwrap();
        assert!(LinuxSettings::from_table(&t).is_err());
        let t: toml::Table = toml::from_str("bogus = 1").unwrap();
        assert!(LinuxSettings::from_table(&t).is_err());
        let t: toml::Table = toml::from_str("user = \"\"\nring_buffer_bytes = 1048576").unwrap();
        assert_eq!(LinuxSettings::from_table(&t).unwrap().user, "");
    }
}
