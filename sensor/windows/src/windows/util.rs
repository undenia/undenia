// SPDX-License-Identifier: Apache-2.0

//! Small helpers for Win32 calls: wide strings, owned handles and memory
//! returned by `LocalAlloc`.

use std::ffi::c_void;
use std::os::windows::ffi::OsStrExt;
use std::path::Path;

use windows_sys::Win32::Foundation::{
    CloseHandle, GetLastError, LocalFree, HANDLE, INVALID_HANDLE_VALUE,
};

use crate::error::WinError;

/// A NUL-terminated UTF-16 string.
pub fn wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(std::iter::once(0)).collect()
}

/// A NUL-terminated UTF-16 path.
pub fn wide_path(p: &Path) -> Vec<u16> {
    p.as_os_str()
        .encode_wide()
        .chain(std::iter::once(0))
        .collect()
}

/// Converts a NUL-terminated UTF-16 buffer to a string (lossy).
pub fn from_wide(buf: &[u16]) -> String {
    let end = buf.iter().position(|&c| c == 0).unwrap_or(buf.len());
    String::from_utf16_lossy(&buf[..end])
}

/// Error for a failed call that sets the thread's last error.
pub fn last_error(api: &'static str) -> WinError {
    // SAFETY: GetLastError has no preconditions.
    let code = unsafe { GetLastError() };
    WinError::Api { api, code }
}

/// Error from an `HRESULT` or `NTSTATUS`.
pub fn status(api: &'static str, code: i32) -> WinError {
    WinError::Api {
        api,
        code: code as u32,
    }
}

/// A kernel handle closed on drop.
#[derive(Debug)]
pub struct Handle(HANDLE);

// SAFETY: kernel handles are process-wide and may be used from any thread.
unsafe impl Send for Handle {}
// SAFETY: see above; the wrapper gives no interior mutability.
unsafe impl Sync for Handle {}

impl Handle {
    /// Takes ownership of `h`; fails on a null or invalid handle.
    pub fn new(h: HANDLE, api: &'static str) -> Result<Self, WinError> {
        if h.is_null() || h == INVALID_HANDLE_VALUE {
            Err(last_error(api))
        } else {
            Ok(Self(h))
        }
    }

    /// The raw handle (still owned by `self`).
    pub fn raw(&self) -> HANDLE {
        self.0
    }
}

impl Drop for Handle {
    fn drop(&mut self) {
        // SAFETY: the handle is valid and owned (checked in `new`) and is
        // closed exactly once.
        unsafe {
            CloseHandle(self.0);
        }
    }
}

/// Memory allocated by the system with `LocalAlloc`, freed on drop.
#[derive(Debug)]
pub struct LocalMem(pub *mut c_void);

impl Drop for LocalMem {
    fn drop(&mut self) {
        if !self.0.is_null() {
            // SAFETY: the pointer was returned by an API documented to
            // allocate with LocalAlloc and is freed exactly once.
            unsafe {
                LocalFree(self.0);
            }
        }
    }
}
