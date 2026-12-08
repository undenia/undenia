// SPDX-License-Identifier: Apache-2.0
/**
 * Events, entry hashes and hash chains (SPEC.md §3 and §4).
 * @module
 */
import { b64urlDecode, b64urlEncode, concatBytes, EncodingError, isUuidV7, sha256, utf8, uuid7 } from "./encoding.js";
import { canonicalize, JcsError, type JsonObject, type JsonValue, MAX_SAFE_INTEGER } from "./jcs.js";

export const FORMAT_VERSION = 1;
export const ENTRY_PREFIX = utf8("undenia/v1/entry\u0000");
export const ZERO_HASH = new Uint8Array(32);
export const EVENT_MEMBERS = ["v", "id", "sensor", "seq", "time", "kind", "agent", "data", "prev"] as const;
/** Producers SHOULD truncate `data` strings longer than this many UTF-8 bytes. */
export const MAX_STRING_BYTES = 64 * 1024;
/** Largest JCS form of an event accepted (reference implementation limit). */
export const MAX_EVENT_BYTES = 1024 * 1024;
export const MAX_KIND_BYTES = 64;
export const MAX_AGENT_ID_BYTES = 256;
export const MAX_AGENT_NAME_BYTES = 1024;

/** An event as defined by SPEC.md §3. */
export interface UndeniaEvent extends JsonObject {
  v: number;
  id: string;
  sensor: string;
  seq: number;
  time: string;
  kind: string;
  agent: { id: string; name: string };
  data: JsonObject;
  prev: string;
}

/** Raised when an event does not follow SPEC.md §3. */
export class EventError extends Error {
  override name = "EventError";
}

const TIME_RE = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})\.(\d{9})Z$/;
const KIND_RE = /^[a-z0-9_-]+(\.[a-z0-9_-]+)*$/;

function byteLength(s: string): number {
  return new TextEncoder().encode(s).length;
}

function isObject(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

/** True when `value` is RFC 3339 UTC with exactly 9 fractional digits and `Z` (no leap second). */
export function validateTime(value: unknown): boolean {
  if (typeof value !== "string") return false;
  const m = TIME_RE.exec(value);
  if (!m) return false;
  const [year, month, day, hour, minute, second] = m.slice(1, 7).map(Number) as [number, number, number, number, number, number];
  const leap = year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0);
  const days = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  if (month < 1 || month > 12 || day < 1 || day > days[month - 1]!) return false;
  return hour <= 23 && minute <= 59 && second <= 59;
}

/** Format a timestamp as `YYYY-MM-DDTHH:MM:SS.nnnnnnnnnZ`. `nanos` overrides the sub-second part. */
export function formatTime(when: Date = new Date(), nanos?: number): string {
  const frac = nanos ?? when.getUTCMilliseconds() * 1_000_000;
  if (!Number.isInteger(frac) || frac < 0 || frac > 999_999_999) throw new RangeError("nanos out of range");
  const iso = when.toISOString(); // YYYY-MM-DDTHH:MM:SS.mmmZ
  if (iso.length !== 24) throw new RangeError("year outside 0000-9999");
  return `${iso.slice(0, 19)}.${String(frac).padStart(9, "0")}Z`;
}

/** List of SPEC.md §3 violations of `event` (empty when valid). */
export function validateEvent(event: unknown): string[] {
  if (!isObject(event)) return ["event is not an object"];
  const problems: string[] = [];
  const keys = Object.keys(event);
  const missing = EVENT_MEMBERS.filter((k) => !keys.includes(k));
  const extra = keys.filter((k) => !(EVENT_MEMBERS as readonly string[]).includes(k)).sort();
  if (missing.length) problems.push(`missing members: ${[...missing].sort().join(", ")}`);
  if (extra.length) problems.push(`unexpected members: ${extra.join(", ")}`);
  if ("v" in event && event.v !== FORMAT_VERSION) problems.push("v must be the integer 1");
  for (const name of ["id", "sensor"] as const) {
    if (name in event && !isUuidV7(event[name])) problems.push(`${name} must be a lowercase UUID v7`);
  }
  if ("seq" in event && !(Number.isSafeInteger(event.seq) && (event.seq as number) >= 0)) {
    problems.push("seq must be an integer in 0 … 2^53-1");
  }
  if ("time" in event && !validateTime(event.time)) {
    problems.push("time must be RFC 3339 UTC with 9 fractional digits and Z");
  }
  const kind = event.kind;
  if ("kind" in event && !(typeof kind === "string" && kind.length <= MAX_KIND_BYTES && KIND_RE.test(kind))) {
    problems.push("kind must be 1-64 bytes of dot-separated a-z, 0-9, _ and - segments");
  }
  if ("agent" in event) {
    const agent = event.agent;
    if (!isObject(agent)) {
      problems.push("agent must be an object");
    } else {
      const ak = Object.keys(agent).sort();
      if (ak.length !== 2 || ak[0] !== "id" || ak[1] !== "name") {
        problems.push("agent must have exactly the members id and name");
      }
      const id = agent.id;
      if (!(typeof id === "string" && id.length > 0 && byteLength(id) <= MAX_AGENT_ID_BYTES)) {
        problems.push("agent.id must be a string of 1 to 256 bytes");
      }
      if ("name" in agent && !(typeof agent.name === "string" && byteLength(agent.name) <= MAX_AGENT_NAME_BYTES)) {
        problems.push("agent.name must be a string of at most 1024 bytes");
      }
    }
  }
  if ("data" in event && !isObject(event.data)) problems.push("data must be an object");
  if ("prev" in event) {
    try {
      b64urlDecode(event.prev, 32);
    } catch (e) {
      if (!(e instanceof EncodingError)) throw e;
      problems.push("prev must be base64url of 32 bytes");
    }
  }
  if (problems.length === 0) {
    try {
      if (canonicalize(event).length > MAX_EVENT_BYTES) {
        problems.push("event is larger than 1 MiB once canonicalized");
      }
    } catch (e) {
      if (!(e instanceof JcsError)) throw e;
      problems.push(`not canonicalizable: ${e.message}`);
    }
  }
  return problems;
}

/** `SHA-256("undenia/v1/entry" || 0x00 || JCS(event))` (SPEC.md §4). */
export function entryHash(event: JsonObject): Uint8Array {
  return sha256(concatBytes(ENTRY_PREFIX, canonicalize(event)));
}

/** base64url form of {@link entryHash}. */
export function entryHashB64(event: JsonObject): string {
  return b64urlEncode(entryHash(event));
}

function truncateUtf8(s: string, maxBytes: number): string {
  const bytes = new TextEncoder().encode(s);
  if (bytes.length <= maxBytes) return s;
  let end = maxBytes;
  while (end > 0 && (bytes[end]! & 0xc0) === 0x80) end--; // do not split a character
  return new TextDecoder().decode(bytes.subarray(0, end));
}

/** Truncate strings longer than {@link MAX_STRING_BYTES}; returns whether anything was cut. */
export function boundStrings(value: JsonValue): [JsonValue, boolean] {
  if (typeof value === "string") {
    const cut = truncateUtf8(value, MAX_STRING_BYTES);
    return [cut, cut !== value];
  }
  if (Array.isArray(value)) {
    let truncated = false;
    const items = value.map((v) => {
      const [nv, t] = boundStrings(v);
      truncated ||= t;
      return nv;
    });
    return [items, truncated];
  }
  if (value !== null && typeof value === "object") {
    let truncated = false;
    const out: JsonObject = {};
    for (const [k, v] of Object.entries(value)) {
      const [nv, t] = boundStrings(v);
      truncated ||= t;
      Object.defineProperty(out, k, { value: nv, enumerable: true, writable: true, configurable: true });
    }
    return [out, truncated];
  }
  return [value, false];
}

/** Options of {@link ChainWriter.append}. */
export interface AppendOptions {
  agentId: string;
  agentName?: string;
  time?: string;
  eventId?: string;
}

/**
 * Builds a valid hash chain for one sensor. Meant for tests, tools and
 * self-hosted producers: agents *declare* events with the client instead,
 * and the sensor chains them.
 */
export class ChainWriter {
  readonly sensor: string;
  private seq: number;
  private prev: Uint8Array;

  constructor(options: { sensor?: string; startSeq?: number; prev?: Uint8Array } = {}) {
    this.sensor = options.sensor ?? uuid7();
    if (!isUuidV7(this.sensor)) throw new EventError("sensor must be a lowercase UUID v7");
    const start = options.startSeq ?? 0;
    if (!Number.isSafeInteger(start) || start < 0) throw new EventError("startSeq out of range");
    const prev = options.prev;
    if (start === 0 && prev !== undefined && (prev.length !== 32 || prev.some((b) => b !== 0))) {
      throw new EventError("a chain starting at seq 0 must have a zero prev");
    }
    if (start > 0 && (prev === undefined || prev.length !== 32)) {
      throw new EventError("resuming a chain needs the 32-byte previous entry hash");
    }
    this.seq = start;
    this.prev = prev ? Uint8Array.from(prev) : new Uint8Array(32);
  }

  /** Sequence number of the next event. */
  get nextSeq(): number {
    return this.seq;
  }

  /** Entry hash of the last appended event (zero hash before the first one). */
  get head(): Uint8Array {
    return Uint8Array.from(this.prev);
  }

  /** Append one event and return it. */
  append(kind: string, data: JsonObject, options: AppendOptions): UndeniaEvent {
    if (this.seq > MAX_SAFE_INTEGER) throw new EventError("sequence space exhausted");
    const [bounded, truncated] = boundStrings(data) as [JsonObject, boolean];
    if (truncated) bounded.truncated = true;
    const event: UndeniaEvent = {
      v: FORMAT_VERSION,
      id: options.eventId ?? uuid7(),
      sensor: this.sensor,
      seq: this.seq,
      time: options.time ?? formatTime(),
      kind,
      agent: { id: options.agentId, name: options.agentName ?? "" },
      data: bounded,
      prev: b64urlEncode(this.prev),
    };
    const problems = validateEvent(event);
    if (problems.length) throw new EventError(problems.join("; "));
    this.prev = entryHash(event);
    this.seq++;
    return event;
  }
}
