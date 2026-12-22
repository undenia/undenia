// SPDX-License-Identifier: Apache-2.0

//! Connection to the `undenia-filter` minifilter.
//!
//! The driver accepts a single connection, from a process running as
//! SYSTEM whose image is the installed `undenia-sensor.exe` (checked in the
//! driver). Once connected, this process is exempt from the file
//! protection, and its process handle cannot be opened with terminate,
//! suspend or memory-write rights by other processes.
//!
//! Protected paths are sent at connection and persisted in the driver's
//! `Parameters\ProtectedPaths` registry value so that protection is active
//! from boot, before the service starts.

use std::os::windows::io::AsRawHandle;
use std::ptr::{null, null_mut};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::thread::JoinHandle;
use std::time::Duration;

use tokio::sync::mpsc::UnboundedSender;
use undenia_sensor_core::model::Observed;
use undenia_sensor_core::pipeline::CaptureSender;
use windows_sys::Win32::Foundation::ERROR_SUCCESS;
use windows_sys::Win32::Storage::InstallableFileSystems::{
    FilterConnectCommunicationPort, FilterGetMessage, FilterSendMessage, FILTER_MESSAGE_HEADER,
};
use windows_sys::Win32::System::Registry::{
    RegCloseKey, RegCreateKeyExW, RegSetValueExW, HKEY, HKEY_LOCAL_MACHINE, KEY_SET_VALUE,
    REG_MULTI_SZ, REG_OPTION_NON_VOLATILE,
};
use windows_sys::Win32::System::IO::CancelSynchronousIo;

use super::eventlog::EventLog;
use super::util::{status, wide, Handle};
use crate::capture_mode::DriverProbe;
use crate::decode::filetime_to_timestamp;
use crate::driver_proto::{self, Command, Notification};
use crate::error::{Result, WinError};
use crate::paths::DeviceMap;

/// Registry key of the driver parameters.
pub const PARAMETERS_KEY: &str = r"SYSTEM\CurrentControlSet\Services\UndeniaFilter\Parameters";

/// `HRESULT_FROM_WIN32(ERROR_FILE_NOT_FOUND)`: the driver is not loaded.
const HR_NOT_FOUND: i32 = 0x8007_0002_u32 as i32;

/// A connection to the driver.
pub struct DriverPort {
    port: Arc<Handle>,
    reader: Option<JoinHandle<()>>,
    stop: Arc<AtomicBool>,
}

impl std::fmt::Debug for DriverPort {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("DriverPort")
    }
}

/// Writes the protected paths (NT form) to the driver's parameters.
pub fn persist_paths(paths: &[String]) -> Result<()> {
    let key = wide(PARAMETERS_KEY);
    let mut hkey: HKEY = null_mut();
    // SAFETY: NUL-terminated key name, valid out pointer. The key's ACL is
    // set by the installer (SYSTEM and Administrators).
    let rc = unsafe {
        RegCreateKeyExW(
            HKEY_LOCAL_MACHINE,
            key.as_ptr(),
            0,
            null(),
            REG_OPTION_NON_VOLATILE,
            KEY_SET_VALUE,
            null(),
            &mut hkey,
            null_mut(),
        )
    };
    if rc != ERROR_SUCCESS {
        return Err(WinError::Api {
            api: "RegCreateKeyExW",
            code: rc,
        });
    }
    let mut data: Vec<u16> = Vec::new();
    for p in paths.iter().filter(|p| !p.is_empty()) {
        data.extend(p.encode_utf16());
        data.push(0);
    }
    data.push(0);
    let name = wide("ProtectedPaths");
    // SAFETY: valid key, NUL-terminated value name, data buffer of the
    // stated size.
    let rc = unsafe {
        let rc = RegSetValueExW(
            hkey,
            name.as_ptr(),
            0,
            REG_MULTI_SZ,
            data.as_ptr().cast(),
            (data.len() * 2) as u32,
        );
        RegCloseKey(hkey);
        rc
    };
    if rc != ERROR_SUCCESS {
        return Err(WinError::Api {
            api: "RegSetValueExW",
            code: rc,
        });
    }
    Ok(())
}

/// The minifilter's communication port, as a [`DriverProbe`].
#[derive(Clone, Copy, Debug, Default)]
pub struct PortProbe;

impl DriverProbe for PortProbe {
    type Port = DriverPort;
    type Error = WinError;

    fn connect(&mut self) -> Result<Option<DriverPort>> {
        DriverPort::connect()
    }
}

/// Converts the configured protected paths to the NT form the driver sees.
pub fn device_paths(devices: &DeviceMap, win32: &[String]) -> Vec<String> {
    win32.iter().filter_map(|p| devices.to_device(p)).collect()
}

impl DriverPort {
    /// Connects to the driver. Returns `Ok(None)` when it is not loaded.
    pub fn connect() -> Result<Option<Self>> {
        let name = wide(driver_proto::PORT_NAME);
        let mut h = null_mut();
        // SAFETY: NUL-terminated port name, no context, valid out pointer.
        let hr =
            unsafe { FilterConnectCommunicationPort(name.as_ptr(), 0, null(), 0, null(), &mut h) };
        if hr == HR_NOT_FOUND {
            return Ok(None);
        }
        if hr != 0 {
            return Err(status("FilterConnectCommunicationPort", hr));
        }
        Ok(Some(Self {
            port: Arc::new(Handle::new(h, "FilterConnectCommunicationPort")?),
            reader: None,
            stop: Arc::new(AtomicBool::new(false)),
        }))
    }

    /// Sends a command.
    pub fn send(&self, c: &Command) -> Result<()> {
        let buf = c.encode().map_err(|e| WinError::Driver(e.to_string()))?;
        let mut n = 0u32;
        // SAFETY: valid port handle, input buffer of the stated size, no
        // output buffer.
        let hr = unsafe {
            FilterSendMessage(
                self.port.raw(),
                buf.as_ptr().cast(),
                buf.len() as u32,
                null_mut(),
                0,
                &mut n,
            )
        };
        if hr != 0 {
            return Err(status("FilterSendMessage", hr));
        }
        Ok(())
    }

    /// Starts the thread that receives notifications. If the port closes
    /// while the service has not asked it to stop (driver unloaded or
    /// removed), the thread signals `lost` once and ends.
    pub fn start_reader(
        &mut self,
        sender: CaptureSender,
        devices: DeviceMap,
        sensor_pid: u32,
        lost: UnboundedSender<()>,
    ) -> Result<()> {
        let port = self.port.clone();
        let stop = self.stop.clone();
        let h = std::thread::Builder::new()
            .name("undenia-driver".into())
            .spawn(move || {
                let log = EventLog::open().ok();
                // u64 storage keeps FILTER_MESSAGE_HEADER aligned.
                let mut buf = vec![0u64; driver_proto::RECEIVE_BUFFER_BYTES.div_ceil(8)];
                while !stop.load(Ordering::Acquire) {
                    // SAFETY: valid port; `buf` is writable, aligned and of
                    // the stated size; synchronous call (no OVERLAPPED).
                    let hr = unsafe {
                        FilterGetMessage(
                            port.raw(),
                            buf.as_mut_ptr().cast::<FILTER_MESSAGE_HEADER>(),
                            (buf.len() * 8) as u32,
                            null_mut(),
                        )
                    };
                    if hr != 0 {
                        // Cancelled at stop, or the driver went away.
                        tracing::info!(code = hr, "driver port closed");
                        if !stop.load(Ordering::Acquire) {
                            let _ = lost.send(());
                        }
                        return;
                    }
                    // SAFETY: plain reinterpretation of initialized u64s as bytes.
                    let bytes = unsafe {
                        std::slice::from_raw_parts(buf.as_ptr().cast::<u8>(), buf.len() * 8)
                    };
                    match Notification::parse_message(bytes) {
                        Ok(n) => {
                            if let Some(l) = &log {
                                l.warning(
                                    super::eventlog::ID_TAMPER,
                                    &format!(
                                        "Tampering attempt ({}) by process {} on {}{}",
                                        n.operation.as_str(),
                                        n.pid,
                                        n.path,
                                        if n.blocked { ": denied" } else { "" }
                                    ),
                                );
                            }
                            let capture = n.to_capture(|p| devices.to_win32(p), sensor_pid);
                            let time = filetime_to_timestamp(n.filetime);
                            if !sender.send(Observed { time, capture }) {
                                return;
                            }
                        }
                        Err(e) => tracing::warn!(error = %e, "invalid driver message"),
                    }
                }
            })
            .map_err(|e| WinError::io("spawning driver thread", e))?;
        self.reader = Some(h);
        Ok(())
    }

    /// Stops the reader thread and closes the port. With `maintenance`,
    /// protection is suspended until the service connects again.
    pub fn close(mut self, maintenance: bool) {
        if maintenance {
            if let Err(e) = self.send(&Command::EnterMaintenance) {
                tracing::warn!(error = %e, "could not enter maintenance mode");
            }
        }
        self.stop.store(true, Ordering::Release);
        if let Some(h) = self.reader.take() {
            // The cancellation only applies to a call in progress: repeat it
            // until the thread sees the stop flag.
            for _ in 0..100 {
                // SAFETY: the thread handle is valid while `h` lives.
                unsafe {
                    CancelSynchronousIo(h.as_raw_handle().cast());
                }
                if h.is_finished() {
                    break;
                }
                std::thread::sleep(Duration::from_millis(20));
            }
            if h.is_finished() {
                let _ = h.join();
            }
        }
    }
}
