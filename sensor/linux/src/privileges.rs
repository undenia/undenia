// SPDX-License-Identifier: Apache-2.0

//! Least privilege.
//!
//! Loading eBPF programs needs `CAP_BPF` and `CAP_PERFMON` (plus
//! `CAP_SYS_RESOURCE` for the locked-memory limit of kernels before 5.11, and
//! `CAP_DAC_READ_SEARCH` to read tracefs). Once the programs are attached and
//! the secrets read, none of these are needed: the ring buffer and maps are
//! already-open file descriptors. [`drop_privileges`] then switches to the
//! unprivileged sensor user (when started as root), empties every capability
//! set and sets `no_new_privs`, so that a compromise of the running sensor
//! does not give its attacker any privilege.
//!
//! One exception: before Linux 5.19, a kernel that refuses eBPF to
//! unprivileged users (the default of most distributions) also refuses them
//! the maps they already hold. The sensor could then not say which processes
//! are agents. [`needed_capabilities`] tries, and on those kernels only,
//! `CAP_BPF` is kept.
//!
//! Credentials are per thread at the system-call level: this must run while
//! the process has a single thread (before the async runtime starts), which
//! [`drop_privileges`] checks.

use rustix::thread::{CapabilitySet, CapabilitySets};

/// Capabilities the loader needs.
pub fn load_capabilities() -> CapabilitySet {
    CapabilitySet::BPF
        | CapabilitySet::PERFMON
        | CapabilitySet::SYS_RESOURCE
        | CapabilitySet::DAC_READ_SEARCH
}

/// Errors.
#[derive(Debug, thiserror::Error)]
pub enum PrivilegeError {
    /// Missing capabilities to load the programs.
    #[error("missing capabilities {0:?}: run as root or with CAP_BPF, CAP_PERFMON, CAP_SYS_RESOURCE and CAP_DAC_READ_SEARCH")]
    Missing(CapabilitySet),
    /// The user to switch to does not exist.
    #[error("user {0:?} not found in /etc/passwd")]
    NoUser(String),
    /// More than one thread is running.
    #[error("privileges must be dropped before any thread is started ({0} threads)")]
    Threads(usize),
    /// A system call failed.
    #[error("{0}: {1}")]
    Sys(&'static str, std::io::Error),
    /// Capabilities are still present after the drop.
    #[error("capabilities still present after dropping privileges")]
    StillPrivileged,
    /// This kernel needs `CAP_BPF` to use the maps, and the sensor lacks it.
    #[error("this kernel only lets a process with CAP_BPF use eBPF maps: start the sensor as root or with CAP_BPF")]
    MapsNeedBpf,
}

/// Checks that the loader can run.
pub fn check_load_capabilities() -> Result<(), PrivilegeError> {
    let c =
        rustix::thread::capabilities(None).map_err(|e| PrivilegeError::Sys("capget", e.into()))?;
    let essential = CapabilitySet::BPF | CapabilitySet::PERFMON;
    let missing = essential - c.effective;
    // CAP_SYS_ADMIN covers both on kernels without CAP_BPF/CAP_PERFMON.
    if !missing.is_empty() && !c.effective.contains(CapabilitySet::SYS_ADMIN) {
        return Err(PrivilegeError::Missing(missing));
    }
    Ok(())
}

/// Capabilities the running sensor cannot do without: none, or `CAP_BPF` when
/// `maps_usable` fails without any capability.
///
/// Must run before [`drop_privileges`], in a single-threaded process.
pub fn needed_capabilities(
    maps_usable: impl FnOnce() -> bool,
) -> Result<CapabilitySet, PrivilegeError> {
    let sys = |what: &'static str| move |e: rustix::io::Errno| PrivilegeError::Sys(what, e.into());
    let before = rustix::thread::capabilities(None).map_err(sys("capget"))?;
    let without = CapabilitySets {
        effective: CapabilitySet::empty(),
        ..before
    };
    rustix::thread::set_capabilities(None, without).map_err(sys("capset"))?;
    let usable = maps_usable();
    rustix::thread::set_capabilities(None, before).map_err(sys("capset"))?;
    if usable {
        Ok(CapabilitySet::empty())
    } else if before.permitted.contains(CapabilitySet::BPF) {
        Ok(CapabilitySet::BPF)
    } else {
        Err(PrivilegeError::MapsNeedBpf)
    }
}

/// User and group ids from `/etc/passwd`.
pub fn lookup_user(name: &str) -> Result<(u32, u32), PrivilegeError> {
    let text = std::fs::read_to_string("/etc/passwd")
        .map_err(|e| PrivilegeError::Sys("reading /etc/passwd", e))?;
    parse_passwd(&text, name).ok_or_else(|| PrivilegeError::NoUser(name.into()))
}

/// Finds `name` in passwd-formatted text.
pub fn parse_passwd(text: &str, name: &str) -> Option<(u32, u32)> {
    text.lines().find_map(|l| {
        let f: Vec<&str> = l.split(':').collect();
        if f.len() >= 4 && f[0] == name {
            Some((f[2].parse().ok()?, f[3].parse().ok()?))
        } else {
            None
        }
    })
}

fn thread_count() -> usize {
    std::fs::read_dir("/proc/self/task")
        .map(|d| d.count())
        .unwrap_or(1)
}

/// Switches to `user` (uid, gid, supplementary groups) if running as root,
/// then clears every capability and sets `no_new_privs`.
pub fn drop_privileges(
    user: Option<(u32, u32, Vec<u32>)>,
    keep: CapabilitySet,
) -> Result<(), PrivilegeError> {
    let n = thread_count();
    if n != 1 {
        return Err(PrivilegeError::Threads(n));
    }
    // Before Linux 6.4, rustix reads the process parameters in
    // /proc/self/auxv, which only root can open once the user has changed. It
    // keeps them after the first read.
    let _ = rustix::param::page_size();
    let sys = |what: &'static str| move |e: rustix::io::Errno| PrivilegeError::Sys(what, e.into());
    if !keep.is_empty() {
        // Otherwise the change of user empties the permitted set.
        rustix::thread::set_keep_capabilities(true).map_err(sys("keepcaps"))?;
    }
    if rustix::process::geteuid().is_root() {
        if let Some((uid, gid, groups)) = user {
            let groups: Vec<rustix::process::Gid> = groups
                .into_iter()
                .map(rustix::process::Gid::from_raw)
                .collect();
            rustix::thread::set_thread_groups(&groups).map_err(sys("setgroups"))?;
            let g = rustix::process::Gid::from_raw(gid);
            rustix::thread::set_thread_res_gid(g, g, g).map_err(sys("setresgid"))?;
            let u = rustix::process::Uid::from_raw(uid);
            rustix::thread::set_thread_res_uid(u, u, u).map_err(sys("setresuid"))?;
        }
    }
    rustix::thread::clear_ambient_capability_set().map_err(sys("clear ambient capabilities"))?;
    rustix::thread::set_capabilities(
        None,
        CapabilitySets {
            effective: keep,
            permitted: keep,
            inheritable: CapabilitySet::empty(),
        },
    )
    .map_err(sys("capset"))?;
    rustix::thread::set_keep_capabilities(false).map_err(sys("keepcaps"))?;
    rustix::thread::set_no_new_privs(true).map_err(sys("no_new_privs"))?;
    let c = rustix::thread::capabilities(None).map_err(sys("capget"))?;
    if c.effective != keep || c.permitted != keep || !c.inheritable.is_empty() {
        return Err(PrivilegeError::StillPrivileged);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn passwd() {
        let t = "root:x:0:0:root:/root:/bin/bash\nundenia:x:998:997::/var/lib/undenia:/usr/sbin/nologin\nbad\n";
        assert_eq!(parse_passwd(t, "undenia"), Some((998, 997)));
        assert_eq!(parse_passwd(t, "nobody"), None);
        assert_eq!(parse_passwd(t, "bad"), None);
    }

    #[test]
    fn capability_set() {
        assert!(load_capabilities().contains(CapabilitySet::BPF));
    }
}
