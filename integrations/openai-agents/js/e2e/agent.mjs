// SPDX-License-Identifier: Apache-2.0
// Run by ../../e2e/run.py --js: OpenAI Agents SDK (JavaScript) runs through
// undenia-gateway, with the built connector (dist/) declaring to the same gateway.
// Reads OPENAI_BASE_URL, UNDENIA_ENDPOINT, UNDENIA_TOKEN, UNDENIA_CA_FILE and E2E_PROMPT.
import { Agent, OpenAIResponsesModel, Runner, setTraceProcessors, setTracingDisabled, tool } from "@openai/agents";
import OpenAI from "openai";
import { z } from "zod";

import { UndeniaTracingProcessor } from "../dist/index.js";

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
console.log(JSON.stringify({ output: result.finalOutput, flushed, errors: stats.errors, rejected: stats.rejected, sent: stats.sent }));
