// SPDX-License-Identifier: Apache-2.0

//! Windows Application event log (source `Undenia Sensor`, registered by the
//! installer). Used for the service life cycle and tampering attempts, so
//! that they are visible to Windows event collection even if the sensor's
//! own chain cannot be uploaded. Messages never contain secrets.

use std::ptr::null;

use windows_sys::Win32::Foundation::HANDLE;
use windows_sys::Win32::System::EventLog::{
    DeregisterEventSource, RegisterEventSourceW, ReportEventW, EVENTLOG_ERROR_TYPE,
    EVENTLOG_INFORMATION_TYPE, EVENTLOG_WARNING_TYPE,
};

use super::util::{last_error, wide};
use crate::error::Result;

/// Service started.
pub const ID_STARTED: u32 = 1000;
/// Service stopping (with the reason).
pub const ID_STOPPING: u32 = 1001;
/// Service stopped.
pub const ID_STOPPED: u32 = 1002;
/// Fatal error.
pub const ID_ERROR: u32 = 1100;
/// Tampering attempt reported by the driver.
pub const ID_TAMPER: u32 = 1200;
/// Protection degraded (driver gone while running, TPM missing…).
pub const ID_DEGRADED: u32 = 1300;
/// Capture mode at start or after a change (`etw`, `etw+minifilter`).
pub const ID_CAPTURE_MODE: u32 = 1010;

/// An event source handle.
#[derive(Debug)]
pub struct EventLog(HANDLE);

// SAFETY: event log handles may be used from any thread.
unsafe impl Send for EventLog {}
// SAFETY: ReportEventW is thread-safe.
unsafe impl Sync for EventLog {}

impl EventLog {
    /// Opens the `Undenia Sensor` source.
    pub fn open() -> Result<Self> {
        let name = wide(crate::EVENT_SOURCE);
        // SAFETY: local machine (null server), NUL-terminated source name.
        let h = unsafe { RegisterEventSourceW(null(), name.as_ptr()) };
        if h.is_null() {
            return Err(last_error("RegisterEventSourceW"));
        }
        Ok(Self(h))
    }

    fn report(&self, kind: u16, id: u32, msg: &str) {
        let m: String = msg.chars().take(8000).collect();
        let w = wide(&m);
        let strings = [w.as_ptr()];
        // SAFETY: valid source handle; one NUL-terminated string.
        unsafe {
            ReportEventW(
                self.0,
                kind,
                0,
                id,
                std::ptr::null_mut(),
                1,
                0,
                strings.as_ptr(),
                null(),
            );
        }
    }

    /// Information event.
    pub fn info(&self, id: u32, msg: &str) {
        self.report(EVENTLOG_INFORMATION_TYPE, id, msg);
    }

    /// Warning event.
    pub fn warning(&self, id: u32, msg: &str) {
        self.report(EVENTLOG_WARNING_TYPE, id, msg);
    }

    /// Error event.
    pub fn error(&self, id: u32, msg: &str) {
        self.report(EVENTLOG_ERROR_TYPE, id, msg);
    }
}

impl Drop for EventLog {
    fn drop(&mut self) {
        // SAFETY: the handle is valid and released once.
        unsafe {
            DeregisterEventSource(self.0);
        }
    }
}
