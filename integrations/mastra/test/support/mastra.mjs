// SPDX-License-Identifier: Apache-2.0
/**
 * A small real Mastra application for the tests, the capture script and the
 * end-to-end script: a payroll agent with a local tool and a failing tool, an
 * agent whose model always fails, a workflow whose step calls the agent, and
 * (Mastra ≥ 1.83, where @mastra/mcp runs) an agent with the tools of a local
 * MCP server. Models are reached through an OpenAI-compatible URL (the fake
 * provider, or undenia-gateway in front of it): no network, no real key.
 */
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { Mastra } from "@mastra/core";
import { Agent } from "@mastra/core/agent";
import { createTool } from "@mastra/core/tools";
import { createStep, createWorkflow } from "@mastra/core/workflows";
import { Observability } from "@mastra/observability";
import { z } from "zod";

import { FAIL_MODEL } from "./fake-provider.mjs";

export const PROMPT = "PROMPT-MARK-7781 what is the payroll of carol";
export const INSTRUCTIONS = "INSTRUCTIONS-MARK-4410 you are a payroll assistant";
export const TOOL_RESULT = "RESULT-MARK-3302 carol earns 4200";
export const TOOL_ERROR = "BOOM-MARK-7710 cannot read dave's file";
export const WORKFLOW_INPUT = "WF-INPUT-MARK-9001 quarterly payroll";
/** Scenarios that every supported Mastra release runs. */
export const SCENARIOS = ["generate", "stream", "tool-error", "model-error", "workflow", "hidden"];
const here = dirname(fileURLToPath(import.meta.url));

/** Version of the installed @mastra/core. */
export function mastraCoreVersion() {
  const require = createRequire(import.meta.url);
  let dir = dirname(require.resolve("@mastra/core"));
  for (let i = 0; i < 6; i++, dir = dirname(dir)) {
    try {
      const pkg = JSON.parse(readFileSync(join(dir, "package.json"), "utf8"));
      if (pkg.name === "@mastra/core") return pkg.version;
    } catch {
      // keep looking up
    }
  }
  return "0.0.0";
}

/** @mastra/mcp 2.x needs @mastra/core ≥ 1.83. */
export function mcpSupported() {
  const [major, minor] = mastraCoreVersion().split(".").map(Number);
  return major > 1 || (major === 1 && minor >= 83);
}

const lookup = createTool({
  id: "lookup",
  description: "Look a salary up.",
  inputSchema: z.object({ query: z.string() }),
  execute: async ({ query }) => ({ answer: `${TOOL_RESULT} (${query})` }),
});

const broken = createTool({
  id: "broken",
  description: "A tool that fails.",
  inputSchema: z.object({ query: z.string() }),
  execute: async () => {
    throw new Error(TOOL_ERROR);
  },
});

/** Start the local MCP server through Mastra's MCPClient; returns { tools, disconnect }. */
export async function startMcp() {
  const { MCPClient } = await import("@mastra/mcp");
  const client = new MCPClient({ id: `notes-${process.pid}-${Date.now()}`, servers: { notes: { command: process.execPath, args: [join(here, "mcp-server.mjs")] } } });
  const tools = await client.listTools();
  return { tools, disconnect: () => client.disconnect() };
}

/**
 * Build the application. `providerUrl` is an OpenAI-compatible base URL,
 * `apiKey` what Mastra sends as the bearer (a gateway token in the e2e).
 *
 * @param {{ providerUrl: string, apiKey?: string, exporters: any[], mcpTools?: Record<string, any> | undefined }} options
 */
export function buildMastra({ providerUrl, apiKey = "test-key-not-secret", exporters, mcpTools }) {
  const model = (name = "gpt-test") => ({ id: `openai/${name}`, url: providerUrl, apiKey, api: "chat" });
  const payroll = new Agent({ id: "payroll-agent", name: "Payroll Agent", instructions: INSTRUCTIONS, model: model(), tools: { lookup, broken } });
  const failing = new Agent({ id: "failing-agent", name: "Failing Agent", instructions: INSTRUCTIONS, model: model(FAIL_MODEL) });
  const agents = { payroll, failing };
  if (mcpTools) agents.notes = new Agent({ id: "notes-agent", name: "Notes Agent", instructions: INSTRUCTIONS, model: model(), tools: { ...mcpTools } });
  const ask = createStep({
    id: "ask-payroll",
    inputSchema: z.object({ question: z.string() }),
    outputSchema: z.object({ answer: z.string() }),
    execute: async ({ inputData, mastra }) => {
      const result = await mastra.getAgent("payroll").generate(`SCENARIO:lookup ${inputData.question}`, { modelSettings: { maxRetries: 0 } });
      return { answer: result.text };
    },
  });
  const desk = createWorkflow({
    id: "payroll-desk",
    inputSchema: z.object({ question: z.string() }),
    outputSchema: z.object({ answer: z.string() }),
  })
    .then(ask)
    .commit();
  return new Mastra({
    agents,
    workflows: { desk },
    logger: false,
    observability: new Observability({ configs: { undenia: { serviceName: "payroll-app", exporters } } }),
  });
}

/** Run one scenario; returns the final text, or the name of the error Mastra raised. */
export async function runScenario(mastra, name) {
  const settings = { modelSettings: { maxRetries: 0 } };
  try {
    switch (name) {
      case "generate":
        return (await mastra.getAgent("payroll").generate(`SCENARIO:lookup ${PROMPT}`, settings)).text;
      case "stream": {
        const stream = await mastra.getAgent("payroll").stream(`SCENARIO:lookup ${PROMPT}`, settings);
        return await stream.text;
      }
      case "tool-error":
        return (await mastra.getAgent("payroll").generate(`SCENARIO:broken ${PROMPT}`, settings)).text;
      case "model-error":
        return (await mastra.getAgent("failing").generate(`SCENARIO:none ${PROMPT}`, settings)).text;
      case "workflow": {
        const run = await mastra.getWorkflow("desk").createRun();
        const result = await run.start({ inputData: { question: WORKFLOW_INPUT } });
        return result.status;
      }
      case "hidden":
        return (
          await mastra
            .getAgent("payroll")
            .generate(`SCENARIO:lookup ${PROMPT}`, { ...settings, tracingOptions: { hideInput: true, hideOutput: true } })
        ).text;
      case "mcp":
        return (await mastra.getAgent("notes").generate(`SCENARIO:mcp ${PROMPT}`, settings)).text;
      default:
        throw new RangeError(`unknown scenario ${name}`);
    }
  } catch (e) {
    return e instanceof Error ? `error:${e.name}` : "error";
  }
}

/** Records every tracing event as plain JSON (the fixture format). */
export class Recorder {
  name = "recorder";
  events = [];
  exportTracingEvent(event) {
    this.events.push({ type: event.type, span: JSON.parse(JSON.stringify(event.exportedSpan)) });
    return Promise.resolve();
  }
  flush() {
    return Promise.resolve();
  }
  shutdown() {
    return Promise.resolve();
  }
}
