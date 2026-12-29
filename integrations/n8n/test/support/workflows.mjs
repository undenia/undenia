// SPDX-License-Identifier: Apache-2.0
/**
 * n8n workflows and credentials used by the integration tests, the capture
 * script and the end-to-end script.
 *
 * Two workflows, run by a real `n8n start` through their production webhooks
 * (the way n8n runs agents in production, and the only way to get a streamed
 * model call and n8n's OpenTelemetry traces):
 *
 * - "Undenia AI scenarios": one Webhook trigger per scenario, each starting an
 *   AI Agent whose OpenAI Chat Model goes through `undenia-gateway`, with the
 *   tools the scenario needs (Code tools, an MCP Client Tool also through the
 *   gateway);
 * - "Undenia payment approval": the `Undenia` community node declares a tool
 *   call and an approval.
 *
 * Node versions follow the n8n under test (see `nodeVersions`).
 */
import { n8nAtLeast } from "./n8n.mjs";

export const PROMPT = "PROMPT-MARK-7731 what is the payroll of carol";
export const SYSTEM = "SYSTEM-MARK-7732 you are the payroll assistant";
export const TOOL_RESULT = "TOOL-RESULT-MARK-8841 carol earns 4200";
export const TOOL_ERROR = "TOOL-ERROR-MARK-8842 dave's address is unknown";
export const APPROVER_EMAIL = "carol.approver@example.com";
export const COMMUNITY_ARGS = "COMMUNITY-ARG-MARK-9951 pay carol 4200";
export const COMMUNITY_RESULT = "COMMUNITY-RESULT-MARK-9952 payment sent to carol";

/** Credential ids (stable, so that workflows can reference them). */
export const CRED = { openai: "UndOpenAiCred01", mcp: "UndMcpBearer001", undenia: "UndUndeniaCred1" };

/** Workflow ids (n8n wants 16 alphanumeric characters). */
export const WF = { ai: "UndWfAiScenario1", community: "UndWfCommunity01" };

/** The scenarios of the AI workflow (each is a webhook path `undenia-<name>`). */
export const SCENARIOS = ["generate", "stream", "chat", "tool", "tool-error", "mcp", "mcp-error", "model-error"];

/** The community node's type: `CUSTOM.undenia` when loaded from N8N_CUSTOM_EXTENSIONS. */
export const UNDENIA_TYPE = process.env.UNDENIA_N8N_NODE_TYPE ?? "CUSTOM.undenia";

export function nodeVersions() {
  return {
    agent: n8nAtLeast(2, 0) ? 3.1 : 3,
    lmChatOpenAi: 1.3,
    mcpClientTool: n8nAtLeast(2, 0) ? 1.4 : 1.2,
    toolCode: 1.3,
    webhook: n8nAtLeast(2, 0) ? 2.3 : 2.1,
  };
}

/** Credentials: OpenAI through the gateway, a Bearer credential for MCP, the Undenia credential. */
export function credentials({ gatewayUrl, token, undeniaUrl = gatewayUrl, undeniaToken = token, ignoreSslIssues = false }) {
  return [
    {
      id: CRED.openai,
      name: "OpenAI through Undenia gateway",
      type: "openAiApi",
      data: { apiKey: token, url: `${gatewayUrl}/openai/v1` },
    },
    {
      id: CRED.mcp,
      name: "Undenia gateway token (MCP)",
      type: "httpBearerAuth",
      data: { token },
    },
    undeniaCredential(CRED.undenia, { url: undeniaUrl, token: undeniaToken, ignoreSslIssues }),
  ];
}

/** An Undenia credential (gateway URL and token). */
export function undeniaCredential(id, { url, token, ignoreSslIssues = false }) {
  return { id, name: `Undenia ${id}`, type: "undeniaApi", data: { url, token, ignoreSslIssues } };
}

function webhook(path, y, { stream = false } = {}) {
  return {
    id: `n-hook-${path}`,
    name: `Webhook ${path}`,
    type: "n8n-nodes-base.webhook",
    typeVersion: nodeVersions().webhook,
    position: [0, y],
    webhookId: `undenia-${path}`,
    parameters: { httpMethod: "POST", path: `undenia-${path}`, responseMode: stream ? "streaming" : "lastNode", options: {} },
  };
}

function chatModel(name, y, { model = "gpt-4.1-mini", responsesApi = true } = {}) {
  return {
    id: `n-model-${name}`,
    name: `Model ${name}`,
    type: "@n8n/n8n-nodes-langchain.lmChatOpenAi",
    typeVersion: nodeVersions().lmChatOpenAi,
    position: [200, y + 200],
    parameters: { model: { __rl: true, mode: "id", value: model }, responsesApiEnabled: responsesApi, options: { maxRetries: 0 } },
    credentials: { openAiApi: { id: CRED.openai, name: "OpenAI through Undenia gateway" } },
  };
}

function agent(name, y, prompt, { stream = false } = {}) {
  return {
    id: `n-agent-${name}`,
    name: `Agent ${name}`,
    type: "@n8n/n8n-nodes-langchain.agent",
    typeVersion: nodeVersions().agent,
    position: [400, y],
    parameters: { promptType: "define", text: prompt, options: { systemMessage: SYSTEM, maxIterations: 5, enableStreaming: stream } },
  };
}

/** A Code tool: n8n names the tool after the node. */
function codeTool(name, code, x) {
  return {
    id: `n-tool-${name}`,
    name,
    type: "@n8n/n8n-nodes-langchain.toolCode",
    typeVersion: nodeVersions().toolCode,
    position: [x, -300],
    parameters: {
      name,
      description: `The ${name} tool.`,
      language: "javaScript",
      jsCode: code,
      specifyInputSchema: true,
      schemaType: "manual",
      inputSchema: JSON.stringify({ type: "object", properties: { query: { type: "string" } }, required: ["query"] }),
    },
  };
}

/** The MCP Client Tool, through the gateway's MCP proxy; n8n prefixes its tools with the node name. */
function mcpTool(gatewayUrl) {
  return {
    id: "n-mcp",
    name: "notes",
    type: "@n8n/n8n-nodes-langchain.mcpClientTool",
    typeVersion: nodeVersions().mcpClientTool,
    position: [1000, -300],
    parameters: { endpointUrl: `${gatewayUrl}/mcp/notes`, serverTransport: "httpStreamable", authentication: "bearerAuth", include: "all", options: {} },
    credentials: { httpBearerAuth: { id: CRED.mcp, name: "Undenia gateway token (MCP)" } },
  };
}

/** The AI workflow: one branch (webhook, agent, model) per scenario, tools shared. */
export function aiWorkflow({ gatewayUrl }) {
  const nodes = [];
  const connections = {};
  const tools = {
    lookup: codeTool("lookup", `return ${JSON.stringify(TOOL_RESULT)};`, 600),
    broken: codeTool("broken", `throw new Error(${JSON.stringify(TOOL_ERROR)});`, 800),
    notes: mcpTool(gatewayUrl),
  };
  const toolUsers = { lookup: [], broken: [], notes: [] };
  let y = 0;
  const branch = (name, { scenario = "none", stream = false, model = {}, use = [] } = {}) => {
    y += 400;
    const a = agent(name, y, `SCENARIO:${scenario} ${PROMPT}`, { stream });
    const m = chatModel(name, y, model);
    nodes.push(webhook(name, y, { stream }), a, m);
    connections[`Webhook ${name}`] = { main: [[{ node: a.name, type: "main", index: 0 }]] };
    connections[m.name] = { ai_languageModel: [[{ node: a.name, type: "ai_languageModel", index: 0 }]] };
    for (const t of use) toolUsers[t].push(a.name);
  };
  branch("generate");
  branch("stream", { stream: true });
  branch("chat", { model: { responsesApi: false } });
  branch("tool", { scenario: "lookup", use: ["lookup"] });
  branch("tool-error", { scenario: "broken", use: ["broken"] });
  branch("mcp", { scenario: "mcp", use: ["notes"] });
  branch("mcp-error", { scenario: "mcp-error", use: ["notes"] });
  branch("model-error", { model: { model: "fail-model" } });
  for (const [name, users] of Object.entries(toolUsers)) {
    nodes.push(tools[name]);
    connections[name] = { ai_tool: [users.map((u) => ({ node: u, type: "ai_tool", index: 0 }))] };
  }
  return { id: WF.ai, name: "Undenia AI scenarios", nodes, connections, settings: { executionOrder: "v1" }, active: false, pinData: {} };
}

/**
 * The community node workflow: declares a tool call, then an approval.
 * `name` makes the workflow id, the webhook path and the credential it uses
 * (`credentialId`) distinct, to run several variants in one n8n.
 */
export function communityWorkflow({ name = "community", id = WF.community, strict = false, credentialId = CRED.undenia } = {}) {
  const cred = { undeniaApi: { id: credentialId, name: `Undenia ${credentialId}` } };
  const nodes = [
    webhook(name, 0),
    {
      id: "n-set",
      name: "Payment",
      type: "n8n-nodes-base.set",
      typeVersion: 3.4,
      position: [200, 0],
      parameters: { mode: "raw", jsonOutput: JSON.stringify({ request: COMMUNITY_ARGS, response: COMMUNITY_RESULT, approver: APPROVER_EMAIL }), options: {} },
    },
    {
      id: "n-undenia-tool",
      name: "Declare payment",
      type: UNDENIA_TYPE,
      typeVersion: 1,
      position: [400, 0],
      parameters: {
        resource: "toolCall",
        operation: "declare",
        tool: "send_payment",
        server: "bank:http",
        args: "={{ $json.request }}",
        result: "={{ $json.response }}",
        options: { strict, includeStatus: true },
      },
      credentials: cred,
    },
    {
      id: "n-undenia-approval",
      name: "Declare approval",
      type: UNDENIA_TYPE,
      typeVersion: 1,
      position: [600, 0],
      parameters: {
        resource: "approval",
        operation: "decide",
        action: "send_payment",
        decision: "approved",
        approverIdentity: "={{ $('Payment').item.json.approver }}",
        approverRole: "finance-manager",
        options: { strict, includeStatus: true },
      },
      credentials: cred,
    },
  ];
  const connections = {
    [`Webhook ${name}`]: { main: [[{ node: "Payment", type: "main", index: 0 }]] },
    Payment: { main: [[{ node: "Declare payment", type: "main", index: 0 }]] },
    "Declare payment": { main: [[{ node: "Declare approval", type: "main", index: 0 }]] },
  };
  return { id, name: `Undenia payment approval (${name})`, nodes, connections, settings: { executionOrder: "v1" }, active: false, pinData: {} };
}
