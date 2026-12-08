// SPDX-License-Identifier: Apache-2.0
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { afterEach, describe, expect, it, vi } from "vitest";

import { main } from "../src/cli.js";
import { buildExport, lines } from "./helpers.js";

describe("undenia-verify-js", () => {
  const out: string[] = [];
  afterEach(() => {
    vi.restoreAllMocks();
    out.length = 0;
  });
  const capture = (): void => {
    vi.spyOn(process.stdout, "write").mockImplementation((s) => (out.push(String(s)), true));
    vi.spyOn(process.stderr, "write").mockImplementation((s) => (out.push(String(s)), true));
  };

  it("returns the verification exit codes", async () => {
    capture();
    const dir = mkdtempSync(join(tmpdir(), "undenia-cli-"));
    const exp = buildExport(4, { checkpointsAt: [3] });
    const ok = join(dir, "ok.jsonl");
    writeFileSync(ok, lines(exp.records).join("\n") + "\n");
    expect(await main([ok])).toBe(0);
    expect(out.join("")).toContain("INTACT");
    const keys = join(dir, "keys.json");
    writeFileSync(keys, JSON.stringify({ v: 2, sensors: { [exp.sensor]: [{ key: exp.publicKey, from_seq: 0, until_seq: null }] } }));
    expect(await main(["--json", "--keys", keys, ok])).toBe(0);
    expect(JSON.parse(out.at(-1)!).key_source).toBe("pinned");
    // A version 1 keys file has no validity periods: reported as legacy.
    writeFileSync(keys, JSON.stringify({ sensors: { [exp.sensor]: [exp.publicKey] } }));
    expect(await main(["--json", "--keys", keys, ok])).toBe(0);
    expect(JSON.parse(out.at(-1)!).key_source).toBe("pinned_legacy");
    expect(await main(["--key", `${exp.sensor}=${exp.publicKey}`, "--max-findings", "5", ok])).toBe(0);
    const tail = join(dir, "tail.jsonl");
    writeFileSync(tail, lines(buildExport(4, { checkpointsAt: [1] }).records).join("\n"));
    expect(await main([tail])).toBe(1);
    const tampered = structuredClone(exp.records);
    (tampered[1]!.data as Record<string, number>).pid = 1;
    const bad = join(dir, "bad.jsonl");
    writeFileSync(bad, lines(tampered).join("\n"));
    expect(await main([bad])).toBe(2);
    expect(await main([join(dir, "missing.jsonl")])).toBe(3);
    const empty = join(dir, "empty.jsonl");
    writeFileSync(empty, "\n\n");
    expect(await main([empty])).toBe(3);
    writeFileSync(bad, "{oops\n");
    expect(await main([bad])).toBe(2);
  });

  it("rejects bad arguments", async () => {
    capture();
    const dir = mkdtempSync(join(tmpdir(), "undenia-cli-"));
    const exp = buildExport(1);
    expect(await main([])).toBe(3);
    expect(await main(["--key", "nonsense", "x"])).toBe(3);
    expect(await main(["--key", `${exp.sensor}=abc`, "x"])).toBe(3);
    expect(await main(["--max-findings", "-1", "x"])).toBe(3);
    expect(await main(["--keys"])).toBe(3);
    expect(await main(["--keys", join(dir, "absent.json"), "x"])).toBe(3);
    writeFileSync(join(dir, "k.json"), "[]");
    expect(await main(["--keys", join(dir, "k.json"), "x"])).toBe(3);
    expect(await main(["a", "b"])).toBe(3);
    expect(await main(["--version"])).toBe(0);
    expect(await main(["--help"])).toBe(0);
  });
});
