# Undenia Community server

`undenia-server` is the free, self-hosted edition of the Undenia platform: one
binary (or one container) that receives evidence from Undenia sensors and
gateways, checks it, stores it append-only, raises alerts and lets you verify
and export it. It serves one organization on one machine.

Everything that produces or verifies evidence is open source (Apache 2.0).
Multi-tenancy, SSO, qualified (eIDAS) timestamps, guaranteed long-term WORM
storage in the cloud and billing are part of the hosted platform and are not
in this code base.

## What it does

| Area | Details |
| --- | --- |
| Ingestion | gRPC (`undenia.v1.Ingest/Send`, [`spec/proto`](../spec/proto/)) and HTTP (`POST /v1/ingest`, NDJSON or Protobuf). TLS 1.3 only, hybrid post-quantum key exchange preferred. Optional mTLS for sensors. |
| Enrolment | Single-use, expiring enrolment tokens created by an administrator. A sensor registers its UUID and its Ed25519 public key, and receives a bearer token and, if it sent a certificate request, a client certificate from the server's private sensor CA. |
| Verification on arrival | Every batch is checked with the reference crate [`undenia-format`](../spec/rust/) before anything is written: strict parsing, canonical form, chain continuity, checkpoint signatures by the key in force, key rotations signed by the previous key. A batch that breaks the chain, forks it, goes back in time or carries a bad signature is rejected as a whole and raises an integrity alert. Identical retransmissions are accepted and ignored. |
| Storage | SQLite (WAL, `synchronous = FULL`). Events, checkpoints, key registrations, anchors, the purge journal and the audit log are append-only: SQLite triggers refuse every `UPDATE` and `DELETE`, except deletions by the configured retention, which only purges up to a signed checkpoint and records each purge. |
| Timeline | `GET /v1/events`, newest first, cursor pagination, filters by sensor, agent, kind or kind family, observation time. |
| Export | `GET /v1/export` (JSON Lines, [SPEC §7](../spec/SPEC.md)), `GET /v1/export/keys` (registered public keys for `undenia-verify --keys`), `GET /v1/export/anchors` (`anchors.jsonl`). `POST /v1/verify` runs the same verifier on the stored data. |
| Anchoring | Optional, disabled by default: free Bitcoin anchoring through public OpenTimestamps calendars (see below). |
| Detection | Rules in the [`undenia/rules`](https://github.com/undenia/rules) format (Sigma-compatible YAML), evaluated on every accepted event, including correlation rules. Built-in integrity alerts: rejected batches, declared gaps, silent sensors, stopped sensors, approval mismatches. |
| Approvals | A gateway registers a pending action (`POST /v1/sensor/approvals`, and `approval.requested` in its chain); a person approves or denies it in the dashboard; the gateway polls the decision and records `approval.decided`. Without a decision before the deadline, the request expires and counts as denied. If the recorded decision differs from the human one, an alert is raised. |
| Accounts | Local accounts (Argon2id), roles `admin` and `member`, cookie sessions with CSRF tokens, expiring API tokens, failed-login throttling, audit log. |
| Interface | React dashboard embedded in the binary, built on [`@undenia/ui`](../ui/): agents and sensors, timeline, verification, alerts, approvals, export, settings. English, French and Spanish. |
| Probes | `GET /healthz` (process alive) and `GET /readyz` (database answers), unauthenticated, for orchestrators. |
| API | REST under `/v1`, described in OpenAPI 3.1 at `/v1/openapi.json` (also `undenia-server openapi`). |

## Quick start

```bash
cargo build --release -p undenia-server      # from the repository root
./target/release/undenia-server --config community-server/config.example.toml
```

At first start the server writes a one-time setup token to
`<data_dir>/setup-token` (mode 0600) and logs where it is. Open
`https://localhost:8443`, paste the token and create the first administrator.
Without a browser, create it from the command line instead:

```bash
echo 'a long passphrase' | undenia-server --config config.toml user add --admin alice
```

Then enrol a sensor: **Settings → Enrol a sensor or gateway** creates a
single-use token for the sensor's installer. The step-by-step walkthrough is
in the [first run guide](https://docs.undenia.com/latest/en/getting-started/first-run/).

### Container

```bash
docker build -f community-server/Dockerfile -t undenia/community-server .
docker compose -f community-server/docker/docker-compose.yml up -d
docker compose -f community-server/docker/docker-compose.yml exec undenia \
  undenia-server --config /etc/undenia/config.toml print-setup-token
```

The image is distroless, runs as UID 65532, needs no capability and works
with a read-only root file system; the only writable path is the
`/var/lib/undenia` volume. The web interface is published on the loopback
interface only in the example; put a reverse proxy in front to expose it.

## Configuration

One TOML file, every key optional, unknown keys rejected:
[`config.example.toml`](config.example.toml) documents all of them. The file
holds no secret. Check a file with `undenia-server --config FILE check-config`.

Defaults are safe: listeners on `127.0.0.1`, TLS on with a generated private
CA (`tls.mode = "auto"`), anchoring off, sessions ending after 30 minutes of
inactivity. Plain HTTP (`tls.mode = "off"`) is refused unless both listeners
are on a loopback address, behind a TLS reverse proxy on the same machine.

## Security model

- **Evidence**: the server never signs, modifies or reorders events; it only
  accepts what continues the stored chain. Exports are verifiable offline
  without trusting the server: signatures come from the sensors' keys,
  registered at enrolment and exported with `/v1/export/keys`.
- **Append-only**: SQLite triggers protect the evidence tables against
  application bugs and SQL injection. They do not protect against someone who
  can write the database file directly; that is what the sensors' signatures,
  offline verification and anchoring are for. Keep `data_dir` private.
- **Authentication**: Argon2id (19 MiB, 2 passes) with a constant-time path
  for unknown users; sessions in an `HttpOnly; Secure; SameSite=Strict`
  `__Host-` cookie, only the SHA-256 of the session id is stored; every
  state-changing request with a session needs the `X-CSRF-Token` header and a
  JSON body; API tokens expire (at most `auth.api_token_max_days`) and are
  stored hashed; failed logins are throttled per username and per address.
- **Sensors**: enrolment tokens are single use and expire; sensor tokens only
  work on sensor endpoints; a sensor can only send its own events; revocation
  is final. With `grpc.client_auth = "required"`, only certificates issued by
  the server's sensor CA are accepted on the gRPC port.
- **HTTP**: strict Content-Security-Policy (`default-src 'none'`, scripts and
  styles from the same origin only, no inline code, no framing),
  `X-Content-Type-Options`, `Referrer-Policy: no-referrer`, HSTS with TLS,
  `Cache-Control: no-store` on the API, body size limits (64 KiB for the API,
  8 MiB for ingestion), request, header and TLS handshake timeouts.
- **Rules**: YAML is read with a bounded parser that refuses anchors and
  aliases; regular expressions have size limits; captured content is only
  compared, never executed.
- **Logs and audit**: no secret, token or event content is logged. Logins,
  exports, verifications, decisions, enrolments, sensor status changes,
  account and token changes and purges are recorded in the append-only audit
  log (`GET /v1/audit`, administrators).

## Retention

`retention.days` (default 30, `0` keeps everything) deletes old events every
hour, per sensor, only up to the last checkpoint before the cutoff, so that
the remaining events still start right after a signed checkpoint and verify as
intact. Each purge is written to the append-only `purges` table and to the
audit log. Checkpoints are never deleted.

## OpenTimestamps anchoring

Disabled by default. With `[anchoring] enabled = true`, every
`interval_minutes` the checkpoints not yet anchored are grouped in an RFC 6962
Merkle tree (leaves `undenia/v1/anchor-leaf`, [SPEC §8](../spec/SPEC.md)). Only
the 32-byte root is sent to each calendar; nothing else leaves the server. The
calendars' answers are stored as standard `.ots` proofs whose digest is the
root, and exported in `anchors.jsonl` with the list of checkpoints of each
tree. The proofs are *pending* until the calendar's Bitcoin transaction is
confirmed (a few hours): complete them with the OpenTimestamps client
(`ots upgrade`), then check them with `ots verify`. Anchoring needs outbound
HTTPS to the calendars (the `HTTPS_PROXY` variable is honoured). Builds
without the `opentimestamps` Cargo feature have no HTTP client at all.

## Backups

The database is a single SQLite file, `<data_dir>/undenia.db`, in WAL mode.
Take a consistent copy while the server runs:

```bash
undenia-server --config config.toml backup /backups/undenia-$(date +%F).db
```

(`VACUUM INTO` under the hood; the destination must not exist.) Also back up
`<data_dir>/tls`, which holds the private CAs: without the sensor CA, issued
client certificates cannot be renewed. Restore by stopping the server and
copying the backup over `undenia.db` (remove `undenia.db-wal` and
`undenia.db-shm`). Store backups encrypted: they contain the evidence.

## Development

```bash
# Backend (from the repository root)
CARGO_BUILD_JOBS=1 cargo test -p undenia-server
cargo clippy -p undenia-server --all-targets -- -D warnings
# Conformance with the community rules' own test cases
UNDENIA_RULES_DIR=../rules cargo test -p undenia-server --lib community_rules

# Web interface
cd community-server/web
npm ci && npm run i18n:check && npm run build     # writes web/dist, embedded at the next cargo build
npm run dev                                       # against a server with tls.mode = "off"
UNDENIA_SERVER_BIN=../../target/debug/undenia-server npx playwright test
```

Without `web/dist`, the binary still builds and serves a placeholder page.

### `@undenia/ui` dependency

During development the interface depends on the design system in the same
repository: `"@undenia/ui": "file:../../ui"` in `web/package.json` (npm links
the folder; Vite deduplicates React). Build `ui/` first (`npm ci && npm run
build -w ui` at the repository root). Once `@undenia/ui` is published on npm,
replace it with a version range (`"@undenia/ui": "^0.1.0"`), run `npm
install` to refresh `package-lock.json` with the registry integrity hash, and
drop the `ui` stage of the Dockerfile.

### Tests

- Unit tests: configuration, TLS material, password hashing and policies,
  limiter, YAML loader, rule engine (selections, modifiers, conditions,
  correlation, CIDR), anchoring file format.
- Integration tests (`tests/integration.rs`): a simulated sensor enrols and
  streams over gRPC; the export verifies as intact offline; tampered,
  forked, rolled-back, re-keyed, out-of-order and foreign batches are rejected
  with alerts while the stored chain stays intact; key rotation; unsigned
  tail; retention keeps the rest verifiable; the database refuses direct
  updates and deletions; approvals round trip; detection rules; mTLS
  enrolment and ingestion; authentication, CSRF, roles, API and sensor
  tokens, throttling, single-use tokens, body limits, security headers.
- End-to-end tests (`web/e2e`, Playwright): first run, a sensor written in
  TypeScript enrols and sends a signed batch, the chain verifies in the UI, an
  approval is granted, languages switch, sign-out, no CSP violation.

## License

Apache License 2.0. See [LICENSE](../LICENSE).
