// SPDX-License-Identifier: Apache-2.0
/**
 * Pure functions that turn OpenClaw hook payloads into declared events
 * (SPEC.md §6). Nothing here talks to the network or to OpenClaw, so the
 * mapping is tested on recorded payloads. See
 * design/0007-openclaw-connector.md for the rules.
 *
 * Only the members listed in the design document are copied. Prompts,
 * histories, answers, tool arguments, results and error messages are reduced
 * to their SHA-256 here, before the SDK's own `sanitizeData` runs.
 * @module
 */
import { contentSha256 } from "@undenia/sdk/node";

import type {
  AfterToolCallEvent,
  AgentContext,
  BeforeToolCallEvent,
  LlmInputEvent,
  LlmOutputEvent,
  ToolContext,
} from "./types.js";

/** One event to declare: a SPEC §6 kind and its `data` (before sanitizing). */
export interface DeclaredEvent {
  kind: "llm.request" | "llm.response" | "mcp.call" | "mcp.result";
  data: Record<string, unknown>;
}

/** The agent an event is declared for (`agent` of the envelope). */
export interface Agent {
  id: string;
  name: string;
}

/** `via` member: which tool declared the event. Never `source`, which the sensor and the gateway reserve. */
export interface Via {
  name: "openclaw";
  version?: string;
}

export const DEFAULT_AGENT_ID = "openclaw";
export const LOCAL_SERVER = "openclaw:local";
export const MAX_AGENT_ID_BYTES = 256;
export const MAX_AGENT_NAME_BYTES = 1024;
export const MAX_LABEL_BYTES = 256;
const MAX_CODE_BYTES = 32;
const MAX_DEPTH = 30;
const EMPTY = new Uint8Array(0);

/** Cut a string to at most `limit` UTF-8 bytes, on a character boundary. */
export function cut(value: string, limit: number): string {
  const bytes = Buffer.from(value, "utf8");
  if (bytes.length <= limit) return value;
  let end = limit;
  while (end > 0 && (bytes[end]! & 0xc0) === 0x80) end--;
  return bytes.subarray(0, end).toString("utf8");
}

function str(value: unknown): string | undefined {
  return typeof value === "string" && value.trim() ? value.trim() : undefined;
}

function label(value: unknown, limit = MAX_LABEL_BYTES): string | undefined {
  const s = str(value);
  return s === undefined ? undefined : cut(s, limit);
}

function count(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 ? Math.min(Math.trunc(value), Number.MAX_SAFE_INTEGER) : undefined;
}

function record(value: unknown): Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

function define(obj: Record<string, unknown>, key: string, value: unknown): void {
  Object.defineProperty(obj, key, { value, enumerable: true, writable: true, configurable: true });
}

/**
 * JSON form of a hook value, used only to hash it: `undefined`, functions and
 * symbols are left out of objects (`null` in arrays, like `JSON.stringify`),
 * non-finite numbers become `null`, dates their ISO string, maps and sets
 * arrays, class instances their own enumerable members, cycles
 * `"[circular]"`, and anything nested deeper than 30 levels `"[nested]"`.
 * Byte arrays are kept: the SDK hashes them as raw bytes.
 */
export function toHashable(value: unknown, depth = 0, seen: WeakSet<object> = new WeakSet()): unknown {
  if (value === null || typeof value === "string" || typeof value === "boolean" || typeof value === "bigint") return value;
  if (typeof value === "number") return Number.isFinite(value) ? value : null;
  if (value === undefined || typeof value === "function" || typeof value === "symbol") return undefined;
  if (value instanceof Uint8Array) return value;
  if (value instanceof ArrayBuffer) return new Uint8Array(value);
  if (ArrayBuffer.isView(value)) return new Uint8Array(value.buffer, value.byteOffset, value.byteLength);
  if (value instanceof Date) return Number.isNaN(value.getTime()) ? null : value.toISOString();
  const obj = value;
  if (seen.has(obj)) return "[circular]";
  if (depth >= MAX_DEPTH) return "[nested]";
  seen.add(obj);
  try {
    if (Array.isArray(obj)) return obj.map((v) => toHashable(v, depth + 1, seen) ?? null);
    if (obj instanceof Map) return [...obj.entries()].map(([k, v]) => [toHashable(k, depth + 2, seen) ?? null, toHashable(v, depth + 2, seen) ?? null]);
    if (obj instanceof Set) return [...obj.values()].map((v) => toHashable(v, depth + 1, seen) ?? null);
    const toJSON = (obj as { toJSON?: unknown }).toJSON;
    if (typeof toJSON === "function") {
      let json: unknown;
      try {
        json = (toJSON as () => unknown).call(obj);
      } catch {
        json = Object.prototype.toString.call(obj);
      }
      if (json !== obj) return toHashable(json, depth + 1, seen);
    }
    const out: Record<string, unknown> = {};
    for (const key of Object.keys(obj)) {
      let item: unknown;
      try {
        item = (obj as Record<string, unknown>)[key];
      } catch {
        item = "[unreadable]";
      }
      const v = toHashable(item, depth + 1, seen);
      if (v !== undefined) define(out, key, v);
    }
    return out;
  } finally {
    seen.delete(obj);
  }
}

/** base64url SHA-256 of the JCS form of a hook value; `undefined` hashes as empty bytes. */
export function hashValue(value: unknown): string {
  const v = toHashable(value);
  return contentSha256(v === undefined ? EMPTY : v);
}

/**
 * Agent declared for an event: the configured id, else the OpenClaw agent
 * id, else the session id, else `openclaw`. Cut to the SPEC limits.
 */
export function resolveAgent(ctx: { agentId?: unknown; sessionId?: unknown } | undefined, eventSessionId: unknown, override?: string): Agent {
  const id = str(override) ?? str(ctx?.agentId) ?? str(ctx?.sessionId) ?? str(eventSessionId) ?? DEFAULT_AGENT_ID;
  return { id: cut(id, MAX_AGENT_ID_BYTES), name: cut(id, MAX_AGENT_NAME_BYTES) };
}

/**
 * MCP server and tool of an OpenClaw tool name. OpenClaw exposes the tools of
 * a configured MCP server as `<server>__<tool>`; only names whose prefix is a
 * configured server count, everything else is `openclaw:local`.
 */
export function splitTool(toolName: unknown, mcpServers: ReadonlySet<string>): { server: string; tool: string } {
  const name = str(toolName) ?? "unknown";
  const at = name.indexOf("__");
  if (at > 0 && at + 2 < name.length) {
    const server = name.slice(0, at);
    if (mcpServers.has(server)) return { server: cut(server, MAX_LABEL_BYTES), tool: cut(name.slice(at + 2), MAX_LABEL_BYTES) };
  }
  return { server: LOCAL_SERVER, tool: cut(name, MAX_LABEL_BYTES) };
}

/** Names of the MCP servers configured in OpenClaw (`mcp.servers` of the host config). */
export function mcpServerNames(config: unknown): Set<string> {
  const servers = record(record(record(config).mcp).servers);
  return new Set(Object.keys(servers).filter((k) => k && k !== "__proto__"));
}

function common(via: Via, runId: unknown, sessionId: unknown, trigger: unknown): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  const run = label(runId);
  if (run) out.run_id = run;
  const session = label(sessionId);
  if (session) out.session_id = session;
  const why = label(trigger, 64);
  if (why) out.trigger = why;
  out.via = via.version ? { name: via.name, version: cut(via.version, 64) } : { name: via.name };
  return out;
}

/** `llm_input` → `llm.request`. `requestId` pairs it with the matching `llm.response`. */
export function llmRequest(event: LlmInputEvent, ctx: AgentContext | undefined, via: Via, requestId: string): DeclaredEvent {
  const data: Record<string, unknown> = {
    ...common(via, event.runId ?? ctx?.runId, event.sessionId ?? ctx?.sessionId, ctx?.trigger),
    provider: label(event.provider) ?? label(ctx?.modelProviderId) ?? "unknown",
    model: label(event.model) ?? label(ctx?.modelId) ?? "unknown",
    request_id: cut(requestId, MAX_LABEL_BYTES),
    body_sha256: hashValue({ systemPrompt: event.systemPrompt ?? null, prompt: event.prompt ?? null, historyMessages: event.historyMessages ?? [] }),
    tokens_in: 0,
    tokens_out: 0,
  };
  const images = count(event.imagesCount);
  if (images) data.images = images;
  if (Array.isArray(event.tools)) data.tools_offered = event.tools.length;
  return { kind: "llm.request", data };
}

/** `llm_output` → `llm.response`. A failed attempt carries `error` and `error_code`, never the message. */
export function llmResponse(event: LlmOutputEvent, ctx: AgentContext | undefined, via: Via, requestId: string, providerCalls = 0): DeclaredEvent {
  const last = record(event.lastAssistant);
  const usage = { ...record(last.usage), ...record(event.usage) };
  const data: Record<string, unknown> = {
    ...common(via, event.runId ?? ctx?.runId, event.sessionId ?? ctx?.sessionId, ctx?.trigger),
    provider: label(event.provider) ?? label(last.provider) ?? label(ctx?.modelProviderId) ?? "unknown",
    model: label(event.model) ?? label(last.model) ?? label(ctx?.modelId) ?? "unknown",
    request_id: cut(requestId, MAX_LABEL_BYTES),
    body_sha256: hashValue({ assistantTexts: event.assistantTexts ?? [], lastAssistant: event.lastAssistant ?? null }),
    tokens_in: count(usage.input) ?? 0,
    tokens_out: count(usage.output) ?? 0,
  };
  const cacheRead = count(usage.cacheRead);
  if (cacheRead) data.tokens_cache_read = cacheRead;
  const cacheWrite = count(usage.cacheWrite);
  if (cacheWrite) data.tokens_cache_write = cacheWrite;
  if (providerCalls > 0) data.provider_calls = providerCalls;
  const harness = label(event.harnessId, 64);
  if (harness) data.harness = harness;
  const stop = label(last.stopReason, 64);
  if (stop) data.stop_reason = stop;
  const responseId = label(last.responseId);
  if (responseId) data.response_id = responseId;
  if (stop === "error" || last.errorType !== undefined || last.errorCode !== undefined) {
    data.error = label(last.errorType, 64) ?? "model_error";
    const code = last.errorCode;
    if ((typeof code === "string" && code.trim()) || (typeof code === "number" && Number.isFinite(code))) {
      data.error_code = cut(String(code).trim(), MAX_CODE_BYTES);
    }
    data.tokens_out = 0;
  }
  return { kind: "llm.response", data };
}

function toolBase(
  event: BeforeToolCallEvent | AfterToolCallEvent,
  ctx: ToolContext | undefined,
  via: Via,
  mcpServers: ReadonlySet<string>,
  callId: string,
): Record<string, unknown> {
  const { server, tool } = splitTool(event.toolName ?? ctx?.toolName, mcpServers);
  const data: Record<string, unknown> = {
    ...common(via, event.runId ?? ctx?.runId, ctx?.sessionId, ctx?.trigger),
    server,
    tool,
    call_id: cut(callId, MAX_LABEL_BYTES),
  };
  const kind = label((event as BeforeToolCallEvent).toolKind ?? ctx?.toolKind, 64);
  if (kind) data.tool_kind = kind;
  return data;
}

/** `before_tool_call` → `mcp.call`. `args_sha256` hashes the parameters the model proposed. */
export function toolCall(event: BeforeToolCallEvent, ctx: ToolContext | undefined, via: Via, mcpServers: ReadonlySet<string>, callId: string): DeclaredEvent {
  return { kind: "mcp.call", data: { ...toolBase(event, ctx, via, mcpServers, callId), args_sha256: hashValue(event.params ?? {}) } };
}

/**
 * `after_tool_call` → `mcp.result`. `args_sha256` hashes the parameters that
 * ran (after any rewrite by another plugin), so comparing it with the
 * `mcp.call` shows a rewrite. The error message is hashed, never copied.
 */
export function toolResult(event: AfterToolCallEvent, ctx: ToolContext | undefined, via: Via, mcpServers: ReadonlySet<string>, callId: string): DeclaredEvent {
  const data: Record<string, unknown> = {
    ...toolBase(event, ctx, via, mcpServers, callId),
    args_sha256: hashValue(event.params ?? {}),
    result_sha256: hashValue(event.result),
  };
  if (event.result === undefined) data.result_missing = true;
  const duration = count(event.durationMs);
  if (duration !== undefined) data.duration_ms = duration;
  if (typeof event.error === "string" && event.error) {
    data.error = "tool_error";
    data.error_sha256 = hashValue(event.error);
  }
  return { kind: "mcp.result", data };
}

/** `mcp.result` declared when strict mode blocked the call because its `mcp.call` was not accepted. */
export function blockedResult(event: BeforeToolCallEvent, ctx: ToolContext | undefined, via: Via, mcpServers: ReadonlySet<string>, callId: string): DeclaredEvent {
  return {
    kind: "mcp.result",
    data: {
      ...toolBase(event, ctx, via, mcpServers, callId),
      args_sha256: hashValue(event.params ?? {}),
      result_sha256: hashValue(undefined),
      result_missing: true,
      error: "blocked_by_undenia_strict_mode",
    },
  };
}
