# SPDX-License-Identifier: Apache-2.0
# Build from the repository root:
#   docker build -f gateway/Dockerfile -t undenia-gateway .
# Pin both base images by digest in production builds.

# Pinned by digest (multi-arch index, resolved 2026-12-08); Dependabot updates it.
# rust:1-bookworm = Rust 1.100.1
FROM docker.io/library/rust:1-bookworm@sha256:e8e9a26557403bec5a37ba8b0c3f57ec0992f984ade7dee820071ab418a86b85 AS build
RUN apt-get update \
 && apt-get install -y --no-install-recommends cmake clang \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY . .
# Optional: limit parallel jobs on small build machines.
ARG JOBS=
RUN if [ -n "$JOBS" ]; then export CARGO_BUILD_JOBS="$JOBS"; fi \
 && cargo build --release --locked -p undenia-gateway \
 && install -D -m 0755 target/release/undenia-gateway /out/undenia-gateway \
 && install -d -m 0750 /out/data

# Distroless, non-root (uid 65532), CA certificates included, no shell.
# distroless/cc-debian12:nonroot
FROM gcr.io/distroless/cc-debian12:nonroot@sha256:9dac0a79194e45a7da0158a9c6da57b217585af0786db3845d1f0ec1a0dd182f
COPY --from=build /out/undenia-gateway /usr/local/bin/undenia-gateway
# Owned by the runtime user, so that a fresh named volume mounted here is
# writable (Docker copies the ownership of the image's directory).
COPY --from=build --chown=65532:65532 /out/data /var/lib/undenia-gateway
USER 65532:65532
# Ownership proof for the MCP registry entry (gateway/server.json).
LABEL io.modelcontextprotocol.server.name="io.github.undenia/undenia-gateway"
# 8787: agents (LLM and MCP proxy). 8788: administration (approvals).
EXPOSE 8787 8788
# Mount the configuration at /etc/undenia/gateway.yaml and a writable volume at
# /var/lib/undenia-gateway; run with a read-only root filesystem.
VOLUME ["/var/lib/undenia-gateway"]
ENTRYPOINT ["/usr/local/bin/undenia-gateway"]
CMD ["serve", "--config", "/etc/undenia/gateway.yaml"]
