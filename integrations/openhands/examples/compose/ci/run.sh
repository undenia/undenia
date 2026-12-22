#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# CI run of the Docker Compose example with a fake provider and a local MCP
# server: one conversation started through the OpenHands GUI's REST API, run in
# a real agent-server sandbox; then the gateway's export is verified and checked.
set -euo pipefail
cd "$(dirname "$0")/.."
export GATEWAY_CONFIG=./ci/gateway.yaml OPENAI_API_KEY=ci-provider-key
cleanup() {
  docker compose --profile ci logs --no-color > ci-logs.txt 2>&1 || true
  # The sandboxes the GUI started (not part of the Compose project).
  for c in $(docker ps -aq --filter label=sandbox_spec_id); do
    docker logs "$c" >> ci-logs.txt 2>&1 || true
    docker rm -f "$c" >/dev/null 2>&1 || true
  done
  docker compose --profile ci down -v || true
  rm -rf .env ci/state || true
}
trap cleanup EXIT
./setup.sh
mkdir -p ci/state && chmod 0777 ci/state
docker compose --profile ci up -d --build
set -a; . ./.env; set +a
for _ in $(seq 1 120); do
  curl -fsS -o /dev/null http://127.0.0.1:3000/ 2>/dev/null && break
  sleep 2
done
./configure.sh openai/gpt-4o-mini
python3 ci/drive.py ci/state/progress --url http://127.0.0.1:3000 --timeout 1500
docker compose --profile ci stop
docker compose run --rm --no-deps -T gateway export --config /etc/undenia/gateway.yaml > export.jsonl
docker compose run --rm --no-deps -T gateway identity --config /etc/undenia/gateway.yaml > identity.json
uv run --no-project --with ../../../../sdks/python python ci/check.py export.jsonl identity.json
