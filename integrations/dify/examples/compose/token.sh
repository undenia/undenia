#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Issues a gateway token for an agent and prints it as UNDENIA_TOKEN=<token>.
# The token lasts 30 days (auth.max_token_ttl_secs in gateway.yaml): issue a new
# one and re-run configure_dify.py before it expires.
#
#   ./token.sh <agent id> [display name] > dify-token.env
set -euo pipefail
cd "$(dirname "$0")"
agent="${1:?usage: token.sh <agent id> [display name]}"
name="${2:-Dify (${agent})}"
image="${UNDENIA_GATEWAY_IMAGE:-undenia-gateway:dify-example}"
config="${UNDENIA_GATEWAY_CONFIG:-$(pwd)/gateway.yaml}"
docker run --rm --env-file undenia.env -v "${config}:/etc/undenia/gateway.yaml:ro" "$image" \
  token --config /etc/undenia/gateway.yaml --agent "$agent" --name "$name" --ttl 2592000 \
  --format env --env-name UNDENIA_TOKEN | tr -d '\r'
