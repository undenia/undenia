# Sensor core (Rust)

Platform-independent core of the [Undenia sensor](../README.md), crate
`undenia-sensor-core`. Capture layers (eBPF on Linux, ETW on Windows,
user-space sampling or Endpoint Security on macOS) push observations; the core does the rest.

| Module | Role |
| --- | --- |
| `model` | Common capture model (exec, fork, exit, file, connect, signal, SDK events) |
| `rules`, `tracker` | Agent recognition (names, paths, arguments, cgroups) and process-tree attribution |
| `redact` | Secret masking in command lines |
| `pipeline` | Chaining with `undenia-format`, checkpoints (1000 events / 10 s / stop), heartbeats, gap declaration, tamper events |
| `keys`, `secure_file` | Ed25519 key in a 0600 file behind the `CheckpointSigner` trait (TPM-ready) |
| `journal` | Encrypted (XChaCha20-Poly1305), bounded, crash-safe, append-only local buffer |
| `transport`, `uploader` | gRPC (tonic + rustls, mTLS) and file transports; resume on `BatchAck.stored_seq`, bounded backoff |
| `sdk` | Unix socket for SDK events, peer credentials from the kernel |
| `stats`, `metrics`, `health` | Counters, optional Prometheus endpoint, status file |
| `config`, `runtime` | Validated TOML configuration; start-up order for privileged capture layers |

## Notes

- Uses `undenia-format` from this workspace. The private `cloud` repository
  depends on it by git branch during development; it moves to `main` or a
  published version at merge.
- Event kind `sensor.tamper` (signals sent to the sensor, agent writes to
  protected paths) is specified in SPEC §6.
- Ingestion follows SPEC §9: the service answers an empty *hello* batch with
  its current position, sets `BatchAck.has_stored` so that `stored_seq = 0`
  means "event 0 stored", and treats a re-sent event with the same position
  and hash as a duplicate. With a service that does not set `has_stored`,
  position 0 is re-sent when `stored_seq = 0`.
