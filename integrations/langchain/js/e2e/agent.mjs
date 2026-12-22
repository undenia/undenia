// SPDX-License-Identifier: Apache-2.0
// The LangGraph.js side of the end-to-end check (../../e2e/run.py --js).
//
// A LangGraph.js agent with ChatOpenAI pointed at undenia-gateway and a local
// tool, recorded by @undenia/langchain (built: `pnpm build`). The Python
// script starts the gateway and the fake provider, runs this file with
// GATEWAY_URL, UNDENIA_ENDPOINT, UNDENIA_TOKEN, UNDENIA_CA_FILE and the marker
// strings in the environment, then checks the exported chain.
import { createServer } from "node:net";

import { HumanMessage } from "@langchain/core/messages";
import { tool } from "@langchain/core/tools";
import { MessagesAnnotation, START, StateGraph } from "@langchain/langgraph";
import { ToolNode, toolsCondition } from "@langchain/langgraph/prebuilt";
import { ChatOpenAI } from "@langchain/openai";
import { z } from "zod";

import { UndeniaCallbackHandler, UndeniaUnavailableError, undeniaConfig } from "../dist/index.js";

const env = process.env;
const lookupSalary = tool(async ({ employee }) => `${env.TOOL_RESULT} for ${employee}`, {
  name: "lookup_salary",
  description: "Look up the salary of an employee.",
  schema: z.object({ employee: z.string() }),
});

const model = (name, streaming = false) =>
  new ChatOpenAI({ model: name, apiKey: env.UNDENIA_TOKEN, configuration: { baseURL: `${env.GATEWAY_URL}/openai/v1` }, maxRetries: 0, streaming });

function graph(llm, name) {
  const bound = llm.bindTools([lookupSalary]);
  return new StateGraph(MessagesAnnotation)
    .addNode("agent", async (state) => ({ messages: [await bound.invoke(state.messages)] }))
    .addNode("tools", new ToolNode([lookupSalary]))
    .addEdge(START, "agent")
    .addConditionalEdges("agent", toolsCondition)
    .addEdge("tools", "agent")
    .compile({ name });
}

const handler = new UndeniaCallbackHandler({ clientOptions: { flushIntervalMs: 100 } });
const inputs = { messages: [new HumanMessage(env.PROMPT_TEXT)] };
const out = await graph(model("gpt-js"), "js-agent").invoke(inputs, { callbacks: [handler], configurable: { thread_id: env.THREAD_ID } });
if (out.messages.at(-1).content !== env.ANSWER_TEXT) throw new Error("unexpected answer");
const stream = await graph(model("gpt-js-stream", true), "js-agent-stream").stream(inputs, {
  ...undeniaConfig("js-streaming-agent", { handler }),
  streamMode: "messages",
});
let chunks = 0;
for await (const chunk of stream) if (chunk) chunks++;
if (!chunks) throw new Error("nothing streamed");
let failed = false;
try {
  await model("always-fails").invoke(env.PROMPT_TEXT, { callbacks: [handler] });
} catch {
  failed = true;
}
if (!failed) throw new Error("the failing model did not fail");
// Strict mode, Undenia up: the declaration is accepted by the gateway before the call.
const strictUp = new UndeniaCallbackHandler({ strict: true, clientOptions: { flushIntervalMs: 100 } });
const strictReply = await model("gpt-js-strict").invoke(env.PROMPT_TEXT, { callbacks: [strictUp] });
if (strictReply.content !== env.ANSWER_TEXT) throw new Error("strict mode: unexpected answer");
if (!(await strictUp.flush(10_000))) throw new Error("strict mode: flush timed out");
const strictStats = strictUp.stats;
await strictUp.close();
if (strictStats.strictDeclared !== 1 || strictStats.errors) throw new Error(`strict mode up: ${JSON.stringify(strictStats)}`);
// Strict mode, Undenia down (nothing listens): the call is refused and never reaches the gateway.
const deadPort = await new Promise((resolve) => {
  const s = createServer();
  s.listen(0, "127.0.0.1", () => {
    const { port } = s.address();
    s.close(() => resolve(port));
  });
});
const strictDown = new UndeniaCallbackHandler({ endpoint: `https://localhost:${deadPort}`, strict: true, onError: () => undefined });
let refused = false;
const quiet = console.error;
console.error = () => undefined; // LangChain logs the handler error it re-raises
try {
  await model("gpt-js-strict-down").invoke(env.PROMPT_TEXT, { callbacks: [strictDown] });
} catch (e) {
  refused = e instanceof UndeniaUnavailableError;
} finally {
  console.error = quiet;
}
await strictDown.close(100);
if (!refused) throw new Error("strict mode: the call was not refused with Undenia down");
if (!(await handler.flush(10_000))) throw new Error("flush timed out");
const stats = handler.stats;
await handler.close();
console.log(JSON.stringify(stats));
if (stats.errors || stats.rejected || stats.droppedAfterRetries) process.exit(1);
