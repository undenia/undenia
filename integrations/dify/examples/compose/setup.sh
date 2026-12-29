#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Builds the undenia-gateway image, generates the gateway keys (undenia.env, read
# by the gateway container) and issues a gateway token for the Dify workspace
# (dify-token.env, read by configure_dify.py). Never commit either file.
#
#   ./setup.sh [agent id]        # default agent id: dify
#
# OPENAI_API_KEY (your provider key) is copied to undenia.env: only the gateway
# sees it. Issue more tokens later (one per Dify workspace, or per app for
# traces) with ./token.sh <agent id>.
set -euo pipefail
cd "$(dirname "$0")"
agent="${1:-dify}"
image="${UNDENIA_GATEWAY_IMAGE:-undenia-gateway:dify-example}"
if [ -f undenia.env ]; then echo "undenia.env already exists: remove it to start again" >&2; exit 1; fi
docker build -q -t "$image" -f ../../../../gateway/Dockerfile ../../../.. >/dev/null
keygen() { docker run --rm "$image" keygen | tr -d '\r\n'; }
umask 077
{
  echo "UNDENIA_GATEWAY_SIGNING_KEY=$(keygen)"
  echo "UNDENIA_GATEWAY_TOKEN_KEY=$(keygen)"
  echo "UNDENIA_GATEWAY_ADMIN_TOKEN=$(keygen)$(keygen)"
  echo "OPENAI_API_KEY=${OPENAI_API_KEY:-replace-with-your-provider-key}"
} > undenia.env
./token.sh "$agent" > dify-token.env
echo "Wrote undenia.env and dify-token.env (agent ${agent})."
echo "In Dify's docker/.env add:"
echo "  UNDENIA_DIR=$(pwd)"
echo "  COMPOSE_FILE=docker-compose.yaml:$(pwd)/docker-compose.undenia.yaml"
echo "then: docker compose up -d, and configure_dify.py (see README.md)."
