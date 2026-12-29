// SPDX-License-Identifier: Apache-2.0
/**
 * Write the test fixtures captured by `e2e/run.mjs --capture <dir>`:
 *
 * - `events.json`: the events of the exported gateway journal (observed model
 *   and MCP calls, n8n's traces, the Undenia node's declarations), without the
 *   chain members that change at each run;
 * - `run-data/<webhook>.json`: n8n's run data of each execution, as the
 *   `workflow.postExecute` external hook receives it.
 *
 * Content in them is the synthetic markers of the scenarios. Ports, the
 * gateway token and the provider key are replaced.
 */
import { mkdirSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

function scrub(text, secrets, ports) {
  let out = text;
  for (const s of secrets) out = out.split(s).join("<redacted>");
  for (const p of ports) out = out.split(`:${p}`).join(":<port>");
  // n8n's own OpenAI platform header: not a secret, but it looks like an organisation id.
  return out.replace(/org-[A-Za-z0-9]{10,}/g, "org-<n8n-platform>");
}

export function writeFixtures({ out, version, events, captureDir, secrets, ports }) {
  const [major, minor] = version.split(".");
  const dir = join(out, `n8n-${major}.${minor}`);
  mkdirSync(join(dir, "run-data"), { recursive: true });
  const kept = events
    .filter((e) => !e.kind.startsWith("sensor."))
    .map((e) => ({ kind: e.kind, agent: e.agent, data: e.data }));
  writeFileSync(join(dir, "events.json"), scrub(JSON.stringify({ n8n: version, events: kept }, null, 1), secrets, ports) + "\n");
  for (const f of readdirSync(captureDir)) {
    const { fullRunData, workflowData } = JSON.parse(readFileSync(join(captureDir, f), "utf8"));
    const runData = fullRunData.data.resultData.runData;
    const hook = Object.keys(runData).find((n) => n.startsWith("Webhook "));
    if (!hook) continue;
    const name = hook.slice("Webhook ".length);
    const record = {
      n8n: version,
      mode: fullRunData.mode,
      status: fullRunData.status,
      workflow: { id: workflowData.id, name: workflowData.name },
      nodes: workflowData.nodes.filter((n) => n.name in runData).map((n) => ({ name: n.name, type: n.type, typeVersion: n.typeVersion })),
      runData,
    };
    writeFileSync(join(dir, "run-data", `${name}.json`), scrub(JSON.stringify(record, null, 1), secrets, ports) + "\n");
  }
  return dir;
}
