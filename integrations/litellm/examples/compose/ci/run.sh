#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# CI run of the Docker Compose example with a fake provider: one call through
# the LiteLLM proxy, then the gateway's export is verified and checked.
set -euo pipefail
cd "$(dirname "$0")/.."
export GATEWAY_CONFIG=./ci/gateway.yaml OPENAI_API_KEY=ci-provider-key
cleanup() { docker compose --profile ci logs --no-color > ci-logs.txt 2>&1 || true; docker compose --profile ci down -v || true; rm -rf .env tls; }
trap cleanup EXIT
./setup.sh
docker compose --profile ci up -d --build
set -a; . ./.env; set +a
for _ in $(seq 1 120); do
  curl -fsS http://127.0.0.1:4000/health/liveliness >/dev/null 2>&1 && break
  sleep 2
done
curl -fsS http://127.0.0.1:4000/v1/chat/completions \
  -H "Authorization: Bearer ${LITELLM_MASTER_KEY}" -H "content-type: application/json" \
  -d '{"model": "gpt-4o-mini", "user": "alice", "messages": [{"role": "user", "content": "PROMPT-MARK-9911"}]}'
echo
sleep 5
docker compose --profile ci stop
docker compose run --rm --no-deps -T gateway export --config /etc/undenia/gateway.yaml > export.jsonl
docker compose run --rm --no-deps -T gateway identity --config /etc/undenia/gateway.yaml > identity.json
uv run --no-project --with ../../../../sdks/python python ci/check.py export.jsonl identity.json
