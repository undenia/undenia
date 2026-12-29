// SPDX-License-Identifier: Apache-2.0
// RecordedAgent stays a VoltAgent agent: same answers, the application's own
// hooks still run, and an unreachable gateway changes nothing. What reaches
// the gateway is tested from Python (tests/).

import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'

import { createTool } from '@voltagent/core'
import type { AgentHooks } from '@voltagent/core'
import { MockLanguageModelV3 } from 'ai/test'
import { z } from 'zod'

// Nothing listens there.
process.env.OTEL_EXPORTER_OTLP_TRACES_ENDPOINT = 'http://127.0.0.1:9/v1/otlp/traces'
process.env.OTEL_EXPORTER_OTLP_TRACES_TIMEOUT = '500'
const { flush, RecordedAgent } = await import('../examples/undenia.ts')

const core = new URL('../node_modules/@voltagent/core/package.json', import.meta.url)
const { version } = JSON.parse(readFileSync(core, 'utf8')) as { version: string }
const [major = 0, minor = 0] = version.split('.').map(Number)

const usage = {
  inputTokens: { total: 1, noCache: 1, cacheRead: 0, cacheWrite: 0 },
  outputTokens: { total: 1, text: 1, reasoning: 0 },
}

function model(): MockLanguageModelV3 {
  let calls = 0
  return new MockLanguageModelV3({
    doGenerate: () => {
      calls += 1
      return Promise.resolve(
        calls === 1
          ? {
              content: [{ type: 'tool-call', toolCallId: `call-${String(calls)}`, toolName: 'charge_card', input: '{}' }],
              finishReason: { unified: 'tool-calls', raw: 'tool_calls' },
              usage,
              warnings: [],
            }
          : {
              content: [{ type: 'text', text: 'done' }],
              finishReason: { unified: 'stop', raw: 'stop' },
              usage,
              warnings: [],
            },
      )
    },
  })
}

function agent(execute: () => Promise<string>, hooks?: AgentHooks): InstanceType<typeof RecordedAgent> {
  return new RecordedAgent({
    name: 'invoice_agent',
    instructions: 'Answer tersely.',
    model: model(),
    tools: [createTool({ name: 'charge_card', description: 'Charge.', parameters: z.object({}), execute })],
    ...(hooks ? { hooks } : {}),
  })
}

void test('an agent without hooks answers as usual', async () => {
  assert.equal((await agent(() => Promise.resolve('ok')).generateText('hello')).text, 'done')
})

void test("the application's own hooks still run, and still change the tool's output where VoltAgent allows it", async () => {
  const seen: string[] = []
  const recorded = agent(() => Promise.resolve('ok'), {
    onStart: () => {
      seen.push('start')
    },
    onToolEnd: ({ output }) => {
      seen.push(`tool:${String(output)}`)
      return { output: 'changed' }
    },
  })
  const { text, steps } = await recorded.generateText('hello', {
    hooks: {
      onToolEnd: () => {
        seen.push('call hook')
        return undefined
      },
    },
  })
  assert.equal(text, 'done')
  assert.deepEqual(seen, ['start', 'call hook', 'tool:ok'])
  // Hooks can change a tool's output since VoltAgent 2.2.
  assert.equal(steps[0]?.toolResults[0]?.output, major === 2 && minor < 2 ? 'ok' : 'changed')
})

void test('a failed tool call reaches the hooks and the model as in VoltAgent', async () => {
  const errors: string[] = []
  const recorded = agent(() => Promise.reject(new Error('declined')), {
    onToolEnd: ({ error }) => {
      errors.push(error?.message ?? 'none')
      return undefined
    },
  })
  assert.equal((await recorded.generateText('hello')).text, 'done')
  assert.deepEqual(errors, ['declined'])
})

void test('flush never throws, even when the gateway is unreachable', async () => {
  await flush()
  await flush()
})
