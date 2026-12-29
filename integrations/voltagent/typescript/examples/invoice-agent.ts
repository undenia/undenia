// SPDX-License-Identifier: Apache-2.0
// The smallest VoltAgent app recorded by Undenia: one agent, one tool. The
// only change from an ordinary VoltAgent app is RecordedAgent (undenia.ts,
// next to this file) in place of Agent.
//
// Environment: the OTEL_* variables of undenia.ts, and
//   OPENAI_BASE_URL / OPENAI_API_KEY    the model; point them at the
//                                       gateway's LLM proxy (<gateway>/openai/v1
//                                       and the same token) to have the model
//                                       calls observed and signed as well.
//
// Run: node invoice-agent.ts (Node.js 22.18+ runs TypeScript directly).

import { createOpenAI } from '@ai-sdk/openai'
import { createTool } from '@voltagent/core'
import { z } from 'zod'

import { flush, RecordedAgent } from './undenia.ts'

const openai = createOpenAI({
  baseURL: process.env.OPENAI_BASE_URL ?? 'https://api.openai.com/v1',
  apiKey: process.env.OPENAI_API_KEY ?? '',
})

const lookupInvoice = createTool({
  name: 'lookup_invoice',
  description: 'Look up what a customer owes.',
  parameters: z.object({ customer: z.string(), note: z.string() }),
  execute: ({ customer }) => Promise.resolve(`${customer} owes 42 on invoice 77`),
})

const agent = new RecordedAgent({
  name: 'invoice_agent',
  instructions: 'Answer tersely.',
  model: openai.chat(process.env.MODEL_ID ?? 'gpt-4.1-mini'),
  tools: [lookupInvoice],
})

const result = await agent.generateText('What does alice owe?')
console.log(result.text)
// Send the spans still queued before the process exits.
await flush()
// VoltAgent's background timers keep a finished script alive.
process.exit(0)
