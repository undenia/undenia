// SPDX-License-Identifier: Apache-2.0
/**
 * A small Vercel AI SDK application used by the integration tests, the
 * fixture capture and the end-to-end script: one model (OpenAI chat
 * completions, pointed at a fake provider or at undenia-gateway), two tools
 * (`lookup` works, `broken` throws), `generateText` or `streamText`.
 * Written against the public API shared by AI SDK 5, 6 and 7.
 */
import { createOpenAI } from "@ai-sdk/openai";
import { generateText, stepCountIs, streamText, tool, wrapLanguageModel } from "ai";
import { z } from "zod";

export const PROMPT = "PROMPT-MARK-1187 what does alice owe?";
export const SYSTEM = "SYSTEM-MARK-2290 be terse";
export const RESULT = "RESULT-MARK-3302";
export const BOOM = "BOOM-MARK-7710";
export const PROVIDER_KEY = "provider-key-TEST-0003";

export function makeTools() {
  return {
    lookup: tool({
      description: "Look an invoice up",
      inputSchema: z.object({ query: z.string() }),
      execute: async ({ query }) => `${RESULT} for ${query}`,
    }),
    broken: tool({
      description: "A tool that fails",
      inputSchema: z.object({ query: z.string() }),
      execute: async ({ query }) => {
        throw new Error(`${BOOM} ${query}`);
      },
    }),
  };
}

/**
 * Run one scenario of the fake provider (`answer`, `tool`, `broken`, `fail`).
 * Resolves to `{ text, error, toolErrors }`; never rejects.
 */
export async function runScenario(o) {
  const openai = createOpenAI({ baseURL: o.providerUrl, apiKey: o.apiKey ?? PROVIDER_KEY });
  const base = openai.chat(o.modelId ?? "gpt-test");
  const middleware = o.middleware ? (Array.isArray(o.middleware) ? o.middleware : [o.middleware]) : [];
  const model = middleware.length ? wrapLanguageModel({ model: base, middleware }) : base;
  const tools = o.wrapTools ? o.wrapTools(makeTools()) : makeTools();
  const args = {
    model,
    system: SYSTEM,
    prompt: `SCENARIO:${o.scenario ?? "answer"} ${PROMPT}`,
    tools,
    stopWhen: stepCountIs(3),
    maxRetries: 0,
    ...(o.providerOptions ? { providerOptions: o.providerOptions } : {}),
    ...(o.extra ?? {}),
  };
  try {
    if (o.stream) {
      const result = streamText({ ...args, onError: () => undefined });
      let text = "";
      let error;
      let toolErrors = 0;
      let parts = 0;
      for await (const part of result.fullStream) {
        parts++;
        if (part.type === "text-delta") text += part.text ?? part.delta ?? part.textDelta ?? "";
        if (part.type === "tool-error") toolErrors++;
        if (part.type === "error") error = part.error?.name ?? "error";
        if (o.stopAfterParts && parts >= o.stopAfterParts) {
          if (o.abort) o.abort.abort();
          else break;
        }
      }
      return { text, error, toolErrors };
    }
    const result = await generateText(args);
    const toolErrors = result.steps.flatMap((s) => s.content ?? []).filter((p) => p.type === "tool-error").length;
    return { text: result.text, error: undefined, toolErrors };
  } catch (e) {
    return { text: "", error: e?.name ?? "error", toolErrors: 0 };
  }
}
