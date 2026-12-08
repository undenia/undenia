// SPDX-License-Identifier: Apache-2.0

//! The evidence recorder: chains events with `undenia-format`, signs
//! checkpoints with the gateway key, appends everything to a local journal
//! and keeps a bounded queue of lines for the sink.
//!
//! When the sink is unreachable for long, the oldest queued lines are dropped
//! and the loss is recorded in the chain itself as a `sensor.gap` event, as
//! the format requires. The local journal keeps every line until rotation.

use std::collections::VecDeque;
use std::fs::{File, OpenOptions};
use std::io::{BufRead, BufReader, Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, MutexGuard};

use ed25519_dalek::SigningKey;
use serde_json::{json, Map, Value};
use tokio::sync::Notify;
use undenia_format::{
    Agent, ChainWriter, Event, EventDraft, Hash256, Kind, Line, PublicKey, Uuid7, MAX_LINE_BYTES,
};
use zeroize::Zeroizing;

use crate::blob::{create_private_dir, hex, private_file, BlobStore};
use crate::config::RecordingConfig;
use crate::error::RecordError;
use crate::redact::Redactor;
use crate::util::{new_uuid7, now_timestamp, sha256_b64};

/// Agent identifier used for the gateway's own events.
pub const GATEWAY_AGENT_ID: &str = "undenia-gateway";
const CURRENT: &str = "current.jsonl";

/// A line waiting for the sink.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct QueuedLine {
    /// Position in the queue, increasing.
    pub qid: u64,
    /// `seq` of the event, or of the checkpoint head.
    pub seq: u64,
    /// Whether this is a checkpoint.
    pub checkpoint: bool,
    /// Canonical JSON.
    pub jcs: Vec<u8>,
}

/// A stored body.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct BodyRef {
    /// SHA-256 of the stored (redacted) body, base64url.
    pub sha256: String,
    /// Size of the original body in bytes.
    pub bytes: u64,
    /// Secrets replaced before hashing and storage.
    pub redactions: u64,
    /// Whether the encrypted body was stored.
    pub stored: bool,
}

impl BodyRef {
    /// Adds the reference to event data under `prefix` (`body`, `args`...).
    pub fn insert_into(&self, data: &mut Map<String, Value>, prefix: &str) {
        data.insert(format!("{prefix}_sha256"), json!(self.sha256));
        data.insert(format!("{prefix}_bytes"), json!(self.bytes));
        data.insert(format!("{prefix}_stored"), json!(self.stored));
        if self.redactions > 0 {
            data.insert(format!("{prefix}_redactions"), json!(self.redactions));
        }
    }
}

struct Inner {
    chain: ChainWriter,
    journal: File,
    journal_bytes: u64,
    queue: VecDeque<QueuedLine>,
    next_qid: u64,
    since_checkpoint: u64,
    dropped: Option<(u64, u64)>,
    closed: bool,
}

/// Chains, signs, journals and queues evidence.
pub struct Recorder {
    inner: Mutex<Inner>,
    key: Zeroizing<[u8; 32]>,
    sensor: Uuid7,
    dir: PathBuf,
    cfg: RecordingConfig,
    blobs: Option<BlobStore>,
    redactor: Redactor,
    /// Woken when lines are queued.
    pub wake: Notify,
    /// Exclusive lock on the data directory, held for the recorder's life.
    _lock: File,
    /// Events being finalized off the request path (for example the response
    /// record written after a stream ends). Shutdown waits for them so that
    /// no evidence is lost when the gateway stops.
    pending: std::sync::atomic::AtomicUsize,
}

/// Keeps [`Recorder::pending`] raised while a deferred record is in flight.
#[derive(Debug)]
pub struct PendingRecord(Arc<Recorder>);

impl Drop for PendingRecord {
    fn drop(&mut self) {
        self.0
            .pending
            .fetch_sub(1, std::sync::atomic::Ordering::AcqRel);
    }
}

impl std::fmt::Debug for Recorder {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Recorder")
            .field("sensor", &self.sensor.to_string())
            .finish()
    }
}

impl Recorder {
    /// Opens the recorder in `data_dir`, resuming the chain from the journal.
    pub fn open(
        data_dir: &Path,
        signing_key: Zeroizing<[u8; 32]>,
        cfg: RecordingConfig,
        body_key: Option<Zeroizing<[u8; 32]>>,
        redactor: Redactor,
    ) -> Result<Arc<Self>, RecordError> {
        create_private_dir(data_dir)?;
        // One recorder per data directory: two writers would fork the chain.
        let lock = OpenOptions::new()
            .create(true)
            .truncate(false)
            .write(true)
            .open(data_dir.join("lock"))?;
        lock.try_lock().map_err(|_| {
            std::io::Error::new(
                std::io::ErrorKind::WouldBlock,
                "data directory is in use by another gateway",
            )
        })?;
        let jdir = data_dir.join("journal");
        create_private_dir(&jdir)?;
        let blobs = match (cfg.store_bodies, body_key) {
            (true, Some(k)) => Some(BlobStore::open(&data_dir.join("blobs"), &k)?),
            (true, None) => return Err(RecordError::Crypto),
            (false, _) => None,
        };

        let (sensor, chain) = resume(data_dir, &jdir)?;
        let path = jdir.join(CURRENT);
        let mut o = OpenOptions::new();
        o.append(true).create(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            o.mode(0o600);
        }
        let journal = o.open(&path)?;
        let journal_bytes = journal.metadata()?.len();

        let rec = Arc::new(Self {
            inner: Mutex::new(Inner {
                chain,
                journal,
                journal_bytes,
                queue: VecDeque::new(),
                next_qid: 0,
                since_checkpoint: 0,
                dropped: None,
                closed: false,
            }),
            key: signing_key,
            sensor,
            dir: data_dir.to_path_buf(),
            cfg,
            blobs,
            redactor,
            wake: Notify::new(),
            _lock: lock,
            pending: std::sync::atomic::AtomicUsize::new(0),
        });
        Ok(rec)
    }

    /// The gateway's sensor identifier.
    pub fn sensor(&self) -> Uuid7 {
        self.sensor
    }

    /// The gateway's public key, to register with the platform.
    pub fn public_key(&self) -> PublicKey {
        PublicKey(SigningKey::from_bytes(&self.key).verifying_key().to_bytes())
    }

    /// Directory of the local journal.
    pub fn journal_dir(&self) -> PathBuf {
        self.dir.join("journal")
    }

    /// The redactor applied to bodies.
    pub fn redactor(&self) -> &Redactor {
        &self.redactor
    }

    fn lock(&self) -> MutexGuard<'_, Inner> {
        // A poisoned lock means a panic while holding it; the chain state is
        // still consistent because every mutation is completed before writes.
        self.inner.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// Records the gateway start.
    pub fn record_started(&self) -> Result<Event, RecordError> {
        let mut data = Map::new();
        data.insert("version".into(), json!(env!("CARGO_PKG_VERSION")));
        data.insert("host".into(), json!(hostname()));
        data.insert("os".into(), json!(std::env::consts::OS));
        data.insert("component".into(), json!("gateway"));
        self.record(Kind::SensorStarted, &gateway_agent(), data)
    }

    /// Redacts, hashes and (if enabled) stores a body.
    pub fn store_body(&self, body: &[u8]) -> Result<BodyRef, RecordError> {
        let red = self.redactor.redact(body);
        let sha256 = sha256_b64(&red.body);
        let stored = match &self.blobs {
            Some(b) => {
                b.put(&red.body)?;
                true
            }
            None => false,
        };
        Ok(BodyRef {
            sha256,
            bytes: body.len() as u64,
            redactions: red.count as u64,
            stored,
        })
    }

    /// Reads a stored body (for local tools and tests).
    pub fn read_body(&self, sha256_b64: &str) -> Result<Option<Vec<u8>>, RecordError> {
        let Some(b) = &self.blobs else {
            return Ok(None);
        };
        let h = Hash256::from_b64(sha256_b64)?;
        b.get(h.as_bytes())
    }

    /// Appends one event to the chain.
    pub fn record(
        &self,
        kind: Kind,
        agent: &Agent,
        data: Map<String, Value>,
    ) -> Result<Event, RecordError> {
        let mut g = self.lock();
        if g.closed {
            return Err(RecordError::Closed);
        }
        let event = self.append_locked(&mut g, kind, agent.clone(), data)?;
        if g.since_checkpoint >= self.cfg.checkpoint_every_events {
            self.checkpoint_locked(&mut g)?;
        }
        drop(g);
        self.wake.notify_one();
        Ok(event)
    }

    fn append_locked(
        &self,
        g: &mut Inner,
        kind: Kind,
        agent: Agent,
        data: Map<String, Value>,
    ) -> Result<Event, RecordError> {
        let time = now_timestamp().ok_or(RecordError::Closed)?;
        // Build on a copy so that a failed journal write leaves the chain
        // unchanged.
        let mut chain = g.chain.clone();
        let event = chain.append(EventDraft {
            id: new_uuid7(),
            time,
            kind,
            agent,
            data,
        })?;
        let jcs = event.to_jcs();
        write_line(&mut g.journal, &jcs)?;
        g.journal_bytes += jcs.len() as u64 + 1;
        g.chain = chain;
        g.since_checkpoint += 1;
        self.enqueue_locked(g, event.seq, false, jcs);
        Ok(event)
    }

    fn enqueue_locked(&self, g: &mut Inner, seq: u64, checkpoint: bool, jcs: Vec<u8>) {
        while g.queue.len() >= self.cfg.buffer_max_lines {
            if let Some(old) = g.queue.pop_front() {
                if !old.checkpoint {
                    g.dropped = Some(match g.dropped {
                        Some((a, b)) => (a.min(old.seq), b.max(old.seq)),
                        None => (old.seq, old.seq),
                    });
                }
            }
        }
        let qid = g.next_qid;
        g.next_qid += 1;
        g.queue.push_back(QueuedLine {
            qid,
            seq,
            checkpoint,
            jcs,
        });
    }

    fn checkpoint_locked(&self, g: &mut Inner) -> Result<(), RecordError> {
        if g.since_checkpoint == 0 {
            return Ok(());
        }
        let time = now_timestamp().ok_or(RecordError::Closed)?;
        let key = SigningKey::from_bytes(&self.key);
        let cp = g.chain.checkpoint(time, &key)?;
        let jcs = cp.to_jcs();
        write_line(&mut g.journal, &jcs)?;
        g.journal.sync_data()?;
        g.journal_bytes += jcs.len() as u64 + 1;
        g.since_checkpoint = 0;
        self.enqueue_locked(g, cp.seq, true, jcs.clone());
        write_head(&self.dir, &self.sensor, cp.seq, &cp.head)?;
        if g.journal_bytes >= self.cfg.journal_max_bytes {
            self.rotate_locked(g, &jcs)?;
        }
        Ok(())
    }

    /// Starts a new journal file. Its first line repeats the last checkpoint so
    /// that every file can be verified on its own once older files are
    /// pruned (§7: a segment starting at `s` needs the checkpoint at `s − 1`).
    fn rotate_locked(&self, g: &mut Inner, last_checkpoint: &[u8]) -> Result<(), RecordError> {
        let jdir = self.journal_dir();
        let next = g.chain.next_seq();
        let rotated = jdir.join(format!("journal-{next:020}.jsonl"));
        std::fs::rename(jdir.join(CURRENT), &rotated)?;
        let mut o = OpenOptions::new();
        o.append(true).create(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            o.mode(0o600);
        }
        g.journal = o.open(jdir.join(CURRENT))?;
        write_line(&mut g.journal, last_checkpoint)?;
        g.journal_bytes = last_checkpoint.len() as u64 + 1;
        let mut files = rotated_files(&jdir)?;
        while files.len() > self.cfg.journal_keep_files {
            let old = files.remove(0);
            std::fs::remove_file(old)?;
        }
        Ok(())
    }

    /// Signs a checkpoint if events were added since the last one, and records
    /// a pending `sensor.gap` once the queue has room again.
    pub fn tick(&self) -> Result<(), RecordError> {
        let mut g = self.lock();
        if g.closed {
            return Ok(());
        }
        self.flush_gap_locked(&mut g)?;
        self.checkpoint_locked(&mut g)?;
        drop(g);
        self.wake.notify_one();
        Ok(())
    }

    fn flush_gap_locked(&self, g: &mut Inner) -> Result<(), RecordError> {
        if let Some((from, to)) = g.dropped {
            if g.queue.len() < self.cfg.buffer_max_lines / 2 {
                g.dropped = None;
                let mut data = Map::new();
                data.insert("from_seq".into(), json!(from));
                data.insert("to_seq".into(), json!(to));
                data.insert("reason".into(), json!("send_buffer_overflow"));
                self.append_locked(g, Kind::SensorGap, gateway_agent(), data)?;
            }
        }
        Ok(())
    }

    /// Copies up to `max` queued lines, oldest first, without removing them.
    pub fn peek(&self, max: usize) -> Vec<QueuedLine> {
        let g = self.lock();
        g.queue.iter().take(max).cloned().collect()
    }

    /// Removes every queued line with `qid <= up_to`.
    pub fn ack(&self, up_to: u64) {
        let mut g = self.lock();
        while g.queue.front().is_some_and(|l| l.qid <= up_to) {
            g.queue.pop_front();
        }
    }

    /// Whether the recorder still accepts events.
    pub fn is_open(&self) -> bool {
        !self.lock().closed
    }

    /// Marks a deferred record as in flight until the guard is dropped.
    pub fn begin_pending(self: &Arc<Self>) -> PendingRecord {
        self.pending
            .fetch_add(1, std::sync::atomic::Ordering::AcqRel);
        PendingRecord(Arc::clone(self))
    }

    /// Number of deferred records still in flight.
    pub fn pending(&self) -> usize {
        self.pending.load(std::sync::atomic::Ordering::Acquire)
    }

    /// Lines waiting for the sink.
    pub fn queued(&self) -> usize {
        self.lock().queue.len()
    }

    /// Records `sensor.stopped`, signs a final checkpoint and refuses further
    /// events.
    pub fn shutdown(&self) -> Result<(), RecordError> {
        let mut g = self.lock();
        if g.closed {
            return Ok(());
        }
        let mut data = Map::new();
        data.insert("version".into(), json!(env!("CARGO_PKG_VERSION")));
        data.insert("host".into(), json!(hostname()));
        data.insert("os".into(), json!(std::env::consts::OS));
        self.flush_gap_locked(&mut g)?;
        self.append_locked(&mut g, Kind::SensorStopped, gateway_agent(), data)?;
        self.checkpoint_locked(&mut g)?;
        g.closed = true;
        drop(g);
        self.wake.notify_one();
        Ok(())
    }

    /// The whole local journal as a JSON Lines export, oldest first.
    pub fn export(&self) -> Result<Vec<u8>, RecordError> {
        let _g = self.lock();
        export_dir(&self.journal_dir())
    }
}

/// Concatenates the journal files of `jdir` in chain order. The checkpoint
/// repeated at the start of a rotated file is kept only once.
pub fn export_dir(jdir: &Path) -> Result<Vec<u8>, RecordError> {
    let mut out: Vec<u8> = Vec::new();
    let mut files = rotated_files(jdir)?;
    files.push(jdir.join(CURRENT));
    for f in files {
        let b = match std::fs::read(&f) {
            Ok(b) => b,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => continue,
            Err(e) => return Err(e.into()),
        };
        let mut rest = &b[..];
        if let Some(pos) = b.iter().position(|c| *c == b'\n') {
            let first = &b[..=pos];
            if out.ends_with(first)
                && (out.len() == first.len() || out[out.len() - first.len() - 1] == b'\n')
            {
                rest = &b[pos + 1..];
            }
        }
        out.extend_from_slice(rest);
    }
    Ok(out)
}

fn write_line(f: &mut File, jcs: &[u8]) -> std::io::Result<()> {
    let mut buf = Vec::with_capacity(jcs.len() + 1);
    buf.extend_from_slice(jcs);
    buf.push(b'\n');
    f.write_all(&buf)
}

fn rotated_files(jdir: &Path) -> std::io::Result<Vec<PathBuf>> {
    let mut v: Vec<PathBuf> = std::fs::read_dir(jdir)?
        .filter_map(Result::ok)
        .map(|e| e.path())
        .filter(|p| {
            p.file_name()
                .and_then(|n| n.to_str())
                .is_some_and(|n| n.starts_with("journal-") && n.ends_with(".jsonl"))
        })
        .collect();
    v.sort();
    Ok(v)
}

fn gateway_agent() -> Agent {
    Agent::new(GATEWAY_AGENT_ID, "Undenia gateway")
}

fn hostname() -> String {
    std::fs::read_to_string("/proc/sys/kernel/hostname")
        .ok()
        .or_else(|| std::env::var("HOSTNAME").ok())
        .map(|h| crate::util::sanitize(h.trim(), 253))
        .filter(|h| !h.is_empty())
        .unwrap_or_else(|| "unknown".to_owned())
}

fn write_head(dir: &Path, sensor: &Uuid7, seq: u64, head: &Hash256) -> std::io::Result<()> {
    let tmp = dir.join(format!(
        "head.json.tmp{}",
        hex(&crate::secret::random_bytes::<4>()?)
    ));
    {
        let mut f = private_file(&tmp)?;
        let v = json!({"sensor": sensor.to_string(), "seq": seq, "head": head.to_b64()});
        f.write_all(v.to_string().as_bytes())?;
        f.sync_all()?;
    }
    std::fs::rename(tmp, dir.join("head.json"))
}

/// Finds the sensor identifier and the chain position.
fn resume(dir: &Path, jdir: &Path) -> Result<(Uuid7, ChainWriter), RecordError> {
    let id_path = dir.join("sensor_id");
    let had_head = dir.join("head.json").exists();
    let existing = match std::fs::read_to_string(&id_path) {
        Ok(s) => Some(Uuid7::parse(s.trim(), "sensor")?),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => None,
        Err(e) => return Err(e.into()),
    };

    if let Some(sensor) = existing {
        let mut candidates = rotated_files(jdir)?;
        candidates.push(jdir.join(CURRENT));
        for path in candidates.iter().rev() {
            if let Some((seq, hash)) = last_event(path, &sensor)? {
                return Ok((sensor, ChainWriter::resume(sensor, seq + 1, hash)?));
            }
        }
        if !had_head {
            return Ok((sensor, ChainWriter::new(sensor)));
        }
        // The journal is gone but events were written: continuing at seq 0
        // would fork the chain. Start a new sensor identity instead.
        tracing::warn!("local journal missing; starting a new gateway sensor identity");
    }
    let sensor = new_uuid7();
    let tmp = dir.join("sensor_id.tmp");
    let _ = std::fs::remove_file(&tmp);
    {
        let mut f = private_file(&tmp)?;
        f.write_all(sensor.to_string().as_bytes())?;
        f.sync_all()?;
    }
    std::fs::rename(&tmp, &id_path)?;
    let _ = std::fs::remove_file(dir.join("head.json"));
    Ok((sensor, ChainWriter::new(sensor)))
}

/// Returns the last complete event of `sensor` in a journal file, truncating
/// a torn final line left by a crash.
fn last_event(path: &Path, sensor: &Uuid7) -> Result<Option<(u64, Hash256)>, RecordError> {
    let mut f = match OpenOptions::new().read(true).write(true).open(path) {
        Ok(f) => f,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(e) => return Err(e.into()),
    };
    let mut reader = BufReader::new(&mut f);
    let mut last = None;
    let mut good_len = 0u64;
    let mut buf = Vec::new();
    loop {
        buf.clear();
        let n = Read::by_ref(&mut reader)
            .take(MAX_LINE_BYTES as u64 + 2)
            .read_until(b'\n', &mut buf)?;
        if n == 0 {
            break;
        }
        if buf.last() != Some(&b'\n') {
            break; // torn line
        }
        match Line::parse(&buf[..buf.len() - 1]) {
            Ok(Line::Event(e)) if e.sensor == *sensor => {
                last = Some((e.seq, e.entry_hash()));
            }
            Ok(_) => {}
            Err(_) => break,
        }
        good_len += n as u64;
    }
    drop(reader);
    if f.metadata()?.len() != good_len {
        tracing::warn!(path = %path.display(), "truncating incomplete journal tail");
        f.set_len(good_len)?;
        f.seek(SeekFrom::End(0))?;
    }
    Ok(last)
}

#[cfg(test)]
mod tests {
    use super::*;
    use undenia_format::{verify_export, Status, VerifyOptions};

    fn cfg() -> RecordingConfig {
        RecordingConfig {
            store_bodies: true,
            body_key: None,
            redaction: Default::default(),
            checkpoint_every_events: 5,
            checkpoint_every_secs: 10,
            buffer_max_lines: 32,
            journal_max_bytes: 1 << 20,
            journal_keep_files: 4,
        }
    }

    fn open(dir: &Path) -> Arc<Recorder> {
        Recorder::open(
            dir,
            Zeroizing::new([3u8; 32]),
            cfg(),
            Some(Zeroizing::new([4u8; 32])),
            Redactor::new(&Default::default(), vec![]).unwrap(),
        )
        .unwrap()
    }

    fn data(i: u64) -> Map<String, Value> {
        json!({"i": i}).as_object().unwrap().clone()
    }

    #[test]
    fn chain_is_intact_and_resumes() {
        let dir = tempfile::tempdir().unwrap();
        let agent = Agent::new("a", "");
        {
            let r = open(dir.path());
            r.record_started().unwrap();
            for i in 0..12 {
                r.record(Kind::Other("test.event".into()), &agent, data(i))
                    .unwrap();
            }
            r.shutdown().unwrap();
            assert!(r.record(Kind::ProcessExit, &agent, data(0)).is_err());
        }
        let sensor;
        {
            let r = open(dir.path());
            sensor = r.sensor();
            let e = r.record_started().unwrap();
            assert_eq!(e.seq, 14);
            r.shutdown().unwrap();
            let report = verify_export(&r.export().unwrap(), VerifyOptions::default()).unwrap();
            assert_eq!(report.status, Status::Intact, "{report:?}");
        }
        let r = open(dir.path());
        assert_eq!(r.sensor(), sensor);
    }

    #[test]
    fn torn_tail_is_repaired() {
        let dir = tempfile::tempdir().unwrap();
        let agent = Agent::new("a", "");
        {
            let r = open(dir.path());
            for i in 0..3 {
                r.record(Kind::Other("test.event".into()), &agent, data(i))
                    .unwrap();
            }
            r.tick().unwrap();
        }
        let cur = dir.path().join("journal").join(CURRENT);
        let mut f = OpenOptions::new().append(true).open(&cur).unwrap();
        f.write_all(b"{\"v\":1,\"id\":").unwrap();
        drop(f);
        let r = open(dir.path());
        let e = r
            .record(Kind::Other("test.event".into()), &agent, data(9))
            .unwrap();
        assert_eq!(e.seq, 3);
        r.shutdown().unwrap();
        let report = verify_export(&r.export().unwrap(), VerifyOptions::default()).unwrap();
        assert_eq!(report.status, Status::Intact);
    }

    #[test]
    fn missing_journal_starts_new_identity() {
        let dir = tempfile::tempdir().unwrap();
        let agent = Agent::new("a", "");
        let first = {
            let r = open(dir.path());
            r.record(Kind::Other("test.event".into()), &agent, data(0))
                .unwrap();
            r.shutdown().unwrap();
            r.sensor()
        };
        std::fs::remove_dir_all(dir.path().join("journal")).unwrap();
        let r = open(dir.path());
        assert_ne!(r.sensor(), first);
        assert_eq!(r.record(Kind::ProcessExit, &agent, data(0)).unwrap().seq, 0);
    }

    #[test]
    fn overflow_records_gap() {
        let dir = tempfile::tempdir().unwrap();
        let agent = Agent::new("a", "");
        let r = open(dir.path());
        for i in 0..100 {
            r.record(Kind::Other("test.event".into()), &agent, data(i))
                .unwrap();
        }
        assert!(r.queued() <= 32);
        let batch = r.peek(1000);
        r.ack(batch.last().unwrap().qid);
        assert_eq!(r.queued(), 0);
        r.tick().unwrap();
        let lines = r.peek(10);
        let gap = lines
            .iter()
            .filter_map(|l| Line::parse(&l.jcs).ok())
            .find_map(|l| match l {
                Line::Event(e) if e.kind == Kind::SensorGap => Some(e),
                _ => None,
            })
            .unwrap();
        assert_eq!(gap.data["from_seq"], json!(0));
        // The journal still holds everything: the chain is intact locally.
        r.shutdown().unwrap();
        let report = verify_export(&r.export().unwrap(), VerifyOptions::default()).unwrap();
        assert_ne!(report.status, Status::Tampered);
    }

    #[test]
    fn bodies_are_redacted_then_hashed() {
        let dir = tempfile::tempdir().unwrap();
        let r = open(dir.path());
        let secret = format!("ghp_{}", "x1Y2".repeat(9));
        let body = format!("{{\"p\":\"token {secret}\"}}");
        let b = r.store_body(body.as_bytes()).unwrap();
        assert_eq!(b.redactions, 1);
        let stored = r.read_body(&b.sha256).unwrap().unwrap();
        assert!(!String::from_utf8(stored.clone()).unwrap().contains(&secret));
        assert_eq!(sha256_b64(&stored), b.sha256);
    }

    #[test]
    fn rotation_keeps_export_valid() {
        let dir = tempfile::tempdir().unwrap();
        let mut c = cfg();
        c.journal_max_bytes = 2048;
        c.buffer_max_lines = 10_000;
        let r = Recorder::open(
            dir.path(),
            Zeroizing::new([3u8; 32]),
            c,
            Some(Zeroizing::new([4u8; 32])),
            Redactor::disabled(),
        )
        .unwrap();
        let agent = Agent::new("a", "");
        for i in 0..60 {
            r.record(Kind::Other("test.event".into()), &agent, data(i))
                .unwrap();
        }
        r.shutdown().unwrap();
        assert!(rotated_files(&r.journal_dir()).unwrap().len() > 1);
        let report = verify_export(&r.export().unwrap(), VerifyOptions::default()).unwrap();
        assert_eq!(report.status, Status::Intact);
    }

    #[test]
    fn pruned_journal_still_verifies() {
        let dir = tempfile::tempdir().unwrap();
        let mut c = cfg();
        c.journal_max_bytes = 2048;
        c.journal_keep_files = 1;
        c.buffer_max_lines = 10_000;
        let r = Recorder::open(
            dir.path(),
            Zeroizing::new([3u8; 32]),
            c,
            None,
            Redactor::disabled(),
        );
        // store_bodies is true in cfg() but no key: refused.
        assert!(r.is_err());
        let mut c = cfg();
        c.store_bodies = false;
        c.journal_max_bytes = 2048;
        c.journal_keep_files = 1;
        c.buffer_max_lines = 10_000;
        let r = Recorder::open(
            dir.path(),
            Zeroizing::new([3u8; 32]),
            c,
            None,
            Redactor::disabled(),
        )
        .unwrap();
        let agent = Agent::new("a", "");
        for i in 0..80 {
            r.record(Kind::Other("test.event".into()), &agent, data(i))
                .unwrap();
        }
        r.shutdown().unwrap();
        let export = r.export().unwrap();
        let first = Line::parse(export.split(|b| *b == b'\n').next().unwrap()).unwrap();
        assert!(
            matches!(first, Line::Checkpoint(_)),
            "pruned export starts with a checkpoint"
        );
        let report = verify_export(&export, VerifyOptions::default()).unwrap();
        assert_eq!(report.status, Status::Intact, "{report:?}");
    }

    #[test]
    fn data_dir_is_locked() {
        let dir = tempfile::tempdir().unwrap();
        let first = open(dir.path());
        let second = Recorder::open(
            dir.path(),
            Zeroizing::new([3u8; 32]),
            cfg(),
            Some(Zeroizing::new([4u8; 32])),
            Redactor::disabled(),
        );
        assert!(second.is_err());
        drop(first);
        assert!(Recorder::open(
            dir.path(),
            Zeroizing::new([3u8; 32]),
            cfg(),
            Some(Zeroizing::new([4u8; 32])),
            Redactor::disabled(),
        )
        .is_ok());
    }
}
