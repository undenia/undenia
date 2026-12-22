#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Generates the gateway keys and a gateway token for the OpenHands GUI to .env
# (never commit it).
set -euo pipefail
cd "$(dirname "$0")"
if [ -f .env ]; then echo ".env already exists: remove it to start again" >&2; exit 1; fi
docker compose build gateway
keygen() { docker compose run --rm --no-deps -T gateway keygen | tr -d '\r\n'; }
umask 077
{
  echo "UNDENIA_GATEWAY_SIGNING_KEY=$(keygen)"
  echo "UNDENIA_GATEWAY_TOKEN_KEY=$(keygen)"
  echo "UNDENIA_GATEWAY_ADMIN_TOKEN=$(keygen)$(keygen)"
  echo "OPENAI_API_KEY=${OPENAI_API_KEY:-replace-with-your-provider-key}"
} > .env
token=$(docker compose run --rm --no-deps -T gateway token --config /etc/undenia/gateway.yaml \
  --agent openhands-gui --name "OpenHands GUI" --ttl 86400 | tr -d '\r\n')
echo "UNDENIA_TOKEN=${token}" >> .env
echo "Wrote .env. Start with: docker compose up -d, then ./configure.sh"
