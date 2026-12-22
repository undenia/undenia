// SPDX-License-Identifier: Apache-2.0
// Vercel AI SDK agent with one tool, traced with both AI SDK telemetry
// integrations: LegacyOpenTelemetry (`ai.*` spans) and OpenTelemetry (GenAI
// semantic conventions). Not part of the repository's build: run it from a
// scratch directory where these exact versions are installed:
//
//   npm install --ignore-scripts --legacy-peer-deps ai@7.1.17 @ai-sdk/openai@4.0.143 \
//     @ai-sdk/otel@1.0.208 @opentelemetry/api @opentelemetry/sdk-trace-base \
//     @opentelemetry/exporter-trace-otlp-proto @opentelemetry/resources
//
// then `python fixtures/capture.py --out ... -- node <scratch>/vercel_ai_app.mjs <legacy|genai>`.
import { generateText, tool, stepCountIs } from "ai";
import { createOpenAI } from "@ai-sdk/openai";
import { LegacyOpenTelemetry, OpenTelemetry } from "@ai-sdk/otel";
import { BasicTracerProvider, SimpleSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { OTLPTraceExporter } from "@opentelemetry/exporter-trace-otlp-proto";
import { resourceFromAttributes } from "@opentelemetry/resources";
import { z } from "zod";

const mode = process.argv[2] ?? "legacy";
const provider = new BasicTracerProvider({
  resource: resourceFromAttributes({ "service.name": `vercel-ai-${mode}` }),
  spanProcessors: [new SimpleSpanProcessor(new OTLPTraceExporter())],
});
const tracer = provider.getTracer("ai");
const integration = mode === "legacy" ? new LegacyOpenTelemetry({ tracer }) : new OpenTelemetry({ tracer });
const openai = createOpenAI({ baseURL: process.env.OPENAI_BASE_URL, apiKey: "fixture-key" });

const result = await generateText({
  model: openai.chat("gpt-e2e"),
  system: "SYSTEM-MARK be terse",
  prompt: "PROMPT-MARK what does alice owe?",
  tools: {
    lookup_invoice: tool({
      description: "Look an invoice up",
      inputSchema: z.object({ query: z.string() }),
      execute: async ({ query }) => `RESULT-MARK for ${query}`,
    }),
  },
  stopWhen: stepCountIs(3),
  telemetry: { functionId: "invoice-bot", integrations: [integration] },
});
console.log(result.text);
await provider.forceFlush();
await provider.shutdown();
