// SPDX-License-Identifier: Apache-2.0

//! Perf events that keep the eBPF programs running on every CPU.
//!
//! A tracepoint program is attached through one perf event, opened on CPU 0,
//! and runs on every CPU. Since Linux 6.19, system call tracepoints copy the
//! path or the arguments from user memory first, and the kernel then skips
//! the program on every CPU where the tracepoint has no perf event: observed
//! on Ubuntu's 7.0 kernels, where all file operations and exec arguments of
//! the other CPUs were lost without a trace.
//!
//! [`Companions`] opens the missing perf events. They carry no program and
//! no buffer: the program still runs once per call, and since it returns 0
//! the kernel records nothing for them.

#![allow(unsafe_code)]

use std::io;
use std::os::fd::{FromRawFd, OwnedFd};

const PERF_TYPE_TRACEPOINT: u32 = 2;
const PERF_FLAG_FD_CLOEXEC: libc::c_ulong = 8;

/// `struct perf_event_attr`, first published version (64 bytes), which every
/// kernel accepts.
#[repr(C)]
#[derive(Default)]
struct Attr {
    kind: u32,
    size: u32,
    config: u64,
    sample_period: u64,
    sample_type: u64,
    read_format: u64,
    flags: u64,
    wakeup_events: u32,
    bp_type: u32,
    config1: u64,
}

const ATTR_SIZE: u32 = 64;
const _: () = assert!(size_of::<Attr>() == ATTR_SIZE as usize);

/// Opens a counting perf event for tracepoint `id`, every process, on `cpu`.
fn open(id: u64, cpu: i32) -> io::Result<OwnedFd> {
    let attr = Attr {
        kind: PERF_TYPE_TRACEPOINT,
        size: ATTR_SIZE,
        config: id,
        ..Attr::default()
    };
    let any_process: libc::pid_t = -1;
    let no_group: libc::c_int = -1;
    // SAFETY: `attr` is a valid `perf_event_attr` of the size it declares and
    // outlives the call, which only reads it. A non-negative return value is
    // a new descriptor that nothing else owns.
    unsafe {
        let fd = libc::syscall(
            libc::SYS_perf_event_open,
            &attr as *const Attr,
            any_process,
            cpu,
            no_group,
            PERF_FLAG_FD_CLOEXEC,
        );
        if fd < 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(OwnedFd::from_raw_fd(fd as i32))
    }
}

/// The perf events of the CPUs that the attached programs would miss.
#[derive(Debug, Default)]
pub struct Companions {
    events: Vec<OwnedFd>,
    /// CPUs covered; empty when the kernel does not need companions.
    cpus: Vec<u32>,
}

impl Companions {
    /// Opens an event for each tracepoint of `ids` on each CPU of `online`.
    pub fn open(ids: &[u64], online: &[u32]) -> io::Result<Self> {
        if ids.is_empty() {
            return Ok(Self::default());
        }
        raise_descriptor_limit((ids.len() * online.len()) as u64);
        let mut out = Self::default();
        for &cpu in online {
            let mut opened = true;
            for &id in ids {
                match open(id, cpu as i32) {
                    Ok(fd) => out.events.push(fd),
                    // The CPU went offline in the meantime.
                    Err(e) if e.raw_os_error() == Some(libc::ENODEV) => opened = false,
                    Err(e) => return Err(e),
                }
            }
            if opened {
                out.cpus.push(cpu);
            }
        }
        Ok(out)
    }

    /// Number of events held open.
    pub fn len(&self) -> usize {
        self.events.len()
    }

    /// Whether the kernel needs no companion.
    pub fn is_empty(&self) -> bool {
        self.events.is_empty()
    }

    /// CPUs of `online` whose file operations are not captured.
    pub fn uncovered(&self, online: &[u32]) -> Vec<u32> {
        if self.is_empty() {
            return Vec::new();
        }
        online
            .iter()
            .copied()
            .filter(|c| !self.cpus.contains(c))
            .collect()
    }
}

/// Large machines need more descriptors than the usual soft limit of 1024.
fn raise_descriptor_limit(extra: u64) {
    use rustix::process::{getrlimit, setrlimit, Resource};
    let mut limit = getrlimit(Resource::Nofile);
    if let Some(soft) = limit.current {
        let wanted = soft.saturating_add(extra);
        limit.current = Some(limit.maximum.map_or(wanted, |hard| wanted.min(hard)));
        let _ = setrlimit(Resource::Nofile, limit);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn no_companion_needed() {
        let c = Companions::open(&[], &[0, 1]).unwrap();
        assert!(c.is_empty());
        assert!(c.uncovered(&[0, 1, 2]).is_empty());
    }

    #[test]
    fn a_new_cpu_is_uncovered() {
        let c = Companions {
            events: vec![std::fs::File::open("/dev/null").unwrap().into()],
            cpus: vec![0, 1],
        };
        assert_eq!(c.len(), 1);
        assert_eq!(c.uncovered(&[0, 1, 3]), [3]);
    }
}
