// SPDX-License-Identifier: Apache-2.0
/**
 * Undenia connector for LangChain.js and LangGraph.js: declares every chat
 * model, LLM and tool call to the local Undenia sensor or to the Undenia
 * gateway, as `llm.request` / `llm.response` and `mcp.call` / `mcp.result`
 * events. Only hashes of messages, prompts, generations, tool arguments and
 * results leave the process.
 * @module
 */
export { defaultHandler, handlerFromEnv, undeniaConfig, type UndeniaConfigOptions, withMcpServer, type WithMetadata } from "./config.js";
export {
  type ClientFactory,
  type ConnectorStats,
  UndeniaCallbackHandler,
  type UndeniaCallbackHandlerOptions,
  UndeniaUnavailableError,
} from "./handler.js";
export {
  type AgentSource,
  DEFAULT_AGENT_ID,
  DEFAULT_AGENT_SOURCES,
  type DeclaredEvent,
  hashValue,
  LOCAL_SERVER,
  messageView,
  requestBody,
  responseBody,
  type RunContext,
} from "./mapping.js";
export const VERSION = "0.1.0";
