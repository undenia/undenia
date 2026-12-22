#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Generates the gateway keys and a gateway token for the OpenClaw host to .env,
# a local TLS certificate to tls/ (never commit either), and an empty
# workspace/ folder for the agent.
set -euo pipefail
cd "$(dirname "$0")"
if [ -f .env ] || [ -d tls ]; then echo ".env or tls/ already exists: remove them to start again" >&2; exit 1; fi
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
  --agent openclaw-host --name "OpenClaw host" --ttl 86400 | tr -d '\r\n')
echo "UNDENIA_TOKEN=${token}" >> .env

# A local CA and a certificate for the name `undenia-gateway` (Caddy's TLS).
mkdir -p tls
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 365 \
  -subj "/CN=Undenia example CA" -addext "basicConstraints=critical,CA:TRUE" \
  -addext "keyUsage=critical,keyCertSign,cRLSign" -keyout tls/ca.key -out tls/ca.crt 2>/dev/null
openssl req -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes \
  -subj "/CN=undenia-gateway" -keyout tls/server.key -out tls/server.csr 2>/dev/null
printf '%s\n' "subjectAltName=DNS:undenia-gateway" "extendedKeyUsage=serverAuth" \
  "keyUsage=critical,digitalSignature" "authorityKeyIdentifier=keyid" "subjectKeyIdentifier=hash" > tls/ext.cnf
openssl x509 -req -in tls/server.csr -CA tls/ca.crt -CAkey tls/ca.key -CAcreateserial \
  -days 365 -extfile tls/ext.cnf -out tls/server.crt 2>/dev/null
rm -f tls/ca.key tls/server.csr tls/ext.cnf tls/ca.srl
chmod 0644 tls/ca.crt tls/server.crt tls/server.key
umask 022
mkdir -p workspace && chmod 0777 workspace  # the OpenClaw container runs as uid 1000
echo "Wrote .env. Start with: docker compose up -d"
