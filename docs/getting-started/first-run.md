---
title: First run in five minutes
description: Record and verify your first agent session in five minutes.
---

This guide starts the free, self-hosted **Community server**, enrols a first
sensor and verifies its log. For the hosted platform, sign in at
undenia.com instead.

## 1. Start the server

With Docker:

```bash
git clone https://github.com/undenia/undenia && cd undenia
docker compose -f community-server/docker/docker-compose.yml up -d
docker compose -f community-server/docker/docker-compose.yml logs undenia | grep "server certificate"
```

Or from source, with a Rust toolchain:

```bash
cargo build --release -p undenia-server
sudo install -m 0755 target/release/undenia-server /usr/local/bin/
sudo install -d -m 0700 -o "$USER" /var/lib/undenia
undenia-server --config community-server/config.example.toml
```

The server listens on `https://localhost:8443` (web interface and API) and on
port 7443 (gRPC ingestion). It generates its own certificate authority on the
first start and logs the SHA-256 fingerprint of its certificate: your browser
will warn about the certificate once; compare the fingerprint, or configure
your own certificate (`tls.mode = "files"`).

## 2. Create the administrator

On the first start, no account exists. The server writes a single-use setup
token in its data directory. Read it:

```bash
# container
docker compose -f community-server/docker/docker-compose.yml exec undenia \
  undenia-server --config /etc/undenia/config.toml print-setup-token
# binary
undenia-server --config community-server/config.example.toml print-setup-token
```

Open `https://localhost:8443`, paste the token, choose a username and a
password of at least 12 characters. The token is deleted once the account
exists.

## 3. Enrol a sensor

In **Settings → Enrol a sensor or gateway**, enter the machine's name and
create a token. It is shown once and expires after an hour. Give it, with the
server's certificate fingerprint, to the sensor installer, for example
(see the sensor's documentation for the exact options):

```bash
sudo undenia enroll --server https://undenia.example.lan:8443 \
  --grpc undenia.example.lan:7443 --pin <sha256> --token ude_…
```

The sensor sends its identifier and public key; the server answers with an
ingestion token and, when the sensor asks for one, a client certificate for
mutual TLS.

## 4. Watch the agent

Start your usual agent, for example Claude Code. Within seconds its actions
appear in **Timeline**, and the agent in **Agents**.

## 5. Verify the log

In **Verification**, click **Verify now**: every hash and every signature is
recomputed. Expected result: **Verified**.

Then check it without trusting the server: in **Export**, download the events
and the public keys, and run the open source verifier anywhere:

```bash
undenia-verify --keys keys.json undenia-export.jsonl
```

Expected result: `intact` (exit code 0). `incomplete` (1) means the last
events are not signed yet, or the sensor declared a gap; `tampered` (2) gives
the exact line where the log was altered.

## Next steps

- Add detection rules: clone [undenia/rules](https://github.com/undenia/rules)
  and set `[rules] dir` in the configuration.
- Set the retention (`[retention] days`, 30 by default) and schedule backups
  (`undenia-server backup`).
- Optionally anchor your checkpoints in Bitcoin with OpenTimestamps
  (`[anchoring] enabled = true`).

All settings are described in
[`community-server/config.example.toml`](https://github.com/undenia/undenia/blob/main/community-server/config.example.toml).
