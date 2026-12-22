#!/usr/bin/env node
// SPDX-License-Identifier: Apache-2.0
/**
 * Record the tracing events a real Mastra emits for every scenario of
 * mastra.mjs, as test fixtures (test/fixtures/spans-<mastra version>.json).
 * The prompts, instructions, arguments, results and answers are the markers
 * of the scenarios, not real content; the fake provider stands in for the
 * model, so no network and no key are used. Chunk and processor spans, span updates, tool
 * schemas and HTTP headers are left out (see slim()).
 *
 *     node test/support/capture.mjs
 */
import { writeFileSync } from "node:fs";

import { startFakeProvider } from "./fake-provider.mjs";
import { buildMastra, mastraCoreVersion, mcpSupported, Recorder, runScenario, SCENARIOS, startMcp } from "./mastra.mjs";

/** Span types the connector reads (plus one it ignores); chunks and processors are left out to keep the file small. */
const KEEP = new Set(["agent_run", "model_generation", "model_step", "model_inference", "tool_call", "mcp_tool_call", "workflow_run", "workflow_step", "generic"]);

/** Drop the tool JSON schemas and the HTTP headers Mastra copies on spans: large, and not read by the mapping. */
function slim(event) {
  const span = { ...event.span };
  if (span.attributes?.tools) span.attributes = { ...span.attributes, tools: `[${span.attributes.tools.length} tool definitions]` };
  if (span.metadata?.headers) span.metadata = { ...span.metadata, headers: "[headers]" };
  return { type: event.type, span };
}

const provider = await startFakeProvider();
const recorder = new Recorder();
const mcp = mcpSupported() ? await startMcp() : undefined;
const mastra = buildMastra({ providerUrl: provider.url, exporters: [recorder], mcpTools: mcp?.tools });
const version = mastraCoreVersion();
const out = { mastra: version, scenarios: {} };
for (const name of [...SCENARIOS, ...(mcp ? ["mcp"] : [])]) {
  recorder.events.length = 0;
  const outcome = await runScenario(mastra, name);
  await new Promise((r) => setTimeout(r, 300));
  out.scenarios[name] = { outcome, events: recorder.events.filter((e) => KEEP.has(e.span.type) && e.type !== "span_updated").map(slim) };
  console.log(`${name}: ${outcome.slice(0, 40)} (${recorder.events.length} events)`);
}
const file = new URL(`../fixtures/spans-${version}.json`, import.meta.url);
writeFileSync(file, JSON.stringify(out) + "\n");
console.log(`wrote ${file.pathname}`);
await mcp?.disconnect();
await provider.close();
process.exit(0);
