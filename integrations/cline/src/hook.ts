// SPDX-License-Identifier: Apache-2.0
/**
 * The command Cline runs for `PreToolUse` and `PostToolUse`.
 *
 * Cline writes the payload as JSON on stdin and **waits** for the command
 * (30 s in Cline for VS Code, 120 s in Cline CLI 3.x), then reads a JSON
 * control object on stdout: `{"cancel": true}` stops the task. This command
 * declares the events of {@link buildEvents} within a bounded time and always
 * prints `{"cancel":false}` and exits 0, except in strict mode when a `pre`
 * call is not accepted in time (then it prints `cancel: true`, by design).
 * Failures are written, without content, to a small log and counted; the
 * count is declared with the next events that get through (`connector_dropped`).
 * @module
 */
import { randomUUID } from "node:crypto";
import { appendFileSync, closeSync, fstatSync, ftruncateSync, mkdirSync, openSync, readFileSync, renameSync, rmSync, writeFileSync, writeSync } from "node:fs";
import { dirname, join } from "node:path";

import type { Client } from "@undenia/sdk";
import { createClient } from "@undenia/sdk/node";

import { defaultStateDir, type Env, type HookConfig, loadConfig, resolveToken, DEFAULT_CONFIG } from "./config.js";
import { buildEvents, type DeclaredEvent, type PendingCalls, toolFacts } from "./mapping.js";

export const ALLOW = '{"cancel":false}';
export const LOG_FILE = "cline-hooks.log";
export const DROPPED_FILE = "cline-hooks.dropped";
export const PENDING_FILE = "cline-hooks.pending.json";
const MAX_LOG_BYTES = 1024 * 1024;
const MAX_PAYLOAD_BYTES = 256 * 1024 * 1024;
const MAX_PENDING = 256;

export type ClientFactory = (config: HookConfig, env: Env) => Client;

/** What one run did (the process only prints the control line). */
export interface HookOutcome {
  declared: number;
  sent: number;
  dropped: number;
  error?: string;
  /** The control object printed on stdout. */
  output: string;
}

export interface RunHookOptions {
  /** The payload bytes, as read from stdin; null when larger than the limit. */
  input: Buffer | string | null;
  /** Path of `cline-hooks.json`; defaults are used when undefined. */
  configPath?: string | undefined;
  env?: Env;
  clientFactory?: ClientFactory;
}

export const defaultClient: ClientFactory = (config, env) => {
  const endpoint = env.UNDENIA_ENDPOINT?.trim() || config.endpoint;
  return createClient({
    agentId: env.UNDENIA_CLINE_AGENT_ID?.trim() || config.agentId,
    agentName: config.agentName,
    ...(endpoint ? { endpoint } : {}),
    token: resolveToken(config, env) ?? "",
    timeoutMs: config.timeoutMs,
    maxRetries: 1,
    flushIntervalMs: 10,
    backoffBaseMs: 50,
    backoffMaxMs: 200,
  });
};

function errorName(e: unknown): string {
  return e instanceof Error ? e.name : typeof e;
}

/** Append one JSON line (no content); rotate to `.1` past 1 MiB. Never throws. */
export function writeLog(path: string, record: Record<string, unknown>): void {
  try {
    mkdirSync(dirname(path), { recursive: true, mode: 0o700 });
    const fd = openSync(path, "a+", 0o600);
    try {
      if (fstatSync(fd).size > MAX_LOG_BYTES) {
        // Rotate through the open file: the previous log goes to `.1`, then this one starts again.
        writeFileSync(`${path}.1`, readFileSync(fd), { mode: 0o600 });
        ftruncateSync(fd, 0);
      }
      writeSync(fd, `${JSON.stringify({ time: new Date().toISOString(), ...record })}\n`);
    } finally {
      closeSync(fd);
    }
  } catch {
    // a log failure must not break Cline
  }
}

/** Add to the count of events that could not be sent (one line per loss). Never throws. */
export function addDropped(path: string, count: number): void {
  if (count <= 0) return;
  try {
    mkdirSync(dirname(path), { recursive: true, mode: 0o700 });
    appendFileSync(path, `${count}\n`, { mode: 0o600 });
  } catch {
    // best effort
  }
}

/** Read and reset the count (the file is renamed first, so concurrent hooks do not count twice). */
export function takeDropped(path: string): number {
  const taken = `${path}.${randomUUID()}`;
  try {
    renameSync(path, taken);
  } catch {
    return 0;
  }
  try {
    return readFileSync(taken, "utf8")
      .split("\n")
      .map((l) => Number.parseInt(l, 10))
      .filter((n) => Number.isSafeInteger(n) && n > 0)
      .reduce((a, b) => a + b, 0);
  } catch {
    return 0;
  } finally {
    rmSync(taken, { force: true });
  }
}

/** Pending legacy calls in a small JSON file (Cline for VS Code runs tools one at a time). */
export class FilePendingCalls implements PendingCalls {
  constructor(private readonly path: string) {}
  private read(): [string, string][] {
    try {
      const data: unknown = JSON.parse(readFileSync(this.path, "utf8"));
      return Array.isArray(data) ? data.filter((e): e is [string, string] => Array.isArray(e) && typeof e[0] === "string" && typeof e[1] === "string") : [];
    } catch {
      return [];
    }
  }
  private write(entries: [string, string][]): void {
    try {
      mkdirSync(dirname(this.path), { recursive: true, mode: 0o700 });
      const tmp = `${this.path}.${randomUUID()}`;
      writeFileSync(tmp, JSON.stringify(entries.slice(-MAX_PENDING)), { mode: 0o600 });
      renameSync(tmp, this.path);
    } catch {
      // best effort: the result then gets a fresh derived id
    }
  }
  put(key: string, callId: string): void {
    this.write([...this.read(), [key, callId]]);
  }
  take(key: string): string | undefined {
    const entries = this.read();
    const at = entries.findIndex((e) => e[0] === key);
    if (at < 0) return undefined;
    const [entry] = entries.splice(at, 1);
    this.write(entries);
    return entry?.[1];
  }
}

function short(payload: unknown): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  if (payload !== null && typeof payload === "object") {
    const p = payload as Record<string, unknown>;
    if (typeof p.hookName === "string") out.hook = p.hookName.slice(0, 64);
    const facts = toolFacts(payload);
    if (facts) out.tool = facts.toolName.slice(0, 128);
  }
  return out;
}

function cancelLine(): string {
  return JSON.stringify({
    cancel: true,
    errorMessage: "Undenia strict mode: the tool call could not be recorded, so the task was stopped.",
  });
}

/** Handle one hook invocation. Never throws. */
export async function runHook(options: RunHookOptions): Promise<HookOutcome> {
  const env = options.env ?? process.env;
  const outcome: HookOutcome = { declared: 0, sent: 0, dropped: 0, output: ALLOW };
  let stateDir = defaultStateDir(env);
  let payload: unknown;
  let config: HookConfig = DEFAULT_CONFIG;
  try {
    if (options.configPath) config = loadConfig(options.configPath);
    if (config.stateDir) stateDir = config.stateDir;
    const raw = typeof options.input === "string" ? Buffer.from(options.input, "utf8") : options.input;
    if (raw === null || raw.length > MAX_PAYLOAD_BYTES) throw new RangeError("payload larger than 256 MiB");
    payload = JSON.parse(raw.toString("utf8"));
    const events = buildEvents(payload, {
      mode: config.mode,
      clineVersion: config.clineVersion,
      skipServers: config.skipServers,
      unique: randomUUID(),
      pending: new FilePendingCalls(join(stateDir, PENDING_FILE)),
    });
    if (events.length === 0) return outcome;
    const strictPre = config.strict && events.length === 1 && events[0]!.kind === "mcp.call";
    await send(events, config, env, stateDir, outcome, options.clientFactory ?? defaultClient, strictPre);
  } catch (e) {
    outcome.error = errorName(e);
    outcome.dropped = Math.max(outcome.dropped, outcome.declared - outcome.sent);
    if (config.strict && toolFacts(payload)?.phase === "pre") outcome.output = cancelLine();
    writeLog(join(stateDir, LOG_FILE), { ...short(payload), error: outcome.error });
  }
  return outcome;
}

async function send(
  events: DeclaredEvent[],
  config: HookConfig,
  env: Env,
  stateDir: string,
  outcome: HookOutcome,
  factory: ClientFactory,
  strictPre: boolean,
): Promise<void> {
  const droppedFile = join(stateDir, DROPPED_FILE);
  const earlier = takeDropped(droppedFile);
  outcome.declared = events.length;
  let client: Client | undefined;
  try {
    client = factory(config, env);
    if (strictPre) {
      const data = { ...events[0]!.data, ...(earlier ? { connector_dropped: earlier } : {}) };
      try {
        await client.sendNow(events[0]!.kind, data, { timeoutMs: config.timeoutMs });
        outcome.sent = 1;
      } catch (e) {
        outcome.error = errorName(e);
        outcome.output = cancelLine();
      }
    } else {
      for (const event of events) {
        client.emit(event.kind, earlier ? { ...event.data, connector_dropped: earlier } : event.data);
      }
      await client.close(config.timeoutMs * 2 + 500);
      const stats = client.stats;
      outcome.sent = Math.min(stats.sent, events.length);
      if (outcome.sent < events.length) outcome.error = stats.lastError ?? "not sent";
    }
  } catch (e) {
    addDropped(droppedFile, (outcome.sent ? 0 : earlier) + events.length - outcome.sent);
    throw e;
  } finally {
    if (strictPre && client) await client.close(100).catch(() => undefined);
  }
  outcome.dropped = events.length - outcome.sent;
  if (outcome.dropped) {
    addDropped(droppedFile, (outcome.sent ? 0 : earlier) + outcome.dropped);
    writeLog(join(stateDir, LOG_FILE), {
      hook: events[0]!.data.cline_hook,
      tool: events[0]!.data.tool,
      error: outcome.error ?? "not sent",
      dropped: outcome.dropped,
      ...(strictPre ? { strict: "cancelled" } : {}),
    });
  }
}

/** Read stdin fully; null past the size limit (the rest is drained so Cline's writer is not blocked). */
export async function readStdin(stream: NodeJS.ReadableStream = process.stdin, limit = MAX_PAYLOAD_BYTES): Promise<Buffer | null> {
  const chunks: Buffer[] = [];
  let size = 0;
  for await (const chunk of stream) {
    const b = typeof chunk === "string" ? Buffer.from(chunk) : chunk;
    size += b.length;
    if (size <= limit) chunks.push(b);
  }
  return size > limit ? null : Buffer.concat(chunks);
}
