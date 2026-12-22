# OpenHands GUI + Undenia, with Docker Compose

The OpenHands GUI with its model calls and its MCP tool calls going through `undenia-gateway`. The gateway records each call, signs the records and chains them.

```
browser ──▶ OpenHands GUI :3000 ──starts──▶ sandbox (agent server)
                                               │  model calls ──▶ undenia-gateway :8787 ──▶ OpenAI
                                               └─ MCP calls ────▶ undenia-gateway /mcp/notes ──▶ your MCP server
```

Why a gateway and not the in-process connector: the GUI (`openhands-ai`, image `docker.openhands.dev/openhands/openhands`) runs each conversation in a sandbox container started from its own agent-server image (`ghcr.io/openhands/agent-server`, OpenHands SDK 1.33 for GUI 1.10). That release is older than what `openhands-undenia` supports (SDK 1.60 or newer), and the GUI pins LiteLLM 1.84.1, older than what `undenia-litellm` supports. Neither can be loaded into the GUI. The gateway sits outside both and needs no change to OpenHands.

## Run it

```bash
export OPENAI_API_KEY=...           # only the gateway sees it
# edit gateway.yaml: the address of your MCP server under mcp.servers (or remove the block)
./setup.sh                          # gateway keys and a gateway token for the GUI → .env
docker compose up -d
./configure.sh                      # points the GUI's model and MCP settings at the gateway
```

Then open http://127.0.0.1:3000 and start a conversation. `configure.sh` changes the same settings you would set by hand in the GUI:

| GUI setting | Value |
| --- | --- |
| Settings → LLM → Advanced → Custom model | `openai/gpt-4o-mini` (any model of the gateway's `openai` upstream, with the `openai/` prefix) |
| Settings → LLM → Advanced → Base URL | `http://host.docker.internal:8787/openai/v1` |
| Settings → LLM → API key | the gateway token (`UNDENIA_TOKEN` in `.env`), not your provider key |
| Settings → MCP → remote server | URL `http://host.docker.internal:8787/mcp/notes`, transport HTTP, bearer = the gateway token |

The sandboxes reach the gateway as `host.docker.internal`, which is why the gateway port is published on the host. Every request needs the gateway token. On a shared machine, restrict the address with `UNDENIA_GATEWAY_PUBLISH=172.17.0.1:8787` (Docker's default bridge on Linux) or firewall the port.

## Check the evidence

```bash
docker compose run --rm --no-deps -T gateway export --config /etc/undenia/gateway.yaml > export.jsonl
docker compose run --rm --no-deps -T gateway identity --config /etc/undenia/gateway.yaml
undenia-verify export.jsonl          # or: pip install undenia && undenia-verify-py export.jsonl
```

The export holds every model call (`llm.request`, `llm.response`) and every MCP tool call (`mcp.call`, `mcp.result` with `server` = `notes`) of the GUI's conversations. They are attributed to the token's agent, `openhands-gui`. No prompt, answer, tool argument or tool result appears in clear: the gateway keeps their SHA-256 hashes only (`store_bodies: false`).

## What this setup does not record

- Actions the agent runs inside the sandbox (shell commands, file edits, browsing) never cross the gateway. To record them, run the agent with the SDK or the agent server and `openhands-undenia` (see the connector's [README](../../README.md)), or run the Undenia sensor on the Docker host.
- MCP servers you configure in the GUI without going through the gateway, and the stdio MCP servers the sandbox starts itself.
- Model calls of an LLM configured in the GUI with another base URL.

To refuse tool calls that cannot be recorded, use the gateway's MCP policy (`mcp.policy`, `deny` or `require_approval` per tool). The gateway refuses MCP calls it cannot record, and it refuses model calls that do not carry a valid token.

## Files

| File | Role |
| --- | --- |
| `docker-compose.yaml` | gateway, OpenHands GUI (plus a fake provider and a local MCP server with `--profile ci`) |
| `gateway.yaml` | gateway configuration (OpenAI upstream, one MCP server, local journal only) |
| `setup.sh` | writes `.env` (never commit it) |
| `configure.sh` | stores the GUI's model and MCP settings through its REST API |
| `ci/` | the CI run: `run.sh` starts a conversation through the GUI's REST API (`drive.py`) and checks the export (`check.py`) |
