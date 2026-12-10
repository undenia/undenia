# Packaging

Builds the installers for every platform. Users install a single package; they never need to know how the repository is organized.

## Layout

- `msi/` — Windows installer (WiX), user mode only (no kernel driver), Authenticode through SignPath ([CODE_SIGNING.md](../CODE_SIGNING.md))
- `signpath/` — reference copy of the SignPath artifact configuration
- `pkg/` — macOS package, signed and notarized
- `linux/` — systemd unit, sysusers and tmpfiles entries, default configuration and maintainer scripts of the DEB and RPM packages (built with `cargo deb` and `cargo generate-rpm`, metadata in `sensor/linux/Cargo.toml`)
- `container/` — distroless container images (`Dockerfile.sensor`: multi-stage build of the eBPF object and the sensor)

Kubernetes charts live in [`undenia/helm-charts`](https://github.com/undenia/helm-charts).

## Notes

Release signing happens in an isolated pipeline; this directory only defines how packages are assembled.

Status: Linux sensor packaging and container image in development; MSI and PKG not started. See the [roadmap](../ROADMAP.md).
