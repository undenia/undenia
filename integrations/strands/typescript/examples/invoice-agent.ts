// SPDX-License-Identifier: Apache-2.0
// The smallest Strands Agents (TypeScript) app recorded by Undenia.
//
// One agent, one tool. Strands' own OpenTelemetry spans go to the OTLP
// receiver of undenia-gateway, which hashes their content and chains and
// signs one declared event per model call and per tool call. No Undenia
// package is needed.
//
// Environment:
//   OTEL_EXPORTER_OTLP_TRACES_ENDPOINT  https://<gateway>/v1/otlp/traces
//   OTEL_EXPORTER_OTLP_TRACES_HEADERS   Authorization=Bearer%20<gateway token>
//   OTEL_SERVICE_NAME                   your application's name
//   OPENAI_BASE_URL / OPENAI_API_KEY    the model; point them at the
//                                       gateway's LLM proxy (<gateway>/openai/v1
//                                       and the same token) to have the model
//                                       calls observed and signed as well.
//
// Run: node invoice-agent.ts (Node.js 22.18+ runs TypeScript directly).

import { Agent, tool } from '@strands-agents/sdk'
import { OpenAIModel } from '@strands-agents/sdk/models/openai'
import { setupTracer } from '@strands-agents/sdk/telemetry'
import { z } from 'zod'

// 1. Send Strands' spans with the standard OTLP exporter (configured by the
//    OTEL_EXPORTER_OTLP_TRACES_* variables). Spans leave from a batch
//    processor: a slow or unreachable gateway never blocks the agent.
const provider = setupTracer({ exporters: { otlp: true } })

const lookupInvoice = tool({
  name: 'lookup_invoice',
  description: 'Look up what a customer owes.',
  inputSchema: z.object({ customer: z.string(), note: z.string() }),
  callback: (input) => `${input.customer} owes 42 on invoice 77`,
})

const agent = new Agent({
  model: new OpenAIModel({
    api: 'chat',
    modelId: process.env.MODEL_ID ?? 'gpt-4.1-mini',
    apiKey: process.env.OPENAI_API_KEY ?? '',
    clientConfig: { baseURL: process.env.OPENAI_BASE_URL },
  }),
  name: 'invoice_agent',
  id: 'invoice-agent-1',
  systemPrompt: 'Answer tersely.',
  tools: [lookupInvoice],
  printer: false,
  // 2. Name the agent on every span (model and tool calls included).
  traceAttributes: { 'gen_ai.agent.id': 'invoice-agent-1', 'gen_ai.agent.name': 'invoice_agent' },
})

const result = await agent.invoke('What does alice owe?')
console.log(String(result))
// 3. Flush the spans still queued before the process exits. The flush rejects
//    when the gateway cannot be reached: never let that crash the app.
await provider.shutdown().catch(() => undefined)
