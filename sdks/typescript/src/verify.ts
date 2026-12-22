// SPDX-License-Identifier: Apache-2.0
/**
 * Independent verification of a JSON Lines export (SPEC.md §7), in Node.js
 * and in browsers.
 *
 * An independent implementation of the reference verifier (`undenia-verify`):
 * same streaming rules, same finding codes, same JSON report
 * (`undenia-verify-report/1`) and same exit codes: 0 intact, 1 incomplete,
 * 2 tampered, 3 input error.
 * @module
 */
import { entryHash, validateEvent, ZERO_HASH } from "./chain.js";
import { validateCheckpoint, verifyCheckpointSignature, verifyKeyRotation } from "./checkpoint.js";
import { b64urlDecode, bytesEqual, isUuidV7 } from "./encoding.js";
import { isSmallOrderEncoding } from "./ed25519.js";
import { JcsError, type JsonObject, parse } from "./jcs.js";

export const REPORT_FORMAT = "undenia-verify-report/1";
export const DEFAULT_MAX_FINDINGS = 1000;
export const MAX_SENSORS = 65_536;
export const MAX_UNSIGNED_WINDOW = 1 << 20;
export const MAX_PENDING_CHECKPOINTS = 1024;
export const MAX_LINE_BYTES = 1 << 20;
export const MAX_GAP_REASON_BYTES = 1024;

/** Finding codes that make an export tampered. */
export const TAMPERED_CODES: ReadonlySet<string> = new Set([
  "malformed_line",
  "line_too_long",
  "chain_broken",
  "out_of_order",
  "undeclared_gap",
  "bad_signature",
  "untrusted_key",
  "key_mismatch",
  "retired_key",
  "unexplained_deletion",
  "head_mismatch",
  "fork",
  "checkpoint_rollback",
  "invalid_key_rotation",
]);
/** Finding codes that make an export incomplete. */
export const INCOMPLETE_CODES: ReadonlySet<string> = new Set([
  "unsigned_events",
  "declared_gap",
  "missing_signed_events",
  "malformed_gap_event",
  "limit_reached",
  "no_events",
]);
/** Informative finding codes: they never change the status (SPEC §6 `completeness`). */
export const INFO_CODES: ReadonlySet<string> = new Set(["best_effort_capture"]);

/** `data.completeness` of a source that observes every occurrence or records its losses as `sensor.gap`. */
export const COMPLETENESS_EXHAUSTIVE = "exhaustive";

/**
 * Whether an event's `data` says it comes from a best-effort capture: `completeness` is present
 * and is anything but `"exhaustive"` (unknown and non-string values are read as best effort).
 */
export function isBestEffort(data: unknown): boolean {
  if (data === null || typeof data !== "object" || Array.isArray(data)) return false;
  if (!Object.prototype.hasOwnProperty.call(data, "completeness")) return false;
  return (data as Record<string, unknown>)["completeness"] !== COMPLETENESS_EXHAUSTIVE;
}

/** Verdict; the value is the CLI exit code. */
export enum Status {
  INTACT = 0,
  INCOMPLETE = 1,
  TAMPERED = 2,
  ERROR = 3,
}

const STATUS_NAME: Record<Status, string> = {
  [Status.INTACT]: "intact",
  [Status.INCOMPLETE]: "incomplete",
  [Status.TAMPERED]: "tampered",
  [Status.ERROR]: "error",
};

/** Lowercase name of a status. */
export function statusName(status: Status): string {
  return STATUS_NAME[status];
}

/** The input cannot be verified at all (exit code 3). */
export class VerifyInputError extends Error {
  override name = "VerifyInputError";
}

/** Registered keys: sensor UUID -> base64url Ed25519 public keys. */
/**
 * A registered key and the positions it may sign, `from_seq` to `until_seq`
 * inclusive (`null`: no end). See SPEC §5 and §7.
 */
export interface KeyValidity {
  readonly key: string;
  readonly from_seq: number;
  readonly until_seq: number | null;
}

/**
 * Registered keys per sensor: plain base64url keys (valid at every position,
 * keys file version 1) or {@link KeyValidity} entries (keys file version 2).
 */
export type TrustedKeys = Readonly<Record<string, readonly (string | KeyValidity)[]>>;

const validityContains = (v: KeyValidity, seq: number): boolean => seq >= v.from_seq && (v.until_seq === null || seq <= v.until_seq);

/** One finding. `code` is stable; `message` is for humans (sanitized). */
export interface Finding {
  severity: "tampered" | "incomplete" | "info";
  code: string;
  line: number | null;
  sensor: string | null;
  seq: number | null;
  to_seq: number | null;
  message: string;
}

/** Per-sensor summary (SPEC.md §7 step 4). */
export interface SensorReport {
  sensor: string;
  first_seq: number | null;
  last_seq: number | null;
  events: number;
  checkpoints: number;
  last_signed_seq: number | null;
  keys: string[];
  segments: { from: number; to: number }[];
  gaps: { from: number; to: number; kind: "anchored" | "declared" | "undeclared"; line: number }[];
  declared_gaps: { from: number; to: number; reason: string; seq: number; line: number; signed: boolean }[];
  unsigned: { from: number; to: number }[];
  /** Events from a best-effort capture (`data.completeness`, SPEC §6). */
  best_effort_events: number;
}

/** Result of a verification (`undenia-verify-report/1`). */
export class Report {
  keySource: "embedded" | "pinned" | "pinned_legacy" = "embedded";
  lines = 0;
  events = 0;
  checkpoints = 0;
  tamperedFindings = 0;
  incompleteFindings = 0;
  sensors: SensorReport[] = [];
  findings: Finding[] = [];
  findingsOmitted = 0;
  error: string | null = null;

  constructor(public status: Status) {}

  static inputError(message: string): Report {
    const r = new Report(Status.ERROR);
    r.error = sanitizeForDisplay(message, 300);
    return r;
  }

  get exitCode(): number {
    return this.status;
  }

  /** Sorted set of the codes of the listed findings. */
  get codes(): string[] {
    return [...new Set(this.findings.map((f) => f.code))].sort();
  }

  firstTampered(): Finding | undefined {
    return this.findings.find((f) => f.severity === "tampered");
  }

  toJSON(): Record<string, unknown> {
    if (this.status === Status.ERROR) return { format: REPORT_FORMAT, status: "error", error: this.error };
    return {
      format: REPORT_FORMAT,
      status: statusName(this.status),
      key_source: this.keySource,
      lines: this.lines,
      events: this.events,
      checkpoints: this.checkpoints,
      tampered_findings: this.tamperedFindings,
      incomplete_findings: this.incompleteFindings,
      sensors: this.sensors,
      findings: this.findings,
      findings_omitted: this.findingsOmitted,
    };
  }
}

/** True when nothing could be read: the CLI then exits with 3 (input error). */
export function isEmpty(report: Report): boolean {
  return report.events === 0 && report.checkpoints === 0 && report.tamperedFindings === 0;
}

const textEncoder = new TextEncoder();

/** Escape control and bidirectional characters; cut after `limit` UTF-8 bytes. */
export function sanitizeForDisplay(text: string, limit: number): string {
  let out = "";
  let size = 0;
  for (const ch of text) {
    if (size >= limit) {
      out += "…";
      break;
    }
    const code = ch.codePointAt(0)!;
    const control = code < 0x20 || (code >= 0x7f && code <= 0x9f);
    const bidi = code === 0x200e || code === 0x200f || (code >= 0x202a && code <= 0x202e) || (code >= 0x2066 && code <= 0x2069);
    const piece = control || bidi ? `\\u{${code.toString(16)}}` : ch;
    out += piece;
    size += textEncoder.encode(piece).length;
  }
  return out;
}

interface Pending {
  seq: number;
  head: Uint8Array;
  key: string;
  line: number;
}
interface Hole {
  start: number;
  end: number;
  line: number;
  anchored: boolean;
}
interface Segment {
  start: number;
  end: number;
  signedUpto: number | null;
}
interface KeyEntry {
  start: number;
  key: string | null;
}
interface Declared {
  start: number;
  end: number;
  reason: string;
  seq: number;
  line: number;
  signed: boolean;
}
type Out = [code: string, seq: number | null, toSeq: number | null, message: string];

class SensorState {
  last: [number, Uint8Array] | null = null;
  firstSeq: number | null = null;
  events = 0;
  segments: Segment[] = [];
  window: Uint8Array[] = [];
  windowHead = 0; // index of the first live hash in `window`
  windowStart = 0;
  windowOverflow = false;
  maxCp: [number, Uint8Array] | null = null;
  checkpoints = 0;
  pending: Pending[] = [];
  pendingOverflow = false;
  keyHistory: KeyEntry[] = [];
  keysSeen = new Set<string>();
  /** Key in force at the end of the previous segment: accepted for the first checkpoint of a new segment even if not pinned. */
  carriedKey: string | null = null;
  /** Keys replaced by a valid rotation: never accepted again. */
  retired = new Set<string>();
  holes: Hole[] = [];
  declared: Declared[] = [];
  /** Events marked best effort, and [seq, line] of the first one. */
  bestEffort = 0;
  firstBestEffort: [number, number] | null = null;

  constructor(readonly id: string) {}

  windowLength(): number {
    return this.window.length - this.windowHead;
  }

  windowPop(): void {
    this.windowHead++;
    if (this.windowHead > 4096 && this.windowHead * 2 > this.window.length) {
      this.window = this.window.slice(this.windowHead);
      this.windowHead = 0;
    }
  }

  windowClear(): void {
    this.window = [];
    this.windowHead = 0;
  }

  keyEntry(seq: number): KeyEntry {
    if (!this.keyHistory.length) this.keyHistory.push({ start: 0, key: null });
    for (let i = this.keyHistory.length - 1; i >= 0; i--) if (this.keyHistory[i]!.start <= seq) return this.keyHistory[i]!;
    return this.keyHistory[0]!;
  }

  hashAt(seq: number): Uint8Array | null {
    if (this.last === null || seq < this.windowStart || seq > this.last[0]) return null;
    const index = seq - this.windowStart;
    return index < this.windowLength() ? this.window[this.windowHead + index]! : null;
  }

  markSigned(seq: number): void {
    const seg = this.segments[this.segments.length - 1];
    if (seg && seq >= Math.max(seg.start - 1, 0)) seg.signedUpto = seg.signedUpto === null ? seq : Math.max(seg.signedUpto, seq);
    while (this.windowStart <= seq && this.windowLength() > 0) {
      this.windowPop();
      this.windowStart++;
    }
    if (this.windowLength() === 0) this.windowStart = Math.max(this.windowStart, seq + 1);
    let pos = -1;
    this.keyHistory.forEach((e, i) => {
      if (e.start <= seq) pos = i;
    });
    if (pos > 0) this.keyHistory.splice(0, pos);
  }
}

const seqs = (a: number, b: number): string => (a === b ? `the event at seq ${a} is` : `the events at seq ${a} to ${b} are`);

function covered(ranges: [number, number][], start: number, end: number): boolean {
  let next = start;
  for (const [a, b] of ranges) {
    if (a > next) break;
    if (b >= next) {
      if (b >= end) return true;
      next = b + 1;
    }
  }
  return false;
}

function compareKeys(a: string, b: string): number {
  const x = b64urlDecode(a);
  const y = b64urlDecode(b);
  for (let i = 0; i < Math.min(x.length, y.length); i++) if (x[i] !== y[i]) return x[i]! - y[i]!;
  return x.length - y.length;
}

function parseGap(data: JsonObject, seq: number): [number, number, string] | string {
  const { from_seq: lo, to_seq: hi, reason } = data;
  if (!Number.isSafeInteger(lo) || !Number.isSafeInteger(hi) || (lo as number) < 0 || (hi as number) < 0) {
    return "from_seq and to_seq must be integers in 0..=2^53-1";
  }
  if (typeof reason !== "string") return "reason must be a string";
  if ((lo as number) > (hi as number)) return "from_seq must be <= to_seq";
  if ((hi as number) > seq) return "to_seq must be <= the gap event's seq";
  if (textEncoder.encode(reason).length > MAX_GAP_REASON_BYTES) return "reason must be at most 1024 bytes";
  return [lo as number, hi as number, reason];
}

function isBlank(raw: Uint8Array): boolean {
  return raw.every((b) => b === 0x20 || b === 0x09 || b === 0x0d);
}

/** Options of the verifier. */
export interface VerifyOptions {
  /** Registered keys per sensor. Without them, signatures are checked against embedded keys. */
  trustedKeys?: TrustedKeys;
  /** How many findings to list (all are counted). */
  maxFindings?: number;
  /** Lines over this many bytes (without terminator) are rejected unread. */
  maxLineBytes?: number;
}

/** Streaming verifier: feed lines with {@link Verifier.pushLine}, then call {@link Verifier.finish}. */
export class Verifier {
  private readonly trusted: Map<string, Map<string, KeyValidity[]>> | null;
  private readonly legacyKeys: boolean = false;
  private readonly maxFindings: number;
  private readonly sensors = new Map<string, SensorState>();
  private findings: Finding[] = [];
  private omitted = 0;
  private tampered = 0;
  private incomplete = 0;
  private lines = 0;
  private events = 0;
  private checkpoints = 0;

  constructor(options: VerifyOptions = {}) {
    if (options.trustedKeys) {
      this.trusted = new Map();
      for (const [sensor, keys] of Object.entries(options.trustedKeys)) {
        const registered = new Map<string, KeyValidity[]>();
        for (const k of keys) {
          const v: KeyValidity = typeof k === "string" ? { key: k, from_seq: 0, until_seq: null } : k;
          if (typeof k === "string") this.legacyKeys = true;
          registered.set(v.key, [...(registered.get(v.key) ?? []), v]);
        }
        this.trusted.set(sensor, registered);
      }
    } else {
      this.trusted = null;
    }
    this.maxFindings = options.maxFindings ?? DEFAULT_MAX_FINDINGS;
  }

  private report(code: string, line: number | null, sensor: string | null, seq: number | null, toSeq: number | null, message: string): void {
    const severity = TAMPERED_CODES.has(code) ? "tampered" : INFO_CODES.has(code) ? "info" : "incomplete";
    if (severity === "tampered") this.tampered++;
    else if (severity === "incomplete") this.incomplete++;
    if (this.findings.length >= this.maxFindings) {
      this.omitted++;
      return;
    }
    this.findings.push({ severity, code, line, sensor, seq, to_seq: toSeq, message: sanitizeForDisplay(message, 300) });
  }

  private flush(line: number, sensor: string, out: Out[]): void {
    for (const [code, seq, toSeq, message] of out) this.report(code, line, sensor, seq, toSeq, message);
  }

  private isRegistered(sensor: string, key: string): boolean {
    return this.trusted?.get(sensor)?.has(key) ?? false;
  }

  private allows(sensor: string, key: string, seq: number): boolean {
    return (this.trusted?.get(sensor)?.get(key) ?? []).some((v) => validityContains(v, seq));
  }

  private static retiredMessage(seq: number, key: string): string {
    return `the checkpoint at seq ${seq} is signed by key ${key}, which the keys file does not allow at that position (retired or not yet valid)`;
  }

  private checkKey(st: SensorState, seq: number, key: string, validAt: number = seq): [string, string] | null {
    // A registered key signs only within its validity period, whatever the
    // export shows (it may hide the rotation that retired the key).
    if (this.isRegistered(st.id, key) && !this.allows(st.id, key, validAt)) {
      return ["retired_key", Verifier.retiredMessage(seq, key)];
    }
    const entry = st.keyEntry(seq);
    if (entry.key !== null) {
      if (entry.key === key) return null;
      return ["key_mismatch", `the checkpoint at seq ${seq} is signed by key ${key}, but the key in force is ${entry.key}`];
    }
    const carried = st.carriedKey === key;
    if (!carried && st.retired.has(key)) {
      return ["key_mismatch", `the checkpoint at seq ${seq} is signed by key ${key}, which a key rotation retired`];
    }
    if (this.trusted !== null && !carried && !this.isRegistered(st.id, key)) {
      return ["untrusted_key", `key ${key} is not registered for sensor ${st.id}`];
    }
    entry.key = key;
    st.keysSeen.add(key);
    return null;
  }

  private state(sensor: string): SensorState {
    let st = this.sensors.get(sensor);
    if (!st) {
      if (this.sensors.size >= MAX_SENSORS) throw new VerifyInputError(`more than ${MAX_SENSORS} sensors in one export`);
      st = new SensorState(sensor);
      this.sensors.set(sensor, st);
    }
    return st;
  }

  /** Record a line that was over the size limit (it was not read). */
  pushOversizedLine(lineNo: number, length: number): void {
    this.lines++;
    this.report("line_too_long", lineNo, null, null, null, `line ${lineNo} is ${length}+ bytes, over the limit; it was not read`);
  }

  /** Process one line (UTF-8 bytes without terminator). */
  async pushLine(lineNo: number, raw: Uint8Array): Promise<void> {
    this.lines++;
    if (isBlank(raw)) return;
    let record: unknown;
    try {
      record = parse(raw);
    } catch (e) {
      this.malformed(lineNo, e instanceof JcsError ? e.message : "invalid JSON");
      return;
    }
    if (typeof record !== "object" || record === null || Array.isArray(record)) {
      this.malformed(lineNo, "the line is not a JSON object");
      return;
    }
    const obj = record as JsonObject;
    if (Object.prototype.hasOwnProperty.call(obj, "type")) {
      const problems = obj.type === "checkpoint" ? validateCheckpoint(obj) : ["unknown line type"];
      if (problems.length) {
        this.malformed(lineNo, problems.join("; "));
        return;
      }
      this.checkpoints++;
      await this.pushCheckpoint(lineNo, obj);
    } else {
      const problems = validateEvent(obj);
      if (problems.length) {
        this.malformed(lineNo, problems.join("; "));
        return;
      }
      this.events++;
      await this.pushEvent(lineNo, obj);
    }
  }

  private malformed(lineNo: number, why: string): void {
    this.report("malformed_line", lineNo, null, null, null, `line ${lineNo} is not a valid event or checkpoint: ${why}`);
  }

  private async pushCheckpoint(line: number, cp: JsonObject): Promise<void> {
    const sensor = cp.sensor as string;
    const seq = cp.seq as number;
    if (!(await verifyCheckpointSignature(cp))) {
      this.report("bad_signature", line, sensor, seq, null, `the checkpoint at seq ${seq} (line ${line}): the signature does not verify`);
      return;
    }
    const head = b64urlDecode(cp.head, 32);
    const key = cp.key as string;
    const st = this.state(sensor);
    const out: Out[] = [];
    if (st.maxCp !== null) {
      const [maxSeq, maxHead] = st.maxCp;
      if (seq < maxSeq) {
        out.push(["checkpoint_rollback", seq, null, `the checkpoint at seq ${seq} (line ${line}) comes after a checkpoint at seq ${maxSeq}`]);
        this.flush(line, sensor, out);
        return;
      }
      if (seq === maxSeq) {
        if (!bytesEqual(head, maxHead)) {
          out.push(["fork", seq, null, `two valid checkpoints sign different heads at seq ${seq} (line ${line}): the chain was forked`]);
        }
        this.flush(line, sensor, out);
        return;
      }
    }
    st.maxCp = [seq, head];
    const lastSeq = st.last?.[0] ?? null;
    if (lastSeq !== null && seq <= lastSeq) {
      const known = st.hashAt(seq);
      if (known === null) {
        out.push([
          "limit_reached",
          seq,
          null,
          `the checkpoint at seq ${seq} (line ${line}) cannot be checked: it comes after later events of another segment, or after too many unsigned events`,
        ]);
      } else if (!bytesEqual(known, head)) {
        out.push([
          "head_mismatch",
          seq,
          null,
          `the checkpoint at seq ${seq} (line ${line}) does not match the event at that seq: the event or an earlier one was modified`,
        ]);
      } else {
        const problem = this.checkKey(st, seq, key);
        if (problem) out.push([problem[0], seq, null, problem[1]]);
        else {
          st.checkpoints++;
          st.markSigned(seq);
        }
      }
    } else if (st.pending.length >= MAX_PENDING_CHECKPOINTS) {
      if (!st.pendingOverflow) {
        st.pendingOverflow = true;
        out.push(["limit_reached", seq, null, `too many checkpoints ahead of their events (line ${line}); some were not checked`]);
      }
    } else {
      st.pending.push({ seq, head, key, line });
    }
    this.flush(line, sensor, out);
  }

  private async pushEvent(line: number, event: JsonObject): Promise<void> {
    const sensor = event.sensor as string;
    const m = event.seq as number;
    const prev = b64urlDecode(event.prev, 32);
    const st = this.state(sensor);
    const out: Out[] = [];

    const anchor = m > 0 ? st.pending.find((p) => p.seq === m - 1) : undefined;
    let newSegment = false;
    let anchored = false;
    if (st.last !== null && m <= st.last[0]) {
      out.push(["out_of_order", m, null, `the event at seq ${m} (line ${line}) comes after seq ${st.last[0]}: lines were reordered, duplicated or inserted`]);
      this.flush(line, sensor, out);
      return;
    }
    if (st.last !== null && m === st.last[0] + 1) {
      if (!bytesEqual(prev, st.last[1])) {
        out.push([
          "chain_broken",
          m,
          null,
          `the event at seq ${m} (line ${line}) does not link to seq ${st.last[0]}: one of them was modified, or an event was replaced`,
        ]);
      }
    } else {
      newSegment = true;
      const holeFrom = st.last === null ? 0 : st.last[0] + 1;
      if (m === 0) {
        if (!bytesEqual(prev, ZERO_HASH)) out.push(["chain_broken", m, null, `the event at seq 0 (line ${line}) must have a zero prev`]);
      } else if (anchor) {
        anchored = true;
        if (!bytesEqual(prev, anchor.head)) {
          out.push([
            "chain_broken",
            m,
            null,
            `the event at seq ${m} (line ${line}) does not link to the checkpoint at seq ${anchor.seq} (line ${anchor.line})`,
          ]);
        }
      }
      if (m > holeFrom && (st.last !== null || !anchored)) st.holes.push({ start: holeFrom, end: m - 1, line, anchored });
    }

    if (newSegment) {
      st.windowClear();
      st.windowStart = m;
      st.windowOverflow = false;
      st.segments.push({ start: m, end: m, signedUpto: null });
      st.carriedKey = st.last === null ? null : st.keyEntry(st.last[0]).key;
      st.keyHistory.push({ start: Math.max(m - (anchored ? 1 : 0), 0), key: null });
      if (anchor) {
        const problem = this.checkKey(st, anchor.seq, anchor.key);
        if (problem) out.push([problem[0], anchor.seq, null, problem[1]]);
        else {
          st.checkpoints++;
          st.segments[st.segments.length - 1]!.signedUpto = anchor.seq;
        }
      }
      st.pending = st.pending.filter((p) => p.seq >= m);
    }

    const h = entryHash(event);
    st.last = [m, h];
    st.firstSeq ??= m;
    st.events++;
    const seg = st.segments[st.segments.length - 1];
    if (seg) seg.end = m;
    if (isBestEffort(event["data"])) {
      st.bestEffort++;
      st.firstBestEffort ??= [m, line];
    }
    st.window.push(h);
    if (st.windowLength() > MAX_UNSIGNED_WINDOW) {
      st.windowPop();
      st.windowStart++;
      if (!st.windowOverflow) {
        st.windowOverflow = true;
        out.push([
          "limit_reached",
          m,
          null,
          `more than ${MAX_UNSIGNED_WINDOW} events without a checkpoint at line ${line}; older ones can no longer be checked`,
        ]);
      }
    }

    const kind = event.kind as string;
    const data = event.data as JsonObject;
    if (kind === "sensor.gap") {
      const gap = parseGap(data, m);
      if (typeof gap === "string") out.push(["malformed_gap_event", m, null, `the sensor.gap event at seq ${m} (line ${line}) is invalid: ${gap}`]);
      else st.declared.push({ start: gap[0], end: gap[1], reason: sanitizeForDisplay(gap[2], 200), seq: m, line, signed: false });
    } else if (kind === "sensor.key_rotated") {
      if (!(await verifyKeyRotation(sensor, data))) {
        out.push(["invalid_key_rotation", m, null, `the key rotation at seq ${m} (line ${line}) is invalid: bad keys or signature`]);
      } else {
        const problem = this.checkKey(st, m, data.old_key as string, Math.max(m - 1, 0));
        if (problem) {
          const code = problem[0] === "key_mismatch" ? "invalid_key_rotation" : problem[0];
          out.push([code, m, null, `the key rotation at seq ${m} (line ${line}): ${problem[1]}`]);
        } else {
          st.keyHistory.push({ start: m, key: data.new_key as string });
          st.retired.add(data.old_key as string);
          st.keysSeen.add(data.new_key as string);
        }
      }
    }

    const waiting = st.pending.filter((p) => p.seq === m);
    st.pending = st.pending.filter((p) => p.seq > m);
    for (const p of waiting) {
      if (!bytesEqual(p.head, h)) {
        out.push([
          "head_mismatch",
          m,
          null,
          `the checkpoint at seq ${m} (line ${p.line}) does not match the event at line ${line}: the event or an earlier one was modified`,
        ]);
        continue;
      }
      const problem = this.checkKey(st, m, p.key);
      if (problem) out.push([problem[0], m, null, problem[1]]);
      else {
        st.checkpoints++;
        st.markSigned(m);
      }
    }
    this.flush(line, sensor, out);
  }

  /** Run the end-of-export checks and build the report. */
  finish(): Report {
    const deferred: [string, number | null, string, number | null, number | null, string][] = [];
    const reports: SensorReport[] = [];
    for (const id of [...this.sensors.keys()].sort()) reports.push(this.finishSensor(id, this.sensors.get(id)!, deferred));
    for (const [code, line, id, seq, toSeq, message] of deferred) this.report(code, line, id, seq, toSeq, message);
    if (this.events === 0) this.report("no_events", null, null, null, null, "the export contains no events");
    // Sorted by line (stable), findings without a line last.
    this.findings = this.findings
      .map((f, i) => [f, i] as const)
      .sort(([a, i], [b, j]) => (a.line ?? Infinity) - (b.line ?? Infinity) || i - j)
      .map(([f]) => f);
    const status = this.tampered ? Status.TAMPERED : this.incomplete ? Status.INCOMPLETE : Status.INTACT;
    const r = new Report(status);
    r.keySource = this.trusted === null ? "embedded" : this.legacyKeys ? "pinned_legacy" : "pinned";
    r.lines = this.lines;
    r.events = this.events;
    r.checkpoints = this.checkpoints;
    r.tamperedFindings = this.tampered;
    r.incompleteFindings = this.incomplete;
    r.sensors = reports;
    r.findings = this.findings;
    r.findingsOmitted = this.omitted;
    return r;
  }

  private finishSensor(
    id: string,
    st: SensorState,
    deferred: [string, number | null, string, number | null, number | null, string][],
  ): SensorReport {
    for (const d of st.declared) d.signed = st.segments.some((s) => s.start <= d.seq && s.signedUpto !== null && s.signedUpto >= d.seq);
    const signedDeclared = st.declared
      .filter((d) => d.signed)
      .map((d): [number, number] => [d.start, d.end])
      .sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    for (const d of st.declared) {
      deferred.push([
        "declared_gap",
        d.line,
        id,
        d.start,
        d.end,
        `the sensor declared that ${seqs(d.start, d.end)} lost (reason: ${d.reason})` + (d.signed ? "" : "; this declaration is not signed"),
      ]);
    }
    const gaps: SensorReport["gaps"] = [];
    for (const hole of st.holes) {
      let kind: "anchored" | "declared" | "undeclared";
      if (covered(signedDeclared, hole.start, hole.end)) {
        kind = "declared";
      } else if (hole.anchored) {
        kind = "anchored";
        deferred.push([
          "unexplained_deletion",
          hole.line,
          id,
          hole.start,
          hole.end,
          `${seqs(hole.start, hole.end)} removed between two signed segments (the next one starts at a valid checkpoint) and no signed sensor.gap explains it: unexplained deletion`,
        ]);
      } else {
        kind = "undeclared";
        deferred.push([
          "undeclared_gap",
          hole.line,
          id,
          hole.start,
          hole.end,
          `${seqs(hole.start, hole.end)} missing before line ${hole.line} and nothing signed explains it: deleted`,
        ]);
      }
      gaps.push({ from: hole.start, to: hole.end, kind, line: hole.line });
    }
    const unsigned: SensorReport["unsigned"] = [];
    for (const seg of st.segments) {
      const start = seg.signedUpto === null ? seg.start : Math.max(seg.signedUpto + 1, seg.start);
      if (start <= seg.end) {
        unsigned.push({ from: start, to: seg.end });
        deferred.push(["unsigned_events", null, id, start, seg.end, `${seqs(start, seg.end)} not covered by any valid checkpoint`]);
      }
    }
    const last = st.last?.[0] ?? null;
    for (const p of st.pending) {
      if (this.isRegistered(id, p.key) && !this.allows(id, p.key, p.seq)) {
        deferred.push(["retired_key", p.line, id, p.seq, null, Verifier.retiredMessage(p.seq, p.key)]);
        continue;
      }
      if (this.trusted !== null && !(this.isRegistered(id, p.key) || st.keyHistory.some((e) => e.key === p.key))) {
        deferred.push(["untrusted_key", p.line, id, p.seq, null, `key ${p.key} is not registered for sensor ${id}`]);
        continue;
      }
      st.keysSeen.add(p.key);
      const start = last === null ? 0 : last + 1;
      deferred.push([
        "missing_signed_events",
        p.line,
        id,
        start,
        p.seq,
        `the checkpoint at line ${p.line} signs events up to seq ${p.seq} but the export stops before seq ${start}`,
      ]);
    }
    if (st.firstBestEffort !== null) {
      const [beSeq, beLine] = st.firstBestEffort;
      deferred.push([
        "best_effort_capture",
        beLine,
        id,
        beSeq,
        null,
        `${st.bestEffort} event(s) of this sensor, the first at seq ${beSeq}, come from a best-effort capture that can miss events without recording a sensor.gap: the evidence is authentic but may be partial`,
      ]);
    }
    const signed = st.segments.map((s) => s.signedUpto).filter((s): s is number => s !== null);
    return {
      sensor: id,
      first_seq: st.firstSeq,
      last_seq: last,
      events: st.events,
      checkpoints: st.checkpoints,
      last_signed_seq: signed.length ? Math.max(...signed) : null,
      keys: [...st.keysSeen].sort(compareKeys),
      segments: st.segments.map((s) => ({ from: s.start, to: s.end })),
      gaps,
      declared_gaps: st.declared.map((d) => ({ from: d.start, to: d.end, reason: d.reason, seq: d.seq, line: d.line, signed: d.signed })),
      unsigned,
      best_effort_events: st.bestEffort,
    };
  }
}

/** A line given to {@link verifyLines}: text or UTF-8 bytes; a trailing `\n` / `\r` is removed. */
export type ExportLine = string | Uint8Array;

/** An item of a line reader: the line's bytes, or the length of a line over the limit. */
export type LineItem = Uint8Array | number;

/** Verify line items as produced by a bounded line reader. */
export async function verifyItems(items: Iterable<LineItem> | AsyncIterable<LineItem>, options: VerifyOptions = {}): Promise<Report> {
  const verifier = new Verifier(options);
  let lineNo = 0;
  try {
    for await (const item of items) {
      lineNo++;
      if (typeof item === "number") verifier.pushOversizedLine(lineNo, item);
      else await verifier.pushLine(lineNo, item);
    }
  } catch (e) {
    if (e instanceof VerifyInputError) return Report.inputError(e.message);
    const code = (e as { code?: unknown }).code;
    return Report.inputError(`cannot read input: ${typeof code === "string" ? code : "I/O error"}`);
  }
  return verifier.finish();
}

/** Verify an export given as lines (sync or async iterable). */
export function verifyLines(lines: Iterable<ExportLine> | AsyncIterable<ExportLine>, options: VerifyOptions = {}): Promise<Report> {
  const max = options.maxLineBytes ?? MAX_LINE_BYTES;
  async function* items(): AsyncGenerator<LineItem> {
    for await (const raw of lines) {
      let data = typeof raw === "string" ? textEncoder.encode(raw) : raw;
      if (data.length && data[data.length - 1] === 0x0a) data = data.subarray(0, data.length - 1);
      if (data.length && data[data.length - 1] === 0x0d) data = data.subarray(0, data.length - 1);
      yield data.length > max ? data.length : data;
    }
  }
  return verifyItems(items(), options);
}

/** Split a complete export (bytes or text) into line items, like the reference line reader. */
export function* splitLines(input: Uint8Array | string, maxLineBytes = MAX_LINE_BYTES): Generator<LineItem> {
  const data = typeof input === "string" ? textEncoder.encode(input) : input;
  let start = 0;
  while (start < data.length) {
    let end = data.indexOf(0x0a, start);
    const next = end < 0 ? data.length : end + 1;
    if (end < 0) end = data.length;
    let line = data.subarray(start, end);
    if (line.length && line[line.length - 1] === 0x0d && line.length <= maxLineBytes + 1) line = line.subarray(0, line.length - 1);
    yield line.length > maxLineBytes ? line.length : line;
    start = next;
  }
}

/** Verify a complete export held in memory (for example a file dropped in a browser). */
export function verifyExport(input: Uint8Array | string, options: VerifyOptions = {}): Promise<Report> {
  return verifyItems(splitLines(input, options.maxLineBytes), options);
}

function checkKeyText(key: unknown): string {
  if (typeof key !== "string") throw new RangeError("key must be a string");
  let raw: Uint8Array;
  try {
    raw = b64urlDecode(key, 32);
  } catch (e) {
    throw new RangeError("a key is not base64url of 32 bytes", { cause: e });
  }
  if (isSmallOrderEncoding(raw)) throw new RangeError("a key is a weak (small-order) Ed25519 key");
  return key;
}

function seqMember(entry: JsonObject, name: string, nullable: boolean): number | null {
  if (!(name in entry)) throw new RangeError(`${name} is required`);
  const v = entry[name];
  if (v === null && nullable) return null;
  if (typeof v !== "number" || !Number.isSafeInteger(v) || v < 0) throw new RangeError(`${name} must be an integer from 0 to 2^53-1`);
  return v;
}

/**
 * Parse a keys file (SPEC §7). Version 2, `{"v": 2, "sensors": {"<uuid>": [{"key", "from_seq", "until_seq"}]}}`,
 * gives {@link KeyValidity} entries; version 1, `{"sensors": {"<uuid>": ["<key>", ...]}}`, gives plain keys valid at
 * every position (reported as `pinned_legacy`). Throws `RangeError`.
 */
export function loadTrustedKeys(data: Uint8Array | string): Record<string, (string | KeyValidity)[]> {
  const bytes = typeof data === "string" ? textEncoder.encode(data) : data;
  if (bytes.length > MAX_LINE_BYTES) throw new RangeError(`keys file is larger than ${MAX_LINE_BYTES} bytes`);
  let root: unknown;
  try {
    root = parse(bytes);
  } catch (e) {
    throw new RangeError(`invalid JSON: ${(e as Error).message}`, { cause: e });
  }
  if (typeof root !== "object" || root === null || Array.isArray(root)) throw new RangeError("expected a JSON object");
  const members = Object.keys(root).sort().join();
  let version: 1 | 2;
  if (members === "sensors") version = 1;
  else if (members === "sensors,v" && (root as JsonObject).v === 2) version = 2;
  else throw new RangeError('expected {"v": 2, "sensors": {"<sensor uuid>": [...]}}');
  const sensors = (root as JsonObject).sensors;
  if (typeof sensors !== "object" || sensors === null || Array.isArray(sensors)) throw new RangeError("sensors must be an object");
  const out: Record<string, (string | KeyValidity)[]> = {};
  for (const [sensor, keys] of Object.entries(sensors)) {
    if (!isUuidV7(sensor)) throw new RangeError("invalid sensor id");
    if (!Array.isArray(keys)) throw new RangeError("keys must be an array");
    const list: (string | KeyValidity)[] = [];
    for (const key of keys) {
      if (version === 1) {
        list.push(checkKeyText(key));
        continue;
      }
      if (typeof key !== "object" || key === null || Array.isArray(key) || Object.keys(key).sort().join() !== "from_seq,key,until_seq") {
        throw new RangeError("a key must be an object with key, from_seq and until_seq");
      }
      const entry = key;
      const fromSeq = seqMember(entry, "from_seq", false) ?? 0;
      const untilSeq = seqMember(entry, "until_seq", true);
      if (untilSeq !== null && untilSeq < fromSeq) throw new RangeError("until_seq must not be lower than from_seq");
      list.push({ key: checkKeyText(entry.key), from_seq: fromSeq, until_seq: untilSeq });
    }
    out[sensor] = [...(out[sensor] ?? []), ...list];
  }
  return out;
}

const rng = (a: number, b: number): string => (a === b ? String(a) : `${a} to ${b}`);
const GAP_LABELS = {
  anchored: "REMOVED between signed segments (unexplained deletion)",
  declared: "lost, declared by the sensor",
  undeclared: "DELETED (not declared)",
} as const;

/** Human-readable report, close to the reference verifier's output. */
export function describe(report: Report): string {
  if (report.status === Status.ERROR) return `ERROR: ${report.error ?? ""}`;
  const out: string[] = [
    {
      [Status.INTACT]: "INTACT: every event is present, linked and signed",
      [Status.INCOMPLETE]: "INCOMPLETE: nothing was forged, but some evidence is missing or unsigned",
      [Status.TAMPERED]: "TAMPERED: the export was modified",
    }[report.status],
  ];
  const first = report.firstTampered();
  if (first) out.push(`First problem: ${first.message}`);
  out.push(`\nRead ${report.lines} lines: ${report.events} events, ${report.checkpoints} checkpoints, ${report.sensors.length} sensor(s).`);
  for (const s of report.sensors) {
    out.push(`\nSensor ${s.sensor}`);
    if (s.first_seq !== null && s.last_seq !== null) {
      out.push(`  events:      ${s.events} (seq ${rng(s.first_seq, s.last_seq)})`);
      if (s.first_seq > 0 && !s.gaps.some((g) => g.from === 0)) {
        out.push(`  starts at:   seq ${s.first_seq}, anchored by a checkpoint (earlier events are not in this export)`);
      }
    } else {
      out.push("  events:      none");
    }
    out.push(`  signed up to: ${s.last_signed_seq === null ? "nothing" : `seq ${s.last_signed_seq}`}`);
    out.push(`  checkpoints: ${s.checkpoints}`);
    for (const k of s.keys) out.push(`  key:         ${k}`);
    for (const g of s.gaps) out.push(`  gap:         seq ${rng(g.from, g.to)} ${GAP_LABELS[g.kind]}`);
    for (const d of s.declared_gaps) {
      out.push(`  sensor.gap:  seq ${rng(d.from, d.to)} lost (${d.reason})${d.signed ? "" : ", declaration not signed"}`);
    }
    for (const u of s.unsigned) out.push(`  unsigned:    seq ${rng(u.from, u.to)}`);
    if (s.best_effort_events) out.push(`  capture:     PARTIAL: ${s.best_effort_events} event(s) from a best-effort capture that can miss events`);
  }
  if (report.findings.length) {
    out.push("\nFindings:");
    for (const f of report.findings) out.push(`  [${f.severity}] ${f.line === null ? "" : `line ${f.line}: `}${f.code}: ${f.message}`);
    if (report.findingsOmitted) out.push(`  … and ${report.findingsOmitted} more`);
  }
  if (report.sensors.some((s) => s.best_effort_events > 0)) {
    out.push(
      "\nNote: some events come from a best-effort capture (for example the macOS sensor without Endpoint Security). They are authentic, but the sensor may have missed other activity without recording a gap: do not read this export as a complete record of that activity.",
    );
  }
  if (report.keySource === "pinned_legacy") {
    out.push(
      "\nNote: the keys file (version 1) has no validity periods: a key retired by a rotation that is not in this export would still be accepted. Use a version 2 keys file.",
    );
  }
  if (report.keySource === "embedded") {
    out.push(
      "\nNote: signatures were checked against the keys embedded in the export. Pass --keys with the sensors' registered keys to prove who signed them.",
    );
  }
  return out.join("\n");
}
