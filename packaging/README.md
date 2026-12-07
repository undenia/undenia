# Packaging

Builds the installers for every platform. Users install a single package; they never need to know how the repository is organized.

## Layout

- `msi/` — Windows installer (WiX), signed with Authenticode
- `pkg/` — macOS package, signed and notarized
- `linux/` — DEB and RPM packages (`nfpm`)
- `container/` — distroless container images

Kubernetes charts live in [`undenia/helm-charts`](https://github.com/undenia/helm-charts).

## Notes

Release signing happens in an isolated pipeline; this directory only defines how packages are assembled.

Status: not started. See the [roadmap](../ROADMAP.md).
