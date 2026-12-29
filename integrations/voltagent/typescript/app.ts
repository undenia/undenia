// SPDX-License-Identifier: Apache-2.0
// A VoltAgent app exercising the cases the receiver must map, with the
// documented setup (examples/undenia.ts): a tool call and its answer, a
// streamed run, a failed model call (the provider answers 400), a failed tool
// call (the tool throws), a structured answer and a supervisor that hands
// over to a sub-agent.
//
// OPENAI_BASE_URL / OPENAI_API_KEY point the model at a provider.
// APP_REPEAT=<file> runs one tool turn per JSON line of the file instead
// ({"prompt", "system", "result"}, the no-leak property test). Prints the
// elapsed time as JSON; exits 0 unless an agent itself broke.

import { readFileSync } from 'node:fs'

import { createOpenAI } from '@ai-sdk/openai'
import { createTool } from '@voltagent/core'
import type { Tool } from '@voltagent/core'
import { z } from 'zod'

import { flush, RecordedAgent } from './examples/undenia.ts'

const PROMPT_TEXT = 'CANARY-PROMPT-9801 what does alice owe on invoice 77?'
const STREAM_PROMPT = 'CANARY-STREAM-9802 stream the answer for invoice 77'
const CHARGE_PROMPT = "CHARGE CANARY-CHARGE-9803 charge alice's card"
const FAIL_PROMPT = 'CANARY-FAIL-9804 this call fails'
const SYSTEM_TEXT = 'CANARY-SYSTEM-9805 answer tersely'
const TOOL_RESULT = 'CANARY-RESULT-9806 invoice 77: 42'
const TOOL_ERROR = 'CANARY-TOOLERROR-9807 card processor password rejected'
const HANDOFF_PROMPT = 'DELEGATE CANARY-HANDOFF-9808 ask the clerk about alice'
const OBJECT_PROMPT = 'CANARY-OBJECT-9809 what alice owes, structured'

const openai = createOpenAI({
  baseURL: process.env.OPENAI_BASE_URL ?? 'http://127.0.0.1:9/v1',
  apiKey: process.env.OPENAI_API_KEY ?? 'unused',
})
const parameters = z.object({ customer: z.string(), note: z.string() })

const lookupInvoice = (result = TOOL_RESULT): Tool<typeof parameters> =>
  createTool({
    name: 'lookup_invoice',
    description: 'Look up what a customer owes.',
    parameters,
    execute: () => Promise.resolve(result),
  })

const chargeCard = createTool({
  name: 'charge_card',
  description: "Charge a customer's card.",
  parameters,
  execute: () => Promise.reject(new Error(TOOL_ERROR)),
})

function agent(tools: Tool<typeof parameters>[], options: { model?: string; system?: string } = {}): RecordedAgent {
  return new RecordedAgent({
    name: 'invoice_agent',
    instructions: options.system ?? SYSTEM_TEXT,
    model: openai.chat(options.model ?? 'gpt-e2e'),
    tools,
    maxRetries: 0,
  })
}

async function cases(): Promise<void> {
  await agent([lookupInvoice()]).generateText(PROMPT_TEXT)
  const stream = await agent([lookupInvoice()]).streamText(STREAM_PROMPT)
  for await (const _ of stream.textStream) {
    // drain
  }
  let failed = false
  try {
    await agent([], { model: 'always-fails' }).generateText(FAIL_PROMPT)
  } catch (err) {
    failed = true
    console.error(`model call failed as expected: ${err instanceof Error ? err.name : 'error'}`)
  }
  if (!failed) throw new Error('the failing model answered')
  await agent([chargeCard]).generateText(CHARGE_PROMPT)
  // eslint-disable-next-line @typescript-eslint/no-deprecated -- still used by applications
  await agent([]).generateObject(OBJECT_PROMPT, z.object({ owed: z.number(), note: z.string() }))

  const clerk = new RecordedAgent({
    name: 'clerk_agent',
    purpose: 'Looks invoices up.',
    instructions: SYSTEM_TEXT,
    model: openai.chat('gpt-e2e'),
    tools: [lookupInvoice()],
  })
  const desk = new RecordedAgent({
    name: 'desk_agent',
    instructions: SYSTEM_TEXT,
    model: openai.chat('gpt-e2e'),
    subAgents: [clerk],
  })
  await desk.generateText(HANDOFF_PROMPT)
}

const started = performance.now()
if (process.env.APP_REPEAT) {
  for (const line of readFileSync(process.env.APP_REPEAT, 'utf8').split('\n').filter(Boolean)) {
    const turn = JSON.parse(line) as { prompt: string; system: string; result: string }
    await agent([lookupInvoice(turn.result)], { system: turn.system }).generateText(turn.prompt)
  }
} else {
  await cases()
}
const elapsed = (performance.now() - started) / 1000
console.log(JSON.stringify({ elapsed }))
await flush()
// VoltAgent's background timers keep a finished script alive.
process.exit(0)
