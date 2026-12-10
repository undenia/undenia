// SPDX-License-Identifier: Apache-2.0

//! User-space capture on macOS, without any restricted entitlement.
//!
//! Sources (the choice is recorded in the handbook ADR 0026):
//!
//! | Source | Gives | Limits |
//! | --- | --- | --- |
//! | libproc `proc_listallpids` + `PROC_PIDTBSDINFO` + `proc_pidpath`, sampled every `poll_interval_ms` | process starts (`process.exec`) and ends (`process.exit`) | a process that starts and ends between two samples is never seen; a child whose parent ended first is reparented to launchd and loses its attribution |
//! | `sysctl(KERN_PROCARGS2)`, `PROC_PIDVNODEPATHINFO` | arguments and working directory | root is needed for processes of other users |
//! | kqueue `EVFILT_PROC` (`NOTE_EXIT`, `NOTE_EXITSTATUS`, `NOTE_FORK`, `NOTE_EXEC`) on agent processes | exit status at once; a fork or exec triggers an immediate sample | only for processes already seen |
//! | libproc `PROC_PIDLISTFDS` + `PROC_PIDFDVNODEPATHINFO` / `PROC_PIDFDSOCKETINFO` on agent processes | files open (`file.open`, `file.write` when opened for writing) and connected sockets (`net.connect`) | a file or connection opened and closed between two samples is missed; deletes and renames are not seen |
//! | FSEvents on the working directories of agent sessions | a change triggers an immediate sample of agent descriptors | FSEvents carries no process id: it never produces an event by itself |
//!
//! Every event captured this way carries `"completeness": "best_effort"`
//! (SPEC §6), set by the core pipeline for the `userspace` capture mode.
//!
//! The logic ([`Scanner`], [`run`]) is written against the
//! [`ProcessSource`], [`ProcWatcher`] and [`FsTrigger`] traits and tested on
//! every platform; the macOS implementations are in `crate::macos`.

use std::collections::{BTreeSet, HashMap, HashSet};
use std::net::SocketAddr;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

use undenia_sensor_core::model::{
    Capture, ExecInfo, FileAction, FileOp, NetConnect, NetProto, Observed,
};
use undenia_sensor_core::rules::RuleSet;
use undenia_sensor_core::undenia_format::Timestamp;

use crate::observation::{Prefilter, MAX_ARGS, MAX_ARGV_BYTES, MAX_PATH_BYTES};

/// Identity of a running process, read at every sample.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ProcIdentity {
    /// Parent process id.
    pub ppid: u32,
    /// Real user id.
    pub uid: u32,
    /// Start time, microseconds since the Unix epoch (with the pid, it
    /// identifies a process: pids are reused).
    pub start_us: u64,
    /// Executable path (changes on exec).
    pub path: String,
}

/// Details read once per exec.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct ProcDetails {
    /// Arguments, `argv[0]` included.
    pub argv: Vec<String>,
    /// The arguments were cut.
    pub argv_truncated: bool,
    /// Working directory.
    pub cwd: Option<String>,
}

/// An open descriptor of a process.
#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub enum Descriptor {
    /// A file (vnode).
    File {
        /// Descriptor number.
        fd: i32,
        /// Path.
        path: String,
        /// Opened for writing.
        write: bool,
    },
    /// A connected TCP or UDP socket.
    Socket {
        /// Descriptor number.
        fd: i32,
        /// `true` for TCP, `false` for UDP.
        tcp: bool,
        /// Remote address.
        dst: SocketAddr,
    },
}

/// Error of a process source.
#[derive(Clone, Debug, PartialEq, Eq, thiserror::Error)]
#[error("process source: {0}")]
pub struct SourceError(pub String);

/// Reads the process table (libproc on macOS).
pub trait ProcessSource {
    /// Every process id.
    fn pids(&mut self) -> Result<Vec<u32>, SourceError>;
    /// Identity of a process; `None` when it is gone or unreadable.
    fn identity(&mut self, pid: u32) -> Option<ProcIdentity>;
    /// Arguments and working directory; `None` when unreadable.
    fn details(&mut self, pid: u32) -> Option<ProcDetails>;
    /// Open files and connected sockets, at most `max`.
    fn descriptors(&mut self, pid: u32, max: usize) -> Vec<Descriptor>;
}

/// A notification about a watched process (kqueue `EVFILT_PROC` on macOS).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ProcNote {
    /// The process ended; `status` is the wait status when known.
    Exit {
        /// Process id.
        pid: u32,
        /// Wait status (`NOTE_EXITSTATUS`).
        status: Option<i32>,
    },
    /// The process forked.
    Fork {
        /// Process id of the parent.
        pid: u32,
    },
    /// The process executed a new program.
    Exec {
        /// Process id.
        pid: u32,
    },
}

/// Watches agent processes for exit, fork and exec.
pub trait ProcWatcher {
    /// Starts watching a process (best effort: it may already be gone).
    fn watch(&mut self, pid: u32);
    /// Waits up to `timeout` for notifications.
    fn wait(&mut self, timeout: Duration) -> Vec<ProcNote>;
}

/// File-system change notifications (FSEvents on macOS).
pub trait FsTrigger {
    /// Directories to watch (replaces the previous set).
    fn set_roots(&mut self, roots: &BTreeSet<String>);
    /// Whether a change happened since the last call.
    fn fired(&mut self) -> bool;
}

impl<T: ProcWatcher + ?Sized> ProcWatcher for Box<T> {
    fn watch(&mut self, pid: u32) {
        (**self).watch(pid);
    }
    fn wait(&mut self, timeout: Duration) -> Vec<ProcNote> {
        (**self).wait(timeout)
    }
}

impl<T: FsTrigger + ?Sized> FsTrigger for Box<T> {
    fn set_roots(&mut self, roots: &BTreeSet<String>) {
        (**self).set_roots(roots);
    }
    fn fired(&mut self) -> bool {
        (**self).fired()
    }
}

/// A watcher that never notifies (polling only).
#[derive(Debug, Default)]
pub struct NoWatcher;

impl ProcWatcher for NoWatcher {
    fn watch(&mut self, _pid: u32) {}
    fn wait(&mut self, timeout: Duration) -> Vec<ProcNote> {
        std::thread::sleep(timeout);
        Vec::new()
    }
}

/// A trigger that never fires.
#[derive(Debug, Default)]
pub struct NoTrigger;

impl FsTrigger for NoTrigger {
    fn set_roots(&mut self, _roots: &BTreeSet<String>) {}
    fn fired(&mut self) -> bool {
        false
    }
}

/// Exit code from a wait status: the code of a normal exit, `None` for a
/// process killed by a signal (as Endpoint Security reports it).
pub fn exit_code(status: i32) -> Option<i32> {
    if status & 0x7f == 0 {
        Some((status >> 8) & 0xff)
    } else {
        None
    }
}

/// Parses a `KERN_PROCARGS2` buffer: `argc` (native-endian `i32`), the
/// executable path, NUL padding, then `argc` NUL-terminated arguments
/// (followed by the environment, which is never read). Bounded by
/// [`MAX_ARGS`] and [`MAX_ARGV_BYTES`].
pub fn parse_procargs2(buf: &[u8]) -> Option<(Vec<String>, bool)> {
    let argc_bytes: [u8; 4] = buf.get(..4)?.try_into().ok()?;
    let argc = usize::try_from(i32::from_ne_bytes(argc_bytes)).ok()?;
    let mut rest = buf.get(4..)?;
    // Executable path.
    let end = rest.iter().position(|&b| b == 0)?;
    rest = &rest[end..];
    // Padding.
    let start = rest.iter().position(|&b| b != 0).unwrap_or(rest.len());
    rest = &rest[start..];
    let mut args = Vec::new();
    let mut total = 0usize;
    let mut truncated = false;
    for _ in 0..argc {
        if rest.is_empty() {
            break;
        }
        if args.len() >= MAX_ARGS || total >= MAX_ARGV_BYTES {
            truncated = true;
            break;
        }
        let n = rest.iter().position(|&b| b == 0).unwrap_or(rest.len());
        let mut a = String::from_utf8_lossy(&rest[..n]).into_owned();
        let room = MAX_ARGV_BYTES - total;
        if a.len() > room {
            truncated = true;
            a = bound(a, room);
        }
        total += a.len();
        args.push(a);
        rest = rest.get(n + 1..).unwrap_or(&[]);
    }
    if args.len() < argc && !truncated {
        truncated = true;
    }
    Some((args, truncated))
}

fn bound(mut s: String, max: usize) -> String {
    if s.len() > max {
        let mut cut = max;
        while !s.is_char_boundary(cut) {
            cut -= 1;
        }
        s.truncate(cut);
    }
    s
}

fn timestamp_us(us: u64) -> Timestamp {
    Timestamp::from_unix_nanos(us.saturating_mul(1000))
        .unwrap_or_else(undenia_sensor_core::ids::now)
}

/// Limits of the scanner.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ScanLimits {
    /// Descriptors read per agent process and sample.
    pub max_descriptors: usize,
    /// Agent processes tracked (as in the core).
    pub max_tracked: usize,
    /// Record read-only opens (`[capture] file_reads`).
    pub file_reads: bool,
}

impl Default for ScanLimits {
    fn default() -> Self {
        Self {
            max_descriptors: 4096,
            max_tracked: undenia_sensor_core::tracker::DEFAULT_MAX_TRACKED,
            file_reads: true,
        }
    }
}

#[derive(Clone, Debug)]
struct Known {
    start_us: u64,
    path: String,
    /// Working directory read at exec (agent processes only).
    cwd: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
enum Key {
    File(i32, String, bool),
    Socket(i32, bool, SocketAddr),
}

/// Turns samples of the process table into observations.
///
/// A mirror of the core's process tracker ([`Prefilter`]) keeps only the
/// processes of agent sessions: execs of other processes are not forwarded
/// (the core would ignore them too), and descriptors are read for agent
/// processes only.
pub struct Scanner {
    known: HashMap<u32, Known>,
    mirror: Prefilter,
    fds: HashMap<u32, HashSet<Key>>,
    /// Processes whose exit kqueue reported: (pid → start time).
    exited: HashMap<u32, u64>,
    first: bool,
    new_tracked: Vec<u32>,
    limits: ScanLimits,
    sensor_pid: u32,
    /// Samples taken.
    pub samples: u64,
}

impl std::fmt::Debug for Scanner {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Scanner")
            .field("known", &self.known.len())
            .field("tracked", &self.mirror.tracked())
            .field("samples", &self.samples)
            .finish_non_exhaustive()
    }
}

impl Scanner {
    /// A scanner with the core's rules.
    pub fn new(rules: RuleSet, limits: ScanLimits, sensor_pid: u32) -> Self {
        Self {
            known: HashMap::new(),
            mirror: Prefilter::new(rules, limits.max_tracked, sensor_pid),
            fds: HashMap::new(),
            exited: HashMap::new(),
            first: true,
            new_tracked: Vec::new(),
            limits,
            sensor_pid,
            samples: 0,
        }
    }

    /// Whether a process belongs to an agent session.
    pub fn is_tracked(&self, pid: u32) -> bool {
        self.mirror.is_tracked(pid)
    }

    /// Agent processes found since the last call (to watch with kqueue).
    pub fn take_new_tracked(&mut self) -> Vec<u32> {
        std::mem::take(&mut self.new_tracked)
    }

    fn forward(&mut self, o: Observed, out: &mut Vec<Observed>) {
        if self.mirror.keep(&o) {
            out.push(o);
        }
    }

    fn exit(&mut self, pid: u32, code: Option<i32>, time: Timestamp, out: &mut Vec<Observed>) {
        self.fds.remove(&pid);
        if self.mirror.is_tracked(pid) {
            self.forward(
                Observed {
                    time,
                    capture: Capture::Exit { pid, code },
                },
                out,
            );
        }
    }

    /// A process ended (kqueue). Returns its `process.exit`, if it was an
    /// agent process.
    pub fn on_exit(&mut self, pid: u32, status: Option<i32>, now: Timestamp) -> Vec<Observed> {
        let mut out = Vec::new();
        if let Some(k) = self.known.remove(&pid) {
            self.exited.insert(pid, k.start_us);
            self.exit(pid, status.and_then(exit_code), now, &mut out);
        }
        out
    }

    fn exec<S: ProcessSource>(
        &mut self,
        src: &mut S,
        pid: u32,
        id: &ProcIdentity,
        time: Timestamp,
        preexisting: bool,
        out: &mut Vec<Observed>,
    ) -> Option<String> {
        let was = self.mirror.is_tracked(pid);
        let d = src.details(pid).unwrap_or_default();
        let cwd = d.cwd.clone();
        let o = Observed {
            time,
            capture: Capture::Exec(ExecInfo {
                pid,
                ppid: Some(id.ppid),
                uid: id.uid,
                path: bound(id.path.clone(), MAX_PATH_BYTES),
                argv: d.argv,
                argv_truncated: d.argv_truncated,
                cwd: d.cwd.map(|c| bound(c, MAX_PATH_BYTES)),
                cgroup: None,
                preexisting,
            }),
        };
        // Only agent processes are forwarded; the mirror is updated either
        // way, exactly as the core's tracker would be.
        self.mirror.keep(&o);
        if self.mirror.is_tracked(pid) {
            if !was {
                self.new_tracked.push(pid);
            }
            out.push(o);
            return cwd;
        }
        None
    }

    /// Takes one sample of the process table and, for agent processes, of
    /// their descriptors.
    pub fn scan<S: ProcessSource>(
        &mut self,
        src: &mut S,
        now: Timestamp,
    ) -> Result<Vec<Observed>, SourceError> {
        let pids = src.pids()?;
        self.samples += 1;
        let mut out = Vec::new();
        let mut current: HashMap<u32, ProcIdentity> = HashMap::with_capacity(pids.len());
        for pid in pids {
            if pid == 0 || pid == self.sensor_pid {
                continue;
            }
            if let Some(id) = src.identity(pid) {
                current.insert(pid, id);
            }
        }
        // Exits already reported by kqueue: skip the zombie until it goes.
        self.exited
            .retain(|pid, start| current.get(pid).is_some_and(|c| c.start_us == *start));
        for (pid, start) in &self.exited {
            if current.get(pid).is_some_and(|c| c.start_us == *start) {
                current.remove(pid);
            }
        }
        // Processes gone, or whose pid was reused.
        let gone: Vec<u32> = self
            .known
            .iter()
            .filter(|(pid, k)| current.get(pid).is_none_or(|c| c.start_us != k.start_us))
            .map(|(pid, _)| *pid)
            .collect();
        for pid in gone {
            self.known.remove(&pid);
            self.exit(pid, None, now, &mut out);
        }
        // New processes, parents first, and execs in place (same process,
        // new executable).
        let mut new: Vec<(u64, u32)> = Vec::new();
        let mut execs: Vec<u32> = Vec::new();
        for (pid, id) in &current {
            match self.known.get(pid) {
                None => new.push((id.start_us, *pid)),
                Some(k) if k.path != id.path => execs.push(*pid),
                Some(_) => {}
            }
        }
        new.sort_unstable();
        execs.sort_unstable();
        let first = self.first;
        for (_, pid) in new {
            let Some(id) = current.get(&pid).cloned() else {
                continue;
            };
            let time = if first {
                now
            } else {
                timestamp_us(id.start_us)
            };
            let cwd = self.exec(src, pid, &id, time, first, &mut out);
            self.known.insert(
                pid,
                Known {
                    start_us: id.start_us,
                    path: id.path,
                    cwd,
                },
            );
        }
        for pid in execs {
            let Some(id) = current.get(&pid).cloned() else {
                continue;
            };
            self.fds.remove(&pid);
            let cwd = self.exec(src, pid, &id, now, false, &mut out);
            if let Some(k) = self.known.get_mut(&pid) {
                k.path = id.path;
                k.cwd = cwd;
            }
        }
        self.first = false;
        self.scan_descriptors(src, now, &mut out);
        Ok(out)
    }

    /// Samples the descriptors of agent processes only (for an FSEvents
    /// trigger).
    pub fn scan_descriptors_only<S: ProcessSource>(
        &mut self,
        src: &mut S,
        now: Timestamp,
    ) -> Vec<Observed> {
        let mut out = Vec::new();
        self.scan_descriptors(src, now, &mut out);
        out
    }

    fn scan_descriptors<S: ProcessSource>(
        &mut self,
        src: &mut S,
        now: Timestamp,
        out: &mut Vec<Observed>,
    ) {
        let mut tracked: Vec<u32> = self
            .known
            .keys()
            .copied()
            .filter(|p| self.mirror.is_tracked(*p))
            .collect();
        tracked.sort_unstable();
        self.fds.retain(|pid, _| self.known.contains_key(pid));
        for pid in tracked {
            let descs = src.descriptors(pid, self.limits.max_descriptors);
            let mut seen: HashSet<Key> = HashSet::with_capacity(descs.len());
            for d in descs {
                let (key, capture) = match d {
                    Descriptor::File { fd, path, write } => {
                        if !write && !self.limits.file_reads {
                            continue;
                        }
                        let path = bound(path, MAX_PATH_BYTES);
                        (
                            Key::File(fd, path.clone(), write),
                            Capture::File(FileOp {
                                pid,
                                action: if write {
                                    FileAction::Write
                                } else {
                                    FileAction::Open
                                },
                                path,
                            }),
                        )
                    }
                    Descriptor::Socket { fd, tcp, dst } => (
                        Key::Socket(fd, tcp, dst),
                        Capture::Net(NetConnect {
                            pid,
                            proto: if tcp { NetProto::Tcp } else { NetProto::Udp },
                            dst_ip: dst.ip(),
                            dst_port: dst.port(),
                            dst_host: None,
                        }),
                    ),
                };
                let new = !self.fds.get(&pid).is_some_and(|s| s.contains(&key));
                if new {
                    self.forward(Observed { time: now, capture }, out);
                }
                seen.insert(key);
            }
            // Forget closed descriptors: a later open of the same file is a
            // new event.
            self.fds.insert(pid, seen);
        }
    }

    /// Working directories of agent processes at their exec (FSEvents
    /// roots), at most `max`.
    pub fn roots(&self, max: usize) -> BTreeSet<String> {
        let mut all: Vec<&String> = self
            .known
            .iter()
            .filter(|(p, _)| self.mirror.is_tracked(**p))
            .filter_map(|(_, k)| k.cwd.as_ref())
            .filter(|c| c.starts_with('/') && c.as_str() != "/")
            .collect();
        all.sort_unstable();
        all.dedup();
        all.into_iter().take(max).cloned().collect()
    }
}

/// Settings of the capture loop.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct LoopSettings {
    /// Full sample of the process table.
    pub poll_interval: Duration,
    /// Minimum time between two samples triggered by kqueue or FSEvents.
    pub min_rescan: Duration,
    /// Maximum number of FSEvents roots.
    pub max_roots: usize,
}

impl Default for LoopSettings {
    fn default() -> Self {
        Self {
            poll_interval: Duration::from_millis(500),
            min_rescan: Duration::from_millis(50),
            max_roots: 64,
        }
    }
}

/// Runs the capture loop until `stop` is set or `sink` returns `false` (the
/// pipeline is gone). Source errors are logged and the next sample is
/// tried; they never stop the loop.
pub fn run<S, W, F>(
    src: &mut S,
    watcher: &mut W,
    fs: &mut F,
    scanner: &mut Scanner,
    settings: LoopSettings,
    stop: &AtomicBool,
    sink: &mut dyn FnMut(Observed) -> bool,
) where
    S: ProcessSource,
    W: ProcWatcher,
    F: FsTrigger,
{
    let poll = settings.poll_interval.max(Duration::from_millis(10));
    let mut next_full = Instant::now();
    let mut last_scan: Option<Instant> = None;
    let mut roots = BTreeSet::new();
    let mut want_rescan = false;
    let mut want_fds = false;
    let mut errors = 0u64;
    while !stop.load(Ordering::Relaxed) {
        let now = Instant::now();
        let timeout = next_full
            .saturating_duration_since(now)
            .min(Duration::from_millis(100));
        for note in watcher.wait(timeout) {
            match note {
                ProcNote::Exit { pid, status } => {
                    for o in scanner.on_exit(pid, status, undenia_sensor_core::ids::now()) {
                        if !sink(o) {
                            return;
                        }
                    }
                }
                ProcNote::Fork { .. } | ProcNote::Exec { .. } => want_rescan = true,
            }
        }
        if fs.fired() {
            want_fds = true;
        }
        let now = Instant::now();
        let throttled = last_scan.is_some_and(|t| now.duration_since(t) < settings.min_rescan);
        let full = now >= next_full || (want_rescan && !throttled);
        let observations = if full {
            want_rescan = false;
            want_fds = false;
            next_full = now + poll;
            last_scan = Some(now);
            match scanner.scan(src, undenia_sensor_core::ids::now()) {
                Ok(o) => o,
                Err(e) => {
                    errors += 1;
                    if errors.is_power_of_two() {
                        tracing::warn!(error = %e, errors, "process sample failed");
                    }
                    Vec::new()
                }
            }
        } else if want_fds && !throttled {
            want_fds = false;
            last_scan = Some(now);
            scanner.scan_descriptors_only(src, undenia_sensor_core::ids::now())
        } else {
            Vec::new()
        };
        for o in observations {
            if !sink(o) {
                return;
            }
        }
        if full {
            for pid in scanner.take_new_tracked() {
                watcher.watch(pid);
            }
            let r = scanner.roots(settings.max_roots);
            if r != roots {
                fs.set_roots(&r);
                roots = r;
            }
        }
    }
}

/// What the macOS sensor records for each SPEC §6 kind, in each capture
/// mode (informative; mirrored in SPEC §6 and `sensor/macos/README.md`).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Coverage {
    /// SPEC §6 kind.
    pub kind: &'static str,
    /// In `userspace` mode.
    pub userspace: &'static str,
    /// What Endpoint Security adds.
    pub endpoint_security: &'static str,
}

/// Coverage of the SPEC §6 kinds observed on the machine.
pub const COVERAGE: &[Coverage] = &[
    Coverage {
        kind: "process.exec",
        userspace: "sampled (libproc): processes that start and end between two samples are missed",
        endpoint_security: "every exec, synchronously (NOTIFY_EXEC)",
    },
    Coverage {
        kind: "process.exit",
        userspace: "agent processes seen by a sample (kqueue gives the exit status)",
        endpoint_security: "every exit (NOTIFY_EXIT)",
    },
    Coverage {
        kind: "file.open",
        userspace: "files held open by an agent process at a sample",
        endpoint_security: "every open (NOTIFY_OPEN)",
    },
    Coverage {
        kind: "file.write",
        userspace: "files held open for writing by an agent process at a sample",
        endpoint_security: "every write open, create, truncate, close after modification",
    },
    Coverage {
        kind: "file.delete",
        userspace: "not captured",
        endpoint_security: "NOTIFY_UNLINK",
    },
    Coverage {
        kind: "file.rename",
        userspace: "not captured",
        endpoint_security: "NOTIFY_RENAME",
    },
    Coverage {
        kind: "net.connect",
        userspace: "TCP and connected UDP sockets of agent processes at a sample (libproc)",
        endpoint_security: "nothing more (Endpoint Security has no network event; a Network Extension is planned)",
    },
    Coverage {
        kind: "sensor.tamper",
        userspace: "a protected file held open for writing by an agent process, after the fact; signals are not seen",
        endpoint_security: "denied (AUTH) and recorded, for files and signals",
    },
];

#[cfg(test)]
mod tests {
    use super::*;

    fn rules() -> RuleSet {
        RuleSet::with_builtin(Vec::new(), true).unwrap()
    }

    #[derive(Default)]
    struct Table {
        procs: HashMap<u32, (ProcIdentity, ProcDetails, Vec<Descriptor>)>,
        fail: bool,
    }

    impl Table {
        fn add(&mut self, pid: u32, ppid: u32, start: u64, path: &str, cwd: &str) {
            self.procs.insert(
                pid,
                (
                    ProcIdentity {
                        ppid,
                        uid: 501,
                        start_us: start,
                        path: path.into(),
                    },
                    ProcDetails {
                        argv: vec![path.rsplit('/').next().unwrap().into()],
                        argv_truncated: false,
                        cwd: Some(cwd.into()),
                    },
                    Vec::new(),
                ),
            );
        }
    }

    impl ProcessSource for Table {
        fn pids(&mut self) -> Result<Vec<u32>, SourceError> {
            if self.fail {
                return Err(SourceError("boom".into()));
            }
            Ok(self.procs.keys().copied().collect())
        }
        fn identity(&mut self, pid: u32) -> Option<ProcIdentity> {
            self.procs.get(&pid).map(|p| p.0.clone())
        }
        fn details(&mut self, pid: u32) -> Option<ProcDetails> {
            self.procs.get(&pid).map(|p| p.1.clone())
        }
        fn descriptors(&mut self, pid: u32, max: usize) -> Vec<Descriptor> {
            self.procs
                .get(&pid)
                .map(|p| p.2.iter().take(max).cloned().collect())
                .unwrap_or_default()
        }
    }

    fn now() -> Timestamp {
        Timestamp::from_unix_nanos(1_765_000_000_000_000_000).unwrap()
    }

    fn kinds(o: &[Observed]) -> Vec<String> {
        o.iter()
            .map(|o| match &o.capture {
                Capture::Exec(e) => format!("exec {} {}", e.pid, e.path),
                Capture::Exit { pid, code } => format!("exit {pid} {code:?}"),
                Capture::File(f) => format!("file {} {:?} {}", f.pid, f.action, f.path),
                Capture::Net(n) => format!("net {} {}:{}", n.pid, n.dst_ip, n.dst_port),
                c => format!("{c:?}"),
            })
            .collect()
    }

    #[test]
    fn follows_agents_only() {
        let mut t = Table::default();
        t.add(1, 0, 1, "/sbin/launchd", "/");
        t.add(100, 1, 10, "/usr/local/bin/claude", "/Users/dev/repo");
        t.add(200, 1, 20, "/usr/bin/vim", "/Users/dev");
        let mut s = Scanner::new(rules(), ScanLimits::default(), 9999);
        let o = s.scan(&mut t, now()).unwrap();
        assert_eq!(kinds(&o), ["exec 100 /usr/local/bin/claude"]);
        let Capture::Exec(e) = &o[0].capture else {
            panic!()
        };
        assert!(e.preexisting);
        assert_eq!(e.cwd.as_deref(), Some("/Users/dev/repo"));
        assert_eq!(s.take_new_tracked(), vec![100]);
        assert!(s.take_new_tracked().is_empty());

        // A child of the agent starts and opens files and a socket.
        t.add(101, 100, 30, "/usr/bin/git", "/Users/dev/repo");
        t.procs.get_mut(&101).unwrap().2 = vec![
            Descriptor::File {
                fd: 3,
                path: "/Users/dev/repo/.git/index".into(),
                write: true,
            },
            Descriptor::File {
                fd: 4,
                path: "/Users/dev/repo/README.md".into(),
                write: false,
            },
            Descriptor::Socket {
                fd: 5,
                tcp: true,
                dst: "203.0.113.7:443".parse().unwrap(),
            },
        ];
        // Unrelated process activity is never read.
        t.procs.get_mut(&200).unwrap().2 = vec![Descriptor::File {
            fd: 3,
            path: "/Users/dev/secret".into(),
            write: true,
        }];
        let o = s.scan(&mut t, now()).unwrap();
        assert_eq!(
            kinds(&o),
            [
                "exec 101 /usr/bin/git",
                "file 101 Write /Users/dev/repo/.git/index",
                "file 101 Open /Users/dev/repo/README.md",
                "net 101 203.0.113.7:443",
            ]
        );
        let Capture::Exec(e) = &o[0].capture else {
            panic!()
        };
        assert!(!e.preexisting);
        assert_eq!(e.ppid, Some(100));
        // The exec time is the process start time.
        assert_eq!(o[0].time.unix_nanos(), Some(30_000));
        // Same descriptors at the next sample: nothing new.
        assert!(s.scan(&mut t, now()).unwrap().is_empty());
        // The child ends (no kqueue): exit without a code.
        t.procs.remove(&101);
        assert_eq!(kinds(&s.scan(&mut t, now()).unwrap()), ["exit 101 None"]);
        assert_eq!(s.samples, 4);
        let roots = s.roots(8);
        assert_eq!(
            roots.into_iter().collect::<Vec<_>>(),
            ["/Users/dev/repo".to_owned()]
        );
    }

    #[test]
    fn kqueue_exit_status_and_zombies() {
        let mut t = Table::default();
        t.add(100, 1, 10, "/usr/local/bin/claude", "/w");
        let mut s = Scanner::new(rules(), ScanLimits::default(), 9999);
        s.scan(&mut t, now()).unwrap();
        // kqueue reports the exit while the zombie is still listed.
        assert_eq!(
            kinds(&s.on_exit(100, Some(3 << 8), now())),
            ["exit 100 Some(3)"]
        );
        assert!(s.scan(&mut t, now()).unwrap().is_empty());
        // Unknown pid: nothing.
        assert!(s.on_exit(4242, Some(0), now()).is_empty());
        // The pid is reused by a new agent process: a new exec.
        t.add(100, 1, 99, "/usr/local/bin/claude", "/w");
        assert_eq!(
            kinds(&s.scan(&mut t, now()).unwrap()),
            ["exec 100 /usr/local/bin/claude"]
        );
        // Killed by a signal: no code.
        assert_eq!(kinds(&s.on_exit(100, Some(9), now())), ["exit 100 None"]);
    }

    #[test]
    fn exec_in_place_and_pid_reuse() {
        let mut t = Table::default();
        t.add(50, 1, 5, "/bin/zsh", "/w");
        let mut s = Scanner::new(rules(), ScanLimits::default(), 9999);
        assert!(s.scan(&mut t, now()).unwrap().is_empty());
        // `exec claude` in the shell: same process, new executable.
        t.procs.get_mut(&50).unwrap().0.path = "/usr/local/bin/claude".into();
        assert_eq!(
            kinds(&s.scan(&mut t, now()).unwrap()),
            ["exec 50 /usr/local/bin/claude"]
        );
        // The pid is reused by a non-agent process: the agent exited.
        t.add(50, 1, 60, "/bin/ls", "/w");
        assert_eq!(kinds(&s.scan(&mut t, now()).unwrap()), ["exit 50 None"]);
        assert!(!s.is_tracked(50));
    }

    #[test]
    fn reads_can_be_disabled_and_descriptors_rescanned() {
        let mut t = Table::default();
        t.add(100, 1, 10, "/usr/local/bin/claude", "/w");
        t.procs.get_mut(&100).unwrap().2 = vec![Descriptor::File {
            fd: 3,
            path: "/w/a".into(),
            write: false,
        }];
        let limits = ScanLimits {
            file_reads: false,
            ..ScanLimits::default()
        };
        let mut s = Scanner::new(rules(), limits, 9999);
        assert_eq!(s.scan(&mut t, now()).unwrap().len(), 1);
        t.procs.get_mut(&100).unwrap().2.push(Descriptor::File {
            fd: 4,
            path: "/w/b".into(),
            write: true,
        });
        assert_eq!(
            kinds(&s.scan_descriptors_only(&mut t, now())),
            ["file 100 Write /w/b"]
        );
        // Closed then reopened: a new event.
        t.procs.get_mut(&100).unwrap().2.clear();
        assert!(s.scan_descriptors_only(&mut t, now()).is_empty());
        t.procs.get_mut(&100).unwrap().2.push(Descriptor::File {
            fd: 4,
            path: "/w/b".into(),
            write: true,
        });
        assert_eq!(s.scan_descriptors_only(&mut t, now()).len(), 1);
        t.fail = true;
        assert!(s.scan(&mut t, now()).is_err());
    }

    #[test]
    fn procargs2() {
        let mut b = 3i32.to_ne_bytes().to_vec();
        b.extend_from_slice(b"/usr/local/bin/claude\0\0\0\0claude\0-p\0hello world\0PATH=/bin\0");
        assert_eq!(
            parse_procargs2(&b).unwrap(),
            (
                vec!["claude".into(), "-p".into(), "hello world".into()],
                false
            )
        );
        // argc larger than what is there: truncated.
        let mut b = 5i32.to_ne_bytes().to_vec();
        b.extend_from_slice(b"/x\0a\0b");
        assert_eq!(
            parse_procargs2(&b).unwrap(),
            (vec!["a".into(), "b".into()], true)
        );
        assert!(parse_procargs2(b"\x01\0").is_none());
        assert!(parse_procargs2(&(-1i32).to_ne_bytes()).is_none());
        assert!(parse_procargs2(&1i32.to_ne_bytes()).is_none());
        // Bounded.
        let mut b = 2i32.to_ne_bytes().to_vec();
        b.extend_from_slice(b"/x\0");
        b.extend_from_slice(&vec![b'a'; MAX_ARGV_BYTES + 10]);
        b.extend_from_slice(b"\0b\0");
        let (args, truncated) = parse_procargs2(&b).unwrap();
        assert!(truncated);
        assert_eq!(args[0].len(), MAX_ARGV_BYTES);
    }

    #[test]
    fn exit_codes() {
        assert_eq!(exit_code(0), Some(0));
        assert_eq!(exit_code(2 << 8), Some(2));
        assert_eq!(exit_code(9), None);
        assert_eq!(exit_code(0x7f), None);
    }

    struct Notes(Vec<Vec<ProcNote>>, Vec<u32>);
    impl ProcWatcher for Notes {
        fn watch(&mut self, pid: u32) {
            self.1.push(pid);
        }
        fn wait(&mut self, _timeout: Duration) -> Vec<ProcNote> {
            if self.0.is_empty() {
                std::thread::sleep(Duration::from_millis(1));
                Vec::new()
            } else {
                self.0.remove(0)
            }
        }
    }

    struct Fs(u32, Vec<BTreeSet<String>>);
    impl FsTrigger for Fs {
        fn set_roots(&mut self, roots: &BTreeSet<String>) {
            self.1.push(roots.clone());
        }
        fn fired(&mut self) -> bool {
            self.0 += 1;
            self.0 % 3 == 0
        }
    }

    #[test]
    fn loop_runs_until_the_sink_stops() {
        let mut t = Table::default();
        t.add(100, 1, 10, "/usr/local/bin/claude", "/w");
        let mut s = Scanner::new(rules(), ScanLimits::default(), 9999);
        let mut w = Notes(
            vec![
                vec![],
                vec![ProcNote::Fork { pid: 100 }],
                vec![ProcNote::Exit {
                    pid: 100,
                    status: Some(0),
                }],
            ],
            Vec::new(),
        );
        let mut fs = Fs(0, Vec::new());
        let stop = AtomicBool::new(false);
        let mut got = Vec::new();
        run(
            &mut t,
            &mut w,
            &mut fs,
            &mut s,
            LoopSettings {
                poll_interval: Duration::from_millis(10),
                min_rescan: Duration::ZERO,
                max_roots: 4,
            },
            &stop,
            &mut |o| {
                got.push(o);
                got.len() < 2
            },
        );
        assert_eq!(
            kinds(&got),
            ["exec 100 /usr/local/bin/claude", "exit 100 Some(0)"]
        );
        assert_eq!(w.1, vec![100]);
        assert_eq!(fs.1[0].iter().collect::<Vec<_>>(), ["/w"]);

        // A stop flag ends the loop; source errors do not.
        t.fail = true;
        let stop = AtomicBool::new(true);
        run(
            &mut t,
            &mut NoWatcher,
            &mut NoTrigger,
            &mut s,
            LoopSettings::default(),
            &stop,
            &mut |_| true,
        );
        let stop = std::sync::Arc::new(AtomicBool::new(false));
        let st = stop.clone();
        let h = std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(50));
            st.store(true, Ordering::Relaxed);
        });
        run(
            &mut t,
            &mut NoWatcher,
            &mut NoTrigger,
            &mut s,
            LoopSettings {
                poll_interval: Duration::from_millis(10),
                ..LoopSettings::default()
            },
            &stop,
            &mut |_| true,
        );
        h.join().unwrap();
    }

    #[test]
    fn coverage_lists_every_observed_kind() {
        for k in [
            "process.exec",
            "process.exit",
            "file.open",
            "file.write",
            "file.delete",
            "file.rename",
            "net.connect",
            "sensor.tamper",
        ] {
            assert!(COVERAGE.iter().any(|c| c.kind == k), "{k}");
        }
        for c in COVERAGE {
            assert!(undenia_sensor_core::undenia_format::Kind::parse(c.kind).is_ok());
        }
    }
}
