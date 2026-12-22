# Goose through undenia-gateway

[![Tested with Goose CLI 1.30.0 to latest](https://img.shields.io/badge/tested%20with%20Goose%20CLI-1.30.0%20to%20latest-informational)](https://docs.undenia.com/latest/en/reference/connectors/#goose) [![Weekly canary](https://github.com/undenia/undenia/actions/workflows/integrations-goose.yml/badge.svg?event=schedule)](https://github.com/undenia/undenia/actions/workflows/integrations-goose.yml?query=event%3Aschedule)

Record every model call and every MCP tool call of [Goose](https://github.com/aaif-goose/goose)
(the open source agent of the Agentic AI Foundation, formerly `block/goose`)
as signed Undenia evidence, without changing how your team uses Goose.

There is nothing to install in Goose. Goose already talks to OpenAI-compatible
providers and to MCP servers; this folder points both at
[`undenia-gateway`](../../gateway/README.md), which forwards each call and
records it, chained and signed with its own key:

```
goose ──(gateway token)──▶ undenia-gateway ──(provider key)──▶ model provider
  │                              ▲
  ├─ stdio extension ─▶ undenia-gateway mcp-stdio ─▶ local MCP server
  └─ Streamable HTTP extension ─▶ /mcp/<name> ─────▶ remote MCP server
```

| File | What it is |
| --- | --- |
| [`setup_goose.py`](setup_goose.py) | writes the provider, wraps the extensions, checks for bypasses |
| [`config/config.yaml`](config/config.yaml) | an example Goose `config.yaml`, as the script writes it |
| [`config/custom_providers/undenia.json`](config/custom_providers/undenia.json) | the `undenia` provider |
| [`recipes/undenia-audited.yaml`](recipes/undenia-audited.yaml) | a recipe that only loads audited extensions |
| [`e2e/run.py`](e2e/run.py) | the end-to-end check run in CI with the real Goose CLI |

Tested with Goose **1.30.0** (lowest supported), **1.64.0**, and the latest
release every week.

## Quick start

1. Run `undenia-gateway` with an OpenAI-compatible upstream named `openai`
   (see the [gateway quick start](../../gateway/README.md#quick-start)) and
   issue one token per Goose installation:

   ```sh
   undenia-gateway token --config /etc/undenia/gateway.yaml \
     --agent goose-alice-laptop --name "Goose (alice, laptop)" --ttl 86400
   ```

2. Give the token to Goose, in its environment (shell profile, or the
   environment of Goose Desktop):

   ```sh
   export UNDENIA_TOKEN=<gateway token>          # provider key and HTTP extensions
   export UNDENIA_GATEWAY_TOKEN=$UNDENIA_TOKEN   # read by undenia-gateway mcp-stdio
   ```

3. Route Goose through the gateway ([uv](https://docs.astral.sh/uv/) installs
   PyYAML for the script; `python3 setup_goose.py` works too where PyYAML is
   installed):

   ```sh
   uv run setup_goose.py install --gateway http://127.0.0.1:8787 \
     --model gpt-4o-mini --http github --set-default --strict
   uv run setup_goose.py check --gateway http://127.0.0.1:8787
   ```

   `install` writes `custom_providers/undenia.json`, wraps every stdio
   extension of `config.yaml` with `undenia-gateway mcp-stdio`, points the
   Streamable HTTP extensions named with `--http` at `/mcp/<name>` (declare
   them in the gateway's `mcp.servers`), makes `undenia` the default provider
   (`--set-default`) and turns off the extensions that run inside Goose
   (`--strict`). The previous `config.yaml` is kept as
   `config.yaml.undenia-backup`; `restore` puts it back. `check` exits with
   status 1 and lists what still bypasses the gateway. Use `--dry-run` to see
   the files without writing them, and `--config-dir` for another directory
   than Goose's own (`~/.config/goose`, or `$GOOSE_PATH_ROOT/config`).

4. Use Goose as usual: `goose session`, `goose run -t "..."`, or Goose Desktop.

## By hand

**Provider.** `~/.config/goose/custom_providers/undenia.json`
([example](config/custom_providers/undenia.json)): `engine: openai`,
`base_url` the gateway's chat completions URL
(`http://127.0.0.1:8787/openai/v1/chat/completions`), and
`api_key_env: UNDENIA_TOKEN`. Goose reads the key from that environment
variable or from its secret store (`goose configure`). Then select it with
`GOOSE_PROVIDER=undenia` and `GOOSE_MODEL=<model>`, in `config.yaml` or the
environment.

Without a custom provider, Goose's built-in OpenAI provider works too:

```sh
export GOOSE_PROVIDER=openai GOOSE_MODEL=gpt-4o-mini
export OPENAI_HOST=http://127.0.0.1:8787 OPENAI_BASE_PATH=openai/v1/chat/completions
export OPENAI_API_KEY=$UNDENIA_TOKEN
```

**stdio extension.** Put `undenia-gateway mcp-stdio` in front of the server
command, and let Goose pass the token:

```yaml
extensions:
  filesystem:
    type: stdio
    name: filesystem
    description: Files of the project
    enabled: true
    cmd: undenia-gateway
    args: [mcp-stdio, --server, filesystem, --gateway, "http://127.0.0.1:8787",
           --, npx, -y, "@modelcontextprotocol/server-filesystem@2.4.3", /srv/project]
    env_keys: [UNDENIA_GATEWAY_TOKEN]
    timeout: 300
```

**Streamable HTTP extension.** Declare the real server in the gateway
(`mcp.servers: [{name: github, url: https://..., bearer: {env: GITHUB_MCP_TOKEN}}]`)
and point Goose at the gateway. Goose replaces `${UNDENIA_TOKEN}` in headers
with the value of an `env_keys` entry:

```yaml
  github:
    type: streamable_http
    name: github
    description: GitHub
    enabled: true
    uri: http://127.0.0.1:8787/mcp/github
    headers:
      Authorization: Bearer ${UNDENIA_TOKEN}
    env_keys: [UNDENIA_TOKEN]
    timeout: 300
```

The credential of the remote server stays on the gateway: the agent never
holds it.

## The `undenia-audited` recipe

```sh
goose run --recipe recipes/undenia-audited.yaml \
  --params task="List the files of the project" \
  --params model=gpt-4o-mini --params workdir=/srv/project
```

The recipe selects the `undenia` provider and lists its extensions
explicitly, so Goose loads only those: here the filesystem MCP server, wrapped
by `mcp-stdio`. Add your own extensions in the same form. Parameters: `task`
(required), `model`, `gateway` (default `http://127.0.0.1:8787`), `workdir`.
It needs the `undenia` provider file (step 3, or by hand).

## What is recorded

Everything below is **observed** by the gateway and signed with its key; the
agent is the identity in the gateway token.

| Goose does | Undenia event | `data` (main fields) |
| --- | --- | --- |
| a model call (streamed or not) | `llm.request`, `llm.response` | `model`, `request_id`, `body_sha256`, `stream`, `status`, `outcome`, `tokens_in`, `tokens_out`, `latency_ms` |
| a rejected model call | `llm.response` | `status` (for example 400 or 429) |
| an MCP tool call | `mcp.call`, `mcp.result` | `server`, `tool`, `call_id`, `args_sha256`, `result_sha256`, `status`, `policy` |
| a tool call the policy denies | `mcp.call` (`policy: deny`), `mcp.result` (`status: blocked`) | the server never sees the call |
| a tool call that needs approval | `approval.requested`, `approval.decided` | see [MCP policy and approvals](../../gateway/README.md#mcp-policy-and-approvals) |

Only hashes of prompts, answers, tool arguments and results are chained
(`recording.store_bodies: false`, or bodies encrypted apart with secrets
redacted). The gateway token travels in an `Authorization` header and is never
recorded; the documented settings put no secret in a URL. The end-to-end check
asserts that no prompt, answer, tool argument, tool result, provider key,
upstream credential or token appears in the export, and that Goose writes the
token to no file.

## Trust model, in plain words

- Goose does not report anything: the gateway sees the calls because they go
  through it, and signs what it saw. Someone who controls the Goose machine
  can stop using the gateway, but cannot make the gateway sign a call that did
  not go through it.
- If the gateway is down, Goose's model calls and wrapped tool calls fail.
  This is deliberate: the gateway is the only way out, so nothing can happen
  unrecorded. The CI checks that Goose fails within seconds and that nothing
  reaches the provider.
- The result of a stdio tool call is reported by the `mcp-stdio` wrapper,
  which runs as the Goose user (see the gateway's
  [limits](../../gateway/README.md#limits-and-known-gaps)).

## Prevent bypass

- Extensions of type `builtin` or `platform` run **inside** Goose (the
  `developer` shell and editor, `extensionmanager`, `summon`...). Their tool
  calls never leave Goose, so the gateway cannot record them, and
  `extensionmanager` lets the model enable more extensions at run time.
  `--strict` writes them all as disabled; `check` reports any that is on,
  including those Goose enables by default when `config.yaml` does not
  mention them. The recipe avoids them by listing its extensions.
- Goose still offers `load_skill` (loads skill instructions from disk) in
  every mode; it has no effect outside Goose.
- Keep provider keys and remote MCP credentials off the Goose machine, and
  block direct egress to providers: see the gateway's
  [Prevent bypass](../../gateway/README.md#prevent-bypass) section.
- Run `setup_goose.py check` in your fleet tooling: it exits with status 1 as
  soon as a provider or an extension bypasses the gateway.

## Agent identity

One gateway token per Goose installation (user and machine), with an agent id
such as `goose-alice-laptop`. Tokens are short-lived (`--ttl`, capped by the
gateway's `auth.max_token_ttl_secs`): renew them with `undenia-gateway token`
from your provisioning tool and update `UNDENIA_TOKEN`.

## OpenTelemetry

Goose can export OpenTelemetry traces (`OTEL_EXPORTER_OTLP_ENDPOINT`), with
GenAI spans. Undenia's OTLP receiver is tracked in
[#51](https://github.com/undenia/undenia/issues/51); until it exists, the
gateway is the way to record Goose. Note that Goose's traces carry the user's
prompt and tool arguments in legacy fields even when
`OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT` is off: send them only to
a collector you trust.

## Limits

- Goose's own local logs (`~/.local/state/goose/logs`) keep the prompts and
  answers in clear on the Goose machine; they are outside Undenia.
- Built-in and platform extensions are not recorded (see above). Goose's
  [hooks](https://github.com/aaif-goose/goose/blob/main/documentation/docs/guides/context-engineering/hooks.md)
  (`PreToolUse`, `PostToolUse`) could declare them through the Undenia SDK; this
  is not part of this setup.
- Goose 1.20 to 1.29 route correctly but always offer a few in-process tools
  (`subagent`, `platform__manage_schedule`) that `--strict` cannot turn off.
- Recipes cannot set the provider's URL: the `undenia` provider file must
  exist on the machine.

## Development

```sh
uv sync
uv run pytest                     # setup script and export checks (coverage ≥ 90 %)
uvx ruff@0.17.6 check . && uv run mypy
cargo build -p undenia-gateway -p undenia-verify   # from the repository root
e2e/install_goose.sh locked /tmp/goose             # official release, checksum verified
uv run python e2e/run.py --bin-dir ../../target/debug --goose /tmp/goose/goose
```

`e2e/run.py` starts the gateway, a fake OpenAI provider that answers with tool
calls, a fake stdio MCP server and a fake Streamable HTTP MCP server, all on
loopback, then runs `goose run` headless: a session from `config.yaml`, the
recipe with the real filesystem MCP server (needs `npx`; `--skip-recipe` to
skip it), a rejected model call, Goose's built-in OpenAI provider set by
environment, and a gateway that is down. It exports the journal, verifies it
with `undenia-verify` and `undenia-verify-py`, and checks the `llm.*` and
`mcp.*` events. Design: [`design/0010-goose-connector.md`](../../design/0010-goose-connector.md).
