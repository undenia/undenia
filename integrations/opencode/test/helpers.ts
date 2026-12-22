// SPDX-License-Identifier: Apache-2.0
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import type { Transport } from "@undenia/sdk";

import { Connector, type UndeniaOptions } from "../src/core.js";

const here = dirname(fileURLToPath(import.meta.url));

export interface Declared {
  v: number;
  type: string;
  id: string;
  time: string;
  kind: string;
  agent: { id: string; name: string };
  data: Record<string, any>;
  sdk: { name: string; version: string };
}

/** A transport that keeps what it is given. */
export class MemoryTransport implements Transport {
  readonly raw: string[] = [];
  fail: Error | null = null;
  delayMs = 0;
  send(batch: Uint8Array[]): Promise<void> {
    if (this.fail) return Promise.reject(this.fail);
    const keep = (): void => {
      for (const b of batch) this.raw.push(new TextDecoder().decode(b));
    };
    if (this.delayMs > 0) {
      return new Promise((resolve) =>
        setTimeout(() => {
          keep();
          resolve();
        }, this.delayMs),
      );
    }
    keep();
    return Promise.resolve();
  }
  get events(): Declared[] {
    return this.raw.map((r) => JSON.parse(r) as Declared);
  }
}

export interface FixtureLine {
  hook: string;
  input: any;
  output: any;
}

export interface Fixtures {
  opencode: string;
  scenarios: Record<string, FixtureLine[]>;
}

export const FIXTURE_FILE = join(here, "fixtures", "opencode-1.19.6.json");

export function loadFixtures(): Fixtures {
  return JSON.parse(readFileSync(FIXTURE_FILE, "utf8")) as Fixtures;
}

/** Clone a value so that a test cannot see the connector's own mutations. */
function clone<T>(v: T): T {
  return v === undefined ? v : (JSON.parse(JSON.stringify(v)) as T);
}

/** Replay recorded hook calls through a connector, in order. */
export async function replay(lines: FixtureLine[], options: UndeniaOptions = {}): Promise<{ connector: Connector; transport: MemoryTransport }> {
  const transport = (options.transport as MemoryTransport | undefined) ?? new MemoryTransport();
  const connector = new Connector({ flushIntervalMs: 5, ...options, transport }, {}, {});
  const hooks = connector.hooks() as unknown as Record<string, (i: unknown, o?: unknown) => Promise<void>>;
  for (const line of lines) {
    if (line.hook === "init") continue;
    if (line.hook === "config") {
      await hooks.config!({ mcp: Object.fromEntries((line.input.mcp as string[]).map((n) => [n, {}])) });
      continue;
    }
    const fn = hooks[line.hook];
    if (!fn) continue;
    try {
      await fn(clone(line.input), clone(line.output));
    } catch {
      // strict mode refusals are checked by the tests that expect them
    }
  }
  await connector.flush(2000);
  return { connector, transport };
}

/** Every string of length ≥ min found anywhere in a value. */
export function stringsIn(value: unknown, min = 6, out = new Set<string>()): Set<string> {
  if (typeof value === "string") {
    if (value.length >= min) out.add(value);
  } else if (Array.isArray(value)) {
    for (const v of value) stringsIn(v, min, out);
  } else if (value !== null && typeof value === "object") {
    for (const v of Object.values(value)) stringsIn(v, min, out);
  }
  return out;
}
