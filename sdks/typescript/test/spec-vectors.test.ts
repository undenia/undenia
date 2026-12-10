// SPDX-License-Identifier: Apache-2.0
/**
 * Normative vectors of spec/vectors (SPEC.md: every implementation MUST pass
 * them). Set UNDENIA_SPEC_VECTORS to test another checkout; skipped while the
 * directory has no vectors.
 */
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { afterAll, describe, expect, it } from "vitest";

import { setEd25519Backend } from "../src/ed25519.js";
import { verifyFile } from "../src/node.js";
import {
  canonicalizeString,
  checkpointMessage,
  concatBytes,
  entryHash,
  entryHashB64,
  describe as describeReport,
  isBestEffort,
  JcsError,
  type JsonObject,
  loadTrustedKeys,
  numberToString,
  parse,
  sha256,
  Status,
  utf8,
  Verifier,
  verifyCheckpointSignature,
} from "../src/index.js";

const VECTORS = process.env.UNDENIA_SPEC_VECTORS ?? join(dirname(fileURLToPath(import.meta.url)), "..", "..", "..", "spec", "vectors");
const present = existsSync(join(VECTORS, "expected.json"));
const load = (name: string): any => JSON.parse(readFileSync(join(VECTORS, name), "utf8"));
const hex = (b: Uint8Array): string => Buffer.from(b).toString("hex");

interface Vector {
  file: string;
  first_tampered_line: number | null;
  with_keys: { codes: string[]; exit_code: number; status: string };
  without_keys: { codes: string[]; exit_code: number; status: string };
}

describe.skipIf(!present)("spec/vectors", () => {
  afterAll(() => setEd25519Backend(undefined));
  const vectors: Vector[] = present ? (load("expected.json").vectors as Vector[]) : [];

  for (const backend of ["webcrypto", "noble"] as const) {
    it.each(vectors.map((v) => [v.file, v] as const))(`%s (${backend})`, async (_file, vector) => {
      setEd25519Backend(backend);
      const keys = loadTrustedKeys(readFileSync(join(VECTORS, "keys.json")));
      const path = join(VECTORS, vector.file);
      const without = await verifyFile(path);
      const pinned = await verifyFile(path, { trustedKeys: keys });
      for (const [report, exp] of [
        [without, vector.without_keys],
        [pinned, vector.with_keys],
      ] as const) {
        expect(report.toJSON().status).toBe(exp.status);
        expect(report.exitCode).toBe(exp.exit_code);
        expect(report.codes).toEqual(exp.codes);
      }
      expect(without.firstTampered()?.line ?? null).toBe(vector.first_tampered_line);
    });
  }

  it("best-effort capture is informative", async () => {
    const r = await verifyFile(join(VECTORS, "valid-best-effort-capture.jsonl"));
    expect(r.status).toBe(Status.INTACT);
    expect(r.exitCode).toBe(0);
    expect(r.sensors[0]!.best_effort_events).toBe(4);
    const f = r.findings[0]!;
    expect([f.severity, f.code, f.seq, f.line]).toEqual(["info", "best_effort_capture", 0, 1]);
    expect(describeReport(r)).toContain("capture:     PARTIAL: 4 event(s)");
    const plain = await verifyFile(join(VECTORS, "valid-chain.jsonl"));
    expect(plain.sensors[0]!.best_effort_events).toBe(0);
    expect(isBestEffort({ completeness: "exhaustive" })).toBe(false);
    expect(isBestEffort({ completeness: "sampled" })).toBe(true);
    expect(isBestEffort({ completeness: null })).toBe(true);
    expect(isBestEffort({ pid: 1 })).toBe(false);
    expect(isBestEffort(null)).toBe(false);
    expect(isBestEffort([])).toBe(false);
  });

  it("hashes.json", async () => {
    for (const item of load("hashes.json").lines as Record<string, string>[]) {
      if (item.type === "event") {
        const event = parse(item.jcs!) as JsonObject;
        expect(canonicalizeString(event)).toBe(item.jcs);
        expect(entryHashB64(event)).toBe(item.entry_hash);
        expect(hex(entryHash(event))).toBe(item.entry_hash_hex);
      } else {
        const signed = parse(item.signed_jcs!) as JsonObject;
        const cp = { ...signed, sig: item.sig! };
        expect(new TextDecoder().decode(checkpointMessage(cp))).toBe(`undenia/v1/checkpoint\0${item.signed_jcs}`);
        expect(await verifyCheckpointSignature(cp)).toBe(true);
        expect(hex(sha256(concatBytes(utf8("undenia/v1/anchor-leaf\0"), utf8(canonicalizeString(cp)))))).toBe(item.anchor_leaf_hex);
      }
    }
  });

  it("invalid-lines.json", async () => {
    for (const item of load("invalid-lines.json").lines as { name: string; line: string }[]) {
      const v = new Verifier();
      await v.pushLine(1, new TextEncoder().encode(item.line));
      const r = v.finish();
      expect(r.status, item.name).toBe(Status.TAMPERED);
      expect(r.codes, item.name).toContain("malformed_line");
    }
  });

  it("jcs-cases.json", () => {
    for (const c of load("jcs-cases.json").cases as { name: string; input: string; canonical: string }[]) {
      expect(canonicalizeString(parse(c.input)), c.name).toBe(c.canonical);
    }
  });

  it("RFC 8785 suite and numbers", () => {
    const suite = join(VECTORS, "jcs", "rfc8785");
    for (const file of readdirSync(join(suite, "input")).sort()) {
      const value = JSON.parse(readFileSync(join(suite, "input", file), "utf8")) as unknown;
      const expected = readFileSync(join(suite, "output", file), "utf8");
      expect(canonicalizeString(value, { allowFloats: true }), file).toBe(expected);
    }
    for (const c of load("jcs/numbers.json").cases as { ieee754_hex: string; canonical: string }[]) {
      const value = Buffer.from(c.ieee754_hex, "hex").readDoubleBE(0);
      expect(numberToString(value), c.ieee754_hex).toBe(c.canonical);
      if (!Number.isSafeInteger(value)) expect(() => canonicalizeString(value)).toThrow(JcsError);
    }
  });
});
