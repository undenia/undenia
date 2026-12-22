// SPDX-License-Identifier: Apache-2.0
/**
 * One-line set-up helpers: a `RunnableConfig` with the handler, MCP tool tagging.
 * @module
 */
import { mergeConfigs, type RunnableConfig } from "@langchain/core/runnables";

import { UndeniaCallbackHandler } from "./handler.js";
import { type AgentSource, DEFAULT_AGENT_ID, DEFAULT_AGENT_SOURCES } from "./mapping.js";

let defaultInstance: UndeniaCallbackHandler | undefined;

/**
 * The process-wide handler configured from environment variables:
 * `UNDENIA_ENDPOINT`, `UNDENIA_TOKEN`, `UNDENIA_LANGCHAIN_AGENT_FROM`
 * (comma-separated), `UNDENIA_LANGCHAIN_DEFAULT_AGENT`,
 * `UNDENIA_LANGCHAIN_STRICT` (`true` turns strict mode on).
 */
export function defaultHandler(): UndeniaCallbackHandler {
  defaultInstance ??= handlerFromEnv();
  return defaultInstance;
}

/** Build a handler from environment variables (see {@link defaultHandler}). */
export function handlerFromEnv(env: Record<string, string | undefined> = process.env): UndeniaCallbackHandler {
  const sources = (env.UNDENIA_LANGCHAIN_AGENT_FROM ?? "")
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean) as AgentSource[];
  return new UndeniaCallbackHandler({
    ...(env.UNDENIA_ENDPOINT ? { endpoint: env.UNDENIA_ENDPOINT } : {}),
    ...(env.UNDENIA_TOKEN ? { token: env.UNDENIA_TOKEN } : {}),
    agentFrom: sources.length ? sources : DEFAULT_AGENT_SOURCES,
    defaultAgentId: env.UNDENIA_LANGCHAIN_DEFAULT_AGENT || DEFAULT_AGENT_ID,
    strict: ["1", "true", "yes", "on"].includes((env.UNDENIA_LANGCHAIN_STRICT ?? "").trim().toLowerCase()),
  });
}

/** Options of {@link undeniaConfig}. */
export interface UndeniaConfigOptions {
  /** Default: {@link defaultHandler}. */
  handler?: UndeniaCallbackHandler;
  /** A config to merge in (its callbacks are kept). */
  config?: RunnableConfig;
  /** Set as `metadata.undenia_agent_name`. */
  agentName?: string;
}

/**
 * A `RunnableConfig` that records the run with Undenia, for one-line use:
 *
 * ```ts
 * await graph.invoke(inputs, undeniaConfig("billing-agent"));
 * ```
 *
 * `agentId` is set as `metadata.undenia_agent_id`, which every model and
 * tool run of the graph inherits.
 */
export function undeniaConfig(agentId?: string, options: UndeniaConfigOptions = {}): RunnableConfig {
  const metadata: Record<string, unknown> = {};
  if (agentId) metadata.undenia_agent_id = agentId;
  if (options.agentName) metadata.undenia_agent_name = options.agentName;
  const extra: RunnableConfig = { callbacks: [options.handler ?? defaultHandler()] };
  if (Object.keys(metadata).length) extra.metadata = metadata;
  return mergeConfigs(options.config, extra);
}

/** Anything with a `metadata` record, like a LangChain tool. */
export interface WithMetadata {
  metadata?: Record<string, unknown> | undefined;
}

/**
 * Mark tools as coming from the MCP server `server`: their `mcp.call` /
 * `mcp.result` events then carry `server` instead of `langchain:local`.
 * Sets `metadata.undenia_mcp_server` on each tool, in place.
 */
export function withMcpServer<T extends WithMetadata>(tools: Iterable<T>, server: string): T[] {
  if (!server) throw new RangeError("server must not be empty");
  const out: T[] = [];
  for (const tool of tools) {
    tool.metadata = { ...(tool.metadata ?? {}), undenia_mcp_server: server };
    out.push(tool);
  }
  return out;
}
