// SPDX-License-Identifier: Apache-2.0
import { readFileSync } from "node:fs";

export interface RecordedSpan {
  spanData: any;
  traceId: string;
  spanId: string;
  parentId: string | null;
  startedAt: string | null;
  endedAt: string | null;
  error: any;
}

const raw = JSON.parse(readFileSync(new URL("fixtures/spans.json", import.meta.url), "utf8")) as {
  scenarios: Record<string, { outcome: string; workflow: string; spans: RecordedSpan[] }>;
};

export function scenarioNames(): string[] {
  return Object.keys(raw.scenarios).sort();
}

export function scenario(name: string): { workflow: string; spans: RecordedSpan[] } {
  const s = raw.scenarios[name]!;
  return { workflow: s.workflow, spans: structuredClone(s.spans) };
}

/** Feed a recorded scenario to a processor: trace start, span starts, span ends, trace end. */
export async function replay(processor: any, name: string): Promise<RecordedSpan[]> {
  const { workflow, spans } = scenario(name);
  const trace = { traceId: spans[0]!.traceId, name: workflow };
  await processor.onTraceStart(trace);
  for (const span of [...spans].sort((a, b) => (a.startedAt ?? "").localeCompare(b.startedAt ?? ""))) {
    await processor.onSpanStart(span);
  }
  for (const span of spans) await processor.onSpanEnd(span);
  await processor.onTraceEnd(trace);
  return spans;
}
