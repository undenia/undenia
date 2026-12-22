// SPDX-License-Identifier: Apache-2.0
// Edge cases pinned down by mutation testing (stryker.config.json): each test
// kills mutants that the other tests let through.
import * as ed from "@noble/ed25519";
import { sha512 } from "@noble/hashes/sha2.js";
import { afterEach, describe, expect, it, vi } from "vitest";

import { boundStrings, ChainWriter, EventError, formatTime, MAX_EVENT_BYTES, MAX_STRING_BYTES, validateEvent, validateTime } from "../src/chain.js";
import {
  CheckpointError,
  keyRotationMessage,
  publicKeyB64,
  signCheckpoint,
  signKeyRotation,
  validateCheckpoint,
  verifyKeyRotation,
} from "../src/checkpoint.js";
import { setEd25519Backend, signEd25519, verifyEd25519 } from "../src/ed25519.js";
import { assertWellFormed, b64urlDecode, b64urlEncode, bytesEqual, EncodingError, isUuidV7, utf8, uuid7 } from "../src/encoding.js";
import { canonicalize, canonicalizeString, JcsError, parse } from "../src/jcs.js";

const L = (1n << 252n) + 27742317777372353535851937790883648493n;
const BACKENDS = ["webcrypto", "noble"] as const;

function leBytes(n: bigint): Uint8Array {
  const out = new Uint8Array(32);
  for (let i = 0; i < 32; i++) out[i] = Number((n >> BigInt(8 * i)) & 0xffn);
  return out;
}

function leNumber(b: Uint8Array): bigint {
  let n = 0n;
  for (let i = b.length - 1; i >= 0; i--) n = (n << 8n) | BigInt(b[i]!);
  return n;
}

function concat(...parts: Uint8Array[]): Uint8Array {
  const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  let o = 0;
  for (const p of parts) {
    out.set(p, o);
    o += p.length;
  }
  return out;
}

/** The identity point, a small-order point (y = 1). */
const IDENTITY = leBytes(1n);

afterEach(() => {
  setEd25519Backend(undefined);
  vi.restoreAllMocks();
});

describe("error names", () => {
  it("names every error class", () => {
    expect(new EncodingError("x").name).toBe("EncodingError");
    expect(new CheckpointError("x").name).toBe("CheckpointError");
    expect(new EventError("x").name).toBe("EventError");
    expect(new JcsError("x").name).toBe("JcsError");
  });
});

describe("Ed25519 strict verification", () => {
  const seed = new Uint8Array(32).fill(9);
  const msg = utf8("message");
  const pub = ed.getPublicKey(seed);
  const sig = signEd25519(seed, msg);

  it.each(BACKENDS)("rejects wrong lengths without throwing (%s)", async (backend) => {
    setEd25519Backend(backend);
    expect(await verifyEd25519(pub, sig, msg)).toBe(true);
    expect(await verifyEd25519(pub.subarray(0, 31), sig, msg)).toBe(false);
    expect(await verifyEd25519(concat(pub, new Uint8Array(1)), sig, msg)).toBe(false);
    expect(await verifyEd25519(pub, sig.subarray(0, 63), msg)).toBe(false);
    expect(await verifyEd25519(pub, concat(sig, new Uint8Array(1)), msg)).toBe(false);
  });

  it.each(BACKENDS)("rejects a small-order R even when the equation holds (%s)", async (backend) => {
    setEd25519Backend(backend);
    // R = identity, S = H(R || A || M) * a: S·B = R + H·A holds.
    const { scalar } = ed.utils.getExtendedPublicKey(seed);
    const h = leNumber(sha512(concat(IDENTITY, pub, msg))) % L;
    const forged = concat(IDENTITY, leBytes((h * scalar) % L));
    expect(await verifyEd25519(pub, forged, msg)).toBe(false);
  });

  it.each(BACKENDS)("rejects a small-order public key even when the equation holds (%s)", async (backend) => {
    setEd25519Backend(backend);
    // A = identity: S·B = R, so (R = r·B, S = r) verifies for any message.
    const r = 1234567n;
    const forged = concat(ed.Point.BASE.multiply(r).toBytes(), leBytes(r));
    expect(await verifyEd25519(IDENTITY, forged, msg)).toBe(false);
  });

  it.each(BACKENDS)("returns false for a key that is not a curve point (%s)", async (backend) => {
    setEd25519Backend(backend);
    let notOnCurve: Uint8Array | undefined;
    for (let y = 2n; !notOnCurve; y++) {
      const candidate = leBytes(y);
      try {
        ed.Point.fromBytes(candidate);
      } catch {
        notOnCurve = candidate;
      }
    }
    expect(await verifyEd25519(notOnCurve, sig, msg)).toBe(false);
  });
});

describe("checkpoint structure", () => {
  it("lists every problem", () => {
    expect(validateCheckpoint([])).toEqual(["checkpoint is not an object"]);
    expect(validateCheckpoint(null)).toEqual(["checkpoint is not an object"]);
    expect(validateCheckpoint({ z: 1, a: 2, v: 2, type: "x", sensor: "nope", seq: -1, time: "t", head: "", key: "AA", sig: 1 })).toEqual([
      "unexpected members: a, z",
      "v must be the integer 1",
      'type must be "checkpoint"',
      "sensor must be a lowercase UUID v7",
      "seq must be an integer in 0 … 2^53-1",
      "time must be RFC 3339 UTC with 9 fractional digits and Z",
      "head must be base64url of 32 bytes",
      "key must be base64url of 32 bytes",
      "sig must be base64url of 64 bytes",
    ]);
    expect(validateCheckpoint({ type: "checkpoint" })).toEqual(["missing members: head, key, sensor, seq, sig, time, v"]);
    expect(validateCheckpoint({ type: "checkpoint", seq: 1.5 })).toContain("seq must be an integer in 0 … 2^53-1");
  });

  it("refuses to sign a malformed checkpoint", () => {
    const sk = new Uint8Array(32).fill(3);
    const head = new Uint8Array(32);
    expect(() => signCheckpoint(sk, { sensor: uuid7(), seq: 1, head: head.subarray(1) })).toThrow(new CheckpointError("head must be 32 bytes"));
    expect(() => signCheckpoint(sk, { sensor: "nope", seq: -1, head })).toThrow(
      new CheckpointError("sensor must be a lowercase UUID v7; seq must be an integer in 0 … 2^53-1"),
    );
  });
});

describe("key rotation", () => {
  const sensor = "0190f5b8-3a3c-7b1e-8000-000000000001";
  const oldSk = new Uint8Array(32).fill(5);
  const oldKey = publicKeyB64(oldSk);

  it("refuses a rotation to the same key, even when signed", async () => {
    expect(() => signKeyRotation(oldSk, { sensor, newKey: oldKey })).toThrow(new CheckpointError("new_key must differ from old_key"));
    const sig = b64urlEncode(signEd25519(oldSk, keyRotationMessage(sensor, oldKey, oldKey)));
    expect(await verifyKeyRotation(sensor, { old_key: oldKey, new_key: oldKey, sig_by_old: sig })).toBe(false);
  });

  it("refuses a rotation to a small-order key, even when signed", async () => {
    const newKey = b64urlEncode(IDENTITY);
    const sig = b64urlEncode(signEd25519(oldSk, keyRotationMessage(sensor, oldKey, newKey)));
    expect(await verifyKeyRotation(sensor, { old_key: oldKey, new_key: newKey, sig_by_old: sig })).toBe(false);
    const good = publicKeyB64(new Uint8Array(32).fill(6));
    expect(await verifyKeyRotation(sensor, signKeyRotation(oldSk, { sensor, newKey: good }))).toBe(true);
  });
});

describe("encodings", () => {
  it("pairs surrogates exactly", () => {
    expect(utf8("\udbff\udfff")).toEqual(Uint8Array.from([0xf4, 0x8f, 0xbf, 0xbf]));
    expect(utf8("\ud800\udc00")).toEqual(Uint8Array.from([0xf0, 0x90, 0x80, 0x80]));
    for (const bad of ["\ud800", "\ud800a", "\ud800\ue000", "\ud800\udbff", "\udc00", "a\udfff"]) {
      expect(() => assertWellFormed(bad)).toThrow(new EncodingError("string contains a lone surrogate"));
    }
  });

  it("rejects non-canonical base64url with a clear message", () => {
    const err = new EncodingError("not canonical unpadded base64url");
    for (const bad of ["A", "\u0080AAA", "AAé", "AB", "AAB", "AA=="]) {
      expect(() => b64urlDecode(bad)).toThrow(err);
    }
    expect(() => b64urlDecode(5)).toThrow(err);
    expect(() => b64urlDecode("AAAA", 2)).toThrow(new EncodingError("expected 2 bytes, got 3"));
    expect(b64urlDecode("AA")).toEqual(new Uint8Array(1));
  });

  it("compares lengths before bytes", () => {
    expect(bytesEqual(Uint8Array.from([1, 2]), Uint8Array.from([1, 2, 3]))).toBe(false);
    expect(bytesEqual(Uint8Array.from([1, 2, 3]), Uint8Array.from([1, 2]))).toBe(false);
    expect(bytesEqual(Uint8Array.from([1, 2]), Uint8Array.from([1, 2]))).toBe(true);
  });

  it("accepts only whole UUID v7 strings", () => {
    const id = "0190f5b8-3a3c-7b1e-8000-000000000001";
    expect(isUuidV7(id)).toBe(true);
    expect(isUuidV7([id])).toBe(false);
    expect(isUuidV7(`x${id}`)).toBe(false);
    expect(isUuidV7(`${id}x`)).toBe(false);
  });
});

describe("uuid7", () => {
  const fields = (id: string): { ms: number; counter: number; tail: string } => {
    const hex = id.replaceAll("-", "");
    return { ms: parseInt(hex.slice(0, 12), 16), counter: parseInt(hex.slice(13, 16), 16), tail: hex.slice(16) };
  };

  it("encodes the time and starts each millisecond with a random counter below 2^11", () => {
    // Later than any real time seen so far: uuid7 never goes backwards.
    let now = Date.now() + 1_000_000_000;
    vi.spyOn(Date, "now").mockImplementation(() => now);
    const counters: number[] = [];
    const tails = new Set<string>();
    for (let i = 0; i < 64; i++) {
      now += 5;
      const f = fields(uuid7());
      expect(f.ms).toBe(now);
      expect(f.counter).toBeLessThan(0x800);
      counters.push(f.counter);
      tails.add(f.tail.slice(1));
    }
    // Random, not constant: some counters use the high byte, tails differ.
    expect(counters.some((c) => c >= 0x100)).toBe(true);
    expect(tails.size).toBeGreaterThan(1);
  });

  it("stays strictly increasing within a millisecond and past counter overflow", () => {
    const now = Date.now() + 2_000_000_000;
    vi.spyOn(Date, "now").mockReturnValue(now);
    const ids = Array.from({ length: 0x1000 + 2 }, () => uuid7());
    for (let i = 1; i < ids.length; i++) expect(ids[i]! > ids[i - 1]!).toBe(true);
    const last = fields(ids.at(-1)!);
    expect(last.ms).toBe(now + 1);
    expect(fields(ids[1]!).ms).toBe(now);
  });
});

describe("strict JSON parser", () => {
  const fails: [string, string][] = [
    ["", "invalid JSON at offset 0: unexpected character"],
    ["x", "invalid JSON at offset 0: unexpected character"],
    ["[", "invalid JSON at offset 1: unexpected character"],
    ["tru", "invalid JSON at offset 0: invalid literal"],
    ["nul", "invalid JSON at offset 0: invalid literal"],
    ["fals", "invalid JSON at offset 0: invalid literal"],
    ["-", "invalid JSON at offset 0: invalid number"],
    ["-x5", "invalid JSON at offset 0: invalid number"],
    ["1.5", "non-integer number 1.5 is not allowed"],
    ["1.55", "non-integer number 1.55 is not allowed"],
    ["1e5", "non-integer number 1e5 is not allowed"],
    ["1e55", "non-integer number 1e55 is not allowed"],
    ["1E+5", "non-integer number 1E+5 is not allowed"],
    ["1e-5", "non-integer number 1e-5 is not allowed"],
    ["1.0000000000000000000000000000000000001", "non-integer number 1.000000000000000000000000000000 is not allowed"],
    ["-0", "-0 is not allowed"],
    ["9007199254740992", "integer outside ±(2^53-1)"],
    ["123456789012345678", "integer outside ±(2^53-1)"],
    ['"abc', "invalid JSON at offset 4: unterminated string"],
    ['"a\u0001"', "invalid JSON at offset 2: control character in string"],
    ['"\\x"', "invalid JSON at offset 3: invalid escape"],
    ['"\\u12"', "invalid JSON at offset 3: invalid \\u escape"],
    ['"\\uzz00"', "invalid JSON at offset 3: invalid \\u escape"],
    ['"\\ud800"', "string contains a lone surrogate"],
    ["[1 2]", "invalid JSON at offset 4: expected , or ]"],
    ["{1:2}", "invalid JSON at offset 1: expected a string key"],
    ['{"a" 1}', "invalid JSON at offset 6: expected :"],
    ['{"a":1 "b":2}', "invalid JSON at offset 8: expected , or }"],
    ['{"a":1,"a":2}', "duplicate object key"],
    ["\ufeff{}", "byte order mark is not allowed"],
    ["{} x", "invalid JSON at offset 3: trailing characters"],
    ["[".repeat(65) + "]".repeat(65), "maximum nesting depth exceeded"],
    ['{"a":'.repeat(65) + "1" + "}".repeat(65), "maximum nesting depth exceeded"],
  ];
  it.each(fails)("rejects %j", (input, message) => {
    expect(() => parse(input)).toThrow(new JcsError(message));
  });

  it("accepts every JSON whitespace, escape and integer bound", () => {
    expect(parse(' \t\n\r{"a" :\t[ 0 , 9 ,-1 ] }\r\n')).toEqual({ a: [0, 9, -1] });
    expect(parse('"\\"\\\\\\/\\b\\f\\n\\r\\t\\u0041\\u12345"')).toBe('"\\/\b\f\n\r\tA\u12345');
    expect(parse("9007199254740991")).toBe(9007199254740991);
    expect(parse("-9007199254740991")).toBe(-9007199254740991);
    expect(parse("[".repeat(64) + "]".repeat(64))).toBeInstanceOf(Array);
    expect(() => parse(Uint8Array.from([0xff]))).toThrow(new JcsError("input is not valid UTF-8"));
  });
});

describe("canonicalization", () => {
  it("refuses values that are not evidence JSON", () => {
    const cases: [unknown, string][] = [
      [1.5, "floating-point numbers are not allowed; encode them as strings"],
      [2 ** 53, "integer outside ±(2^53-1)"],
      [BigInt(2 ** 53), "integer outside ±(2^53-1)"],
      [-BigInt(2 ** 53), "integer outside ±(2^53-1)"],
      [undefined, "value of type undefined is not JSON"],
      [new Date(0), "value of type object is not JSON"],
      [{ a: [1, "\udc00"] }, "string contains a lone surrogate"],
    ];
    for (const [value, message] of cases) expect(() => canonicalizeString(value)).toThrow(new JcsError(message));
    expect(canonicalizeString(BigInt(Number.MAX_SAFE_INTEGER))).toBe("9007199254740991");
    expect(canonicalizeString(-BigInt(Number.MAX_SAFE_INTEGER))).toBe("-9007199254740991");
  });

  it("writes floats only when asked", () => {
    expect(canonicalizeString([1.5, 1e21], { allowFloats: true })).toBe("[1.5,1e+21]");
    expect(() => canonicalizeString(Number.NaN, { allowFloats: true })).toThrow(JcsError);
    expect(() => canonicalizeString(1.5, { allowFloats: false })).toThrow(JcsError);
  });
});

describe("events", () => {
  it("checks calendar dates and clock fields", () => {
    const t = (d: string, clock = "00:00:00"): boolean => validateTime(`${d}T${clock}.000000000Z`);
    for (const ok of ["2024-02-29", "2000-02-29", "2023-12-31", "2023-04-30"]) expect(t(ok), ok).toBe(true);
    for (const bad of ["2023-02-29", "2100-02-29", "2023-00-10", "2023-13-10", "2023-04-00", "2023-04-31"]) expect(t(bad), bad).toBe(false);
    expect(t("2023-01-01", "23:59:59")).toBe(true);
    for (const bad of ["24:00:00", "23:60:00", "23:59:60"]) expect(t("2023-01-01", bad), bad).toBe(false);
    expect(validateTime("x2023-01-01T00:00:00.000000000Z")).toBe(false);
    expect(validateTime("2023-01-01T00:00:00.000000000Zx")).toBe(false);
    expect(validateTime(5)).toBe(false);
  });

  it("formats times within range", () => {
    const d = new Date(Date.UTC(2026, 0, 2, 3, 4, 5, 6));
    expect(formatTime(d, 999_999_999)).toBe("2026-01-02T03:04:05.999999999Z");
    expect(formatTime(d)).toBe("2026-01-02T03:04:05.006000000Z");
    for (const bad of [-1, 1_000_000_000, 1.5]) expect(() => formatTime(d, bad)).toThrow(new RangeError("nanos out of range"));
    expect(() => formatTime(new Date(Date.UTC(10000, 0, 1)))).toThrow(new RangeError("year outside 0000-9999"));
  });

  const valid = (): Record<string, unknown> => ({
    v: 1,
    id: "0190f5b8-3a3c-7b1e-8000-000000000000",
    sensor: "0190f5b8-3a3c-7b1e-8000-000000000001",
    seq: 0,
    time: "2026-01-01T00:00:00.000000000Z",
    kind: "process.exit",
    agent: { id: "a", name: "n" },
    data: {},
    prev: b64urlEncode(new Uint8Array(32)),
  });

  it("lists every problem of an event", () => {
    expect(validateEvent(valid())).toEqual([]);
    expect(validateEvent([])).toEqual(["event is not an object"]);
    expect(validateEvent({ ...valid(), z: 1, a: 1, v: 2, id: "x", sensor: "y", seq: -1, time: "t", kind: "A", agent: [], data: [], prev: "p" })).toEqual([
      "unexpected members: a, z",
      "v must be the integer 1",
      "id must be a lowercase UUID v7",
      "sensor must be a lowercase UUID v7",
      "seq must be an integer in 0 … 2^53-1",
      "time must be RFC 3339 UTC with 9 fractional digits and Z",
      "kind must be 1-64 bytes of dot-separated a-z, 0-9, _ and - segments",
      "agent must be an object",
      "data must be an object",
      "prev must be base64url of 32 bytes",
    ]);
    expect(validateEvent({ kind: "x" })).toEqual(["missing members: agent, data, id, prev, sensor, seq, time, v"]);
    expect(validateEvent({ ...valid(), seq: 1.5 })).toEqual(["seq must be an integer in 0 … 2^53-1"]);
    expect(validateEvent({ ...valid(), kind: 5 })).toHaveLength(1);
    expect(validateEvent({ ...valid(), kind: "a".repeat(64) })).toEqual([]);
    expect(validateEvent({ ...valid(), kind: "a".repeat(65) })).toHaveLength(1);
    expect(validateEvent({ ...valid(), data: null })).toEqual(["data must be an object"]);
    expect(validateEvent({ ...valid(), data: { x: 1.5 } })).toEqual([
      "not canonicalizable: floating-point numbers are not allowed; encode them as strings",
    ]);
  });

  it("checks the agent members", () => {
    const agentProblems = (agent: unknown): string[] => validateEvent({ ...valid(), agent });
    const members = "agent must have exactly the members id and name";
    expect(agentProblems(null)).toEqual(["agent must be an object"]);
    expect(agentProblems({ id: "a", name: "n", x: 1 })).toEqual([members]);
    expect(agentProblems({ id: "a" })).toEqual([members]);
    expect(agentProblems({ id: "a", nam: "n" })).toEqual([members]);
    expect(agentProblems({ i: "a", name: "n" })).toEqual([members, "agent.id must be a string of 1 to 256 bytes"]);
    expect(agentProblems({ name: "n", id: "a" })).toEqual([]);
    expect(agentProblems({ id: "", name: "n" })).toEqual(["agent.id must be a string of 1 to 256 bytes"]);
    expect(agentProblems({ id: "é".repeat(128), name: "n" })).toEqual([]);
    expect(agentProblems({ id: `${"é".repeat(128)}a`, name: "n" })).toEqual(["agent.id must be a string of 1 to 256 bytes"]);
    expect(agentProblems({ id: "a", name: "é".repeat(512) })).toEqual([]);
    expect(agentProblems({ id: "a", name: `${"é".repeat(512)}a` })).toEqual(["agent.name must be a string of at most 1024 bytes"]);
    expect(agentProblems({ id: "a", name: 5 })).toEqual(["agent.name must be a string of at most 1024 bytes"]);
  });

  it("limits the canonical size to exactly 1 MiB", () => {
    const base = canonicalize({ ...valid(), data: { pad: "" } }).length;
    const sized = (n: number): Record<string, unknown> => ({ ...valid(), data: { pad: "x".repeat(n) } });
    expect(validateEvent(sized(MAX_EVENT_BYTES - base))).toEqual([]);
    expect(validateEvent(sized(MAX_EVENT_BYTES - base + 1))).toEqual(["event is larger than 1 MiB once canonicalized"]);
  });
});

describe("string bounds", () => {
  it("truncates on a character boundary and reports it", () => {
    const exact = "x".repeat(MAX_STRING_BYTES);
    expect(boundStrings(exact)).toEqual([exact, false]);
    // "é" is two bytes: cutting at the limit would split it.
    const split = `${"x".repeat(MAX_STRING_BYTES - 1)}é`;
    expect(boundStrings(split)).toEqual(["x".repeat(MAX_STRING_BYTES - 1), true]);
    const long = `${exact}y`;
    expect(boundStrings([long, "s"])).toEqual([[exact, "s"], true]);
    expect(boundStrings(["s", long])).toEqual([["s", exact], true]);
    expect(boundStrings({ a: long, b: "s" })).toEqual([{ a: exact, b: "s" }, true]);
    expect(boundStrings({ a: "s", b: long })).toEqual([{ a: "s", b: exact }, true]);
    expect(boundStrings({ a: ["s"], b: 1, c: null })).toEqual([{ a: ["s"], b: 1, c: null }, false]);
    expect(boundStrings(null)).toEqual([null, false]);
    expect(boundStrings(3)).toEqual([3, false]);
  });

  it("marks truncated events", () => {
    const w = new ChainWriter();
    expect(w.append("x.y", { s: "x".repeat(MAX_STRING_BYTES + 1) }, { agentId: "a" }).data.truncated).toBe(true);
    expect(w.append("x.y", { s: "x" }, { agentId: "a" }).data).toEqual({ s: "x" });
  });
});

describe("ChainWriter", () => {
  const sensor = "0190f5b8-3a3c-7b1e-8000-000000000001";
  it("checks where a chain starts", () => {
    const err = (message: string): EventError => new EventError(message);
    expect(() => new ChainWriter({ sensor: "nope" })).toThrow(err("sensor must be a lowercase UUID v7"));
    for (const startSeq of [-1, 1.5]) expect(() => new ChainWriter({ sensor, startSeq })).toThrow(err("startSeq out of range"));
    const zeroPrev = err("a chain starting at seq 0 must have a zero prev");
    expect(() => new ChainWriter({ sensor, prev: new Uint8Array(31) })).toThrow(zeroPrev);
    expect(() => new ChainWriter({ sensor, prev: Uint8Array.from({ length: 32 }, (_, i) => (i === 31 ? 1 : 0)) })).toThrow(zeroPrev);
    expect(new ChainWriter({ sensor, prev: new Uint8Array(32) }).head).toEqual(new Uint8Array(32));
    const resume = err("resuming a chain needs the 32-byte previous entry hash");
    expect(() => new ChainWriter({ sensor, startSeq: 3 })).toThrow(resume);
    expect(() => new ChainWriter({ sensor, startSeq: 3, prev: new Uint8Array(31) })).toThrow(resume);
    const prev = new Uint8Array(32).fill(7);
    const w = new ChainWriter({ sensor, startSeq: 3, prev });
    expect(w.nextSeq).toBe(3);
    expect(w.head).toEqual(prev);
  });

  it("stops at the end of the sequence space", () => {
    const w = new ChainWriter({ sensor, startSeq: Number.MAX_SAFE_INTEGER, prev: new Uint8Array(32).fill(1) });
    expect(w.append("x.y", {}, { agentId: "a" }).seq).toBe(Number.MAX_SAFE_INTEGER);
    expect(() => w.append("x.y", {}, { agentId: "a" })).toThrow(new EventError("sequence space exhausted"));
  });

  it("reports every problem of an appended event", () => {
    const w = new ChainWriter({ sensor });
    expect(() => w.append("BAD", {}, { agentId: "", time: "t" })).toThrow(
      new EventError(
        "time must be RFC 3339 UTC with 9 fractional digits and Z; kind must be 1-64 bytes of dot-separated a-z, 0-9, _ and - segments; agent.id must be a string of 1 to 256 bytes",
      ),
    );
  });
});

describe("more edges", () => {
  const event = (): Record<string, unknown> => ({
    v: 1,
    id: "0190f5b8-3a3c-7b1e-8000-000000000000",
    sensor: "0190f5b8-3a3c-7b1e-8000-000000000001",
    seq: 0,
    time: "2026-01-01T00:00:00.000000000Z",
    kind: "process.exit",
    agent: { id: "a", name: "n" },
    data: {},
    prev: b64urlEncode(new Uint8Array(32)),
  });

  it("does not coerce non-strings or non-objects", () => {
    expect(validateEvent({ ...event(), agent: "an" })).toEqual(["agent must be an object"]);
    expect(validateEvent({ ...event(), data: "x" })).toEqual(["data must be an object"]);
    expect(validateEvent({ ...event(), kind: ["process.exit"] })).toHaveLength(1);
    expect(validateTime({ toString: () => "2026-01-01T00:00:00.000000000Z" })).toBe(false);
  });

  it("defaults the agent name to the empty string", () => {
    expect(new ChainWriter().append("x.y", {}, { agentId: "a" }).agent).toEqual({ id: "a", name: "" });
  });

  it("uses every counter value of a millisecond", () => {
    const now = Date.now() + 3_000_000_000;
    vi.spyOn(Date, "now").mockReturnValue(now);
    const counters = Array.from({ length: 0x1000 }, () => uuid7())
      .filter((id) => parseInt(id.replaceAll("-", "").slice(0, 12), 16) === now)
      .map((id) => parseInt(id.replaceAll("-", "").slice(13, 16), 16));
    expect(counters.at(-1)).toBe(0xfff);
  });

  it("limits the nesting depth when canonicalizing", () => {
    let arr: unknown = 1;
    let obj: unknown = 1;
    for (let i = 0; i < 65; i++) {
      arr = [arr];
      obj = { a: obj };
    }
    expect(() => canonicalizeString(arr)).toThrow(new JcsError("maximum nesting depth exceeded"));
    expect(() => canonicalizeString(obj)).toThrow(new JcsError("maximum nesting depth exceeded"));
  });

  it("only starts numbers with a minus sign or a digit, and keeps a byte order mark", () => {
    for (const s of ["+1", ".5", " !"]) expect(() => parse(s)).toThrow(/unexpected character$/);
    expect(() => parse(Uint8Array.from([0xef, 0xbb, 0xbf, 0x7b, 0x7d]))).toThrow(new JcsError("byte order mark is not allowed"));
  });
});
