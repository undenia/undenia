// SPDX-License-Identifier: Apache-2.0
import { readFileSync } from "node:fs";

import { Client, type Transport } from "@undenia/sdk";

import type { MastraTracingEvent } from "../src/index.js";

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

export function memoryFactory(transport: Transport) {
  return (agentId: string, agentName: string): Client => new Client({ agentId, agentName, transport, flushIntervalMs: 5 });
}

export interface Scenario {
  outcome: string;
  events: MastraTracingEvent[];
}

export interface Capture {
  mastra: string;
  scenarios: Record<string, Scenario>;
}

interface RawEvent {
  type: string;
  span: any;
}

/** A recorded fixture (test/fixtures/spans-<version>.json), as tracing events. */
export function capture(version: string): Capture {
  const raw = JSON.parse(readFileSync(new URL(`fixtures/spans-${version}.json`, import.meta.url), "utf8")) as {
    mastra: string;
    scenarios: Record<string, { outcome: string; events: RawEvent[] }>;
  };
  const scenarios: Record<string, Scenario> = {};
  for (const [name, s] of Object.entries(raw.scenarios)) {
    scenarios[name] = { outcome: s.outcome, events: s.events.map((e) => ({ type: e.type, exportedSpan: e.span })) };
  }
  return { mastra: raw.mastra, scenarios };
}

/** The ended spans of a scenario, by type. */
export function ended(s: Scenario, type: string): any[] {
  return s.events.filter((e) => e.type === "span_ended" && e.exportedSpan.type === type).map((e) => e.exportedSpan);
}

export const VERSIONS = ["1.0.0", "1.91.0"] as const;
