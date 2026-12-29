// SPDX-License-Identifier: Apache-2.0
/**
 * Undenia node for n8n: declares tool calls and approvals of a workflow to
 * `undenia-gateway` (`POST /v1/declared`), which chains them, signs them and
 * attributes them to its gateway token. Only hashes of arguments, results and
 * approver identities leave n8n.
 *
 * Failure behaviour: by default the events are sent in the background and the
 * node returns at once, whatever happens to the gateway; a failure is counted
 * and logged (error class only). With the Strict option the node waits (at
 * most Timeout) and fails when the gateway did not record the events, so that
 * the workflow does not go on without its evidence; n8n's own "On Error"
 * setting then decides what happens next.
 */
import {
  type IDataObject,
  type IExecuteFunctions,
  type INodeExecutionData,
  type INodeType,
  type INodeTypeDescription,
  NodeConnectionTypes,
  NodeOperationError,
} from "n8n-workflow";

import { properties } from "./description";
import { deliver, type DeliveryOptions, stats } from "./delivery";
import {
  approvalDecidedEvent,
  approvalRequestedEvent,
  type Context,
  type DeclaredKind,
  type Envelope,
  envelope,
  label,
  toolCallEvents,
} from "./evidence";

interface NodeOptions {
  agentId?: string;
  includeStatus?: boolean;
  strict?: boolean;
  timeout?: number;
}

function str(ctx: IExecuteFunctions, name: string, i: number, fallback = ""): string {
  const v = ctx.getNodeParameter(name, i, fallback);
  return typeof v === "string" ? v : label(v);
}

/** The events of one input item. */
export function itemEvents(ctx: IExecuteFunctions, i: number, where: Context): [DeclaredKind, Record<string, unknown>][] {
  const resource = str(ctx, "resource", i, "toolCall");
  const operation = str(ctx, "operation", i, "declare");
  if (resource === "toolCall") {
    const events = str(ctx, "events", i, "callAndResult") as "callAndResult" | "callOnly" | "resultOnly";
    const withResult = events !== "callOnly";
    const isError = withResult && ctx.getNodeParameter("isError", i, false) === true;
    return toolCallEvents(
      {
        tool: str(ctx, "tool", i),
        server: str(ctx, "server", i, "n8n:local"),
        callId: str(ctx, "callId", i),
        args: ctx.getNodeParameter("args", i, ""),
        result: withResult ? ctx.getNodeParameter("result", i, "") : null,
        events,
        isError,
        error: isError ? str(ctx, "error", i) : "",
      },
      where,
    );
  }
  const input = {
    requestId: str(ctx, "requestId", i),
    action: str(ctx, "action", i),
    decision: operation === "decide" ? str(ctx, "decision", i, "approved") : "pending",
    approverIdentity: ctx.getNodeParameter("approverIdentity", i, ""),
    approverRole: str(ctx, "approverRole", i),
  };
  return [operation === "request" ? approvalRequestedEvent(input, where) : approvalDecidedEvent(input, where)];
}

export class Undenia implements INodeType {
  description: INodeTypeDescription = {
    displayName: "Undenia",
    name: "undenia",
    icon: { light: "file:undenia.svg", dark: "file:undenia.dark.svg" },
    group: ["output"],
    version: 1,
    subtitle: '={{ $parameter["operation"] + ": " + $parameter["resource"] }}',
    description: "Record tool calls and approvals of a workflow as tamper-evident Undenia evidence (hashes only)",
    defaults: { name: "Undenia" },
    inputs: [NodeConnectionTypes.Main],
    outputs: [NodeConnectionTypes.Main],
    usableAsTool: true,
    credentials: [{ name: "undeniaApi", required: true }],
    properties,
  };

  async execute(this: IExecuteFunctions): Promise<INodeExecutionData[][]> {
    const items = this.getInputData();
    const node = this.getNode();
    const workflow = this.getWorkflow();
    const options = this.getNodeParameter("options", 0, {}) as NodeOptions;
    const where: Context = {
      workflowId: workflow.id ?? "",
      workflowName: workflow.name ?? "",
      executionId: this.getExecutionId(),
      node: node.name,
      agentId: options.agentId,
    };
    const now = new Date();
    const envelopes: Envelope[] = [];
    for (let i = 0; i < items.length; i++) {
      for (const [kind, data] of itemEvents(this, i, where)) envelopes.push(envelope(kind, data, where, now));
    }

    const credentials = await this.getCredentials("undeniaApi");
    const delivery: DeliveryOptions = {
      url: typeof credentials.url === "string" ? credentials.url : "",
      ignoreSslIssues: credentials.ignoreSslIssues === true,
      timeoutMs: typeof options.timeout === "number" ? options.timeout : 2000,
    };
    const send = (request: Parameters<IExecuteFunctions["helpers"]["httpRequestWithAuthentication"]>[1]) =>
      this.helpers.httpRequestWithAuthentication.call(this, "undeniaApi", request);
    const warn = (message: string) => {
      this.logger.warn(message, { node: node.name });
    };

    let status: IDataObject;
    if (options.strict === true) {
      const outcome = await deliver(send, envelopes, delivery);
      if (!outcome.ok) {
        const error = new NodeOperationError(node, `Undenia gateway did not record the events: ${outcome.error}`, {
          description: "Strict mode is on: the workflow does not go on without its evidence.",
        });
        if (!this.continueOnFail()) throw error;
        return [items.map((item, i) => ({ json: { ...item.json, error: error.message }, pairedItem: { item: i } }))];
      }
      status = { recorded: true, events: envelopes.length };
    } else {
      void deliver(send, envelopes, delivery).then((outcome) => {
        if (!outcome.ok) warn(`Undenia: events not recorded (${outcome.error}); ${stats.failed} failed so far`);
      });
      status = { queued: true, events: envelopes.length };
    }

    return [
      items.map((item, i) => ({
        json: options.includeStatus === true ? { ...item.json, undenia: status } : item.json,
        pairedItem: { item: i },
      })),
    ];
  }
}
