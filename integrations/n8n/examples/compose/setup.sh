#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Generates the gateway keys, a gateway token for n8n and n8n's encryption
# key to .env (never commit it), and unpacks the Undenia community node to
# nodes/ (n8n's community nodes folder). Needs Docker, Node.js and pnpm.
set -euo pipefail
cd "$(dirname "$0")"
if [ -f .env ]; then echo ".env already exists: remove it to start again" >&2; exit 1; fi

# The community node, as npm would install it.
(cd ../.. && pnpm install --frozen-lockfile && pnpm build)
rm -rf nodes && mkdir -p nodes/node_modules/n8n-nodes-undenia
tarball=$(cd ../.. && npm pack --ignore-scripts --silent --pack-destination "$PWD/examples/compose")
tar -xzf "$tarball" -C nodes/node_modules/n8n-nodes-undenia --strip-components=1
rm -f "$tarball"
printf '{"name":"installed-nodes","private":true,"dependencies":{"n8n-nodes-undenia":"*"}}\n' > nodes/package.json
chmod -R a+rX nodes

docker compose build gateway
keygen() { docker compose run --rm --no-deps -T gateway keygen | tr -d '\r\n'; }
umask 077
{
  echo "UNDENIA_GATEWAY_SIGNING_KEY=$(keygen)"
  echo "UNDENIA_GATEWAY_TOKEN_KEY=$(keygen)"
  echo "UNDENIA_GATEWAY_ADMIN_TOKEN=$(keygen)$(keygen)"
  echo "OPENAI_API_KEY=${OPENAI_API_KEY:-replace-with-your-provider-key}"
  echo "N8N_ENCRYPTION_KEY=$(keygen)"
} > .env
token=$(docker compose run --rm --no-deps -T gateway token --config /etc/undenia/gateway.yaml \
  --agent n8n-example --name "n8n example" --ttl 86400 | tr -d '\r\n')
echo "UNDENIA_TOKEN=${token}" >> .env
echo "Wrote .env and nodes/. Start with: docker compose up -d, then open http://127.0.0.1:5678"
