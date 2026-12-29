#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Starts the images written by build-images.sh the way they are meant to
# run (read-only root file system, no capability) and checks that they
# answer. Uses the image of this machine's architecture.
#
# The live capture of the sensor needs a host kernel: it is tested with the
# same binary by packaging/linux/test-installed.sh.
#
# Usage: test-images.sh <output directory of build-images.sh>
# Needs Docker, skopeo and curl.
set -euo pipefail

[ "$#" = 1 ] || { echo "usage: test-images.sh <directory>" >&2; exit 2; }
images="$(realpath "$1")"
tmp="$(mktemp -d)"
prefix="undenia-image-test-$$"
cleanup() {
  docker rm --force --volumes "${prefix}-server" "${prefix}-gateway" > /dev/null 2>&1 || true
  docker rmi --force "${prefix}:sensor" "${prefix}:gateway" "${prefix}:community-server" > /dev/null 2>&1 || true
  rm -rf "${tmp}"
}
trap cleanup EXIT

for image in sensor gateway community-server; do
  skopeo copy --quiet "oci-archive:${images}/${image}.tar" "docker-daemon:${prefix}:${image}"
done
locked=(--read-only --cap-drop=ALL --security-opt no-new-privileges)

wait_for() { # <container> <curl arguments...>
  local name="$1"; shift
  for _ in $(seq 30); do
    curl -fsS --noproxy 127.0.0.1 "$@" 2> /dev/null && return 0
    sleep 1
  done
  echo "${name} does not answer:" >&2
  docker logs "${name}" >&2
  return 1
}

echo "== sensor"
docker run --rm "${locked[@]}" "${prefix}:sensor" --version
docker run --rm "${locked[@]}" --tmpfs /var/lib/undenia "${prefix}:sensor" --config /etc/undenia/sensor.toml check-config

echo "== gateway"
# A configuration without any provider, and throwaway keys.
cat > "${tmp}/gateway.yaml" <<'YAML'
listen: 0.0.0.0:8787
admin_listen: 127.0.0.1:8788
data_dir: /var/lib/undenia-gateway
identity:
  signing_key: { env: UNDENIA_GATEWAY_SIGNING_KEY }
auth:
  token_key: { env: UNDENIA_GATEWAY_TOKEN_KEY }
admin:
  token: { env: UNDENIA_GATEWAY_ADMIN_TOKEN }
recording:
  store_bodies: false
YAML
chmod -R u=rwX,go=rX "${tmp}"
random_key() { head -c 32 /dev/urandom | base64 -w0 | tr '+/' '-_' | tr -d '='; }
UNDENIA_GATEWAY_SIGNING_KEY="$(random_key)" UNDENIA_GATEWAY_TOKEN_KEY="$(random_key)" \
  UNDENIA_GATEWAY_ADMIN_TOKEN="$(random_key)" \
  docker run -d --name "${prefix}-gateway" "${locked[@]}" -p 127.0.0.1::8787 \
  -e UNDENIA_GATEWAY_SIGNING_KEY -e UNDENIA_GATEWAY_TOKEN_KEY -e UNDENIA_GATEWAY_ADMIN_TOKEN \
  -v "${tmp}:/etc/undenia:ro" "${prefix}:gateway" > /dev/null
wait_for "${prefix}-gateway" "http://$(docker port "${prefix}-gateway" 8787/tcp)/healthz"
echo

echo "== community server"
docker run -d --name "${prefix}-server" "${locked[@]}" -p 127.0.0.1::8443 \
  "${prefix}:community-server" > /dev/null
# Self-signed certificate created at the first start.
wait_for "${prefix}-server" --insecure "https://$(docker port "${prefix}-server" 8443/tcp)/" > "${tmp}/index.html"
grep -q '/assets/index-' "${tmp}/index.html" || { echo "the dashboard is not served" >&2; exit 1; }
echo "dashboard served"
