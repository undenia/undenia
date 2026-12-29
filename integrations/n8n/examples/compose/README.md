# n8n + undenia-gateway with Docker Compose

n8n 2.50 and `undenia-gateway` on one machine:

- the OpenAI credential of n8n points at the gateway, which records every model call of the AI Agents and holds the provider key;
- n8n sends its OpenTelemetry traces to the gateway, which records the agents' tool calls (declared);
- the Undenia community node (unpacked into n8n's community nodes folder) declares approvals and tool calls.

```bash
OPENAI_API_KEY=<your provider key> ./setup.sh   # .env (keys, gateway token), nodes/ (the community node)
docker compose up -d
```

Open http://127.0.0.1:5678, create the owner account, then:

1. **Credentials → OpenAI**: *API Key* = `UNDENIA_TOKEN` from `.env`, *Base URL* = `http://gateway:8787/openai/v1`.
2. **Credentials → Undenia Gateway API**: *Gateway URL* = `http://gateway:8787`, *Gateway Token* = `UNDENIA_TOKEN`.
3. **Workflows → Import from file**: [`../workflow-template.json`](../workflow-template.json), pick the two credentials, publish.
4. `curl -X POST http://127.0.0.1:5678/webhook/undenia-example -H 'content-type: application/json' -d '{"message": "Refund order 1234"}'`

Export and verify the evidence:

```bash
docker compose stop
docker compose run --rm --no-deps -T gateway export --config /etc/undenia/gateway.yaml > export.jsonl
docker compose run --rm --no-deps -T gateway identity --config /etc/undenia/gateway.yaml > identity.json
node ci/check.mjs export.jsonl identity.json   # writes keys.json from identity.json (and checks the CI scenario)
undenia-verify export.jsonl --keys keys.json
```

`.env` holds secrets: never commit it. In production, put the gateway behind TLS, give n8n its own token, and allow only the gateway to reach the provider. CI runs this example with a fake provider (`ci/run.sh`).
