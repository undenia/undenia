// SPDX-License-Identifier: Apache-2.0
import { mkdtempSync, readdirSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { Client, type Transport } from "@undenia/sdk";

import type { ClientFactory } from "../src/hook.js";

const here = dirname(fileURLToPath(import.meta.url));

export interface Declared {
  kind: string;
  agent: { id: string; name: string };
  data: Record<string, any>;
}

/** A transport that keeps what it is given. */
export class MemoryTransport implements Transport {
  readonly raw: string[] = [];
  fail: Error | null = null;
  delayMs = 0;
  calls = 0;
  send(batch: Uint8Array[]): Promise<void> {
    this.calls++;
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

/** A client factory over a memory transport, with the hook's own timing. */
export function memoryFactory(transport: MemoryTransport): ClientFactory {
  return (config) =>
    new Client({
      agentId: config.agentId,
      agentName: config.agentName,
      transport,
      maxRetries: 1,
      flushIntervalMs: 10,
      backoffBaseMs: 5,
      backoffMaxMs: 10,
    });
}

export interface Fixture {
  cline_version: string;
  flavor: "sdk" | "legacy";
  scenarios: Record<string, Record<string, any>[]>;
}

export const FIXTURE_DIR = join(here, "fixtures");

export function fixtures(): Fixture[] {
  return readdirSync(FIXTURE_DIR)
    .filter((f) => f.endsWith(".json"))
    .sort()
    .map((f) => JSON.parse(readFileSync(join(FIXTURE_DIR, f), "utf8")) as Fixture);
}

export function fixture(version: string): Fixture {
  return JSON.parse(readFileSync(join(FIXTURE_DIR, `cline-${version}.json`), "utf8")) as Fixture;
}

export function tempDir(prefix = "undenia-cline-test-"): string {
  return mkdtempSync(join(tmpdir(), prefix));
}

/** An SDK (Cline CLI 3.x) post payload. */
export function sdkPost(over: Record<string, any> = {}): Record<string, any> {
  return {
    clineVersion: "",
    hookName: "tool_result",
    timestamp: "2026-12-23T00:00:00.000Z",
    taskId: "conv_1",
    sessionContext: { rootSessionId: "root_1" },
    workspaceRoots: ["/home/user/project"],
    userId: "alice",
    agent_id: "agent_1",
    parent_agent_id: null,
    iteration: 1,
    tool_result: {
      id: "call_0",
      name: "run_commands",
      input: { commands: ["echo hi"] },
      output: [{ query: "echo hi", result: "hi\n", success: true }],
      durationMs: 7,
      startedAt: "2026-12-23T00:00:00.000Z",
      endedAt: "2026-12-23T00:00:00.007Z",
    },
    postToolUse: { toolName: "run_commands", parameters: { commands: '["echo hi"]' }, result: "[]", success: true, executionTimeMs: 7 },
    ...over,
  };
}

/** An SDK pre payload. */
export function sdkPre(over: Record<string, any> = {}): Record<string, any> {
  return {
    clineVersion: "",
    hookName: "tool_call",
    timestamp: "2026-12-23T00:00:00.000Z",
    taskId: "conv_1",
    workspaceRoots: ["/home/user/project"],
    userId: "alice",
    agent_id: "agent_1",
    parent_agent_id: "agent_0",
    iteration: 1,
    tool_call: { id: "call_0", name: "run_commands", input: { commands: ["echo hi"] } },
    preToolUse: { toolName: "run_commands", parameters: { commands: '["echo hi"]' } },
    ...over,
  };
}

/** A legacy (Cline for VS Code, Cline CLI 2.x) payload. */
export function legacy(hook: "PreToolUse" | "PostToolUse", over: Record<string, any> = {}): Record<string, any> {
  const base: Record<string, any> = {
    clineVersion: "3.82.0",
    hookName: hook,
    timestamp: "1797983904076",
    taskId: "1797983901418",
    workspaceRoots: ["/home/user/project"],
    userId: "machine-id-hash",
    model: { provider: "openai", slug: "fake-model" },
  };
  if (hook === "PreToolUse") base.preToolUse = { toolName: "execute_command", parameters: { command: "echo hi", requires_approval: "false" } };
  else
    base.postToolUse = {
      toolName: "execute_command",
      parameters: { command: "echo hi", requires_approval: "false" },
      result: "Command executed successfully (exit code 0).\nOutput:\nhi",
      success: true,
      executionTimeMs: 484,
    };
  return { ...base, ...over };
}
