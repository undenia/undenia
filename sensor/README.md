# Sensor

Observes what an agent really does on its machine and emits signed events. One shared Rust core, one capture layer per operating system.

## Layout

- `core/` — Rust core: event pipeline, signing, hash chain, encrypted local buffer, mTLS upload
- `linux/` — eBPF programs built with Aya (CO-RE, tracepoints, LSM hooks), kernel 5.8+
- `windows/` — ETW consumer (`ferrisetw`) and service
- `windows-driver/` — optional file system minifilter driver (C, Windows Driver Kit); not shipped until it can be production-signed: the released Windows sensor runs with ETW only
- `macos/` — system extension in Swift (Endpoint Security, NetworkExtension), talks to the core over XPC

## Notes

The sensor runs with elevated privileges. Keep the attack surface minimal: no listening port, no remote command execution, signed configuration only.

Status: the core and the Linux capture layer are in development (see [`core/`](core/README.md) and [`linux/`](linux/README.md)); Windows and macOS are not started. See the [roadmap](../ROADMAP.md).
