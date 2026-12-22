#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# CI run of the Docker Compose example with a fake provider: one OpenClaw turn
# that reads a file, then the gateway's export is verified and checked.
set -euo pipefail
cd "$(dirname "$0")/.."
export GATEWAY_CONFIG=./ci/gateway.yaml OPENAI_API_KEY=ci-provider-key
cleanup() { docker compose --profile ci --profile run logs --no-color > ci-logs.txt 2>&1 || true; docker compose --profile ci --profile run down -v || true; rm -rf .env tls workspace || true; }
trap cleanup EXIT
./setup.sh
echo "FILE-MARK-6620 example note" > workspace/note.txt
chmod 0777 workspace && chmod 0644 workspace/note.txt  # the container runs as uid 1000
docker compose --profile ci up -d --build gateway tls fake-provider
docker compose --profile run build openclaw
set -a; . ./.env; set +a
sleep 3
docker compose --profile run run --rm -T openclaw agent exec --cwd /workspace --json \
  "PROMPT-MARK-9911 DO:read:note.txt" > result.json
cat result.json
sleep 5
docker compose --profile ci stop
docker compose run --rm --no-deps -T gateway export --config /etc/undenia/gateway.yaml > export.jsonl
docker compose run --rm --no-deps -T gateway identity --config /etc/undenia/gateway.yaml > identity.json
uv run --no-project --with ../../../../sdks/python python ci/check.py export.jsonl identity.json result.json
