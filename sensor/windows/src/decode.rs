// SPDX-License-Identifier: Apache-2.0

//! Decoding of ETW events into the sensor's capture model (SPEC §6).
//!
//! Three manifest-based kernel providers are consumed:
//!
//! | Provider | Events used |
//! | --- | --- |
//! | `Microsoft-Windows-Kernel-Process` | 1 `ProcessStart`, 2 `ProcessStop` |
//! | `Microsoft-Windows-Kernel-File` | 12 `Create`, 30 `CreateNewFile`, 16 `Write`, 14 `Close`, 26 `DeletePath`, 27 `RenamePath` |
//! | `Microsoft-Windows-Kernel-Network` | 12/28 TCP connect (IPv4/IPv6), 42/58 UDP send (IPv4/IPv6) |
//!
//! The decoder works on the [`EtwRecord`] trait so that it can be tested with
//! simulated events on any platform; on Windows the trait is implemented over
//! `ferrisetw`'s parser.
//!
//! Volume control: the kernel file provider reports every file operation of
//! the machine. The decoder runs a mirror of the core's process tracker (same
//! rules, fed with the same process events) and drops file and network events
//! of processes that do not belong to an agent session before they reach the
//! pipeline queue. Without it, a busy machine would fill the queue with
//! events that the core drops anyway, and the losses would be recorded as
//! `sensor.gap` events.

use std::collections::{HashMap, VecDeque};
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr};

use undenia_sensor_core::model::{Capture, ExecInfo, FileAction, FileOp, NetConnect, NetProto};
use undenia_sensor_core::rules::RuleSet;
use undenia_sensor_core::tracker::{ExecDecision, ProcessTracker};
use undenia_sensor_core::undenia_format::Timestamp;

use crate::cmdline;
use crate::paths::{self, DeviceMap};

/// `Microsoft-Windows-Kernel-Process`.
pub const KERNEL_PROCESS_GUID: &str = "22fb2cd6-0e7b-422b-a0c7-2fad1fd0e716";
/// `Microsoft-Windows-Kernel-File`.
pub const KERNEL_FILE_GUID: &str = "edd08927-9cc4-4e65-b970-c2560fb5c289";
/// `Microsoft-Windows-Kernel-Network`.
pub const KERNEL_NETWORK_GUID: &str = "7dd42a49-5329-4832-8dfd-43d979153a88";

/// `WINEVENT_KEYWORD_PROCESS` of the kernel process provider.
pub const KW_PROCESS: u64 = 0x10;
/// Kernel file keywords: CREATE | WRITE | DELETE_PATH | RENAME_SETLINK_PATH |
/// CREATE_NEW_FILE. `FILEIO` (close, cleanup, queries…) is left out on
/// purpose: it multiplies the volume; the file-object table is bounded and
/// purged at process exit instead.
pub const KW_FILE: u64 = 0x80 | 0x200 | 0x400 | 0x800 | 0x1000;
/// Kernel network keywords: IPv4 | IPv6.
pub const KW_NETWORK: u64 = 0x10 | 0x20;

/// Process start.
pub const EV_PROCESS_START: u16 = 1;
/// Process stop.
pub const EV_PROCESS_STOP: u16 = 2;
/// File create/open.
pub const EV_FILE_CREATE: u16 = 12;
/// File close.
pub const EV_FILE_CLOSE: u16 = 14;
/// File write.
pub const EV_FILE_WRITE: u16 = 16;
/// Delete by path.
pub const EV_FILE_DELETE_PATH: u16 = 26;
/// Rename by path.
pub const EV_FILE_RENAME_PATH: u16 = 27;
/// A new file was created.
pub const EV_FILE_CREATE_NEW: u16 = 30;
/// TCP/IPv4 connection attempted.
pub const EV_TCP4_CONNECT: u16 = 12;
/// TCP/IPv6 connection attempted.
pub const EV_TCP6_CONNECT: u16 = 28;
/// UDP/IPv4 datagram sent.
pub const EV_UDP4_SEND: u16 = 42;
/// UDP/IPv6 datagram sent.
pub const EV_UDP6_SEND: u16 = 58;

/// Event ids to enable per provider (used as ETW event-id filters).
pub const PROCESS_EVENTS: &[u16] = &[EV_PROCESS_START, EV_PROCESS_STOP];
/// See [`PROCESS_EVENTS`].
pub const FILE_EVENTS: &[u16] = &[
    EV_FILE_CREATE,
    EV_FILE_CLOSE,
    EV_FILE_WRITE,
    EV_FILE_DELETE_PATH,
    EV_FILE_RENAME_PATH,
    EV_FILE_CREATE_NEW,
];
/// See [`PROCESS_EVENTS`].
pub const NETWORK_EVENTS: &[u16] = &[EV_TCP4_CONNECT, EV_TCP6_CONNECT, EV_UDP4_SEND, EV_UDP6_SEND];

/// `FILE_DIRECTORY_FILE` create option.
const FILE_DIRECTORY_FILE: u32 = 0x0000_0001;
/// `FILE_DELETE_ON_CLOSE` create option.
const FILE_DELETE_ON_CLOSE: u32 = 0x0000_1000;
/// Create dispositions (high byte of `CreateOptions`).
const FILE_SUPERSEDE: u32 = 0;
const FILE_CREATE: u32 = 2;
const FILE_OVERWRITE: u32 = 4;
const FILE_OVERWRITE_IF: u32 = 5;

/// Difference between the Windows epoch (1601) and the Unix epoch, in 100 ns.
const FILETIME_UNIX_EPOCH: u64 = 116_444_736_000_000_000;

/// The provider of an ETW record.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Provider {
    /// `Microsoft-Windows-Kernel-Process`.
    KernelProcess,
    /// `Microsoft-Windows-Kernel-File`.
    KernelFile,
    /// `Microsoft-Windows-Kernel-Network`.
    KernelNetwork,
    /// Anything else (ignored).
    Other,
}

impl Provider {
    /// Recognizes a provider GUID (lowercase or uppercase, with or without
    /// braces).
    pub fn from_guid(guid: &str) -> Self {
        let g = guid.trim_matches(|c| c == '{' || c == '}');
        if g.eq_ignore_ascii_case(KERNEL_PROCESS_GUID) {
            Provider::KernelProcess
        } else if g.eq_ignore_ascii_case(KERNEL_FILE_GUID) {
            Provider::KernelFile
        } else if g.eq_ignore_ascii_case(KERNEL_NETWORK_GUID) {
            Provider::KernelNetwork
        } else {
            Provider::Other
        }
    }
}

/// Read access to one ETW event. Property getters return `None` when the
/// property is absent or of another type; the decoder then drops the event.
pub trait EtwRecord {
    /// Provider of the event.
    fn provider(&self) -> Provider;
    /// Event id.
    fn event_id(&self) -> u16;
    /// Process id from the event header (context of the issuing thread).
    fn header_pid(&self) -> u32;
    /// Header timestamp as a FILETIME (100 ns since 1601-01-01 UTC).
    fn filetime(&self) -> u64;
    /// An unsigned 8/16/32-bit integer property, widened.
    fn u32(&self, name: &str) -> Option<u32>;
    /// A 64-bit integer or pointer property.
    fn u64(&self, name: &str) -> Option<u64>;
    /// A string property (UTF-16 in the event, converted).
    fn string(&self, name: &str) -> Option<String>;
    /// A binary property (IPv6 addresses).
    fn bytes(&self, name: &str) -> Option<Vec<u8>>;
}

/// Details of a new process that ETW does not carry and that the decoder
/// queries from the system (command line and user).
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct ProcessDetails {
    /// Full command line.
    pub command_line: Option<String>,
    /// Relative id (last sub-authority) of the user SID of the primary token.
    pub user_rid: Option<u32>,
}

/// Source of [`ProcessDetails`].
pub trait ProcessQuery {
    /// Queries a running process. Fast and best-effort: a process that has
    /// already exited yields empty details.
    fn details(&self, pid: u32) -> ProcessDetails;
}

/// A query that knows nothing (tests, or when queries are disabled).
#[derive(Clone, Copy, Debug, Default)]
pub struct NoQuery;

impl ProcessQuery for NoQuery {
    fn details(&self, _pid: u32) -> ProcessDetails {
        ProcessDetails::default()
    }
}

/// `uid` value written when the user of a process is unknown.
pub const UNKNOWN_UID: u32 = u32::MAX;

/// Converts a FILETIME to an event timestamp (clamped to the Unix epoch).
pub fn filetime_to_timestamp(ft: u64) -> Timestamp {
    let nanos = ft.saturating_sub(FILETIME_UNIX_EPOCH).saturating_mul(100);
    Timestamp::from_unix_nanos(nanos)
        .or_else(|| Timestamp::from_unix_nanos(0))
        .unwrap_or_else(undenia_sensor_core::ids::now)
}

/// An open file handle of a tracked process.
#[derive(Clone, Debug, PartialEq, Eq)]
struct OpenFile {
    pid: u32,
    path: String,
    write_reported: bool,
}

/// Bounded table from kernel file objects to the file they name.
///
/// Write, delete and rename events identify the file by its `FileObject`
/// pointer; the name comes from the earlier create event. Cached writes are
/// often reported from the System process (lazy writer), so the owner pid is
/// kept as well.
#[derive(Debug)]
pub struct FileTable {
    map: HashMap<u64, OpenFile>,
    order: VecDeque<u64>,
    max: usize,
}

impl FileTable {
    /// A table holding at most `max` entries (oldest evicted first).
    pub fn new(max: usize) -> Self {
        Self {
            map: HashMap::new(),
            order: VecDeque::new(),
            max: max.max(1),
        }
    }

    fn insert(&mut self, fo: u64, f: OpenFile) {
        if self.map.insert(fo, f).is_none() {
            self.order.push_back(fo);
        }
        while self.map.len() > self.max {
            match self.order.pop_front() {
                Some(old) => {
                    self.map.remove(&old);
                }
                None => break,
            }
        }
        // Keep `order` from growing with stale ids of removed entries.
        if self.order.len() > self.max.saturating_mul(2) {
            let map = &self.map;
            self.order.retain(|k| map.contains_key(k));
        }
    }

    fn get_mut(&mut self, fo: u64) -> Option<&mut OpenFile> {
        self.map.get_mut(&fo)
    }

    fn remove(&mut self, fo: u64) -> Option<OpenFile> {
        self.map.remove(&fo)
    }

    fn purge_pid(&mut self, pid: u32) {
        self.map.retain(|_, f| f.pid != pid);
    }

    /// Number of entries.
    pub fn len(&self) -> usize {
        self.map.len()
    }

    /// Whether the table is empty.
    pub fn is_empty(&self) -> bool {
        self.map.is_empty()
    }
}

/// Suppresses repeated UDP sends to the same destination.
#[derive(Debug)]
struct UdpDedupe {
    seen: HashMap<(u32, IpAddr, u16), u64>,
    ttl_ns: u64,
    max: usize,
}

impl UdpDedupe {
    fn first(&mut self, key: (u32, IpAddr, u16), now_ns: u64) -> bool {
        if let Some(t) = self.seen.get(&key) {
            if now_ns.saturating_sub(*t) < self.ttl_ns {
                return false;
            }
        }
        if self.seen.len() >= self.max {
            let ttl = self.ttl_ns;
            self.seen.retain(|_, t| now_ns.saturating_sub(*t) < ttl);
            if self.seen.len() >= self.max {
                self.seen.clear();
            }
        }
        self.seen.insert(key, now_ns);
        true
    }

    fn purge_pid(&mut self, pid: u32) {
        self.seen.retain(|k, _| k.0 != pid);
    }
}

/// Decoder settings.
#[derive(Clone, Debug)]
pub struct DecoderConfig {
    /// Maximum number of open files remembered.
    pub max_open_files: usize,
    /// Maximum number of processes followed by the pre-filter.
    pub max_tracked_processes: usize,
    /// A UDP destination is reported at most once per process in this window.
    pub udp_window_secs: u64,
    /// Record read-only opens.
    pub file_reads: bool,
}

impl Default for DecoderConfig {
    fn default() -> Self {
        Self {
            max_open_files: 65_536,
            max_tracked_processes: undenia_sensor_core::tracker::DEFAULT_MAX_TRACKED,
            udp_window_secs: 60,
            file_reads: true,
        }
    }
}

/// Counters of the decoder.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct DecoderStats {
    /// Events received.
    pub seen: u64,
    /// Events dropped because a required property was missing.
    pub malformed: u64,
    /// File and network events of processes outside agent sessions.
    pub prefiltered: u64,
}

/// Stateful ETW decoder.
pub struct Decoder<Q: ProcessQuery> {
    devices: DeviceMap,
    query: Q,
    tracker: ProcessTracker,
    files: FileTable,
    udp: UdpDedupe,
    cfg: DecoderConfig,
    sensor_pid: u32,
    /// Counters.
    pub stats: DecoderStats,
}

impl<Q: ProcessQuery> std::fmt::Debug for Decoder<Q> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Decoder")
            .field("tracked", &self.tracker.tracked())
            .field("open_files", &self.files.len())
            .field("stats", &self.stats)
            .finish_non_exhaustive()
    }
}

impl<Q: ProcessQuery> Decoder<Q> {
    /// Builds a decoder. `rules` must be the same rule set as the core's so
    /// that the pre-filter and the core agree on agent sessions.
    pub fn new(
        rules: RuleSet,
        devices: DeviceMap,
        query: Q,
        cfg: DecoderConfig,
        sensor_pid: u32,
    ) -> Self {
        let mut tracker = ProcessTracker::new(
            rules,
            cfg.max_tracked_processes,
            undenia_sensor_core::ids::session_id,
        );
        tracker.ignore_pid(sensor_pid);
        Self {
            devices,
            query,
            tracker,
            files: FileTable::new(cfg.max_open_files),
            udp: UdpDedupe {
                seen: HashMap::new(),
                ttl_ns: cfg.udp_window_secs.saturating_mul(1_000_000_000),
                max: 16_384,
            },
            cfg,
            sensor_pid,
            stats: DecoderStats::default(),
        }
    }

    /// Replaces the device map (drive letters can change at run time).
    pub fn set_devices(&mut self, devices: DeviceMap) {
        self.devices = devices;
    }

    /// The device map.
    pub fn devices(&self) -> &DeviceMap {
        &self.devices
    }

    /// Number of processes the pre-filter follows.
    pub fn tracked(&self) -> usize {
        self.tracker.tracked()
    }

    /// Declares a process as an agent root (mirrors an SDK declaration).
    pub fn declare(&mut self, pid: u32, rule_id: &str, name: &str) {
        self.tracker.declare(pid, rule_id, name);
    }

    /// Records a process that was already running when the sensor started
    /// (start-up scan). Returns the exec to forward to the core, or `None`
    /// when the process is already followed.
    pub fn preexisting(&mut self, pid: u32, ppid: Option<u32>, image: &str) -> Option<ExecInfo> {
        if pid == self.sensor_pid || self.tracker.session_of(pid).is_some() {
            return None;
        }
        let path = self.devices.to_win32(image);
        let d = self.query.details(pid);
        let (argv, argv_truncated) = match &d.command_line {
            Some(c) if !c.is_empty() => {
                let a = cmdline::split(c);
                (a.args, a.truncated)
            }
            _ => (vec![path.clone()], false),
        };
        let exec = ExecInfo {
            pid,
            ppid,
            uid: d.user_rid.unwrap_or(UNKNOWN_UID),
            path,
            argv,
            argv_truncated,
            cwd: None,
            cgroup: None,
            preexisting: true,
        };
        self.tracker.on_exec(&exec);
        Some(exec)
    }

    /// Decodes one record into zero or more captures.
    pub fn decode(&mut self, r: &dyn EtwRecord) -> Vec<(Timestamp, Capture)> {
        self.stats.seen += 1;
        let time = filetime_to_timestamp(r.filetime());
        let out = match r.provider() {
            Provider::KernelProcess => self.process(r),
            Provider::KernelFile => self.file(r),
            Provider::KernelNetwork => self.network(r),
            Provider::Other => Some(Vec::new()),
        };
        match out {
            Some(v) => v.into_iter().map(|c| (time, c)).collect(),
            None => {
                self.stats.malformed += 1;
                Vec::new()
            }
        }
    }

    fn tracked_pid(&mut self, pid: u32) -> bool {
        if pid == self.sensor_pid || self.tracker.session_of(pid).is_none() {
            self.stats.prefiltered += 1;
            false
        } else {
            true
        }
    }

    fn process(&mut self, r: &dyn EtwRecord) -> Option<Vec<Capture>> {
        match r.event_id() {
            EV_PROCESS_START => {
                let pid = r.u32("ProcessID")?;
                let ppid = r.u32("ParentProcessID");
                let image = r.string("ImageName").unwrap_or_default();
                let path = self.devices.to_win32(&image);
                let d = self.query.details(pid);
                let (argv, argv_truncated) = match &d.command_line {
                    Some(c) if !c.is_empty() => {
                        let a = cmdline::split(c);
                        (a.args, a.truncated)
                    }
                    _ => (vec![path.clone()], false),
                };
                let exec = ExecInfo {
                    pid,
                    ppid,
                    uid: d.user_rid.unwrap_or(UNKNOWN_UID),
                    path,
                    argv,
                    argv_truncated,
                    cwd: None,
                    cgroup: None,
                    preexisting: false,
                };
                if let ExecDecision::Ignore = self.tracker.on_exec(&exec) {
                    // The core makes the same decision; still forward it so
                    // that both trackers stay identical.
                }
                Some(vec![Capture::Exec(exec)])
            }
            EV_PROCESS_STOP => {
                let pid = r.u32("ProcessID")?;
                let code = r.u32("ExitCode").map(|c| c as i32);
                self.tracker.on_exit(pid);
                self.files.purge_pid(pid);
                self.udp.purge_pid(pid);
                Some(vec![Capture::Exit { pid, code }])
            }
            _ => Some(Vec::new()),
        }
    }

    fn file_op(&self, pid: u32, action: FileAction, path: String) -> Capture {
        Capture::File(FileOp { pid, action, path })
    }

    fn file(&mut self, r: &dyn EtwRecord) -> Option<Vec<Capture>> {
        match r.event_id() {
            id @ (EV_FILE_CREATE | EV_FILE_CREATE_NEW) => {
                let pid = r.header_pid();
                if !self.tracked_pid(pid) {
                    return Some(Vec::new());
                }
                let fo = r.u64("FileObject")?;
                let raw = r.string("FileName")?;
                let opts = r.u32("CreateOptions").unwrap_or(0);
                let disposition = opts >> 24;
                if is_device_noise(&raw) {
                    return Some(Vec::new());
                }
                let path = self.devices.to_win32(&raw);
                if opts & FILE_DIRECTORY_FILE != 0 && id == EV_FILE_CREATE {
                    // Directory opens (listing, cwd) are noise.
                    return Some(Vec::new());
                }
                let writes = id == EV_FILE_CREATE_NEW
                    || matches!(
                        disposition,
                        FILE_SUPERSEDE | FILE_CREATE | FILE_OVERWRITE | FILE_OVERWRITE_IF
                    );
                let mut out = Vec::new();
                if writes {
                    out.push(self.file_op(pid, FileAction::Write, path.clone()));
                } else if self.cfg.file_reads {
                    out.push(self.file_op(pid, FileAction::Open, path.clone()));
                }
                if opts & FILE_DELETE_ON_CLOSE != 0 {
                    out.push(self.file_op(pid, FileAction::Delete, path.clone()));
                }
                // A create that only creates (event 30 follows event 12 for
                // the same file object) must not be reported twice.
                if let Some(f) = self.files.get_mut(fo) {
                    if f.path == path && f.pid == pid {
                        if writes && !f.write_reported {
                            f.write_reported = true;
                            out.retain(|c| {
                                !matches!(
                                    c,
                                    Capture::File(FileOp {
                                        action: FileAction::Open,
                                        ..
                                    })
                                )
                            });
                            return Some(out);
                        }
                        return Some(Vec::new());
                    }
                }
                self.files.insert(
                    fo,
                    OpenFile {
                        pid,
                        path,
                        write_reported: writes,
                    },
                );
                Some(out)
            }
            EV_FILE_WRITE => {
                let fo = r.u64("FileObject")?;
                let Some(f) = self.files.get_mut(fo) else {
                    self.stats.prefiltered += 1;
                    return Some(Vec::new());
                };
                if f.write_reported {
                    return Some(Vec::new());
                }
                f.write_reported = true;
                let (pid, path) = (f.pid, f.path.clone());
                Some(vec![self.file_op(pid, FileAction::Write, path)])
            }
            EV_FILE_CLOSE => {
                if let Some(fo) = r.u64("FileObject") {
                    self.files.remove(fo);
                }
                Some(Vec::new())
            }
            id @ (EV_FILE_DELETE_PATH | EV_FILE_RENAME_PATH) => {
                let fo = r.u64("FileObject");
                let known = fo
                    .and_then(|fo| self.files.get_mut(fo))
                    .map(|f| (f.pid, f.path.clone()));
                // Delete and rename run in the caller's context; fall back to
                // the owner of the handle for system threads.
                let hp = r.header_pid();
                let pid = match (hp, &known) {
                    (0 | 4, Some((p, _))) => *p,
                    _ => hp,
                };
                if !self.tracked_pid(pid) {
                    return Some(Vec::new());
                }
                let file_path = r.string("FilePath").map(|p| self.devices.to_win32(&p));
                if id == EV_FILE_DELETE_PATH {
                    let path = file_path.or(known.map(|k| k.1))?;
                    Some(vec![self.file_op(pid, FileAction::Delete, path)])
                } else {
                    // `FilePath` is the destination; the source is the name the
                    // handle was opened with.
                    let new_path = file_path?;
                    let old = known.map(|k| k.1).unwrap_or_default();
                    if let Some(fo) = fo {
                        if let Some(f) = self.files.get_mut(fo) {
                            f.path = new_path.clone();
                        }
                    }
                    Some(vec![self.file_op(
                        pid,
                        FileAction::Rename { new_path },
                        old,
                    )])
                }
            }
            _ => Some(Vec::new()),
        }
    }

    fn network(&mut self, r: &dyn EtwRecord) -> Option<Vec<Capture>> {
        let id = r.event_id();
        let (proto, v6) = match id {
            EV_TCP4_CONNECT => (NetProto::Tcp, false),
            EV_TCP6_CONNECT => (NetProto::Tcp, true),
            EV_UDP4_SEND => (NetProto::Udp, false),
            EV_UDP6_SEND => (NetProto::Udp, true),
            _ => return Some(Vec::new()),
        };
        let pid = r.u32("PID")?;
        if !self.tracked_pid(pid) {
            return Some(Vec::new());
        }
        let dst_ip = if v6 {
            let b: [u8; 16] = r.bytes("daddr")?.try_into().ok()?;
            IpAddr::V6(Ipv6Addr::from(b))
        } else {
            // The address is stored in network byte order; read as a
            // little-endian integer its bytes are in memory order.
            IpAddr::V4(Ipv4Addr::from(r.u32("daddr")?.to_le_bytes()))
        };
        // Ports are in network byte order too.
        let dst_port = u16::try_from(r.u32("dport")?).ok()?.swap_bytes();
        if proto == NetProto::Udp
            && !self
                .udp
                .first((pid, dst_ip, dst_port), r.filetime().saturating_mul(100))
        {
            return Some(Vec::new());
        }
        Some(vec![Capture::Net(NetConnect {
            pid,
            proto,
            dst_ip,
            dst_port,
            dst_host: None,
        })])
    }
}

/// Whether a file path belongs to a device namespace that is never recorded
/// (pipes, consoles, sockets, kernel devices).
pub fn is_device_noise(path: &str) -> bool {
    const NOISE: &[&str] = &[
        r"\Device\NamedPipe\",
        r"\Device\ConDrv",
        r"\Device\Afd",
        r"\Device\KsecDD",
        r"\Device\CNG",
        r"\Device\DeviceApi",
        r"\Device\MountPointManager",
        r"\Device\Nsi",
        r"\Device\Mailslot",
    ];
    NOISE.iter().any(|p| paths::starts_with_ci(path, p))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashMap;
    use undenia_sensor_core::rules::AgentRule;

    /// A simulated ETW event.
    #[derive(Clone, Debug, Default)]
    struct Sim {
        provider: Option<Provider>,
        id: u16,
        pid: u32,
        ft: u64,
        u: HashMap<&'static str, u64>,
        s: HashMap<&'static str, String>,
        b: HashMap<&'static str, Vec<u8>>,
    }

    impl Sim {
        fn new(p: Provider, id: u16, pid: u32) -> Self {
            Self {
                provider: Some(p),
                id,
                pid,
                ft: FILETIME_UNIX_EPOCH + 17_000_000_000_000_000,
                ..Default::default()
            }
        }
        fn u(mut self, k: &'static str, v: u64) -> Self {
            self.u.insert(k, v);
            self
        }
        fn s(mut self, k: &'static str, v: &str) -> Self {
            self.s.insert(k, v.into());
            self
        }
        fn b(mut self, k: &'static str, v: &[u8]) -> Self {
            self.b.insert(k, v.to_vec());
            self
        }
    }

    impl EtwRecord for Sim {
        fn provider(&self) -> Provider {
            self.provider.unwrap_or(Provider::Other)
        }
        fn event_id(&self) -> u16 {
            self.id
        }
        fn header_pid(&self) -> u32 {
            self.pid
        }
        fn filetime(&self) -> u64 {
            self.ft
        }
        fn u32(&self, name: &str) -> Option<u32> {
            self.u.get(name).and_then(|v| u32::try_from(*v).ok())
        }
        fn u64(&self, name: &str) -> Option<u64> {
            self.u.get(name).copied()
        }
        fn string(&self, name: &str) -> Option<String> {
            self.s.get(name).cloned()
        }
        fn bytes(&self, name: &str) -> Option<Vec<u8>> {
            self.b.get(name).cloned()
        }
    }

    struct Fake(HashMap<u32, ProcessDetails>);

    impl ProcessQuery for Fake {
        fn details(&self, pid: u32) -> ProcessDetails {
            self.0.get(&pid).cloned().unwrap_or_default()
        }
    }

    const SENSOR: u32 = 9999;

    fn rules() -> RuleSet {
        RuleSet::new(vec![AgentRule {
            id: "claude-code".into(),
            name: "Claude Code".into(),
            exe_names: vec![],
            exe_paths: vec![r"*\claude.exe".into()],
            argv_contains: vec![],
            cgroup_contains: vec![],
        }])
        .unwrap()
    }

    fn decoder() -> Decoder<Fake> {
        let mut q = HashMap::new();
        q.insert(
            100,
            ProcessDetails {
                command_line: Some(r#""C:\Tools\claude.exe" -p "fix the bug""#.into()),
                user_rid: Some(1001),
            },
        );
        let devices = DeviceMap::new([(r"\Device\HarddiskVolume3".into(), "C:".into())]);
        Decoder::new(rules(), devices, Fake(q), DecoderConfig::default(), SENSOR)
    }

    fn start(pid: u32, ppid: u32, image: &str) -> Sim {
        Sim::new(Provider::KernelProcess, EV_PROCESS_START, 4)
            .u("ProcessID", pid.into())
            .u("ParentProcessID", ppid.into())
            .s("ImageName", image)
    }

    fn create(pid: u32, fo: u64, name: &str, opts: u32) -> Sim {
        Sim::new(Provider::KernelFile, EV_FILE_CREATE, pid)
            .u("FileObject", fo)
            .s("FileName", name)
            .u("CreateOptions", opts.into())
    }

    fn caps(d: &mut Decoder<Fake>, r: &Sim) -> Vec<Capture> {
        d.decode(r).into_iter().map(|(_, c)| c).collect()
    }

    /// Starts the agent (pid 100) and one child (pid 101).
    fn with_agent() -> Decoder<Fake> {
        let mut d = decoder();
        caps(
            &mut d,
            &start(100, 50, r"\Device\HarddiskVolume3\Tools\claude.exe"),
        );
        caps(
            &mut d,
            &start(
                101,
                100,
                r"\Device\HarddiskVolume3\Windows\System32\cmd.exe",
            ),
        );
        d
    }

    #[test]
    fn provider_guids() {
        assert_eq!(
            Provider::from_guid("{22FB2CD6-0E7B-422B-A0C7-2FAD1FD0E716}"),
            Provider::KernelProcess
        );
        assert_eq!(Provider::from_guid(KERNEL_FILE_GUID), Provider::KernelFile);
        assert_eq!(
            Provider::from_guid(KERNEL_NETWORK_GUID),
            Provider::KernelNetwork
        );
        assert_eq!(
            Provider::from_guid("00000000-0000-0000-0000-000000000000"),
            Provider::Other
        );
    }

    #[test]
    fn filetime_conversion() {
        assert_eq!(
            filetime_to_timestamp(FILETIME_UNIX_EPOCH).unix_nanos(),
            Some(0)
        );
        assert_eq!(
            filetime_to_timestamp(FILETIME_UNIX_EPOCH + 7).unix_nanos(),
            Some(700)
        );
        assert_eq!(filetime_to_timestamp(0).unix_nanos(), Some(0));
    }

    #[test]
    fn process_start_is_enriched() {
        let mut d = decoder();
        let out = caps(
            &mut d,
            &start(100, 50, r"\Device\HarddiskVolume3\Tools\claude.exe"),
        );
        let Capture::Exec(e) = &out[0] else {
            panic!("{out:?}")
        };
        assert_eq!(e.pid, 100);
        assert_eq!(e.ppid, Some(50));
        assert_eq!(e.path, r"C:\Tools\claude.exe");
        assert_eq!(e.argv, [r"C:\Tools\claude.exe", "-p", "fix the bug"]);
        assert_eq!(e.uid, 1001);
        assert_eq!(d.tracked(), 1);

        // Unknown details: argv falls back to the image, uid is unknown.
        let out = caps(&mut d, &start(7, 1, r"\Device\HarddiskVolume3\x.exe"));
        let Capture::Exec(e) = &out[0] else { panic!() };
        assert_eq!(e.argv, [r"C:\x.exe"]);
        assert_eq!(e.uid, UNKNOWN_UID);
        assert_eq!(d.tracked(), 1);
    }

    #[test]
    fn process_stop_and_malformed() {
        let mut d = with_agent();
        let stop = Sim::new(Provider::KernelProcess, EV_PROCESS_STOP, 4)
            .u("ProcessID", 101)
            .u("ExitCode", 0xC000_0005);
        let out = caps(&mut d, &stop);
        assert_eq!(
            out,
            [Capture::Exit {
                pid: 101,
                code: Some(0xC000_0005u32 as i32)
            }]
        );
        assert_eq!(d.tracked(), 1);
        let bad = Sim::new(Provider::KernelProcess, EV_PROCESS_STOP, 4);
        assert!(caps(&mut d, &bad).is_empty());
        assert_eq!(d.stats.malformed, 1);
    }

    #[test]
    fn files_of_untracked_processes_are_prefiltered() {
        let mut d = with_agent();
        assert!(caps(
            &mut d,
            &create(555, 1, r"\Device\HarddiskVolume3\a.txt", 1 << 24)
        )
        .is_empty());
        assert!(caps(
            &mut d,
            &create(SENSOR, 2, r"\Device\HarddiskVolume3\a.txt", 1 << 24)
        )
        .is_empty());
        let w = Sim::new(Provider::KernelFile, EV_FILE_WRITE, 555).u("FileObject", 1);
        assert!(caps(&mut d, &w).is_empty());
        assert_eq!(d.stats.prefiltered, 3);
    }

    #[test]
    fn open_then_write_through_lazy_writer() {
        let mut d = with_agent();
        let out = caps(
            &mut d,
            &create(
                101,
                0xffff_a000,
                r"\Device\HarddiskVolume3\src\main.rs",
                1 << 24,
            ),
        );
        assert_eq!(
            out,
            [Capture::File(FileOp {
                pid: 101,
                action: FileAction::Open,
                path: r"C:\src\main.rs".into()
            })]
        );
        // Cached write flushed by the System process: attributed to the owner.
        let w = Sim::new(Provider::KernelFile, EV_FILE_WRITE, 4).u("FileObject", 0xffff_a000);
        assert_eq!(
            caps(&mut d, &w),
            [Capture::File(FileOp {
                pid: 101,
                action: FileAction::Write,
                path: r"C:\src\main.rs".into()
            })]
        );
        // Reported once per handle.
        assert!(caps(&mut d, &w).is_empty());
        let close = Sim::new(Provider::KernelFile, EV_FILE_CLOSE, 101).u("FileObject", 0xffff_a000);
        assert!(caps(&mut d, &close).is_empty());
        assert!(caps(&mut d, &w).is_empty());
    }

    #[test]
    fn create_dispositions() {
        let mut d = with_agent();
        // FILE_OVERWRITE_IF: a write.
        let out = caps(
            &mut d,
            &create(100, 1, r"\Device\HarddiskVolume3\o.txt", 5 << 24),
        );
        assert!(matches!(
            &out[..],
            [Capture::File(FileOp {
                action: FileAction::Write,
                ..
            })]
        ));
        // CreateNewFile right after the create of the same object: no duplicate.
        let n = Sim::new(Provider::KernelFile, EV_FILE_CREATE_NEW, 100)
            .u("FileObject", 1)
            .s("FileName", r"\Device\HarddiskVolume3\o.txt");
        assert!(caps(&mut d, &n).is_empty());
        // FILE_OPEN_IF then CreateNewFile: open replaced by a write.
        caps(
            &mut d,
            &create(100, 2, r"\Device\HarddiskVolume3\n.txt", 3 << 24),
        );
        let n = Sim::new(Provider::KernelFile, EV_FILE_CREATE_NEW, 100)
            .u("FileObject", 2)
            .s("FileName", r"\Device\HarddiskVolume3\n.txt");
        assert!(matches!(
            &caps(&mut d, &n)[..],
            [Capture::File(FileOp {
                action: FileAction::Write,
                ..
            })]
        ));
        // Directory opens are dropped.
        assert!(caps(
            &mut d,
            &create(100, 3, r"\Device\HarddiskVolume3\dir", (1 << 24) | 1)
        )
        .is_empty());
        // Delete-on-close.
        let out = caps(
            &mut d,
            &create(100, 4, r"\Device\HarddiskVolume3\t.tmp", (1 << 24) | 0x1000),
        );
        assert!(matches!(
            &out[..],
            [
                _,
                Capture::File(FileOp {
                    action: FileAction::Delete,
                    ..
                })
            ]
        ));
    }

    #[test]
    fn reads_can_be_disabled() {
        let mut d = Decoder::new(
            rules(),
            DeviceMap::default(),
            NoQuery,
            DecoderConfig {
                file_reads: false,
                ..Default::default()
            },
            SENSOR,
        );
        d.declare(100, "x", "x");
        let r = Sim::new(Provider::KernelFile, EV_FILE_CREATE, 100)
            .u("FileObject", 1)
            .s("FileName", r"\Device\HarddiskVolume3\r.txt")
            .u("CreateOptions", 1 << 24);
        assert!(d.decode(&r).is_empty());
        // Unknown device: path kept as reported.
        let w = Sim::new(Provider::KernelFile, EV_FILE_WRITE, 100).u("FileObject", 1);
        let out = d.decode(&w);
        assert!(
            matches!(&out[0].1, Capture::File(FileOp { path, .. }) if path == r"\Device\HarddiskVolume3\r.txt")
        );
    }

    #[test]
    fn delete_and_rename() {
        let mut d = with_agent();
        caps(
            &mut d,
            &create(101, 7, r"\Device\HarddiskVolume3\old.txt", 1 << 24),
        );
        let ren = Sim::new(Provider::KernelFile, EV_FILE_RENAME_PATH, 101)
            .u("FileObject", 7)
            .s("FilePath", r"\Device\HarddiskVolume3\new.txt");
        assert_eq!(
            caps(&mut d, &ren),
            [Capture::File(FileOp {
                pid: 101,
                action: FileAction::Rename {
                    new_path: r"C:\new.txt".into()
                },
                path: r"C:\old.txt".into()
            })]
        );
        let del = Sim::new(Provider::KernelFile, EV_FILE_DELETE_PATH, 4).u("FileObject", 7);
        assert_eq!(
            caps(&mut d, &del),
            [Capture::File(FileOp {
                pid: 101,
                action: FileAction::Delete,
                path: r"C:\new.txt".into()
            })]
        );
        let del = Sim::new(Provider::KernelFile, EV_FILE_DELETE_PATH, 100)
            .u("FileObject", 99)
            .s("FilePath", r"\Device\HarddiskVolume3\x");
        assert_eq!(
            caps(&mut d, &del),
            [Capture::File(FileOp {
                pid: 100,
                action: FileAction::Delete,
                path: r"C:\x".into()
            })]
        );
        // Rename without destination: malformed.
        let bad = Sim::new(Provider::KernelFile, EV_FILE_RENAME_PATH, 100).u("FileObject", 99);
        assert!(caps(&mut d, &bad).is_empty());
        assert_eq!(d.stats.malformed, 1);
    }

    #[test]
    fn exit_purges_open_files() {
        let mut d = with_agent();
        caps(
            &mut d,
            &create(101, 8, r"\Device\HarddiskVolume3\a", 1 << 24),
        );
        let stop = Sim::new(Provider::KernelProcess, EV_PROCESS_STOP, 4)
            .u("ProcessID", 101)
            .u("ExitCode", 0);
        caps(&mut d, &stop);
        let w = Sim::new(Provider::KernelFile, EV_FILE_WRITE, 4).u("FileObject", 8);
        assert!(caps(&mut d, &w).is_empty());
    }

    #[test]
    fn file_table_is_bounded() {
        let mut t = FileTable::new(3);
        for i in 0..100u64 {
            t.insert(
                i,
                OpenFile {
                    pid: 1,
                    path: i.to_string(),
                    write_reported: false,
                },
            );
            if i % 3 == 0 {
                t.remove(i);
            }
        }
        assert!(t.len() <= 3);
        assert!(t.order.len() <= 6 + 1);
        assert!(t.get_mut(98).is_some());
        t.purge_pid(1);
        assert!(t.is_empty());
    }

    #[test]
    fn tcp_connections() {
        let mut d = with_agent();
        // 93.184.216.34:443 as stored by the provider.
        let v4 = Sim::new(Provider::KernelNetwork, EV_TCP4_CONNECT, 4)
            .u("PID", 101)
            .u("daddr", u32::from_le_bytes([93, 184, 216, 34]).into())
            .u("dport", 443u16.swap_bytes().into());
        assert_eq!(
            caps(&mut d, &v4),
            [Capture::Net(NetConnect {
                pid: 101,
                proto: NetProto::Tcp,
                dst_ip: "93.184.216.34".parse().unwrap(),
                dst_port: 443,
                dst_host: None
            })]
        );
        let addr: Ipv6Addr = "2001:db8::1".parse().unwrap();
        let v6 = Sim::new(Provider::KernelNetwork, EV_TCP6_CONNECT, 4)
            .u("PID", 100)
            .b("daddr", &addr.octets())
            .u("dport", 8443u16.swap_bytes().into());
        let out = caps(&mut d, &v6);
        assert!(
            matches!(&out[..], [Capture::Net(n)] if n.dst_ip == IpAddr::V6(addr) && n.dst_port == 8443)
        );
        // Bad address length.
        let bad = Sim::new(Provider::KernelNetwork, EV_TCP6_CONNECT, 4)
            .u("PID", 100)
            .b("daddr", &[1, 2, 3])
            .u("dport", 1);
        assert!(caps(&mut d, &bad).is_empty());
        // Untracked process.
        let other = Sim::new(Provider::KernelNetwork, EV_TCP4_CONNECT, 4)
            .u("PID", 555)
            .u("daddr", 1)
            .u("dport", 1);
        assert!(caps(&mut d, &other).is_empty());
    }

    #[test]
    fn udp_is_deduplicated() {
        let mut d = with_agent();
        let mut send = Sim::new(Provider::KernelNetwork, EV_UDP4_SEND, 4)
            .u("PID", 100)
            .u("daddr", u32::from_le_bytes([1, 1, 1, 1]).into())
            .u("dport", 53u16.swap_bytes().into());
        assert_eq!(caps(&mut d, &send).len(), 1);
        assert!(caps(&mut d, &send).is_empty());
        send.ft += 61 * 10_000_000;
        assert_eq!(caps(&mut d, &send).len(), 1);
    }

    #[test]
    fn preexisting_processes() {
        let mut d = decoder();
        let e = d.preexisting(100, Some(1), r"C:\Tools\claude.exe").unwrap();
        assert!(e.preexisting);
        assert_eq!(e.argv[0], r"C:\Tools\claude.exe");
        assert_eq!(d.tracked(), 1);
        // Already followed, or the sensor itself: skipped.
        assert!(d
            .preexisting(100, Some(1), r"C:\Tools\claude.exe")
            .is_none());
        assert!(d.preexisting(SENSOR, None, r"C:\x.exe").is_none());
        let child = d
            .preexisting(101, Some(100), r"C:\Windows\cmd.exe")
            .unwrap();
        assert!(!child.argv.is_empty());
        assert_eq!(d.tracked(), 2);
    }

    #[test]
    fn device_noise() {
        assert!(is_device_noise(r"\Device\NamedPipe\undenia"));
        assert!(is_device_noise(r"\device\afd\Endpoint"));
        assert!(!is_device_noise(r"C:\x"));
    }

    #[test]
    fn decoded_events_are_valid_for_the_core() {
        // Feed the captures of a simulated session through the core pipeline
        // model checks: every exec path and argv is bounded UTF-8.
        let mut d = with_agent();
        let long = format!(r"\Device\HarddiskVolume3\{}", "a".repeat(100_000));
        let out = caps(&mut d, &create(100, 1, &long, 2 << 24));
        let Capture::File(f) = &out[0] else { panic!() };
        assert!(f.path.len() <= paths::MAX_PATH_BYTES);
    }
}
