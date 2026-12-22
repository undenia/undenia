// SPDX-License-Identifier: Apache-2.0
/**
 * `@undenia/openclaw`: the Undenia connector for OpenClaw, as a native
 * OpenClaw plugin (id `undenia`).
 *
 * Install it, enable it, and every model call and tool call of your OpenClaw
 * agents is declared to the local Undenia sensor or to `undenia-gateway`,
 * which chain and sign the events. Only SHA-256 hashes of prompts, answers,
 * tool arguments and results leave the process. See README.md.
 * @module
 */
import { definePluginEntry } from "openclaw/plugin-sdk/plugin-entry";

import { configSchema } from "./config.js";
import { registerConnector } from "./plugin.js";
import type { PluginApi } from "./types.js";

export { CONFIG_JSON_SCHEMA, type ConnectorConfig, parseConfig } from "./config.js";
export { blockedResult, hashValue, llmRequest, llmResponse, resolveAgent, splitTool, toHashable, toolCall, toolResult } from "./mapping.js";
export { BLOCK_REASON, type ConnectorHandle, registerConnector, TOOL_HOOK_PRIORITY } from "./plugin.js";
export { Recorder, type RecorderStats } from "./recorder.js";

export default definePluginEntry<PluginApi>({
  id: "undenia",
  name: "Undenia",
  description: "Records every model call and tool call as tamper-evident Undenia evidence (hashes only).",
  configSchema,
  register(api) {
    registerConnector(api);
  },
});
