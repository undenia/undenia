// SPDX-License-Identifier: Apache-2.0
/**
 * Pure functions that turn what the Vercel AI SDK hands to a language model
 * middleware (call options, generate results, stream parts) and to a tool's
 * `execute` into the `data` of declared events. They read members by name
 * only, so the same code serves AI SDK 5 (`LanguageModelV2`), 6 (`V3`) and 7
 * (`V4`). See `design/0016-vercel-ai-sdk-connector.md`.
 *
 * Nothing here copies content: prompts, messages, responses, tool arguments
 * and results only ever leave as SHA-256 (`*_sha256`).
 * @module
 */
import { canonicalize, contentSha256, numberToString, sha256B64url } from "@undenia/sdk";

export const VIA_NAME = "ai-sdk";
export const DEFAULT_AGENT_ID = "ai-sdk";
export const LOCAL_SERVER = "ai-sdk:local";
export const MAX_AGENT_ID_BYTES = 256;
export const MAX_AGENT_NAME_BYTES = 1024;
export const MAX_LABEL_BYTES = 256;
/** Tool call ids listed in one `llm.response` at most. */
export const MAX_TOOL_CALL_IDS = 64;
/** Default limit of a streamed response kept in memory to hash it. */
export const DEFAULT_MAX_STREAM_BYTES = 32 * 1024 * 1024;

/** Unified finish reasons of the AI SDK; anything else is recorded as `other`. */
export const FINISH_REASONS: ReadonlySet<string> = new Set([
  "stop",
  "length",
  "content-filter",
  "tool-calls",
  "error",
  "interrupted",
  "other",
  "unknown",
]);

const EMPTY = new Uint8Array(0);
/** Deeper content is replaced by a marker before hashing (JCS accepts 64 levels). */
const MAX_HASH_DEPTH = 60;
const ERROR_NAME = /^[A-Za-z_$][\w$.]{0,63}$/;

export type Bag = Record<string, unknown>;

/** One event to declare: a SPEC §6 kind and its `data` (before the SDK sanitizes it). */
export interface DeclaredEvent {
  kind: string;
  data: Bag;
}

/** Cut a string to at most `limit` UTF-8 bytes without splitting a character. */
export function cut(value: string, limit: number): string {
  const bytes = new TextEncoder().encode(value);
  if (bytes.length <= limit) return value;
  let end = limit;
  while (end > 0 && (bytes[end]! & 0xc0) === 0x80) end--;
  return new TextDecoder().decode(bytes.subarray(0, end));
}

export function str(value: unknown): string | undefined {
  return typeof value === "string" && value.trim() ? value.trim() : undefined;
}

export function bag(value: unknown): Bag {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Bag) : {};
}

function count(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) && value > 0 ? Math.floor(value) : 0;
}

function define(out: Bag, key: string, value: unknown): void {
  Object.defineProperty(out, key, { value, enumerable: true, writable: true, configurable: true });
}

/**
 * JSON form of call content, used only to hash it: functions and `undefined`
 * are dropped, bytes become their SHA-256, URLs and dates their string form,
 * class instances their own enumerable members.
 */
export function toJsonable(value: unknown, depth = 0): unknown {
  if (depth > MAX_HASH_DEPTH) return "<nested too deeply>";
  if (value === null || value === undefined) return null;
  if (typeof value === "string" || typeof value === "boolean") return value;
  // SPEC §3: floats (and integers outside ±(2^53-1)) are carried as RFC 8785 number strings.
  if (typeof value === "number") return Number.isSafeInteger(value) ? value : Number.isFinite(value) ? numberToString(value) : String(value);
  if (typeof value === "bigint") return value.toString();
  if (value instanceof Uint8Array) return contentSha256(value);
  if (value instanceof ArrayBuffer) return contentSha256(new Uint8Array(value));
  if (value instanceof URL) return value.href;
  if (value instanceof Date) return Number.isNaN(value.getTime()) ? null : value.toISOString();
  if (Array.isArray(value)) return value.map((v) => toJsonable(v, depth + 1));
  if (typeof value === "object") {
    const out: Bag = {};
    for (const [k, v] of Object.entries(value)) {
      if (v === undefined || typeof v === "function") continue;
      define(out, k, toJsonable(v, depth + 1));
    }
    return out;
  }
  return typeof value === "symbol" ? value.toString() : `[${typeof value}]`;
}

/**
 * SHA-256 of content: a string as UTF-8, anything else as JCS of its JSON
 * form (the same bytes as the SDK's `contentSha256` for plain data, without
 * its nesting limit of 32); absent content as empty bytes.
 */
export function contentHash(value: unknown): string {
  if (value === null || value === undefined) return contentSha256(EMPTY);
  if (typeof value === "string") return contentSha256(value);
  return sha256B64url(canonicalize(toJsonable(value)));
}

/**
 * What is hashed of a model call's options: everything the model receives
 * (prompt, tools, tool choice, settings, response format, provider options)
 * except the abort signal and the per-call HTTP headers.
 */
export function requestBody(params: unknown): Bag {
  const out: Bag = {};
  for (const [k, v] of Object.entries(bag(params))) {
    if (k === "abortSignal" || k === "headers") continue;
    define(out, k, v);
  }
  return out;
}

/** A content part without its `providerMetadata` (absent from streamed parts in some providers). */
export function stripPart(part: unknown): Bag {
  const out: Bag = {};
  for (const [k, v] of Object.entries(bag(part))) {
    if (k === "providerMetadata" || v === undefined) continue;
    define(out, k, v);
  }
  return out;
}

/** The response content of a generate result, in the form that is hashed. */
export function generateContent(result: unknown): Bag[] {
  const content = bag(result).content;
  return Array.isArray(content) ? content.map(stripPart) : [];
}

/** Token count from an AI SDK 5 number or an AI SDK 6+ `{ total }` object. */
export function tokenCount(value: unknown): number {
  return typeof value === "number" ? count(value) : count(bag(value).total);
}

export function usageTokens(usage: unknown): { tokensIn: number; tokensOut: number } {
  const u = bag(usage);
  return { tokensIn: tokenCount(u.inputTokens), tokensOut: tokenCount(u.outputTokens) };
}

/** Unified finish reason from an AI SDK 5 string or an AI SDK 6+ `{ unified, raw }` object. */
export function finishReason(value: unknown): string | undefined {
  const reason = typeof value === "string" ? value : bag(value).unified;
  if (typeof reason !== "string" || !reason) return undefined;
  return FINISH_REASONS.has(reason) ? reason : "other";
}

/** Ids of the tool calls a response asks for: they are the `call_id` of the matching `mcp.call`. */
export function toolCallIds(content: readonly Bag[]): string[] {
  const ids: string[] = [];
  for (const part of content) {
    if (part.type !== "tool-call") continue;
    const id = str(part.toolCallId);
    if (id && ids.length < MAX_TOOL_CALL_IDS) ids.push(cut(id, MAX_LABEL_BYTES));
  }
  return ids;
}

/**
 * What is recorded of an error: its class name (never its message, which can
 * quote the prompt or the tool's input), the SHA-256 of its message, and the
 * HTTP status of a provider error.
 */
export function errorFields(error: unknown): Bag {
  const e = bag(error);
  const name = typeof e.name === "string" && ERROR_NAME.test(e.name) ? e.name : "Error";
  const out: Bag = { error: name };
  const message = typeof e.message === "string" ? e.message : typeof error === "string" ? error : undefined;
  if (message !== undefined) out.error_message_sha256 = contentSha256(message);
  const status = e.statusCode;
  if (typeof status === "number" && Number.isInteger(status) && status >= 100 && status <= 599) out.status_code = status;
  return out;
}

/** Facts about a model call that do not depend on its result. */
export interface CallInfo {
  provider: string;
  model: string;
  requestId: string;
  stream: boolean;
  aiVersion?: string | undefined;
}

export function via(aiVersion: string | undefined): Bag {
  // Not `source`: the sensor and the gateway reserve that member.
  const out: Bag = { name: VIA_NAME };
  if (aiVersion) out.version = cut(aiVersion, 64);
  return out;
}

/** Provider and model id of a language model (`model.provider`, `model.modelId`). */
export function modelLabels(model: unknown): { provider: string; model: string } {
  const m = bag(model);
  return {
    provider: cut(str(m.provider) ?? "unknown", MAX_LABEL_BYTES),
    model: cut(str(m.modelId) ?? "unknown", MAX_LABEL_BYTES),
  };
}

/** `llm.request`, built before the model is called. */
export function llmRequest(info: CallInfo, params: unknown): DeclaredEvent {
  return {
    kind: "llm.request",
    data: {
      provider: info.provider,
      model: info.model,
      request_id: info.requestId,
      body_sha256: contentHash(requestBody(params)),
      tokens_in: 0,
      tokens_out: 0,
      stream: info.stream,
      via: via(info.aiVersion),
    },
  };
}

/** What the middleware learned once the model answered (or failed). */
export interface Outcome {
  /** Response content (generate result, or the assembled stream); null when unknown. */
  content: Bag[] | null;
  usage?: unknown;
  finishReason?: unknown;
  response?: unknown;
  error?: unknown;
  /** The stream was cancelled by its reader before it finished. */
  aborted?: boolean;
  /** The streamed content went over the memory limit and was not hashed. */
  tooLarge?: boolean;
  durationMs?: number;
}

/** `llm.response`, built when the call ends. */
export function llmResponse(info: CallInfo, o: Outcome): DeclaredEvent {
  const { tokensIn, tokensOut } = usageTokens(o.usage);
  const failed = o.error !== undefined;
  const data: Bag = {
    provider: info.provider,
    model: info.model,
    request_id: info.requestId,
    body_sha256: contentHash(o.content && !o.tooLarge ? o.content : null),
    tokens_in: tokensIn,
    tokens_out: tokensOut,
    stream: info.stream,
    via: via(info.aiVersion),
  };
  const response = bag(o.response);
  const responseId = str(response.id);
  const responseModel = str(response.modelId);
  if (responseId) data.response_id = cut(responseId, MAX_LABEL_BYTES);
  if (responseModel) data.response_model = cut(responseModel, MAX_LABEL_BYTES);
  const reason = finishReason(o.finishReason);
  if (reason) data.finish_reason = reason;
  if (o.content) {
    const ids = toolCallIds(o.content);
    if (ids.length) data.tool_call_ids = ids;
  }
  if (o.tooLarge) data.response_too_large = true;
  if (o.aborted) data.aborted = true;
  if (o.durationMs !== undefined) data.duration_ms = Math.max(0, Math.round(o.durationMs));
  if (failed) Object.assign(data, errorFields(o.error));
  return { kind: "llm.response", data };
}

/**
 * Collects stream parts into the content array of the equivalent generate
 * result (text and reasoning deltas joined per id, other parts kept whole),
 * so a streamed and a generated answer with the same content hash the same.
 * Memory is bounded by `maxBytes`; past it, content is no longer kept.
 */
export class StreamAssembler {
  readonly content: Bag[] = [];
  usage: unknown;
  finishReason: unknown;
  response: Bag = {};
  streamError: unknown;
  tooLarge = false;
  private readonly open = new Map<string, Bag>();
  private bytes = 0;

  constructor(private readonly maxBytes = DEFAULT_MAX_STREAM_BYTES) {}

  push(chunk: unknown): void {
    const part = bag(chunk);
    const type = part.type;
    switch (type) {
      case "text-start":
      case "reasoning-start":
        this.textPart(type === "text-start" ? "text" : "reasoning", part.id);
        return;
      case "text-delta":
      case "reasoning-delta": {
        const kind = type === "text-delta" ? "text" : "reasoning";
        // AI SDK 5 betas used `textDelta`; current releases use `delta`.
        const delta = typeof part.delta === "string" ? part.delta : typeof part.textDelta === "string" ? part.textDelta : "";
        if (!this.grow(delta.length)) return;
        const target = this.open.get(`${kind}:${String(part.id)}`) ?? this.textPart(kind, part.id);
        if (target) target.text = `${target.text as string}${delta}`;
        return;
      }
      case "text-end":
      case "reasoning-end":
        this.open.delete(`${type === "text-end" ? "text" : "reasoning"}:${String(part.id)}`);
        return;
      case "tool-input-start":
      case "tool-input-delta":
      case "tool-input-end":
      case "stream-start":
      case "raw":
      case "ping":
        // Tool input deltas are repeated whole in the `tool-call` part.
        return;
      case "response-metadata":
        for (const key of ["id", "modelId"]) if (typeof part[key] === "string") this.response[key] = part[key];
        return;
      case "finish":
        this.usage = part.usage;
        this.finishReason = part.finishReason;
        return;
      case "error":
        this.streamError = part.error ?? "stream error";
        return;
      default: {
        if (typeof type !== "string") return;
        const kept = stripPart(part);
        const data = kept.data;
        if (!this.grow(typeof data === "string" ? data.length : data instanceof Uint8Array ? data.length : 256)) return;
        this.content.push(kept);
      }
    }
  }

  private textPart(kind: string, id: unknown): Bag | undefined {
    const key = `${kind}:${String(id)}`;
    const existing = this.open.get(key);
    if (existing) return existing;
    if (this.tooLarge) return undefined;
    const part: Bag = { type: kind, text: "" };
    this.content.push(part);
    this.open.set(key, part);
    return part;
  }

  private grow(n: number): boolean {
    if (this.tooLarge) return false;
    this.bytes += n;
    if (this.bytes > this.maxBytes) {
      this.tooLarge = true;
      this.content.length = 0;
      this.open.clear();
      return false;
    }
    return true;
  }
}

/** Facts about one tool execution. */
export interface ToolInfo {
  server: string;
  tool: string;
  callId: string;
  aiVersion?: string | undefined;
}

/** `mcp.call`, built before the tool runs. */
export function mcpCall(info: ToolInfo, input: unknown): DeclaredEvent {
  return {
    kind: "mcp.call",
    data: {
      server: info.server,
      tool: info.tool,
      call_id: info.callId,
      args_sha256: contentHash(input),
      via: via(info.aiVersion),
    },
  };
}

/** `mcp.result`, built when the tool returns, throws, or its output stream ends. */
export function mcpResult(
  info: ToolInfo,
  input: unknown,
  o: { output?: unknown; error?: unknown; preliminary?: number; aborted?: boolean; durationMs?: number },
): DeclaredEvent {
  const failed = o.error !== undefined;
  const data: Bag = {
    server: info.server,
    tool: info.tool,
    call_id: info.callId,
    args_sha256: contentHash(input),
    result_sha256: contentHash(failed ? null : o.output),
    via: via(info.aiVersion),
  };
  if (o.preliminary) data.preliminary_results = o.preliminary;
  if (o.aborted) data.aborted = true;
  if (o.durationMs !== undefined) data.duration_ms = Math.max(0, Math.round(o.durationMs));
  if (failed) Object.assign(data, errorFields(o.error));
  return { kind: "mcp.result", data };
}
