#!/usr/bin/env node
// SPDX-License-Identifier: Apache-2.0
/**
 * Refresh the hook fixtures from a real OpenCode:
 *
 *     OPENCODE_BIN=$(which opencode) node test/support/capture.mjs
 *
 * Runs each scenario with probe-plugin.mjs, keeps the hook calls and the bus
 * events the connector reads, replaces machine-specific values (temporary
 * paths, the fake provider key, timestamps stay as they are) and writes
 * test/fixtures/opencode-<version>.json. The content is made of markers
 * produced by the fake provider and the fake MCP server, never real data.
 */
import { readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { startFakeProvider } from "./fake-provider.mjs";
import { opencodeVersion, runOpencode } from "./opencode.mjs";

const here = dirname(fileURLToPath(import.meta.url));
const KEPT_EVENTS = new Set([
  "session.created",
  "session.updated",
  "session.idle",
  "message.updated",
  "message.part.updated",
  "permission.asked",
  "permission.updated",
  "permission.replied",
]);
const SCENARIOS = [
  { name: "bash", args: ["--auto"] },
  { name: "bash-fail", args: ["--auto"] },
  { name: "read-missing", args: ["--auto"] },
  { name: "write", args: ["--auto"] },
  { name: "mcp", args: ["--auto"] },
  { name: "subagent", args: ["--auto"] },
  { name: "permission-rejected", scenario: "bash", permission: { bash: "ask" } },
  { name: "model-error", scenario: "bash", args: ["--auto"], failFirst: 50 },
];

function keep(line) {
  if (line.hook !== "event") return true;
  const e = line.input.event;
  if (!KEPT_EVENTS.has(e.type)) return false;
  if (e.type === "message.part.updated") return e.properties?.part?.type === "tool";
  return true;
}

const version = opencodeVersion();
const fixtures = { opencode: version, scenarios: {} };
for (const s of SCENARIOS) {
  const provider = await startFakeProvider({ failFirst: s.failFirst ?? 0 });
  const out = join(process.env.TMPDIR ?? "/tmp", `probe-${process.pid}-${s.name}.jsonl`);
  writeFileSync(out, "");
  const run = await runOpencode({
    scenario: s.scenario ?? s.name,
    providerUrl: provider.url,
    plugins: [[`file://${join(here, "probe-plugin.mjs")}`, { probe: true }]],
    permission: s.permission,
    args: s.args,
    env: { PROBE_OUT: out },
    timeoutMs: 120_000,
  });
  await provider.close();
  let text = readFileSync(out, "utf8").replaceAll(run.work, "/work").replaceAll(provider.url, "http://127.0.0.1:0/v1");
  const lines = text.split("\n").filter(Boolean).map((l) => JSON.parse(l)).filter(keep);
  fixtures.scenarios[s.name] = lines;
  console.log(`${s.name}: exit ${run.code}, ${lines.length} lines`);
  if (run.code !== 0) console.log(run.stderr.slice(-1500));
}
const target = join(here, "..", "fixtures", `opencode-${version}.json`);
writeFileSync(target, JSON.stringify(fixtures, null, 1) + "\n");
console.log(`wrote ${target}`);
