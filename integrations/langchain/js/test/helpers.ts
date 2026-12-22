// SPDX-License-Identifier: Apache-2.0
import { BaseCallbackHandler } from "@langchain/core/callbacks/base";
import type { CallbackManagerForLLMRun } from "@langchain/core/callbacks/manager";
import { awaitAllCallbacks } from "@langchain/core/callbacks/promises";
import { BaseChatModel } from "@langchain/core/language_models/chat_models";
import { type AIMessage, AIMessageChunk, type BaseMessage } from "@langchain/core/messages";
import { ChatGenerationChunk, type ChatResult } from "@langchain/core/outputs";
import { tool } from "@langchain/core/tools";
import { FakeListChatModel } from "@langchain/core/utils/testing";
import { Client, type Transport } from "@undenia/sdk";
import { z } from "zod";

import { UndeniaCallbackHandler, type UndeniaCallbackHandlerOptions } from "../src/index.js";

export interface WireEvent {
  kind: string;
  agent: { id: string; name: string };
  data: Record<string, any>;
}

/** Collects the declared events a client sends. */
export class MemoryTransport implements Transport {
  readonly lines: Uint8Array[] = [];
  send(batch: Uint8Array[]): Promise<void> {
    this.lines.push(...batch);
    return Promise.resolve();
  }
  get wire(): string {
    return this.lines.map((l) => new TextDecoder().decode(l)).join("\n");
  }
  get events(): WireEvent[] {
    return this.lines.map((l) => JSON.parse(new TextDecoder().decode(l)) as WireEvent);
  }
}

export function memoryHandler(options: UndeniaCallbackHandlerOptions = {}): { handler: UndeniaCallbackHandler; transport: MemoryTransport } {
  const transport = new MemoryTransport();
  const handler = new UndeniaCallbackHandler({
    defaultAgentId: "tests",
    clientFactory: (agentId, agentName) => new Client({ agentId, agentName, transport, flushIntervalMs: 5 }),
    ...options,
  });
  return { handler, transport };
}

export async function eventsOf(handler: UndeniaCallbackHandler, transport: MemoryTransport): Promise<WireEvent[]> {
  await awaitAllCallbacks();
  await handler.flush();
  return transport.events;
}

/**
 * A chat model that answers from a script, tool calls included, in `invoke`
 * and `stream`. LangChain.js's FakeStreamingChatModel always repeats its first answer.
 */
export class ScriptedChatModel extends BaseChatModel {
  private index = 0;
  constructor(private readonly script: AIMessage[]) {
    super({});
  }
  _llmType(): string {
    return "scripted";
  }
  override bindTools(): this {
    return this;
  }
  private next(): AIMessage {
    const message = this.script[this.index % this.script.length]!;
    this.index++;
    return message;
  }
  async _generate(): Promise<ChatResult> {
    const message = this.next();
    return { generations: [{ text: typeof message.content === "string" ? message.content : "", message }] };
  }
  override async *_streamResponseChunks(
    _messages: BaseMessage[],
    _options: this["ParsedCallOptions"],
    runManager?: CallbackManagerForLLMRun,
  ): AsyncGenerator<ChatGenerationChunk> {
    const message = this.next();
    const text = typeof message.content === "string" ? message.content : "";
    const chunk = new ChatGenerationChunk({
      text,
      message: new AIMessageChunk({
        content: message.content,
        tool_call_chunks: (message.tool_calls ?? []).map((c, index) => ({
          name: c.name,
          args: JSON.stringify(c.args),
          index,
          type: "tool_call_chunk" as const,
          ...(c.id ? { id: c.id } : {}),
        })),
      }),
    });
    await runManager?.handleLLMNewToken(text, undefined, undefined, undefined, undefined, { chunk });
    yield chunk;
  }
}

/** What this @langchain/core passes to handlers: recent releases pass more than 1.0.0. */
export async function probeLangChain(): Promise<{ versions: boolean; toolCallId: boolean }> {
  const seen = { versions: false, toolCallId: false };
  class Probe extends BaseCallbackHandler {
    name = "probe";
    override awaitHandlers = true;
    override handleChatModelStart(...args: unknown[]): void {
      const metadata = args[6] as Record<string, unknown> | undefined;
      seen.versions = typeof metadata?.versions === "object";
    }
    override handleToolStart(...args: unknown[]): void {
      seen.toolCallId = args[7] === "call_probe";
    }
  }
  const probe = new Probe();
  await new FakeListChatModel({ responses: ["x"] }).invoke("x", { callbacks: [probe] });
  const t = tool(async () => "x", { name: "probe", description: "Probe.", schema: z.object({ x: z.number() }) });
  await t.invoke({ name: "probe", args: { x: 1 }, id: "call_probe", type: "tool_call" }, { callbacks: [probe] });
  return seen;
}
