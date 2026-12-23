#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# CI run of the Docker Compose example against a real Dify:
#
#   ci/run.sh <dify version>      # a release tag of langgenius/dify, or "latest"
#
# Fetches Dify's docker/ folder at that tag, starts Dify (API, worker, plugin
# daemon, SSRF proxy and their databases) with docker-compose.undenia.yaml and
# the CI services, configures it with configure_dify.py, drives an agent app
# through Dify's service API (ci/drive.py), stops the gateway to check failure
# isolation, then verifies and checks the gateway's export (ci/check.py).
set -euo pipefail
cd "$(dirname "$0")/.."
export UNDENIA_DIR="$PWD"
versions="$UNDENIA_DIR/ci/dify-versions.txt"
pick() { awk -v k="$1" '$1 == k { print $2 }' "$versions"; }
version="${1:?usage: ci/run.sh <dify version>}"
case "$version" in
  lowest|locked) version="$(pick "$version")" ;;
  latest)
    # The newest plugin release too (the weekly canary).
    DIFY_PLUGIN="${DIFY_PLUGIN:-$(curl -fsS 'https://marketplace.dify.ai/api/v1/plugins/langgenius/openai_api_compatible/versions?page=1&page_size=1' \
      | python3 -c 'import json, sys; print(json.load(sys.stdin)["data"]["versions"][0]["unique_identifier"])')}"
    version="$(git ls-remote --tags --refs https://github.com/langgenius/dify.git \
      | sed -n 's#.*refs/tags/\([0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*\)$#\1#p' | sort -V | tail -1)" ;;
esac
plugin="${DIFY_PLUGIN:-$(pick plugin)}"
otel=""
if [ "$(printf '%s\n%s\n' "$(pick otel-lowest)" "$version" | sort -V | head -1)" = "$(pick otel-lowest)" ]; then
  otel="--otel"
fi
echo "Dify ${version}, plugin ${plugin%%@*}, traces: ${otel:-off}"

work="${RUNNER_TEMP:-/tmp}/dify-${version}"
rm -rf "$work"
git clone -q --depth 1 --branch "$version" --filter=blob:none --sparse \
  https://github.com/langgenius/dify.git "$work"
git -C "$work" sparse-checkout set docker
dify="$work/docker"

export OPENAI_API_KEY=ci-provider-key
export UNDENIA_GATEWAY_CONFIG="$UNDENIA_DIR/ci/gateway.yaml"
export COMPOSE_FILE="docker-compose.yaml:$UNDENIA_DIR/docker-compose.undenia.yaml:$UNDENIA_DIR/ci/docker-compose.ci.yaml"
export DIFY_EMAIL=ci-admin@example.com
DIFY_PASSWORD="Ci1$(python3 -c 'import secrets; print(secrets.token_urlsafe(12))')"
export DIFY_PASSWORD

cleanup() {
  (cd "$dify" && docker compose logs --no-color > "$UNDENIA_DIR/ci-logs.txt" 2>&1) || true
  cat "$UNDENIA_DIR/ci/state/progress" "$UNDENIA_DIR/ci/state/direct/progress" >> "$UNDENIA_DIR/ci-logs.txt" 2>/dev/null || true
  (cd "$dify" && docker compose down -v) || true
  rm -rf "$UNDENIA_DIR/undenia.env" "$UNDENIA_DIR/dify-token.env" "$UNDENIA_DIR/ci/state" || true
}
trap cleanup EXIT

./setup.sh dify
mkdir -p ci/state/direct && chmod -R 0777 ci/state
./token.sh dify-app-ci "Dify CI apps" > ci/state/app-token.env
set -a
# shellcheck source=/dev/null
. ./dify-token.env
set +a
UNDENIA_APP_TOKEN="$(sed -n 's/^UNDENIA_TOKEN=//p' ci/state/app-token.env)"
export UNDENIA_APP_TOKEN

cd "$dify"
cp .env.example .env
if grep -q '^DIFY_AGENT_LOCAL_SANDBOX_AUTH_TOKEN=' .env; then
  sed -i "s/^DIFY_AGENT_LOCAL_SANDBOX_AUTH_TOKEN=.*/DIFY_AGENT_LOCAL_SANDBOX_AUTH_TOKEN=$(openssl rand -hex 32)/" .env
fi
docker compose up -d api worker plugin_daemon ssrf_proxy undenia-gateway fake-provider mcp-server direct-provider
for _ in $(seq 1 180); do
  curl -fsS -o /dev/null http://127.0.0.1:5001/health 2>/dev/null && break
  sleep 5
done
curl -fsS http://127.0.0.1:5001/health && echo

python3 "$UNDENIA_DIR/ci/drive.py" main --state "$UNDENIA_DIR/ci/state" --plugin "$plugin" $otel
docker compose stop undenia-gateway
python3 "$UNDENIA_DIR/ci/drive.py" isolation --state "$UNDENIA_DIR/ci/state"
docker compose stop
docker compose run --rm --no-deps -T undenia-gateway export --config /etc/undenia/gateway.yaml > "$UNDENIA_DIR/export.jsonl"
docker compose run --rm --no-deps -T undenia-gateway identity --config /etc/undenia/gateway.yaml > "$UNDENIA_DIR/identity.json"
cd "$UNDENIA_DIR"
uv run --no-project --with ../../../../sdks/python python ci/check.py export.jsonl identity.json $otel
