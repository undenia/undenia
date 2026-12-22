// SPDX-License-Identifier: Apache-2.0
/**
 * Undenia connector for the Vercel AI SDK, edge entry point (Vercel Edge
 * Functions, Next.js middleware and edge routes, Cloudflare Workers, Deno).
 * No Node.js module is imported: events go to `undenia-gateway` over HTTPS
 * with `fetch` (there is no local sensor socket on these runtimes).
 *
 * ```ts
 * import { createUndenia } from "@undenia/ai-sdk/edge";
 *
 * const undenia = createUndenia({ endpoint: "https://gateway.example.com", token: env.UNDENIA_TOKEN });
 * const model = wrapLanguageModel({ model: openai("gpt-4o"), middleware: undenia.middleware() });
 * // ...
 * ctx.waitUntil(undenia.flush());
 * ```
 * @module
 */
import { Client } from "@undenia/sdk";

import { type CreateUndeniaOptions, makeApi } from "./api.js";
import type { ClientFactory } from "./core.js";
import { FetchTransport } from "./fetch-transport.js";

export type { Api, ClientSettings, CreateUndeniaOptions, UndeniaMiddlewareOptions, WithUndeniaOptions } from "./api.js";
export {
  type ClientFactory,
  type ConnectorStats,
  type MiddlewareOptions,
  type ToolOptions,
  Undenia,
  type UndeniaLanguageModelMiddleware,
  type UndeniaOptions,
  type WrapOptions,
} from "./core.js";
export { FetchTransport, type FetchTransportOptions } from "./fetch-transport.js";
export * from "./mapping.js";
export { VERSION } from "./version.js";

/** An environment variable when the runtime exposes `process.env` (Vercel Edge, Next.js, Bun, Deno with node compat). */
export function envVar(name: string): string | undefined {
  try {
    const env = (globalThis as { process?: { env?: Record<string, string | undefined> } }).process?.env;
    const value = env?.[name];
    return typeof value === "string" && value ? value : undefined;
  } catch {
    return undefined;
  }
}

function edgeFactory(options: CreateUndeniaOptions): ClientFactory {
  const { timeoutMs, ...settings } = options.clientOptions ?? {};
  let transport = options.transport;
  return (agentId, agentName) => {
    // Built at first use: a configuration error is counted, never thrown at import.
    transport ??= new FetchTransport(options.endpoint ?? envVar("UNDENIA_ENDPOINT") ?? "", {
      token: options.token ?? envVar("UNDENIA_TOKEN"),
      ...(timeoutMs !== undefined ? { timeoutMs } : {}),
    });
    return new Client({ agentId, agentName, transport, ...(options.onError !== undefined ? { onError: options.onError } : {}), ...settings });
  };
}

const api = makeApi(edgeFactory, () => envVar("UNDENIA_AI_SDK_VERSION"));

/** Create a recorder that sends to `undenia-gateway` with `fetch`. */
export const createUndenia = api.createUndenia;
/** The process-wide recorder (configured from `UNDENIA_ENDPOINT` and `UNDENIA_TOKEN` when the runtime exposes them). */
export const sharedUndenia = api.sharedUndenia;
/** A language model middleware for `wrapLanguageModel` that declares `llm.request` / `llm.response`. */
export const undeniaMiddleware = api.undeniaMiddleware;
/** Wrap the `execute` functions of a tool set to declare `mcp.call` / `mcp.result`. */
export const withUndenia = api.withUndenia;
/** Flush the process-wide recorder (pass the promise to `waitUntil`). */
export const flushUndenia = api.flushUndenia;
/** Flush and close the process-wide recorder. */
export const closeUndenia = api.closeUndenia;
