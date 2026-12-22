#!/usr/bin/env node
// SPDX-License-Identifier: Apache-2.0
/**
 * The Mastra side of the end-to-end check (spawned by e2e/run.mjs): the test
 * application of test/support/mastra.mjs with the built exporter
 * (dist/index.js), its models behind undenia-gateway. Runs every scenario and
 * prints one JSON line: { mastra, outcomes, stats }.
 *
 * Environment: PROVIDER_URL (the gateway's OpenAI route), GATEWAY_TOKEN (the
 * agent's gateway token, used as the model API key), UNDENIA_ENDPOINT,
 * UNDENIA_TOKEN and UNDENIA_CA_FILE (read by the SDK).
 */
import { UndeniaExporter } from "../dist/index.js";
import { buildMastra, mastraCoreVersion, mcpSupported, runScenario, SCENARIOS, startMcp } from "../test/support/mastra.mjs";

const exporter = new UndeniaExporter({ onError: (m) => console.error(`undenia: ${m}`) });
const mcp = mcpSupported() ? await startMcp() : undefined;
const mastra = buildMastra({ providerUrl: process.env.PROVIDER_URL, apiKey: process.env.GATEWAY_TOKEN, exporters: [exporter], mcpTools: mcp?.tools });
const outcomes = {};
for (const name of [...SCENARIOS, ...(mcp ? ["mcp"] : [])]) outcomes[name] = await runScenario(mastra, name);
await new Promise((r) => setTimeout(r, 300));
await exporter.shutdown(10_000);
await mcp?.disconnect();
console.log(JSON.stringify({ mastra: mastraCoreVersion(), outcomes, stats: exporter.stats }));
process.exit(0);
