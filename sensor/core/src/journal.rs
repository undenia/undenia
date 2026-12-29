// SPDX-License-Identifier: Apache-2.0

//! Encrypted, bounded, append-only local buffer.
//!
//! Chained events and checkpoints are written here before anything is sent,
//! and stay here until the ingestion service acknowledges them. The buffer
//! survives crashes and power loss:
//!
//! - The journal is a directory of segment files `<index>.seg`. Each segment
//!   starts with a 16-byte header (magic, index) followed by frames.
//! - A frame is `len (u32 LE) || nonce (24 bytes) || ciphertext`, sealed with
//!   XChaCha20-Poly1305 under a 256-bit key kept in a separate 0600 file. The
//!   associated data binds each frame to its segment and position, so frames
//!   cannot be reordered or moved between segments unnoticed.
//! - On open, every segment is scanned. A torn or corrupted frame ends the
//!   readable part of its segment; the file is truncated there. Missing chain
//!   positions are reported as holes so that the pipeline can declare them
//!   with a `sensor.gap` event.
//! - Only data flushed with [`Journal::sync`] is handed to the uploader, so the
//!   ingestion service never stores an event that a crash could take back
//!   (which would make the sensor reuse its position and fork the chain).
//! - The total size is bounded. When the bound is reached, appends fail and
//!   the caller drops events and declares them later. A reserve is kept for
//!   the sensor's own control records (gaps, checkpoints, stop).
//! - Acknowledged segments are deleted, except the one holding the newest
//!   event, which the sensor needs to resume its chain after a restart.

use std::collections::VecDeque;
use std::fs::{self, File, OpenOptions};
use std::io::{BufReader, Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};

use chacha20poly1305::aead::{Aead, KeyInit, Payload};
use chacha20poly1305::{XChaCha20Poly1305, XNonce};
use undenia_format::{Event, Hash256, MAX_EVENT_BYTES};
use zeroize::Zeroizing;

use crate::error::{Result, SensorError};
use crate::secure_file;

const MAGIC: &[u8; 8] = b"UNDJRN01";
const HEADER_LEN: u64 = 16;
const NONCE_LEN: usize = 24;
const TAG_LEN: usize = 16;
const AAD_DOMAIN: &[u8] = b"undenia/sensor/journal/v1";
const REC_EVENT: u8 = 1;
const REC_CHECKPOINT: u8 = 2;
/// Largest plaintext record: one maximal event plus the record header.
const MAX_PLAINTEXT: usize = MAX_EVENT_BYTES + 16;
const MAX_FRAME: usize = NONCE_LEN + MAX_PLAINTEXT + TAG_LEN;
/// Largest record on disk (length prefix included).
pub const MAX_RECORD_BYTES: u64 = (4 + MAX_FRAME) as u64;
const CLEAN_MARKER: &str = "clean";
const KEYCHECK_FILE: &str = "keycheck";
const KEYCHECK_PLAIN: &[u8] = b"undenia sensor journal key check v1";
const ACKED_FILE: &str = "acked";

/// A record of the journal.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Record {
    /// A chained event, in canonical JSON.
    Event {
        /// Chain position.
        seq: u64,
        /// RFC 8785 form of the event.
        jcs: Vec<u8>,
    },
    /// A signed checkpoint, in canonical JSON.
    Checkpoint {
        /// Signed position.
        seq: u64,
        /// RFC 8785 form of the checkpoint.
        jcs: Vec<u8>,
    },
}

impl Record {
    /// Chain position of the record.
    pub fn seq(&self) -> u64 {
        match self {
            Record::Event { seq, .. } | Record::Checkpoint { seq, .. } => *seq,
        }
    }

    /// Canonical JSON bytes.
    pub fn jcs(&self) -> &[u8] {
        match self {
            Record::Event { jcs, .. } | Record::Checkpoint { jcs, .. } => jcs,
        }
    }

    fn encode(&self) -> Vec<u8> {
        let (t, seq, jcs) = match self {
            Record::Event { seq, jcs } => (REC_EVENT, *seq, jcs),
            Record::Checkpoint { seq, jcs } => (REC_CHECKPOINT, *seq, jcs),
        };
        let mut v = Vec::with_capacity(9 + jcs.len());
        v.push(t);
        v.extend_from_slice(&seq.to_be_bytes());
        v.extend_from_slice(jcs);
        v
    }

    fn decode(b: &[u8]) -> Option<Self> {
        if b.len() < 9 {
            return None;
        }
        let seq = u64::from_be_bytes(b[1..9].try_into().ok()?);
        let jcs = b[9..].to_vec();
        match b[0] {
            REC_EVENT => Some(Record::Event { seq, jcs }),
            REC_CHECKPOINT => Some(Record::Checkpoint { seq, jcs }),
            _ => None,
        }
    }
}

/// Sizing of the journal.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct JournalLimits {
    /// Maximum total size on disk.
    pub max_bytes: u64,
    /// Size at which a new segment is started.
    pub segment_bytes: u64,
    /// Part of `max_bytes` reserved for priority (control) records.
    pub reserve_bytes: u64,
}

impl Default for JournalLimits {
    fn default() -> Self {
        Self {
            max_bytes: 256 * 1024 * 1024,
            segment_bytes: 8 * 1024 * 1024,
            reserve_bytes: 1024 * 1024,
        }
    }
}

/// The journal encryption key.
pub struct JournalKey(Zeroizing<[u8; 32]>);

impl std::fmt::Debug for JournalKey {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("JournalKey(..)")
    }
}

impl JournalKey {
    /// Wraps raw key bytes.
    pub fn from_bytes(b: [u8; 32]) -> Self {
        Self(Zeroizing::new(b))
    }

    /// Generates a random key.
    pub fn generate() -> Result<Self> {
        let mut k = Zeroizing::new([0u8; 32]);
        getrandom::fill(k.as_mut_slice()).map_err(|e| SensorError::Random(e.to_string()))?;
        Ok(Self(k))
    }

    /// Loads an existing key file.
    pub fn load(path: &Path) -> Result<Self> {
        let raw = secure_file::read_secret(path)?;
        let b: [u8; 32] = raw
            .as_slice()
            .try_into()
            .map_err(|_| SensorError::InsecureFile {
                path: path.to_owned(),
                reason: "expected a 32-byte key".into(),
            })?;
        Ok(Self::from_bytes(b))
    }

    /// Loads the key file, creating it (mode 0600) if it does not exist.
    pub fn load_or_create(path: &Path) -> Result<Self> {
        match fs::symlink_metadata(path) {
            Ok(_) => Self::load(path),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
                let k = Self::generate()?;
                secure_file::create_secret(path, k.0.as_slice())?;
                Ok(k)
            }
            Err(e) => Err(SensorError::io(format!("reading {}", path.display()), e)),
        }
    }
}

/// What [`Journal::open`] found on disk.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Recovery {
    /// Newest event `(seq, entry_hash)`, to resume the chain.
    pub head: Option<(u64, Hash256)>,
    /// Whether the previous run stopped cleanly ([`Journal::mark_clean`]).
    pub clean_shutdown: bool,
    /// Whether the journal was empty (first start).
    pub fresh: bool,
    /// Chain positions missing between stored events, as inclusive ranges.
    pub holes: Vec<(u64, u64)>,
    /// Bytes discarded from torn or corrupted segment tails.
    pub truncated_bytes: u64,
    /// Number of segments whose tail was discarded.
    pub damaged_segments: u64,
    /// Highest position acknowledged by the ingestion service, if known.
    pub acked: Option<u64>,
}

#[derive(Clone, Debug)]
struct Segment {
    index: u64,
    path: PathBuf,
    bytes: u64,
    frames: u64,
    max_event: Option<u64>,
    max_checkpoint: Option<u64>,
}

/// Read position of the uploader.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Cursor {
    segment: u64,
    offset: u64,
    frame: u64,
}

/// The journal. Not internally synchronized: share it behind a mutex.
pub struct Journal {
    dir: PathBuf,
    limits: JournalLimits,
    cipher: XChaCha20Poly1305,
    segments: VecDeque<Segment>,
    writer: File,
    total: u64,
    /// Durable end: (segment index, byte offset, frame count).
    durable: Cursor,
    dirty: bool,
    acked: Option<u64>,
    newest_event_segment: Option<u64>,
    corrupt_reads: u64,
}

impl std::fmt::Debug for Journal {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Journal")
            .field("dir", &self.dir)
            .field("segments", &self.segments.len())
            .field("bytes", &self.total)
            .finish_non_exhaustive()
    }
}

fn aad(segment: u64, frame: u64) -> Vec<u8> {
    let mut v = Vec::with_capacity(AAD_DOMAIN.len() + 16);
    v.extend_from_slice(AAD_DOMAIN);
    v.extend_from_slice(&segment.to_be_bytes());
    v.extend_from_slice(&frame.to_be_bytes());
    v
}

fn seg_name(index: u64) -> String {
    format!("{index:020}.seg")
}

fn io<T>(r: std::io::Result<T>, what: impl FnOnce() -> String) -> Result<T> {
    r.map_err(|e| SensorError::io(what(), e))
}

enum FrameRead {
    Ok(Vec<u8>, u64),
    End,
    Bad,
}

impl Journal {
    /// Opens (or creates) the journal in `dir` and recovers its state.
    pub fn open(dir: &Path, key: &JournalKey, limits: JournalLimits) -> Result<(Self, Recovery)> {
        if limits.segment_bytes < 4096
            || limits.max_bytes < limits.segment_bytes.saturating_mul(2)
            || limits.reserve_bytes >= limits.max_bytes / 2
        {
            return Err(SensorError::Config(
                "journal limits: need segment_bytes >= 4096, max_bytes >= 2 * segment_bytes, reserve_bytes < max_bytes / 2".into(),
            ));
        }
        secure_file::ensure_private_dir(dir)?;
        let cipher = XChaCha20Poly1305::new_from_slice(key.0.as_slice())
            .map_err(|e| SensorError::Crypto(e.to_string()))?;

        let marker = dir.join(CLEAN_MARKER);
        let clean_shutdown = marker.exists();
        if clean_shutdown {
            io(fs::remove_file(&marker), || "removing clean marker".into())?;
            secure_file::sync_dir(dir)?;
        }
        check_key(dir, &cipher)?;
        let acked = read_acked(dir)?;

        let mut indexes = Vec::new();
        for entry in io(fs::read_dir(dir), || format!("listing {}", dir.display()))? {
            let entry = io(entry, || "listing journal".into())?;
            let name = entry.file_name();
            let Some(name) = name.to_str() else { continue };
            if let Some(stem) = name.strip_suffix(".seg") {
                if let Ok(i) = stem.parse::<u64>() {
                    indexes.push(i);
                }
            }
        }
        indexes.sort_unstable();

        let mut rec = Recovery {
            clean_shutdown,
            acked,
            fresh: indexes.is_empty(),
            ..Recovery::default()
        };
        let mut segments = VecDeque::new();
        let mut last_event: Option<(u64, Vec<u8>)> = None;
        let mut newest_event_segment = None;
        let mut total = 0u64;
        for &index in &indexes {
            let path = dir.join(seg_name(index));
            let mut seg = Segment {
                index,
                path: path.clone(),
                bytes: HEADER_LEN,
                frames: 0,
                max_event: None,
                max_checkpoint: None,
            };
            let mut f = io(
                OpenOptions::new().read(true).write(true).open(&path),
                || format!("opening {}", path.display()),
            )?;
            let len = io(f.metadata(), || "stat segment".into())?.len();
            let header_ok = read_header(&mut f, index)?;
            if !header_ok {
                // A segment whose header is torn holds no data: rewrite it.
                rec.truncated_bytes += len;
                rec.damaged_segments += u64::from(len > 0);
                write_header(&mut f, index)?;
                total += HEADER_LEN;
                segments.push_back(seg);
                continue;
            }
            let mut r = BufReader::new(&mut f);
            io(r.seek(SeekFrom::Start(HEADER_LEN)), || "seek".into())?;
            let mut damaged = false;
            loop {
                match read_frame(&mut r, &cipher, index, seg.frames)? {
                    FrameRead::End => break,
                    FrameRead::Bad => {
                        damaged = true;
                        break;
                    }
                    FrameRead::Ok(plain, flen) => {
                        let Some(record) = Record::decode(&plain) else {
                            damaged = true;
                            break;
                        };
                        seg.frames += 1;
                        seg.bytes += flen;
                        match record {
                            Record::Event { seq, jcs } => {
                                if let Some((prev, _)) = &last_event {
                                    if seq <= *prev {
                                        return Err(SensorError::Journal(format!(
                                            "event seq {seq} after {prev} in {}",
                                            path.display()
                                        )));
                                    }
                                    if seq > prev + 1 {
                                        rec.holes.push((prev + 1, seq - 1));
                                    }
                                }
                                seg.max_event = Some(seq);
                                newest_event_segment = Some(index);
                                last_event = Some((seq, jcs));
                            }
                            Record::Checkpoint { seq, .. } => {
                                seg.max_checkpoint = Some(seq.max(seg.max_checkpoint.unwrap_or(0)));
                            }
                        }
                    }
                }
            }
            drop(r);
            if damaged || seg.bytes < len {
                rec.truncated_bytes += len.saturating_sub(seg.bytes);
                rec.damaged_segments += 1;
                io(f.set_len(seg.bytes), || "truncating damaged segment".into())?;
                io(f.sync_all(), || "syncing segment".into())?;
            }
            total += seg.bytes;
            segments.push_back(seg);
        }
        if let Some((seq, jcs)) = &last_event {
            let e = Event::parse(jcs)?;
            if e.seq != *seq {
                return Err(SensorError::Journal(
                    "record header disagrees with event".into(),
                ));
            }
            rec.head = Some((*seq, e.entry_hash()));
        }
        match (rec.acked, rec.head) {
            (Some(a), Some((h, _))) if a > h => {
                return Err(SensorError::ChainDiverged {
                    stored: a,
                    local: Some(h),
                })
            }
            (Some(a), None) => {
                return Err(SensorError::ChainDiverged {
                    stored: a,
                    local: None,
                })
            }
            _ => {}
        }

        // Open (or create) the last segment for appending.
        if segments.is_empty() {
            let path = dir.join(seg_name(0));
            let mut f = create_segment(&path)?;
            write_header(&mut f, 0)?;
            secure_file::sync_dir(dir)?;
            total += HEADER_LEN;
            segments.push_back(Segment {
                index: 0,
                path,
                bytes: HEADER_LEN,
                frames: 0,
                max_event: None,
                max_checkpoint: None,
            });
        }
        let last = segments
            .back()
            .ok_or_else(|| SensorError::Journal("no segment".into()))?;
        let mut writer = io(OpenOptions::new().append(true).open(&last.path), || {
            format!("opening {}", last.path.display())
        })?;
        io(writer.flush(), || "flush".into())?;
        let durable = Cursor {
            segment: last.index,
            offset: last.bytes,
            frame: last.frames,
        };
        let j = Self {
            dir: dir.to_owned(),
            limits,
            cipher,
            segments,
            writer,
            total,
            durable,
            dirty: false,
            acked: rec.acked,
            newest_event_segment,
            corrupt_reads: 0,
        };
        Ok((j, rec))
    }

    /// Total size on disk.
    pub fn bytes(&self) -> u64 {
        self.total
    }

    /// Number of segments.
    pub fn segments(&self) -> usize {
        self.segments.len()
    }

    /// Highest acknowledged position.
    pub fn acked(&self) -> Option<u64> {
        self.acked
    }

    /// Frames that could not be read back since open (at-rest corruption).
    pub fn corrupt_reads(&self) -> u64 {
        self.corrupt_reads
    }

    /// Appends a record. `priority` records may use the reserve. Returns
    /// `Ok(false)` when the journal is full (nothing is written).
    pub fn append(&mut self, record: &Record, priority: bool) -> Result<bool> {
        let plain = Zeroizing::new(record.encode());
        if plain.len() > MAX_PLAINTEXT {
            return Err(SensorError::Journal("record too large".into()));
        }
        let frame_len = (4 + NONCE_LEN + plain.len() + TAG_LEN) as u64;
        let limit = if priority {
            self.limits.max_bytes
        } else {
            self.limits.max_bytes - self.limits.reserve_bytes
        };
        let needs_roll = {
            let cur = self.current();
            cur.frames > 0 && cur.bytes + frame_len > self.limits.segment_bytes
        };
        let extra = if needs_roll { HEADER_LEN } else { 0 };
        if self.total + frame_len + extra > limit {
            return Ok(false);
        }
        if needs_roll {
            self.roll()?;
        }
        let (index, frame_no) = {
            let cur = self.current();
            (cur.index, cur.frames)
        };
        let mut nonce = [0u8; NONCE_LEN];
        getrandom::fill(&mut nonce).map_err(|e| SensorError::Random(e.to_string()))?;
        let ct = self
            .cipher
            .encrypt(
                &XNonce::from(nonce),
                Payload {
                    msg: &plain,
                    aad: &aad(index, frame_no),
                },
            )
            .map_err(|e| SensorError::Crypto(e.to_string()))?;
        let mut buf = Vec::with_capacity(frame_len as usize);
        buf.extend_from_slice(&((NONCE_LEN + ct.len()) as u32).to_le_bytes());
        buf.extend_from_slice(&nonce);
        buf.extend_from_slice(&ct);
        io(self.writer.write_all(&buf), || "writing journal".into())?;
        self.dirty = true;
        self.total += frame_len;
        let seq = record.seq();
        let is_event = matches!(record, Record::Event { .. });
        let cur = self.current_mut();
        cur.bytes += frame_len;
        cur.frames += 1;
        if is_event {
            cur.max_event = Some(seq);
            self.newest_event_segment = Some(index);
        } else {
            cur.max_checkpoint = Some(seq.max(cur.max_checkpoint.unwrap_or(0)));
        }
        Ok(true)
    }

    fn current(&self) -> &Segment {
        // The deque is never empty after `open`.
        &self.segments[self.segments.len() - 1]
    }

    fn current_mut(&mut self) -> &mut Segment {
        let n = self.segments.len() - 1;
        &mut self.segments[n]
    }

    fn roll(&mut self) -> Result<()> {
        self.sync()?;
        let index = self.current().index + 1;
        let path = self.dir.join(seg_name(index));
        let mut f = create_segment(&path)?;
        write_header(&mut f, index)?;
        secure_file::sync_dir(&self.dir)?;
        self.writer = io(OpenOptions::new().append(true).open(&path), || {
            format!("opening {}", path.display())
        })?;
        self.total += HEADER_LEN;
        self.segments.push_back(Segment {
            index,
            path,
            bytes: HEADER_LEN,
            frames: 0,
            max_event: None,
            max_checkpoint: None,
        });
        self.durable = Cursor {
            segment: index,
            offset: HEADER_LEN,
            frame: 0,
        };
        Ok(())
    }

    /// Flushes appended records to stable storage and makes them visible to
    /// readers.
    pub fn sync(&mut self) -> Result<()> {
        if self.dirty {
            io(self.writer.sync_data(), || "syncing journal".into())?;
            self.dirty = false;
        }
        let cur = self.current();
        self.durable = Cursor {
            segment: cur.index,
            offset: cur.bytes,
            frame: cur.frames,
        };
        Ok(())
    }

    /// Whether appended records await [`Journal::sync`].
    pub fn is_dirty(&self) -> bool {
        self.dirty
    }

    /// A cursor at the oldest record.
    pub fn start(&self) -> Cursor {
        let first = &self.segments[0];
        Cursor {
            segment: first.index,
            offset: HEADER_LEN,
            frame: 0,
        }
    }

    /// Reads up to `max_records` durable records (or about `max_bytes`) from
    /// `cursor`, advancing it. Returns an empty vector at the durable end.
    pub fn read(
        &mut self,
        cursor: &mut Cursor,
        max_records: usize,
        max_bytes: usize,
    ) -> Result<Vec<Record>> {
        let mut out = Vec::new();
        let mut bytes = 0usize;
        loop {
            // Skip deleted segments.
            let Some(pos) = self.segments.iter().position(|s| s.index >= cursor.segment) else {
                return Ok(out);
            };
            let seg = self.segments[pos].clone();
            if seg.index != cursor.segment {
                *cursor = Cursor {
                    segment: seg.index,
                    offset: HEADER_LEN,
                    frame: 0,
                };
            }
            let end = if seg.index == self.durable.segment {
                self.durable.offset
            } else if seg.index > self.durable.segment {
                return Ok(out);
            } else {
                seg.bytes
            };
            if cursor.offset < end {
                let mut f = io(File::open(&seg.path), || {
                    format!("opening {}", seg.path.display())
                })?;
                io(f.seek(SeekFrom::Start(cursor.offset)), || "seek".into())?;
                let mut r = BufReader::new(f);
                while cursor.offset < end && out.len() < max_records && bytes < max_bytes {
                    match read_frame(&mut r, &self.cipher, seg.index, cursor.frame)? {
                        FrameRead::Ok(plain, flen) => {
                            cursor.offset += flen;
                            cursor.frame += 1;
                            match Record::decode(&plain) {
                                Some(rec) => {
                                    bytes += rec.jcs().len();
                                    out.push(rec);
                                }
                                None => self.corrupt_reads += 1,
                            }
                        }
                        FrameRead::End | FrameRead::Bad => {
                            // At-rest corruption after recovery: skip the rest
                            // of this segment.
                            self.corrupt_reads += 1;
                            cursor.offset = end;
                            break;
                        }
                    }
                }
            }
            if out.len() >= max_records || bytes >= max_bytes {
                return Ok(out);
            }
            if cursor.offset >= end {
                if seg.index >= self.durable.segment {
                    return Ok(out);
                }
                *cursor = Cursor {
                    segment: seg.index + 1,
                    offset: HEADER_LEN,
                    frame: 0,
                };
            }
        }
    }

    /// Records that the ingestion service durably stored every event up to
    /// `stored_seq`, and deletes segments that are no longer needed.
    pub fn ack(&mut self, stored_seq: u64) -> Result<()> {
        if self.acked.is_some_and(|a| a >= stored_seq) {
            return Ok(());
        }
        self.acked = Some(stored_seq);
        let mut removed = false;
        while self.segments.len() > 1 {
            let s = &self.segments[0];
            let done = s.max_event.is_none_or(|m| m <= stored_seq)
                && s.max_checkpoint.is_none_or(|c| c <= stored_seq)
                && self.newest_event_segment != Some(s.index)
                && s.index < self.durable.segment;
            if !done {
                break;
            }
            let path = s.path.clone();
            let bytes = s.bytes;
            io(fs::remove_file(&path), || {
                format!("removing {}", path.display())
            })?;
            self.total = self.total.saturating_sub(bytes);
            self.segments.pop_front();
            removed = true;
        }
        write_acked(&self.dir, stored_seq)?;
        if removed {
            secure_file::sync_dir(&self.dir)?;
        }
        Ok(())
    }

    /// Flushes and marks a clean shutdown.
    pub fn mark_clean(&mut self) -> Result<()> {
        self.sync()?;
        secure_file::write_atomic(&self.dir.join(CLEAN_MARKER), b"", 0o600)
    }
}

fn create_segment(path: &Path) -> Result<File> {
    let mut o = OpenOptions::new();
    o.write(true).read(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        o.mode(0o600);
    }
    io(o.open(path), || format!("creating {}", path.display()))
}

fn write_header(f: &mut File, index: u64) -> Result<()> {
    io(f.set_len(0), || "truncate".into())?;
    io(f.seek(SeekFrom::Start(0)), || "seek".into())?;
    let mut h = [0u8; HEADER_LEN as usize];
    h[..8].copy_from_slice(MAGIC);
    h[8..].copy_from_slice(&index.to_le_bytes());
    io(f.write_all(&h), || "writing segment header".into())?;
    io(f.sync_all(), || "syncing segment".into())
}

fn read_header(f: &mut File, index: u64) -> Result<bool> {
    io(f.seek(SeekFrom::Start(0)), || "seek".into())?;
    let mut h = [0u8; HEADER_LEN as usize];
    let mut got = 0;
    while got < h.len() {
        match f.read(&mut h[got..]) {
            Ok(0) => return Ok(false),
            Ok(n) => got += n,
            Err(e) if e.kind() == std::io::ErrorKind::Interrupted => {}
            Err(e) => return Err(SensorError::io("reading segment header", e)),
        }
    }
    if &h[..8] != MAGIC {
        return Ok(false);
    }
    let mut ib = [0u8; 8];
    ib.copy_from_slice(&h[8..]);
    if u64::from_le_bytes(ib) != index {
        return Err(SensorError::Journal(format!(
            "segment {index} carries another index: files were moved"
        )));
    }
    Ok(true)
}

fn read_exact_or_eof(r: &mut impl Read, buf: &mut [u8]) -> Result<bool> {
    let mut got = 0;
    while got < buf.len() {
        match r.read(&mut buf[got..]) {
            Ok(0) => return Ok(false),
            Ok(n) => got += n,
            Err(e) if e.kind() == std::io::ErrorKind::Interrupted => {}
            Err(e) => return Err(SensorError::io("reading journal", e)),
        }
    }
    Ok(true)
}

fn read_frame(
    r: &mut impl Read,
    cipher: &XChaCha20Poly1305,
    segment: u64,
    frame: u64,
) -> Result<FrameRead> {
    let mut lb = [0u8; 4];
    let mut got = 0;
    // Distinguish a clean end (no bytes) from a torn length prefix.
    while got < 4 {
        match r.read(&mut lb[got..]) {
            Ok(0) => {
                return Ok(if got == 0 {
                    FrameRead::End
                } else {
                    FrameRead::Bad
                })
            }
            Ok(n) => got += n,
            Err(e) if e.kind() == std::io::ErrorKind::Interrupted => {}
            Err(e) => return Err(SensorError::io("reading journal", e)),
        }
    }
    let len = u32::from_le_bytes(lb) as usize;
    if !(NONCE_LEN + TAG_LEN + 9..=MAX_FRAME).contains(&len) {
        return Ok(FrameRead::Bad);
    }
    let mut body = vec![0u8; len];
    if !read_exact_or_eof(r, &mut body)? {
        return Ok(FrameRead::Bad);
    }
    let Some((nonce, ct)) = body.split_first_chunk::<NONCE_LEN>() else {
        return Ok(FrameRead::Bad);
    };
    match cipher.decrypt(
        &XNonce::from(*nonce),
        Payload {
            msg: ct,
            aad: &aad(segment, frame),
        },
    ) {
        Ok(p) => Ok(FrameRead::Ok(p, (4 + len) as u64)),
        Err(_) => Ok(FrameRead::Bad),
    }
}

/// Verifies that `cipher` is the key the journal was written with, using a
/// small sealed constant. Creates it on first use. A wrong key is refused:
/// starting a new chain over an unreadable buffer would fork the chain.
fn check_key(dir: &Path, cipher: &XChaCha20Poly1305) -> Result<()> {
    let p = dir.join(KEYCHECK_FILE);
    let aad = aad(u64::MAX, u64::MAX);
    match fs::read(&p) {
        Ok(b) => {
            let (nonce, ct) = match b.split_first_chunk::<NONCE_LEN>() {
                Some((nonce, ct)) if ct.len() >= TAG_LEN => (nonce, ct),
                _ => return Err(SensorError::Journal("damaged key check file".into())),
            };
            match cipher.decrypt(&XNonce::from(*nonce), Payload { msg: ct, aad: &aad }) {
                Ok(pt) if pt == KEYCHECK_PLAIN => Ok(()),
                _ => Err(SensorError::Journal(
                    "buffer key does not match the buffer: refusing to start a new chain over it"
                        .into(),
                )),
            }
        }
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
            let mut nonce = [0u8; NONCE_LEN];
            getrandom::fill(&mut nonce).map_err(|e| SensorError::Random(e.to_string()))?;
            let ct = cipher
                .encrypt(
                    &XNonce::from(nonce),
                    Payload {
                        msg: KEYCHECK_PLAIN,
                        aad: &aad,
                    },
                )
                .map_err(|e| SensorError::Crypto(e.to_string()))?;
            let mut b = nonce.to_vec();
            b.extend_from_slice(&ct);
            secure_file::write_atomic(&p, &b, 0o600)
        }
        Err(e) => Err(SensorError::io("reading key check file", e)),
    }
}

fn read_acked(dir: &Path) -> Result<Option<u64>> {
    let p = dir.join(ACKED_FILE);
    match fs::read_to_string(&p) {
        Ok(s) => s
            .trim()
            .parse::<u64>()
            .map(Some)
            .map_err(|_| SensorError::Journal("unreadable acked file".into())),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(SensorError::io("reading acked file", e)),
    }
}

fn write_acked(dir: &Path, seq: u64) -> Result<()> {
    secure_file::write_atomic(&dir.join(ACKED_FILE), seq.to_string().as_bytes(), 0o600)
}

#[cfg(test)]
mod tests {
    use super::*;
    use undenia_format::{Agent, ChainWriter, EventDraft, Kind, Timestamp, Uuid7};

    /// Journal directory inside a temporary directory (the journal creates
    /// it with mode 0700).
    struct Dir(std::path::PathBuf);
    impl Dir {
        fn path(&self) -> &Path {
            &self.0
        }
    }

    fn limits() -> JournalLimits {
        JournalLimits {
            max_bytes: 64 * 1024,
            segment_bytes: 4096,
            reserve_bytes: 4096,
        }
    }

    fn events(n: u64) -> Vec<Record> {
        let mut c = ChainWriter::new(Uuid7::from_parts(1, [1; 10]));
        (0..n)
            .map(|i| {
                let e = c
                    .append(EventDraft {
                        id: Uuid7::from_parts(2 + i, [2; 10]),
                        time: Timestamp::from_unix_nanos(i).unwrap(),
                        kind: Kind::ProcessExit,
                        agent: Agent::new("a", ""),
                        data: serde_json::json!({"pid": i, "code": 0})
                            .as_object()
                            .unwrap()
                            .clone(),
                    })
                    .unwrap();
                Record::Event {
                    seq: e.seq,
                    jcs: e.to_jcs(),
                }
            })
            .collect()
    }

    fn read_all(j: &mut Journal) -> Vec<Record> {
        let mut c = j.start();
        let mut out = Vec::new();
        loop {
            let b = j.read(&mut c, 7, 1 << 20).unwrap();
            if b.is_empty() {
                return out;
            }
            out.extend(b);
        }
    }

    #[test]
    fn roundtrip_and_recovery() {
        let td = tempfile::tempdir().unwrap();
        let d = Dir(td.path().join("j"));
        let key = JournalKey::from_bytes([3; 32]);
        let recs = events(40);
        {
            let (mut j, rec) = Journal::open(d.path(), &key, limits()).unwrap();
            assert!(rec.fresh);
            assert!(!rec.clean_shutdown);
            for r in &recs {
                assert!(j.append(r, false).unwrap());
            }
            // Records of the open segment are not durable yet: invisible to
            // readers (rolled segments were flushed when rolling).
            assert!(read_all(&mut j).len() < recs.len());
            j.sync().unwrap();
            assert_eq!(read_all(&mut j), recs);
            assert!(j.segments() > 1);
            j.mark_clean().unwrap();
        }
        let (mut j, rec) = Journal::open(d.path(), &key, limits()).unwrap();
        assert!(rec.clean_shutdown);
        assert!(!rec.fresh);
        assert_eq!(rec.head.unwrap().0, 39);
        let last = undenia_format::Event::parse(recs[39].jcs()).unwrap();
        assert_eq!(rec.head.unwrap().1, last.entry_hash());
        assert_eq!(read_all(&mut j), recs);
        // Not clean twice in a row.
        drop(j);
        let (_, rec) = Journal::open(d.path(), &key, limits()).unwrap();
        assert!(!rec.clean_shutdown);
    }

    #[test]
    fn torn_tail_is_truncated() {
        let td = tempfile::tempdir().unwrap();
        let d = Dir(td.path().join("j"));
        let key = JournalKey::from_bytes([3; 32]);
        let recs = events(5);
        {
            let (mut j, _) = Journal::open(d.path(), &key, limits()).unwrap();
            for r in &recs {
                j.append(r, false).unwrap();
            }
            j.sync().unwrap();
        }
        let seg = d.path().join(seg_name(0));
        let len = fs::metadata(&seg).unwrap().len();
        let f = OpenOptions::new().write(true).open(&seg).unwrap();
        f.set_len(len - 10).unwrap();
        let (mut j, rec) = Journal::open(d.path(), &key, limits()).unwrap();
        assert_eq!(rec.head.unwrap().0, 3);
        assert_eq!(rec.damaged_segments, 1);
        assert!(rec.truncated_bytes > 0);
        assert_eq!(read_all(&mut j), recs[..4]);
        // Appending continues after the truncation point.
        assert!(j.append(&recs[4], false).unwrap());
        j.sync().unwrap();
        assert_eq!(read_all(&mut j), recs);
    }

    #[test]
    fn wrong_key_refused() {
        let td = tempfile::tempdir().unwrap();
        let d = Dir(td.path().join("j"));
        {
            let (mut j, _) =
                Journal::open(d.path(), &JournalKey::from_bytes([3; 32]), limits()).unwrap();
            for r in events(3) {
                j.append(&r, false).unwrap();
            }
            j.sync().unwrap();
        }
        let r = Journal::open(d.path(), &JournalKey::from_bytes([4; 32]), limits());
        assert!(matches!(r, Err(SensorError::Journal(_))));
    }

    #[test]
    fn bounded_with_reserve() {
        let td = tempfile::tempdir().unwrap();
        let d = Dir(td.path().join("j"));
        let key = JournalKey::from_bytes([3; 32]);
        let (mut j, _) = Journal::open(d.path(), &key, limits()).unwrap();
        let recs = events(2000);
        let mut i = 0;
        while j.append(&recs[i], false).unwrap() {
            i += 1;
        }
        assert!(j.bytes() <= limits().max_bytes - limits().reserve_bytes);
        // Priority records still fit.
        assert!(j.append(&recs[i], true).unwrap());
        assert!(j.bytes() <= limits().max_bytes);
    }

    #[test]
    fn ack_deletes_but_keeps_head_segment() {
        let td = tempfile::tempdir().unwrap();
        let d = Dir(td.path().join("j"));
        let key = JournalKey::from_bytes([3; 32]);
        let recs = events(100);
        let (mut j, _) = Journal::open(d.path(), &key, limits()).unwrap();
        for r in &recs {
            j.append(r, false).unwrap();
        }
        j.sync().unwrap();
        let before = j.bytes();
        let segs = j.segments();
        j.ack(99).unwrap();
        assert!(j.segments() < segs);
        assert!(j.bytes() < before);
        assert!(j.segments() >= 1);
        drop(j);
        let (mut j, rec) = Journal::open(d.path(), &key, limits()).unwrap();
        assert_eq!(rec.head.unwrap().0, 99);
        assert_eq!(rec.acked, Some(99));
        assert!(rec.holes.is_empty());
        let all = read_all(&mut j);
        assert_eq!(all.last().unwrap(), &recs[99]);
    }

    #[test]
    fn acked_beyond_head_is_divergence() {
        let td = tempfile::tempdir().unwrap();
        let d = Dir(td.path().join("j"));
        let key = JournalKey::from_bytes([3; 32]);
        {
            let (mut j, _) = Journal::open(d.path(), &key, limits()).unwrap();
            j.append(&events(1)[0], false).unwrap();
            j.sync().unwrap();
        }
        write_acked(d.path(), 5).unwrap();
        assert!(matches!(
            Journal::open(d.path(), &key, limits()),
            Err(SensorError::ChainDiverged { stored: 5, .. })
        ));
    }

    #[test]
    fn frames_cannot_be_moved() {
        let td = tempfile::tempdir().unwrap();
        let d = Dir(td.path().join("j"));
        let key = JournalKey::from_bytes([3; 32]);
        let recs = events(3);
        {
            let (mut j, _) = Journal::open(d.path(), &key, limits()).unwrap();
            for r in &recs {
                j.append(r, false).unwrap();
            }
            j.sync().unwrap();
        }
        // Swap the first two frames: both fail authentication.
        let seg = d.path().join(seg_name(0));
        let b = fs::read(&seg).unwrap();
        let l1 = 4 + u32::from_le_bytes(b[16..20].try_into().unwrap()) as usize;
        let off2 = 16 + l1;
        let l2 = 4 + u32::from_le_bytes(b[off2..off2 + 4].try_into().unwrap()) as usize;
        let mut nb = b[..16].to_vec();
        nb.extend_from_slice(&b[off2..off2 + l2]);
        nb.extend_from_slice(&b[16..16 + l1]);
        nb.extend_from_slice(&b[off2 + l2..]);
        fs::write(&seg, nb).unwrap();
        let (mut j, rec) = Journal::open(d.path(), &key, limits()).unwrap();
        assert!(rec.head.is_none());
        assert!(read_all(&mut j).is_empty());
    }
}
