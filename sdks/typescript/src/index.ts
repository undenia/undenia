// SPDX-License-Identifier: Apache-2.0
/**
 * Undenia SDK for TypeScript and JavaScript.
 *
 * Works in Node.js (≥ 20.19) and in browsers for verification. Node.js
 * transports for declared events are in `@undenia/sdk/node`.
 * @module
 */
export * from "./chain.js";
export * from "./checkpoint.js";
export * from "./client.js";
export {
  ed25519Backend,
  ed25519PublicKey,
  ed25519RandomSecretKey,
  isSmallOrderEncoding,
  signEd25519,
  verifyEd25519,
} from "./ed25519.js";
export * from "./encoding.js";
export * from "./integrations.js";
export * from "./jcs.js";
export * from "./verify.js";
export { VERSION } from "./version.js";
