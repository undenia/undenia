#!/usr/bin/env node
// SPDX-License-Identifier: Apache-2.0
// Turns hook payloads captured by scripts/capture-plugin (one JSON object per
// line: {"hook", "event", "ctx"}) into a test fixture with every piece of
// content replaced by a unique marker ("CONTENT-MARK-<n>"). Identifiers and
// labels the connector copies (ids, provider, model, tool name, stop reason,
// error type and code) are kept; tool definitions are cut to three.
//
//   node scripts/scrub-fixtures.mjs <captured.jsonl> <scenario> <openclaw version> > test/fixtures/<file>.json
import { readFileSync } from "node:fs";

const [input, scenario, version] = process.argv.slice(2);
if (!input || !scenario || !version) {
  console.error("usage: scrub-fixtures.mjs <captured.jsonl> <scenario> <openclaw version>");
  process.exit(2);
}

const HOOKS = new Set(["llm_input", "llm_output", "model_call_ended", "before_tool_call", "after_tool_call"]);
const KEEP = new Set([
  "runId", "sessionId", "provider", "model", "api", "role", "type", "stopReason", "errorType", "errorCode",
  "harnessId", "resolvedRef", "toolName", "toolCallId", "toolKind", "responseId", "contextWindowSource",
  "kind", "status", "tool", "state", "transport", "callId", "outcome", "errorCategory", "failureKind", "sessionKey",
]);
const CTX_KEYS = ["runId", "agentId", "sessionId", "sessionKey", "trigger", "modelProviderId", "modelId", "toolName", "toolCallId"];

let n = 0;
const markers = new Map();
function mark(value) {
  if (!markers.has(value)) markers.set(value, `CONTENT-MARK-${++n}`);
  return markers.get(value);
}

function scrub(value, key) {
  if (typeof value === "string") return KEEP.has(key) ? value : mark(value);
  if (Array.isArray(value)) {
    const items = key === "tools" ? value.slice(0, 3) : value;
    return items.map((v) => scrub(v, key === "tools" ? "tool-def" : key));
  }
  if (value && typeof value === "object") {
    const out = {};
    for (const [k, v] of Object.entries(value)) out[k] = scrub(v, k);
    return out;
  }
  return value;
}

const hooks = [];
for (const line of readFileSync(input, "utf8").split("\n")) {
  if (!line.trim()) continue;
  const row = JSON.parse(line);
  if (!HOOKS.has(row.hook)) continue;
  const ctx = {};
  for (const k of CTX_KEYS) {
    const v = row.ctx?.[k];
    if (typeof v === "string" && v !== "undefined") ctx[k] = k === "sessionKey" ? `agent:main:explicit:${row.ctx.sessionId}` : v;
  }
  hooks.push({ hook: row.hook, event: scrub(row.event, ""), ctx });
}
process.stdout.write(JSON.stringify({ openclaw: version, scenario, hooks }, null, 1) + "\n");
