// SPDX-License-Identifier: Apache-2.0
/**
 * `opencode-undenia`: an OpenCode plugin that declares every tool call to
 * Undenia (`mcp.call` / `mcp.result`), and every permission prompt
 * (`approval.requested` / `approval.decided`). Only SHA-256 hashes of
 * arguments, outputs and prompts leave the OpenCode process.
 *
 * ```json
 * { "plugin": ["opencode-undenia"] }
 * ```
 *
 * This entry point exports the plugin function only (OpenCode 1.x calls every
 * exported function as a plugin). The library API is in `opencode-undenia/core`.
 * @module
 */
import { Connector, type ConnectorHooks } from "./connector.js";

/**
 * OpenCode's plugin signature, as far as this plugin uses it. It is
 * structurally compatible with `Plugin` of `@opencode-ai/plugin`, which CI
 * checks against the supported OpenCode releases (`pnpm typecheck:opencode`);
 * that package is not a dependency, so its own dependencies stay out of the
 * lock file.
 */
export type OpencodePlugin = (input: unknown, options?: Record<string, unknown>) => Promise<Partial<ConnectorHooks>>;

/** The OpenCode plugin. Options come from `opencode.json` and `UNDENIA_*` variables. */
export const UndeniaPlugin: OpencodePlugin = (_input, options) => {
  let connector: Connector;
  try {
    connector = new Connector({}, options ?? {});
  } catch (e) {
    // A misconfiguration must not stop OpenCode: report it once and record nothing.
    console.error(`opencode-undenia: disabled: ${e instanceof Error ? e.message : String(e)}`);
    return Promise.resolve({});
  }
  return Promise.resolve(connector.hooks());
};

export default UndeniaPlugin;
