#!/usr/bin/env node
// SPDX-License-Identifier: Apache-2.0
/**
 * The application of the end-to-end script, with the connector (the built
 * package, `dist/`): its model goes through undenia-gateway's LLM proxy, its
 * declared events to the gateway's `POST /v1/declared` (UNDENIA_ENDPOINT,
 * UNDENIA_TOKEN, UNDENIA_CA_FILE).
 *
 * Usage: node e2e/app.mjs <provider base URL> <api key> <agent id>
 * Prints one JSON line: the outcome of each scenario, the connector's
 * counters and the time taken.
 */
import { createUndenia } from "../dist/index.js";
import { runScenario } from "../test/support/app.mjs";

const [providerUrl, apiKey, agentId] = process.argv.slice(2);
const started = performance.now();
const undenia = createUndenia({ clientOptions: { maxRetries: 1, timeoutMs: 2000 } });
const middleware = undenia.middleware({ agentId, agentName: `${agentId} (AI SDK)` });
const wrapTools = (tools) => undenia.tools(tools, { agentId, agentName: `${agentId} (AI SDK)` });
const outcomes = {};
for (const [name, scenario, stream] of [
  ["generate", "answer", false],
  ["stream-tool", "tool", true],
  ["generate-broken", "broken", false],
  ["stream-fail", "fail", true],
]) {
  outcomes[name] = await runScenario({ providerUrl, apiKey, scenario, stream, middleware, wrapTools });
}
const ranMs = performance.now() - started;
// The SDK's retry timers do not keep a process alive (by design): hold it while closing.
const keepAlive = setInterval(() => undefined, 1000);
await undenia.close(5000);
clearInterval(keepAlive);
console.log(JSON.stringify({ outcomes, stats: undenia.stats, ranMs }));
