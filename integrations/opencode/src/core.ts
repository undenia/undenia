// SPDX-License-Identifier: Apache-2.0
/**
 * Library API of `opencode-undenia`: the connector, its options and the pure
 * mapping, for tests and for embedding in other OpenCode distributions.
 * @module
 */
export { Connector, type ConnectorHooks, type ConnectorStats, createConnector, StrictModeError } from "./connector.js";
export * from "./mapping.js";
export { CONFIG_KEYS, resolveOptions, type ResolvedOptions, type UndeniaOptions } from "./options.js";
export { VERSION } from "./version.js";
