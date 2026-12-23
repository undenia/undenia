// SPDX-License-Identifier: Apache-2.0
/**
 * Strict mode: a model wrapper that declares each call before it runs, and
 * refuses it otherwise.
 *
 * The tracing processor only sees a span once it has ended, too late to stop
 * anything, and the JavaScript SDK's run and agent hooks (`agent_tool_start`…)
 * are events it emits without awaiting their listeners. In strict mode the
 * model of each agent goes through {@link strictModel}: before the model
 * request is sent it declares an `llm.request`, and before the response is
 * handed back to the runner it declares an `mcp.call` for every tool call
 * the model asked for, each with `Client.sendNow()`. When Undenia does not
 * accept a declaration in time it throws {@link UndeniaStrictModeError}: the
 * request is not sent, or the runner never sees the tool calls and runs none
 * of them. The processor declares the response halves when the spans end.
 * See the "Strict mode" section of `design/0006-openai-agents-connector.md`.
 * @module
 */
import type { Model, ModelProvider, ModelRequest, ModelResponse, StreamEvent } from "@openai/agents-core";

export const REFUSAL_MESSAGE = "Undenia could not record this call (strict mode): the call was not sent.";

/** Thrown in strict mode when Undenia could not record a call; the call did not run. */
export class UndeniaStrictModeError extends Error {
  override name = "UndeniaStrictModeError";
  constructor(message: string = REFUSAL_MESSAGE) {
    super(message);
  }
}

/** What the strict model asks of the processor. */
export interface StrictGate {
  /** Whether calls are gated now (when false, the wrapper only passes calls on). */
  readonly strict: boolean;
  /** Declare the model request; rejects with {@link UndeniaStrictModeError} when refused. */
  gateRequest(model: Model, request: ModelRequest, modelName?: string): Promise<void>;
  /** Declare the tool calls of a model output; rejects with {@link UndeniaStrictModeError} when refused. */
  gateTools(request: ModelRequest, output: readonly unknown[]): Promise<void>;
}

const WRAPPED = Symbol.for("undenia.openai-agents.strict-model");

/** Whether `model` is already a strict-mode wrapper. */
export function isStrictModel(model: unknown): boolean {
  return typeof model === "object" && model !== null && (model as Record<symbol, unknown>)[WRAPPED] === true;
}

/**
 * Wrap a `Model` so that each request, and each tool call of its responses,
 * is declared before it runs. The wrapper is a `Proxy`: every other member
 * (constructor name, settings, retry advice) is the wrapped model's own.
 * `modelName` names the model in declarations when the model object does not
 * expose it (the Chat Completions model keeps it private).
 */
export function strictModel(gate: StrictGate, model: Model, modelName?: string): Model {
  if (isStrictModel(model)) return model;
  const getResponse = async (request: ModelRequest): Promise<ModelResponse> => {
    if (!gate.strict) return model.getResponse(request);
    await gate.gateRequest(model, request, modelName);
    const response = await model.getResponse(request);
    await gate.gateTools(request, response.output);
    return response;
  };
  async function* getStreamedResponse(request: ModelRequest): AsyncIterable<StreamEvent> {
    if (!gate.strict) {
      yield* model.getStreamedResponse(request);
      return;
    }
    await gate.gateRequest(model, request, modelName);
    for await (const event of model.getStreamedResponse(request)) {
      // The runner acts on the tool calls of the final event only.
      if (event.type === "response_done") await gate.gateTools(request, event.response.output);
      yield event;
    }
  }
  const getRetryAdvice = (args: Parameters<NonNullable<Model["getRetryAdvice"]>>[0]): ReturnType<NonNullable<Model["getRetryAdvice"]>> => {
    // A refusal is not a provider failure: advise against replaying it.
    if (args.error instanceof UndeniaStrictModeError) return { suggested: false, reason: "undenia strict mode" };
    return model.getRetryAdvice ? model.getRetryAdvice(args) : undefined;
  };
  return new Proxy(model, {
    get(target, prop, receiver) {
      if (prop === WRAPPED) return true;
      if (prop === "getResponse") return getResponse;
      if (prop === "getStreamedResponse") return getStreamedResponse;
      if (prop === "getRetryAdvice") return getRetryAdvice;
      const value: unknown = Reflect.get(target, prop, receiver);
      // Methods run on the model itself (its private fields are not on the proxy).
      return typeof value === "function" && prop !== "constructor" ? (value as (...a: unknown[]) => unknown).bind(target) : value;
    },
  });
}

/** A `ModelProvider` whose models are wrapped by {@link strictModel}. */
export class StrictModelProvider implements ModelProvider {
  constructor(
    private readonly gate: StrictGate,
    private readonly inner: ModelProvider,
  ) {}

  async getModel(modelName?: string): Promise<Model> {
    return strictModel(this.gate, await this.inner.getModel(modelName), modelName);
  }
}

/**
 * Tokens of calls declared before they ran, each findable by several keys,
 * oldest first; bounded. Taking a token by one key removes it under all.
 */
export class Pending {
  private readonly queues = new Map<string, string[]>();
  private readonly live = new Map<string, readonly string[]>();

  constructor(private readonly size = 4096) {}

  get length(): number {
    return this.live.size;
  }

  push(keys: readonly string[], token: string): void {
    this.live.delete(token);
    this.live.set(token, keys);
    for (const key of keys) {
      const queue = this.queues.get(key);
      if (queue) queue.push(token);
      else this.queues.set(key, [token]);
    }
    while (this.live.size > this.size) this.discard(this.live.keys().next().value!);
  }

  /** The oldest live token under the first key that has one, removed under every key. */
  pop(keys: readonly string[]): string | undefined {
    for (const key of keys) {
      const queue = this.queues.get(key);
      if (!queue) continue;
      const token = queue.find((t) => this.live.has(t));
      if (token !== undefined) {
        this.discard(token);
        return token;
      }
      this.queues.delete(key);
    }
    return undefined;
  }

  discard(token: string): void {
    const keys = this.live.get(token);
    if (!keys) return;
    this.live.delete(token);
    for (const key of keys) {
      const queue = this.queues.get(key);
      if (!queue) continue;
      const rest = queue.filter((t) => t !== token && this.live.has(t));
      if (rest.length) this.queues.set(key, rest);
      else this.queues.delete(key);
    }
  }
}
