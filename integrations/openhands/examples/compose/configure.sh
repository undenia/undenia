#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Points the OpenHands GUI at undenia-gateway: the model goes through the
# gateway's OpenAI route, and the MCP server `notes` (declared in gateway.yaml)
# through its MCP proxy, both with the gateway token from .env. Same as
# Settings → LLM (Advanced: Base URL, API key) and Settings → MCP in the GUI.
#
#   ./configure.sh [model]        # default model: openai/gpt-4o-mini
#
# OPENHANDS_URL (default http://127.0.0.1:3000) is where the GUI listens;
# GATEWAY_FROM_SANDBOX (default http://host.docker.internal:8787) is how the
# OpenHands sandbox containers reach the gateway; MCP_SERVER (default notes)
# is the gateway's MCP server to add, or "none".
set -euo pipefail
cd "$(dirname "$0")"
set -a; . ./.env; set +a
model="${1:-openai/gpt-4o-mini}"
openhands="${OPENHANDS_URL:-http://127.0.0.1:3000}"
gateway="${GATEWAY_FROM_SANDBOX:-http://host.docker.internal:8787}"
server="${MCP_SERVER:-notes}"
mcp="{}"
if [ "$server" != none ]; then
  mcp=$(printf '{"%s": {"url": "%s/mcp/%s", "transport": "http", "auth": {"strategy": "bearer", "value": "%s"}}}' \
    "$server" "$gateway" "$server" "$UNDENIA_TOKEN")
fi
payload=$(printf '{"agent_settings_diff": {"llm": {"model": "%s", "base_url": "%s/openai/v1", "api_key": "%s"}, "mcp_config": %s}}' \
  "$model" "$gateway" "$UNDENIA_TOKEN" "$mcp")
# The payload holds the token: sent on stdin, never on the command line.
printf '%s' "$payload" | curl -fsS -X POST "$openhands/api/v1/settings" \
  -H "content-type: application/json" --data-binary @-
echo
echo "OpenHands now calls ${model} through undenia-gateway (${gateway})."
