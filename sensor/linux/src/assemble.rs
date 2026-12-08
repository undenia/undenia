// SPDX-License-Identifier: Apache-2.0

//! From ring buffer records to capture observations.
//!
//! Exec arguments arrive at syscall entry and the exec itself at
//! `sched_process_exec`; the assembler joins them by thread id. It also
//! decides which new processes must be tracked in the kernel (agent roots
//! matched by the rules), so that their file and network activity is
//! captured from then on.

use std::collections::{HashMap, VecDeque};

use undenia_sensor_core::model::{
    Capture, ExecInfo, FileAction, FileOp, NetConnect, NetProto, SignalSent,
};
use undenia_sensor_core::rules::RuleSet;
use undenia_sensor_ebpf_common::file_op;

use crate::decode::Record;
use crate::procfs::ProcInfo;

/// Maximum pending exec argument sets (failed execs leave theirs behind).
pub const MAX_PENDING_ARGS: usize = 4096;
/// Maximum remembered fork parents.
pub const MAX_PARENTS: usize = 65_536;
const AT_FDCWD: i32 = -100;
const O_WRONLY: u32 = 0o1;
const O_RDWR: u32 = 0o2;
const O_CREAT: u32 = 0o100;
const O_TRUNC: u32 = 0o1000;

/// Result of one record.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Output {
    /// Observation for the pipeline.
    pub capture: Option<Capture>,
    /// Process to add to the kernel's tracked set.
    pub track: Option<u32>,
}

/// Joins records into observations.
pub struct Assembler<P: ProcInfo> {
    pending: HashMap<u32, (Vec<String>, bool)>,
    /// Parents learned from fork records (race-free, unlike `/proc`, for
    /// short-lived processes).
    parents: HashMap<u32, u32>,
    parent_order: VecDeque<u32>,
    order: VecDeque<u32>,
    rules: RuleSet,
    procfs: P,
    need_cgroup: bool,
}

impl<P: ProcInfo> std::fmt::Debug for Assembler<P> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Assembler")
            .field("pending", &self.pending.len())
            .finish_non_exhaustive()
    }
}

/// Classifies `open` flags.
pub fn open_action(flags: u32) -> FileAction {
    if flags & (O_WRONLY | O_RDWR | O_CREAT | O_TRUNC) != 0 {
        FileAction::Write
    } else {
        FileAction::Open
    }
}

fn join(cwd: Option<&str>, path: &str, dfd: i32) -> String {
    if path.starts_with('/') || dfd != AT_FDCWD {
        return path.to_owned();
    }
    match cwd {
        Some(c) => format!("{}/{}", c.trim_end_matches('/'), path),
        None => path.to_owned(),
    }
}

impl<P: ProcInfo> Assembler<P> {
    /// Creates an assembler.
    pub fn new(rules: RuleSet, procfs: P) -> Self {
        let need_cgroup = rules.needs_cgroup();
        Self {
            pending: HashMap::new(),
            order: VecDeque::new(),
            parents: HashMap::new(),
            parent_order: VecDeque::new(),
            rules,
            procfs,
            need_cgroup,
        }
    }

    /// Pending argument sets (diagnostics).
    pub fn pending(&self) -> usize {
        self.pending.len()
    }

    /// Handles one record.
    pub fn on_record(&mut self, r: Record) -> Output {
        match r {
            Record::ExecArgs {
                hdr,
                argv,
                truncated,
            } => {
                if self.pending.insert(hdr.tid, (argv, truncated)).is_none() {
                    self.order.push_back(hdr.tid);
                }
                while self.pending.len() > MAX_PENDING_ARGS {
                    match self.order.pop_front() {
                        Some(t) => {
                            self.pending.remove(&t);
                        }
                        None => break,
                    }
                }
                Output::default()
            }
            Record::Exec {
                hdr,
                old_pid,
                filename,
            } => {
                let (argv, argv_truncated) = match self.pending.remove(&old_pid) {
                    Some(a) => {
                        self.order.retain(|&t| t != old_pid);
                        a
                    }
                    None => (vec![filename.clone()], false),
                };
                let pid = hdr.pid;
                let info = ExecInfo {
                    pid,
                    ppid: self
                        .parents
                        .get(&pid)
                        .copied()
                        .or_else(|| self.procfs.ppid(pid)),
                    uid: hdr.uid,
                    path: filename,
                    argv,
                    argv_truncated,
                    cwd: self.procfs.cwd(pid),
                    cgroup: if self.need_cgroup {
                        self.procfs.cgroup(pid)
                    } else {
                        None
                    },
                    preexisting: false,
                };
                let track = self.rules.find(&info).map(|_| pid);
                Output {
                    capture: Some(Capture::Exec(info)),
                    track,
                }
            }
            Record::Fork { hdr, child } => {
                if self.parents.insert(child, hdr.pid).is_none() {
                    self.parent_order.push_back(child);
                }
                while self.parents.len() > MAX_PARENTS {
                    match self.parent_order.pop_front() {
                        Some(c) => {
                            self.parents.remove(&c);
                        }
                        None => break,
                    }
                }
                Output {
                    capture: Some(Capture::Fork {
                        parent_pid: hdr.pid,
                        child_pid: child,
                    }),
                    track: None,
                }
            }
            Record::Exit { hdr, code, thread } => {
                // A reused pid must not inherit a stale parent.
                self.parents.remove(&hdr.tid);
                Output {
                    capture: Some(if thread {
                        Capture::ThreadExit { tid: hdr.tid }
                    } else {
                        Capture::Exit { pid: hdr.pid, code }
                    }),
                    track: None,
                }
            }
            Record::File {
                hdr,
                op,
                flags,
                dfd,
                path,
                path2,
            } => {
                let relative =
                    !path.starts_with('/') || path2.as_deref().is_some_and(|p| !p.starts_with('/'));
                let cwd = if relative && dfd == AT_FDCWD {
                    self.procfs.cwd(hdr.pid)
                } else {
                    None
                };
                let action = match op {
                    file_op::OPEN => open_action(flags),
                    file_op::UNLINK => FileAction::Delete,
                    _ => FileAction::Rename {
                        new_path: join(cwd.as_deref(), &path2.unwrap_or_default(), dfd),
                    },
                };
                Output {
                    capture: Some(Capture::File(FileOp {
                        pid: hdr.pid,
                        action,
                        path: join(cwd.as_deref(), &path, dfd),
                    })),
                    track: None,
                }
            }
            Record::Connect { hdr, ip, port } => Output {
                capture: Some(Capture::Net(NetConnect {
                    pid: hdr.pid,
                    proto: NetProto::Tcp,
                    dst_ip: ip,
                    dst_port: port,
                    dst_host: None,
                })),
                track: None,
            },
            Record::Signal { hdr, target, sig } => Output {
                capture: Some(Capture::Signal(SignalSent {
                    sender_pid: hdr.pid,
                    target_pid: target,
                    signal: sig,
                })),
                track: None,
            },
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::decode::{decode, encode};

    struct FakeProc;
    impl ProcInfo for FakeProc {
        fn ppid(&self, pid: u32) -> Option<u32> {
            Some(pid - 1)
        }
        fn cgroup(&self, _: u32) -> Option<String> {
            Some("/agents.slice".into())
        }
        fn cwd(&self, _: u32) -> Option<String> {
            Some("/work".into())
        }
    }

    fn asm() -> Assembler<FakeProc> {
        Assembler::new(RuleSet::with_builtin(vec![], true).unwrap(), FakeProc)
    }

    fn feed(a: &mut Assembler<FakeProc>, b: Vec<u8>) -> Output {
        a.on_record(decode(&b).unwrap())
    }

    #[test]
    fn exec_joins_args_and_tracks_agents() {
        let mut a = asm();
        assert_eq!(
            feed(&mut a, encode::exec_args(50, 1000, &["claude", "-p", "go"])),
            Output::default()
        );
        let o = feed(&mut a, encode::exec(50, 50, 1000, "/usr/local/bin/claude"));
        assert_eq!(o.track, Some(50));
        match o.capture {
            Some(Capture::Exec(e)) => {
                assert_eq!(e.argv, ["claude", "-p", "go"]);
                assert_eq!(e.ppid, Some(49));
                assert_eq!(e.cwd.as_deref(), Some("/work"));
                assert_eq!(e.uid, 1000);
            }
            c => panic!("{c:?}"),
        }
        assert_eq!(a.pending(), 0);
        // Not an agent: no tracking; missing args fall back to the path.
        let o = feed(&mut a, encode::exec(60, 60, 0, "/bin/ls"));
        assert_eq!(o.track, None);
        assert!(matches!(o.capture, Some(Capture::Exec(ref e)) if e.argv == ["/bin/ls"]));
    }

    #[test]
    fn exec_from_thread_matches_old_pid() {
        let mut a = asm();
        let mut args = encode::exec_args(70, 0, &["codex"]);
        // tid 71 calls execve; after exec the process is 70.
        args[8..12].copy_from_slice(&71u32.to_le_bytes());
        feed(&mut a, args);
        let o = feed(&mut a, encode::exec(70, 71, 0, "/usr/bin/codex"));
        assert_eq!(o.track, Some(70));
    }

    #[test]
    fn pending_is_bounded() {
        let mut a = asm();
        for t in 0..(MAX_PENDING_ARGS as u32 + 100) {
            let mut b = encode::exec_args(t, 0, &["x"]);
            b[8..12].copy_from_slice(&t.to_le_bytes());
            feed(&mut a, b);
        }
        assert_eq!(a.pending(), MAX_PENDING_ARGS);
    }

    #[test]
    fn files_and_net() {
        let mut a = asm();
        let o = feed(
            &mut a,
            encode::file(5, file_op::OPEN, 0o101, -100, "out.txt", ""),
        );
        assert_eq!(
            o.capture,
            Some(Capture::File(FileOp {
                pid: 5,
                action: FileAction::Write,
                path: "/work/out.txt".into()
            }))
        );
        let o = feed(&mut a, encode::file(5, file_op::OPEN, 0, 3, "rel", ""));
        assert!(
            matches!(o.capture, Some(Capture::File(FileOp { action: FileAction::Open, ref path, .. })) if path == "rel")
        );
        let o = feed(&mut a, encode::file(5, file_op::RENAME, 0, -100, "/a", "b"));
        assert!(
            matches!(o.capture, Some(Capture::File(FileOp { action: FileAction::Rename { ref new_path }, .. })) if new_path == "/work/b")
        );
        let o = feed(&mut a, encode::file(5, file_op::UNLINK, 0, -100, "/a", ""));
        assert!(matches!(
            o.capture,
            Some(Capture::File(FileOp {
                action: FileAction::Delete,
                ..
            }))
        ));
        let o = feed(&mut a, encode::connect(5, "10.0.0.1".parse().unwrap(), 22));
        assert!(matches!(
            o.capture,
            Some(Capture::Net(NetConnect { dst_port: 22, .. }))
        ));
        // Parent from the fork record wins over /proc.
        feed(&mut a, encode::fork(40, 41));
        let o = feed(&mut a, encode::exec(41, 41, 0, "/bin/true"));
        assert!(matches!(o.capture, Some(Capture::Exec(ref e)) if e.ppid == Some(40)));
        let o = feed(&mut a, encode::exit(5, 6, None));
        assert_eq!(o.capture, Some(Capture::ThreadExit { tid: 6 }));
        let o = feed(&mut a, encode::exit(5, 5, Some(3)));
        assert_eq!(
            o.capture,
            Some(Capture::Exit {
                pid: 5,
                code: Some(3)
            })
        );
        let o = feed(&mut a, encode::signal(5, 9, 9));
        assert!(matches!(
            o.capture,
            Some(Capture::Signal(SignalSent {
                sender_pid: 5,
                target_pid: 9,
                signal: 9
            }))
        ));
    }
}
