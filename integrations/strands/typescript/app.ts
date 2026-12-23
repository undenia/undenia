// SPDX-License-Identifier: Apache-2.0
// A Strands Agents (TypeScript) app exercising the cases the receiver must
// map: a tool call and its answer, a streamed run, a failed model call
// (provider answers 400) and a failed tool call (the tool throws).
//
// APP_SETUP: `documented` = setupTracer({ exporters: { otlp: true } }) (batch
// processor, OTLP/HTTP exporter configured by OTEL_EXPORTER_OTLP_TRACES_*);
// `simple` = one export per span, OTLP/protobuf (fixture capture; the
// documented setup sends OTLP/JSON). APP_AGENT_ID (default
// invoice-agent-1, empty to leave out) is declared through traceAttributes.
// OPENAI_BASE_URL / OPENAI_API_KEY point the model at a provider. Prints the
// elapsed time as JSON; exits 0 unless the agent itself broke.

import { Agent, tool } from '@strands-agents/sdk'
import type { AgentConfig } from '@strands-agents/sdk'
import { OpenAIModel } from '@strands-agents/sdk/models/openai'
import { setupTracer } from '@strands-agents/sdk/telemetry'
import { OTLPTraceExporter } from '@opentelemetry/exporter-trace-otlp-proto'
import { resourceFromAttributes } from '@opentelemetry/resources'
import { NodeTracerProvider } from '@opentelemetry/sdk-trace-node'
import { SimpleSpanProcessor } from '@opentelemetry/sdk-trace-base'
import { z } from 'zod'

export const PROMPT_TEXT = 'CANARY-PROMPT-9801 what does alice owe on invoice 77?'
export const STREAM_PROMPT = 'CANARY-STREAM-9802 stream the answer for invoice 77'
export const CHARGE_PROMPT = "CHARGE CANARY-CHARGE-9803 charge alice's card"
export const FAIL_PROMPT = 'CANARY-FAIL-9804 this call fails'
export const SYSTEM_TEXT = 'CANARY-SYSTEM-9805 answer tersely'
export const TOOL_RESULT = 'CANARY-RESULT-9806 invoice 77: 42'
export const TOOL_ERROR = 'CANARY-TOOLERROR-9807 card processor password rejected'
const AGENT_NAME = 'invoice_agent'

interface Flushable {
  shutdown(): Promise<void>
}

function setup(): Flushable {
  if ((process.env.APP_SETUP ?? 'documented') === 'simple') {
    const provider = new NodeTracerProvider({
      resource: resourceFromAttributes({ 'service.name': process.env.OTEL_SERVICE_NAME ?? 'strands-ts' }),
      spanProcessors: [new SimpleSpanProcessor(new OTLPTraceExporter())],
    })
    provider.register()
    setupTracer({ provider })
    return provider
  }
  return setupTracer({ exporters: { otlp: true } })
}

const delay = (): Promise<void> =>
  new Promise((resolve) => setTimeout(resolve, 1000 * Number(process.env.APP_TOOL_DELAY ?? '0')))
const input = z.object({ customer: z.string(), note: z.string() })

const lookupInvoice = tool({
  name: 'lookup_invoice',
  description: 'Look up what a customer owes.',
  inputSchema: input,
  callback: async () => {
    await delay()
    return TOOL_RESULT
  },
})

const chargeCard = tool({
  name: 'charge_card',
  description: "Charge a customer's card.",
  inputSchema: input,
  callback: async () => {
    await delay()
    throw new Error(TOOL_ERROR)
  },
})

function model(modelId = 'gpt-e2e'): OpenAIModel {
  return new OpenAIModel({
    api: 'chat',
    modelId,
    apiKey: process.env.OPENAI_API_KEY ?? 'unused',
    clientConfig: {
      baseURL: process.env.OPENAI_BASE_URL,
      maxRetries: 0,
    },
  })
}

function agent(m: OpenAIModel, tools: NonNullable<AgentConfig['tools']>): Agent {
  const id = process.env.APP_AGENT_ID ?? 'invoice-agent-1'
  return new Agent({
    model: m,
    name: AGENT_NAME,
    ...(id ? { id } : {}),
    systemPrompt: SYSTEM_TEXT,
    tools,
    printer: false,
    traceAttributes: id ? { 'gen_ai.agent.id': id, 'gen_ai.agent.name': AGENT_NAME } : {},
  })
}

const provider = setup()
const started = performance.now()
await agent(model(), [lookupInvoice]).invoke(PROMPT_TEXT)
for await (const _ of agent(model(), [lookupInvoice]).stream(STREAM_PROMPT)) {
  // drain
}
let failed = false
try {
  await agent(model('always-fails'), []).invoke(FAIL_PROMPT)
} catch (err) {
  failed = true
  console.error(`model call failed as expected: ${err instanceof Error ? err.name : 'error'}`)
}
if (!failed) throw new Error('the failing model answered')
await agent(model(), [chargeCard]).invoke(CHARGE_PROMPT)
const elapsed = (performance.now() - started) / 1000
console.log(JSON.stringify({ elapsed }))
// A failed final flush (gateway down) must not crash the app.
await provider.shutdown().catch((err: unknown) => {
  console.error(`span flush failed: ${err instanceof Error ? err.message : 'error'}`)
})
