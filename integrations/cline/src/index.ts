// SPDX-License-Identifier: Apache-2.0
/**
 * `@undenia/cline-hooks`: Cline `PreToolUse` / `PostToolUse` hooks that declare
 * every tool call as Undenia evidence (hashes only). Most users only need the
 * `undenia-cline-hooks` command; these exports are for tests and tooling.
 * @module
 */
export {
  CONFIG_FILE,
  ConfigError,
  configToJson,
  defaultConfigPath,
  defaultStateDir,
  type HookConfig,
  loadConfig,
  parseConfig,
  readTokenFile,
  resolveToken,
} from "./config.js";
export { ALLOW, type ClientFactory, type HookOutcome, runHook, type RunHookOptions } from "./hook.js";
export { check, type CheckReport, globalHooksDir, hookScript, install, readMcpServers, uninstall } from "./install.js";
export { buildEvents, type DeclaredEvent, hashValue, LOCAL_SERVER, type MapOptions, MODES, type Mode, toolFacts } from "./mapping.js";
export { VERSION } from "./version.js";
