// SPDX-License-Identifier: Apache-2.0

//! Streaming verification of exports (§7).
//!
//! Feed lines in file order to a [`Verifier`], then call
//! [`Verifier::finish`] to get a [`Report`]. Memory stays bounded by the
//! number of sensors and by the events not yet covered by a checkpoint.
//!
//! Classification:
//! - **tampered**: something present is inconsistent: malformed line, broken
//!   hash link, bad or untrusted signature, head mismatch, fork, rollback,
//!   lines out of order, events missing without a signed explanation
//!   (including a signed range removed between two anchored segments: an
//!   unexplained deletion), or an export shorter than a platform receipt;
//! - **incomplete**: everything present is authentic but evidence is missing:
//!   unsigned events, gaps declared by the sensor, checkpoints whose events
//!   are not in the export;
//! - **intact**: neither.
//!
//! Informative findings (severity `info`) never change the status: for
//! example `best_effort_capture`, when events say they come from a capture
//! source that can miss events without recording a `sensor.gap` (§6,
//! `completeness`).

use std::collections::{BTreeMap, BTreeSet, VecDeque};
use std::io::BufRead;

use serde::{Deserialize, Serialize};
use serde_json::Value;
use thiserror::Error;

use crate::bytes::{Hash256, PublicKey};
use crate::checkpoint::Checkpoint;
use crate::control::{DeclaredGap, KeyRotation};
use crate::error::{sanitize_for_display, FormatError};
use crate::event::{Event, Kind};
use crate::ids::Uuid7;
use crate::json::parse_strict;
use crate::line::{Line, LineReader, RawLine};
use crate::receipt::Receipts;

/// Identifier of the report format.
pub const REPORT_FORMAT: &str = "undenia-verify-report/1";

/// Default maximum number of findings kept in a report (all are counted).
pub const DEFAULT_MAX_FINDINGS: usize = 1000;

/// Maximum number of distinct sensors in one export.
pub const MAX_SENSORS: usize = 65_536;

/// Maximum number of unsigned event hashes kept per sensor while waiting for a
/// checkpoint. Producers sign at least every 1,000 events (§5).
pub const MAX_UNSIGNED_WINDOW: usize = 1 << 20;

/// Maximum number of checkpoints per sensor waiting for their event.
pub const MAX_PENDING_CHECKPOINTS: usize = 1024;

/// Errors that stop verification altogether (exit code 3 in the CLI).
#[derive(Debug, Error)]
#[non_exhaustive]
pub enum VerifyError {
    /// Reading the input failed.
    #[error("cannot read input: {0}")]
    Io(#[from] std::io::Error),
    /// The export has more than [`MAX_SENSORS`] sensors.
    #[error("more than {MAX_SENSORS} sensors in one export")]
    TooManySensors,
    /// The trusted keys file is invalid.
    #[error("invalid keys file: {0}")]
    Keys(FormatError),
}

/// Positions at which a registered key may sign: `from_seq ..= until_seq`
/// (`until_seq = None`: no end). See SPEC §5 and §7.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct KeyValidity {
    /// First position the key may sign.
    pub from_seq: u64,
    /// Last position the key may sign; `None` while the key is in force.
    pub until_seq: Option<u64>,
}

impl KeyValidity {
    /// Valid from position 0 with no end (keys files version 1).
    pub const ALWAYS: Self = Self {
        from_seq: 0,
        until_seq: None,
    };

    /// Whether the key may sign position `seq`.
    pub fn contains(&self, seq: u64) -> bool {
        seq >= self.from_seq && self.until_seq.is_none_or(|u| seq <= u)
    }
}

/// Public keys registered for each sensor, with the positions each key may
/// sign, from a keys file (SPEC §7):
///
/// - version 2: `{"v": 2, "sensors": {"<sensor uuid>": [{"key": "<base64url>",
///   "from_seq": 0, "until_seq": 41 | null}, ...]}}`;
/// - version 1 (legacy): `{"sensors": {"<sensor uuid>": ["<base64url>", ...]}}`,
///   every key valid at every position. A retired key is then accepted
///   wherever the export does not show its rotation; reports say so
///   (`key_source = "pinned_legacy"`).
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct TrustedKeys {
    sensors: BTreeMap<Uuid7, BTreeMap<PublicKey, BTreeSet<KeyValidity>>>,
    legacy: bool,
}

fn take_seq(
    m: &mut serde_json::Map<String, Value>,
    name: &'static str,
) -> Result<Option<u64>, FormatError> {
    match m.remove(name) {
        None => Err(FormatError::field(name, "is required")),
        Some(Value::Null) => Ok(None),
        Some(v) => match v.as_u64() {
            Some(n) if n <= crate::json::MAX_SAFE_INTEGER => Ok(Some(n)),
            _ => Err(FormatError::field(
                name,
                "must be an integer from 0 to 2^53-1",
            )),
        },
    }
}

impl TrustedKeys {
    /// An empty set (version 2).
    pub fn new() -> Self {
        Self::default()
    }

    /// Registers `key` for `sensor` at every position.
    pub fn insert(&mut self, sensor: Uuid7, key: PublicKey) {
        self.insert_range(sensor, key, KeyValidity::ALWAYS);
    }

    /// Registers `key` for `sensor` for the positions of `validity`.
    pub fn insert_range(&mut self, sensor: Uuid7, key: PublicKey, validity: KeyValidity) {
        self.sensors
            .entry(sensor)
            .or_default()
            .entry(key)
            .or_default()
            .insert(validity);
    }

    /// Whether `key` is registered for `sensor` (at any position).
    pub fn contains(&self, sensor: &Uuid7, key: &PublicKey) -> bool {
        self.sensors
            .get(sensor)
            .is_some_and(|s| s.contains_key(key))
    }

    /// The positions at which `key` may sign for `sensor`, if registered.
    pub fn validity(&self, sensor: &Uuid7, key: &PublicKey) -> Option<&BTreeSet<KeyValidity>> {
        self.sensors.get(sensor).and_then(|s| s.get(key))
    }

    /// Whether `key` is registered for `sensor` and may sign position `seq`.
    pub fn allows(&self, sensor: &Uuid7, key: &PublicKey, seq: u64) -> bool {
        self.validity(sensor, key)
            .is_some_and(|v| v.iter().any(|r| r.contains(seq)))
    }

    /// True when read from a version 1 keys file (no validity periods).
    pub fn is_legacy(&self) -> bool {
        self.legacy
    }

    /// Parses a keys file, version 2 or 1 (strict JSON, every key must be a
    /// valid Ed25519 point, `from_seq <= until_seq`).
    pub fn from_json(bytes: &[u8]) -> Result<Self, FormatError> {
        let v = parse_strict(bytes)?;
        let Value::Object(mut root) = v else {
            return Err(FormatError::field("keys", "must be a JSON object"));
        };
        let version = match root.remove("v") {
            None => 1,
            Some(v) if v.as_u64() == Some(2) => 2,
            Some(_) => return Err(FormatError::field("v", "unsupported keys file version")),
        };
        let sensors = match root.remove("sensors") {
            Some(Value::Object(s)) => s,
            _ => return Err(FormatError::field("sensors", "must be an object")),
        };
        if !root.is_empty() {
            return Err(FormatError::field("keys", "unknown top-level member"));
        }
        let mut out = Self {
            legacy: version == 1,
            ..Self::default()
        };
        for (sensor, keys) in sensors {
            let sensor = Uuid7::parse(&sensor, "sensors")?;
            let Value::Array(keys) = keys else {
                return Err(FormatError::field("sensors", "keys must be an array"));
            };
            out.sensors.entry(sensor).or_default();
            for k in keys {
                let (k, validity) = match (version, k) {
                    (1, Value::String(k)) => (k, KeyValidity::ALWAYS),
                    (2, Value::Object(mut m)) => {
                        let Some(Value::String(k)) = m.remove("key") else {
                            return Err(FormatError::field("key", "must be a string"));
                        };
                        let from_seq = take_seq(&mut m, "from_seq")?
                            .ok_or(FormatError::field("from_seq", "must be an integer"))?;
                        let until_seq = take_seq(&mut m, "until_seq")?;
                        if !m.is_empty() {
                            return Err(FormatError::field("sensors", "unknown key member"));
                        }
                        if until_seq.is_some_and(|u| u < from_seq) {
                            return Err(FormatError::field(
                                "until_seq",
                                "must not be lower than from_seq",
                            ));
                        }
                        (
                            k,
                            KeyValidity {
                                from_seq,
                                until_seq,
                            },
                        )
                    }
                    (1, _) => return Err(FormatError::field("sensors", "key must be a string")),
                    _ => {
                        return Err(FormatError::field(
                            "sensors",
                            "key must be an object with key, from_seq and until_seq",
                        ))
                    }
                };
                let key = PublicKey::from_b64(&k)?;
                key.to_verifying_key()?;
                out.insert_range(sensor, key, validity);
            }
        }
        Ok(out)
    }

    /// The keys file form, version 2 (canonical JSON). Keys are listed by
    /// `from_seq`, then key.
    pub fn to_json(&self) -> String {
        let mut sensors = serde_json::Map::new();
        for (s, keys) in &self.sensors {
            let mut entries: Vec<(KeyValidity, &PublicKey)> = keys
                .iter()
                .flat_map(|(k, vs)| vs.iter().map(move |v| (*v, k)))
                .collect();
            entries.sort();
            sensors.insert(
                s.to_string(),
                Value::Array(
                    entries
                        .into_iter()
                        .map(|(v, k)| {
                            serde_json::json!({
                                "key": k.to_b64(),
                                "from_seq": v.from_seq,
                                "until_seq": v.until_seq,
                            })
                        })
                        .collect(),
                ),
            );
        }
        let mut root = serde_json::Map::new();
        root.insert("v".into(), Value::from(2));
        root.insert("sensors".into(), Value::Object(sensors));
        crate::jcs::to_string(&Value::Object(root))
    }
}

/// Verification options.
#[derive(Clone, Debug)]
pub struct VerifyOptions {
    /// Registered keys. Without them, signatures are checked against the keys
    /// embedded in the export, which proves consistency but not origin.
    pub trusted_keys: Option<TrustedKeys>,
    /// Maximum number of findings kept in the report.
    pub max_findings: usize,
    /// Platform receipts (`receipts.jsonl`) with the pinned platform key: an
    /// export that ends before a receipt is tampered.
    pub receipts: Option<Receipts>,
}

impl Default for VerifyOptions {
    fn default() -> Self {
        Self {
            trusted_keys: None,
            max_findings: DEFAULT_MAX_FINDINGS,
            receipts: None,
        }
    }
}

/// Overall result.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Status {
    /// Every event is present, linked and signed by a trusted key.
    Intact,
    /// Nothing is forged, but some evidence is missing or unsigned.
    Incomplete,
    /// Something was modified, inserted, reordered, deleted or forged.
    Tampered,
}

/// Severity of one finding.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Severity {
    /// Informative: nothing is missing or inconsistent, but the reader must
    /// know it to interpret the evidence (never changes the status).
    Info,
    /// Evidence is missing or unsigned.
    Incomplete,
    /// Evidence is inconsistent or forged.
    Tampered,
}

/// What a finding is about. Stable identifiers for tools.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
#[non_exhaustive]
pub enum FindingCode {
    // --- tampered ---
    /// The line is not a valid event or checkpoint.
    MalformedLine,
    /// The line is longer than the limit.
    LineTooLong,
    /// An event's `prev` is not the entry hash of the event before it.
    ChainBroken,
    /// An event's `seq` is not greater than the previous event of its sensor.
    OutOfOrder,
    /// Events are missing and neither a signed `sensor.gap` nor an anchor
    /// checkpoint accounts for them.
    UndeclaredGap,
    /// A checkpoint signature does not verify.
    BadSignature,
    /// A checkpoint or rotation uses a key not registered for the sensor.
    UntrustedKey,
    /// A checkpoint is signed by a key other than the one in force.
    KeyMismatch,
    /// A checkpoint is signed by a registered key outside the positions the
    /// keys file allows it to sign (a retired or not yet valid key).
    RetiredKey,
    /// A checkpoint's `head` differs from the computed entry hash.
    HeadMismatch,
    /// Two valid checkpoints disagree on the head at the same `seq`.
    Fork,
    /// A checkpoint has a lower `seq` than one already seen.
    CheckpointRollback,
    /// A `sensor.key_rotated` event is malformed or its signature is invalid.
    InvalidKeyRotation,
    /// Events are missing between two segments, the later one anchored by a
    /// valid checkpoint, and no signed `sensor.gap` explains them. The
    /// remaining events are authentic, but whoever produced the export
    /// removed a signed range: an unexplained deletion.
    UnexplainedDeletion,
    /// The export ends before what a platform receipt says was stored (or
    /// lacks a sensor, or signed events, a receipt covers): it was cut.
    ShorterThanReceipt,
    /// The event at a receipt's `last_seq` is not the one the platform stored.
    ReceiptMismatch,
    /// A line of the receipts file is invalid or not signed by the pinned
    /// platform key.
    BadReceipt,
    // --- incomplete ---
    /// Events not covered by any valid checkpoint.
    UnsignedEvents,
    /// The sensor declared lost events (`sensor.gap`).
    DeclaredGap,
    /// A valid checkpoint signs events that are not in the export.
    MissingSignedEvents,
    /// A `sensor.gap` event has an invalid payload.
    MalformedGapEvent,
    /// A safety limit was reached; some checks could not be performed.
    LimitReached,
    /// The export contains no events.
    NoEvents,
    // --- info ---
    /// Events of the sensor come from a capture that can miss events
    /// without declaring it (`data.completeness` other than `exhaustive`,
    /// §6): what the export shows is authentic but may be partial.
    BestEffortCapture,
}

impl FindingCode {
    /// The severity implied by the code.
    pub fn severity(self) -> Severity {
        use FindingCode::*;
        match self {
            MalformedLine | LineTooLong | ChainBroken | OutOfOrder | UndeclaredGap
            | BadSignature | UntrustedKey | KeyMismatch | RetiredKey | HeadMismatch | Fork
            | CheckpointRollback | InvalidKeyRotation | UnexplainedDeletion
            | ShorterThanReceipt | ReceiptMismatch | BadReceipt => Severity::Tampered,
            UnsignedEvents | DeclaredGap | MissingSignedEvents | MalformedGapEvent
            | LimitReached | NoEvents => Severity::Incomplete,
            BestEffortCapture => Severity::Info,
        }
    }
}

/// One problem found in the export.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Finding {
    /// Severity.
    pub severity: Severity,
    /// Machine-readable code.
    pub code: FindingCode,
    /// 1-based line number in the export, when the finding is tied to a line.
    pub line: Option<u64>,
    /// Sensor concerned, if known.
    pub sensor: Option<String>,
    /// First `seq` concerned, if any.
    pub seq: Option<u64>,
    /// Last `seq` concerned, for ranges.
    pub to_seq: Option<u64>,
    /// Human-readable explanation (sanitized).
    pub message: String,
}

/// An inclusive range of sequence numbers.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SeqRange {
    /// First `seq`.
    pub from: u64,
    /// Last `seq` (inclusive).
    pub to: u64,
}

/// How a hole in a chain is explained.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum GapKind {
    /// The next segment starts at a valid checkpoint, but nothing signed
    /// explains the missing events (tampered: `unexplained_deletion`).
    Anchored,
    /// A signed `sensor.gap` event covers it (incomplete).
    Declared,
    /// Nothing explains it (tampered).
    Undeclared,
}

/// A hole in a sensor's chain.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct GapReport {
    /// Missing positions.
    pub from: u64,
    /// Last missing position (inclusive).
    pub to: u64,
    /// Explanation.
    pub kind: GapKind,
    /// Line of the first event after the hole.
    pub line: u64,
}

/// A `sensor.gap` event found in the chain.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct DeclaredGapReport {
    /// First lost position.
    pub from: u64,
    /// Last lost position (inclusive).
    pub to: u64,
    /// Reason given by the sensor (sanitized).
    pub reason: String,
    /// `seq` of the `sensor.gap` event.
    pub seq: u64,
    /// Line of the `sensor.gap` event.
    pub line: u64,
    /// Whether the `sensor.gap` event is covered by a valid checkpoint.
    pub signed: bool,
}

/// Per-sensor summary.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SensorReport {
    /// Sensor UUID.
    pub sensor: String,
    /// Lowest `seq` present.
    pub first_seq: Option<u64>,
    /// Highest `seq` present.
    pub last_seq: Option<u64>,
    /// Number of events accepted in the chain.
    pub events: u64,
    /// Number of distinct valid checkpoints.
    pub checkpoints: u64,
    /// Highest `seq` covered by a valid checkpoint.
    pub last_signed_seq: Option<u64>,
    /// Keys that signed valid checkpoints or were introduced by rotation.
    pub keys: Vec<String>,
    /// Contiguous runs of events present.
    pub segments: Vec<SeqRange>,
    /// Holes between segments.
    pub gaps: Vec<GapReport>,
    /// `sensor.gap` events.
    pub declared_gaps: Vec<DeclaredGapReport>,
    /// Events present but not covered by a valid checkpoint.
    pub unsigned: Vec<SeqRange>,
    /// Events whose `data.completeness` says they come from a capture that
    /// can miss events without declaring it (best effort, §6).
    #[serde(default)]
    pub best_effort_events: u64,
}

/// Result of verifying an export.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Report {
    /// Always [`REPORT_FORMAT`].
    pub format: String,
    /// Overall result.
    pub status: Status,
    /// `pinned` when a keys file (version 2) was given, `pinned_legacy` for a
    /// version 1 keys file (no validity periods), else `embedded`.
    pub key_source: String,
    /// Lines read, including blank lines.
    pub lines: u64,
    /// Event lines parsed.
    pub events: u64,
    /// Checkpoint lines parsed.
    pub checkpoints: u64,
    /// Number of tampered findings (including omitted ones).
    pub tampered_findings: u64,
    /// Number of incomplete findings (including omitted ones).
    pub incomplete_findings: u64,
    /// Per-sensor summaries, sorted by sensor.
    pub sensors: Vec<SensorReport>,
    /// Findings, in the order found, at most `max_findings`.
    pub findings: Vec<Finding>,
    /// Findings not listed because of the limit.
    pub findings_omitted: u64,
}

impl Report {
    /// The first tampered finding, if any.
    pub fn first_tampered(&self) -> Option<&Finding> {
        self.findings
            .iter()
            .find(|f| f.severity == Severity::Tampered)
    }

    /// Exit code used by `undenia-verify`: 0 intact, 1 incomplete, 2 tampered.
    pub fn exit_code(&self) -> i32 {
        match self.status {
            Status::Intact => 0,
            Status::Incomplete => 1,
            Status::Tampered => 2,
        }
    }
}

/// A finding produced while a sensor state is borrowed: (code, seq, to_seq, message).
type Out = (FindingCode, Option<u64>, Option<u64>, String);

/// A finding computed in `finish`: (code, line, sensor, seq, to_seq, message).
type Deferred = (
    FindingCode,
    Option<u64>,
    Uuid7,
    Option<u64>,
    Option<u64>,
    String,
);

#[derive(Clone, Debug)]
struct PendingCheckpoint {
    seq: u64,
    head: Hash256,
    key: PublicKey,
    line: u64,
}

#[derive(Clone, Debug)]
struct Hole {
    from: u64,
    to: u64,
    line: u64,
    anchored: bool,
}

#[derive(Clone, Debug)]
struct Segment {
    from: u64,
    to: u64,
    signed_upto: Option<u64>,
}

#[derive(Debug)]
struct SensorState {
    id: Uuid7,
    /// Last accepted event: (seq, entry hash).
    last: Option<(u64, Hash256)>,
    first_seq: Option<u64>,
    events: u64,
    segments: Vec<Segment>,
    /// Entry hashes of events `window_start ..= last` not yet signed.
    window: VecDeque<Hash256>,
    window_start: u64,
    window_overflow: bool,
    /// Highest valid checkpoint seen (seq, head).
    max_cp: Option<(u64, Hash256)>,
    checkpoints: u64,
    pending: Vec<PendingCheckpoint>,
    pending_overflow: bool,
    /// (from_seq, key in force from that position; None = not yet known).
    key_history: Vec<(u64, Option<PublicKey>)>,
    keys_seen: BTreeSet<PublicKey>,
    /// Key in force at the end of the previous segment: accepted for the
    /// first checkpoint of a new segment even if not pinned (it may have been
    /// introduced by a rotation that is in the export).
    carried_key: Option<PublicKey>,
    /// Keys replaced by a valid rotation: never accepted again.
    retired: BTreeSet<PublicKey>,
    holes: Vec<Hole>,
    declared: Vec<DeclaredGapReport>,
    /// Events marked as best-effort capture, and the (seq, line) of the first.
    best_effort: u64,
    first_best_effort: Option<(u64, u64)>,
}

impl SensorState {
    fn new(id: Uuid7) -> Self {
        Self {
            id,
            last: None,
            first_seq: None,
            events: 0,
            segments: Vec::new(),
            window: VecDeque::new(),
            window_start: 0,
            window_overflow: false,
            max_cp: None,
            checkpoints: 0,
            pending: Vec::new(),
            pending_overflow: false,
            key_history: Vec::new(),
            keys_seen: BTreeSet::new(),
            carried_key: None,
            retired: BTreeSet::new(),
            holes: Vec::new(),
            declared: Vec::new(),
            best_effort: 0,
            first_best_effort: None,
        }
    }

    /// The key entry in force at `seq`: the last one starting at or before
    /// `seq`, or the oldest one if all start later. Never fails.
    fn key_entry_at(&mut self, seq: u64) -> &mut Option<PublicKey> {
        if self.key_history.is_empty() {
            self.key_history.push((0, None));
        }
        let idx = self
            .key_history
            .iter()
            .rposition(|(from, _)| *from <= seq)
            .unwrap_or(0);
        &mut self.key_history[idx].1
    }

    fn hash_at(&self, seq: u64) -> Option<Hash256> {
        let (last, _) = self.last?;
        if seq < self.window_start || seq > last {
            return None;
        }
        let idx = usize::try_from(seq - self.window_start).ok()?;
        self.window.get(idx).copied()
    }

    fn current_segment(&mut self) -> Option<&mut Segment> {
        self.segments.last_mut()
    }

    /// Marks events up to `seq` as signed and frees their hashes.
    fn mark_signed(&mut self, seq: u64) {
        if let Some(seg) = self.current_segment() {
            if seq >= seg.from.saturating_sub(1) {
                seg.signed_upto = Some(seg.signed_upto.map_or(seq, |s| s.max(seq)));
            }
        }
        self.release_window(seq);
        // Keep only the key entry in force at `seq` and later ones.
        if let Some(pos) = self.key_history.iter().rposition(|(from, _)| *from <= seq) {
            self.key_history.drain(..pos);
        }
    }

    /// Frees the hashes of the unsigned events up to `seq`.
    fn release_window(&mut self, seq: u64) {
        while self.window_start <= seq && !self.window.is_empty() {
            self.window.pop_front();
            self.window_start += 1;
        }
        if self.window.is_empty() {
            self.window_start = self.window_start.max(seq.saturating_add(1));
        }
    }

    /// Keeps the hash of an unsigned event, dropping the oldest one beyond
    /// [`MAX_UNSIGNED_WINDOW`]. True the first time that happens.
    fn push_unsigned(&mut self, h: Hash256) -> bool {
        self.window.push_back(h);
        if self.window.len() > MAX_UNSIGNED_WINDOW {
            self.window.pop_front();
            self.window_start += 1;
            if !self.window_overflow {
                self.window_overflow = true;
                return true;
            }
        }
        false
    }
}

/// Streaming verifier. See the module documentation.
pub struct Verifier {
    opts: VerifyOptions,
    sensors: BTreeMap<Uuid7, SensorState>,
    findings: Vec<Finding>,
    omitted: u64,
    tampered: u64,
    incomplete: u64,
    lines: u64,
    events: u64,
    checkpoints: u64,
}

impl Verifier {
    /// A verifier with the given options.
    pub fn new(opts: VerifyOptions) -> Self {
        Self {
            opts,
            sensors: BTreeMap::new(),
            findings: Vec::new(),
            omitted: 0,
            tampered: 0,
            incomplete: 0,
            lines: 0,
            events: 0,
            checkpoints: 0,
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn report(
        &mut self,
        code: FindingCode,
        line: Option<u64>,
        sensor: Option<&Uuid7>,
        seq: Option<u64>,
        to_seq: Option<u64>,
        message: &str,
    ) {
        let severity = code.severity();
        match severity {
            Severity::Tampered => self.tampered += 1,
            Severity::Incomplete => self.incomplete += 1,
            Severity::Info => {}
        }
        if self.findings.len() >= self.opts.max_findings {
            self.omitted += 1;
            return;
        }
        self.findings.push(Finding {
            severity,
            code,
            line,
            sensor: sensor.map(ToString::to_string),
            seq,
            to_seq,
            message: sanitize_for_display(message, 300),
        });
    }

    /// Feeds one line (without terminator). `line_no` is 1-based.
    pub fn push_line(&mut self, line_no: u64, bytes: &[u8]) -> Result<(), VerifyError> {
        self.lines += 1;
        if bytes.iter().all(|b| matches!(b, b' ' | b'\t' | b'\r')) {
            return Ok(());
        }
        match Line::parse(bytes) {
            Ok(Line::Event(e)) => {
                self.events += 1;
                self.push_event(line_no, e)
            }
            Ok(Line::Checkpoint(c)) => {
                self.checkpoints += 1;
                self.push_checkpoint(line_no, c)
            }
            Err(err) => {
                self.report(
                    FindingCode::MalformedLine,
                    Some(line_no),
                    None,
                    None,
                    None,
                    &format!("line {line_no} is not a valid event or checkpoint: {err}"),
                );
                Ok(())
            }
        }
    }

    /// Records a line that exceeded the size limit.
    pub fn push_oversized_line(&mut self, line_no: u64, len: usize) {
        self.lines += 1;
        self.report(
            FindingCode::LineTooLong,
            Some(line_no),
            None,
            None,
            None,
            &format!("line {line_no} is {len}+ bytes, over the limit; it was not read"),
        );
    }

    fn state(&mut self, id: Uuid7) -> Result<&mut SensorState, VerifyError> {
        if !self.sensors.contains_key(&id) && self.sensors.len() >= MAX_SENSORS {
            return Err(VerifyError::TooManySensors);
        }
        Ok(self
            .sensors
            .entry(id)
            .or_insert_with(|| SensorState::new(id)))
    }

    /// Checks that `key` may sign at position `seq` and records it.
    /// Returns a finding to report, if any.
    fn check_key(
        trusted: Option<&TrustedKeys>,
        st: &mut SensorState,
        seq: u64,
        key: PublicKey,
    ) -> Option<(FindingCode, String)> {
        Self::check_key_at(trusted, st, seq, seq, key)
    }

    /// [`Self::check_key`] where the keys file period is checked at
    /// `valid_at`: a rotation at `seq` is signed by the key in force just
    /// before it, at `seq − 1`.
    fn check_key_at(
        trusted: Option<&TrustedKeys>,
        st: &mut SensorState,
        seq: u64,
        valid_at: u64,
        key: PublicKey,
    ) -> Option<(FindingCode, String)> {
        let id = st.id;
        // A registered key signs only within its validity period, whatever
        // the export shows (it may hide the rotation that retired the key).
        if let Some(t) = trusted {
            if t.contains(&id, &key) && !t.allows(&id, &key, valid_at) {
                return Some((
                    FindingCode::RetiredKey,
                    format!("the checkpoint at seq {seq} is signed by key {key}, which the keys file does not allow at that position (retired or not yet valid)"),
                ));
            }
        }
        match *st.key_entry_at(seq) {
            Some(k) if k == key => None,
            Some(k) => Some((
                FindingCode::KeyMismatch,
                format!("the checkpoint at seq {seq} is signed by key {key}, but the key in force is {k}"),
            )),
            None => {
                let carried = st.carried_key == Some(key);
                if !carried && st.retired.contains(&key) {
                    return Some((
                        FindingCode::KeyMismatch,
                        format!("the checkpoint at seq {seq} is signed by key {key}, which a key rotation retired"),
                    ));
                }
                if let Some(t) = trusted {
                    if !carried && !t.contains(&id, &key) {
                        return Some((
                            FindingCode::UntrustedKey,
                            format!("key {key} is not registered for sensor {id}"),
                        ));
                    }
                }
                *st.key_entry_at(seq) = Some(key);
                st.keys_seen.insert(key);
                None
            }
        }
    }

    fn push_checkpoint(&mut self, line: u64, cp: Checkpoint) -> Result<(), VerifyError> {
        let sensor = cp.sensor;
        if let Err(e) = cp.verify_signature() {
            let why = match e {
                FormatError::BadPublicKey => "the key is not a valid Ed25519 public key",
                _ => "the signature does not verify",
            };
            self.report(
                FindingCode::BadSignature,
                Some(line),
                Some(&sensor),
                Some(cp.seq),
                None,
                &format!("the checkpoint at seq {} (line {line}): {why}", cp.seq),
            );
            return Ok(());
        }
        let trusted = self.opts.trusted_keys.clone();
        let st = self.state(sensor)?;
        let mut out: Vec<Out> = Vec::new();

        if let Some((ms, mh)) = st.max_cp {
            if cp.seq < ms {
                out.push((
                    FindingCode::CheckpointRollback,
                    Some(cp.seq),
                    None,
                    format!(
                        "the checkpoint at seq {} (line {line}) comes after a checkpoint at seq {ms}",
                        cp.seq
                    ),
                ));
                return self.flush(line, &sensor, out);
            }
            if cp.seq == ms {
                if cp.head != mh {
                    out.push((
                        FindingCode::Fork,
                        Some(cp.seq),
                        None,
                        format!(
                            "two valid checkpoints sign different heads at seq {} (line {line}): the chain was forked",
                            cp.seq
                        ),
                    ));
                }
                // Same head: a duplicate of a checkpoint already handled.
                return self.flush(line, &sensor, out);
            }
        }
        st.max_cp = Some((cp.seq, cp.head));

        let last_seq = st.last.map(|(s, _)| s);
        match last_seq {
            Some(last) if cp.seq <= last => {
                match st.hash_at(cp.seq) {
                    Some(h) if h == cp.head => {
                        if let Some((code, msg)) = Self::check_key(trusted.as_ref(), st, cp.seq, cp.key) {
                            out.push((code, Some(cp.seq), None, msg));
                        } else {
                            st.checkpoints += 1;
                            st.mark_signed(cp.seq);
                        }
                    }
                    Some(_) => out.push((
                        FindingCode::HeadMismatch,
                        Some(cp.seq),
                        None,
                        format!(
                            "the checkpoint at seq {} (line {line}) does not match the event at that seq: the event or an earlier one was modified",
                            cp.seq
                        ),
                    )),
                    None => out.push((
                        FindingCode::LimitReached,
                        Some(cp.seq),
                        None,
                        format!(
                            "the checkpoint at seq {} (line {line}) cannot be checked: it comes after later events of another segment, or after too many unsigned events",
                            cp.seq
                        ),
                    )),
                }
            }
            _ => {
                if st.pending.len() >= MAX_PENDING_CHECKPOINTS {
                    if !st.pending_overflow {
                        st.pending_overflow = true;
                        out.push((
                            FindingCode::LimitReached,
                            Some(cp.seq),
                            None,
                            format!("too many checkpoints ahead of their events (line {line}); some were not checked"),
                        ));
                    }
                } else {
                    st.pending.push(PendingCheckpoint {
                        seq: cp.seq,
                        head: cp.head,
                        key: cp.key,
                        line,
                    });
                }
            }
        }
        self.flush(line, &sensor, out)
    }

    fn flush(&mut self, line: u64, sensor: &Uuid7, out: Vec<Out>) -> Result<(), VerifyError> {
        for (code, seq, to, msg) in out {
            self.report(code, Some(line), Some(sensor), seq, to, &msg);
        }
        Ok(())
    }

    fn push_event(&mut self, line: u64, e: Event) -> Result<(), VerifyError> {
        let sensor = e.sensor;
        let trusted = self.opts.trusted_keys.clone();
        let st = self.state(sensor)?;
        let mut out: Vec<Out> = Vec::new();
        let m = e.seq;

        // Anchor candidate: a valid checkpoint at m − 1 that arrived before its event.
        let anchor = m
            .checked_sub(1)
            .and_then(|a| st.pending.iter().position(|p| p.seq == a))
            .map(|i| st.pending[i].clone());

        let mut new_segment = false;
        let mut anchored = false;
        match st.last {
            Some((last, _)) if m <= last => {
                out.push((
                    FindingCode::OutOfOrder,
                    Some(m),
                    None,
                    format!("the event at seq {m} (line {line}) comes after seq {last}: lines were reordered, duplicated or inserted"),
                ));
                return self.flush(line, &sensor, out);
            }
            Some((last, last_hash)) if m == last + 1 => {
                if e.prev != last_hash {
                    out.push((
                        FindingCode::ChainBroken,
                        Some(m),
                        None,
                        format!(
                            "the event at seq {m} (line {line}) does not link to seq {last}: one of them was modified, or an event was replaced"
                        ),
                    ));
                }
            }
            prev_last => {
                // First event of the sensor, or a jump forward.
                new_segment = true;
                let hole_from = prev_last.map_or(0, |(l, _)| l + 1);
                if m == 0 {
                    if e.prev != Hash256::ZERO {
                        out.push((
                            FindingCode::ChainBroken,
                            Some(m),
                            None,
                            format!("the event at seq 0 (line {line}) must have a zero prev"),
                        ));
                    }
                } else if let Some(a) = &anchor {
                    anchored = true;
                    if e.prev != a.head {
                        out.push((
                            FindingCode::ChainBroken,
                            Some(m),
                            None,
                            format!(
                                "the event at seq {m} (line {line}) does not link to the checkpoint at seq {} (line {})",
                                a.seq, a.line
                            ),
                        ));
                    }
                }
                if m > hole_from && (prev_last.is_some() || !anchored) {
                    st.holes.push(Hole {
                        from: hole_from,
                        to: m - 1,
                        line,
                        anchored,
                    });
                }
            }
        }

        if new_segment {
            // Close the previous segment and start a new one.
            st.window.clear();
            st.window_start = m;
            st.window_overflow = false;
            st.segments.push(Segment {
                from: m,
                to: m,
                signed_upto: None,
            });
            st.carried_key = st.last.and_then(|(l, _)| *st.key_entry_at(l));
            st.key_history
                .push((m.saturating_sub(u64::from(anchored)), None));
            if let Some(a) = &anchor {
                if let Some((code, msg)) = Self::check_key(trusted.as_ref(), st, a.seq, a.key) {
                    out.push((code, Some(a.seq), None, msg));
                } else {
                    st.checkpoints += 1;
                    if let Some(seg) = st.current_segment() {
                        seg.signed_upto = Some(a.seq);
                    }
                }
            }
            // Checkpoints ahead of a hole can no longer be matched.
            st.pending.retain(|p| p.seq >= m);
        }

        let h = e.entry_hash();
        st.last = Some((m, h));
        st.first_seq.get_or_insert(m);
        st.events += 1;
        if let Some(seg) = st.current_segment() {
            seg.to = m;
        }
        if is_best_effort(&e.data) {
            st.best_effort += 1;
            st.first_best_effort.get_or_insert((m, line));
        }
        if st.push_unsigned(h) {
            out.push((
                FindingCode::LimitReached,
                Some(m),
                None,
                format!("more than {MAX_UNSIGNED_WINDOW} events without a checkpoint at line {line}; older ones can no longer be checked"),
            ));
        }

        // Control events.
        match e.kind {
            Kind::SensorGap => match DeclaredGap::from_event(&e) {
                Ok(g) => {
                    st.declared.push(DeclaredGapReport {
                        from: g.from_seq,
                        to: g.to_seq,
                        reason: sanitize_for_display(&g.reason, 200),
                        seq: m,
                        line,
                        signed: false,
                    });
                }
                Err(err) => out.push((
                    FindingCode::MalformedGapEvent,
                    Some(m),
                    None,
                    format!("the sensor.gap event at seq {m} (line {line}) is invalid: {err}"),
                )),
            },
            Kind::SensorKeyRotated => {
                let parsed =
                    KeyRotation::from_data(&e.data).and_then(|r| r.verify(&sensor).map(|()| r));
                match parsed {
                    Err(err) => out.push((
                        FindingCode::InvalidKeyRotation,
                        Some(m),
                        None,
                        format!("the key rotation at seq {m} (line {line}) is invalid: {err}"),
                    )),
                    Ok(r) => {
                        if let Some((code, msg)) = Self::check_key_at(
                            trusted.as_ref(),
                            st,
                            m,
                            m.saturating_sub(1),
                            r.old_key,
                        ) {
                            let code = if code == FindingCode::KeyMismatch {
                                FindingCode::InvalidKeyRotation
                            } else {
                                code
                            };
                            out.push((
                                code,
                                Some(m),
                                None,
                                format!("the key rotation at seq {m} (line {line}): {msg}"),
                            ));
                        } else {
                            st.key_history.push((m, Some(r.new_key)));
                            st.retired.insert(r.old_key);
                            st.keys_seen.insert(r.new_key);
                        }
                    }
                }
            }
            _ => {}
        }

        // Checkpoints that were waiting for this event.
        let waiting: Vec<PendingCheckpoint> =
            st.pending.iter().filter(|p| p.seq == m).cloned().collect();
        st.pending.retain(|p| p.seq > m);
        for p in waiting {
            if p.head != h {
                out.push((
                    FindingCode::HeadMismatch,
                    Some(m),
                    None,
                    format!(
                        "the checkpoint at seq {m} (line {}) does not match the event at line {line}: the event or an earlier one was modified",
                        p.line
                    ),
                ));
            } else if let Some((code, msg)) = Self::check_key(trusted.as_ref(), st, m, p.key) {
                out.push((code, Some(m), None, msg));
            } else {
                st.checkpoints += 1;
                st.mark_signed(m);
            }
        }
        self.flush(line, &sensor, out)
    }

    /// Compares the export with the platform receipts (§7).
    fn check_receipts(&mut self, receipts: &Receipts, deferred: &mut Vec<Deferred>) {
        for (n, r) in &receipts.lines {
            let r = match r {
                Ok(r) => r,
                Err(why) => {
                    self.report(
                        FindingCode::BadReceipt,
                        None,
                        None,
                        None,
                        None,
                        &format!("line {n} of the receipts file is not a receipt signed by the platform key: {why}"),
                    );
                    continue;
                }
            };
            let id = r.sensor;
            let Some(st) = self.sensors.get(&id) else {
                deferred.push((
                    FindingCode::ShorterThanReceipt,
                    None,
                    id,
                    Some(r.last_seq),
                    None,
                    format!(
                        "the platform receipt (receipts line {n}) says events up to seq {} were stored, but the export has no event of this sensor",
                        r.last_seq
                    ),
                ));
                continue;
            };
            let cut = st.last.is_none_or(|(last, _)| last < r.last_seq);
            match st.last {
                Some((last, _)) if last < r.last_seq => deferred.push((
                    FindingCode::ShorterThanReceipt,
                    None,
                    id,
                    Some(last.saturating_add(1)),
                    Some(r.last_seq),
                    format!(
                        "the export stops at seq {last}, but the platform receipt (receipts line {n}) says events up to seq {} were stored: the export was cut",
                        r.last_seq
                    ),
                )),
                Some((last, h)) if last == r.last_seq && h != r.head => deferred.push((
                    FindingCode::ReceiptMismatch,
                    None,
                    id,
                    Some(last),
                    None,
                    format!("the event at seq {last} is not the one the platform receipt (receipts line {n}) says was stored"),
                )),
                _ => {}
            }
            let signed = st.segments.iter().filter_map(|s| s.signed_upto).max();
            if !cut && signed.is_none_or(|s| s < r.last_cp_seq) {
                deferred.push((
                    FindingCode::ShorterThanReceipt,
                    None,
                    id,
                    Some(r.last_cp_seq),
                    None,
                    format!(
                        "the platform receipt (receipts line {n}) says a checkpoint at seq {} was stored, but the export is signed only up to {}",
                        r.last_cp_seq,
                        signed.map_or("nothing".to_owned(), |s| format!("seq {s}"))
                    ),
                ));
            }
        }
    }

    /// Ends verification and builds the report.
    pub fn finish(mut self) -> Report {
        let trusted = self.opts.trusted_keys.clone();
        let mut deferred: Vec<Deferred> = Vec::new();
        let mut reports = Vec::new();
        for st in self.sensors.values_mut() {
            let id = st.id;
            // Signed coverage of declared gaps.
            for d in st.declared.iter_mut() {
                d.signed = st
                    .segments
                    .iter()
                    .any(|s| s.from <= d.seq && s.signed_upto.is_some_and(|u| u >= d.seq));
            }
            let mut signed_declared: Vec<(u64, u64)> = st
                .declared
                .iter()
                .filter(|d| d.signed)
                .map(|d| (d.from, d.to))
                .collect();
            signed_declared.sort_unstable();
            for d in &st.declared {
                deferred.push((
                    FindingCode::DeclaredGap,
                    Some(d.line),
                    id,
                    Some(d.from),
                    Some(d.to),
                    format!(
                        "the sensor declared that {} lost (reason: {}){}",
                        seqs(d.from, d.to),
                        d.reason,
                        if d.signed {
                            ""
                        } else {
                            "; this declaration is not signed"
                        }
                    ),
                ));
            }
            let mut gaps = Vec::new();
            for hole in &st.holes {
                let kind = if covered(&signed_declared, hole.from, hole.to) {
                    GapKind::Declared
                } else if hole.anchored {
                    GapKind::Anchored
                } else {
                    GapKind::Undeclared
                };
                match kind {
                    GapKind::Anchored => deferred.push((
                        FindingCode::UnexplainedDeletion,
                        Some(hole.line),
                        id,
                        Some(hole.from),
                        Some(hole.to),
                        format!(
                            "{} removed between two signed segments (the next one starts at a valid checkpoint) and no signed sensor.gap explains it: unexplained deletion",
                            seqs(hole.from, hole.to)
                        ),
                    )),
                    GapKind::Undeclared => deferred.push((
                        FindingCode::UndeclaredGap,
                        Some(hole.line),
                        id,
                        Some(hole.from),
                        Some(hole.to),
                        format!(
                            "{} missing before line {} and nothing signed explains it: deleted",
                            seqs(hole.from, hole.to),
                            hole.line
                        ),
                    )),
                    GapKind::Declared => {}
                }
                gaps.push(GapReport {
                    from: hole.from,
                    to: hole.to,
                    kind,
                    line: hole.line,
                });
            }
            let mut unsigned = Vec::new();
            for seg in &st.segments {
                let from = seg
                    .signed_upto
                    .map_or(seg.from, |u| u.saturating_add(1).max(seg.from));
                if from <= seg.to {
                    unsigned.push(SeqRange { from, to: seg.to });
                    deferred.push((
                        FindingCode::UnsignedEvents,
                        None,
                        id,
                        Some(from),
                        Some(seg.to),
                        format!("{} not covered by any valid checkpoint", seqs(from, seg.to)),
                    ));
                }
            }
            let last = st.last.map(|(s, _)| s);
            for p in &st.pending {
                // Signed checkpoints beyond the last event present.
                if let Some(t) = &trusted {
                    if t.contains(&id, &p.key) && !t.allows(&id, &p.key, p.seq) {
                        deferred.push((
                            FindingCode::RetiredKey,
                            Some(p.line),
                            id,
                            Some(p.seq),
                            None,
                            format!(
                                "the checkpoint at seq {} is signed by key {}, which the keys file does not allow at that position (retired or not yet valid)",
                                p.seq, p.key
                            ),
                        ));
                        continue;
                    }
                }
                let key_ok = match &trusted {
                    Some(t) => {
                        t.contains(&id, &p.key)
                            || st
                                .key_history
                                .iter()
                                .any(|(_, k)| k.as_ref() == Some(&p.key))
                    }
                    None => true,
                };
                if !key_ok {
                    deferred.push((
                        FindingCode::UntrustedKey,
                        Some(p.line),
                        id,
                        Some(p.seq),
                        None,
                        format!("key {} is not registered for sensor {id}", p.key),
                    ));
                    continue;
                }
                st.keys_seen.insert(p.key);
                let from = last.map_or(0, |l| l + 1);
                deferred.push((
                    FindingCode::MissingSignedEvents,
                    Some(p.line),
                    id,
                    Some(from),
                    Some(p.seq),
                    format!(
                        "the checkpoint at line {} signs events up to seq {} but the export stops before seq {from}",
                        p.line, p.seq
                    ),
                ));
            }
            if let Some((seq, line)) = st.first_best_effort {
                deferred.push((
                    FindingCode::BestEffortCapture,
                    Some(line),
                    id,
                    Some(seq),
                    None,
                    format!(
                        "{} event(s) of this sensor, the first at seq {seq}, come from a best-effort capture that can miss events without recording a sensor.gap: the evidence is authentic but may be partial",
                        st.best_effort
                    ),
                ));
            }
            reports.push(SensorReport {
                sensor: id.to_string(),
                first_seq: st.first_seq,
                last_seq: last,
                events: st.events,
                checkpoints: st.checkpoints,
                last_signed_seq: st.segments.iter().filter_map(|s| s.signed_upto).max(),
                keys: st.keys_seen.iter().map(PublicKey::to_b64).collect(),
                segments: st
                    .segments
                    .iter()
                    .map(|s| SeqRange {
                        from: s.from,
                        to: s.to,
                    })
                    .collect(),
                gaps,
                declared_gaps: st.declared.clone(),
                unsigned,
                best_effort_events: st.best_effort,
            });
        }
        if let Some(receipts) = self.opts.receipts.clone() {
            self.check_receipts(&receipts, &mut deferred);
        }
        for (code, line, id, seq, to, msg) in deferred {
            self.report(code, line, Some(&id), seq, to, &msg);
        }
        if self.events == 0 {
            self.report(
                FindingCode::NoEvents,
                None,
                None,
                None,
                None,
                "the export contains no events",
            );
        }
        // Sorted by line (stable), findings without a line last.
        self.findings.sort_by_key(|f| f.line.unwrap_or(u64::MAX));
        let status = if self.tampered > 0 {
            Status::Tampered
        } else if self.incomplete > 0 {
            Status::Incomplete
        } else {
            Status::Intact
        };
        Report {
            format: REPORT_FORMAT.into(),
            status,
            key_source: match &self.opts.trusted_keys {
                Some(t) if t.is_legacy() => "pinned_legacy",
                Some(_) => "pinned",
                None => "embedded",
            }
            .into(),
            lines: self.lines,
            events: self.events,
            checkpoints: self.checkpoints,
            tampered_findings: self.tampered,
            incomplete_findings: self.incomplete,
            sensors: reports,
            findings: self.findings,
            findings_omitted: self.omitted,
        }
    }
}

/// Name of the optional `data` member that qualifies the capture (§6).
pub const COMPLETENESS_MEMBER: &str = "completeness";

/// Value of `data.completeness` for a source that observes every
/// occurrence or records its losses as `sensor.gap`.
pub const COMPLETENESS_EXHAUSTIVE: &str = "exhaustive";

/// Value of `data.completeness` for a source that can miss events without
/// recording a `sensor.gap` (for example periodic sampling).
pub const COMPLETENESS_BEST_EFFORT: &str = "best_effort";

/// Whether an event's `data` says it comes from a best-effort capture: the
/// `completeness` member is present and is anything but `"exhaustive"`
/// (unknown values and non-string values are treated as best effort, the
/// cautious reading).
pub fn is_best_effort(data: &serde_json::Map<String, Value>) -> bool {
    match data.get(COMPLETENESS_MEMBER) {
        None => false,
        Some(Value::String(s)) => s != COMPLETENESS_EXHAUSTIVE,
        Some(_) => true,
    }
}

/// "the event at seq 6 is" / "the events at seq 5 to 9 are".
fn seqs(from: u64, to: u64) -> String {
    if from == to {
        format!("the event at seq {from} is")
    } else {
        format!("the events at seq {from} to {to} are")
    }
}

/// Whether the sorted ranges cover `from..=to` entirely.
fn covered(ranges: &[(u64, u64)], from: u64, to: u64) -> bool {
    let mut next = from;
    for &(a, b) in ranges {
        if a > next {
            break;
        }
        if b >= next {
            if b >= to {
                return true;
            }
            next = b + 1;
        }
    }
    false
}

/// Verifies an export read from `reader`, line by line.
pub fn verify_reader<R: BufRead>(reader: R, opts: VerifyOptions) -> Result<Report, VerifyError> {
    let mut v = Verifier::new(opts);
    for item in LineReader::new(reader) {
        let (no, raw) = item?;
        match raw {
            RawLine::Line(bytes) => v.push_line(no, &bytes)?,
            RawLine::TooLong { len } => v.push_oversized_line(no, len),
        }
    }
    Ok(v.finish())
}

/// Verifies an export held in memory.
pub fn verify_export(export: &[u8], opts: VerifyOptions) -> Result<Report, VerifyError> {
    verify_reader(export, opts)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn coverage() {
        assert!(covered(&[(1, 3), (4, 9)], 2, 8));
        assert!(!covered(&[(1, 3), (5, 9)], 2, 8));
        assert!(covered(&[(0, 0), (0, 10)], 3, 3));
        assert!(!covered(&[], 3, 3));
        assert!(!covered(&[(5, 9)], 3, 6));
    }

    #[test]
    fn severities() {
        assert_eq!(FindingCode::Fork.severity(), Severity::Tampered);
        assert_eq!(FindingCode::UnsignedEvents.severity(), Severity::Incomplete);
        assert_eq!(FindingCode::BestEffortCapture.severity(), Severity::Info);
    }

    #[test]
    fn best_effort_member() {
        let m = |v: Value| v.as_object().cloned().unwrap_or_default();
        assert!(!is_best_effort(&m(serde_json::json!({"pid": 1}))));
        assert!(!is_best_effort(&m(
            serde_json::json!({"completeness": "exhaustive"})
        )));
        assert!(is_best_effort(&m(
            serde_json::json!({"completeness": "best_effort"})
        )));
        assert!(is_best_effort(&m(
            serde_json::json!({"completeness": "sampled"})
        )));
        assert!(is_best_effort(&m(serde_json::json!({"completeness": 1}))));
        assert!(is_best_effort(&m(
            serde_json::json!({"completeness": null})
        )));
    }
}
