// SPDX-License-Identifier: Apache-2.0
import { createHash } from "node:crypto";

import * as ed from "@noble/ed25519";
import { afterEach, describe, expect, it } from "vitest";

import { ed25519Backend, setEd25519Backend, signEd25519, verifyEd25519 } from "../src/ed25519.js";
import {
  b64urlDecode,
  b64urlEncode,
  ChainWriter,
  CheckpointError,
  checkpointMessage,
  entryHash,
  entryHashB64,
  EventError,
  formatTime,
  isSmallOrderEncoding,
  type JsonObject,
  keyRotationMessage,
  MAX_STRING_BYTES,
  publicKeyB64,
  signCheckpoint,
  signKeyRotation,
  uuid7,
  validateCheckpoint,
  validateEvent,
  validateTime,
  verifyCheckpointSignature,
  verifyKeyRotation,
} from "../src/index.js";
import { buildExport, ed25519RandomSecretKey } from "./helpers.js";

const SPEC_EVENT: JsonObject = {
  v: 1,
  id: "01938a8e-6b5c-7c3a-9f1e-2d4b6a8c0e1f",
  sensor: "01938a8e-0000-7000-8000-000000000001",
  seq: 0,
  time: "2026-12-08T16:21:00.000000000Z",
  kind: "process.exec",
  agent: { id: "claude-code", name: "" },
  data: { pid: 4242, ppid: 1, path: "/usr/bin/git", argv: ["git", "status"], uid: 1000, cwd: "/home/dev" },
  prev: "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
};

afterEach(() => setEd25519Backend(undefined));

describe("time", () => {
  it("validates and formats", () => {
    expect(validateTime("2026-12-08T16:21:00.000000000Z")).toBe(true);
    expect(validateTime("2024-02-29T23:59:59.123456789Z")).toBe(true);
    expect(validateTime("0000-01-01T00:00:00.000000000Z")).toBe(true);
    for (const bad of [
      "2016-12-31T23:59:60.123456789Z",
      "2023-02-29T00:00:00.000000000Z",
      "1900-02-29T00:00:00.000000000Z",
      "2026-13-01T00:00:00.000000000Z",
      "2026-04-31T00:00:00.000000000Z",
      "2026-12-08T16:21:00Z",
      "2026-12-08T24:00:00.000000000Z",
      "2026-12-08t16:21:00.000000000z",
      1,
    ]) {
      expect(validateTime(bad)).toBe(false);
    }
    const when = new Date(Date.UTC(2026, 11, 8, 16, 21, 0, 123));
    expect(formatTime(when)).toBe("2026-12-08T16:21:00.123000000Z");
    expect(formatTime(when, 7)).toBe("2026-12-08T16:21:00.000000007Z");
    expect(validateTime(formatTime())).toBe(true);
    expect(() => formatTime(when, 1e9)).toThrow(RangeError);
    expect(() => formatTime(new Date(Date.UTC(10000, 0, 1)))).toThrow(RangeError);
  });
});

describe("events", () => {
  it("hashes the prefixed JCS form", () => {
    expect(validateEvent(SPEC_EVENT)).toEqual([]);
    const jcs =
      '{"agent":{"id":"claude-code","name":""},"data":{"argv":["git","status"],"cwd":"/home/dev","path":"/usr/bin/git","pid":4242,"ppid":1,"uid":1000},"id":"01938a8e-6b5c-7c3a-9f1e-2d4b6a8c0e1f","kind":"process.exec","prev":"AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA","sensor":"01938a8e-0000-7000-8000-000000000001","seq":0,"time":"2026-12-08T16:21:00.000000000Z","v":1}';
    const expected = createHash("sha256").update(Buffer.concat([Buffer.from("undenia/v1/entry\0"), Buffer.from(jcs)])).digest();
    expect(Buffer.from(entryHash(SPEC_EVENT))).toEqual(expected);
    expect(entryHashB64(SPEC_EVENT)).toBe(expected.toString("base64url"));
  });

  it.each<[(e: Record<string, unknown>) => void, string]>([
    [(e) => delete e.prev, "missing"],
    [(e) => (e.extra = 1), "unexpected"],
    [(e) => (e.v = 2), "v must"],
    [(e) => (e.v = true), "v must"],
    [(e) => (e.id = "nope"), "id must"],
    [(e) => (e.seq = -1), "seq must"],
    [(e) => (e.seq = 2 ** 53), "seq must"],
    [(e) => (e.seq = 1.5), "seq must"],
    [(e) => (e.time = "now"), "time must"],
    [(e) => (e.kind = ""), "kind must"],
    [(e) => (e.kind = "Process.exec"), "kind must"],
    [(e) => (e.kind = "a..b"), "kind must"],
    [(e) => (e.kind = "a".repeat(65)), "kind must"],
    [(e) => (e.agent = []), "agent must"],
    [(e) => (e.agent = { id: "a" }), "exactly"],
    [(e) => (e.agent = { id: "", name: "" }), "agent.id"],
    [(e) => (e.agent = { id: "é".repeat(129), name: "" }), "agent.id"],
    [(e) => (e.agent = { id: "a", name: 1 }), "agent.name"],
    [(e) => (e.agent = { id: "a", name: "n".repeat(1025) }), "agent.name"],
    [(e) => (e.data = []), "data must"],
    [(e) => (e.prev = "AAAA"), "prev must"],
    [(e) => (e.data = { x: 1.5 }), "canonicalizable"],
    [(e) => (e.data = { s: Array(20).fill("x".repeat(60000)) }), "1 MiB"],
  ])("rejects mutation %#", (mutate, message) => {
    const event = structuredClone(SPEC_EVENT) as Record<string, unknown>;
    mutate(event);
    expect(validateEvent(event).join("|")).toContain(message);
  });

  it("accepts limits and rejects non-objects", () => {
    expect(validateEvent({ ...SPEC_EVENT, kind: "a".repeat(64), agent: { id: "i".repeat(256), name: "n".repeat(1024) } })).toEqual([]);
    expect(validateEvent([])).toEqual(["event is not an object"]);
  });
});

describe("ChainWriter", () => {
  it("links events", () => {
    const w = new ChainWriter();
    const a = w.append("sensor.started", { version: "0.1.0", host: "h", os: "linux" }, { agentId: "sensor" });
    const b = w.append("process.exit", { pid: 1, code: 0 }, { agentId: "a" });
    expect(a.prev).toBe("A".repeat(43));
    expect(b.prev).toBe(entryHashB64(a));
    expect(w.head).toEqual(entryHash(b));
    expect(w.nextSeq).toBe(2);
  });

  it("resumes and validates", () => {
    const w = new ChainWriter({ startSeq: 10, prev: new Uint8Array(32).fill(1) });
    expect(w.append("x.y", {}, { agentId: "a" }).seq).toBe(10);
    expect(() => new ChainWriter({ sensor: "nope" })).toThrow(EventError);
    expect(() => new ChainWriter({ startSeq: -1 })).toThrow(EventError);
    expect(() => new ChainWriter({ startSeq: 0, prev: new Uint8Array(32).fill(1) })).toThrow(EventError);
    expect(() => new ChainWriter({ startSeq: 3 })).toThrow(EventError);
    expect(() => w.append("Bad Kind", {}, { agentId: "a" })).toThrow(EventError);
    expect(() => w.append("x", { f: 0.5 }, { agentId: "a" })).toThrow(EventError);
    expect(w.nextSeq).toBe(11);
    const exhausted = new ChainWriter({ startSeq: Number.MAX_SAFE_INTEGER, prev: new Uint8Array(32) });
    exhausted.append("x", {}, { agentId: "a" });
    expect(() => exhausted.append("x", {}, { agentId: "a" })).toThrow(EventError);
  });

  it("truncates long strings", () => {
    const w = new ChainWriter();
    const e = w.append("file.write", { path: "é".repeat(MAX_STRING_BYTES), nested: ["x".repeat(MAX_STRING_BYTES + 1)] }, { agentId: "a" });
    expect(e.data.truncated).toBe(true);
    expect(new TextEncoder().encode(e.data.path as string).length).toBeLessThanOrEqual(MAX_STRING_BYTES);
    expect((e.data.nested as string[])[0]!.length).toBe(MAX_STRING_BYTES);
  });
});

describe("checkpoints and Ed25519", () => {
  it.each(["webcrypto", "noble"] as const)("signs and verifies (%s)", async (backend) => {
    setEd25519Backend(backend);
    expect(await ed25519Backend()).toBe(backend);
    const exp = buildExport(3, { checkpointsAt: [2] });
    const cp = exp.records[3]!;
    expect(validateCheckpoint(cp)).toEqual([]);
    expect(await verifyCheckpointSignature(cp)).toBe(true);
    expect(new TextDecoder().decode(checkpointMessage(cp))).toMatch(/^undenia\/v1\/checkpoint\0\{/);
    for (const [k, v] of Object.entries({ seq: 1, head: "A".repeat(43), sensor: uuid7(), key: publicKeyB64(ed25519RandomSecretKey()) })) {
      expect(await verifyCheckpointSignature({ ...cp, [k]: v })).toBe(false);
    }
    expect(await verifyCheckpointSignature({ ...cp, sig: "A".repeat(86) })).toBe(false);
    expect(await verifyCheckpointSignature({ ...cp, sig: "bad" })).toBe(false);
    // An invalid point encoding is not a valid key.
    const badPoint = new Uint8Array(32).fill(0xff);
    badPoint[31] = 0x7f;
    expect(await verifyEd25519(badPoint, b64urlDecode(cp.sig), new Uint8Array(1))).toBe(false);
  });

  it("detects small-order encodings", async () => {
    const p = (1n << 255n) - 19n;
    const le = (n: bigint): Uint8Array => {
      const out = new Uint8Array(32);
      for (let i = 0; i < 32; i++) out[i] = Number((n >> BigInt(8 * i)) & 0xffn);
      return out;
    };
    const hex = (h: string): Uint8Array => Uint8Array.from(Buffer.from(h, "hex"));
    const small = [le(0n), le(1n), le(p - 1n), le(p), le(p + 1n), hex("26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05"), hex("c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac037a")];
    for (const point of small) {
      expect(isSmallOrderEncoding(point)).toBe(true);
      const flipped = Uint8Array.from(point);
      flipped[31] = flipped[31]! ^ 0x80;
      expect(isSmallOrderEncoding(flipped)).toBe(true);
    }
    // Cross-check with the curve arithmetic of @noble/ed25519.
    for (const point of small.slice(0, 3).concat(small.slice(5))) {
      expect(ed.Point.fromBytes(point, true).isSmallOrder()).toBe(true);
    }
    const real = ed25519RandomSecretKey();
    expect(isSmallOrderEncoding(b64urlDecode(publicKeyB64(real)))).toBe(false);
    expect(isSmallOrderEncoding(new Uint8Array(31))).toBe(false);
    // Identity key + identity R + S = 0 verifies every message without the check.
    const identity = le(1n);
    const sig = new Uint8Array(64);
    sig.set(identity);
    expect(await verifyEd25519(identity, sig, new Uint8Array([1, 2]))).toBe(false);
    setEd25519Backend("noble");
    expect(await verifyEd25519(identity, sig, new Uint8Array([1, 2]))).toBe(false);
    expect(await verifyEd25519(new Uint8Array(31), sig, new Uint8Array(0))).toBe(false);
  });

  it("noble rejects garbage without throwing", async () => {
    setEd25519Backend("noble");
    const key = ed25519RandomSecretKey();
    const pub = b64urlDecode(publicKeyB64(key));
    const sig = signEd25519(key, new Uint8Array([1]));
    expect(await verifyEd25519(pub, sig, new Uint8Array([1]))).toBe(true);
    const bad = new Uint8Array(32).fill(0xff);
    bad[31] = 0x7f;
    expect(await verifyEd25519(bad, sig, new Uint8Array([1]))).toBe(false);
  });

  it("validates checkpoint structure", () => {
    const key = ed25519RandomSecretKey();
    expect(() => signCheckpoint(key, { sensor: uuid7(), seq: 0, head: new Uint8Array(3) })).toThrow(CheckpointError);
    expect(() => signCheckpoint(key, { sensor: "nope", seq: 0, head: new Uint8Array(32) })).toThrow(CheckpointError);
    const cp = signCheckpoint(key, { sensor: uuid7(), seq: 0, head: new Uint8Array(32) });
    expect(validateCheckpoint("x")).toEqual(["checkpoint is not an object"]);
    expect(validateCheckpoint({ ...cp, type: "event" }).join()).toContain("type");
    expect(validateCheckpoint({ ...cp, extra: 1 }).join()).toContain("unexpected");
    const { head: _head, ...noHead } = cp;
    expect(validateCheckpoint(noHead).join()).toContain("missing");
    expect(validateCheckpoint({ ...cp, v: true }).join()).toContain("v must");
    expect(validateCheckpoint({ ...cp, sig: "AAAA" }).join()).toContain("sig must");
    expect(validateCheckpoint({ ...cp, time: "now" }).join()).toContain("time must");
    expect(validateCheckpoint({ ...cp, seq: "1" }).join()).toContain("seq");
  });

  it("signs key rotations", async () => {
    const old = ed25519RandomSecretKey();
    const next = ed25519RandomSecretKey();
    const sensor = uuid7();
    const data = signKeyRotation(old, { sensor, newKey: publicKeyB64(next) });
    expect(await verifyKeyRotation(sensor, data)).toBe(true);
    expect(new TextDecoder().decode(keyRotationMessage(sensor, "o", "n"))).toBe(
      `undenia/v1/key-rotation\0{"new_key":"n","old_key":"o","sensor":"${sensor}"}`,
    );
    expect(await verifyKeyRotation(uuid7(), data)).toBe(false);
    expect(await verifyKeyRotation(sensor, { ...data, new_key: publicKeyB64(old) })).toBe(false);
    expect(await verifyKeyRotation(sensor, { ...data, sig_by_old: "x" })).toBe(false);
    expect(await verifyKeyRotation(sensor, { ...data, old_key: 1 })).toBe(false);
    const weak = new Uint8Array(32);
    weak[0] = 1;
    expect(await verifyKeyRotation(sensor, { ...data, new_key: b64urlEncode(weak) })).toBe(false);
    expect(() => signKeyRotation(old, { sensor, newKey: publicKeyB64(old) })).toThrow(CheckpointError);
  });
});
