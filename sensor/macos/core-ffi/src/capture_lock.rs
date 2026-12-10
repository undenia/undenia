// SPDX-License-Identifier: Apache-2.0

//! The capture lock: one capturing process per state folder.
//!
//! The user-space daemon and the Endpoint Security extension share the
//! sensor id, keys and buffer of `/Library/Application Support/Undenia/state`.
//! Two processes appending to one chain would fork it, so each takes an
//! exclusive `flock(2)` on `<state_dir>/capture.lock` before starting the
//! core, and keeps it for its whole life. The kernel releases it when the
//! process ends, even after a crash, so a stale lock cannot block a restart.
//! The daemon also uses it to learn whether the extension's core runs.

use std::fs::File;
use std::io;
use std::path::{Path, PathBuf};

use rustix::fs::{flock, FlockOperation, Mode, OFlags};

/// Name of the lock file in the state folder.
pub const LOCK_FILE: &str = "capture.lock";

/// Path of the lock file for a state folder.
pub fn lock_path(state_dir: &Path) -> PathBuf {
    state_dir.join(LOCK_FILE)
}

/// A held capture lock. Dropping it releases the lock.
#[derive(Debug)]
pub struct CaptureLock {
    _file: File,
}

fn open(path: &Path) -> io::Result<File> {
    // No symbolic link, never inherited by child processes, private mode.
    let fd = rustix::fs::open(
        path,
        OFlags::RDWR | OFlags::CREATE | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::from_raw_mode(0o600),
    )?;
    Ok(File::from(fd))
}

impl CaptureLock {
    /// Takes the lock without waiting. `Ok(None)`: another process holds it.
    pub fn try_acquire(path: &Path) -> io::Result<Option<Self>> {
        let file = open(path)?;
        match flock(&file, FlockOperation::NonBlockingLockExclusive) {
            Ok(()) => Ok(Some(Self { _file: file })),
            Err(rustix::io::Errno::WOULDBLOCK) => Ok(None),
            Err(e) => Err(e.into()),
        }
    }

    /// Whether another process holds the lock (checked by taking and
    /// releasing it). An unreadable lock file counts as not held.
    pub fn held_elsewhere(path: &Path) -> bool {
        if !path.exists() {
            return false;
        }
        matches!(Self::try_acquire(path), Ok(None))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exclusive_and_released_on_drop() {
        let d = tempfile::tempdir().unwrap();
        let p = lock_path(d.path());
        assert!(!CaptureLock::held_elsewhere(&p));
        let held = CaptureLock::try_acquire(&p).unwrap().unwrap();
        // flock locks belong to the open file description: a second open in
        // the same process conflicts, as another process would.
        assert!(CaptureLock::try_acquire(&p).unwrap().is_none());
        assert!(CaptureLock::held_elsewhere(&p));
        drop(held);
        assert!(!CaptureLock::held_elsewhere(&p));
        assert!(CaptureLock::try_acquire(&p).unwrap().is_some());
    }

    #[test]
    fn refuses_symbolic_links() {
        let d = tempfile::tempdir().unwrap();
        let target = d.path().join("target");
        std::fs::write(&target, b"").unwrap();
        let p = lock_path(d.path());
        std::os::unix::fs::symlink(&target, &p).unwrap();
        assert!(CaptureLock::try_acquire(&p).is_err());
        assert!(!CaptureLock::held_elsewhere(&p));
    }
}
