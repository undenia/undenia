# Sensor

Observes what an agent really does on its machine and emits signed events. One shared Rust core, one capture layer per operating system.

## Layout

- `core/` — Rust core: event pipeline, signing, hash chain, encrypted local buffer, mTLS upload
- `linux/` — eBPF programs built with Aya (CO-RE, tracepoints, LSM hooks), kernel 5.8+
- `windows/` — ETW consumer (`ferrisetw`) and service
- `windows-driver/` — optional file system minifilter driver (C, Windows Driver Kit); not shipped until it can be production-signed: the released Windows sensor runs with ETW only
- `macos/` — user-space daemon in Rust (libproc, kqueue, FSEvents; no restricted entitlement; best-effort capture, `capture_mode = "userspace"`), the released macOS sensor; and the Endpoint Security system extension in Swift with the core inside it, kept and built by CI but not shipped until Apple grants the entitlement

## Notes

The sensor runs with elevated privileges. Keep the attack surface minimal: no listening port, no remote command execution, signed configuration only.

Status: the core and the Linux, Windows (ETW) and macOS (user space) capture layers are in development (see [`core/`](core/README.md), [`linux/`](linux/README.md), [`windows/`](windows/README.md), [`macos/`](macos/README.md)). See the [roadmap](../ROADMAP.md).
