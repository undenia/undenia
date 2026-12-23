// SPDX-License-Identifier: Apache-2.0
/** Parameters of the Undenia node (n8n node description). */
import type { INodeProperties } from "n8n-workflow";

const toolCall = { resource: ["toolCall"] };
const approval = { resource: ["approval"] };

export const properties: INodeProperties[] = [
  {
    displayName: "Resource",
    name: "resource",
    type: "options",
    noDataExpression: true,
    default: "toolCall",
    options: [
      { name: "Tool Call", value: "toolCall", description: "A call to a tool or an external system that the workflow made" },
      { name: "Approval", value: "approval", description: "A human approval asked or given in the workflow" },
    ],
  },
  {
    displayName: "Operation",
    name: "operation",
    type: "options",
    noDataExpression: true,
    default: "declare",
    displayOptions: { show: toolCall },
    options: [
      {
        name: "Declare",
        value: "declare",
        description: "Declare a tool call and its result (hashes only)",
        action: "Declare a tool call",
      },
    ],
  },
  {
    displayName: "Operation",
    name: "operation",
    type: "options",
    noDataExpression: true,
    default: "decide",
    displayOptions: { show: approval },
    options: [
      { name: "Request", value: "request", description: "Declare that an approval was asked", action: "Declare an approval request" },
      { name: "Decide", value: "decide", description: "Declare the decision on an approval", action: "Declare an approval decision" },
    ],
  },

  // -- tool call --------------------------------------------------------------------------------
  {
    displayName: "Tool",
    name: "tool",
    type: "string",
    required: true,
    default: "",
    placeholder: "e.g. send_payment",
    description: "Name of the tool or action, as you want it in the evidence",
    displayOptions: { show: toolCall },
  },
  {
    displayName: "Server",
    name: "server",
    type: "string",
    default: "n8n:local",
    description: "MCP server name, or a label for the system called. Keep n8n:local for a step that runs inside n8n.",
    displayOptions: { show: toolCall },
  },
  {
    displayName: "Events",
    name: "events",
    type: "options",
    default: "callAndResult",
    description: "Which events to declare. Split the call and its result over two nodes with the same Call ID.",
    displayOptions: { show: toolCall },
    options: [
      { name: "Call and Result", value: "callAndResult" },
      { name: "Call Only", value: "callOnly" },
      { name: "Result Only", value: "resultOnly" },
    ],
  },
  {
    displayName: "Arguments",
    name: "args",
    type: "string",
    default: "",
    placeholder: "e.g. {{ $('HTTP Request').params }}",
    description: "What was sent to the tool. Only its SHA-256 leaves n8n.",
    displayOptions: { show: toolCall },
  },
  {
    displayName: "Result",
    name: "result",
    type: "string",
    default: "={{ $json }}",
    description: "What the tool returned. Only its SHA-256 leaves n8n.",
    displayOptions: { show: { ...toolCall, events: ["callAndResult", "resultOnly"] } },
  },
  {
    displayName: "Call ID",
    name: "callId",
    type: "string",
    default: "",
    description: "Ties the result to its call. Leave empty to generate one.",
    displayOptions: { show: toolCall },
  },
  {
    displayName: "Failed",
    name: "isError",
    type: "boolean",
    default: false,
    description: "Whether the tool call failed",
    displayOptions: { show: { ...toolCall, events: ["callAndResult", "resultOnly"] } },
  },
  {
    displayName: "Error Code",
    name: "error",
    type: "string",
    default: "",
    placeholder: "e.g. HTTP_502",
    description: "A short error class or code, written in clear. Never put an error message here: it can carry content.",
    displayOptions: { show: { ...toolCall, isError: [true] } },
  },

  // -- approval --------------------------------------------------------------------------------
  {
    displayName: "Action",
    name: "action",
    type: "string",
    required: true,
    default: "",
    placeholder: "e.g. send_payment",
    description: "What the approval is about",
    displayOptions: { show: approval },
  },
  {
    displayName: "Request ID",
    name: "requestId",
    type: "string",
    default: "={{ $execution.id }}",
    description: "Ties the decision to its request. The execution ID by default.",
    displayOptions: { show: approval },
  },
  {
    displayName: "Decision",
    name: "decision",
    type: "options",
    default: "approved",
    displayOptions: { show: { ...approval, operation: ["decide"] } },
    options: [
      { name: "Approved", value: "approved" },
      { name: "Rejected", value: "rejected" },
      { name: "Expired", value: "expired" },
    ],
  },
  {
    displayName: "Approver Identity",
    name: "approverIdentity",
    type: "string",
    default: "",
    placeholder: "e.g. {{ $json.approver_email }}",
    description: "Who approves (an e-mail, a user ID). Only its SHA-256 leaves n8n, after trimming and lower-casing.",
    displayOptions: { show: approval },
  },
  {
    displayName: "Approver Role",
    name: "approverRole",
    type: "string",
    default: "",
    placeholder: "e.g. finance-manager",
    description: "A role or label written in clear. Never a name or an e-mail.",
    displayOptions: { show: approval },
  },

  // -- options ---------------------------------------------------------------------------------
  {
    displayName: "Options",
    name: "options",
    type: "collection",
    placeholder: "Add Option",
    default: {},
    options: [
      {
        displayName: "Agent ID",
        name: "agentId",
        type: "string",
        default: "",
        description: "The agent the events claim to come from. Default: n8n-workflow-&lt;workflow ID&gt;.",
      },
      {
        displayName: "Include Status",
        name: "includeStatus",
        type: "boolean",
        default: false,
        description: "Whether to add an undenia field to each output item with the delivery status",
      },
      {
        displayName: "Strict",
        name: "strict",
        type: "boolean",
        default: false,
        description:
          "Whether to wait until the gateway recorded the events and fail the node otherwise. Off: the events are sent in the background and the workflow never waits.",
      },
      {
        displayName: "Timeout (Ms)",
        name: "timeout",
        type: "number",
        default: 2000,
        typeOptions: { minValue: 100, maxValue: 30000 },
        description: "How long to wait for the gateway, in milliseconds",
      },
    ],
  },
];
