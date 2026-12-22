// SPDX-License-Identifier: Apache-2.0

//! Queries about running processes: command line, user, resource usage, and
//! the drive letter map.

use std::ffi::c_void;
use std::ptr::null_mut;

use windows_sys::Wdk::System::Threading::{
    NtQueryInformationProcess, ProcessCommandLineInformation,
};
use windows_sys::Win32::Foundation::{FILETIME, STATUS_INFO_LENGTH_MISMATCH, UNICODE_STRING};
use windows_sys::Win32::Security::{
    GetSidSubAuthority, GetSidSubAuthorityCount, GetTokenInformation, TokenUser, TOKEN_QUERY,
    TOKEN_USER,
};
use windows_sys::Win32::Storage::FileSystem::QueryDosDeviceW;
use windows_sys::Win32::System::Diagnostics::ToolHelp::{
    CreateToolhelp32Snapshot, Process32FirstW, Process32NextW, PROCESSENTRY32W, TH32CS_SNAPPROCESS,
};
use windows_sys::Win32::System::Threading::{
    GetProcessTimes, OpenProcess, OpenProcessToken, QueryFullProcessImageNameW,
    PROCESS_QUERY_LIMITED_INFORMATION,
};

use super::util::{wide, Handle};
use crate::decode::{ProcessDetails, ProcessQuery};
use crate::paths::DeviceMap;

/// Largest command line read (UNICODE_STRING lengths are 16-bit, so the
/// system never returns more than 64 KiB of characters).
const MAX_CMDLINE_BUFFER: usize = 70 * 1024;

/// Queries the live system (`enabled = false` answers nothing:
/// `windows.process_details = false`).
#[derive(Clone, Copy, Debug, Default)]
pub struct SystemQuery {
    /// Whether to query processes.
    pub enabled: bool,
}

fn open(pid: u32) -> Option<Handle> {
    // SAFETY: plain call; the returned handle is owned by `Handle`.
    let h = unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid) };
    Handle::new(h, "OpenProcess").ok()
}

/// The command line of a process.
pub fn command_line(process: &Handle) -> Option<String> {
    let mut buf: Vec<u64> = vec![0; 512];
    loop {
        let bytes = buf.len() * 8;
        let mut needed = 0u32;
        // SAFETY: `buf` is a writable, 8-byte aligned buffer of `bytes`
        // bytes; on success it starts with a UNICODE_STRING whose buffer
        // points inside `buf`.
        let st = unsafe {
            NtQueryInformationProcess(
                process.raw(),
                ProcessCommandLineInformation,
                buf.as_mut_ptr().cast::<c_void>(),
                bytes as u32,
                &mut needed,
            )
        };
        if st == STATUS_INFO_LENGTH_MISMATCH
            && (needed as usize) > bytes
            && (needed as usize) <= MAX_CMDLINE_BUFFER
        {
            buf = vec![0; (needed as usize).div_ceil(8)];
            continue;
        }
        if st != 0 {
            return None;
        }
        // SAFETY: on success the buffer starts with a UNICODE_STRING.
        let us = unsafe { &*(buf.as_ptr().cast::<UNICODE_STRING>()) };
        let len = usize::from(us.Length) / 2;
        if us.Buffer.is_null() || len == 0 {
            return Some(String::new());
        }
        let base = buf.as_ptr() as usize;
        let start = us.Buffer as usize;
        if start < base || start + len * 2 > base + bytes {
            return None;
        }
        // SAFETY: the range was checked to lie within `buf`.
        let s = unsafe { std::slice::from_raw_parts(us.Buffer, len) };
        return Some(String::from_utf16_lossy(s));
    }
}

/// Relative id of the user of a process token.
pub fn user_rid(process: &Handle) -> Option<u32> {
    let mut tok = null_mut();
    // SAFETY: valid process handle and out pointer.
    if unsafe { OpenProcessToken(process.raw(), TOKEN_QUERY, &mut tok) } == 0 {
        return None;
    }
    let tok = Handle::new(tok, "OpenProcessToken").ok()?;
    let mut buf: Vec<u64> = vec![0; 64];
    let mut n = 0u32;
    // SAFETY: `buf` is a writable, aligned buffer of the given size.
    let ok = unsafe {
        GetTokenInformation(
            tok.raw(),
            TokenUser,
            buf.as_mut_ptr().cast(),
            (buf.len() * 8) as u32,
            &mut n,
        )
    };
    if ok == 0 {
        return None;
    }
    // SAFETY: on success the buffer holds a TOKEN_USER whose SID points
    // inside the buffer; GetSidSubAuthority* read that SID.
    unsafe {
        let tu = &*(buf.as_ptr().cast::<TOKEN_USER>());
        let sid = tu.User.Sid;
        if sid.is_null() {
            return None;
        }
        let count = *GetSidSubAuthorityCount(sid);
        if count == 0 {
            return None;
        }
        Some(*GetSidSubAuthority(sid, u32::from(count) - 1))
    }
}

impl ProcessQuery for SystemQuery {
    fn details(&self, pid: u32) -> ProcessDetails {
        if !self.enabled {
            return ProcessDetails::default();
        }
        match open(pid) {
            Some(h) => ProcessDetails {
                command_line: command_line(&h),
                user_rid: user_rid(&h),
            },
            None => ProcessDetails::default(),
        }
    }
}

/// Relative id of the user running `pid`.
pub fn user_rid_of(pid: u32) -> Option<u32> {
    open(pid).and_then(|h| user_rid(&h))
}

/// Builds the drive letter map from `QueryDosDeviceW`.
pub fn device_map() -> DeviceMap {
    let mut entries = Vec::new();
    for letter in b'A'..=b'Z' {
        let drive = format!("{}:", letter as char);
        let w = wide(&drive);
        let mut buf = vec![0u16; 1024];
        // SAFETY: NUL-terminated name and a writable buffer of the given size.
        let n = unsafe { QueryDosDeviceW(w.as_ptr(), buf.as_mut_ptr(), buf.len() as u32) };
        if n > 0 {
            let target = super::util::from_wide(&buf[..n as usize]);
            if target.starts_with(r"\Device\") {
                entries.push((target, drive));
            }
        }
    }
    let root = std::env::var("SystemRoot").unwrap_or_else(|_| r"C:\Windows".into());
    DeviceMap::new(entries).with_system_root(root)
}

/// A process found by the start-up scan.
#[derive(Clone, Debug)]
pub struct RunningProcess {
    /// Process id.
    pub pid: u32,
    /// Parent process id.
    pub ppid: u32,
    /// Image path (Win32 form when available, else the file name).
    pub image: String,
    /// Creation time (FILETIME), for parent-before-child ordering.
    pub created: u64,
}

fn image_and_time(pid: u32) -> Option<(String, u64)> {
    let h = open(pid)?;
    let mut buf = vec![0u16; 32 * 1024];
    let mut n = buf.len() as u32;
    // SAFETY: valid handle, writable buffer whose size is passed in `n`.
    let ok = unsafe { QueryFullProcessImageNameW(h.raw(), 0, buf.as_mut_ptr(), &mut n) };
    let image = if ok != 0 {
        String::from_utf16_lossy(&buf[..(n as usize).min(buf.len())])
    } else {
        return None;
    };
    let mut times = [FILETIME {
        dwLowDateTime: 0,
        dwHighDateTime: 0,
    }; 4];
    let [c, e, k, u] = &mut times;
    // SAFETY: valid handle and four writable FILETIMEs.
    let ok = unsafe { GetProcessTimes(h.raw(), c, e, k, u) };
    let created = if ok != 0 {
        (u64::from(c.dwHighDateTime) << 32) | u64::from(c.dwLowDateTime)
    } else {
        0
    };
    Some((image, created))
}

/// Lists running processes, oldest first.
pub fn snapshot() -> Vec<RunningProcess> {
    // SAFETY: plain call; the handle is owned by `Handle`.
    let snap = unsafe { CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0) };
    let Ok(snap) = Handle::new(snap, "CreateToolhelp32Snapshot") else {
        return Vec::new();
    };
    // SAFETY: PROCESSENTRY32W is plain data; zero is a valid value.
    let mut e: PROCESSENTRY32W = unsafe { std::mem::zeroed() };
    e.dwSize = std::mem::size_of::<PROCESSENTRY32W>() as u32;
    let mut out = Vec::new();
    // SAFETY: valid snapshot handle and entry with dwSize set.
    let mut ok = unsafe { Process32FirstW(snap.raw(), &mut e) };
    while ok != 0 && out.len() < 1 << 20 {
        if e.th32ProcessID > 4 {
            let name = super::util::from_wide(&e.szExeFile);
            let (image, created) = image_and_time(e.th32ProcessID).unwrap_or((name, 0));
            out.push(RunningProcess {
                pid: e.th32ProcessID,
                ppid: e.th32ParentProcessID,
                image,
                created,
            });
        }
        // SAFETY: as above.
        ok = unsafe { Process32NextW(snap.raw(), &mut e) };
    }
    out.sort_by_key(|p| p.created);
    out
}

/// Resource usage of this process, in the form of the core's
/// `health::Usage` (CPU time and resident set). The core samples Linux only
/// for now; this is the Windows sampler to plug in once the core accepts a
/// platform sampler.
pub fn self_usage() -> undenia_sensor_core::health::Usage {
    use windows_sys::Win32::System::ProcessStatus::{
        K32GetProcessMemoryInfo, PROCESS_MEMORY_COUNTERS,
    };
    use windows_sys::Win32::System::Threading::GetCurrentProcess;
    // SAFETY: pseudo-handle of the current process; never closed.
    let h = unsafe { GetCurrentProcess() };
    let zero = FILETIME {
        dwLowDateTime: 0,
        dwHighDateTime: 0,
    };
    let (mut c, mut e, mut k, mut u) = (zero, zero, zero, zero);
    // SAFETY: valid pseudo-handle and four writable FILETIMEs.
    let ok = unsafe { GetProcessTimes(h, &mut c, &mut e, &mut k, &mut u) };
    let ft = |t: FILETIME| (u64::from(t.dwHighDateTime) << 32) | u64::from(t.dwLowDateTime);
    let cpu_us = if ok != 0 { (ft(k) + ft(u)) / 10 } else { 0 };
    // SAFETY: PROCESS_MEMORY_COUNTERS is plain data; `cb` is set to its size.
    let mut m: PROCESS_MEMORY_COUNTERS = unsafe { std::mem::zeroed() };
    m.cb = std::mem::size_of::<PROCESS_MEMORY_COUNTERS>() as u32;
    // SAFETY: valid pseudo-handle and a writable structure of `cb` bytes.
    let ok = unsafe { K32GetProcessMemoryInfo(h, &mut m, m.cb) };
    let rss_bytes = if ok != 0 { m.WorkingSetSize as u64 } else { 0 };
    undenia_sensor_core::health::Usage { cpu_us, rss_bytes }
}
