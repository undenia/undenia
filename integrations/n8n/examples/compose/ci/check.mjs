// SPDX-License-Identifier: Apache-2.0
// Checks the export of the Docker Compose example (CI): the model call
// observed by the gateway, n8n's traces, the Undenia node's approval request,
// and that nothing leaked. Writes keys.json for the verifier.
import { readFileSync, writeFileSync } from "node:fs";

const [exportFile, identityFile] = process.argv.slice(2);
const identity = JSON.parse(readFileSync(identityFile, "utf8"));
writeFileSync("keys.json", JSON.stringify({ v: 2, sensors: { [identity.sensor]: [{ key: identity.public_key, from_seq: 0, until_seq: null }] } }));
const raw = readFileSync(exportFile, "utf8");
const events = raw.split("\n").filter(Boolean).map((l) => JSON.parse(l)).filter((e) => typeof e.kind === "string");

function check(condition, message) {
  console.log(`${condition ? "ok  " : "FAIL"} ${message}`);
  if (!condition) process.exit(1);
}

for (const [label, value] of Object.entries({ prompt: "PROMPT-MARK-4411", name: "dave", "provider key": "ci-provider-key", token: process.env.UNDENIA_TOKEN ?? "" })) {
  check(value !== "" && !raw.includes(value), `export does not contain the ${label}`);
}
const observed = events.filter((e) => e.kind.startsWith("llm.") && e.data?.source !== "declared");
check(observed.filter((e) => e.kind === "llm.request").length >= 1 && observed.some((e) => e.kind === "llm.response" && e.data.status === 200), "the gateway recorded the agent's model call");
const approval = events.find((e) => e.kind === "approval.requested");
check(approval?.data?.sdk?.name === "n8n-nodes-undenia" && approval.data.declared_agent_id === "n8n-workflow-UndExampleRefund1", "the Undenia node declared the approval request");
check(approval.data.approver === "support-lead" && approval.data.decision === "pending", "approval request with its role, pending");
check(events.some((e) => e.data?.convention === "gen_ai" && e.kind === "llm.request"), "n8n's traces declared the model call");
check(events.every((e) => e.kind.startsWith("sensor.") || e.agent.id === "n8n-example"), "every event is attributed to the gateway token's agent");
console.log("all checks passed");
