// SPDX-License-Identifier: Apache-2.0

//! From observations to chained, signed, buffered events.
//!
//! The pipeline runs on its own thread. Capture layers push [`Observed`]
//! values through a bounded queue ([`CaptureSender`]); when the queue is full
//! the observation is dropped and counted, and the pipeline later records a
//! `sensor.gap` event with the number of lost observations. The pipeline:
//!
//! 1. attributes each observation to an agent session or drops it;
//! 2. appends the event to the hash chain and writes it to the journal;
//! 3. signs a checkpoint every N events, every T seconds when there are new
//!    events, and at shutdown;
//! 4. writes `sensor.health` heartbeats;
//! 5. flushes the journal so that the uploader can send.
//!
//! Platform layers whose capture can run in several modes (Windows: ETW
//! alone, or ETW with the minifilter driver) report the mode at start
//! ([`PipelineConfig::capture_mode`]) and when it changes
//! ([`CaptureSender::capture_mode_changed`]). The mode is written in
//! `sensor.started`, `sensor.stopped` and every `sensor.health` event, and a
//! change is recorded at once as a signed `sensor.health` event that also
//! carries `previous_capture_mode` and `capture_mode_reason`.
//!
//! Some modes cannot see every occurrence and cannot count what they miss
//! (macOS without Endpoint Security samples the process table). Their names
//! are listed in [`PipelineConfig::best_effort_modes`]; while such a mode is
//! in force, every event built from a capture-layer observation (process,
//! file, network, tamper) and the `sensor.started`, `sensor.stopped` and
//! `sensor.health` events carry `"completeness": "best_effort"` (SPEC §6),
//! so that verifiers and consoles never present a partial capture as a
//! complete one. Events reported by SDKs are not marked.

use std::collections::VecDeque;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::mpsc::{Receiver, RecvTimeoutError, SyncSender, TrySendError};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::{Duration, Instant};

use serde_json::{json, Map, Value};
use undenia_format::{
    Agent, ChainWriter, Checkpoint, DeclaredGap, EventDraft, Kind, Timestamp, Uuid7,
};

use crate::error::{Result, SensorError};
use crate::health;
use crate::ids;
use crate::journal::{Journal, Record, Recovery};
use crate::keys::CheckpointSigner;
use crate::model::{Capture, FileAction, Observed};
use crate::redact::redact_argv;
use crate::stats::{valid_capture_mode, Stats, NONE};

/// `data` member that qualifies the capture of an event (SPEC §6).
pub const COMPLETENESS: &str = "completeness";
/// Value of [`COMPLETENESS`] for a capture that can miss events without
/// recording a `sensor.gap`.
pub const BEST_EFFORT: &str = "best_effort";
use crate::tracker::{ExecDecision, ProcessTracker};

/// Kind used for tampering attempts against the sensor (SPEC §6).
pub const KIND_TAMPER: &str = "sensor.tamper";

/// Agent id used for the sensor's own events.
pub const SENSOR_AGENT_ID: &str = "undenia-sensor";

/// Signals that stop or suspend a process.
const FATAL_SIGNALS: &[i32] = &[1, 2, 3, 6, 9, 15, 19, 20];

/// Message to the pipeline thread.
#[derive(Debug)]
pub enum Msg {
    /// An observation.
    Observed(Observed),
    /// The capture layer lost observations (e.g. kernel ring buffer full).
    Lost(u64),
    /// Declare a process as the root of an agent session (SDK registration).
    Declare {
        /// Process id.
        pid: u32,
        /// Agent family id.
        rule_id: String,
        /// Display name.
        name: String,
    },
    /// The capture mode changed (for example, the Windows minifilter went
    /// away and capture continues with ETW alone).
    CaptureMode {
        /// New mode (see [`valid_capture_mode`]).
        mode: String,
        /// Why it changed (short code, at most 64 bytes are kept).
        reason: String,
    },
    /// Stop: write `sensor.stopped`, a final checkpoint, and exit.
    Shutdown(String),
}

/// Producer side of the pipeline queue. Never blocks.
#[derive(Clone, Debug)]
pub struct CaptureSender {
    tx: SyncSender<Msg>,
    lost: Arc<AtomicU64>,
}

impl CaptureSender {
    /// Creates a sender and the matching receiver.
    pub fn channel(capacity: usize) -> (Self, Receiver<Msg>, Arc<AtomicU64>) {
        let (tx, rx) = std::sync::mpsc::sync_channel(capacity);
        let lost = Arc::new(AtomicU64::new(0));
        (
            Self {
                tx,
                lost: lost.clone(),
            },
            rx,
            lost,
        )
    }

    /// Queues an observation; returns `false` if the pipeline has stopped.
    /// A full queue drops the observation and counts it as lost.
    pub fn send(&self, o: Observed) -> bool {
        self.send_msg(Msg::Observed(o))
    }

    /// Queues any message without blocking.
    pub fn send_msg(&self, m: Msg) -> bool {
        match self.tx.try_send(m) {
            Ok(()) => true,
            Err(TrySendError::Full(_)) => {
                self.lost.fetch_add(1, Ordering::Relaxed);
                true
            }
            Err(TrySendError::Disconnected(_)) => false,
        }
    }

    /// Reports observations lost by the capture layer itself.
    pub fn lost(&self, n: u64) {
        self.lost.fetch_add(n, Ordering::Relaxed);
    }

    /// Reports a change of capture mode. Unlike observations, this message
    /// is never dropped: it blocks until queued (mode changes are rare).
    /// Returns `false` if the pipeline has stopped or the mode is invalid.
    pub fn capture_mode_changed(&self, mode: &str, reason: &str) -> bool {
        if !valid_capture_mode(mode) {
            return false;
        }
        self.tx
            .send(Msg::CaptureMode {
                mode: mode.to_owned(),
                reason: reason.to_owned(),
            })
            .is_ok()
    }

    /// Asks the pipeline to stop (blocks until queued).
    pub fn shutdown(&self, reason: impl Into<String>) -> bool {
        self.tx.send(Msg::Shutdown(reason.into())).is_ok()
    }
}

/// Pipeline settings.
#[derive(Clone, Debug)]
pub struct PipelineConfig {
    /// Checkpoint at least every N events.
    pub checkpoint_every_events: u64,
    /// Checkpoint at least this often when there are new events.
    pub checkpoint_every: Duration,
    /// Heartbeat interval.
    pub health_every: Duration,
    /// Housekeeping interval (journal flush, gap declaration).
    pub tick: Duration,
    /// Sensor version, host and OS for `sensor.started`/`sensor.stopped`.
    pub version: String,
    /// Host name.
    pub host: String,
    /// Operating system description.
    pub os: String,
    /// File events under these prefixes are dropped.
    pub exclude_path_prefixes: Vec<String>,
    /// Record read-only opens.
    pub file_reads: bool,
    /// Mask secrets in command lines.
    pub redact_argv: bool,
    /// Paths protected against agents.
    pub protected_paths: Vec<String>,
    /// Process id of the sensor.
    pub sensor_pid: u32,
    /// Resource usage sampler for `sensor.health`. Defaults to
    /// [`health::sample`] (procfs on Linux); other platform layers provide
    /// theirs (e.g. `GetProcessTimes` on Windows, `proc_pid_rusage` on macOS).
    pub usage: fn() -> health::Usage,
    /// Capture mode at start, written as `capture_mode` in `sensor.started`,
    /// `sensor.stopped` and `sensor.health` (Windows: `"etw"` or
    /// `"etw+minifilter"`). `None`: the member is omitted. An invalid value
    /// (see [`valid_capture_mode`]) is ignored.
    pub capture_mode: Option<String>,
    /// Capture modes that can miss events without recording a `sensor.gap`
    /// (macOS: `"userspace"`). While one of them is in force, events from
    /// capture layers carry `"completeness": "best_effort"`.
    pub best_effort_modes: Vec<String>,
}

impl Default for PipelineConfig {
    fn default() -> Self {
        Self {
            checkpoint_every_events: 1000,
            checkpoint_every: Duration::from_secs(10),
            health_every: Duration::from_secs(30),
            tick: Duration::from_millis(100),
            version: env!("CARGO_PKG_VERSION").into(),
            host: String::new(),
            os: std::env::consts::OS.into(),
            exclude_path_prefixes: Vec::new(),
            file_reads: true,
            redact_argv: true,
            protected_paths: Vec::new(),
            sensor_pid: std::process::id(),
            usage: health::sample,
            capture_mode: None,
            best_effort_modes: Vec::new(),
        }
    }
}

/// The pipeline state.
pub struct Pipeline {
    cfg: PipelineConfig,
    chain: ChainWriter,
    journal: Arc<Mutex<Journal>>,
    signer: Arc<dyn CheckpointSigner>,
    tracker: ProcessTracker,
    stats: Arc<Stats>,
    capture_lost: Arc<AtomicU64>,
    sensor_agent: Agent,
    since_checkpoint: u64,
    last_checkpoint_seq: Option<u64>,
    last_checkpoint_ms: u64,
    last_health_ms: u64,
    last_usage: health::Usage,
    pending_lost: u64,
    lag_marks: VecDeque<(u64, u64)>,
    tamper_kind: Kind,
    capture_mode: Option<String>,
}

impl std::fmt::Debug for Pipeline {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Pipeline")
            .field("sensor", &self.chain.sensor())
            .field("next_seq", &self.chain.next_seq())
            .finish_non_exhaustive()
    }
}

fn obj(v: Value) -> Map<String, Value> {
    match v {
        Value::Object(m) => m,
        _ => Map::new(),
    }
}

impl Pipeline {
    /// Builds the pipeline over a recovered journal and records the start of
    /// the sensor (with `sensor.gap` events for anything lost before).
    #[allow(clippy::too_many_arguments)]
    pub fn start(
        cfg: PipelineConfig,
        sensor: Uuid7,
        journal: Arc<Mutex<Journal>>,
        recovery: &Recovery,
        signer: Arc<dyn CheckpointSigner>,
        tracker: ProcessTracker,
        stats: Arc<Stats>,
        capture_lost: Arc<AtomicU64>,
        now: Timestamp,
        mono_ms: u64,
    ) -> Result<Self> {
        let chain = match recovery.head {
            Some((seq, hash)) => ChainWriter::resume(sensor, seq + 1, hash)?,
            None => ChainWriter::new(sensor),
        };
        let mut tracker = tracker;
        tracker.ignore_pid(cfg.sensor_pid);
        let last_usage = (cfg.usage)();
        let capture_mode = cfg.capture_mode.clone().filter(|m| valid_capture_mode(m));
        stats.set_capture_mode(capture_mode.as_deref());
        Stats::set(
            &stats.capture_best_effort,
            u64::from(
                capture_mode
                    .as_ref()
                    .is_some_and(|m| cfg.best_effort_modes.contains(m)),
            ),
        );
        let mut p = Self {
            cfg,
            chain,
            journal,
            signer,
            tracker,
            stats,
            capture_lost,
            sensor_agent: Agent::new(SENSOR_AGENT_ID, "Undenia sensor"),
            since_checkpoint: 0,
            last_checkpoint_seq: None,
            last_checkpoint_ms: mono_ms,
            last_health_ms: mono_ms,
            last_usage,
            pending_lost: 0,
            lag_marks: VecDeque::new(),
            tamper_kind: Kind::parse(KIND_TAMPER)?,
            capture_mode,
        };
        if let Some((seq, _)) = recovery.head {
            Stats::set(&p.stats.head_seq, seq);
        }
        for &(from, to) in &recovery.holes {
            p.write_gap(from, to, "buffer_corruption", 0, now, true)?;
        }
        if !recovery.fresh && !recovery.clean_shutdown {
            let s = p.chain.next_seq();
            p.write_gap(s, s, "crash", 0, now, true)?;
        }
        let mut data = p.sensor_data();
        data.insert("resumed".into(), Value::Bool(recovery.head.is_some()));
        if recovery.truncated_bytes > 0 {
            data.insert(
                "buffer_truncated_bytes".into(),
                Value::from(recovery.truncated_bytes),
            );
        }
        p.append(Kind::SensorStarted, p.sensor_agent.clone(), data, now, true)?;
        p.checkpoint(now, mono_ms)?;
        p.lock()?.sync()?;
        Ok(p)
    }

    fn sensor_data(&self) -> Map<String, Value> {
        let mut m = obj(json!({
            "version": self.cfg.version,
            "host": self.cfg.host,
            "os": self.cfg.os,
        }));
        self.insert_capture_mode(&mut m);
        m
    }

    fn insert_capture_mode(&self, m: &mut Map<String, Value>) {
        if let Some(mode) = &self.capture_mode {
            m.insert("capture_mode".into(), Value::String(mode.clone()));
        }
        self.mark_completeness(m);
    }

    /// Whether the capture mode in force can miss events without recording
    /// a `sensor.gap`.
    pub fn best_effort(&self) -> bool {
        self.capture_mode
            .as_ref()
            .is_some_and(|m| self.cfg.best_effort_modes.contains(m))
    }

    /// Adds `"completeness": "best_effort"` while a best-effort mode is in
    /// force.
    fn mark_completeness(&self, m: &mut Map<String, Value>) {
        if self.best_effort() {
            m.insert(COMPLETENESS.into(), Value::String(BEST_EFFORT.into()));
        }
    }

    /// Current capture mode.
    pub fn capture_mode(&self) -> Option<&str> {
        self.capture_mode.as_deref()
    }

    fn lock(&self) -> Result<MutexGuard<'_, Journal>> {
        self.journal
            .lock()
            .map_err(|_| SensorError::Journal("journal lock poisoned".into()))
    }

    /// The chain writer (for tests and diagnostics).
    pub fn chain(&self) -> &ChainWriter {
        &self.chain
    }

    /// The process tracker.
    pub fn tracker(&self) -> &ProcessTracker {
        &self.tracker
    }

    fn write_gap(
        &mut self,
        from: u64,
        to: u64,
        reason: &str,
        lost: u64,
        now: Timestamp,
        priority: bool,
    ) -> Result<bool> {
        let gap = DeclaredGap {
            from_seq: from,
            to_seq: to,
            reason: reason.into(),
        };
        let mut data = gap.to_data();
        if lost > 0 {
            data.insert("lost".into(), Value::from(lost));
        }
        let ok = self.append(
            Kind::SensorGap,
            self.sensor_agent.clone(),
            data,
            now,
            priority,
        )?;
        if ok {
            Stats::add(&self.stats.gaps, 1);
        }
        Ok(ok)
    }

    /// Appends one event. Returns `Ok(false)` if the journal is full; the
    /// caller decides whether that is a lost observation.
    fn append(
        &mut self,
        kind: Kind,
        agent: Agent,
        data: Map<String, Value>,
        time: Timestamp,
        priority: bool,
    ) -> Result<bool> {
        let draft = EventDraft {
            id: ids::new_uuid7()?,
            time,
            kind,
            agent,
            data,
        };
        let mut next = self.chain.clone();
        let event = next.append(draft)?;
        let record = Record::Event {
            seq: event.seq,
            jcs: event.to_jcs(),
        };
        let written = {
            let mut j = self.lock()?;
            let ok = j.append(&record, priority)?;
            Stats::set(&self.stats.buffer_bytes, j.bytes());
            ok
        };
        if !written {
            return Ok(false);
        }
        self.chain = next;
        self.since_checkpoint += 1;
        Stats::set(&self.stats.head_seq, event.seq);
        if self.lag_marks.len() < 4096
            && self
                .lag_marks
                .back()
                .is_none_or(|&(s, _)| event.seq >= s + 32)
        {
            self.lag_marks.push_back((event.seq, ids::unix_ms()));
        }
        Ok(true)
    }

    fn record(
        &mut self,
        kind: Kind,
        agent: Agent,
        data: Map<String, Value>,
        now: Timestamp,
        mono_ms: u64,
    ) -> Result<()> {
        // Declare earlier losses before anything new; while the buffer is
        // still full this fails and the new observation is lost as well.
        self.flush_lost(now, false)?;
        if self.pending_lost == 0 && self.append(kind, agent, data, now, false)? {
            Stats::add(&self.stats.recorded, 1);
        } else {
            self.pending_lost += 1;
            Stats::add(&self.stats.lost, 1);
        }
        if self.since_checkpoint >= self.cfg.checkpoint_every_events {
            self.checkpoint(now, mono_ms)?;
        }
        Ok(())
    }

    /// Records an event that may use the reserve (tampering attempts).
    fn record_important(
        &mut self,
        kind: Kind,
        agent: Agent,
        data: Map<String, Value>,
        now: Timestamp,
        mono_ms: u64,
    ) -> Result<()> {
        self.flush_lost(now, true)?;
        if self.append(kind, agent, data, now, true)? {
            Stats::add(&self.stats.recorded, 1);
        } else {
            self.pending_lost += 1;
            Stats::add(&self.stats.lost, 1);
        }
        if self.since_checkpoint >= self.cfg.checkpoint_every_events {
            self.checkpoint(now, mono_ms)?;
        }
        Ok(())
    }

    /// Writes a `sensor.gap` for pending losses. `priority` lets it use the
    /// reserve (shutdown); otherwise it waits until the buffer has room.
    fn flush_lost(&mut self, now: Timestamp, priority: bool) -> Result<()> {
        let n = self.pending_lost;
        if n == 0 {
            return Ok(());
        }
        let s = self.chain.next_seq();
        if self.write_gap(s, s, "buffer_overflow", n, now, priority)? {
            self.pending_lost = 0;
        }
        Ok(())
    }

    /// Signs the current head if it changed since the last checkpoint.
    pub fn checkpoint(&mut self, now: Timestamp, mono_ms: u64) -> Result<()> {
        self.last_checkpoint_ms = mono_ms;
        let Some((seq, head)) = self.chain.head() else {
            return Ok(());
        };
        if self.last_checkpoint_seq == Some(seq) {
            return Ok(());
        }
        let cp = Checkpoint::sign_with(self.chain.sensor(), seq, head, now, self.signer.as_ref())?;
        let ok = self.lock()?.append(
            &Record::Checkpoint {
                seq,
                jcs: cp.to_jcs(),
            },
            true,
        )?;
        if ok {
            self.last_checkpoint_seq = Some(seq);
            self.since_checkpoint = 0;
            Stats::add(&self.stats.checkpoints, 1);
        } else {
            tracing::warn!("buffer full: checkpoint at seq {seq} not written");
        }
        Ok(())
    }

    fn exclude(&self, path: &str) -> bool {
        self.cfg
            .exclude_path_prefixes
            .iter()
            .any(|p| path.starts_with(p.as_str()))
    }

    fn protected(&self, path: &str) -> bool {
        self.cfg
            .protected_paths
            .iter()
            .any(|p| path.starts_with(p.as_str()))
    }

    /// Handles one observation.
    pub fn handle(&mut self, o: Observed, mono_ms: u64) -> Result<()> {
        Stats::add(&self.stats.observed, 1);
        let now = o.time;
        match o.capture {
            Capture::Fork {
                parent_pid,
                child_pid,
            } => {
                if self.tracker.on_fork(parent_pid, child_pid).is_none() {
                    Stats::add(&self.stats.filtered, 1);
                }
            }
            Capture::Exec(info) => {
                let (session, root) = match self.tracker.on_exec(&info) {
                    ExecDecision::Ignore => {
                        Stats::add(&self.stats.filtered, 1);
                        return Ok(());
                    }
                    ExecDecision::NewRoot(s) => (s, true),
                    ExecDecision::Descendant(s) => (s, false),
                };
                let argv = if self.cfg.redact_argv {
                    redact_argv(&info.argv).0
                } else {
                    info.argv.clone()
                };
                let mut data = obj(json!({
                    "pid": info.pid,
                    "ppid": info.ppid.unwrap_or(0),
                    "path": info.path,
                    "argv": argv,
                    "uid": info.uid,
                    "cwd": info.cwd.clone().unwrap_or_default(),
                    "agent_root": root,
                }));
                if info.argv_truncated {
                    data.insert("argv_truncated".into(), Value::Bool(true));
                }
                if info.preexisting {
                    data.insert("preexisting".into(), Value::Bool(true));
                }
                if let Some(c) = &info.cgroup {
                    data.insert("cgroup".into(), Value::String(c.clone()));
                }
                self.mark_completeness(&mut data);
                self.record(Kind::ProcessExec, session.agent.clone(), data, now, mono_ms)?;
            }
            Capture::ThreadExit { tid } => {
                self.tracker.on_exit(tid);
            }
            Capture::Exit { pid, code } => match self.tracker.on_exit(pid) {
                Some(s) => {
                    let mut data = obj(json!({"pid": pid, "code": code.unwrap_or(-1)}));
                    if code.is_none() {
                        data.insert("code_unknown".into(), Value::Bool(true));
                    }
                    self.mark_completeness(&mut data);
                    self.record(Kind::ProcessExit, s.agent.clone(), data, now, mono_ms)?;
                }
                None => Stats::add(&self.stats.filtered, 1),
            },
            Capture::File(op) => {
                let Some(s) = self.tracker.session_of(op.pid).cloned() else {
                    Stats::add(&self.stats.filtered, 1);
                    return Ok(());
                };
                let new_path = match &op.action {
                    FileAction::Rename { new_path } => Some(new_path.as_str()),
                    _ => None,
                };
                let writes = !matches!(op.action, FileAction::Open);
                if writes
                    && (self.protected(&op.path) || new_path.is_some_and(|p| self.protected(p)))
                {
                    let mut data = obj(json!({
                        "action": "file",
                        "pid": op.pid,
                        "path": op.path,
                    }));
                    if let Some(np) = new_path {
                        data.insert("new_path".into(), Value::String(np.into()));
                    }
                    self.mark_completeness(&mut data);
                    Stats::add(&self.stats.tamper, 1);
                    let kind = self.tamper_kind.clone();
                    self.record_important(kind, s.agent.clone(), data, now, mono_ms)?;
                }
                if self.exclude(&op.path) && new_path.is_none_or(|p| self.exclude(p)) {
                    Stats::add(&self.stats.filtered, 1);
                    return Ok(());
                }
                let (kind, mut data) = match &op.action {
                    FileAction::Open if !self.cfg.file_reads => {
                        Stats::add(&self.stats.filtered, 1);
                        return Ok(());
                    }
                    FileAction::Open => {
                        (Kind::FileOpen, obj(json!({"pid": op.pid, "path": op.path})))
                    }
                    FileAction::Write => (
                        Kind::FileWrite,
                        obj(json!({"pid": op.pid, "path": op.path})),
                    ),
                    FileAction::Delete => (
                        Kind::FileDelete,
                        obj(json!({"pid": op.pid, "path": op.path})),
                    ),
                    FileAction::Rename { .. } => (
                        Kind::FileRename,
                        obj(json!({"pid": op.pid, "path": op.path})),
                    ),
                };
                if let Some(np) = new_path {
                    data.insert("new_path".into(), Value::String(np.into()));
                }
                self.mark_completeness(&mut data);
                self.record(kind, s.agent.clone(), data, now, mono_ms)?;
            }
            Capture::Net(n) => {
                let Some(s) = self.tracker.session_of(n.pid).cloned() else {
                    Stats::add(&self.stats.filtered, 1);
                    return Ok(());
                };
                let mut data = obj(json!({
                    "pid": n.pid,
                    "proto": n.proto.as_str(),
                    "dst_ip": n.dst_ip.to_string(),
                    "dst_port": n.dst_port,
                }));
                if let Some(h) = n.dst_host {
                    data.insert("dst_host".into(), Value::String(h));
                }
                self.mark_completeness(&mut data);
                self.record(Kind::NetConnect, s.agent.clone(), data, now, mono_ms)?;
            }
            Capture::Signal(sig) => {
                if sig.target_pid != self.cfg.sensor_pid || !FATAL_SIGNALS.contains(&sig.signal) {
                    Stats::add(&self.stats.filtered, 1);
                    return Ok(());
                }
                let agent = match self.tracker.session_of(sig.sender_pid) {
                    Some(s) => s.agent.clone(),
                    // Signals from non-agent processes (systemd, an
                    // administrator) are recorded too, under the sensor.
                    None => self.sensor_agent.clone(),
                };
                Stats::add(&self.stats.tamper, 1);
                let mut data = obj(json!({
                    "action": "signal",
                    "signal": sig.signal,
                    "sender_pid": sig.sender_pid,
                    "target_pid": sig.target_pid,
                }));
                self.mark_completeness(&mut data);
                let kind = self.tamper_kind.clone();
                self.record_important(kind, agent, data, now, mono_ms)?;
                // Make it durable at once: the next signal may be SIGKILL.
                self.lock()?.sync()?;
            }
            Capture::App(app) => {
                let agent = match app.peer.pid.and_then(|p| self.tracker.session_of(p)) {
                    Some(s) => s.agent.clone(),
                    None => Agent::new(
                        format!("sdk:uid:{}", app.peer.uid),
                        app.agent_name.clone().unwrap_or_default(),
                    ),
                };
                let mut data = app.data;
                if let Some(pid) = app.peer.pid {
                    data.insert("peer_pid".into(), Value::from(pid));
                }
                data.insert("peer_uid".into(), Value::from(app.peer.uid));
                Stats::add(&self.stats.sdk_accepted, 1);
                self.record(app.kind, agent, data, now, mono_ms)?;
            }
        }
        Stats::set(&self.stats.tracked_processes, self.tracker.tracked() as u64);
        Ok(())
    }

    /// Handles a pipeline message other than shutdown.
    pub fn handle_msg(&mut self, m: Msg, mono_ms: u64) -> Result<()> {
        match m {
            Msg::Observed(o) => self.handle(o, mono_ms),
            Msg::Lost(n) => {
                self.pending_lost += n;
                Stats::add(&self.stats.lost, n);
                Ok(())
            }
            Msg::Declare { pid, rule_id, name } => {
                self.tracker.declare(pid, &rule_id, &name);
                Ok(())
            }
            Msg::CaptureMode { mode, reason } => {
                self.set_capture_mode(&mode, &reason, ids::now(), mono_ms)
            }
            Msg::Shutdown(_) => Ok(()),
        }
    }

    /// Records a change of capture mode: updates the health metrics and
    /// writes a `sensor.health` event at once, with `capture_mode`,
    /// `previous_capture_mode` and `capture_mode_reason`. An invalid mode
    /// is refused; reporting the current mode again writes nothing.
    pub fn set_capture_mode(
        &mut self,
        mode: &str,
        reason: &str,
        now: Timestamp,
        mono_ms: u64,
    ) -> Result<()> {
        if !valid_capture_mode(mode) {
            return Err(SensorError::Config(format!(
                "invalid capture mode {:?}",
                mode.chars().take(64).collect::<String>()
            )));
        }
        if self.capture_mode.as_deref() == Some(mode) {
            return Ok(());
        }
        let previous = self.capture_mode.replace(mode.to_owned());
        self.stats.set_capture_mode(Some(mode));
        Stats::set(
            &self.stats.capture_best_effort,
            u64::from(self.best_effort()),
        );
        let mut extra = Map::new();
        extra.insert(
            "previous_capture_mode".into(),
            previous.map_or(Value::Null, Value::String),
        );
        let reason: String = reason
            .chars()
            .filter(|c| !c.is_control())
            .take(64)
            .collect();
        extra.insert("capture_mode_reason".into(), Value::String(reason));
        self.health_with(now, mono_ms, extra)
    }

    /// Periodic housekeeping.
    pub fn tick(&mut self, now: Timestamp, mono_ms: u64) -> Result<()> {
        let lost = self.capture_lost.swap(0, Ordering::Relaxed);
        if lost > 0 {
            self.pending_lost += lost;
            Stats::add(&self.stats.lost, lost);
        }
        self.flush_lost(now, false)?;
        let has_new = self
            .chain
            .head()
            .is_some_and(|(s, _)| self.last_checkpoint_seq != Some(s));
        if has_new
            && mono_ms.saturating_sub(self.last_checkpoint_ms)
                >= self.cfg.checkpoint_every.as_millis() as u64
        {
            self.checkpoint(now, mono_ms)?;
        }
        if mono_ms.saturating_sub(self.last_health_ms) >= self.cfg.health_every.as_millis() as u64 {
            self.health(now, mono_ms)?;
        }
        let mut j = self.lock()?;
        j.sync()?;
        Stats::set(&self.stats.buffer_bytes, j.bytes());
        Stats::set(&self.stats.last_tick_ms, ids::unix_ms());
        Ok(())
    }

    fn health(&mut self, now: Timestamp, mono_ms: u64) -> Result<()> {
        self.health_with(now, mono_ms, Map::new())
    }

    fn health_with(
        &mut self,
        now: Timestamp,
        mono_ms: u64,
        extra: Map<String, Value>,
    ) -> Result<()> {
        let wall_us = mono_ms
            .saturating_sub(self.last_health_ms)
            .saturating_mul(1000);
        self.last_health_ms = mono_ms;
        let usage = (self.cfg.usage)();
        let cpu = health::cpu_pct_x100(self.last_usage, usage, wall_us);
        self.last_usage = usage;
        let acked = Stats::get(&self.stats.acked_seq);
        if acked != NONE {
            while self.lag_marks.front().is_some_and(|&(s, _)| s <= acked) {
                self.lag_marks.pop_front();
            }
        }
        let lag = self
            .lag_marks
            .front()
            .map_or(0, |&(_, t)| ids::unix_ms().saturating_sub(t));
        Stats::set(&self.stats.send_lag_ms, lag);
        let buffer = self.lock()?.bytes();
        let mut data = obj(json!({
            "cpu_pct_x100": cpu,
            "rss_bytes": usage.rss_bytes,
            "buffer_bytes": buffer,
            "send_lag_ms": lag,
            "tracked_processes": self.tracker.tracked(),
            "agent_sessions": self.tracker.active_sessions(),
            "lost_total": Stats::get(&self.stats.lost),
        }));
        self.insert_capture_mode(&mut data);
        data.extend(extra);
        self.append(
            Kind::SensorHealth,
            self.sensor_agent.clone(),
            data,
            now,
            true,
        )?;
        if self.since_checkpoint >= self.cfg.checkpoint_every_events {
            self.checkpoint(now, mono_ms)?;
        }
        Ok(())
    }

    /// Records the stop, signs the final checkpoint and marks a clean
    /// shutdown.
    pub fn shutdown(&mut self, reason: &str, now: Timestamp, mono_ms: u64) -> Result<()> {
        self.flush_lost(now, true)?;
        let mut data = self.sensor_data();
        data.insert(
            "reason".into(),
            Value::String(reason.chars().take(256).collect()),
        );
        self.append(
            Kind::SensorStopped,
            self.sensor_agent.clone(),
            data,
            now,
            true,
        )?;
        self.checkpoint(now, mono_ms)?;
        self.lock()?.mark_clean()
    }

    /// Runs the pipeline loop until shutdown or until every sender is gone.
    pub fn run(mut self, rx: Receiver<Msg>) -> Result<()> {
        let base = Instant::now();
        let mono = || base.elapsed().as_millis() as u64;
        let mut last_tick = 0u64;
        let tick_ms = self.cfg.tick.as_millis().max(1) as u64;
        loop {
            let reason = match rx.recv_timeout(self.cfg.tick) {
                Ok(Msg::Shutdown(r)) => Some(r),
                Ok(m) => {
                    if let Err(e) = self.handle_msg(m, mono()) {
                        tracing::warn!(error = %e, "observation not recorded");
                    }
                    None
                }
                Err(RecvTimeoutError::Timeout) => None,
                Err(RecvTimeoutError::Disconnected) => Some("capture stopped".into()),
            };
            if let Some(r) = reason {
                return self.shutdown(&r, ids::now(), mono());
            }
            let m = mono();
            if m.saturating_sub(last_tick) >= tick_ms {
                last_tick = m;
                self.tick(ids::now(), m)?;
            }
        }
    }
}
