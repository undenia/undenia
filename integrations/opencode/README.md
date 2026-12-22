# opencode-undenia

[![Tested with OpenCode 1.15.0 to latest](https://img.shields.io/badge/tested%20with%20OpenCode-1.15.0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#opencode) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-opencode.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-opencode.yml?query=event%3Aschedule)

An [OpenCode](https://github.com/anomalyco/opencode) plugin that records every tool call of your coding agent as [Undenia](https://undenia.com) evidence: shell commands, file reads and edits, MCP tools, subagents, and permission prompts. Only SHA-256 hashes of arguments and outputs leave the OpenCode process. The local Undenia sensor or `undenia-gateway` chains and signs the events; the plugin never signs anything.

| OpenCode | Undenia event | What is recorded |
| --- | --- | --- |
| `tool.execute.before` | `mcp.call` | `server` (`opencode:local`, or the MCP server name), `tool`, `call_id`, `args_sha256` |
| `tool.execute.after`, or the tool's error | `mcp.result` | the same, plus `result_sha256`, `exit_code` (shell), `error: "tool_error"` when the tool failed |
| permission prompt / reply | `approval.requested` / `approval.decided` | permission type, `call_id`, `details_sha256`, decision |
| model calls | `llm.request` / `llm.response` | recorded by `undenia-gateway` when OpenCode's provider points at it (see below) |

Every event also carries `session_id`, `opencode_agent` (`build`, `plan`, `general`…), `parent_session_id` for subagents, and `via: {"name": "opencode", "version": …}`.

## Install

OpenCode installs npm plugins listed in `opencode.json` when it starts:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "plugin": ["opencode-undenia"]
}
```

With options:

```json
{
  "plugin": [["opencode-undenia", { "strict": false, "agentId": "opencode" }]]
}
```

OpenCode 1.15 or newer (tested: 1.15.0 and 1.19.6, plus the latest release every week).

## Where events go

| Setting | Default | Meaning |
| --- | --- | --- |
| `UNDENIA_ENDPOINT` or `endpoint` | local sensor (`unix:///run/undenia/sdk.sock`, `unix:///var/run/undenia/sdk.sock` on macOS, `pipe://undenia-sdk` on Windows) | or `https://<gateway>` |
| `UNDENIA_TOKEN` | none | gateway token; **environment only**, refused in `opencode.json` |
| `UNDENIA_CA_FILE` | system roots | private CA of the gateway |
| `UNDENIA_OPENCODE_AGENT` or `agentId` | `opencode` | claimed agent id prefix: events claim `opencode/<agent>` |
| `UNDENIA_OPENCODE_STRICT` or `strict` | `false` | see strict mode |
| `UNDENIA_OPENCODE_STRICT_TIMEOUT` or `strictTimeout` | `2` | seconds |
| `UNDENIA_OPENCODE_APPROVALS` or `approvals` | `true` | record permission prompts |
| `approver` | `local-user` | `approver` written in `approval.decided` |

`opencode.json` options win over environment variables. An invalid value disables the plugin with one message on stderr; OpenCode keeps working.

## Model calls through undenia-gateway

The plugin sees tool calls, not the bytes OpenCode sends to the model provider. Point OpenCode's provider at the gateway, with the agent's gateway token as API key: the gateway records every model call, signed with its own key, and keeps the provider key away from the laptop.

```json
{
  "provider": {
    "openai": {
      "options": {
        "baseURL": "https://gateway.example.com/openai/v1",
        "apiKey": "{env:UNDENIA_TOKEN}"
      }
    }
  },
  "plugin": ["opencode-undenia"]
}
```

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com
export UNDENIA_TOKEN=$(undenia-gateway token --config gateway.yaml --agent dev-1 --name "OpenCode on dev-1" --ttl 28800)
opencode
```

Any OpenAI-compatible provider works the same way (`npm: "@ai-sdk/openai-compatible"`). For Anthropic models use the gateway's `/anthropic` route with the `anthropic` provider.

## Strict mode

With `strict: true`, `tool.execute.before` sends the `mcp.call` at once and waits for Undenia to accept it (at most `strictTimeout` seconds). If Undenia is unreachable or too slow, the plugin throws: OpenCode reports the tool call as failed and **the tool does not run**. Model calls are not blocked by the plugin (route them through the gateway). In the default mode a failure of Undenia never blocks or slows OpenCode: events go to a bounded queue, errors are counted, and the number of events that could not be sent is chained in the next events as `connector_dropped`.

## What leaves the process

Only what the table above lists. Arguments, outputs, error messages, file contents, prompts, answers, permission titles and patterns are reduced to SHA-256 before they reach the SDK, and the SDK's `sanitizeData` hashes any sensitive member again. Hashes of short or guessable content (a yes/no answer, a common command) can be brute-forced; keep the gateway's bodies encrypted if you store them.

## Trust model

The plugin runs inside OpenCode, on the developer's machine: it is a witness. Its events are **declared**: the sensor or the gateway chains and signs them and attributes them to the OpenCode process or to the gateway token, keeping the claimed `opencode/<agent>` as `declared_agent_id`. Someone who controls the machine can disable the plugin or omit calls; they cannot change events already chained. For evidence that does not depend on the laptop, keep the gateway on the path of model calls (signed by construction) and run the local sensor, which observes processes and files on its own.

## Limits

- Model calls are recorded by the gateway only; the plugin does not declare `llm.*` events (OpenCode's hooks do not expose the request and response bodies).
- A tool call that bypasses the plugin hooks inside OpenCode is still declared from OpenCode's tool events, after the fact, marked `declared_from: "event"`; strict mode cannot block it.
- In `opencode run` (non-interactive), OpenCode rejects permission prompts by itself; the decision is recorded with the configured `approver`.
- Subagents started by the `task` tool are covered (verified on 1.15.0 and 1.19.6, see anomalyco/opencode#5894).

## Development

```bash
(cd ../../sdks/typescript && pnpm install && pnpm build)
pnpm install
pnpm check                                             # typecheck, lint, unit tests with coverage, build
pnpm add -D @opencode-ai/plugin@<version> && pnpm typecheck:opencode   # types against an OpenCode release (do not commit)
OPENCODE_BIN=$(which opencode) pnpm test:integration   # real opencode, fake provider, fake MCP server
OPENCODE_BIN=$(which opencode) node e2e/run.mjs --bin-dir ../../target/debug   # through undenia-gateway
OPENCODE_BIN=$(which opencode) node test/support/capture.mjs                   # refresh the fixtures
```

Design: [`design/0009-opencode-connector.md`](../../design/0009-opencode-connector.md).

## License

Apache-2.0. See [LICENSE](LICENSE).
