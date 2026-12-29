# Packaging

Builds the installers for every platform. Users install a single package; they never need to know how the repository is organized.

## Layout

- `msi/` — Windows installer (WiX), user mode only (no kernel driver), Authenticode through SignPath ([CODE_SIGNING.md](../CODE_SIGNING.md))
- `signpath/` — reference copy of the SignPath artifact configuration
- `pkg/` — macOS package: the user-space sensor and its launchd job, no system extension (`check-no-extension.sh`); Developer ID signing and notarization in the release workflow when `APPLE_SIGNING_ENABLED` is `true`
- `linux/` — systemd unit, sysusers and tmpfiles entries, default configuration and maintainer scripts of the DEB and RPM packages. `build.sh` builds both from a sensor binary that embeds the eBPF programs, with `cargo deb` and `cargo generate-rpm` (metadata in `sensor/linux/Cargo.toml`); `test-installed.sh` installs the DEB and records an agent with the running service
- `container/` — distroless container images. `build-images.sh` assembles the released images (`ghcr.io/undenia/sensor`, `gateway`, `community-server`; amd64 and arm64) from the binaries of the release archives (`Dockerfile.release`); `test-images.sh` starts them. `Dockerfile.sensor` builds the sensor image from source

Kubernetes charts live in [`undenia/helm-charts`](https://github.com/undenia/helm-charts).

## Notes

Release signing happens in an isolated pipeline; this directory only defines how packages are assembled.

Status: DEB, RPM, MSI (user mode only), PKG (user-space sensor only) and container images built by CI and by the release workflow. See the [roadmap](../ROADMAP.md).
