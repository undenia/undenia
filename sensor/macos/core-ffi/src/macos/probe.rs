// SPDX-License-Identifier: Apache-2.0

//! The Endpoint Security probe of the running system: `systemextensionsctl
//! list` (no entitlement needed) and the capture lock of the state folder.

use std::io::Read;
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

use crate::capture_lock::CaptureLock;
use crate::capture_mode::{
    parse_systemextensionsctl, EndpointSecurityProbe, ExtensionState, EXTENSION_BUNDLE_ID,
};

/// `systemextensionsctl`.
pub const SYSTEMEXTENSIONSCTL: &str = "/usr/bin/systemextensionsctl";
/// Longest wait for `systemextensionsctl list`.
const TIMEOUT: Duration = Duration::from_secs(10);
/// Largest output read.
const MAX_OUTPUT: u64 = 256 * 1024;

/// Probe of this Mac.
#[derive(Debug, Clone)]
pub struct SystemProbe {
    /// Capture lock of the state folder.
    pub lock: PathBuf,
    /// Program listing system extensions (tests replace it).
    pub program: PathBuf,
}

impl SystemProbe {
    /// The probe for a state folder.
    pub fn new(lock: PathBuf) -> Self {
        Self {
            lock,
            program: PathBuf::from(SYSTEMEXTENSIONSCTL),
        }
    }
}

fn run_bounded(program: &std::path::Path) -> Result<String, String> {
    let mut child = Command::new(program)
        .arg("list")
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .env_clear()
        .env("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
        .spawn()
        .map_err(|e| format!("{}: {e}", program.display()))?;
    let stdout = child.stdout.take();
    let reader = std::thread::spawn(move || {
        let mut out = Vec::new();
        if let Some(s) = stdout {
            let _ = s.take(MAX_OUTPUT).read_to_end(&mut out);
        }
        out
    });
    let deadline = Instant::now() + TIMEOUT;
    let status = loop {
        match child.try_wait() {
            Ok(Some(s)) => break s,
            Ok(None) if Instant::now() < deadline => std::thread::sleep(Duration::from_millis(50)),
            Ok(None) => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(format!("{} timed out", program.display()));
            }
            Err(e) => return Err(e.to_string()),
        }
    };
    let out = reader.join().map_err(|_| "reader failed".to_owned())?;
    if !status.success() {
        return Err(format!("{} exited with {status}", program.display()));
    }
    Ok(String::from_utf8_lossy(&out).into_owned())
}

impl EndpointSecurityProbe for SystemProbe {
    fn extension_state(&mut self) -> Result<ExtensionState, String> {
        run_bounded(&self.program).map(|o| parse_systemextensionsctl(&o, EXTENSION_BUNDLE_ID))
    }

    fn capture_held_elsewhere(&mut self) -> bool {
        CaptureLock::held_elsewhere(&self.lock)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn this_mac_has_no_undenia_extension() {
        // GitHub's macOS runners have no Undenia extension: user space.
        let d = tempfile::tempdir().unwrap();
        let mut p = SystemProbe::new(crate::capture_lock::lock_path(d.path()));
        match p.extension_state() {
            Ok(s) => assert_eq!(s, ExtensionState::NotInstalled),
            // systemextensionsctl may refuse to run in some sandboxes: the
            // daemon then falls back to user space as well.
            Err(e) => assert!(!e.is_empty()),
        }
        assert!(!p.capture_held_elsewhere());
        p.program = PathBuf::from("/nonexistent/systemextensionsctl");
        assert!(p.extension_state().is_err());
        p.program = PathBuf::from("/usr/bin/false");
        assert!(p.extension_state().is_err());
    }
}
