// SPDX-License-Identifier: Apache-2.0
// Time the connector adds to a tool call, measured in the hook handlers, with
// the connector sending to a local Unix socket (like the sensor).
//
//   pnpm bench            (CALLS=300 by default)
import { mkdtempSync, rmSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { expect, it } from "vitest";

import { registerConnector } from "../src/plugin.js";
import { FakeApi } from "../test/helpers.js";

const CALLS = Number(process.env.CALLS ?? 300);
const params = { command: "cat README.md | head -50", cwd: "/workspace" };
const result = { content: [{ type: "text", text: "line\n".repeat(200) }] };

function pct(sorted: number[], p: number): number {
  return sorted[Math.min(sorted.length - 1, Math.floor((p / 100) * sorted.length))]!;
}

async function measure(label: string, fn: (i: number) => unknown): Promise<string> {
  const times: number[] = [];
  for (let i = 0; i < CALLS; i++) {
    const t0 = performance.now();
    await fn(i);
    times.push(performance.now() - t0);
  }
  times.sort((a, b) => a - b);
  return `| ${label} | ${pct(times, 50).toFixed(3)} ms | ${pct(times, 99).toFixed(3)} ms |`;
}

it("latency", async () => {
  const dir = mkdtempSync(join(tmpdir(), "undenia-bench-"));
  const path = join(dir, "sdk.sock");
  let received = 0;
  const server = createServer((s) => {
    s.on("data", (d: Buffer) => (received += d.toString("utf8").split("\n").filter(Boolean).length));
  });
  await new Promise<void>((r) => server.listen(path, r));
  const rows = [`Node ${process.version}, ${CALLS} calls, connector sending to a local Unix socket`, "", "| | p50 | p99 |", "| --- | --- | --- |"];

  const def = new FakeApi({ endpoint: `unix://${path}`, queueSize: 100_000 });
  const defHandle = registerConnector(def, { flushOnExit: false });
  const before = def.hooks("before_tool_call")[0]!.handler;
  const after = def.hooks("after_tool_call")[0]!.handler;
  rows.push(
    await measure("Default mode: `before_tool_call` + `after_tool_call` handlers", (i) => {
      before({ toolName: "exec", params, toolCallId: `d${i}` }, { agentId: "main" });
      after({ toolName: "exec", params, toolCallId: `d${i}`, result }, { agentId: "main" });
    }),
  );
  await defHandle.close();

  const strict = new FakeApi({ endpoint: `unix://${path}`, strict: true });
  const strictHandle = registerConnector(strict, { flushOnExit: false });
  const gate = strict.hooks("before_tool_call")[0]!.handler;
  rows.push(
    await measure("Strict mode: `before_tool_call` (declaration accepted)", async (i) => {
      expect(await gate({ toolName: "exec", params, toolCallId: `s${i}` }, { agentId: "main" })).toBeUndefined();
    }),
  );
  await strictHandle.close();
  await new Promise<void>((r) => server.close(() => { r(); }));
  rmSync(dir, { recursive: true, force: true });
  console.log(rows.join("\n"));
  expect(received).toBe(CALLS * 3);
});
