// SPDX-License-Identifier: Apache-2.0

//! C interface used by the Swift extension (`include/undenia_sensor.h`).
//!
//! Rules for callers (checked where possible, documented otherwise):
//!
//! - every pointer is either null (rejected) or valid for the stated length;
//! - strings are NUL-terminated UTF-8;
//! - a `UndeniaSensor*` comes from `undenia_sensor_start`, is used from any
//!   thread (the type is thread-safe), and is released exactly once by
//!   `undenia_sensor_stop`;
//! - the two 32-byte secrets are copied: the caller wipes its buffers.
//!
//! Panics never cross the boundary: they are caught and reported as
//! `UNDENIA_ERR_PANIC` (release builds abort on panic instead).

#![allow(unsafe_code)]

use std::ffi::{c_char, CStr};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::path::Path;

use crate::bridge::{self, Sensor};

/// Success.
pub const UNDENIA_OK: i32 = 0;
/// Invalid argument (null pointer, bad UTF-8, malformed observation).
pub const UNDENIA_ERR_ARGUMENT: i32 = 1;
/// Invalid configuration.
pub const UNDENIA_ERR_CONFIG: i32 = 2;
/// The core failed or has stopped.
pub const UNDENIA_ERR_RUNTIME: i32 = 3;
/// A panic was caught.
pub const UNDENIA_ERR_PANIC: i32 = 4;
/// The observation was dropped by the pre-filter (not an error).
pub const UNDENIA_FILTERED: i32 = 5;

fn write_str(out: *mut c_char, len: usize, s: &str) {
    if out.is_null() || len == 0 {
        return;
    }
    let n = s.len().min(len - 1);
    // SAFETY: the caller guarantees `out` is valid for `len` bytes; we write
    // `n + 1 <= len` bytes.
    unsafe {
        std::ptr::copy_nonoverlapping(s.as_ptr(), out.cast::<u8>(), n);
        *out.add(n) = 0;
    }
}

fn read_str<'a>(p: *const c_char) -> Option<&'a str> {
    if p.is_null() {
        return None;
    }
    // SAFETY: the caller guarantees a valid NUL-terminated string.
    unsafe { CStr::from_ptr(p) }.to_str().ok()
}

fn read_32(p: *const u8) -> Option<zeroize::Zeroizing<[u8; 32]>> {
    if p.is_null() {
        return None;
    }
    let mut a = zeroize::Zeroizing::new([0u8; 32]);
    // SAFETY: the caller guarantees 32 readable bytes at `p`.
    unsafe { std::ptr::copy_nonoverlapping(p, a.as_mut_ptr(), 32) };
    Some(a)
}

fn code(e: &crate::error::MacError) -> i32 {
    match e {
        crate::error::MacError::Config(_) => UNDENIA_ERR_CONFIG,
        crate::error::MacError::Argument(_) => UNDENIA_ERR_ARGUMENT,
        crate::error::MacError::Core(undenia_sensor_core::SensorError::Config(_)) => {
            UNDENIA_ERR_CONFIG
        }
        _ => UNDENIA_ERR_RUNTIME,
    }
}

/// Starts the sensor core.
///
/// # Safety
///
/// `config_path` and `os` are NUL-terminated strings; `seed` and
/// `journal_key` point to 32 bytes each; `out` is writable; `err` is null or
/// valid for `err_len` bytes.
#[no_mangle]
pub unsafe extern "C" fn undenia_sensor_start(
    config_path: *const c_char,
    seed: *const u8,
    journal_key: *const u8,
    os: *const c_char,
    out: *mut *mut Sensor,
    err: *mut c_char,
    err_len: usize,
) -> i32 {
    if out.is_null() {
        return UNDENIA_ERR_ARGUMENT;
    }
    // SAFETY: `out` is non-null and writable (caller contract).
    unsafe { *out = std::ptr::null_mut() };
    let r = catch_unwind(AssertUnwindSafe(|| {
        let (Some(path), Some(seed), Some(jk), Some(os)) = (
            read_str(config_path),
            read_32(seed),
            read_32(journal_key),
            read_str(os),
        ) else {
            write_str(err, err_len, "invalid argument");
            return UNDENIA_ERR_ARGUMENT;
        };
        let started = crate::config::load(Path::new(path))
            .and_then(|cfg| Sensor::start(cfg, &seed, &jk, os.to_owned()));
        match started {
            Ok(s) => {
                // SAFETY: as above; ownership passes to the caller.
                unsafe { *out = Box::into_raw(Box::new(s)) };
                UNDENIA_OK
            }
            Err(e) => {
                write_str(err, err_len, &e.to_string());
                code(&e)
            }
        }
    }));
    r.unwrap_or(UNDENIA_ERR_PANIC)
}

/// Submits one observation (JSON, see `observation.rs`).
///
/// # Safety
///
/// `sensor` comes from `undenia_sensor_start` and was not stopped; `data`
/// is valid for `len` bytes.
#[no_mangle]
pub unsafe extern "C" fn undenia_sensor_submit(
    sensor: *const Sensor,
    data: *const u8,
    len: usize,
) -> i32 {
    if sensor.is_null() || data.is_null() {
        return UNDENIA_ERR_ARGUMENT;
    }
    // SAFETY: caller contract: live sensor, `len` readable bytes.
    let (s, bytes) = unsafe { (&*sensor, std::slice::from_raw_parts(data, len)) };
    catch_unwind(AssertUnwindSafe(|| match s.submit(bytes) {
        Ok(true) => UNDENIA_OK,
        Ok(false) => UNDENIA_FILTERED,
        Err(e) => code(&e),
    }))
    .unwrap_or(UNDENIA_ERR_PANIC)
}

/// Reports `n` observations lost by the extension.
///
/// # Safety
///
/// `sensor` comes from `undenia_sensor_start` and was not stopped.
#[no_mangle]
pub unsafe extern "C" fn undenia_sensor_lost(sensor: *const Sensor, n: u64) {
    if !sensor.is_null() {
        // SAFETY: caller contract.
        unsafe { &*sensor }.lost(n);
    }
}

/// Whether the core pipeline is running (1) or has stopped (0).
///
/// # Safety
///
/// `sensor` comes from `undenia_sensor_start` and was not stopped.
#[no_mangle]
pub unsafe extern "C" fn undenia_sensor_healthy(sensor: *const Sensor) -> i32 {
    if sensor.is_null() {
        return 0;
    }
    // SAFETY: caller contract.
    i32::from(unsafe { &*sensor }.healthy())
}

/// Writes the sensor id (NUL-terminated) into `out`.
///
/// # Safety
///
/// `sensor` is live; `out` is valid for `len` bytes.
#[no_mangle]
pub unsafe extern "C" fn undenia_sensor_id(
    sensor: *const Sensor,
    out: *mut c_char,
    len: usize,
) -> i32 {
    if sensor.is_null() || out.is_null() || len < 37 {
        return UNDENIA_ERR_ARGUMENT;
    }
    // SAFETY: caller contract.
    write_str(out, len, &unsafe { &*sensor }.sensor_id);
    UNDENIA_OK
}

/// Writes the base64url public key of `seed` into `out` (at least 44 bytes).
///
/// # Safety
///
/// `seed` points to 32 bytes; `out` is valid for `len` bytes.
#[no_mangle]
pub unsafe extern "C" fn undenia_sensor_public_key(
    seed: *const u8,
    out: *mut c_char,
    len: usize,
) -> i32 {
    let Some(seed) = read_32(seed) else {
        return UNDENIA_ERR_ARGUMENT;
    };
    let k = bridge::public_key(&seed);
    if out.is_null() || len <= k.len() {
        return UNDENIA_ERR_ARGUMENT;
    }
    write_str(out, len, &k);
    UNDENIA_OK
}

/// Stops the core (records `sensor.stopped` with `reason`, signs the final
/// checkpoint) and releases `sensor`.
///
/// # Safety
///
/// `sensor` comes from `undenia_sensor_start` and is not used afterwards;
/// `reason` is null or a NUL-terminated string.
#[no_mangle]
pub unsafe extern "C" fn undenia_sensor_stop(sensor: *mut Sensor, reason: *const c_char) -> i32 {
    if sensor.is_null() {
        return UNDENIA_ERR_ARGUMENT;
    }
    // SAFETY: ownership returns from the caller (contract: released once).
    let s = unsafe { Box::from_raw(sensor) };
    let reason = read_str(reason).unwrap_or("stop").to_owned();
    catch_unwind(AssertUnwindSafe(move || match s.stop(&reason) {
        Ok(()) => UNDENIA_OK,
        Err(e) => code(&e),
    }))
    .unwrap_or(UNDENIA_ERR_PANIC)
}

// Tests call the C interface with local, live buffers only.
#[cfg(test)]
#[allow(clippy::undocumented_unsafe_blocks)]
mod tests {
    use super::*;
    use std::ffi::CString;

    #[test]
    fn c_interface() {
        let d = tempfile::tempdir().unwrap();
        let cfg = d.path().join("config.toml");
        std::fs::write(
            &cfg,
            format!(
                "[sensor]\nstate_dir = {:?}\n[upload]\nmode = \"none\"\n[sdk]\nenabled = false\n",
                d.path().join("state")
            ),
        )
        .unwrap();
        let path = CString::new(cfg.to_str().unwrap()).unwrap();
        let os = CString::new("macos test").unwrap();
        let seed = [3u8; 32];
        let jk = [4u8; 32];
        let mut s: *mut Sensor = std::ptr::null_mut();
        let mut err = [0 as c_char; 256];
        let rc = unsafe {
            undenia_sensor_start(
                path.as_ptr(),
                seed.as_ptr(),
                jk.as_ptr(),
                os.as_ptr(),
                &mut s,
                err.as_mut_ptr(),
                err.len(),
            )
        };
        assert_eq!(rc, UNDENIA_OK, "{:?}", unsafe {
            CStr::from_ptr(err.as_ptr())
        });
        assert!(!s.is_null());
        assert_eq!(unsafe { undenia_sensor_healthy(s) }, 1);
        let mut id = [0 as c_char; 64];
        assert_eq!(
            unsafe { undenia_sensor_id(s, id.as_mut_ptr(), id.len()) },
            UNDENIA_OK
        );
        assert_eq!(unsafe { CStr::from_ptr(id.as_ptr()) }.to_bytes().len(), 36);
        let exec = br#"{"type":"exec","time_ns":1,"pid":4242,"uid":501,"path":"/bin/claude","argv":["claude"]}"#;
        assert_eq!(
            unsafe { undenia_sensor_submit(s, exec.as_ptr(), exec.len()) },
            UNDENIA_OK
        );
        let other = br#"{"type":"file","time_ns":1,"pid":5,"action":"open","path":"/x"}"#;
        assert_eq!(
            unsafe { undenia_sensor_submit(s, other.as_ptr(), other.len()) },
            UNDENIA_FILTERED
        );
        assert_eq!(
            unsafe { undenia_sensor_submit(s, b"{".as_ptr(), 1) },
            UNDENIA_ERR_ARGUMENT
        );
        assert_eq!(
            unsafe { undenia_sensor_submit(std::ptr::null(), exec.as_ptr(), 1) },
            UNDENIA_ERR_ARGUMENT
        );
        unsafe { undenia_sensor_lost(s, 0) };
        let reason = CString::new("test").unwrap();
        assert_eq!(
            unsafe { undenia_sensor_stop(s, reason.as_ptr()) },
            UNDENIA_OK
        );
    }

    #[test]
    fn errors_are_reported() {
        let mut s: *mut Sensor = std::ptr::null_mut();
        let mut err = [0 as c_char; 64];
        let missing = CString::new("/nonexistent/undenia.toml").unwrap();
        let os = CString::new("x").unwrap();
        let k = [0u8; 32];
        let rc = unsafe {
            undenia_sensor_start(
                missing.as_ptr(),
                k.as_ptr(),
                k.as_ptr(),
                os.as_ptr(),
                &mut s,
                err.as_mut_ptr(),
                err.len(),
            )
        };
        assert_eq!(rc, UNDENIA_ERR_CONFIG);
        assert!(s.is_null());
        assert!(!unsafe { CStr::from_ptr(err.as_ptr()) }
            .to_bytes()
            .is_empty());
        let rc = unsafe {
            undenia_sensor_start(
                std::ptr::null(),
                k.as_ptr(),
                k.as_ptr(),
                os.as_ptr(),
                &mut s,
                std::ptr::null_mut(),
                0,
            )
        };
        assert_eq!(rc, UNDENIA_ERR_ARGUMENT);
        assert_eq!(
            unsafe {
                undenia_sensor_start(
                    missing.as_ptr(),
                    k.as_ptr(),
                    k.as_ptr(),
                    os.as_ptr(),
                    std::ptr::null_mut(),
                    std::ptr::null_mut(),
                    0,
                )
            },
            UNDENIA_ERR_ARGUMENT
        );
        let mut pk = [0 as c_char; 64];
        assert_eq!(
            unsafe { undenia_sensor_public_key(k.as_ptr(), pk.as_mut_ptr(), pk.len()) },
            UNDENIA_OK
        );
        assert_eq!(unsafe { CStr::from_ptr(pk.as_ptr()) }.to_bytes().len(), 43);
        assert_eq!(
            unsafe { undenia_sensor_public_key(k.as_ptr(), pk.as_mut_ptr(), 10) },
            UNDENIA_ERR_ARGUMENT
        );
        assert_eq!(
            unsafe { undenia_sensor_stop(std::ptr::null_mut(), std::ptr::null()) },
            UNDENIA_ERR_ARGUMENT
        );
    }
}
