// SPDX-License-Identifier: Apache-2.0
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import fc from "fast-check";
import { describe, expect, it } from "vitest";

import { readLines, verifyFile } from "../src/node.js";
import {
  b64urlDecode,
  b64urlEncode,
  ChainWriter,
  describe as describeReport,
  entryHash,
  entryHashB64,
  isEmpty,
  type JsonObject,
  loadTrustedKeys,
  publicKeyB64,
  REPORT_FORMAT,
  type Report,
  sanitizeForDisplay,
  signCheckpoint,
  signKeyRotation,
  splitLines,
  Status,
  statusName,
  Verifier,
  verifyExport,
  verifyLines,
} from "../src/index.js";
import { buildExport, clone, ed25519RandomSecretKey, lines } from "./helpers.js";

const run = (records: JsonObject[], options = {}): Promise<Report> => verifyLines(lines(records), options);
const isCp = (r: JsonObject): boolean => "type" in r;
const seq = (r: JsonObject): number => r.seq as number;

describe("verification", () => {
  it("accepts an intact export", async () => {
    const exp = buildExport(10, { checkpointsAt: [4, 9] });
    const report = await run(exp.records);
    expect(report.status).toBe(Status.INTACT);
    expect(report.codes).toEqual([]);
    const s = report.sensors[0]!;
    expect([s.first_seq, s.last_seq, s.events, s.checkpoints, s.last_signed_seq]).toEqual([0, 9, 10, 2, 9]);
    expect(s.segments).toEqual([{ from: 0, to: 9 }]);
    expect(s.keys).toEqual([exp.publicKey]);
    const json = report.toJSON();
    expect(json.format).toBe(REPORT_FORMAT);
    expect(json.status).toBe("intact");
    expect(json.key_source).toBe("embedded");
    expect([json.lines, json.events, json.checkpoints]).toEqual([12, 10, 2]);
    expect(describeReport(report)).toContain("INTACT");
    expect(statusName(Status.TAMPERED)).toBe("tampered");
  });

  it("pins keys", async () => {
    const exp = buildExport(10, { checkpointsAt: [4, 9] });
    const pinned = await run(exp.records, { trustedKeys: { [exp.sensor]: [{ key: exp.publicKey, from_seq: 0, until_seq: null }] } });
    expect(pinned.status).toBe(Status.INTACT);
    expect(pinned.keySource).toBe("pinned");
    // Plain keys carry no validity period (keys file version 1).
    const legacy = await run(exp.records, { trustedKeys: { [exp.sensor]: [exp.publicKey] } });
    expect(legacy.status).toBe(Status.INTACT);
    expect(legacy.keySource).toBe("pinned_legacy");
    expect(describeReport(legacy)).toContain("version 2");
    // Outside its period, a registered key is refused.
    const retired = await run(exp.records, { trustedKeys: { [exp.sensor]: [{ key: exp.publicKey, from_seq: 0, until_seq: 3 }] } });
    expect(retired.status).toBe(Status.TAMPERED);
    expect(retired.codes).toContain("retired_key");
    const other = await run(exp.records, { trustedKeys: { [exp.sensor]: [publicKeyB64(ed25519RandomSecretKey())] } });
    expect(other.codes).toEqual(["unsigned_events", "untrusted_key"]);
  });

  it("classifies incomplete exports", async () => {
    const tail = await run(buildExport(10, { checkpointsAt: [5] }).records);
    expect(tail.codes).toEqual(["unsigned_events"]);
    expect(tail.sensors[0]!.unsigned).toEqual([{ from: 6, to: 9 }]);
    const exp = buildExport(10, { checkpointsAt: [2, 6, 9] });
    const gap = await run(exp.records.filter((r) => isCp(r) || ![4, 5, 6].includes(seq(r))));
    // A signed range removed between two anchored segments: unexplained deletion.
    expect(gap.status).toBe(Status.TAMPERED);
    expect(gap.codes).toEqual(["unexplained_deletion", "unsigned_events"]);
    expect(gap.sensors[0]!.gaps).toEqual([{ from: 4, to: 6, kind: "anchored", line: 7 }]);
    const trunc = await run(exp.records.filter((r) => isCp(r) || seq(r) <= 7));
    expect(trunc.codes).toEqual(["missing_signed_events", "unsigned_events"]);
    const declared = buildExport(6, { checkpointsAt: [5], kinds: { 3: ["sensor.gap", { from_seq: 3, to_seq: 3, reason: "buffer_overflow" }] } });
    const d = await run(declared.records);
    expect(d.codes).toEqual(["declared_gap"]);
    expect(d.sensors[0]!.declared_gaps).toEqual([{ from: 3, to: 3, reason: "buffer_overflow", seq: 3, line: 4, signed: true }]);
    const hole = buildExport(8, { checkpointsAt: [2, 7], kinds: { 6: ["sensor.gap", { from_seq: 4, to_seq: 5, reason: "crash" }] } });
    const h = await run(hole.records.filter((r) => isCp(r) || ![4, 5].includes(seq(r))));
    expect(h.codes).toEqual(["declared_gap", "unsigned_events"]);
    expect(h.sensors[0]!.gaps[0]!.kind).toBe("declared");
    const unsignedDecl = buildExport(8, { checkpointsAt: [2], kinds: { 6: ["sensor.gap", { from_seq: 4, to_seq: 5, reason: "crash" }] } });
    const u = await run(unsignedDecl.records.filter((r) => isCp(r) || ![4, 5].includes(seq(r))));
    expect(u.codes).toContain("undeclared_gap");
    expect(describeReport(u)).toContain("declaration not signed");
    for (const data of [
      { from_seq: 5, to_seq: 6, reason: "x" },
      { from_seq: "1", to_seq: 1, reason: "x" },
      { from_seq: 1, to_seq: 1, reason: 3 },
      { from_seq: 1, to_seq: 0, reason: "x" },
      { from_seq: 0, to_seq: 0, reason: "x".repeat(1025) },
    ]) {
      const bad = buildExport(2, { checkpointsAt: [1], kinds: { 1: ["sensor.gap", data] } });
      expect((await run(bad.records)).codes).toEqual(["malformed_gap_event"]);
    }
  });

  it("detects tampering", async () => {
    const exp = buildExport(10, { checkpointsAt: [4, 9] });
    const modified = clone(exp.records);
    (modified[2]!.data as JsonObject).pid = 1;
    const m = await run(modified);
    expect(m.codes).toEqual(["chain_broken"]);
    expect([m.firstTampered()!.line, m.firstTampered()!.seq]).toEqual([4, 3]);

    const events = clone(exp.records.filter((r) => !isCp(r)));
    (events[2]!.data as JsonObject).pid = 666;
    for (let i = 3; i < events.length; i++) events[i]!.prev = entryHashB64(events[i - 1]!);
    const recomputed = await run([...events.slice(0, 5), exp.records[5]!, ...events.slice(5), exp.records[11]!]);
    expect(recomputed.codes).toContain("head_mismatch");

    const deleted = await run(exp.records.filter((r) => isCp(r) || seq(r) !== 6));
    expect(deleted.codes).toContain("undeclared_gap");
    expect(describeReport(deleted)).toContain("DELETED");

    const swapped = clone(exp.records);
    [swapped[2], swapped[3]] = [swapped[3]!, swapped[2]!];
    expect((await run(swapped)).codes).toContain("out_of_order");
    expect((await run([...exp.records, exp.records[3]!])).codes).toEqual(["out_of_order"]);
    const fake = clone(exp.records[0]!);
    fake.seq = 10;
    expect((await run([...exp.records, fake])).codes).toEqual(["chain_broken", "unsigned_events"]);

    const badSig = clone(exp.records);
    badSig[5]!.sig = b64urlEncode(new Uint8Array(64));
    expect((await run(badSig)).codes).toEqual(["bad_signature"]);

    const forged = signCheckpoint(exp.secretKey, { sensor: exp.sensor, seq: 9, head: new Uint8Array(32).fill(7) });
    expect((await run([...exp.records, forged])).codes).toEqual(["fork"]);
    expect((await run([...exp.records, exp.records[11]!])).status).toBe(Status.INTACT);
    const early = signCheckpoint(exp.secretKey, { sensor: exp.sensor, seq: 1, head: entryHash(exp.records[1]!) });
    expect((await run([...exp.records, early])).codes).toEqual(["checkpoint_rollback"]);

    const genesis = clone(exp.records);
    genesis[0]!.prev = "B" + "A".repeat(42);
    expect((await run(genesis)).codes).toContain("chain_broken");

    const malformed = clone(exp.records);
    malformed[1]!.extra = 1;
    expect((await run(malformed)).codes).toContain("malformed_line");
    for (const bad of ["{oops", "[1]", '{"seq":1.0}', '{"type":"other"}', '{"sensor":"x"}']) {
      expect((await verifyLines([bad])).codes).toEqual(["malformed_line", "no_events"]);
    }
    expect((await verifyLines([new Uint8Array([0x7b, 0xff, 0x7d])])).codes).toEqual(["malformed_line", "no_events"]);
  });

  it("handles segments", async () => {
    const exp = buildExport(10, { checkpointsAt: [4, 9] });
    const segment = exp.records.filter((r) => seq(r) >= 5 || (isCp(r) && seq(r) === 4));
    const report = await run(segment);
    expect(report.status).toBe(Status.INTACT);
    expect(describeReport(report)).toContain("anchored by a checkpoint");
    const broken = clone(segment);
    broken[1]!.prev = "B" + "A".repeat(42);
    expect((await run(broken)).codes).toEqual(["chain_broken"]);
    const unanchored = buildExport(10, { checkpointsAt: [9] });
    expect((await run(unanchored.records.filter((r) => seq(r) >= 5))).codes).toEqual(["undeclared_gap"]);
  });

  it("enforces the key in force", async () => {
    const old = ed25519RandomSecretKey();
    const next = ed25519RandomSecretKey();
    const w = new ChainWriter();
    const records: JsonObject[] = [];
    for (let i = 0; i < 6; i++) {
      records.push(
        i === 2
          ? w.append("sensor.key_rotated", signKeyRotation(old, { sensor: w.sensor, newKey: publicKeyB64(next) }), { agentId: "s" })
          : w.append("process.exit", { pid: i, code: 0 }, { agentId: "a" }),
      );
      if (i === 1) records.push(signCheckpoint(old, { sensor: w.sensor, seq: 1, head: w.head }));
      if (i === 5) records.push(signCheckpoint(next, { sensor: w.sensor, seq: 5, head: w.head }));
    }
    const pinned = await run(records, { trustedKeys: { [w.sensor]: [publicKeyB64(old)] } });
    expect(pinned.status).toBe(Status.INTACT);
    const sorted = [publicKeyB64(old), publicKeyB64(next)].sort((a, b) => Buffer.compare(Buffer.from(b64urlDecode(a)), Buffer.from(b64urlDecode(b))));
    expect(pinned.sensors[0]!.keys).toEqual(sorted);
    expect((await run(records)).status).toBe(Status.INTACT);
    const late = signCheckpoint(old, { sensor: w.sensor, seq: 5, head: w.head });
    expect((await run([...records.slice(0, -1), late])).codes).toEqual(["key_mismatch", "unsigned_events"]);
    const other = await run(records, { trustedKeys: { [w.sensor]: [publicKeyB64(ed25519RandomSecretKey())] } });
    expect(other.codes).toContain("untrusted_key");

    const forged = buildExport(4, {
      checkpointsAt: [3],
      kinds: { 1: ["sensor.key_rotated", { old_key: publicKeyB64(old), new_key: publicKeyB64(next), sig_by_old: b64urlEncode(new Uint8Array(64)) }] },
    });
    expect((await run(forged.records)).codes).toContain("invalid_key_rotation");

    const a = ed25519RandomSecretKey();
    const b = ed25519RandomSecretKey();
    const w2 = new ChainWriter();
    const r2: JsonObject[] = [w2.append("process.exit", { pid: 0, code: 0 }, { agentId: "a" })];
    r2.push(signCheckpoint(a, { sensor: w2.sensor, seq: 0, head: w2.head }));
    r2.push(w2.append("sensor.key_rotated", signKeyRotation(b, { sensor: w2.sensor, newKey: publicKeyB64(next) }), { agentId: "s" }));
    expect((await run(r2)).codes).toContain("invalid_key_rotation");
  });

  it("handles empty, oversized and limited input", async () => {
    const empty = await verifyLines([]);
    expect(empty.codes).toEqual(["no_events"]);
    expect(isEmpty(empty)).toBe(true);
    expect(isEmpty(await verifyLines(["", " \t", "\r\n"]))).toBe(true);
    const big = await verifyLines(["x".repeat(2000)], { maxLineBytes: 1024 });
    expect(big.codes).toEqual(["line_too_long", "no_events"]);
    expect(isEmpty(big)).toBe(false);
    expect((await verifyLines(["é".repeat(600)], { maxLineBytes: 1024 })).codes).toContain("line_too_long");
    const one = lines(buildExport(1).records);
    const limited = await verifyLines([...one, ...one, ...one], { maxFindings: 1 });
    expect(limited.findings).toHaveLength(1);
    expect(limited.findingsOmitted).toBe(2);
    expect(describeReport(limited)).toContain("… and 2 more");
    const cpOnly = buildExport(3, { checkpointsAt: [2] });
    expect((await run([cpOnly.records[3]!])).codes).toEqual(["missing_signed_events", "no_events"]);
    const pinnedCp = await run([cpOnly.records[3]!], { trustedKeys: { [cpOnly.sensor]: [publicKeyB64(ed25519RandomSecretKey())] } });
    expect(pinnedCp.codes).toContain("untrusted_key");
  });

  it("splits lines like the reference reader", async () => {
    const items = [...splitLines(new TextEncoder().encode("ab\ncd\r\n\nxyzxyz\nlast"), 4)];
    expect(items).toEqual([new TextEncoder().encode("ab"), new TextEncoder().encode("cd"), new Uint8Array(0), 6, new TextEncoder().encode("last")]);
    expect([...splitLines("abcd\r\n", 4)]).toEqual([new TextEncoder().encode("abcd")]);
    expect([...splitLines("abcde\n", 4)]).toEqual([5]);
    expect([...splitLines("", 4)]).toEqual([]);
    const exp = buildExport(4, { checkpointsAt: [3] });
    expect((await verifyExport(lines(exp.records).join("\r\n") + "\r\n")).status).toBe(Status.INTACT);

    const dir = mkdtempSync(join(tmpdir(), "undenia-"));
    const path = join(dir, "lines.txt");
    for (const chunk of ["ab\ncd\r\n\nxyzxyz\nlast", "a\n", "abcd\r\n", ""]) {
      writeFileSync(path, chunk);
      const got: unknown[] = [];
      for await (const item of readLines(path, 4)) got.push(item);
      expect(got).toEqual([...splitLines(chunk, 4)]);
    }
  });

  it("reads files", async () => {
    const dir = mkdtempSync(join(tmpdir(), "undenia-"));
    const exp = buildExport(10, { checkpointsAt: [9] });
    const path = join(dir, "export.jsonl");
    writeFileSync(path, "x".repeat(5000) + "\n" + lines(exp.records).join("\n") + "\r\n");
    const report = await verifyFile(path, { maxLineBytes: 4096 });
    expect(report.codes).toEqual(["line_too_long"]);
    expect(report.sensors[0]!.events).toBe(10);
    const missing = await verifyFile(join(dir, "missing.jsonl"));
    expect(missing.status).toBe(Status.ERROR);
    expect(missing.toJSON()).toEqual({ format: REPORT_FORMAT, status: "error", error: missing.error });
    expect(describeReport(missing)).toContain("ERROR");
    expect((await verifyFile(dir)).status).toBe(Status.ERROR);
  });

  it("uses the streaming API and sanitizes messages", async () => {
    const exp = buildExport(3, { checkpointsAt: [2] });
    const v = new Verifier();
    let n = 0;
    for (const l of lines(exp.records)) await v.pushLine(++n, new TextEncoder().encode(l));
    expect(v.finish().status).toBe(Status.INTACT);
    expect(sanitizeForDisplay("a\u001b[31mb", 100)).toBe("a\\u{1b}[31mb");
    expect(sanitizeForDisplay("abcdef", 3)).toBe("abc…");
    expect(sanitizeForDisplay("x‮y\u0085", 100)).toBe("x\\u{202e}y\\u{85}");
  });

  it("loads keys files", () => {
    const exp = buildExport(1);
    expect(loadTrustedKeys(JSON.stringify({ sensors: { [exp.sensor]: [exp.publicKey] } }))).toEqual({ [exp.sensor]: [exp.publicKey] });
    const weak = new Uint8Array(32);
    weak[0] = 1;
    for (const bad of [
      "[]",
      "{",
      '{"sensors": []}',
      '{"sensors": {}, "x": 1}',
      JSON.stringify({ sensors: { nope: [] } }),
      JSON.stringify({ sensors: { [exp.sensor]: "k" } }),
      JSON.stringify({ sensors: { [exp.sensor]: [1] } }),
      JSON.stringify({ sensors: { [exp.sensor]: ["abc"] } }),
      JSON.stringify({ sensors: { [exp.sensor]: [b64urlEncode(weak)] } }),
      " ".repeat(1024 * 1024 + 1),
    ]) {
      expect(() => loadTrustedKeys(bad)).toThrow(RangeError);
    }
  });

  it("loads version 2 keys files", () => {
    const exp = buildExport(1);
    const k = exp.publicKey;
    const s = exp.sensor;
    expect(loadTrustedKeys(JSON.stringify({ v: 2, sensors: { [s]: [{ key: k, from_seq: 3, until_seq: 7 }] } }))).toEqual({
      [s]: [{ key: k, from_seq: 3, until_seq: 7 }],
    });
    for (const bad of [
      { v: 3, sensors: {} },
      { v: true, sensors: {} },
      { v: 2, sensors: { [s]: [k] } },
      { v: 2, sensors: { [s]: [{ key: k }] } },
      { v: 2, sensors: { [s]: [{ key: k, from_seq: 5, until_seq: 4 }] } },
      { v: 2, sensors: { [s]: [{ key: k, from_seq: -1, until_seq: null }] } },
      { v: 2, sensors: { [s]: [{ key: k, from_seq: null, until_seq: null }] } },
      { v: 2, sensors: { [s]: [{ key: k, from_seq: 0, until_seq: null, x: 1 }] } },
      { sensors: { [s]: [{ key: k, from_seq: 0, until_seq: null }] } },
    ]) {
      expect(() => loadTrustedKeys(JSON.stringify(bad))).toThrow(RangeError);
    }
  });

  it("refuses a retired key inside and outside the export (audit PoC)", async () => {
    const old = ed25519RandomSecretKey();
    const next = ed25519RandomSecretKey();
    const w = new ChainWriter();
    const s = w.sensor;
    const real: JsonObject[] = [];
    for (let i = 0; i < 5; i++) {
      real.push(
        i === 3
          ? w.append("sensor.key_rotated", signKeyRotation(old, { sensor: s, newKey: publicKeyB64(next) }), { agentId: "a" })
          : w.append("process.exec", { pid: i }, { agentId: "a" }),
      );
      if (i === 2) real.push(signCheckpoint(old, { sensor: s, seq: 2, head: w.head }));
    }
    real.push(signCheckpoint(next, { sensor: s, seq: 4, head: w.head }));
    const fake = new Uint8Array(32).fill(0x11);
    const fw = new ChainWriter({ sensor: s, startSeq: 7, prev: fake });
    const forged: JsonObject[] = [signCheckpoint(old, { sensor: s, seq: 6, head: fake })];
    for (let i = 0; i < 3; i++) forged.push(fw.append("process.exec", { pid: 666 }, { agentId: "a" }));
    forged.push(signCheckpoint(old, { sensor: s, seq: 9, head: fw.head }));
    // The rotation is in the export: refused even without periods.
    for (const keys of [undefined, { [s]: [publicKeyB64(old)] }]) {
      const r = await run([...real, ...forged], keys ? { trustedKeys: keys } : {});
      expect(r.status).toBe(Status.TAMPERED);
      expect(r.codes).toContain("key_mismatch");
    }
    // Only the forged part: version 1 cannot tell (reported), version 2 refuses it.
    const legacy = await run(forged, { trustedKeys: { [s]: [publicKeyB64(old)] } });
    expect(legacy.status).toBe(Status.INTACT);
    expect(legacy.keySource).toBe("pinned_legacy");
    const periods = {
      [s]: [
        { key: publicKeyB64(old), from_seq: 0, until_seq: 2 },
        { key: publicKeyB64(next), from_seq: 3, until_seq: null },
      ],
    };
    const refused = await run(forged, { trustedKeys: periods });
    expect(refused.status).toBe(Status.TAMPERED);
    expect(refused.codes).toContain("retired_key");
    expect((await run(real, { trustedKeys: periods })).status).toBe(Status.INTACT);
  });
});

describe("limits", () => {
  it("bounds checkpoints waiting for their events", async () => {
    const key = ed25519RandomSecretKey();
    const sensor = new ChainWriter().sensor;
    const cps = Array.from({ length: 1026 }, (_, i) => signCheckpoint(key, { sensor, seq: i, head: new Uint8Array(32) }));
    const report = await run(cps);
    expect(report.codes).toContain("limit_reached");
    expect(describeReport(report)).toContain("events:      none");
  });

  it("handles long signed runs and anchors signed by unknown keys", async () => {
    const exp = buildExport(4500, { checkpointsAt: [4499] });
    expect((await run(exp.records)).status).toBe(Status.INTACT);
    const seg = buildExport(10, { checkpointsAt: [4, 9] });
    const records = seg.records.filter((r) => seq(r) >= 5 || (isCp(r) && seq(r) === 4));
    const other = { [seg.sensor]: [publicKeyB64(ed25519RandomSecretKey())] };
    expect((await run(records, { trustedKeys: other })).codes).toContain("untrusted_key");
  });
});

describe("properties", () => {
  it("any modification is tampering", async () => {
    await fc.assert(
      fc.asyncProperty(fc.integer({ min: 2, max: 10 }), fc.nat(), fc.integer({ min: 0, max: 2 ** 31 }), async (n, idx, pid) => {
        const records = clone(buildExport(n, { checkpointsAt: [n - 1] }).records);
        const target = records[idx % n]!;
        fc.pre((target.data as JsonObject).pid !== pid);
        (target.data as JsonObject).pid = pid;
        expect((await run(records)).status).toBe(Status.TAMPERED);
      }),
      { numRuns: 40 },
    );
  });

  it("deletion is tampering, tail truncation is incomplete", async () => {
    await fc.assert(
      fc.asyncProperty(fc.integer({ min: 3, max: 10 }), fc.nat(), async (n, k) => {
        const exp = buildExport(n, { checkpointsAt: [n - 1] });
        const victim = k % (n - 1);
        expect((await run(exp.records.filter((r) => isCp(r) || seq(r) !== victim))).status).toBe(Status.TAMPERED);
        const keep = k % (n - 1);
        const t = await run(exp.records.filter((r) => isCp(r) || seq(r) <= keep));
        expect(t.status).toBe(Status.INCOMPLETE);
        expect(t.codes).toContain("missing_signed_events");
      }),
      { numRuns: 30 },
    );
  });
});
