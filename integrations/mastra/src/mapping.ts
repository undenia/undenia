// SPDX-License-Identifier: Apache-2.0
/**
 * Pure functions that turn finished Mastra spans into declared events. They
 * read span members by name only (no runtime import of Mastra), so they work
 * on every supported Mastra release and can be tested on recorded spans.
 * See `design/0019-mastra-connector.md`.
 * @module
 */
import { contentSha256 } from "@undenia/sdk";

export const DEFAULT_AGENT_ID = "mastra";
/** `server` of a tool that runs in the process (a Mastra `createTool` tool). */
export const LOCAL_SERVER = "mastra:local";
/** `server` of a tool the model provider runs on its side (web search, code execution). */
export const PROVIDER_SERVER = "mastra:provider";
export const MAX_AGENT_ID_BYTES = 256;
export const MAX_AGENT_NAME_BYTES = 1024;
export const MAX_LABEL_BYTES = 256;

const EMPTY = new Uint8Array(0);
/** An error class name or a Mastra error id/domain/category: never user content. */
const IDENTIFIER = /^[A-Za-z_$][A-Za-z0-9_$.-]{0,63}$/;

/** Span types (Mastra `SpanType` values) that the mapping reads. */
export const SpanTypes = {
  AGENT_RUN: "agent_run",
  MODEL_GENERATION: "model_generation",
  MODEL_STEP: "model_step",
  MODEL_INFERENCE: "model_inference",
  TOOL_CALL: "tool_call",
  MCP_TOOL_CALL: "mcp_tool_call",
  PROVIDER_TOOL_CALL: "provider_tool_call",
  WORKFLOW_RUN: "workflow_run",
  WORKFLOW_STEP: "workflow_step",
} as const;

/**
 * The members of a Mastra exported span that the connector reads (a subset of
 * `ExportedSpan` from `@mastra/core/observability`, kept structural so the
 * package does not depend on one Mastra release).
 */
export interface MastraSpan {
  id: string;
  traceId: string;
  name?: string;
  type: string;
  entityType?: string;
  entityId?: string;
  entityName?: string;
  parentSpanId?: string;
  startTime?: Date | string;
  endTime?: Date | string;
  attributes?: object;
  input?: unknown;
  output?: unknown;
  errorInfo?: { message?: unknown; id?: unknown; name?: unknown; domain?: unknown; category?: unknown } | null;
  isEvent?: boolean;
  parentEntityType?: string;
  parentEntityId?: string;
  parentEntityName?: string;
}

/** One event to declare: a SPEC §6 kind and its `data` (before sanitizing). */
export interface DeclaredEvent {
  kind: string;
  data: Record<string, unknown>;
}

/** What the exporter knows about a span beyond the span itself (from its ancestors). */
export interface SpanContext {
  parentId?: string | null;
  /** Model and provider of the enclosing `model_generation` (Mastra 1.0 leaves them off steps). */
  model?: string | null;
  provider?: string | null;
  /** Whether the enclosing generation streamed (Mastra 1.0 leaves it off steps). */
  streaming?: boolean | null;
  workflow?: string | null;
  step?: string | null;
  mastraVersion?: string | null;
}

type Bag = Record<string, unknown>;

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

/** JSON form of span content, used only to hash it (dates become ISO strings, class instances plain data). */
export function toJsonable(value: unknown, depth = 0): unknown {
  if (depth > 48) return "<nested too deeply>";
  if (value === null || value === undefined) return null;
  if (typeof value === "string" || typeof value === "boolean") return value;
  if (typeof value === "number") return Number.isFinite(value) ? value : String(value);
  if (typeof value === "bigint") return value.toString();
  if (value instanceof Date) return Number.isNaN(value.getTime()) ? null : value.toISOString();
  if (value instanceof Uint8Array) return contentSha256(value);
  if (value instanceof URL) return value.href;
  if (Array.isArray(value)) return value.map((v) => toJsonable(v, depth + 1));
  if (typeof value === "object") {
    const out: Bag = {};
    for (const [k, v] of Object.entries(value)) {
      if (v === undefined || typeof v === "function") continue;
      Object.defineProperty(out, k, { value: toJsonable(v, depth + 1), enumerable: true, writable: true, configurable: true });
    }
    return out;
  }
  return typeof value === "symbol" ? value.toString() : `[${typeof value}]`;
}

/** SHA-256 of content: a string as UTF-8, anything else as JCS of its JSON form; absent content as empty bytes. */
export function contentHash(value: unknown): string {
  if (value === null || value === undefined) return contentSha256(EMPTY);
  if (typeof value === "string") return contentSha256(value);
  return contentSha256(toJsonable(value));
}

/** SPEC §3 time (nanoseconds, UTC) from a Date or an ISO 8601 string, or undefined. */
export function specTime(value: unknown): string | undefined {
  let text: string | undefined;
  if (value instanceof Date) text = Number.isNaN(value.getTime()) ? undefined : value.toISOString();
  else text = str(value);
  if (!text) return undefined;
  const m = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2})?$/.exec(text);
  if (!m) return undefined;
  const millis = Date.parse(`${m[1]!}T${m[2]!}${m[4] ?? "Z"}`);
  if (Number.isNaN(millis)) return undefined;
  const base = new Date(millis).toISOString().slice(0, 19);
  return `${base}.${(m[3] ?? "").padEnd(9, "0")}Z`;
}

/** Host (and port) of the model endpoint, from the span's `serverAddress`/`serverPort`. */
export function apiHost(address: unknown, port: unknown): string | undefined {
  const host = str(address);
  if (!host || !/^[A-Za-z0-9.:[\]-]+$/.test(host)) return undefined;
  return typeof port === "number" && Number.isInteger(port) && port > 0 ? `${host}:${port}` : host;
}

/**
 * Safe error fields of a failed span. Mastra copies the thrown error's message
 * into `errorInfo.message`, and a tool's message may quote its arguments, so
 * the message is never recorded: only the error class name and Mastra's own
 * error id, domain and category, when they look like identifiers.
 */
export function errorFields(span: MastraSpan): Bag {
  const info = span.errorInfo;
  const attrs = bag(span.attributes);
  const finishedOnError = attrs.finishReason === "error";
  const toolFailed = attrs.success === false;
  if (!info && !finishedOnError && !toolFailed) return {};
  const out: Bag = { error: "error" };
  if (info) {
    const name = str(info.name);
    if (name && IDENTIFIER.test(name)) out.error = name;
    for (const [key, field] of [
      ["error_id", info.id],
      ["error_domain", info.domain],
      ["error_category", info.category],
    ] as const) {
      const value = str(field);
      if (value && IDENTIFIER.test(value)) out[key] = value;
    }
  }
  return out;
}

/** Content Mastra withheld: `hideInput` / `hideOutput` leave it undefined. */
function absent(value: unknown): boolean {
  return value === undefined || value === null || value === "";
}

/** Members shared by every event of a span: links, times, workflow position and `via`. */
export function commonFields(span: MastraSpan, ctx: SpanContext): Bag {
  const extra: Bag = {
    trace_id: cut(span.traceId, MAX_LABEL_BYTES),
    span_id: cut(span.id, MAX_LABEL_BYTES),
  };
  const parentId = ctx.parentId ?? span.parentSpanId;
  if (parentId) extra.parent_span_id = cut(parentId, MAX_LABEL_BYTES);
  const workflow = str(ctx.workflow);
  if (workflow) extra.workflow = cut(workflow, MAX_LABEL_BYTES);
  const step = str(ctx.step);
  if (step) extra.step = cut(step, MAX_LABEL_BYTES);
  const started = specTime(span.startTime);
  const ended = specTime(span.endTime);
  if (started) extra.started_at = started;
  if (ended) extra.ended_at = ended;
  // Not `source`: the sensor and the gateway reserve that member.
  const via: Bag = { name: "mastra" };
  if (ctx.mastraVersion) via.version = cut(ctx.mastraVersion, 64);
  extra.via = via;
  return extra;
}

function llmPair(base: Bag, span: MastraSpan, failed: boolean): DeclaredEvent[] {
  const usage = bag(bag(span.attributes).usage);
  const tokensIn = count(usage.inputTokens);
  const tokensOut = count(usage.outputTokens);
  const requestWithheld = absent(span.input);
  const requestExtra: Bag = requestWithheld ? { content_withheld: true } : {};
  let responseExtra: Bag = {};
  if (absent(span.output) && !failed) responseExtra = requestWithheld ? { content_withheld: true } : { response_missing: true };
  return [
    {
      kind: "llm.request",
      data: { ...base, ...requestExtra, body_sha256: contentHash(span.input), tokens_in: tokensIn, tokens_out: 0 },
    },
    {
      kind: "llm.response",
      data: {
        ...base,
        ...responseExtra,
        body_sha256: contentHash(failed ? null : span.output),
        tokens_in: tokensIn,
        tokens_out: failed ? 0 : tokensOut,
      },
    },
  ];
}

function toolPair(base: Bag, span: MastraSpan, failed: boolean): DeclaredEvent[] {
  const withheld = absent(span.input);
  const argsSha = contentHash(withheld ? null : span.input);
  const marker: Bag = withheld ? { content_withheld: true } : {};
  const resultExtra: Bag = { ...marker };
  if (absent(span.output) && !withheld && !failed) resultExtra.result_missing = true;
  return [
    { kind: "mcp.call", data: { ...base, ...marker, args_sha256: argsSha } },
    {
      kind: "mcp.result",
      data: { ...base, ...resultExtra, args_sha256: argsSha, result_sha256: contentHash(failed ? null : span.output) },
    },
  ];
}

/** Tool name of a tool span: the entity name, else the name in `tool: 'x'`, minus an MCP server prefix. */
export function toolName(span: MastraSpan, server?: string): string {
  let name = span.entityType === "tool" || span.entityType === undefined ? str(span.entityName) : undefined;
  if (!name) {
    const m = /'([^']+)'/.exec(span.name ?? "");
    name = m ? str(m[1]) : undefined;
  }
  name ??= str(span.entityName) ?? "unknown";
  // Mastra's MCPClient namespaces tools as `<server>_<tool>`.
  if (server && name.startsWith(`${server}_`) && name.length > server.length + 1) name = name.slice(server.length + 1);
  return name;
}

/**
 * Map one finished span to its declared events (none for spans that are not
 * model or tool calls). Inputs, outputs, arguments and results are reduced to
 * SHA-256; a span whose content Mastra withheld (`hideInput`) gets
 * `content_withheld: true` and the hash of empty bytes.
 */
export function buildEvents(span: MastraSpan, ctx: SpanContext = {}): DeclaredEvent[] {
  const type = span.type;
  const attrs = bag(span.attributes);
  const error = errorFields(span);
  const failed = Object.keys(error).length > 0;
  const extra = commonFields(span, ctx);
  let events: DeclaredEvent[];

  if (type === SpanTypes.MODEL_INFERENCE || type === SpanTypes.MODEL_STEP) {
    const model = str(attrs.model) ?? str(ctx.model);
    const provider = str(attrs.provider) ?? str(ctx.provider);
    const host = apiHost(attrs.serverAddress, attrs.serverPort);
    const base: Bag = {
      ...extra,
      api: "mastra",
      provider: cut(provider ?? "unknown", MAX_LABEL_BYTES),
      model: cut(model ?? "unknown", MAX_LABEL_BYTES),
      request_id: extra.span_id,
    };
    if (host) base.api_host = cut(host, MAX_LABEL_BYTES);
    const responseId = str(attrs.responseId);
    if (responseId) base.response_id = cut(responseId, MAX_LABEL_BYTES);
    const responseModel = str(attrs.responseModel);
    if (responseModel && responseModel !== model) base.response_model = cut(responseModel, MAX_LABEL_BYTES);
    if (typeof attrs.stepIndex === "number" && Number.isSafeInteger(attrs.stepIndex)) base.step_index = attrs.stepIndex;
    const streaming = typeof attrs.streaming === "boolean" ? attrs.streaming : ctx.streaming;
    if (typeof streaming === "boolean") base.streaming = streaming;
    const finish = str(attrs.finishReason);
    if (finish && IDENTIFIER.test(finish)) base.finish_reason = finish;
    events = llmPair(base, span, failed);
  } else if (type === SpanTypes.TOOL_CALL || type === SpanTypes.MCP_TOOL_CALL || type === SpanTypes.PROVIDER_TOOL_CALL) {
    const mcpServer = type === SpanTypes.MCP_TOOL_CALL ? str(attrs.mcpServer) : undefined;
    const server = mcpServer ?? (type === SpanTypes.PROVIDER_TOOL_CALL ? PROVIDER_SERVER : LOCAL_SERVER);
    const base: Bag = {
      ...extra,
      server: cut(server, MAX_LABEL_BYTES),
      tool: cut(toolName(span, mcpServer), MAX_LABEL_BYTES),
      call_id: extra.span_id,
    };
    const toolCallId = str(attrs.toolCallId);
    if (toolCallId) base.tool_call_id = cut(toolCallId, MAX_LABEL_BYTES);
    const version = str(attrs.serverVersion);
    if (mcpServer && version) base.server_version = cut(version, 64);
    events = toolPair(base, span, failed);
  } else {
    return [];
  }
  Object.assign(events[1]!.data, error);
  return events;
}
