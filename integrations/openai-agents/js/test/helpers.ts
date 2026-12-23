// SPDX-License-Identifier: Apache-2.0
import type { Span, Trace, TracingProcessor } from "@openai/agents";
import { Agent, OpenAIChatCompletionsModel, OpenAIResponsesModel, Runner, tool, type InputGuardrail, type Model } from "@openai/agents";
import { Client, type Transport, TransportError } from "@undenia/sdk";
import OpenAI from "openai";
import { z } from "zod";

import { FAIL_MODEL } from "./fakeOpenAI.js";

export const PROMPT = "PROMPT-MARK-1187 what is the weather for carol";
export const RESULT = "RESULT-MARK-3302";

/** Collects the declared events a client sends. */
export class MemoryTransport implements Transport {
  readonly lines: Uint8Array[] = [];
  send(batch: Uint8Array[]): Promise<void> {
    this.lines.push(...batch);
    return Promise.resolve();
  }
  get events(): any[] {
    return this.lines.map((l) => JSON.parse(new TextDecoder().decode(l)));
  }
  get raw(): string {
    return this.lines.map((l) => new TextDecoder().decode(l)).join("\n");
  }
}

/**
 * Like {@link MemoryTransport}, but `sendNow` (the only caller that passes a
 * signal) fails for the events `refuse` picks: Undenia unreachable.
 */
export class GatedTransport extends MemoryTransport {
  readonly refusedLines: string[] = [];
  constructor(private readonly refuse: (event: any) => boolean) {
    super();
  }
  override send(batch: Uint8Array[], options?: { signal?: AbortSignal }): Promise<void> {
    if (options?.signal) {
      const event = JSON.parse(new TextDecoder().decode(batch[0]));
      if (this.refuse(event)) {
        this.refusedLines.push(event.kind);
        return Promise.reject(new TransportError("down", true));
      }
    }
    return super.send(batch);
  }
}

/** Counts the runs of {@link lookup}. */
export const toolRuns = { lookup: 0 };

export function memoryFactory(transport: Transport) {
  return (agentId: string, agentName: string): Client => new Client({ agentId, agentName, transport, flushIntervalMs: 5 });
}

/** Records finished spans as plain JSON (the fixture format). */
export class Recorder implements TracingProcessor {
  readonly spans: any[] = [];
  workflow: string | undefined;
  onTraceStart(trace: Trace): Promise<void> {
    this.workflow = trace.name;
    return Promise.resolve();
  }
  onTraceEnd(): Promise<void> {
    return Promise.resolve();
  }
  onSpanStart(): Promise<void> {
    return Promise.resolve();
  }
  onSpanEnd(span: Span<any>): Promise<void> {
    this.spans.push({
      spanData: JSON.parse(JSON.stringify(span.spanData)),
      traceId: span.traceId,
      spanId: span.spanId,
      parentId: span.parentId,
      startedAt: span.startedAt,
      endedAt: span.endedAt,
      error: span.error,
    });
    return Promise.resolve();
  }
  shutdown(): Promise<void> {
    return Promise.resolve();
  }
  forceFlush(): Promise<void> {
    return Promise.resolve();
  }
}

export const lookup = tool({
  name: "lookup",
  description: "Look the weather up.",
  parameters: z.object({ query: z.string() }),
  execute: ({ query }) => {
    toolRuns.lookup++;
    return `${RESULT} sunny for ${query}`;
  },
});

export const broken = tool({
  name: "broken",
  description: "A tool that fails.",
  parameters: z.object({ query: z.string() }),
  execute: ({ query }) => {
    throw new Error(`BOOM-MARK-7710 ${query}`);
  },
});

export function model(url: string, api: "responses" | "chat", name = "gpt-test") {
  const client = new OpenAI({ baseURL: url, apiKey: "test-key-not-secret", maxRetries: 0 });
  return api === "responses" ? new OpenAIResponsesModel(client, name) : new OpenAIChatCompletionsModel(client, name);
}

export interface ScenarioOptions {
  api: "responses" | "chat";
  stream?: boolean;
  tool?: "lookup" | "broken" | "none";
  sensitive?: boolean;
  fail?: boolean;
  guardrails?: InputGuardrail[];
  /** Wraps each agent's model (strict mode). */
  wrap?: (model: Model) => Model;
}

/** A triage agent handing off to a specialist with one tool; returns the final output or the error name. */
export async function runScenario(url: string, o: ScenarioOptions): Promise<string> {
  const raw = model(url, o.api, o.fail ? FAIL_MODEL : "gpt-test");
  const llm = o.wrap ? o.wrap(raw) : raw;
  const tools = { lookup: [lookup], broken: [broken], none: [] }[o.tool ?? "lookup"];
  const specialist = new Agent({ name: "Weather specialist", model: llm, tools });
  const triage = Agent.create({
    name: "Triage",
    model: llm,
    handoffs: [specialist],
    inputGuardrails: o.guardrails ?? [{ name: "polite", execute: () => Promise.resolve({ outputInfo: null, tripwireTriggered: false }) }],
  });
  const runner = new Runner({ workflowName: "weather-desk", traceIncludeSensitiveData: o.sensitive ?? true });
  try {
    if (o.stream) {
      const result = await runner.run(triage, PROMPT, { stream: true });
      for await (const _event of result) {
        // drain the stream
      }
      await result.completed;
      return String(result.finalOutput);
    }
    const result = await runner.run(triage, PROMPT);
    return String(result.finalOutput);
  } catch (e) {
    return e instanceof Error ? e.constructor.name : "error";
  }
}
