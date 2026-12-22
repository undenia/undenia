# OpenClaw + Undenia with Docker Compose

This example runs, on one machine:

- `undenia-gateway`, which proxies the model calls of OpenClaw to OpenAI and records them, signed with its own key;
- Caddy, which puts TLS in front of the gateway (the Undenia SDKs only send declared events over HTTPS);
- OpenClaw with the `@undenia/openclaw` plugin, built from this repository, which declares every model call and tool call to the gateway.

```
openclaw (+ @undenia/openclaw) ──model calls──▶ undenia-gateway ──▶ api.openai.com
            └──declared events (HTTPS)──▶ caddy ──▶ undenia-gateway
```

## Run it

```bash
export OPENAI_API_KEY=...        # only the gateway sees it
./setup.sh                       # keys and gateway token in .env, a local CA in tls/
docker compose up -d             # gateway and TLS
docker compose --profile run run --rm openclaw agent exec --cwd /workspace "List the files of this folder"
```

`workspace/` is the agent's working folder. OpenClaw reads `openclaw.json` from this folder: its model provider is the gateway (`http://gateway:8787/openai/v1`, with the gateway token as API key), and its `plugins` section loads the Undenia plugin.

Then export and verify the evidence:

```bash
docker compose stop
docker compose run --rm --no-deps -T gateway export --config /etc/undenia/gateway.yaml > export.jsonl
docker compose run --rm --no-deps -T gateway identity --config /etc/undenia/gateway.yaml
undenia-verify export.jsonl --keys keys.json   # keys.json built from the identity, see gateway/README.md
```

The export holds two kinds of model events: the ones the gateway observed itself, and the ones the plugin declared (`data.source = "declared"`, `data.via.name = "openclaw"`, `data.declared_agent_id` = the OpenClaw agent). Tool calls only exist as declared events.

Strict mode: `UNDENIA_OPENCLAW_STRICT=true docker compose --profile run run --rm openclaw ...` blocks a tool call when the gateway does not accept its declaration in time.

CI runs this example with a local fake provider instead of OpenAI: `ci/run.sh`.

To start again from scratch: `docker compose --profile run down -v && rm -rf .env tls workspace`.
