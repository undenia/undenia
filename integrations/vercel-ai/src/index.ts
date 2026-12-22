// SPDX-License-Identifier: Apache-2.0
/**
 * Undenia connector for the Vercel AI SDK (Node.js entry point).
 *
 * ```ts
 * import { generateText, wrapLanguageModel } from "ai";
 * import { openai } from "@ai-sdk/openai";
 * import { undeniaMiddleware, withUndenia } from "@undenia/ai-sdk";
 *
 * const model = wrapLanguageModel({ model: openai("gpt-4o"), middleware: undeniaMiddleware({ agentId: "support-bot" }) });
 * const { text } = await generateText({ model, tools: withUndenia({ lookup }), prompt });
 * ```
 *
 * Events go to the local Undenia sensor, or to `undenia-gateway` when
 * `UNDENIA_ENDPOINT` is an `https://` URL. Edge runtimes get `./edge`
 * (selected automatically through the `edge-light` and `workerd` export
 * conditions).
 * @module
 */
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";

import { createClient } from "@undenia/sdk/node";

import { type CreateUndeniaOptions, makeApi } from "./api.js";
import type { ClientFactory } from "./core.js";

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

/** Version of a package as installed next to this one, or undefined when it cannot be read. */
export function packageVersion(name: string): string | undefined {
  try {
    const require = createRequire(import.meta.url);
    let dir = dirname(require.resolve(name));
    for (let i = 0; i < 6; i++) {
      try {
        const pkg = JSON.parse(readFileSync(join(dir, "package.json"), "utf8")) as { name?: unknown; version?: unknown };
        if (pkg.name === name && typeof pkg.version === "string") return pkg.version;
      } catch {
        // no package.json at this level
      }
      dir = dirname(dir);
    }
  } catch {
    // not resolvable from here
  }
  return undefined;
}

function nodeFactory(options: CreateUndeniaOptions): ClientFactory {
  const settings = options.clientOptions ?? {};
  return (agentId, agentName) =>
    createClient({
      agentId,
      agentName,
      ...(options.endpoint !== undefined ? { endpoint: options.endpoint } : {}),
      ...(options.token !== undefined ? { token: options.token } : {}),
      ...(options.transport !== undefined ? { transport: options.transport } : {}),
      ...(options.onError !== undefined ? { onError: options.onError } : {}),
      ...settings,
    });
}

let aiVersion: string | null | undefined;

const api = makeApi(nodeFactory, () => {
  if (aiVersion === undefined) aiVersion = packageVersion("ai") ?? null;
  return aiVersion ?? undefined;
});

/**
 * Create a recorder. Each recorder owns one SDK client per agent id;
 * `undeniaMiddleware` and `withUndenia` use a process-wide recorder unless
 * given one.
 */
export const createUndenia = api.createUndenia;
/** The process-wide recorder (configured from `UNDENIA_ENDPOINT` and `UNDENIA_TOKEN`). */
export const sharedUndenia = api.sharedUndenia;
/** A language model middleware for `wrapLanguageModel` that declares `llm.request` / `llm.response`. */
export const undeniaMiddleware = api.undeniaMiddleware;
/** Wrap the `execute` functions of a tool set to declare `mcp.call` / `mcp.result`. */
export const withUndenia = api.withUndenia;
/** Flush the process-wide recorder. */
export const flushUndenia = api.flushUndenia;
/** Flush and close the process-wide recorder. */
export const closeUndenia = api.closeUndenia;
