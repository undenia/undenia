// SPDX-License-Identifier: Apache-2.0

//! Reading and creating files that hold secrets.
//!
//! A secret file must be a regular file (not a symbolic link), owned by the
//! user running the sensor or by root, and not accessible to group or others.
//! Files that break these rules are refused rather than silently fixed: a
//! wrong owner or mode may mean that someone else had access to the secret.

use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::path::Path;

use zeroize::Zeroizing;

use crate::error::{Result, SensorError};

/// Maximum size of a secret file.
pub const MAX_SECRET_FILE: u64 = 64 * 1024;

/// Effective user id of this process.
#[cfg(unix)]
pub fn effective_uid() -> u32 {
    rustix::process::geteuid().as_raw()
}

/// Effective user id of this process (not applicable on this platform).
#[cfg(not(unix))]
pub fn effective_uid() -> u32 {
    0
}

/// Checks ownership and permissions of a secret file.
#[cfg(unix)]
pub fn check_secret_file(path: &Path) -> Result<()> {
    use std::os::unix::fs::MetadataExt;
    let meta = fs::symlink_metadata(path)
        .map_err(|e| SensorError::io(format!("reading {}", path.display()), e))?;
    let insecure = |reason: &str| {
        Err(SensorError::InsecureFile {
            path: path.to_owned(),
            reason: reason.into(),
        })
    };
    if !meta.file_type().is_file() {
        return insecure("not a regular file");
    }
    if meta.mode() & 0o077 != 0 {
        return insecure("accessible to group or others (expected mode 0600 or 0400)");
    }
    let euid = effective_uid();
    if meta.uid() != euid && meta.uid() != 0 {
        return insecure("owned by another user (expected root or the sensor user)");
    }
    if meta.len() > MAX_SECRET_FILE {
        return insecure("too large");
    }
    Ok(())
}

/// Checks ownership and permissions of a secret file (no-op off Unix: the
/// platform layer protects the file with an ACL).
#[cfg(not(unix))]
pub fn check_secret_file(path: &Path) -> Result<()> {
    let meta = fs::symlink_metadata(path)
        .map_err(|e| SensorError::io(format!("reading {}", path.display()), e))?;
    if !meta.file_type().is_file() || meta.len() > MAX_SECRET_FILE {
        return Err(SensorError::InsecureFile {
            path: path.to_owned(),
            reason: "not a regular file or too large".into(),
        });
    }
    Ok(())
}

/// Reads a secret file after checking it.
pub fn read_secret(path: &Path) -> Result<Zeroizing<Vec<u8>>> {
    check_secret_file(path)?;
    let mut f =
        File::open(path).map_err(|e| SensorError::io(format!("opening {}", path.display()), e))?;
    let mut buf = Zeroizing::new(Vec::new());
    Read::by_ref(&mut f)
        .take(MAX_SECRET_FILE + 1)
        .read_to_end(&mut buf)
        .map_err(|e| SensorError::io(format!("reading {}", path.display()), e))?;
    Ok(buf)
}

/// Creates a new secret file with mode 0600. Fails if the file exists.
/// The content is written and flushed to disk before the function returns.
pub fn create_secret(path: &Path, content: &[u8]) -> Result<()> {
    let mut opts = OpenOptions::new();
    opts.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        // `create_new` (O_CREAT | O_EXCL) also refuses a symbolic link
        // planted at the target path.
        opts.mode(0o600);
    }
    let mut f = opts
        .open(path)
        .map_err(|e| SensorError::io(format!("creating {}", path.display()), e))?;
    f.write_all(content)
        .and_then(|_| f.sync_all())
        .map_err(|e| SensorError::io(format!("writing {}", path.display()), e))?;
    if let Some(dir) = path.parent() {
        sync_dir(dir)?;
    }
    Ok(())
}

/// Creates a directory (and parents) with mode 0700 if it does not exist,
/// and checks that an existing one is not accessible to others.
pub fn ensure_private_dir(path: &Path) -> Result<()> {
    if !path.exists() {
        let mut b = fs::DirBuilder::new();
        b.recursive(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::DirBuilderExt;
            b.mode(0o700);
        }
        b.create(path)
            .map_err(|e| SensorError::io(format!("creating {}", path.display()), e))?;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        let meta = fs::symlink_metadata(path)
            .map_err(|e| SensorError::io(format!("reading {}", path.display()), e))?;
        if !meta.file_type().is_dir() {
            return Err(SensorError::InsecureFile {
                path: path.to_owned(),
                reason: "not a directory".into(),
            });
        }
        if meta.mode() & 0o007 != 0 {
            return Err(SensorError::InsecureFile {
                path: path.to_owned(),
                reason: "directory accessible to others".into(),
            });
        }
    }
    Ok(())
}

/// Flushes a directory entry to disk (after a create or rename).
pub fn sync_dir(dir: &Path) -> Result<()> {
    #[cfg(unix)]
    {
        let d = File::open(dir)
            .map_err(|e| SensorError::io(format!("opening {}", dir.display()), e))?;
        d.sync_all()
            .map_err(|e| SensorError::io(format!("syncing {}", dir.display()), e))?;
    }
    #[cfg(not(unix))]
    let _ = dir;
    Ok(())
}

/// Atomically replaces a small file: write to a temporary file, flush, rename.
pub fn write_atomic(path: &Path, content: &[u8], mode: u32) -> Result<()> {
    let tmp = path.with_extension("tmp");
    let _ = fs::remove_file(&tmp);
    let mut opts = OpenOptions::new();
    opts.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        opts.mode(mode);
    }
    #[cfg(not(unix))]
    let _ = mode;
    let mut f = opts
        .open(&tmp)
        .map_err(|e| SensorError::io(format!("creating {}", tmp.display()), e))?;
    f.write_all(content)
        .and_then(|_| f.sync_all())
        .map_err(|e| SensorError::io(format!("writing {}", tmp.display()), e))?;
    fs::rename(&tmp, path)
        .map_err(|e| SensorError::io(format!("renaming to {}", path.display()), e))?;
    if let Some(dir) = path.parent() {
        sync_dir(dir)?;
    }
    Ok(())
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;
    use std::os::unix::fs::PermissionsExt;

    #[test]
    fn create_and_read() {
        let d = tempfile::tempdir().unwrap();
        let p = d.path().join("k");
        create_secret(&p, b"secret").unwrap();
        assert_eq!(
            fs::metadata(&p).unwrap().permissions().mode() & 0o777,
            0o600
        );
        assert_eq!(&*read_secret(&p).unwrap(), b"secret");
        assert!(create_secret(&p, b"again").is_err());
    }

    #[test]
    fn refuses_open_permissions_and_symlinks() {
        let d = tempfile::tempdir().unwrap();
        let p = d.path().join("k");
        fs::write(&p, b"x").unwrap();
        fs::set_permissions(&p, fs::Permissions::from_mode(0o644)).unwrap();
        assert!(matches!(
            read_secret(&p),
            Err(SensorError::InsecureFile { .. })
        ));
        fs::set_permissions(&p, fs::Permissions::from_mode(0o600)).unwrap();
        assert!(read_secret(&p).is_ok());
        let l = d.path().join("link");
        std::os::unix::fs::symlink(&p, &l).unwrap();
        assert!(matches!(
            read_secret(&l),
            Err(SensorError::InsecureFile { .. })
        ));
        assert!(create_secret(&l, b"y").is_err());
    }

    #[test]
    fn private_dir() {
        let d = tempfile::tempdir().unwrap();
        let p = d.path().join("a/b");
        ensure_private_dir(&p).unwrap();
        fs::set_permissions(&p, fs::Permissions::from_mode(0o755)).unwrap();
        assert!(ensure_private_dir(&p).is_err());
    }

    #[test]
    fn atomic_write() {
        let d = tempfile::tempdir().unwrap();
        let p = d.path().join("state");
        write_atomic(&p, b"1", 0o600).unwrap();
        write_atomic(&p, b"2", 0o600).unwrap();
        assert_eq!(fs::read(&p).unwrap(), b"2");
    }
}
