// SPDX-License-Identifier: Apache-2.0

//! Process table, arguments, working directory and descriptors through
//! libproc (`<libproc.h>`, `<sys/proc_info.h>`) and `sysctl(KERN_PROCARGS2)`.
//!
//! Public interfaces with no entitlement. As root, every process is
//! readable; as another user, only that user's processes have arguments,
//! working directory and descriptors (the identity of every process is
//! readable).

use std::ffi::{c_int, c_void, CStr};
use std::mem::{size_of, MaybeUninit};
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, SocketAddr};

use crate::userspace::{
    parse_procargs2, Descriptor, ProcDetails, ProcIdentity, ProcessSource, SourceError,
};

/// `PROC_PIDFDVNODEPATHINFO` (`<sys/proc_info.h>`).
const PROC_PIDFDVNODEPATHINFO: c_int = 2;
/// `PROC_PIDFDSOCKETINFO`.
const PROC_PIDFDSOCKETINFO: c_int = 3;
/// `FWRITE` (`<sys/fcntl.h>`): `fi_openflags` of a descriptor open for writing.
const FWRITE: u32 = 0x0002;
/// `SOCKINFO_IN` and `SOCKINFO_TCP`: `soi_kind`.
const SOCKINFO_IN: c_int = 1;
const SOCKINFO_TCP: c_int = 2;
/// `INI_IPV4` and `INI_IPV6`: `insi_vflag`.
const INI_IPV4: u8 = 0x1;
const INI_IPV6: u8 = 0x2;
/// TCP states that mean an outgoing or established connection
/// (`TSI_S_SYN_SENT`, `TSI_S_ESTABLISHED`, `TSI_S_CLOSE_WAIT`).
const TCP_CONNECTED_STATES: [c_int; 3] = [2, 4, 5];
/// Largest `KERN_PROCARGS2` buffer read.
const MAX_PROCARGS: usize = 1024 * 1024;
/// Largest number of pids read.
const MAX_PIDS: usize = 1 << 20;

/// `struct proc_fileinfo`.
#[repr(C)]
#[derive(Clone, Copy)]
struct ProcFileInfo {
    fi_openflags: u32,
    fi_status: u32,
    fi_offset: i64,
    fi_type: i32,
    fi_guardflags: u32,
}

/// `struct vnode_fdinfowithpath`.
#[repr(C)]
#[derive(Clone, Copy)]
struct VnodeFdInfoWithPath {
    pfi: ProcFileInfo,
    pvip: libc::vnode_info_path,
}

/// `struct sockbuf_info`.
#[repr(C)]
#[derive(Clone, Copy)]
struct SockBufInfo {
    sbi_cc: u32,
    sbi_hiwat: u32,
    sbi_mbcnt: u32,
    sbi_mbmax: u32,
    sbi_lowat: u32,
    sbi_flags: i16,
    sbi_timeo: i16,
}

/// `struct in4in6_addr` / `struct in6_addr` union of `in_sockinfo`.
#[repr(C)]
#[derive(Clone, Copy)]
struct InAddr46 {
    bytes: [u8; 16],
}

/// `struct in_sockinfo`.
#[repr(C)]
#[derive(Clone, Copy)]
struct InSockInfo {
    insi_fport: c_int,
    insi_lport: c_int,
    insi_gencnt: u64,
    insi_flags: u32,
    insi_flow: u32,
    insi_vflag: u8,
    insi_ip_ttl: u8,
    rfu_1: u32,
    insi_faddr: InAddr46,
    insi_laddr: InAddr46,
    insi_v4: u8,
    insi_v6: [u8; 12],
}

/// `struct tcp_sockinfo`.
#[repr(C)]
#[derive(Clone, Copy)]
struct TcpSockInfo {
    tcpsi_ini: InSockInfo,
    tcpsi_state: c_int,
    tcpsi_timer: [c_int; 4],
    tcpsi_mss: c_int,
    tcpsi_flags: u32,
    rfu_1: u32,
    tcpsi_tp: u64,
}

/// `soi_proto` union. The kernel's union also holds Unix-domain and kernel
/// control structures, up to a few hundred bytes: `max` makes this one at
/// least as large, so that the size given to the kernel is never smaller
/// than `sizeof(struct socket_fdinfo)`.
#[repr(C)]
#[derive(Clone, Copy)]
union SoiProto {
    pri_in: InSockInfo,
    pri_tcp: TcpSockInfo,
    max: [u64; 128],
}

/// `struct socket_info`.
#[repr(C)]
#[derive(Clone, Copy)]
struct SocketInfo {
    soi_stat: libc::vinfo_stat,
    soi_so: u64,
    soi_pcb: u64,
    soi_type: c_int,
    soi_protocol: c_int,
    soi_family: c_int,
    soi_options: i16,
    soi_linger: i16,
    soi_state: i16,
    soi_qlen: i16,
    soi_incqlen: i16,
    soi_qlimit: i16,
    soi_timeo: i16,
    soi_error: u16,
    soi_oobmark: u32,
    soi_rcv: SockBufInfo,
    soi_snd: SockBufInfo,
    soi_kind: c_int,
    rfu_1: u32,
    soi_proto: SoiProto,
}

/// `struct socket_fdinfo`.
#[repr(C)]
#[derive(Clone, Copy)]
struct SocketFdInfo {
    pfi: ProcFileInfo,
    psi: SocketInfo,
}

/// A zeroed value of a plain C structure.
fn zeroed<T: Copy>() -> T {
    // SAFETY: only used for `repr(C)` structures and unions made of integers
    // and arrays of integers, for which all-zero bytes are a valid value.
    unsafe { MaybeUninit::<T>::zeroed().assume_init() }
}

fn c_size<T>() -> c_int {
    c_int::try_from(size_of::<T>()).unwrap_or(c_int::MAX)
}

/// `proc_pidinfo` into a value of type `T`; `true` when the kernel filled
/// it entirely.
fn pidinfo<T: Copy>(pid: u32, flavor: c_int, arg: u64, out: &mut T) -> bool {
    let Ok(pid) = c_int::try_from(pid) else {
        return false;
    };
    // SAFETY: `out` is a valid, writable `T` and its exact size is passed;
    // the kernel writes at most that many bytes.
    let n = unsafe {
        libc::proc_pidinfo(
            pid,
            flavor,
            arg,
            (out as *mut T).cast::<c_void>(),
            c_size::<T>(),
        )
    };
    n == c_size::<T>()
}

/// `proc_pidfdinfo` into a value of type `T`; returns the bytes written.
fn pidfdinfo<T: Copy>(pid: c_int, fd: i32, flavor: c_int, out: &mut T) -> usize {
    // SAFETY: as for `pidinfo`: an owned `T` and its exact size.
    let n = unsafe {
        libc::proc_pidfdinfo(
            pid,
            fd,
            flavor,
            (out as *mut T).cast::<c_void>(),
            c_size::<T>(),
        )
    };
    usize::try_from(n).unwrap_or(0)
}

fn c_string(bytes: &[libc::c_char]) -> Option<String> {
    // SAFETY: `c_char` and `u8` have the same size and alignment; the slice
    // stays borrowed for the conversion only.
    let bytes: &[u8] =
        unsafe { std::slice::from_raw_parts(bytes.as_ptr().cast::<u8>(), bytes.len()) };
    let s = CStr::from_bytes_until_nul(bytes).ok()?;
    let s = s.to_string_lossy();
    (!s.is_empty()).then(|| s.into_owned())
}

fn vnode_path(p: &libc::vnode_info_path) -> Option<String> {
    c_string(p.vip_path.as_flattened())
}

/// The process table through libproc.
#[derive(Debug, Default)]
pub struct LibProc;

impl LibProc {
    fn procargs(pid: u32) -> Option<Vec<u8>> {
        let pid = c_int::try_from(pid).ok()?;
        let mut argmax: c_int = 0;
        let mut size = size_of::<c_int>();
        let mut mib = [libc::CTL_KERN, libc::KERN_ARGMAX];
        // SAFETY: `mib` holds 2 names; `argmax` is a writable c_int whose size
        // is passed in `size`; no new value is set.
        let r = unsafe {
            libc::sysctl(
                mib.as_mut_ptr(),
                2,
                (&mut argmax as *mut c_int).cast::<c_void>(),
                &mut size,
                std::ptr::null_mut(),
                0,
            )
        };
        if r != 0 {
            return None;
        }
        let cap = usize::try_from(argmax).ok()?.clamp(4096, MAX_PROCARGS);
        let mut buf = vec![0u8; cap];
        let mut len = buf.len();
        let mut mib = [libc::CTL_KERN, libc::KERN_PROCARGS2, pid];
        // SAFETY: `buf` is writable for `len` bytes; the kernel updates `len`
        // with the bytes written, at most the size given.
        let r = unsafe {
            libc::sysctl(
                mib.as_mut_ptr(),
                3,
                buf.as_mut_ptr().cast::<c_void>(),
                &mut len,
                std::ptr::null_mut(),
                0,
            )
        };
        if r != 0 {
            return None;
        }
        buf.truncate(len.min(cap));
        Some(buf)
    }

    fn cwd(pid: u32) -> Option<String> {
        let mut info: libc::proc_vnodepathinfo = zeroed();
        pidinfo(pid, libc::PROC_PIDVNODEPATHINFO, 0, &mut info)
            .then(|| vnode_path(&info.pvi_cdir))
            .flatten()
    }

    fn path(pid: u32) -> Option<String> {
        let pid = c_int::try_from(pid).ok()?;
        let mut buf = [0u8; libc::PROC_PIDPATHINFO_MAXSIZE as usize];
        let size = u32::try_from(buf.len()).ok()?;
        // SAFETY: `buf` is writable for `size` bytes.
        let n = unsafe { libc::proc_pidpath(pid, buf.as_mut_ptr().cast::<c_void>(), size) };
        let n = usize::try_from(n).ok().filter(|n| *n > 0)?;
        Some(String::from_utf8_lossy(buf.get(..n)?).into_owned())
    }

    fn socket(pid: c_int, fd: i32) -> Option<Descriptor> {
        let mut si: SocketFdInfo = zeroed();
        // The kernel writes exactly sizeof(struct socket_fdinfo), which is at
        // most our size; check that the fields read below were written.
        let needed = std::mem::offset_of!(SocketFdInfo, psi)
            + std::mem::offset_of!(SocketInfo, soi_proto)
            + size_of::<TcpSockInfo>();
        if pidfdinfo(pid, fd, PROC_PIDFDSOCKETINFO, &mut si) < needed {
            return None;
        }
        let psi = &si.psi;
        if psi.soi_family != libc::AF_INET && psi.soi_family != libc::AF_INET6 {
            return None;
        }
        let (ini, tcp) = match psi.soi_kind {
            SOCKINFO_TCP => {
                // SAFETY: the kernel filled `pri_tcp` for SOCKINFO_TCP; any
                // bit pattern is a valid value of this integer structure.
                let t = unsafe { psi.soi_proto.pri_tcp };
                if !TCP_CONNECTED_STATES.contains(&t.tcpsi_state) {
                    return None;
                }
                (t.tcpsi_ini, true)
            }
            SOCKINFO_IN if psi.soi_protocol == libc::IPPROTO_UDP => {
                // SAFETY: as above, `pri_in` for SOCKINFO_IN.
                (unsafe { psi.soi_proto.pri_in }, false)
            }
            _ => return None,
        };
        // Ports are in network byte order in the low 16 bits.
        let port = u16::from_be(u16::try_from(ini.insi_fport & 0xffff).ok()?);
        let b = ini.insi_faddr.bytes;
        let ip = if ini.insi_vflag & INI_IPV4 != 0 {
            IpAddr::V4(Ipv4Addr::new(b[12], b[13], b[14], b[15]))
        } else if ini.insi_vflag & INI_IPV6 != 0 {
            IpAddr::V6(Ipv6Addr::from(b))
        } else {
            return None;
        };
        if port == 0 || ip.is_unspecified() {
            return None;
        }
        Some(Descriptor::Socket {
            fd,
            tcp,
            dst: SocketAddr::new(ip, port),
        })
    }
}

impl ProcessSource for LibProc {
    fn pids(&mut self) -> Result<Vec<u32>, SourceError> {
        // SAFETY: a null buffer asks for the number of processes.
        let n = unsafe { libc::proc_listallpids(std::ptr::null_mut(), 0) };
        let n = usize::try_from(n)
            .map_err(|_| SourceError(std::io::Error::last_os_error().to_string()))?;
        let cap = (n + 64).min(MAX_PIDS);
        let mut buf = vec![0 as c_int; cap];
        let bytes = c_int::try_from(cap * size_of::<c_int>())
            .map_err(|_| SourceError("too many processes".into()))?;
        // SAFETY: `buf` is writable for `bytes` bytes.
        let got = unsafe { libc::proc_listallpids(buf.as_mut_ptr().cast::<c_void>(), bytes) };
        let got = usize::try_from(got)
            .map_err(|_| SourceError(std::io::Error::last_os_error().to_string()))?;
        buf.truncate(got.min(cap));
        Ok(buf
            .into_iter()
            .filter_map(|p| u32::try_from(p).ok())
            .filter(|p| *p > 0)
            .collect())
    }

    fn identity(&mut self, pid: u32) -> Option<ProcIdentity> {
        let mut bsd: libc::proc_bsdinfo = zeroed();
        if !pidinfo(pid, libc::PROC_PIDTBSDINFO, 0, &mut bsd) {
            return None;
        }
        let start_us = bsd
            .pbi_start_tvsec
            .saturating_mul(1_000_000)
            .saturating_add(bsd.pbi_start_tvusec);
        Some(ProcIdentity {
            ppid: bsd.pbi_ppid,
            uid: bsd.pbi_ruid,
            start_us,
            path: Self::path(pid).unwrap_or_default(),
        })
    }

    fn details(&mut self, pid: u32) -> Option<ProcDetails> {
        let (argv, argv_truncated) = Self::procargs(pid)
            .and_then(|b| parse_procargs2(&b))
            .unwrap_or_default();
        Some(ProcDetails {
            argv,
            argv_truncated,
            cwd: Self::cwd(pid),
        })
    }

    fn descriptors(&mut self, pid: u32, max: usize) -> Vec<Descriptor> {
        let Ok(cpid) = c_int::try_from(pid) else {
            return Vec::new();
        };
        // SAFETY: a null buffer asks for the size needed.
        let need =
            unsafe { libc::proc_pidinfo(cpid, libc::PROC_PIDLISTFDS, 0, std::ptr::null_mut(), 0) };
        let Ok(need) = usize::try_from(need) else {
            return Vec::new();
        };
        let item = size_of::<libc::proc_fdinfo>();
        let count = (need / item + 16).min(max);
        let mut fds: Vec<libc::proc_fdinfo> = vec![zeroed(); count];
        let Ok(bytes) = c_int::try_from(count * item) else {
            return Vec::new();
        };
        // SAFETY: `fds` is writable for `bytes` bytes.
        let got = unsafe {
            libc::proc_pidinfo(
                cpid,
                libc::PROC_PIDLISTFDS,
                0,
                fds.as_mut_ptr().cast::<c_void>(),
                bytes,
            )
        };
        let got = usize::try_from(got).unwrap_or(0) / item;
        fds.truncate(got.min(count));
        let mut out = Vec::new();
        for f in fds {
            match f.proc_fdtype as c_int {
                libc::PROX_FDTYPE_VNODE => {
                    let mut v: VnodeFdInfoWithPath = zeroed();
                    if pidfdinfo(cpid, f.proc_fd, PROC_PIDFDVNODEPATHINFO, &mut v)
                        != size_of::<VnodeFdInfoWithPath>()
                    {
                        continue;
                    }
                    if let Some(path) = vnode_path(&v.pvip) {
                        out.push(Descriptor::File {
                            fd: f.proc_fd,
                            path,
                            write: v.pfi.fi_openflags & FWRITE != 0,
                        });
                    }
                }
                libc::PROX_FDTYPE_SOCKET => {
                    if let Some(d) = Self::socket(cpid, f.proc_fd) {
                        out.push(d);
                    }
                }
                _ => {}
            }
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn layouts_match_the_kernel_headers() {
        // Sizes from <sys/proc_info.h> (macOS 13 to 15).
        assert_eq!(size_of::<ProcFileInfo>(), 24);
        assert_eq!(size_of::<libc::vinfo_stat>(), 136);
        assert_eq!(size_of::<VnodeFdInfoWithPath>(), 24 + 152 + 1024);
        assert_eq!(size_of::<SockBufInfo>(), 24);
        assert_eq!(size_of::<InSockInfo>(), 80);
        assert_eq!(size_of::<TcpSockInfo>(), 120);
        assert_eq!(std::mem::offset_of!(SocketInfo, soi_kind), 232);
        assert_eq!(std::mem::offset_of!(SocketInfo, soi_proto), 240);
        // sizeof(struct socket_fdinfo) is 792: the kernel never writes more.
        assert!(size_of::<SocketFdInfo>() >= 792);
    }

    #[test]
    fn reads_this_process() {
        let mut p = LibProc;
        let me = std::process::id();
        assert!(p.pids().unwrap().contains(&me));
        let id = p.identity(me).unwrap();
        assert!(id.start_us > 0);
        assert!(id.path.starts_with('/'));
        let d = p.details(me).unwrap();
        assert!(!d.argv.is_empty());
        assert_eq!(
            d.cwd.as_deref().map(std::path::Path::new),
            std::env::current_dir().ok().as_deref()
        );
        assert!(p.identity(u32::MAX).is_none());
    }
}
