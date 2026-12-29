// SPDX-License-Identifier: Apache-2.0

//! Decoding of ring buffer records.
//!
//! Records come from our own eBPF programs, but the decoder still treats them
//! as untrusted bytes: every length is checked, strings are bounded by their
//! buffers, and anything malformed is rejected instead of panicking. No
//! `unsafe` transmutation is used; fields are read at offsets that the tests
//! check against the `#[repr(C)]` definitions in `undenia-sensor-ebpf-common`.

use std::net::{IpAddr, Ipv4Addr, Ipv6Addr};

use undenia_sensor_ebpf_common::{self as c, file_op, kind};

/// Header size.
pub const HEADER_LEN: usize = 24;

/// A decoded record.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Record {
    /// `execve` arguments.
    ExecArgs {
        /// Header.
        hdr: c::Header,
        /// Arguments (lossy UTF-8).
        argv: Vec<String>,
        /// More arguments than captured.
        truncated: bool,
    },
    /// Successful exec.
    Exec {
        /// Header.
        hdr: c::Header,
        /// Thread that called exec.
        old_pid: u32,
        /// Executed path.
        filename: String,
    },
    /// Fork of a tracked or observed process.
    Fork {
        /// Header (pid: parent).
        hdr: c::Header,
        /// Child task id.
        child: u32,
    },
    /// Exit of a tracked or observed task.
    Exit {
        /// Header.
        hdr: c::Header,
        /// Exit code, when known.
        code: Option<i32>,
        /// A thread, not a process.
        thread: bool,
    },
    /// File operation.
    File {
        /// Header.
        hdr: c::Header,
        /// Operation ([`file_op`]).
        op: u32,
        /// Open flags.
        flags: u32,
        /// Directory descriptor.
        dfd: i32,
        /// Path.
        path: String,
        /// Rename destination.
        path2: Option<String>,
    },
    /// TCP connection attempt.
    Connect {
        /// Header.
        hdr: c::Header,
        /// Destination address.
        ip: IpAddr,
        /// Destination port.
        port: u16,
    },
    /// Signal to the sensor.
    Signal {
        /// Header (pid: sender).
        hdr: c::Header,
        /// Target.
        target: u32,
        /// Signal number.
        sig: i32,
    },
}

/// Why a record was rejected.
#[derive(Clone, Debug, PartialEq, Eq, thiserror::Error)]
pub enum DecodeError {
    /// Shorter than its kind requires.
    #[error("record too short for kind {0}")]
    TooShort(u32),
    /// Unknown kind.
    #[error("unknown record kind {0}")]
    UnknownKind(u32),
    /// Inconsistent field.
    #[error("invalid field {0}")]
    Invalid(&'static str),
}

fn u16_at(b: &[u8], o: usize) -> u16 {
    u16::from_le_bytes([b[o], b[o + 1]])
}

fn u32_at(b: &[u8], o: usize) -> u32 {
    u32::from_le_bytes([b[o], b[o + 1], b[o + 2], b[o + 3]])
}

fn i32_at(b: &[u8], o: usize) -> i32 {
    u32_at(b, o) as i32
}

fn u64_at(b: &[u8], o: usize) -> u64 {
    let mut a = [0u8; 8];
    a.copy_from_slice(&b[o..o + 8]);
    u64::from_le_bytes(a)
}

/// Bytes `[o, o + len)` of a fixed buffer `[o, o + cap)` as a string; `len`
/// is clamped to the buffer and to the first NUL.
fn str_at(b: &[u8], o: usize, cap: usize, len: usize) -> String {
    let buf = &b[o..o + cap];
    let len = len.min(cap);
    let s = &buf[..len];
    let s = match s.iter().position(|&x| x == 0) {
        Some(n) => &s[..n],
        None => s,
    };
    String::from_utf8_lossy(s).into_owned()
}

fn header(b: &[u8]) -> c::Header {
    c::Header {
        kind: u32_at(b, 0),
        pid: u32_at(b, 4),
        tid: u32_at(b, 8),
        uid: u32_at(b, 12),
        ktime_ns: u64_at(b, 16),
    }
}

// Offsets (checked against the C layout in tests).
mod off {
    use super::HEADER_LEN as H;
    use undenia_sensor_ebpf_common::{ARG_LEN, MAX_ARGS, PATH_LEN};

    pub const ARGS_ARGC: usize = H;
    pub const ARGS_FLAGS: usize = H + 4;
    pub const ARGS_LENS: usize = H + 8;
    pub const ARGS_ARGS: usize = ARGS_LENS + 2 * MAX_ARGS;
    pub const ARGS_SIZE: usize = ARGS_ARGS + ARG_LEN * MAX_ARGS;

    pub const EXEC_OLD_PID: usize = H;
    pub const EXEC_LEN: usize = H + 4;
    pub const EXEC_NAME: usize = H + 8;
    pub const EXEC_SIZE: usize = EXEC_NAME + PATH_LEN;

    pub const FORK_CHILD: usize = H;
    pub const FORK_SIZE: usize = H + 8;

    pub const EXIT_CODE: usize = H;
    pub const EXIT_FLAGS: usize = H + 4;
    pub const EXIT_SIZE: usize = H + 8;

    pub const FILE_OP: usize = H;
    pub const FILE_FLAGS: usize = H + 4;
    pub const FILE_DFD: usize = H + 8;
    pub const FILE_LEN: usize = H + 12;
    pub const FILE_LEN2: usize = H + 16;
    pub const FILE_PATH: usize = H + 24;
    pub const FILE_PATH2: usize = FILE_PATH + PATH_LEN;
    pub const FILE_SIZE: usize = FILE_PATH2 + PATH_LEN;

    pub const CONN_FAMILY: usize = H;
    pub const CONN_PROTO: usize = H + 2;
    pub const CONN_DPORT: usize = H + 4;
    pub const CONN_DADDR: usize = H + 8;
    pub const CONN_SIZE: usize = CONN_DADDR + 16;

    pub const SIG_TARGET: usize = H;
    pub const SIG_SIG: usize = H + 4;
    pub const SIG_RESULT: usize = H + 8;
    pub const SIG_SIZE: usize = H + 16;
}

/// Decodes one ring buffer record.
pub fn decode(b: &[u8]) -> Result<Record, DecodeError> {
    if b.len() < HEADER_LEN {
        return Err(DecodeError::TooShort(0));
    }
    let hdr = header(b);
    let kind = hdr.kind & !c::PROVISIONAL;
    let need = |n: usize| {
        if b.len() < n {
            Err(DecodeError::TooShort(kind))
        } else {
            Ok(())
        }
    };
    match kind {
        kind::EXEC_ARGS => {
            need(off::ARGS_SIZE)?;
            let argc = (u32_at(b, off::ARGS_ARGC) as usize).min(c::MAX_ARGS);
            let flags = u32_at(b, off::ARGS_FLAGS);
            let argv = (0..argc)
                .map(|i| {
                    let len = u16_at(b, off::ARGS_LENS + 2 * i) as usize;
                    str_at(b, off::ARGS_ARGS + c::ARG_LEN * i, c::ARG_LEN, len)
                })
                .collect();
            Ok(Record::ExecArgs {
                hdr,
                argv,
                truncated: flags & c::ARGS_TRUNCATED != 0,
            })
        }
        kind::EXEC => {
            need(off::EXEC_SIZE)?;
            let len = u32_at(b, off::EXEC_LEN) as usize;
            Ok(Record::Exec {
                hdr,
                old_pid: u32_at(b, off::EXEC_OLD_PID),
                filename: str_at(b, off::EXEC_NAME, c::PATH_LEN, len),
            })
        }
        kind::FORK => {
            need(off::FORK_SIZE)?;
            Ok(Record::Fork {
                hdr,
                child: u32_at(b, off::FORK_CHILD),
            })
        }
        kind::EXIT => {
            need(off::EXIT_SIZE)?;
            let flags = u32_at(b, off::EXIT_FLAGS);
            Ok(Record::Exit {
                hdr,
                code: (flags & c::EXIT_HAS_CODE != 0).then(|| i32_at(b, off::EXIT_CODE)),
                thread: flags & c::EXIT_THREAD != 0,
            })
        }
        kind::FILE => {
            need(off::FILE_SIZE)?;
            let op = u32_at(b, off::FILE_OP);
            if !matches!(op, file_op::OPEN | file_op::UNLINK | file_op::RENAME) {
                return Err(DecodeError::Invalid("file op"));
            }
            let path = str_at(
                b,
                off::FILE_PATH,
                c::PATH_LEN,
                u32_at(b, off::FILE_LEN) as usize,
            );
            let path2 = (op == file_op::RENAME).then(|| {
                str_at(
                    b,
                    off::FILE_PATH2,
                    c::PATH_LEN,
                    u32_at(b, off::FILE_LEN2) as usize,
                )
            });
            Ok(Record::File {
                hdr,
                op,
                flags: u32_at(b, off::FILE_FLAGS),
                dfd: i32_at(b, off::FILE_DFD),
                path,
                path2,
            })
        }
        kind::CONNECT => {
            need(off::CONN_SIZE)?;
            let family = u16_at(b, off::CONN_FAMILY);
            let a = &b[off::CONN_DADDR..off::CONN_DADDR + 16];
            let ip = match family {
                2 => IpAddr::V4(Ipv4Addr::new(a[0], a[1], a[2], a[3])),
                10 => {
                    let mut x = [0u8; 16];
                    x.copy_from_slice(a);
                    IpAddr::V6(Ipv6Addr::from(x))
                }
                _ => return Err(DecodeError::Invalid("address family")),
            };
            let _proto = u16_at(b, off::CONN_PROTO);
            Ok(Record::Connect {
                hdr,
                ip,
                port: u16_at(b, off::CONN_DPORT),
            })
        }
        kind::SIGNAL => {
            need(off::SIG_SIZE)?;
            let _result = i32_at(b, off::SIG_RESULT);
            Ok(Record::Signal {
                hdr,
                target: u32_at(b, off::SIG_TARGET),
                sig: i32_at(b, off::SIG_SIG),
            })
        }
        k => Err(DecodeError::UnknownKind(k)),
    }
}

/// Encoders used by tests and by the simulated source: they produce exactly
/// what the eBPF programs write.
pub mod encode {
    use super::*;

    fn hdr(out: &mut Vec<u8>, h: &c::Header) {
        out.extend_from_slice(&h.kind.to_le_bytes());
        out.extend_from_slice(&h.pid.to_le_bytes());
        out.extend_from_slice(&h.tid.to_le_bytes());
        out.extend_from_slice(&h.uid.to_le_bytes());
        out.extend_from_slice(&h.ktime_ns.to_le_bytes());
    }

    fn fixed(out: &mut Vec<u8>, s: &[u8], cap: usize) -> usize {
        let n = s.len().min(cap - 1);
        out.extend_from_slice(&s[..n]);
        out.resize(out.len() + cap - n, 0);
        n
    }

    /// Header with the given kind and ids.
    pub fn header(kind: u32, pid: u32, tid: u32, uid: u32) -> c::Header {
        c::Header {
            kind,
            pid,
            tid,
            uid,
            ktime_ns: 1,
        }
    }

    /// An `ExecArgs` record.
    pub fn exec_args(pid: u32, uid: u32, argv: &[&str]) -> Vec<u8> {
        let mut o = Vec::with_capacity(off::ARGS_SIZE);
        hdr(&mut o, &header(kind::EXEC_ARGS, pid, pid, uid));
        let n = argv.len().min(c::MAX_ARGS);
        o.extend_from_slice(&(n as u32).to_le_bytes());
        o.extend_from_slice(&u32::from(argv.len() > c::MAX_ARGS).to_le_bytes());
        let mut lens = [0u16; c::MAX_ARGS];
        let mut bufs = Vec::new();
        for (i, a) in argv.iter().take(n).enumerate() {
            let mut tmp = Vec::new();
            lens[i] = fixed(&mut tmp, a.as_bytes(), c::ARG_LEN) as u16;
            bufs.push(tmp);
        }
        for l in lens {
            o.extend_from_slice(&l.to_le_bytes());
        }
        for i in 0..c::MAX_ARGS {
            match bufs.get(i) {
                Some(b) => o.extend_from_slice(b),
                None => o.resize(o.len() + c::ARG_LEN, 0),
            }
        }
        o
    }

    /// The same record, of a process under observation since `start`.
    pub fn provisional(mut record: Vec<u8>, start: u64) -> Vec<u8> {
        let kind = u32_at(&record, 0) | c::PROVISIONAL;
        record[..4].copy_from_slice(&kind.to_le_bytes());
        record[16..24].copy_from_slice(&start.to_le_bytes());
        record
    }

    /// An `Exec` record.
    pub fn exec(pid: u32, old_pid: u32, uid: u32, filename: &str) -> Vec<u8> {
        let mut o = Vec::new();
        hdr(&mut o, &header(kind::EXEC, pid, pid, uid));
        o.extend_from_slice(&old_pid.to_le_bytes());
        let mut tmp = Vec::new();
        let n = fixed(&mut tmp, filename.as_bytes(), c::PATH_LEN);
        o.extend_from_slice(&(n as u32).to_le_bytes());
        o.extend_from_slice(&tmp);
        o
    }

    /// A `Fork` record.
    pub fn fork(parent: u32, child: u32) -> Vec<u8> {
        let mut o = Vec::new();
        hdr(&mut o, &header(kind::FORK, parent, parent, 0));
        o.extend_from_slice(&child.to_le_bytes());
        o.extend_from_slice(&0u32.to_le_bytes());
        o
    }

    /// An `Exit` record.
    pub fn exit(pid: u32, tid: u32, code: Option<i32>) -> Vec<u8> {
        let mut o = Vec::new();
        hdr(&mut o, &header(kind::EXIT, pid, tid, 0));
        o.extend_from_slice(&code.unwrap_or(0).to_le_bytes());
        let mut flags = 0u32;
        if code.is_some() {
            flags |= c::EXIT_HAS_CODE;
        }
        if pid != tid {
            flags |= c::EXIT_THREAD;
        }
        o.extend_from_slice(&flags.to_le_bytes());
        o
    }

    /// A `File` record.
    pub fn file(pid: u32, op: u32, flags: u32, dfd: i32, path: &str, path2: &str) -> Vec<u8> {
        let mut o = Vec::new();
        hdr(&mut o, &header(kind::FILE, pid, pid, 0));
        let (mut p1, mut p2) = (Vec::new(), Vec::new());
        let n1 = fixed(&mut p1, path.as_bytes(), c::PATH_LEN);
        let n2 = fixed(&mut p2, path2.as_bytes(), c::PATH_LEN);
        for v in [op, flags, dfd as u32, n1 as u32, n2 as u32, 0] {
            o.extend_from_slice(&v.to_le_bytes());
        }
        o.extend_from_slice(&p1);
        o.extend_from_slice(&p2);
        o
    }

    /// A `Connect` record.
    pub fn connect(pid: u32, ip: IpAddr, port: u16) -> Vec<u8> {
        let mut o = Vec::new();
        hdr(&mut o, &header(kind::CONNECT, pid, pid, 0));
        let (family, addr) = match ip {
            IpAddr::V4(a) => {
                let mut x = [0u8; 16];
                x[..4].copy_from_slice(&a.octets());
                (2u16, x)
            }
            IpAddr::V6(a) => (10u16, a.octets()),
        };
        o.extend_from_slice(&family.to_le_bytes());
        o.extend_from_slice(&6u16.to_le_bytes());
        o.extend_from_slice(&port.to_le_bytes());
        o.extend_from_slice(&0u16.to_le_bytes());
        o.extend_from_slice(&addr);
        o
    }

    /// A `Signal` record.
    pub fn signal(sender: u32, target: u32, sig: i32) -> Vec<u8> {
        let mut o = Vec::new();
        hdr(&mut o, &header(kind::SIGNAL, sender, sender, 0));
        for v in [target as i32, sig, 0, 0] {
            o.extend_from_slice(&v.to_le_bytes());
        }
        o
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use core::mem::{offset_of, size_of};
    use proptest::prelude::*;

    #[test]
    fn offsets_match_c_layout() {
        assert_eq!(size_of::<c::Header>(), HEADER_LEN);
        assert_eq!(offset_of!(c::ExecArgs, argc), off::ARGS_ARGC);
        assert_eq!(offset_of!(c::ExecArgs, flags), off::ARGS_FLAGS);
        assert_eq!(offset_of!(c::ExecArgs, lens), off::ARGS_LENS);
        assert_eq!(offset_of!(c::ExecArgs, args), off::ARGS_ARGS);
        assert_eq!(size_of::<c::ExecArgs>(), off::ARGS_SIZE);
        assert_eq!(offset_of!(c::Exec, old_pid), off::EXEC_OLD_PID);
        assert_eq!(offset_of!(c::Exec, filename_len), off::EXEC_LEN);
        assert_eq!(offset_of!(c::Exec, filename), off::EXEC_NAME);
        assert_eq!(size_of::<c::Exec>(), off::EXEC_SIZE);
        assert_eq!(offset_of!(c::Fork, child), off::FORK_CHILD);
        assert_eq!(size_of::<c::Fork>(), off::FORK_SIZE);
        assert_eq!(offset_of!(c::Exit, code), off::EXIT_CODE);
        assert_eq!(offset_of!(c::Exit, flags), off::EXIT_FLAGS);
        assert_eq!(size_of::<c::Exit>(), off::EXIT_SIZE);
        assert_eq!(offset_of!(c::File, op), off::FILE_OP);
        assert_eq!(offset_of!(c::File, flags), off::FILE_FLAGS);
        assert_eq!(offset_of!(c::File, dfd), off::FILE_DFD);
        assert_eq!(offset_of!(c::File, path_len), off::FILE_LEN);
        assert_eq!(offset_of!(c::File, path2_len), off::FILE_LEN2);
        assert_eq!(offset_of!(c::File, path), off::FILE_PATH);
        assert_eq!(offset_of!(c::File, path2), off::FILE_PATH2);
        assert_eq!(size_of::<c::File>(), off::FILE_SIZE);
        assert_eq!(offset_of!(c::Connect, family), off::CONN_FAMILY);
        assert_eq!(offset_of!(c::Connect, proto), off::CONN_PROTO);
        assert_eq!(offset_of!(c::Connect, dport), off::CONN_DPORT);
        assert_eq!(offset_of!(c::Connect, daddr), off::CONN_DADDR);
        assert_eq!(size_of::<c::Connect>(), off::CONN_SIZE);
        assert_eq!(offset_of!(c::Signal, target), off::SIG_TARGET);
        assert_eq!(offset_of!(c::Signal, sig), off::SIG_SIG);
        assert_eq!(offset_of!(c::Signal, result), off::SIG_RESULT);
        assert_eq!(size_of::<c::Signal>(), off::SIG_SIZE);
    }

    #[test]
    fn roundtrips() {
        match decode(&encode::exec_args(
            7,
            1000,
            &["claude", "-p", "hello world"],
        ))
        .unwrap()
        {
            Record::ExecArgs {
                hdr,
                argv,
                truncated,
            } => {
                assert_eq!(hdr.pid, 7);
                assert_eq!(hdr.uid, 1000);
                assert_eq!(argv, ["claude", "-p", "hello world"]);
                assert!(!truncated);
            }
            r => panic!("{r:?}"),
        }
        let many: Vec<String> = (0..20).map(|i| i.to_string()).collect();
        let many: Vec<&str> = many.iter().map(String::as_str).collect();
        match decode(&encode::exec_args(7, 0, &many)).unwrap() {
            Record::ExecArgs {
                argv, truncated, ..
            } => {
                assert_eq!(argv.len(), c::MAX_ARGS);
                assert!(truncated);
            }
            r => panic!("{r:?}"),
        }
        assert_eq!(
            decode(&encode::exec(8, 9, 0, "/usr/bin/claude")).unwrap(),
            Record::Exec {
                hdr: encode::header(kind::EXEC, 8, 8, 0),
                old_pid: 9,
                filename: "/usr/bin/claude".into()
            }
        );
        assert!(matches!(
            decode(&encode::fork(1, 2)).unwrap(),
            Record::Fork { child: 2, .. }
        ));
        assert!(matches!(
            decode(&encode::exit(3, 3, Some(1))).unwrap(),
            Record::Exit {
                code: Some(1),
                thread: false,
                ..
            }
        ));
        assert!(matches!(
            decode(&encode::exit(3, 4, None)).unwrap(),
            Record::Exit {
                code: None,
                thread: true,
                ..
            }
        ));
        match decode(&encode::file(5, file_op::RENAME, 0, -100, "a", "b")).unwrap() {
            Record::File {
                path, path2, dfd, ..
            } => {
                assert_eq!(path, "a");
                assert_eq!(path2.as_deref(), Some("b"));
                assert_eq!(dfd, -100);
            }
            r => panic!("{r:?}"),
        }
        let ip6: IpAddr = "2001:db8::1".parse().unwrap();
        assert!(
            matches!(decode(&encode::connect(5, ip6, 443)).unwrap(), Record::Connect { ip, port: 443, .. } if ip == ip6)
        );
        assert!(matches!(
            decode(&encode::signal(5, 6, 15)).unwrap(),
            Record::Signal {
                target: 6,
                sig: 15,
                ..
            }
        ));
    }

    #[test]
    fn rejects_malformed() {
        assert!(decode(&[]).is_err());
        let mut e = encode::exec(1, 1, 0, "/x");
        e.truncate(e.len() - 1);
        assert_eq!(decode(&e), Err(DecodeError::TooShort(kind::EXEC)));
        let mut f = encode::file(1, 99, 0, 0, "a", "");
        assert_eq!(decode(&f), Err(DecodeError::Invalid("file op")));
        f[0] = 200;
        assert_eq!(decode(&f), Err(DecodeError::UnknownKind(200)));
        let mut c = encode::connect(1, "1.2.3.4".parse().unwrap(), 1);
        c[HEADER_LEN] = 7;
        assert_eq!(decode(&c), Err(DecodeError::Invalid("address family")));
    }

    #[test]
    fn lengths_are_clamped() {
        let mut e = encode::exec(1, 1, 0, "/bin/sh");
        // Claim a huge length: clamped to the buffer, cut at the NUL.
        e[off::EXEC_LEN..off::EXEC_LEN + 4].copy_from_slice(&u32::MAX.to_le_bytes());
        match decode(&e).unwrap() {
            Record::Exec { filename, .. } => assert_eq!(filename, "/bin/sh"),
            r => panic!("{r:?}"),
        }
    }

    proptest! {
        #[test]
        fn never_panics(bytes in proptest::collection::vec(any::<u8>(), 0..3000), k in 0u32..9) {
            let mut b = bytes;
            if b.len() >= 4 {
                b[..4].copy_from_slice(&k.to_le_bytes());
            }
            let _ = decode(&b);
        }

        #[test]
        fn exec_args_roundtrip(args in proptest::collection::vec("[ -~]{0,200}", 0..20)) {
            let refs: Vec<&str> = args.iter().map(String::as_str).collect();
            match decode(&encode::exec_args(1, 0, &refs)).unwrap() {
                Record::ExecArgs { argv, truncated, .. } => {
                    prop_assert_eq!(truncated, args.len() > c::MAX_ARGS);
                    for (a, b) in argv.iter().zip(&args) {
                        let n = b.len().min(c::ARG_LEN - 1);
                        prop_assert_eq!(a.as_str(), &b[..n]);
                    }
                }
                _ => prop_assert!(false),
            }
        }
    }
}
