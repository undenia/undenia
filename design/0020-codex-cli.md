# 0020 — Codex CLI setup

- Status: Draft
- Authors: The Undenia Authors
- Discussion: user story #69 (connector shortlist: RFC #19)

## Summary

Codex CLI (`openai/codex`) sends its model calls to a configurable model provider and its MCP tool calls to the servers listed in `config.toml`. The connector is therefore **configuration, not code inside Codex**: the provider and the MCP servers are pointed at `undenia-gateway`, which observes, chains and signs every model call and every MCP call. `integrations/codex/` ships a setup script (`setup_codex.py`) that edits `~/.codex/config.toml` and takes the MCP entries from `undenia-gateway mcp-config --client codex`, an example `config.toml`, an administrator `requirements.toml` that makes the routing mandatory, and an end-to-end check that runs the real Codex CLI headless (`codex exec`) in CI. Codex's own OpenTelemetry trace export can be sent to the gateway's receiver (`/v1/otlp/traces`); this was tested, and the receiver accepts the traces but maps none of them today, because Codex's spans follow no convention the receiver knows (see "OpenTelemetry"). Built-in tools (shell commands, file edits) are therefore not recorded as individual events yet: their arguments and outputs reach the chain only inside the hash of the next model request.

## Motivation

Codex CLI is open source and widely used, and it is a product rather than a community project: the value is a reliable, documented setup that a team can roll out and enforce, with evidence signed by a component the agent does not control.

## Design

### Investigation (phase 0)

Done against the Codex source (`openai/codex`, tag `rust-v0.179.0`: `codex-rs/otel`, `codex-rs/config`, `codex-rs/core`) and the npm releases 0.140.0, 0.160.0, 0.170.0 and 0.179.0, all run headless with `codex exec` against a scripted local provider through the real gateway.

| Question | Finding |
| --- | --- |
| Model provider | `[model_providers.<id>]` with `base_url`, `env_key` (the variable holding the key, sent as `Authorization: Bearer`, which the gateway accepts as the agent token) and `wire_api = "responses"`; `model_provider = "<id>"` selects it. Codex calls `POST <base_url>/responses`, always streamed (SSE), `store: false`, full history in each request. Documented in `gateway/README.md` already. |
| MCP servers | `[mcp_servers.<name>]`: stdio (`command`, `args`, `env`, `env_vars`: Codex passes only a few variables to stdio servers) or Streamable HTTP (`url`, `bearer_token_env_var`, `http_headers`, `env_http_headers`, `http_headers_helper`). `undenia-gateway mcp-config --client codex` already prints both shapes (#52); the setup reuses it rather than duplicating the format. Tools are offered to the model as namespaces `mcp__<server>`. `http_headers_helper` exists in 0.160 but not in 0.140. |
| Built-in tools | `exec_command` and `write_stdin` (shell, which also makes file edits), `view_image`, `list_mcp_resources`..., sub-agent and goal tools, and the provider-side `web_search`. They run inside Codex: the gateway sees them only as the `function_call` and `function_call_output` items of the next model request, hashed in `body_sha256`. |
| Settle: OTel content? | Two signals. **Log events** (`[otel] exporter`) carry content: `codex.tool_result` has `arguments` and `output` (a preview cut at `otel.tool_result.max_bytes`, 2 KiB by default) in clear, plus `tool_name`, `call_id`, `mcp_server`, `success`, `duration_ms`; `codex.user_prompt` has `prompt` (`[REDACTED]` unless `log_user_prompt = true`); `codex.tool_decision`, `codex.api_request`, `codex.sse_event` (token counts). **Traces** (`trace_exporter`) carry names, ids, durations and sizes only: tool spans named after the tool (`exec_command`, `mcp__records` + tool) with `tool_name`, `call_id`, `turn.id`; span events `codex.tool_result` with `arguments_length`, `output_length`, `success`, `duration_ms`, `tool_origin`; `handle_responses` with `gen_ai.usage.*` token counts. No prompt, command, argument or result (tested end to end on the exported bytes). Fixture: `tests/fixtures/otel-codex-0.179.0.json` (attribute keys only). |
| OTel authentication | Static `headers` (no variable expansion: a token would have to be written in `config.toml`), or `headers_helper`, a command run from `CODEX_HOME` every 29 minutes by default that prints a JSON object of headers. `undenia-gateway mcp-headers --token-file <file>` prints exactly that. The OTel `headers_helper` is not in 0.160 (the export goes out unauthenticated and the receiver answers 401); it is in 0.170. |
| Does the receiver map Codex spans? | **No.** Codex's spans carry none of the marker attributes of the receiver's tables (`gen_ai.operation.name`, `gen_ai.system`, `gen_ai.tool.name`, `openinference.span.kind`, `ai.operationId`...). The receiver answers 200 and records nothing (end-to-end check: 0 declared events). OTLP logs are not received on `main`; PR #133 adds `/v1/otlp/logs`, but it only folds GenAI log records into spans that are already mapped, so it does not change this. |
| Settle: prevent bypass | Codex reads an administrator file, `/etc/codex/requirements.toml` (or the platform's managed configuration), that users cannot override: `model_provider`, `allowed_model_providers` and complete `model_providers` definitions pin the gateway; `mcp_servers.<name>.identity` (`command` or `url`) is an allow list (a server not listed, or with another command or URL, is refused: tested); `otel` can be managed too. Plus the gateway's [Prevent bypass](../gateway/README.md#prevent-bypass) section (egress rules, no provider key on the machine, sensor). |
| Secrets in the environment | By default Codex passes its whole environment to the commands it runs (`shell_environment_policy.ignore_default_excludes` defaults to `true`), so a command could read `UNDENIA_TOKEN`. `[shell_environment_policy] exclude = ["UNDENIA_*"]` removes it (tested: the command sees neither variable). |
| Analytics | With the built-in default, `metrics_exporter` is `statsig` and sends metrics to an OpenAI endpoint directly; the setup sets it to `none`. When an OTLP *log* exporter is configured, Codex also asks the provider for turn costs at `<base_url>/analytics/codex/turn-costs`, through the gateway (recorded as an `llm.*` exchange on that endpoint; the checks tell them apart by `endpoint`). |
| Failures | A provider error (400) ends `codex exec` with a non-zero status. With the gateway down, Codex retries the connection forever ("Reconnecting... waiting for network", feature `unbounded_connection_retries`, on by default) and nothing reaches the provider; with that feature off it fails within a second. An unreachable OTLP endpoint or a failing headers helper only prints a warning: the session is unaffected (tested). |
| Wire format | Recorded in `tests/fixtures/requests-codex-0.179.0.json` (content replaced): a model call, streamed model calls with tool calls (shell success and failure, stdio and HTTP MCP, a denied tool), a failed model call, the analytics call. |

Versions: lowest supported **0.170.0** (the oldest release where the whole end-to-end check passes; 0.160.0 routes model and MCP calls correctly, without the OTel headers helper; 0.140.0 has no MCP `http_headers_helper`), locked **0.179.0** (`e2e/codex/package-lock.json`, integrity pinned by npm), and the latest release weekly.

### What is delivered

- `setup_codex.py` (one file, Python ≥ 3.11, tomlkit through PEP 723 metadata so `uv run setup_codex.py` works anywhere; comments and layout of `config.toml` are kept):
  - `install`: declares `[model_providers.undenia]` (gateway URL + `/<upstream>/v1`, `env_key = "UNDENIA_TOKEN"`, `wire_api = "responses"`) and sets `model_provider`; wraps every stdio MCP server and points the HTTP servers named with `--http` at `/mcp/<server>`, with the entries printed by `undenia-gateway mcp-config --client codex` (other keys of the entry, such as `env`, `cwd`, timeouts and tool approvals, are kept), removing the upstream credential of an HTTP server (`bearer_token_env_var`, credential headers: the credential belongs in the gateway's `mcp.servers[].bearer`); adds `UNDENIA_*` to `shell_environment_policy.exclude`; sets `otel.metrics_exporter = "none"` and turns `log_user_prompt` off; with `--token-file`, the wrapper reads the token file before each call and HTTP servers use the `mcp-headers` helper (rotation without restart); with `--otel` (needs `--token-file`), `trace_exporter` goes to `/v1/otlp/traces` with `headers_helper = "undenia-gateway mcp-headers --token-file <file>"`. Profiles that select another provider are reported. The previous file is kept as `config.toml.undenia-backup`; writes are atomic, mode 0600 for a new file; `--dry-run` writes nothing. Idempotent.
  - `check`: exits 1 and lists every bypass (another provider, a provider entry not at the gateway or holding a credential, a profile with another provider, an unwrapped stdio server, an HTTP server not at the gateway, prompts exported in clear, and with `--otel` a trace export not at the receiver); warns about a provider key in the environment, the token visible to commands, and metrics sent to OpenAI.
  - `restore`.
- `config/config.toml` (what `install --http github --token-file ... --otel` writes; tested by `check`) and `config/requirements.toml` (administrator file; tested end to end).
- Documentation: `integrations/codex/README.md`, `docs/.../guides/codex.md` in English, French and Spanish.

### Mapping (SPEC §6)

| Codex | Undenia | Notes |
| --- | --- | --- |
| model call (Responses API, streamed) | `llm.request` + `llm.response` (observed) | `body_sha256`, `stream: true`, `status`, `outcome`, `tokens_in` / `tokens_out` from the stream |
| rejected model call | `llm.response` with the provider's `status` | |
| stdio MCP call | `mcp.call` + `mcp.result` (observed) | `server` = the server name; result reported by the `mcp-stdio` wrapper |
| Streamable HTTP MCP call | `mcp.call` + `mcp.result` (observed) | through `/mcp/<server>` |
| MCP call denied by policy | `mcp.call` (`policy: deny`) + `mcp.result` (`blocked`) | never reaches the server |
| MCP call needing approval | `approval.requested` / `approval.decided` | gateway approvals API |
| built-in tool (`exec_command`, file edits, `view_image`...) | not recorded as its own event | its arguments and output are part of the next `llm.request` body (hashed); the story's "declared via OTel" row needs a receiver table (follow-up below) |
| provider-side `web_search` | inside the model call | |
| OTel traces | accepted by the receiver, nothing recorded | follow-up below |

### Identity

One gateway token per Codex installation (user and machine), agent id such as `codex-alice-laptop`; the gateway attributes every event to it. Codex holds only this token, never a provider key or a remote MCP credential. The token reaches Codex through its environment (`UNDENIA_TOKEN` for model calls, `UNDENIA_GATEWAY_TOKEN` for the MCP wrapper and HTTP servers) or a token file kept fresh by a rotation job (`undenia-gateway token --out`); it is never written in `config.toml` (tested, including a property test over arbitrary configurations; the end-to-end check scans every file Codex wrote) and is hidden from the commands Codex runs. With the OTel export, the receiver authenticates traces with the same token (through the headers helper); once it maps them, `service.name` (`codex_exec` for `codex exec`) and `service.version` become `via`.

### Failure behaviour

The gateway is on the path, so Undenia is fail-closed for Codex by design: with the gateway down, model calls and wrapped MCP calls fail and nothing reaches the provider (tested). Codex retries a lost connection without limit by default; `features.unbounded_connection_retries = false` makes it stop at once (documented). There is no fail-open mode for model and MCP calls: an open path would be a bypass. Telemetry is fail-open: an unreachable receiver or a failing headers helper never affects the session (tested). The setup script never leaves a half-written configuration (atomic writes, backup, refusal without change on invalid input; tested) and does not run while Codex runs.

### Packaging

No package and no release workflow: the deliverable is documentation, example files and a script in the repository. CI: `.github/workflows/integrations-codex.yml` (lint, type check and tests of the script on Python 3.11 and 3.13; end to end on Codex lowest, locked and latest; weekly run that opens an issue labelled `connector: codex` on failure).

## Security considerations

- Evidence of model and MCP calls is the gateway's, signed with its key: Codex cannot alter it. A Codex user can stop using the gateway; `requirements.toml`, `check`, egress rules (gateway README, "Prevent bypass") and the absence of provider keys on the machine address that.
- Only hashes reach the chain (`store_bodies: false`, or encrypted bodies with secrets redacted). The end-to-end check asserts that prompts, answers, shell commands and their output, file names, MCP arguments and results, the provider key, the upstream MCP credential and the gateway token are absent from the export, and that Codex's trace export holds no prompt, command, argument or result.
- Codex's OTLP **log** export holds tool arguments and outputs in clear: it must not go to the chain nor to an untrusted collector. The setup never configures it and `check` does not require it; it warns when one is set.
- Codex writes its own local state (`~/.codex/sessions`, logs, SQLite) with prompts in clear on the Codex machine: out of scope, documented.
- The result of a stdio tool call is reported by the `mcp-stdio` wrapper, which runs as the Codex user (gateway limits).
- The default `shell_environment_policy` would let a command, or a prompt injection, read the gateway token and use it outside Codex. The setup excludes `UNDENIA_*`; the token is short-lived in any case.
- The OTel headers helper is a command Codex runs as the user; the setup writes only `undenia-gateway mcp-headers --token-file <file>`.

## Alternatives

- **A bridge from Codex's OTLP logs to `/v1/declared`** (a local process receiving `codex.tool_result`, hashing `arguments` and `output`, declaring `mcp.call` / `mcp.result` with `server: codex:local`): works today, but duplicates the receiver (decoding, hashing at reception, rate limits) in a long-running side process that holds content in clear; and the output it would hash is Codex's 2 KiB preview, not the real result. Rejected in favour of a receiver table (follow-up).
- **Codex hooks** (`[hooks]`, `PreToolUse` / `PostToolUse`) with an SDK hook, as `integrations/goose-hooks` does for Goose: declared evidence of built-in tools with full arguments and results. A separate story if wanted.
- **Wrapping the shell in an MCP server behind `mcp-stdio`** and disabling Codex's own shell: observed evidence, but replaces Codex's sandboxed shell and its UI.
- **Sending the trace export by default**: it costs a few hundred spans per session for no event until the receiver maps them; it is an opt-in (`--otel`) instead, tested end to end so that it is ready.
- **A Docker Compose example**: the end-to-end script already runs the whole chain on loopback in CI; Codex is a developer CLI, so a container would not show how teams use it.

## Open questions

- **Receiver table for Codex (coordinator follow-up, `gateway/src/otlp`)**: classify Codex tool spans (attributes `tool_name` + `call_id` + `codex.tool.phase = "dispatch"`, span event `codex.tool_result`) as tool calls → `mcp.call` + `mcp.result` with `server` = `mcp_server` or `codex:local`, `tool` = `tool_name`, `status` from `success`, `duration_ms`, sizes from `arguments_length` / `output_length`; and, once `/v1/otlp/logs` (#133) is merged, fold the `codex.tool_result` **log** record of the same `call_id` into `args_sha256` / `result_sha256` (hash of the preview, flagged `output_truncated`). `handle_responses` could give token counts, but model calls are already observed by the gateway. When it lands, the end-to-end check's "declared events from Codex's traces" count becomes an assertion and the documentation's built-in tools row changes.
- Should `setup_codex.py` set `features.unbounded_connection_retries = false` so that Codex fails fast when the gateway is down? Left to the user (documented): it also stops Codex from waiting out a short network outage.
- Phase 4 (community): a discussion with the Codex maintainers through their channels, by a maintainer with an account.
