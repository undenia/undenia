// SPDX-License-Identifier: Apache-2.0
import type { CallbackManagerForLLMRun } from "@langchain/core/callbacks/manager";
import { awaitAllCallbacks } from "@langchain/core/callbacks/promises";
import { BaseChatModel } from "@langchain/core/language_models/chat_models";
import { type AIMessage, AIMessageChunk, type BaseMessage } from "@langchain/core/messages";
import { ChatGenerationChunk, type ChatResult } from "@langchain/core/outputs";
import { Client, type Transport } from "@undenia/sdk";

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
