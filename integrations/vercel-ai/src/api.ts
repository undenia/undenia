// SPDX-License-Identifier: Apache-2.0
/**
 * The public helpers shared by the Node.js and edge entry points; each entry
 * passes its own way of building SDK clients.
 * @module
 */
import type { Transport } from "@undenia/sdk";

import { type ClientFactory, type MiddlewareOptions, type ToolOptions, Undenia, type UndeniaLanguageModelMiddleware, type UndeniaOptions } from "./core.js";

/** SDK client settings passed to each client (queue size, timeouts...). */
export interface ClientSettings {
  queueSize?: number;
  batchSize?: number;
  flushIntervalMs?: number;
  maxRetries?: number;
  /** Per-request timeout of the transport, in milliseconds. */
  timeoutMs?: number;
}

/** Options of `createUndenia`. */
export interface CreateUndeniaOptions extends Omit<UndeniaOptions, "clientFactory"> {
  /**
   * Where events go. Node.js: `unix://…`, `pipe://…` or `https://…`, default
   * `UNDENIA_ENDPOINT`, then the local sensor. Edge: `https://…` (the
   * gateway), default `UNDENIA_ENDPOINT`.
   */
  endpoint?: string;
  /** Gateway bearer token; default `UNDENIA_TOKEN`. */
  token?: string;
  /** A transport of your own (replaces `endpoint` and `token`). */
  transport?: Transport;
  clientOptions?: ClientSettings;
  /** Build the SDK clients yourself (replaces `endpoint`, `token`, `transport` and `clientOptions`). */
  clientFactory?: ClientFactory;
}

/** Options of `undeniaMiddleware`: those of {@link Undenia.middleware}, plus the recorder to use. */
export interface UndeniaMiddlewareOptions extends MiddlewareOptions {
  /** Recorder to use (default: the process-wide recorder, configured from the environment). */
  undenia?: Undenia;
}

/** Options of `withUndenia`: those of {@link Undenia.tools}, plus the recorder to use. */
export interface WithUndeniaOptions extends ToolOptions {
  undenia?: Undenia;
}

/** The helpers of one entry point. */
export interface Api {
  createUndenia: (options?: CreateUndeniaOptions) => Undenia;
  sharedUndenia: () => Undenia;
  undeniaMiddleware: (options?: UndeniaMiddlewareOptions) => UndeniaLanguageModelMiddleware;
  withUndenia: <T extends Record<string, unknown>>(tools: T, options?: WithUndeniaOptions) => T;
  flushUndenia: (timeoutMs?: number) => Promise<boolean>;
  closeUndenia: (timeoutMs?: number) => Promise<boolean>;
}

/** Build the helpers from a default client factory and the AI SDK version this runtime can see. */
export function makeApi(defaults: (options: CreateUndeniaOptions) => ClientFactory, aiVersion: () => string | undefined): Api {
  let shared: Undenia | undefined;
  const createUndenia = (options: CreateUndeniaOptions = {}): Undenia => {
    const { defaultAgentId, onError, maxClients, maxStreamBytes, clientFactory } = options;
    return new Undenia({
      ...(defaultAgentId !== undefined ? { defaultAgentId } : {}),
      ...(onError !== undefined ? { onError } : {}),
      ...(maxClients !== undefined ? { maxClients } : {}),
      ...(maxStreamBytes !== undefined ? { maxStreamBytes } : {}),
      aiVersion: options.aiVersion ?? aiVersion(),
      clientFactory: clientFactory ?? defaults(options),
    });
  };
  const sharedUndenia = (): Undenia => (shared ??= createUndenia());
  return {
    createUndenia,
    sharedUndenia,
    undeniaMiddleware: (options = {}) => {
      const { undenia, ...rest } = options;
      return (undenia ?? sharedUndenia()).middleware(rest);
    },
    withUndenia: <T extends Record<string, unknown>>(tools: T, options: WithUndeniaOptions = {}): T => {
      const { undenia, ...rest } = options;
      return (undenia ?? sharedUndenia()).tools(tools, rest);
    },
    flushUndenia: (timeoutMs) => (shared ? shared.flush(timeoutMs) : Promise.resolve(true)),
    closeUndenia: (timeoutMs) => (shared ? shared.close(timeoutMs) : Promise.resolve(true)),
  };
}
