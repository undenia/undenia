# SPDX-License-Identifier: Apache-2.0
# Build from the repository root:
#   docker build -f gateway/Dockerfile -t undenia-gateway .
# Pin both base images by digest in production builds.

FROM docker.io/library/rust:1-bookworm AS build
RUN apt-get update \
 && apt-get install -y --no-install-recommends cmake clang \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY . .
# Optional: limit parallel jobs on small build machines.
ARG JOBS=
RUN if [ -n "$JOBS" ]; then export CARGO_BUILD_JOBS="$JOBS"; fi \
 && cargo build --release --locked -p undenia-gateway \
 && install -D -m 0755 target/release/undenia-gateway /out/undenia-gateway

# Distroless, non-root (uid 65532), CA certificates included, no shell.
FROM gcr.io/distroless/cc-debian12:nonroot
COPY --from=build /out/undenia-gateway /usr/local/bin/undenia-gateway
USER 65532:65532
# 8787: agents (LLM and MCP proxy). 8788: administration (approvals).
EXPOSE 8787 8788
# Mount the configuration at /etc/undenia/gateway.yaml and a writable volume at
# /var/lib/undenia-gateway; run with a read-only root filesystem.
VOLUME ["/var/lib/undenia-gateway"]
ENTRYPOINT ["/usr/local/bin/undenia-gateway"]
CMD ["serve", "--config", "/etc/undenia/gateway.yaml"]
