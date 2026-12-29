#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# CI run of the Docker Compose example with a fake provider: the template
# workflow is imported and published, one request goes to its webhook, then
# the gateway's export is verified and checked.
set -euo pipefail
cd "$(dirname "$0")/.."
export GATEWAY_CONFIG=./ci/gateway.yaml OPENAI_API_KEY=ci-provider-key
cleanup() {
  docker compose --profile ci logs --no-color > ci-logs.txt 2>&1 || true
  docker compose --profile ci down -v || true
  rm -rf .env nodes credentials.json workflow.json
}
trap cleanup EXIT
wait_ready() {
  for _ in $(seq 1 120); do
    curl -fsS http://127.0.0.1:5678/healthz/readiness >/dev/null 2>&1 && return 0
    sleep 2
  done
  echo "n8n did not become ready" >&2
  return 1
}

./setup.sh
docker compose --profile ci up -d --build
set -a; . ./.env; set +a
wait_ready

# Credentials (OpenAI through the gateway, Undenia) and the template workflow.
node ci/prepare.mjs
docker compose cp credentials.json n8n:/tmp/credentials.json
docker compose cp workflow.json n8n:/tmp/workflow.json
docker compose exec -T n8n n8n import:credentials --input=/tmp/credentials.json
docker compose exec -T n8n n8n import:workflow --input=/tmp/workflow.json
docker compose exec -T n8n n8n publish:workflow --id=UndExampleRefund1
docker compose restart n8n
wait_ready

status=000
for _ in $(seq 1 30); do
  status=$(curl -sS -o response.json -w '%{http_code}' -X POST http://127.0.0.1:5678/webhook/undenia-example \
    -H "content-type: application/json" -d '{"message": "PROMPT-MARK-4411 refund order 1234 for dave"}')
  [ "$status" = "200" ] && break
  sleep 2
done
cat response.json; echo
test "$status" = "200"

sleep 6
docker compose --profile ci stop
docker compose run --rm --no-deps -T gateway export --config /etc/undenia/gateway.yaml > export.jsonl
docker compose run --rm --no-deps -T gateway identity --config /etc/undenia/gateway.yaml > identity.json
node ci/check.mjs export.jsonl identity.json
uv run --no-project --with ../../../../sdks/python undenia-verify-py export.jsonl --keys keys.json
