// SPDX-License-Identifier: Apache-2.0
// Record VoltAgent agents with Undenia. Copy this file into your project and
// build your agents with RecordedAgent instead of Agent.
//
// VoltAgent runs its models through the AI SDK, whose own telemetry has one
// span per model call and per tool call. RecordedAgent turns it on for every
// run, sub-agents included, and sends those spans to the OTLP receiver of
// undenia-gateway, which hashes their content and chains and signs the
// events. VoltAgent's own observability (console, VoltOps) is left as it is.
//
// Environment:
//   OTEL_EXPORTER_OTLP_TRACES_ENDPOINT  https://<gateway>/v1/otlp/traces
//   OTEL_EXPORTER_OTLP_TRACES_HEADERS   Authorization=Bearer%20<gateway token>
//   OTEL_SERVICE_NAME                   your application's name

import { OTLPTraceExporter } from '@opentelemetry/exporter-trace-otlp-proto'
import { defaultResource, detectResources, envDetector } from '@opentelemetry/resources'
import { BasicTracerProvider, BatchSpanProcessor } from '@opentelemetry/sdk-trace-base'
import type { ReadableSpan, SpanProcessor } from '@opentelemetry/sdk-trace-base'
import { Agent } from '@voltagent/core'
import type { AgentHooks, AgentOptions } from '@voltagent/core'

const ERROR = 2 // SpanStatusCode.ERROR
const MAX_FAILED = 1000

/**
 * Marks the span of a failed tool call as failed. VoltAgent catches what a
 * tool throws and hands it to the model as a result, so the AI SDK takes the
 * call for a success.
 */
class FailedTools implements SpanProcessor {
  readonly #next: SpanProcessor
  readonly #failed = new Set<string>()

  constructor(next: SpanProcessor) {
    this.#next = next
  }

  add(toolCallId: string): void {
    if (this.#failed.size >= MAX_FAILED) this.#failed.clear()
    this.#failed.add(toolCallId)
  }

  onStart(...args: Parameters<SpanProcessor['onStart']>): void {
    this.#next.onStart(...args)
  }

  onEnd(span: ReadableSpan): void {
    const id = span.attributes['ai.toolCall.id']
    const failed = typeof id === 'string' && this.#failed.delete(id)
    this.#next.onEnd(failed ? (Object.create(span, { status: { value: { code: ERROR } } }) as ReadableSpan) : span)
  }

  forceFlush(): Promise<void> {
    return this.#next.forceFlush()
  }

  shutdown(): Promise<void> {
    return this.#next.shutdown()
  }
}

// A batch processor: a slow or unreachable gateway never blocks the agent.
const processor = new FailedTools(new BatchSpanProcessor(new OTLPTraceExporter()))
const provider = new BasicTracerProvider({
  resource: defaultResource().merge(detectResources({ detectors: [envDetector] })),
  spanProcessors: [processor],
})
const tracer = provider.getTracer('ai')

function withFailures(hooks: AgentHooks = {}): AgentHooks {
  return {
    ...hooks,
    onToolEnd: (args) => {
      const id = args.options?.toolContext?.callId
      if (args.error && id) processor.add(id)
      return hooks.onToolEnd?.(args)
    },
  }
}

/** A VoltAgent agent whose model calls and tool calls go to Undenia. */
export class RecordedAgent extends Agent {
  constructor(options: AgentOptions) {
    super({ ...options, hooks: withFailures(options.hooks) })
  }

  #telemetry(): object {
    return { experimental_telemetry: { isEnabled: true, functionId: this.name, tracer } }
  }

  override generateText: Agent['generateText'] = (input, options) =>
    super.generateText(input, { ...options, ...this.#telemetry() })

  override streamText: Agent['streamText'] = (input, options) =>
    super.streamText(input, { ...options, ...this.#telemetry() })

  /* eslint-disable @typescript-eslint/no-deprecated -- still used by applications */
  override generateObject: Agent['generateObject'] = (input, schema, options) =>
    super.generateObject(input, schema, { ...options, ...this.#telemetry() })

  override streamObject: Agent['streamObject'] = (input, schema, options) =>
    super.streamObject(input, schema, { ...options, ...this.#telemetry() })
  /* eslint-enable @typescript-eslint/no-deprecated */
}

/**
 * Send what is still queued; call it before the process exits. Never throws:
 * an unreachable gateway must not crash the application.
 */
export async function flush(): Promise<void> {
  await provider.shutdown().catch(() => undefined)
}
