// SPDX-License-Identifier: Apache-2.0
/**
 * Quickstart: a Vercel AI SDK agent with one tool, recorded by Undenia.
 *
 *   npm install ai @ai-sdk/openai zod @undenia/ai-sdk
 *   export OPENAI_API_KEY=...                       # or OPENAI_BASE_URL=https://<gateway>/openai/v1 with OPENAI_API_KEY=$UNDENIA_TOKEN
 *   export UNDENIA_ENDPOINT=https://gateway.example.com UNDENIA_TOKEN=...   # default: the local sensor
 *   node quickstart.mjs
 */
import { createOpenAI } from "@ai-sdk/openai";
import { closeUndenia, undeniaMiddleware, withUndenia } from "@undenia/ai-sdk";
import { generateText, stepCountIs, tool, wrapLanguageModel } from "ai";
import { z } from "zod";

const openai = createOpenAI({ baseURL: process.env.OPENAI_BASE_URL, apiKey: process.env.OPENAI_API_KEY });

// 1. Every model call: llm.request + llm.response (hashes, provider, model, usage).
const model = wrapLanguageModel({
  model: openai.chat(process.env.MODEL ?? "gpt-4o-mini"),
  middleware: undeniaMiddleware({ agentId: "invoice-bot" }),
});

// 2. Every tool execution: mcp.call + mcp.result (hashes of the input and the output).
const tools = withUndenia(
  {
    lookup_invoice: tool({
      description: "Look an invoice up by customer name",
      inputSchema: z.object({ customer: z.string() }),
      execute: async ({ customer }) => ({ customer, amount: 42, currency: "EUR" }),
    }),
  },
  { agentId: "invoice-bot" },
);

const { text } = await generateText({
  model,
  tools,
  stopWhen: stepCountIs(3),
  prompt: process.argv[2] ?? "How much does ACME owe?",
});
console.log(text);

// 3. Send what is still queued before the process exits.
await closeUndenia();
