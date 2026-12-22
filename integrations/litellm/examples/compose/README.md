# LiteLLM + Undenia, with Docker Compose

A LiteLLM proxy whose model calls go through `undenia-gateway`, and whose every call is declared to the gateway by the Undenia connector. Caddy puts TLS in front of the gateway, because the Undenia SDKs only talk HTTPS to a gateway.

```
your app ──▶ LiteLLM proxy :4000 ──▶ undenia-gateway ──▶ OpenAI
                  │                       ▲
                  └── declared events ──▶ Caddy (TLS)
```

## Run it

```bash
export OPENAI_API_KEY=sk-...        # only the gateway sees it
./setup.sh                          # keys, gateway token, LiteLLM master key → .env
docker compose up -d
source .env
curl http://127.0.0.1:4000/v1/chat/completions \
  -H "Authorization: Bearer $LITELLM_MASTER_KEY" -H "content-type: application/json" \
  -d '{"model": "gpt-4o-mini", "user": "alice", "messages": [{"role": "user", "content": "Hello"}]}'
```

## Check the evidence

```bash
docker compose run --rm --no-deps -T gateway export --config /etc/undenia/gateway.yaml > export.jsonl
docker compose run --rm --no-deps -T gateway identity --config /etc/undenia/gateway.yaml
undenia-verify export.jsonl          # or: pip install undenia && undenia-verify-py export.jsonl
```

The export holds what the gateway saw go to OpenAI and what the connector declared for the same call. For each call, the end user (`alice`) is recorded as `declared_agent_id`. No prompt or answer appears in clear.

## Strict mode

`UNDENIA_LITELLM_STRICT=true docker compose up -d litellm` makes LiteLLM refuse a call (HTTP 503) when the gateway does not accept its declaration.

## Files

| File | Role |
| --- | --- |
| `docker-compose.yaml` | gateway, Caddy, LiteLLM (and a fake provider with `--profile ci`) |
| `gateway.yaml` | gateway configuration (OpenAI upstream, local journal only) |
| `litellm.yaml` | LiteLLM model list and the Undenia callback |
| `Dockerfile.litellm` | LiteLLM proxy with the connector from this repository |
| `Caddyfile` | TLS in front of the gateway, with Caddy's internal CA |
| `setup.sh` | writes `.env` (never commit it) |
