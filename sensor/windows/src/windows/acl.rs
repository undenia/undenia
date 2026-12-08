// SPDX-License-Identifier: Apache-2.0

//! Access control lists of the sensor's directories and files.

use std::fs;
use std::os::windows::fs::MetadataExt;
use std::path::Path;
use std::ptr::{null, null_mut};

use windows_sys::Win32::Foundation::ERROR_SUCCESS;
use windows_sys::Win32::Security::Authorization::{
    ConvertSecurityDescriptorToStringSecurityDescriptorW,
    ConvertStringSecurityDescriptorToSecurityDescriptorW, GetNamedSecurityInfoW,
    SetNamedSecurityInfoW, SDDL_REVISION_1, SE_FILE_OBJECT,
};
use windows_sys::Win32::Security::{
    GetSecurityDescriptorDacl, ACL, DACL_SECURITY_INFORMATION, PROTECTED_DACL_SECURITY_INFORMATION,
    PSECURITY_DESCRIPTOR, SECURITY_ATTRIBUTES,
};
use windows_sys::Win32::Storage::FileSystem::FILE_ATTRIBUTE_REPARSE_POINT;

use super::util::{last_error, wide, wide_path, LocalMem};
use crate::error::{Result, WinError};
use crate::security;

/// A self-relative security descriptor built from SDDL.
#[derive(Debug)]
pub struct SecurityDescriptor {
    mem: LocalMem,
}

// SAFETY: the descriptor is immutable after creation and only read by the
// system; it may be shared between threads.
unsafe impl Send for SecurityDescriptor {}
// SAFETY: see above.
unsafe impl Sync for SecurityDescriptor {}

impl SecurityDescriptor {
    /// Parses an SDDL string.
    pub fn from_sddl(sddl: &str) -> Result<Self> {
        let w = wide(sddl);
        let mut sd: PSECURITY_DESCRIPTOR = null_mut();
        // SAFETY: `w` is NUL-terminated; `sd` receives a LocalAlloc'd
        // descriptor that `LocalMem` frees.
        let ok = unsafe {
            ConvertStringSecurityDescriptorToSecurityDescriptorW(
                w.as_ptr(),
                SDDL_REVISION_1,
                &mut sd,
                null_mut(),
            )
        };
        if ok == 0 {
            return Err(last_error(
                "ConvertStringSecurityDescriptorToSecurityDescriptorW",
            ));
        }
        Ok(Self { mem: LocalMem(sd) })
    }

    /// The raw descriptor.
    pub fn as_ptr(&self) -> PSECURITY_DESCRIPTOR {
        self.mem.0
    }

    /// Security attributes pointing at this descriptor (not inheritable).
    /// The descriptor must outlive the returned value.
    pub fn attributes(&self) -> SECURITY_ATTRIBUTES {
        SECURITY_ATTRIBUTES {
            nLength: std::mem::size_of::<SECURITY_ATTRIBUTES>() as u32,
            lpSecurityDescriptor: self.as_ptr(),
            bInheritHandle: 0,
        }
    }

    fn dacl(&self) -> Result<*mut ACL> {
        let mut present = 0;
        let mut defaulted = 0;
        let mut dacl: *mut ACL = null_mut();
        // SAFETY: the descriptor is valid; the out pointers are valid locals.
        // The returned DACL points into the descriptor, which outlives its use.
        let ok = unsafe {
            GetSecurityDescriptorDacl(self.as_ptr(), &mut present, &mut dacl, &mut defaulted)
        };
        if ok == 0 || present == 0 || dacl.is_null() {
            return Err(WinError::Config(
                "security descriptor without a DACL".into(),
            ));
        }
        Ok(dacl)
    }
}

/// Replaces the DACL of a file or directory with the protected DACL of
/// `sddl` (no inheritance from the parent).
pub fn apply(path: &Path, sddl: &str) -> Result<()> {
    let sd = SecurityDescriptor::from_sddl(sddl)?;
    let dacl = sd.dacl()?;
    let w = wide_path(path);
    // SAFETY: `w` is NUL-terminated, `dacl` is valid while `sd` lives.
    let rc = unsafe {
        SetNamedSecurityInfoW(
            w.as_ptr(),
            SE_FILE_OBJECT,
            DACL_SECURITY_INFORMATION | PROTECTED_DACL_SECURITY_INFORMATION,
            null_mut(),
            null_mut(),
            dacl,
            null(),
        )
    };
    if rc != ERROR_SUCCESS {
        return Err(WinError::Api {
            api: "SetNamedSecurityInfoW",
            code: rc,
        });
    }
    Ok(())
}

/// The DACL of a file or directory in SDDL form.
pub fn read_dacl(path: &Path) -> Result<String> {
    let w = wide_path(path);
    let mut sd: PSECURITY_DESCRIPTOR = null_mut();
    // SAFETY: `w` is NUL-terminated; `sd` receives a LocalAlloc'd descriptor.
    let rc = unsafe {
        GetNamedSecurityInfoW(
            w.as_ptr(),
            SE_FILE_OBJECT,
            DACL_SECURITY_INFORMATION,
            null_mut(),
            null_mut(),
            null_mut(),
            null_mut(),
            &mut sd,
        )
    };
    if rc != ERROR_SUCCESS {
        return Err(WinError::Api {
            api: "GetNamedSecurityInfoW",
            code: rc,
        });
    }
    let sd = LocalMem(sd);
    let mut s: *mut u16 = null_mut();
    let mut len = 0u32;
    // SAFETY: `sd.0` is a valid descriptor; `s` receives a LocalAlloc'd
    // string of `len` characters.
    let ok = unsafe {
        ConvertSecurityDescriptorToStringSecurityDescriptorW(
            sd.0,
            SDDL_REVISION_1,
            DACL_SECURITY_INFORMATION,
            &mut s,
            &mut len,
        )
    };
    if ok == 0 || s.is_null() {
        return Err(last_error(
            "ConvertSecurityDescriptorToStringSecurityDescriptorW",
        ));
    }
    let mem = LocalMem(s.cast());
    // SAFETY: the system returned `len` UTF-16 units at `s` (including the
    // terminator in some versions; `from_wide` stops at the first NUL).
    let slice = unsafe { std::slice::from_raw_parts(mem.0.cast::<u16>(), len as usize) };
    Ok(super::util::from_wide(slice))
}

/// Refuses directories and files that are reparse points (symbolic links,
/// junctions, mount points): they could redirect the sensor's writes.
pub fn refuse_reparse_point(path: &Path) -> Result<()> {
    let m = fs::symlink_metadata(path)
        .map_err(|e| WinError::io(format!("reading {}", path.display()), e))?;
    if m.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0 {
        return Err(WinError::Core(
            undenia_sensor_core::SensorError::InsecureFile {
                path: path.to_owned(),
                reason: "reparse point (link or junction)".into(),
            },
        ));
    }
    Ok(())
}

/// Creates a directory if needed and sets its protected DACL.
pub fn ensure_dir(path: &Path, sddl: &str) -> Result<()> {
    fs::create_dir_all(path)
        .map_err(|e| WinError::io(format!("creating {}", path.display()), e))?;
    refuse_reparse_point(path)?;
    apply(path, sddl)
}

/// Checks that only `allowed` trustees are granted access to `path`.
pub fn check_only(path: &Path, allowed: &[&str]) -> Result<()> {
    refuse_reparse_point(path)?;
    let sddl = read_dacl(path)?;
    if !security::dacl_grants_only(&sddl, allowed) {
        return Err(WinError::Core(
            undenia_sensor_core::SensorError::InsecureFile {
                path: path.to_owned(),
                reason: format!("access granted beyond {allowed:?}: {sddl}"),
            },
        ));
    }
    Ok(())
}

/// Creates a new file exclusively, sets the SYSTEM-only DACL, then writes
/// and flushes `content`. The parent directory already has the same
/// inheritable DACL, so the file is never readable by others.
pub fn create_private_file(path: &Path, content: &[u8]) -> Result<()> {
    use std::io::Write;
    let mut f = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(path)
        .map_err(|e| WinError::io(format!("creating {}", path.display()), e))?;
    apply(path, security::SDDL_PRIVATE)?;
    f.write_all(content)
        .and_then(|_| f.sync_all())
        .map_err(|e| WinError::io(format!("writing {}", path.display()), e))
}
