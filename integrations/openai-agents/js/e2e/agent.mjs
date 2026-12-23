// SPDX-License-Identifier: Apache-2.0
// Run by ../../e2e/run.py --js: OpenAI Agents SDK (JavaScript) runs through
// undenia-gateway, with the built connector (dist/) declaring to the same gateway.
// Reads OPENAI_BASE_URL, UNDENIA_ENDPOINT, UNDENIA_TOKEN, UNDENIA_CA_FILE, E2E_PROMPT,
// E2E_RESULT, E2E_DOWN_ENDPOINT (where no Undenia listens) and E2E_STRICT_DOWN_MODEL.
import { Agent, OpenAIResponsesModel, Runner, setTraceProcessors, setTracingDisabled, tool } from "@openai/agents";
import OpenAI from "openai";
import { z } from "zod";

import { UndeniaStrictModeError, UndeniaTracingProcessor } from "../dist/index.js";

const prompt = process.env.E2E_PROMPT ?? "hello";
setTracingDisabled(false);
const processor = new UndeniaTracingProcessor();
setTraceProcessors([processor]);

const client = new OpenAI({ baseURL: process.env.OPENAI_BASE_URL, apiKey: process.env.UNDENIA_TOKEN, maxRetries: 0 });
const model = new OpenAIResponsesModel(client, "gpt-e2e-js");
const payrollLookup = tool({
  name: "payroll_lookup",
  description: "Look up payroll data.",
  parameters: z.object({ query: z.string() }),
  execute: () => process.env.E2E_RESULT ?? "result",
});
const analyst = new Agent({ name: "JS analyst", model, tools: [payrollLookup] });
const triage = Agent.create({
  name: "JS triage",
  model,
  handoffs: [analyst],
  inputGuardrails: [{ name: "js_polite", execute: () => Promise.resolve({ outputInfo: null, tripwireTriggered: false }) }],
});
const result = await new Runner({ workflowName: "hr-desk-js" }).run(triage, prompt);
const flushed = await processor.flush(10_000);
const stats = processor.stats;
await processor.close();

// Strict mode, Undenia reachable: each call declared before it runs, once.
const strict = new UndeniaTracingProcessor({ strict: true });
setTraceProcessors([strict]);
const strictAnalyst = new Agent({ name: "JS strict analyst", model: strict.wrapModel(model), tools: [payrollLookup] });
const strictResult = await new Runner({ workflowName: "hr-desk-js-strict" }).run(strictAnalyst, prompt);
const strictFlushed = await strict.flush(10_000);
const strictStats = strict.stats;
await strict.close();

// Strict mode, Undenia unreachable: the run stops before any model call.
const down = new UndeniaTracingProcessor({ strict: true, endpoint: process.env.E2E_DOWN_ENDPOINT, strictTimeoutMs: 2000 });
setTraceProcessors([down]);
const downModel = down.wrapModel(new OpenAIResponsesModel(client, process.env.E2E_STRICT_DOWN_MODEL ?? "gpt-e2e-js-strict-down"));
let strictDown = "ran";
try {
  await new Runner({ workflowName: "hr-desk-js-down" }).run(new Agent({ name: "JS strict down", model: downModel, tools: [payrollLookup] }), prompt);
} catch (e) {
  strictDown = e instanceof UndeniaStrictModeError ? "refused" : `other: ${e instanceof Error ? e.name : typeof e}`;
}
await down.close(1000);

console.log(
  JSON.stringify({
    output: result.finalOutput,
    flushed,
    errors: stats.errors,
    rejected: stats.rejected,
    sent: stats.sent,
    strict: strictResult.finalOutput,
    strictFlushed,
    strictDeclared: strictStats.strictDeclared,
    strictRefused: strictStats.strictRefused,
    strictUnmatched: strictStats.strictUnmatched,
    strictDown,
  }),
);
