// SPDX-License-Identifier: Apache-2.0
/**
 * Pure functions that turn finished OpenAI Agents SDK spans into declared
 * events. They read span data by member name only, so they can be tested on
 * recorded spans. See `design/0006-openai-agents-connector.md`.
 * @module
 */
import { contentSha256 } from "@undenia/sdk";

export const DEFAULT_AGENT_ID = "openai-agents";
export const LOCAL_SERVER = "openai-agents:local";
export const MAX_AGENT_ID_BYTES = 256;
export const MAX_AGENT_NAME_BYTES = 1024;
export const MAX_LABEL_BYTES = 256;

const EMPTY = new Uint8Array(0);

/**
 * Error messages the SDK itself writes in `SpanError.message`. They never
 * quote user content; any other message is recorded as `"error"`.
 */
export const KNOWN_ERRORS: ReadonlySet<string> = new Set([
  "Error getting response",
  "Error streaming response",
  "Error running tool",
  "Error running tool (non-fatal)",
  "Invalid JSON provided",
  "Invalid JSON input for tool",
  "Function span cancelled",
  "Tool execution cancelled",
  "Tool not found",
  "Custom tool not found",
  "Computer tool not found",
  "Shell tool not found",
  "Local shell tool not found",
  "Apply patch tool not found",
  "MCP server label not found",
  "Handoff invocation failed",
  "Multiple handoffs requested",
  "Invalid tool call",
  "Guardrail tripwire triggered",
  "Max turns exceeded",
  "Model timeout",
  "Error",
]);

/** One event to declare: a SPEC §6 kind and its `data` (before sanitizing). */
export interface DeclaredEvent {
  kind: string;
  data: Record<string, unknown>;
}

/** What the processor knows about a span beyond its data. */
export interface SpanInfo {
  traceId: string;
  spanId: string;
  parentId?: string | null;
  startedAt?: string | null;
  endedAt?: string | null;
  error?: { message?: unknown; data?: unknown } | null;
  workflow?: string | null;
  sdkVersion?: string | null;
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

function str(value: unknown): string | undefined {
  return typeof value === "string" && value.trim() ? value.trim() : undefined;
}

function bag(value: unknown): Bag {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Bag) : {};
}

function count(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) && value > 0 ? Math.floor(value) : 0;
}

/** JSON form of span content, used only to hash it (class instances become plain data). */
export function toJsonable(value: unknown, depth = 0): unknown {
  if (depth > 48) return "<nested too deeply>";
  if (value === null || value === undefined) return null;
  if (typeof value === "string" || typeof value === "boolean") return value;
  if (typeof value === "number") return Number.isFinite(value) ? value : String(value);
  if (typeof value === "bigint") return value.toString();
  if (value instanceof Uint8Array) return contentSha256(value);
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

/** SPEC §3 time (nanoseconds, UTC) from an ISO 8601 string, or undefined. */
export function specTime(value: unknown): string | undefined {
  const text = str(value);
  if (!text) return undefined;
  const m = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2})?$/.exec(text);
  if (!m) return undefined;
  const millis = Date.parse(`${m[1]!}T${m[2]!}${m[4] ?? "Z"}`);
  if (Number.isNaN(millis)) return undefined;
  const base = new Date(millis).toISOString().slice(0, 19);
  return `${base}.${(m[3] ?? "").padEnd(9, "0")}Z`;
}

/** Host (and port) of a base URL, never its path, query or credentials. */
export function apiHost(baseUrl: unknown): string | undefined {
  const text = str(typeof baseUrl === "string" ? baseUrl : undefined);
  if (!text) return undefined;
  try {
    const url = new URL(text.includes("//") ? text : `http://${text}`);
    if (!url.hostname) return undefined;
    return url.port ? `${url.hostname}:${url.port}` : url.hostname;
  } catch {
    return undefined;
  }
}

export function providerFor(host: string | undefined, model: string | undefined, fallback: string): string {
  if (host) {
    if (host === "api.openai.com") return "openai";
    if (host.endsWith(".openai.azure.com")) return "azure-openai";
    return "openai-compatible";
  }
  if (model?.includes("/")) {
    const head = model.split("/", 1)[0];
    if (head) return head;
  }
  return fallback;
}

export function errorFields(error: SpanInfo["error"]): Bag {
  if (!error) return {};
  const message = str(error.message);
  return { error: message && KNOWN_ERRORS.has(message) ? message : "error" };
}

function common(info: SpanInfo): Bag {
  const extra: Bag = {
    trace_id: cut(info.traceId, MAX_LABEL_BYTES),
    span_id: cut(info.spanId, MAX_LABEL_BYTES),
  };
  if (info.parentId) extra.parent_span_id = cut(info.parentId, MAX_LABEL_BYTES);
  const workflow = str(info.workflow);
  if (workflow) extra.workflow = cut(workflow, MAX_LABEL_BYTES);
  const started = specTime(info.startedAt);
  const ended = specTime(info.endedAt);
  if (started) extra.started_at = started;
  if (ended) extra.ended_at = ended;
  // Not `source`: the sensor and the gateway reserve that member.
  const via: Bag = { name: "openai-agents" };
  if (info.sdkVersion) via.version = cut(info.sdkVersion, 64);
  extra.via = via;
  return extra;
}

/** Content the JS SDK left empty: it withholds content as `undefined` or `""`. */
function absent(value: unknown): boolean {
  return value === undefined || value === null || value === "";
}

function llmPair(base: Bag, request: unknown, response: unknown, usage: unknown, failed: boolean): DeclaredEvent[] {
  const u = bag(usage);
  const tokensIn = count(u.input_tokens);
  const tokensOut = count(u.output_tokens);
  const requestWithheld = absent(request);
  const requestExtra: Bag = requestWithheld ? { content_withheld: true } : {};
  let responseExtra: Bag = {};
  if (absent(response) && !failed) {
    responseExtra = requestWithheld ? { content_withheld: true } : { response_missing: true };
  }
  return [
    {
      kind: "llm.request",
      data: { ...base, ...requestExtra, body_sha256: contentHash(absent(request) ? null : request), tokens_in: tokensIn, tokens_out: 0 },
    },
    {
      kind: "llm.response",
      data: {
        ...base,
        ...responseExtra,
        body_sha256: contentHash(failed || absent(response) ? null : response),
        tokens_in: tokensIn,
        tokens_out: failed ? 0 : tokensOut,
      },
    },
  ];
}

function toolPair(base: Bag, args: unknown, result: unknown, withheld: boolean, failed: boolean): DeclaredEvent[] {
  const argsSha = contentHash(absent(args) ? null : args);
  const marker: Bag = withheld ? { content_withheld: true } : {};
  const resultExtra: Bag = { ...marker };
  if (absent(result) && !withheld && !failed) resultExtra.result_missing = true;
  return [
    { kind: "mcp.call", data: { ...base, ...marker, args_sha256: argsSha } },
    {
      kind: "mcp.result",
      data: { ...base, ...resultExtra, args_sha256: argsSha, result_sha256: contentHash(absent(result) ? null : result) },
    },
  ];
}

function mcpServer(value: unknown): string | undefined {
  if (typeof value === "string") {
    try {
      return str(bag(JSON.parse(value)).server) ?? str(value);
    } catch {
      return str(value);
    }
  }
  return str(bag(value).server);
}

/**
 * Map one finished span to its declared events (none for spans that are not
 * calls). Inputs, outputs, arguments and results are reduced to SHA-256; a
 * span whose content the SDK withheld (`traceIncludeSensitiveData: false`)
 * gets `content_withheld: true` and the hash of empty bytes.
 */
export function buildEvents(spanData: unknown, info: SpanInfo): DeclaredEvent[] {
  const data = bag(spanData);
  const type = data.type;
  const extra = common(info);
  const error = errorFields(info.error);
  const failed = Object.keys(error).length > 0;
  const spanId = extra.span_id as string;
  let events: DeclaredEvent[];

  if (type === "generation") {
    const host = apiHost(bag(data.model_config).base_url);
    const model = str(data.model);
    if (host) extra.api_host = cut(host, MAX_LABEL_BYTES);
    const base = {
      ...extra,
      api: "chat_completions",
      provider: cut(providerFor(host, model, "unknown"), MAX_LABEL_BYTES),
      model: cut(model ?? "unknown", MAX_LABEL_BYTES),
      request_id: spanId,
    };
    events = llmPair(base, data.input, data.output, data.usage, failed);
  } else if (type === "response") {
    const response = bag(data._response);
    const hasResponse = data._response !== undefined && data._response !== null;
    const model = str(response.model);
    const responseId = str(response.id) ?? str(data.response_id);
    const base: Bag = {
      ...extra,
      api: "responses",
      provider: "openai",
      model: cut(model ?? "unknown", MAX_LABEL_BYTES),
      request_id: spanId,
    };
    if (responseId) base.response_id = cut(responseId, MAX_LABEL_BYTES);
    events = llmPair(base, data._input, hasResponse ? data._response : undefined, data.usage ?? response.usage, failed);
  } else if (type === "transcription" || type === "speech") {
    const host = apiHost(bag(data.model_config).base_url);
    const model = str(data.model);
    if (host) extra.api_host = cut(host, MAX_LABEL_BYTES);
    const base = {
      ...extra,
      api: type,
      provider: cut(providerFor(host, model, "openai"), MAX_LABEL_BYTES),
      model: cut(model ?? "unknown", MAX_LABEL_BYTES),
      request_id: spanId,
    };
    // Audio is carried as {data, format}: hash the data only.
    const side = (v: unknown): unknown => (typeof v === "object" && v !== null && "data" in v ? (v as Bag).data : v);
    events = llmPair(base, side(data.input), side(data.output), undefined, failed);
  } else if (type === "function") {
    const base = {
      ...extra,
      server: cut(mcpServer(data.mcp_data) ?? LOCAL_SERVER, MAX_LABEL_BYTES),
      tool: cut(str(data.name) ?? "unknown", MAX_LABEL_BYTES),
      call_id: spanId,
    };
    events = toolPair(base, data.input, data.output, absent(data.input), failed);
  } else if (type === "mcp_tools") {
    const base = {
      ...extra,
      server: cut(str(data.server) ?? "unknown", MAX_LABEL_BYTES),
      tool: "tools/list",
      call_id: spanId,
    };
    // Listing takes no arguments: the call hashes an empty object.
    events = toolPair(base, {}, data.result, false, failed);
  } else {
    return [];
  }
  Object.assign(events[1]!.data, error);
  return events;
}

/** An `approval.decided` with decision `denied` for a guardrail whose tripwire fired. */
export function guardrailApproval(spanData: unknown, info: SpanInfo): DeclaredEvent | undefined {
  const data = bag(spanData);
  if (data.type !== "guardrail" || data.triggered !== true) return undefined;
  const name = cut(str(data.name) ?? "unknown", MAX_LABEL_BYTES);
  return {
    kind: "approval.decided",
    data: {
      ...common(info),
      request_id: cut(info.spanId, MAX_LABEL_BYTES),
      action: "guardrail",
      approver: cut(`guardrail:${name}`, MAX_LABEL_BYTES),
      decision: "denied",
      guardrail: name,
      automated: true,
    },
  };
}

// -- strict mode: the request half, declared before the call runs -------------------------

/** What strict mode knows of a call before it runs. */
export interface BeforeInfo {
  traceId?: string | null;
  parentId?: string | null;
  workflow?: string | null;
  sdkVersion?: string | null;
  /** ISO 8601 start time (default: now). */
  startedAt?: string | null;
  /** The model's name when the model object does not expose it. */
  modelName?: string | null;
}

function beforeCommon(info: BeforeInfo): Bag {
  const extra: Bag = {};
  if (info.traceId) extra.trace_id = cut(info.traceId, MAX_LABEL_BYTES);
  if (info.parentId) extra.parent_span_id = cut(info.parentId, MAX_LABEL_BYTES);
  const workflow = str(info.workflow);
  if (workflow) extra.workflow = cut(workflow, MAX_LABEL_BYTES);
  extra.started_at = specTime(info.startedAt) ?? specTime(new Date().toISOString());
  const via: Bag = { name: "openai-agents" };
  if (info.sdkVersion) via.version = cut(info.sdkVersion, 64);
  extra.via = via;
  extra.declared_before_call = true;
  return extra;
}

/**
 * The `llm.request` that strict mode declares before a model call runs.
 *
 * `model` is the SDK `Model` object: its name, API and provider host are read
 * from the members the OpenAI models keep (`_model`, `_client.baseURL`, the
 * class name). The body hash covers the system instructions and the input
 * items the run hands to the model.
 */
export function llmRequestBefore(
  requestId: string,
  model: unknown,
  instructions: unknown,
  input: unknown,
  info: BeforeInfo = {},
): DeclaredEvent {
  const m = bag(model);
  const name = str(m._model) ?? str(m.model) ?? str(info.modelName);
  const host = apiHost(bag(m._client).baseURL);
  const data = beforeCommon(info);
  const kind = typeof model === "object" && model !== null ? model.constructor.name : "";
  if (kind.includes("Responses")) data.api = "responses";
  else if (kind.includes("ChatCompletions")) data.api = "chat_completions";
  if (host) data.api_host = cut(host, MAX_LABEL_BYTES);
  const fallback = data.api === "responses" ? "openai" : "unknown";
  Object.assign(data, {
    provider: cut(providerFor(host, name, fallback), MAX_LABEL_BYTES),
    model: cut(name ?? "unknown", MAX_LABEL_BYTES),
    request_id: cut(requestId, MAX_LABEL_BYTES),
    body_sha256: contentHash({ instructions: instructions ?? null, input: input ?? null }),
    tokens_in: 0,
    tokens_out: 0,
  });
  return { kind: "llm.request", data };
}

/** The `mcp.call` that strict mode declares before a tool runs. */
export function toolCallBefore(callId: string, tool: string, server: string | undefined, args: unknown, info: BeforeInfo = {}): DeclaredEvent {
  const data = beforeCommon(info);
  Object.assign(data, {
    server: cut(str(server) ?? LOCAL_SERVER, MAX_LABEL_BYTES),
    tool: cut(str(tool) ?? "unknown", MAX_LABEL_BYTES),
    call_id: cut(callId, MAX_LABEL_BYTES),
    args_sha256: contentHash(absent(args) ? null : args),
  });
  return { kind: "mcp.call", data };
}

/** A local tool call found in a model's output. */
export interface RequestedToolCall {
  /** The tool's name, as its function span will carry it. */
  tool: string;
  /** The arguments, in the form the function span records them (a string). */
  args: string | undefined;
  /** The model's id of the call (kept in memory only, to link the span). */
  callId: string | undefined;
}

/**
 * The tool calls of a model output that the runner runs in this process:
 * function tools (including MCP tools), computer, shell and apply patch.
 * Handoffs are left out (they run no tool), and so are hosted tools, which
 * the provider runs inside the model call.
 */
export function requestedToolCalls(output: readonly unknown[], tools: readonly unknown[], handoffs: readonly unknown[]): RequestedToolCall[] {
  const handoffNames = new Set(handoffs.map((h) => str(bag(h).toolName)).filter((n): n is string => n !== undefined));
  const toolName = (type: string, fallback: string): string => {
    for (const t of tools) {
      const b = bag(t);
      if (b.type === type) return str(b.name) ?? fallback;
    }
    return fallback;
  };
  const json = (value: unknown): string | undefined => (value === undefined ? undefined : JSON.stringify(value));
  const calls: RequestedToolCall[] = [];
  for (const raw of output) {
    const item = bag(raw);
    const callId = str(item.callId) ?? str(item.call_id);
    if (item.type === "function_call") {
      const name = str(item.name) ?? "unknown";
      if (handoffNames.has(name)) continue;
      calls.push({ tool: name, args: typeof item.arguments === "string" ? item.arguments : json(item.arguments), callId });
    } else if (item.type === "computer_call") {
      // The SDK names computer function spans "computer" whatever the tool's name.
      calls.push({ tool: "computer", args: json(item.action ?? item.actions), callId });
    } else if (item.type === "shell_call") {
      calls.push({ tool: toolName("shell", "shell"), args: json(item.action), callId });
    } else if (item.type === "apply_patch_call") {
      calls.push({ tool: toolName("apply_patch", "apply_patch"), args: json(item.operation), callId });
    }
  }
  return calls;
}

/**
 * The response half of a call whose request half strict mode already
 * declared. The response takes the declared request's id (`request_id` or
 * `call_id`). For model calls, `request_body_sha256` is the hash of what the
 * model actually received, as the span recorded it.
 */
export function responseOnly(events: DeclaredEvent[], token: string): DeclaredEvent[] {
  const [request, response] = events as [DeclaredEvent, DeclaredEvent];
  const data = response.data;
  const key = request.kind === "llm.request" ? "request_id" : "call_id";
  data[key] = cut(token, MAX_LABEL_BYTES);
  if (key === "request_id" && !request.data.content_withheld) data.request_body_sha256 = request.data.body_sha256;
  data.declared_before_call = true;
  return [response];
}
