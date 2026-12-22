#!/usr/bin/env node
// SPDX-License-Identifier: Apache-2.0
/**
 * Quickstart: a Mastra agent with one tool, recorded by Undenia.
 *
 *     npm install @mastra/core @mastra/observability zod @undenia/mastra
 *     OPENAI_API_KEY=... node quickstart.mjs
 *
 * The exporter sends the declared events to the local Undenia sensor, or to
 * `undenia-gateway` when UNDENIA_ENDPOINT (https://…) and UNDENIA_TOKEN are
 * set. Point OPENAI_BASE_URL at the gateway's OpenAI route to have the
 * gateway record the model calls it proxies as well.
 */
import { Mastra } from "@mastra/core";
import { Agent } from "@mastra/core/agent";
import { createTool } from "@mastra/core/tools";
import { Observability } from "@mastra/observability";
import { UndeniaExporter } from "@undenia/mastra";
import { z } from "zod";

const weather = createTool({
  id: "get-weather",
  description: "Current weather of a city.",
  inputSchema: z.object({ city: z.string() }),
  execute: async ({ city }) => ({ city, forecast: "sunny", celsius: 21 }),
});

/**
 * Build the app, ask one question, flush the evidence. Returns the answer.
 *
 * @param {{ question?: string, exporterOptions?: import("@undenia/mastra").UndeniaExporterOptions, model?: any }} [options]
 */
export async function main({ question = "What is the weather in Lyon?", exporterOptions = {}, model } = {}) {
  const undenia = new UndeniaExporter(exporterOptions);
  const mastra = new Mastra({
    agents: {
      weatherAgent: new Agent({
        id: "weather-agent",
        name: "Weather Agent",
        instructions: "You answer questions about the weather. Use the get-weather tool.",
        model: model ?? { id: "openai/gpt-4o-mini", url: process.env.OPENAI_BASE_URL, apiKey: process.env.OPENAI_API_KEY },
        tools: { weather },
      }),
    },
    observability: new Observability({
      configs: { undenia: { serviceName: "quickstart", exporters: [undenia] } },
    }),
  });
  const result = await mastra.getAgent("weatherAgent").generate(question);
  // Short-lived script: send what is queued before exiting.
  await undenia.shutdown();
  console.log(`declared: ${undenia.stats.queued} events, ${undenia.stats.sent} sent`);
  return result.text;
}

if (import.meta.url === `file://${process.argv[1]}`) {
  console.log(await main());
}
