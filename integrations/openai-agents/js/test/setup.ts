// SPDX-License-Identifier: Apache-2.0
// The Agents SDK turns tracing off when NODE_ENV is "test" (as under vitest).
import { setTracingDisabled } from "@openai/agents";

setTracingDisabled(false);
