// SPDX-License-Identifier: Apache-2.0
/**
 * Pure functions that turn LangChain.js callback arguments into declared
 * events. They read plain objects by duck typing, so the mapping can be
 * tested on recorded payloads. Same rules as the Python package
 * (`design/0004-langchain-connector.md`): the same conversation hashes the
 * same way in Python and TypeScript.
 * @module
 */
import { contentSha256 } from "@undenia/sdk";

export const DEFAULT_AGENT_ID = "langchain";
export const AGENT_SOURCES: ReadonlySet<string> = new Set(["metadata", "graph", "node", "runName"]);
export type AgentSource = "metadata" | "graph" | "node" | "runName";
export const DEFAULT_AGENT_SOURCES: readonly AgentSource[] = ["metadata", "graph", "runName"];
/** The name LangGraph gives a compiled graph when the user gave none: not an identity. */
export const GENERIC_GRAPH_NAMES: ReadonlySet<string> = new Set(["LangGraph"]);
export const LOCAL_SERVER = "langchain:local";
/** Metadata keys that name the MCP server of a tool (`undenia_mcp_server` is set by `withMcpServer`). */
export const MCP_SERVER_KEYS = ["undenia_mcp_server", "mcp_server", "mcp_server_name"] as const;

export const MAX_AGENT_ID_BYTES = 256;
export const MAX_AGENT_NAME_BYTES = 1024;
export const MAX_LABEL_BYTES = 256;
const EMPTY = new Uint8Array(0);

const CHUNK_TYPES: Record<string, string> = {
  AIMessageChunk: "ai",
  HumanMessageChunk: "human",
  SystemMessageChunk: "system",
  ToolMessageChunk: "tool",
  FunctionMessageChunk: "function",
  ChatMessageChunk: "chat",
};

/** One event to declare: a SPEC §6 kind and its `data` (before sanitizing). */
export interface DeclaredEvent {
  kind: "llm.request" | "llm.response" | "mcp.call" | "mcp.result";
  data: Record<string, unknown>;
}

/** Where a model or tool run sits: its LangGraph graph and node, if any. */
export interface RunContext {
  graph?: string | undefined;
  node?: string | undefined;
}

type Obj = Record<string, unknown>;

function isObj(value: unknown): value is Obj {
  return typeof value === "object" && value !== null;
}

function get(obj: unknown, key: string): unknown {
  return isObj(obj) ? obj[key] : undefined;
}

function str(value: unknown): string | undefined {
  return typeof value === "string" && value.trim() ? value.trim() : undefined;
}

function nonNegInt(value: unknown): number {
  if (typeof value !== "number" || !Number.isFinite(value)) return 0;
  return Math.max(0, Math.trunc(value));
}

/** `value` cut to at most `limit` UTF-8 bytes, on a character boundary. */
export function cut(value: string, limit = MAX_LABEL_BYTES): string {
  const bytes = new TextEncoder().encode(value);
  if (bytes.length <= limit) return value;
  let end = limit;
  while (end > 0 && (bytes[end]! & 0xc0) === 0x80) end--;
  return new TextDecoder().decode(bytes.subarray(0, end));
}

/** A LangChain message (not a plain object that happens to have `type` and `content`). */
function isMessage(value: unknown): boolean {
  if (!isObj(value) || Array.isArray(value)) return false;
  const proto = Object.getPrototypeOf(value) as unknown;
  if (proto === Object.prototype || proto === null) return false;
  return typeof value.type === "string" && "content" in value;
}

/**
 * JSON form of a value, used only to hash it. Messages become their view
 * ({@link messageView}); objects with `toJSON` are serialized with it.
 */
export function toJsonable(value: unknown, depth = 0): unknown {
  if (depth > 30) return "<nested too deeply>";
  if (value === null || value === undefined) return null;
  if (typeof value === "string" || typeof value === "boolean") return value;
  if (typeof value === "number") return Number.isFinite(value) ? value : String(value);
  if (typeof value === "bigint") return value.toString();
  if (value instanceof Uint8Array) return contentSha256(value);
  if (Array.isArray(value)) return value.map((v) => toJsonable(v, depth + 1));
  if (isMessage(value)) return messageView(value);
  if (isObj(value)) {
    const proto = Object.getPrototypeOf(value) as unknown;
    if (proto !== Object.prototype && proto !== null && typeof value.toJSON === "function") {
      try {
        return toJsonable((value.toJSON as () => unknown)(), depth + 1);
      } catch {
        return Object.prototype.toString.call(value);
      }
    }
    const out: Obj = {};
    for (const [k, v] of Object.entries(value)) {
      if (v === undefined || typeof v === "function") continue;
      Object.defineProperty(out, k, { value: toJsonable(v, depth + 1), enumerable: true, writable: true, configurable: true });
    }
    return out;
  }
  return typeof value === "symbol" ? value.toString() : "[function]";
}

/** SHA-256 (base64url): a string as UTF-8, anything else as JCS of its JSON form; null as empty bytes. */
export function hashValue(value: unknown): string {
  if (value === null || value === undefined) return contentSha256(EMPTY);
  return contentSha256(toJsonable(value));
}

/**
 * The part of a message that is hashed: `{type, content}` plus `name`,
 * `tool_calls` (`name`, `args`, `id`) and `tool_call_id` when present.
 */
export function messageView(message: unknown): Obj {
  const raw = get(message, "type");
  let type = typeof raw === "string" ? raw : "unknown";
  type = CHUNK_TYPES[type] ?? type;
  const view: Obj = { type, content: toJsonable(get(message, "content")) };
  const name = get(message, "name");
  if (typeof name === "string" && name) view.name = name;
  const calls = get(message, "tool_calls");
  if (Array.isArray(calls) && calls.length) {
    view.tool_calls = calls.map((c) => ({
      name: get(c, "name") ?? null,
      args: toJsonable(get(c, "args")),
      id: get(c, "id") ?? null,
    }));
  }
  const callId = get(message, "tool_call_id");
  if (typeof callId === "string" && callId) view.tool_call_id = callId;
  return view;
}

/** What `llm.request.body_sha256` covers: the run's message views, or its prompt. */
export function requestBody(messages?: unknown, prompts?: unknown): unknown {
  if (Array.isArray(messages)) {
    const lists = messages.map((group) => (Array.isArray(group) ? group.map(messageView) : (group as unknown)));
    return lists.length === 1 ? lists[0] : lists;
  }
  if (Array.isArray(prompts)) return prompts.length === 1 ? (prompts[0] as unknown) : (prompts as unknown[]).slice();
  return null;
}

function generations(response: unknown): unknown[] {
  const gens = get(response, "generations");
  if (!Array.isArray(gens)) return [];
  return gens.flatMap((group) => (Array.isArray(group) ? (group as unknown[]) : []));
}

/** What `llm.response.body_sha256` covers: the generated message view or text (a list if several). */
export function responseBody(response: unknown): unknown {
  const items = generations(response).map((gen) => {
    const message = get(gen, "message");
    return message !== undefined && message !== null ? messageView(message) : get(gen, "text");
  });
  if (!items.length) return null;
  return items.length === 1 ? items[0] : items;
}

/** `[tokensIn, tokensOut]`: the messages' `usage_metadata`, else `llmOutput`. */
export function tokenUsage(response: unknown): [number, number] {
  let tokensIn = 0;
  let tokensOut = 0;
  let found = false;
  for (const gen of generations(response)) {
    const usage = get(get(gen, "message"), "usage_metadata");
    if (isObj(usage)) {
      found = true;
      tokensIn += nonNegInt(usage.input_tokens);
      tokensOut += nonNegInt(usage.output_tokens);
    }
  }
  if (found) return [tokensIn, tokensOut];
  const output = get(response, "llmOutput");
  for (const key of ["tokenUsage", "token_usage", "usage"]) {
    const usage = get(output, key);
    if (isObj(usage)) {
      return [
        nonNegInt(usage.promptTokens ?? usage.prompt_tokens ?? usage.input_tokens),
        nonNegInt(usage.completionTokens ?? usage.completion_tokens ?? usage.output_tokens),
      ];
    }
  }
  return [0, 0];
}

/** The provider's id of the generated message; LangChain's own ids (`run-…`, `lc_…`) are skipped. */
export function responseId(response: unknown): string | undefined {
  for (const gen of generations(response)) {
    const id = str(get(get(gen, "message"), "id"));
    if (id && !id.startsWith("run-") && !id.startsWith("lc_")) return cut(id);
  }
  return undefined;
}

function lastId(serialized: unknown): string | undefined {
  const ids = get(serialized, "id");
  return Array.isArray(ids) && ids.length ? str(ids[ids.length - 1]) : undefined;
}

/** `ls_provider`, else the model class name, else `unknown`. */
export function llmProvider(metadata: Obj, serialized: unknown): string {
  return cut(str(metadata.ls_provider) ?? lastId(serialized) ?? "unknown");
}

/** `ls_model_name`, else the model in the invocation parameters, else the class name. */
export function llmModel(metadata: Obj, invocationParams: Obj, serialized: unknown): string {
  for (const value of [
    metadata.ls_model_name,
    invocationParams.model,
    invocationParams.model_name,
    invocationParams.modelName,
    invocationParams.model_id,
    get(serialized, "name"),
    lastId(serialized),
  ]) {
    const text = str(value);
    if (text) return cut(text);
  }
  return "unknown";
}

/** The tool name: LangChain.js passes it as the run name; else `serialized.name`. */
export function toolName(serialized: unknown, runName: unknown): string {
  return cut(str(runName) ?? str(get(serialized, "name")) ?? "unknown");
}

/** The MCP server a tool comes from, or `langchain:local`. */
export function toolServer(metadata: Obj): string {
  for (const key of MCP_SERVER_KEYS) {
    const value = str(metadata[key]);
    if (value) return cut(value);
  }
  return LOCAL_SERVER;
}

/**
 * What `args_sha256` covers. LangChain.js passes the arguments as a JSON
 * string: a JSON object is hashed as the object (like the Python package,
 * which gets the parsed arguments), anything else as the string.
 */
export function toolArgs(input: unknown): unknown {
  if (typeof input === "string" && input.startsWith("{")) {
    try {
      const parsed = JSON.parse(input) as unknown;
      if (isObj(parsed) && !Array.isArray(parsed)) return parsed;
    } catch {
      // not JSON: hashed as the string
    }
  }
  return input;
}

/** The class name of an error, never its message (it may quote user content). */
export function errorName(error: unknown): string {
  if (error instanceof Error) {
    const name = error.constructor.name || error.name;
    return cut(name || "Error");
  }
  return "Error";
}

/** `[agentId, agentName]` from the first source that has a value. */
export function resolveAgent(
  metadata: Obj,
  context: RunContext,
  runName: unknown,
  sources: readonly AgentSource[] = DEFAULT_AGENT_SOURCES,
  fallback = DEFAULT_AGENT_ID,
): [string, string] {
  for (const source of sources) {
    let value: string | undefined;
    let name: string | undefined;
    if (source === "metadata") {
      value = str(metadata.undenia_agent_id);
      name = str(metadata.undenia_agent_name);
    } else if (source === "graph") {
      const graph = str(context.graph);
      value = graph && !GENERIC_GRAPH_NAMES.has(graph) ? graph : undefined;
    } else if (source === "node") {
      value = str(context.node) ?? str(metadata.langgraph_node);
    } else {
      value = str(runName);
    }
    if (value) return [cut(value, MAX_AGENT_ID_BYTES), cut(name ?? value, MAX_AGENT_NAME_BYTES)];
  }
  return [cut(fallback, MAX_AGENT_ID_BYTES), cut(fallback, MAX_AGENT_NAME_BYTES)];
}

/** Members shared by every event of a run: correlation and `via`. */
export function runExtra(metadata: Obj, context: RunContext, parentRunId: unknown, langchainVersion: string | undefined): Obj {
  const extra: Obj = {};
  if (typeof parentRunId === "string" && parentRunId) extra.parent_id = cut(parentRunId);
  if (context.graph) extra.langgraph_graph = cut(context.graph);
  const node = context.node ?? str(metadata.langgraph_node);
  if (node) extra.langgraph_node = cut(node);
  const step = metadata.langgraph_step;
  if (typeof step === "number" && Number.isInteger(step)) extra.langgraph_step = step;
  const thread = metadata.thread_id;
  if ((typeof thread === "string" && thread) || (typeof thread === "number" && Number.isFinite(thread))) {
    // The thread id may be chosen by the application: only its hash leaves the process.
    extra.thread_sha256 = contentSha256(String(thread));
  }
  // Not `source`: the sensor and the gateway reserve that member.
  extra.via = langchainVersion ? { name: "langchain", version: cut(langchainVersion, 64) } : { name: "langchain" };
  return extra;
}
