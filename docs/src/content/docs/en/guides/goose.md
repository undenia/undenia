---
title: Goose
description: Record every model call and every MCP tool call of Goose by routing its provider and its extensions through undenia-gateway.
---

[Goose](https://github.com/aaif-goose/goose) sends its model calls to a provider and its tool calls to MCP extensions. Point both at [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway): each model call becomes an `llm.request` and an `llm.response` event, and each tool call an `mcp.call` and an `mcp.result` event, observed and signed by the gateway. Nothing is installed in Goose, and only hashes of prompts, answers, tool arguments and results are chained.

Tested with Goose 1.30.0 (lowest supported), 1.64.0 and the latest release every week. The [hooks plugin](#built-in-tools-hooks-plugin) for built-in tools needs Goose 1.34.0 or newer.

## Install

You need a running `undenia-gateway` with an OpenAI-compatible upstream named `openai`, and one token per Goose installation:

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml \
  --agent goose-alice-laptop --name "Goose (alice, laptop)" --ttl 86400
```

Give the token to Goose through its environment:

```bash
export UNDENIA_TOKEN=<gateway token>          # provider key and HTTP extensions
export UNDENIA_GATEWAY_TOKEN=$UNDENIA_TOKEN   # read by undenia-gateway mcp-stdio
```

Then run the setup script from [`integrations/goose`](https://github.com/undenia/undenia/tree/main/integrations/goose):

```bash
uv run setup_goose.py install --gateway http://127.0.0.1:8787 \
  --model gpt-4o-mini --http github --set-default --strict
uv run setup_goose.py check --gateway http://127.0.0.1:8787
```

`install` writes the `undenia` provider (`custom_providers/undenia.json`), wraps every stdio extension with `undenia-gateway mcp-stdio`, points the Streamable HTTP extensions named with `--http` at the gateway's `/mcp/<name>` proxy, makes `undenia` the default provider and turns off the extensions that run inside Goose. The previous `config.yaml` is kept, and `restore` puts it back. `check` exits with status 1 and lists what still bypasses the gateway.

## Configuration by hand

The provider, in `~/.config/goose/custom_providers/undenia.json`:

```json
{
  "name": "undenia",
  "engine": "openai",
  "display_name": "Undenia gateway",
  "api_key_env": "UNDENIA_TOKEN",
  "base_url": "http://127.0.0.1:8787/openai/v1/chat/completions",
  "models": [{ "name": "gpt-4o-mini", "context_limit": 128000 }],
  "supports_streaming": true,
  "requires_auth": true
}
```

Extensions, in `~/.config/goose/config.yaml`:

```yaml
GOOSE_PROVIDER: undenia
GOOSE_MODEL: gpt-4o-mini
extensions:
  filesystem:                      # local server, wrapped
    type: stdio
    name: filesystem
    description: Files of the project
    enabled: true
    cmd: undenia-gateway
    args: [mcp-stdio, --server, filesystem, --gateway, "http://127.0.0.1:8787",
           --, npx, -y, "@modelcontextprotocol/server-filesystem@2.4.3", /srv/project]
    env_keys: [UNDENIA_GATEWAY_TOKEN]
    timeout: 300
  github:                          # remote server, declared in the gateway's mcp.servers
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

Goose replaces `${UNDENIA_TOKEN}` from the environment or its secret store, so the token is never written in a file. Goose's built-in OpenAI provider also works: `GOOSE_PROVIDER=openai`, `OPENAI_HOST=http://127.0.0.1:8787`, `OPENAI_BASE_PATH=openai/v1/chat/completions`, `OPENAI_API_KEY=$UNDENIA_TOKEN`.

## The undenia-audited recipe

```bash
goose run --recipe recipes/undenia-audited.yaml \
  --params task="List the files of the project" --params workdir=/srv/project
```

The recipe selects the `undenia` provider and lists its extensions explicitly, so Goose loads nothing else.

## Built-in tools (hooks plugin)

The `developer` shell and file editor and the other `platform` extensions run inside Goose, so their calls never reach the gateway. To keep them on *and* in the evidence, install the [`undenia-goose-hooks`](https://github.com/undenia/undenia/tree/main/integrations/goose-hooks) plugin (Goose 1.34.0 or newer). Its `PostToolUse` / `PostToolUseFailure` hooks declare each call to the gateway as `mcp.call` + `mcp.result` with server `goose:local`, hashes only:

```bash
pipx install undenia-goose-hooks
undenia-goose-hooks install --endpoint https://gateway.example.com --agent-id goose-alice-laptop
undenia-goose-hooks check
uv run setup_goose.py check --gateway http://127.0.0.1:8787 --allow-hooks
```

`install` writes the plugin to `~/.agents/plugins/undenia/`, where Goose finds it on its next start. It reads the token from `UNDENIA_TOKEN` (or a `--token-file` with mode 600) and skips the extensions already routed through the gateway, so nothing is recorded twice. `--mode pre-and-post` also declares each call before the tool runs. `check --allow-hooks` accepts the in-process extensions once the plugin is there.

The hook never breaks Goose: it always exits with status 0, prints nothing, and gives up after `--timeout` seconds (2 by default). A lost event is logged without content and counted, and the count is sent with the next events. Goose 1.34 to 1.47 send no tool call id, and Goose before 1.64 does not pass the tool result to hooks: results are then declared with `result_missing: true`.

These events are **declared** by a process running as the Goose user, not observed by the gateway: whoever controls that account can remove the plugin or send false declarations. `--strict` (built-in tools off) remains the strongest setup.

## What is recorded

| Goose does | Event |
| --- | --- |
| a model call, streamed or not | `llm.request`, `llm.response` (`body_sha256`, `status`, tokens) |
| a model call rejected by the provider | `llm.response` with its HTTP status |
| an MCP tool call | `mcp.call`, `mcp.result` (`args_sha256`, `result_sha256`, `status`) |
| a tool call denied by the gateway policy | `mcp.call` (`policy: deny`), `mcp.result` (`blocked`) |
| a tool call that needs a human | `approval.requested`, `approval.decided` |
| a built-in tool call, with the hooks plugin | `mcp.call`, `mcp.result` (`server: goose:local`, declared) |

Each event is attributed to the agent of the gateway token.

## Trust model, in plain words

Goose reports nothing itself: the gateway sees the calls because they go through it, and signs what it saw. Someone who controls the Goose machine can stop using the gateway, but cannot make it sign a call that did not go through it. If the gateway is down, Goose's model calls and wrapped tool calls fail: nothing happens unrecorded.

## Prevent bypass

Extensions of type `builtin` or `platform` (the `developer` shell and editor, `extensionmanager`, `summon`...) run inside Goose, so the gateway cannot see their calls. `--strict` turns them off and `check` reports any that is on, unless the [hooks plugin](#built-in-tools-hooks-plugin) declares them and you pass `--allow-hooks`. Keep provider keys off the Goose machine and block direct egress to providers, as described in the gateway's [Prevent bypass](https://github.com/undenia/undenia/tree/main/gateway#prevent-bypass) section.

## Limits

- Built-in and platform extensions are not recorded by the gateway; the hooks plugin only declares them.
- Goose's own local logs keep prompts and answers in clear on the Goose machine.
- Goose can export OpenTelemetry traces, but they carry prompts in legacy fields even with content capture off, and Undenia's OpenTelemetry receiver is not available yet.
- The `undenia` provider file must exist on the machine: a recipe cannot set a provider URL.
