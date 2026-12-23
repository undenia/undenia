# n8n-nodes-undenia

[![Tested with n8n 1.123.111 to latest](https://img.shields.io/badge/tested%20with%20n8n-1.123.111%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#n8n) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-n8n.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-n8n.yml?query=event%3Aschedule)

Record what your [n8n](https://n8n.io) AI workflows do as tamper-evident [Undenia](https://undenia.com) evidence: the model calls and MCP tool calls of AI Agent nodes through `undenia-gateway`, n8n's own traces, and an **Undenia** node that declares tool calls and approvals made outside the AI nodes. Only SHA-256 hashes of arguments, results and approver identities leave n8n.

n8n is fair-code (Sustainable Use License), not open source. This package is Apache-2.0 and contains no n8n code.

## 1. Model calls and MCP tools through the gateway (no node needed)

- **OpenAI** credential: *API Key* = a gateway token, *Base URL* = `http://<gateway>:8787/openai/v1`. Every model call of the AI Agent is recorded by the gateway (`llm.request` / `llm.response`), streamed or not, Responses API or Chat Completions.
- **MCP Client Tool** node: *Endpoint* = `http://<gateway>:8787/mcp/<server>`, *Server Transport* = HTTP Streamable, *Authentication* = Bearer Auth with the gateway token. Every MCP tool call is recorded (`mcp.call` / `mcp.result`) and checked against the gateway's policy.
- n8n 2.46 or later, self-hosted: send n8n's traces to the gateway to record the agents' other tools (Code tool, HTTP Request tool…) too, without content:

```bash
N8N_OTEL_ENABLED=true
N8N_OTEL_EXPORTER_OTLP_ENDPOINT=http://<gateway>:8787
N8N_OTEL_EXPORTER_OTLP_TRACING_PATH=/v1/otlp/traces
N8N_OTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer <gateway token>"
```

## 2. The Undenia node

Install **Settings → Community nodes → Install → `n8n-nodes-undenia`** (self-hosted n8n), or `npm install n8n-nodes-undenia` in `~/.n8n/nodes`. Create an **Undenia Gateway API** credential (gateway URL and token: `undenia-gateway token --agent n8n-prod --ttl 2592000`).

| Operation | Events | What leaves n8n |
| --- | --- | --- |
| Tool Call → Declare | `mcp.call` and/or `mcp.result` | tool, server (default `n8n:local`), call id, `args_sha256`, `result_sha256`, `is_error` + an error code you choose |
| Approval → Request | `approval.requested` | request id (default: the execution id), action, approver role, `approver_sha256` |
| Approval → Decide | `approval.decided` | the same, with the decision (`approved`, `rejected`, `expired`) |

Every event also carries `workflow_id`, `execution_id`, the node's name and `via: {"name": "n8n"}`. The claimed agent is `n8n-workflow-<workflow id>` (*Options → Agent ID* to change it); the gateway attributes the event to its token. Items pass through unchanged (*Options → Include Status* adds an `undenia` field).

See the template workflow in [examples/workflow-template.json](examples/workflow-template.json), the Docker Compose example in [examples/compose/](examples/compose/) and the [guide](https://docs.undenia.com/en/guides/n8n/).

## Failure behaviour

By default the node sends its events in the background and returns at once: a gateway that is down or stuck never fails or slows the workflow; failures are counted and logged with a short reason (HTTP status or error code), never content. With **Options → Strict**, the node waits (at most *Timeout*, 2,000 ms by default) and fails when the gateway did not record the events, so that the workflow does not go on without its evidence; n8n's **On Error** setting decides what happens next (its error output is your `on_error`).

## Limits

- The node is not verified by n8n: n8n's scanner requires the MIT license and this package is Apache-2.0. It installs on self-hosted n8n, not on n8n Cloud.
- AI Agent tools that are not MCP tools are only seen through n8n's traces (n8n 2.46+): names, timing and errors, no hashes.
- n8n's Anthropic and Gemini credentials have no Base URL: route those models through an OpenAI-compatible upstream of the gateway.

## Development

```bash
(cd ../../sdks/typescript && pnpm install && pnpm build)   # the tests compare hashes with the SDK
pnpm install
pnpm check                                   # typecheck, lint, tests with coverage, build
npx @n8n/scan-community-package@1.8.0 ./     # n8n's scanner (only the license rule fails)
N8N_BIN=/path/to/n8n/bin/n8n pnpm test       # + integration tests in a real n8n
N8N_BIN=/path/to/n8n/bin/n8n node e2e/run.mjs --bin-dir ../../target/debug [--capture test/fixtures]
```

Install the n8n under test anywhere (`npm install --prefix /tmp/n8n n8n@2.50.18`); n8n 2.x needs Node.js 24 (`N8N_NODE=/path/to/node24` when the tests run on another Node.js). The tests use a fake OpenAI-compatible provider, a fake MCP server and fake gateways on loopback: no network, no API key. Design: [design/0027-n8n.md](../../design/0027-n8n.md).

## License

Apache-2.0
