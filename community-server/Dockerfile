# syntax=docker/dockerfile:1
# SPDX-License-Identifier: Apache-2.0
#
# Undenia Community server: one static-ish binary in a distroless image,
# running as a non-root user with a read-only root file system.
#
# Build from the repository root (the web interface needs ../ui):
#   docker build -f community-server/Dockerfile -t undenia/community-server .
#
# Release builds pin every base image by digest (see the release workflow).

ARG NODE_IMAGE=node:22-bookworm-slim
ARG RUST_IMAGE=rust:1-bookworm
ARG RUNTIME_IMAGE=gcr.io/distroless/cc-debian12:nonroot

# --- Web interface ----------------------------------------------------------
FROM ${NODE_IMAGE} AS web
WORKDIR /src
COPY package.json package-lock.json ./
COPY ui/ ui/
RUN npm ci --ignore-scripts --no-audit --no-fund && npm run build -w ui
COPY community-server/web/ community-server/web/
WORKDIR /src/community-server/web
RUN npm ci --ignore-scripts --no-audit --no-fund && npm run i18n:check && npm run build

# --- Server binary ----------------------------------------------------------
FROM ${RUST_IMAGE} AS build
WORKDIR /src
COPY . .
COPY --from=web /src/community-server/web/dist community-server/web/dist
RUN cargo build --release --locked -p undenia-server \
 && install -D -m 0755 target/release/undenia-server /out/usr/local/bin/undenia-server \
 && install -d -m 0700 /out/var/lib/undenia \
 && install -D -m 0644 community-server/docker/config.toml /out/etc/undenia/config.toml

# --- Runtime ----------------------------------------------------------------
FROM ${RUNTIME_IMAGE}
LABEL org.opencontainers.image.title="Undenia Community server" \
      org.opencontainers.image.source="https://github.com/undenia/undenia" \
      org.opencontainers.image.licenses="Apache-2.0"
COPY --from=build /out/usr/local/bin/undenia-server /usr/local/bin/undenia-server
COPY --from=build /out/etc/undenia/config.toml /etc/undenia/config.toml
COPY --from=build --chown=65532:65532 /out/var/lib/undenia /var/lib/undenia
USER 65532:65532
VOLUME ["/var/lib/undenia"]
EXPOSE 8443 7443
ENTRYPOINT ["/usr/local/bin/undenia-server", "--config", "/etc/undenia/config.toml"]
CMD ["serve"]
