// SPDX-License-Identifier: Apache-2.0
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { Client, type Transport } from "@undenia/sdk";

import { createUndenia } from "../src/index.js";
import type { CreateUndeniaOptions } from "../src/api.js";

export const here = dirname(fileURLToPath(import.meta.url));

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

/** A transport that keeps what it is given, and can fail or be slow on demand. */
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
  get text(): string {
    return this.raw.join("\n");
  }
}

export function memoryFactory(transport: Transport, extra: { queueSize?: number; maxRetries?: number } = {}) {
  return (agentId: string, agentName: string): Client =>
    new Client({ agentId, agentName, transport, flushIntervalMs: 5, maxRetries: 0, backoffBaseMs: 1, backoffMaxMs: 2, ...extra });
}

/** A recorder writing to memory. */
export function memoryRecorder(options: Omit<CreateUndeniaOptions, "clientFactory"> = {}) {
  const transport = new MemoryTransport();
  const errors: string[] = [];
  const undenia = createUndenia({ onError: (m) => errors.push(m), ...options, clientFactory: memoryFactory(transport) });
  return { undenia, transport, errors };
}

/** Version of the installed `ai` package. */
export function aiVersion(): string {
  const require = createRequire(import.meta.url);
  let dir = dirname(require.resolve("ai"));
  for (;;) {
    try {
      const pkg = JSON.parse(readFileSync(join(dir, "package.json"), "utf8")) as { name?: string; version?: string };
      if (pkg.name === "ai" && pkg.version) return pkg.version;
    } catch {
      // keep going up
    }
    const parent = dirname(dir);
    if (parent === dir) throw new Error("ai not found");
    dir = parent;
  }
}

export const aiMajor = (): number => Number(aiVersion().split(".")[0]);

export interface FixtureCall {
  operation: "generate" | "stream";
  model: { provider: string; modelId: string };
  params: any;
  result?: any;
  parts?: any[];
  error?: { name: string; message: string; statusCode?: number };
}

export interface FixtureTool {
  tool: string;
  input: any;
  toolCallId: string;
  output?: any;
  error?: { name: string; message: string };
}

export interface FixtureFile {
  ai: string;
  provider: string;
  scenarios: Record<string, { calls: FixtureCall[]; tools: FixtureTool[] }>;
}

export const FIXTURE_DIR = join(here, "fixtures");

export function loadFixture(name: string): FixtureFile {
  return JSON.parse(readFileSync(join(FIXTURE_DIR, name), "utf8")) as FixtureFile;
}

/** Strings that must never appear in a declared event. */
export const MARKS = ["PROMPT-MARK", "SYSTEM-MARK", "RESULT-MARK", "BOOM-MARK", "ANSWER-MARK", "TOOL-ARG-MARK", "provider-key-TEST", "alice"];

export function sleep(ms: number): Promise<void> {
  return new Promise((r) => setTimeout(r, ms));
}

/** A ReadableStream of the given parts. */
export function streamOf(parts: unknown[], error?: unknown): ReadableStream<unknown> {
  let i = 0;
  return new ReadableStream({
    pull(controller) {
      if (i < parts.length) controller.enqueue(parts[i++]);
      else if (error !== undefined) controller.error(error);
      else controller.close();
    },
  });
}

export async function drain(stream: ReadableStream<unknown>): Promise<unknown[]> {
  const out: unknown[] = [];
  const reader = stream.getReader();
  for (;;) {
    const { done, value } = await reader.read();
    if (done) return out;
    out.push(value);
  }
}

function errorFrom(e: { name: string; message: string; statusCode?: number }): Error {
  const err = new Error(e.message) as Error & { statusCode?: number };
  err.name = e.name;
  if (e.statusCode !== undefined) err.statusCode = e.statusCode;
  return err;
}

/** Replay one recorded model call through a middleware. Resolves to what the caller got (or the error). */
export async function replayCall(mw: any, call: FixtureCall): Promise<{ result?: any; parts?: unknown[]; error?: unknown }> {
  const model = { specificationVersion: "v4", ...call.model };
  const doGenerate = () => (call.error ? Promise.reject(errorFrom(call.error)) : Promise.resolve(structuredClone(call.result)));
  const doStream = () => (call.error ? Promise.reject(errorFrom(call.error)) : Promise.resolve({ stream: streamOf(structuredClone(call.parts ?? [])) }));
  try {
    if (call.operation === "generate") return { result: await mw.wrapGenerate({ doGenerate, doStream, params: call.params, model }) };
    const r = await mw.wrapStream({ doGenerate, doStream, params: call.params, model });
    return { parts: await drain(r.stream) };
  } catch (error) {
    return { error };
  }
}

/** Replay one recorded tool execution through a wrapped tool set. */
export async function replayTool(wrap: (tools: Record<string, any>) => Record<string, any>, t: FixtureTool): Promise<{ output?: unknown; error?: unknown }> {
  const tools = wrap({
    [t.tool]: {
      description: "replayed",
      execute: () => (t.error ? Promise.reject(errorFrom(t.error)) : Promise.resolve(t.output)),
    },
  });
  try {
    return { output: await tools[t.tool].execute(t.input, { toolCallId: t.toolCallId, messages: [] }) };
  } catch (error) {
    return { error };
  }
}

/** Every string of at least `min` characters found in a value. */
export function stringsIn(value: unknown, min: number, out = new Set<string>()): Set<string> {
  if (typeof value === "string") {
    if (value.length >= min) out.add(value);
  } else if (Array.isArray(value)) {
    for (const v of value) stringsIn(v, min, out);
  } else if (value && typeof value === "object") {
    for (const v of Object.values(value)) stringsIn(v, min, out);
  }
  return out;
}
