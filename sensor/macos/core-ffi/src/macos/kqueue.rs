// SPDX-License-Identifier: Apache-2.0

//! kqueue `EVFILT_PROC` on agent processes: exit status as soon as a process
//! ends, and an immediate sample when it forks or executes a program.
//!
//! macOS does not support `NOTE_TRACK` (following children automatically),
//! so a fork only triggers a sample of the process table; a child that ends
//! before that sample is missed.

use std::ffi::c_void;
use std::io;
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::time::Duration;

use crate::userspace::{ProcNote, ProcWatcher};

/// Notifications per `kevent` call.
const BATCH: usize = 64;
/// Watched processes at most (registrations are dropped by the kernel when
/// a process ends).
const MAX_WATCHED: usize = 65_536;

/// A kqueue watching processes.
#[derive(Debug)]
pub struct Kqueue {
    fd: OwnedFd,
    watched: usize,
    /// Registrations refused (process already gone, or not permitted).
    pub refused: u64,
}

impl Kqueue {
    /// Creates the queue.
    pub fn new() -> io::Result<Self> {
        // SAFETY: kqueue() takes no argument and returns a new descriptor or -1.
        let fd = unsafe { libc::kqueue() };
        if fd < 0 {
            return Err(io::Error::last_os_error());
        }
        // SAFETY: `fd` is a new descriptor owned by nobody else.
        let fd = unsafe { OwnedFd::from_raw_fd(fd) };
        Ok(Self {
            fd,
            watched: 0,
            refused: 0,
        })
    }

    fn change(pid: u32) -> libc::kevent {
        libc::kevent {
            ident: pid as libc::uintptr_t,
            filter: libc::EVFILT_PROC,
            flags: libc::EV_ADD | libc::EV_CLEAR | libc::EV_RECEIPT,
            fflags: libc::NOTE_EXIT | libc::NOTE_EXITSTATUS | libc::NOTE_FORK | libc::NOTE_EXEC,
            data: 0,
            udata: std::ptr::null_mut::<c_void>(),
        }
    }

    fn empty() -> libc::kevent {
        libc::kevent {
            ident: 0,
            filter: 0,
            flags: 0,
            fflags: 0,
            data: 0,
            udata: std::ptr::null_mut::<c_void>(),
        }
    }
}

impl ProcWatcher for Kqueue {
    fn watch(&mut self, pid: u32) {
        if self.watched >= MAX_WATCHED || pid == 0 {
            return;
        }
        let change = Self::change(pid);
        let mut receipt = Self::empty();
        let zero = libc::timespec {
            tv_sec: 0,
            tv_nsec: 0,
        };
        // SAFETY: one change in, one receipt out (EV_RECEIPT), both owned
        // values that live across the call; the timeout is a valid timespec.
        let n = unsafe { libc::kevent(self.fd.as_raw_fd(), &change, 1, &mut receipt, 1, &zero) };
        let refused = n != 1 || (receipt.flags & libc::EV_ERROR != 0 && receipt.data != 0);
        if refused {
            self.refused += 1;
        } else {
            self.watched += 1;
        }
    }

    fn wait(&mut self, timeout: Duration) -> Vec<ProcNote> {
        let mut events = [Self::empty(); BATCH];
        let ts = libc::timespec {
            tv_sec: libc::time_t::try_from(timeout.as_secs()).unwrap_or(libc::time_t::MAX),
            tv_nsec: libc::c_long::from(timeout.subsec_nanos()),
        };
        // SAFETY: no change; `events` is writable for BATCH entries; the
        // timeout is a valid timespec.
        let n = unsafe {
            libc::kevent(
                self.fd.as_raw_fd(),
                std::ptr::null(),
                0,
                events.as_mut_ptr(),
                BATCH as libc::c_int,
                &ts,
            )
        };
        let n = usize::try_from(n).unwrap_or(0).min(BATCH);
        let mut out = Vec::with_capacity(n);
        for e in &events[..n] {
            let Ok(pid) = u32::try_from(e.ident) else {
                continue;
            };
            if e.flags & libc::EV_ERROR != 0 {
                continue;
            }
            if e.fflags & libc::NOTE_EXIT != 0 {
                self.watched = self.watched.saturating_sub(1);
                let status = (e.fflags & libc::NOTE_EXITSTATUS != 0)
                    .then(|| i32::try_from(e.data).ok())
                    .flatten();
                out.push(ProcNote::Exit { pid, status });
                continue;
            }
            if e.fflags & libc::NOTE_FORK != 0 {
                out.push(ProcNote::Fork { pid });
            }
            if e.fflags & libc::NOTE_EXEC != 0 {
                out.push(ProcNote::Exec { pid });
            }
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reports_exit_status_of_a_child() {
        let mut kq = Kqueue::new().unwrap();
        let mut child = std::process::Command::new("/bin/sh")
            .args(["-c", "sleep 0.3; exit 7"])
            .spawn()
            .unwrap();
        kq.watch(child.id());
        let mut got = None;
        let deadline = std::time::Instant::now() + Duration::from_secs(10);
        while got.is_none() && std::time::Instant::now() < deadline {
            for n in kq.wait(Duration::from_millis(200)) {
                if let ProcNote::Exit { pid, status } = n {
                    if pid == child.id() {
                        got = Some(status);
                    }
                }
            }
        }
        let _ = child.wait();
        let status = got.expect("no exit notification");
        assert_eq!(status.and_then(crate::userspace::exit_code), Some(7));
        // A process that does not exist is refused, not an error.
        kq.watch(u32::MAX - 1);
        assert_eq!(kq.refused, 1);
    }
}
