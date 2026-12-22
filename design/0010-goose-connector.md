# 0010 — Goose connector

- Status: Draft
- Authors: The Undenia Authors
- Discussion: user story #59 (connector shortlist: RFC #19)

## Summary

Goose (the open source agent of the Linux Foundation's Agentic AI Foundation; the repository moved from `block/goose` to `aaif-goose/goose`) sends all its model traffic to a provider and all its external tool calls to MCP extensions. The connector is therefore **configuration, not code inside Goose**: Goose's provider and its MCP extensions are pointed at `undenia-gateway`, which observes, chains and signs every model call and every tool call. `integrations/goose/` ships a setup script that writes that configuration, an example `config.yaml`, a custom provider file, a recipe `undenia-audited`, and an end-to-end check that runs the real Goose CLI headless in CI. The tools that run inside Goose (the `developer` shell and editor, other platform extensions) never cross the gateway: `integrations/goose-hooks/` (#115) is a Goose plugin whose tool hooks *declare* them, hashes only (see "Built-in tools through hooks").

## Motivation

Goose is one of the most used open source general and coding agents, with a Desktop app and a CLI, and is governed by an open foundation. Teams that use it want to prove what it did without changing their workflow. Because Goose has no telemetry of its own that Undenia could trust, and because everything it does with the outside world goes through a provider or an MCP extension, the strongest evidence comes from the gateway on that path, signed by construction.

## Design

### Investigation (phase 0)

Done against the Goose source (`aaif-goose/goose`, `main` of 18 December 2026, version 1.64.0) and the official release binaries 1.10.0, 1.20.0, 1.30.0, 1.40.0 and 1.64.0, all run headless with `goose run`.

| Question | Finding |
| --- | --- |
| Provider with a custom host | Two ways. Declarative **custom providers** (`<config>/custom_providers/<id>.json`, `engine: openai`, `base_url`, `api_key_env`, `models`) work on every tested version from 1.20. Goose's built-in OpenAI provider accepts `OPENAI_HOST` + `OPENAI_BASE_PATH` on every tested version, and `OPENAI_BASE_URL` on recent ones. |
| Where the key comes from | `api_key_env` / `OPENAI_API_KEY`: environment first, then Goose's secret store (keyring or `secrets.yaml`). Goose never reads provider keys from `config.yaml`. Sent as `Authorization: Bearer`, which the gateway accepts as the agent token. |
| Extensions | `stdio` (`cmd`, `args`, `envs`, `env_keys`) and `streamable_http` (`uri`, `headers`, `envs`, `env_keys`). SSE is no longer supported. `builtin` and `platform` extensions run inside the Goose process. |
| Settle: custom headers on HTTP extensions? | **Yes**: `headers`, with `$VAR` / `${VAR}` replaced from `envs` and `env_keys` (environment or secret store) when the extension starts. So `Authorization: Bearer ${UNDENIA_TOKEN}` works without writing the token in `config.yaml`. stdio extensions receive `env_keys` as environment variables, which is how `mcp-stdio` gets `UNDENIA_GATEWAY_TOKEN`. Before 1.30, `description` is a required field of HTTP extensions (the script adds it). |
| Recipes | YAML, rendered as a template (`{{ param }}`) before parsing, so parameters work in `settings` and in extension arguments. `settings.goose_provider` / `goose_model` select the provider; an explicit `extensions` list replaces the configured ones, platform extensions included. A recipe cannot set a provider URL. |
| Default extensions | Platform extensions not mentioned in `config.yaml` are enabled by their default (1.64: `analyze`, `apps`, `developer`, `extensionmanager`, `scheduler`, `summon`, `tom`; 1.40: also `todo`). Before 1.30, `subagent` and `platform__manage_schedule` are always offered. |
| Settle: Goose-side hook without the gateway? | **Yes**, for what the gateway cannot see. Goose implements the Open Plugins hooks (`<plugin>/hooks/hooks.json`, events `PreToolUse`, `PostToolUse`, `PostToolUseFailure`, `UserPromptSubmit`...; a command receives the event as JSON on stdin). Used by `integrations/goose-hooks` (#115) for built-in tools only: declared evidence from the host, weaker than the gateway's. See "Built-in tools through hooks". |
| OpenTelemetry | Goose exports OTLP traces, metrics and logs (`OTEL_EXPORTER_OTLP_ENDPOINT`, per-signal settings) with GenAI attributes. Message content capture is off by default (`OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT`), but Goose's docs state that legacy fields (`user_message`, `trace_input`, `trace_output`, tool `input`) still carry content. Undenia has no OTLP receiver yet (#51): the receiver path is documented as future work, with that warning. |
| Wire format | `POST /v1/chat/completions`, always `stream: true` with `stream_options.include_usage: true` (so the gateway gets token counts), tools named `<extension key>__<tool>`. Recorded in `tests/fixtures/requests-goose-1.64.0.json` (content replaced). A session also makes one tool-less call to name the session. |
| Failures | A provider error (400) is retried by Goose, then reported; Goose 1.64 exits non-zero, Goose 1.40 and older exit 0 after printing the error. A gateway that is down makes the call fail within seconds. |

Versions: lowest supported **1.30.0** (the oldest release where the whole end-to-end check passes, strict profile included; 1.20 routes correctly but always offers two in-process tools; 1.10 cannot use the HTTP extension shape), pinned **1.64.0**, and the latest release weekly. Each is installed from the official release archive, checked against a SHA-256 pinned in `e2e/goose-versions.txt` (latest: against the digest GitHub records for the asset).

### What is delivered

- `setup_goose.py` (one file, Python ≥ 3.10, PyYAML through PEP 723 metadata so `uv run setup_goose.py` works anywhere):
  - `install`: writes `custom_providers/undenia.json`; wraps every stdio extension (enabled or not, so that enabling one later does not open a bypass) as `undenia-gateway mcp-stdio --server <key> --gateway <url> -- <cmd> <args>`, adding `UNDENIA_GATEWAY_TOKEN` to `env_keys`; rewrites the Streamable HTTP extensions named with `--http` to `<gateway>/mcp/<server>` with `Authorization: Bearer ${UNDENIA_TOKEN}`, removing any upstream credential header (the credential belongs in the gateway's `mcp.servers[].bearer`); `--set-default` writes both the flat (`GOOSE_PROVIDER`/`GOOSE_MODEL`) and the newer (`active_provider`/`providers`) layouts; `--strict` writes every known platform extension as disabled. The previous file is kept as `config.yaml.undenia-backup`; files are written atomically with mode 0600; `--dry-run` writes nothing. Idempotent.
  - `check`: exits 1 and lists every bypass: another default provider (environment included), a missing provider file, an unwrapped stdio extension, an HTTP extension not at the gateway, an enabled or default-on in-process extension, an unknown extension type.
  - `restore`.
- `config/config.yaml` and `config/custom_providers/undenia.json`: the result of `install --strict` on a typical setup (tested by `check`).
- `recipes/undenia-audited.yaml`: `goose_provider: undenia`, the filesystem MCP server (pinned version) wrapped by `mcp-stdio`, parameters `task`, `model`, `gateway`, `workdir`. Its explicit extension list keeps built-in extensions out.
- Documentation: `integrations/goose/README.md`, `docs/.../guides/goose.md` in English, French and Spanish.

### Built-in tools through hooks (#115)

#### Spike: Goose's hook mechanism

Read in the Goose source (`aaif-goose/goose`, formerly `block/goose`: `crates/goose/src/hooks/mod.rs`, `crates/goose/src/plugins/discovery.rs`, `crates/goose/src/agents/state_machine/tool_hooks.rs`, `documentation/docs/guides/context-engineering/hooks.md`) at the release tags from 1.30.0 to 1.64.0 (the latest release), and checked by running the official binaries 1.34.0, 1.48.0 and 1.64.0 headless with a capturing plugin.

| Question | Finding |
| --- | --- |
| Do hooks exist, since when? | Yes, from **1.34.0** (none in 1.30 to 1.33). Goose follows the Open Plugins hooks specification. |
| Where | Any directory under `~/.agents/plugins/` (`$GOOSE_PATH_ROOT/.agents/plugins/` when set, recent versions) or `<project>/.agents/plugins/` (project = Goose's working directory), or installed with `goose plugins install`. `plugin.json` is optional for placed plugins. New plugins are enabled automatically (recent versions record them in `config.yaml` under `plugins:`); `settings.json` `disabledPlugins` or `plugins.<path>.enabled: false` turn one off. |
| Format | `hooks/hooks.json`: `{"hooks": {"<Event>": [{"matcher": "<regex on the tool name>", "hooks": [{"type": "command", "command": "...", "timeout": <s>, "on_failure": "allow" or "block"}]}]}}`. Run with `sh -c`, `${PLUGIN_ROOT}` expanded and set in the environment; Goose's environment is inherited. Default timeout 30 s. |
| Events for tools | `PreToolUse` (blocking: exit 2 or `{"decision":"block"}` on stdout denies the call; `on_failure: block` denies on hook failure, default `allow`), `PreToolUseResult` (1.6x), `PostToolUse` (result without `isError`), `PostToolUseFailure` (tool `isError`, transport error, or call denied by the approval policy), plus `BeforeShellExecution`, `AfterShellExecution`, `BeforeReadFile`, `AfterFileEdit`. Every tool goes through them: built-in, platform and MCP extension tools alike. |
| Payload (stdin JSON) | 1.34: `event`, `session_id`, `matcher_context`, `tool_name`, `tool_input`, `working_dir`. 1.48: + `tool_call_id` (the model's call id). 1.64: + `tool_output` (the MCP `CallToolResult`) and `error` (failure text) on post events. Recorded in `integrations/goose-hooks/tests/fixtures/goose-{1.34.0,1.48.0,1.64.0}.json` (content replaced). |
| Tool names | Developer tools are unprefixed (`shell`, `write`, `edit`, `tree`, `analyze`, `load`...); other extensions are `<extension>__<tool>` (`todo__todo_write`, `records__lookup`). |
| Failure isolation in Goose | Post hooks are awaited (in parallel for parallel tool calls); errors and timeouts are logged and ignored. A hook cannot fail a tool call, but it delays the turn by its run time. |

Goose therefore has a usable mechanism, and the story's approach holds.

#### Design

- A Python package, `undenia-goose-hooks` (PyPI), with a CLI that writes the plugin (`install`, `check`, `uninstall`) and the hook itself (`python -I -m undenia_goose_hooks hook` with the absolute interpreter path: no `PATH` dependency, no import from the project directory). Python and the SDK rather than a binary: the SDK already does sanitizing, the envelope and both transports (sensor socket, gateway HTTPS); a start-up of about 0.15 s per tool call is acceptable next to a model turn.
- Mapping (pure, `_mapping.py`): `mcp.call` + `mcp.result` with `server: goose:local` (SPEC §6 has no `tool.*` kind; same convention as Hermes' `hermes:local`), `tool` = Goose's tool name, `extension` = its prefix, `call_id` = `tool_call_id` or, before 1.48, derived from session, tool and arguments hash (plus a per-run id in `post` mode, so repeated identical calls stay distinct; `call_id_derived: true`), `args_sha256` / `result_sha256` / `error_sha256` (RFC 8785 JSON, UTF-8 for strings; a value nested deeper than the SDK accepts is hashed as sorted compact JSON and flagged `args_hash` / `result_hash: json-sorted`), `exit_code` from the shell's structured result, `working_dir_sha256` (the path is not copied), `session_id`, `goose_event`, `via: {name: goose, version}` (version detected at install). Before 1.64 there is no result: `result_missing: true` and the hash of empty content. Error codes: `tool_error` (result with `isError`), `call_failed` (no result, Goose gave an error text: transport error or denial), `failed` (before 1.64, nothing more is known). Error texts are never copied: they quote commands and outputs.
- Modes: `post` (default; one process per call; call and result declared together) and `pre-and-post` (`PreToolUse` declares the call first with `declared_before_call: true`, so a hanging or crashing tool still leaves a trace; two processes per call). The hook prints nothing and exits 0, and `on_failure: allow` is explicit, so it can never deny a call.
- No double recording: extensions routed through the gateway by `setup_goose.py` (stdio wrapped by `mcp-stdio`, Streamable HTTP at `/mcp/<server>`) are found in `config.yaml` at install time and skipped (`--record-routed` keeps them). The matcher is left empty and the filter done in the hook, because Goose's regex engine has no negative look-ahead.
- Identity: declared agent `goose` (or `--agent-id`); token from `UNDENIA_TOKEN` in Goose's environment or a `--token-file` readable by its owner only (Goose Desktop). Never written in the plugin (tested end to end).
- Failure behaviour: the hook always exits 0, never writes to stdout, and sends with one retry within `--timeout` (2 s by default; `hooks.json` gives Goose `2 × timeout + 3` s). A lost event is logged without content (`$XDG_STATE_HOME/undenia/goose-hooks.log`, rotated at 1 MiB) and counted in a state file; the count is declared as `connector_dropped` with the next events that are accepted.
- `setup_goose.py check --allow-hooks` accepts in-process extensions when the plugin is installed (plain `check` is unchanged and still reports them).
- Versions: lowest **1.34.0** (first with hooks), locked 1.64.0, latest weekly; installed like the setup's, with `hooks-lowest` added to `integrations/goose/e2e/goose-versions.txt`.
- Tests: mapping on the captured payloads of the three generations; configuration; installer and CLI; hook process (exit code 0 and empty stdout in a subprocess, bad payloads, transport down, slow transport bounded, unwritable state); property test that no argument, result, error text or path leaks. End to end (`integrations/goose-hooks/e2e/run.py`, in CI on 1.34.0, 1.64.0 and the latest release): real Goose with its provider and a stdio extension through the gateway, built-in `shell` (success and failure) and `write`, a second capturing plugin to compare the declared hashes with the payloads Goose really passed, `pre-and-post` mode, declared endpoint down (Goose unaffected, loss logged and counted), broken plugin configuration (Goose unaffected); export verified by `undenia-verify` and `undenia-verify-py`; no content leaked.

### Mapping (SPEC §6)

All events are **observed** and signed by the gateway (`data.source` is not set; nothing is declared, so `via` does not apply):

| Goose | Undenia | Notes |
| --- | --- | --- |
| model call | `llm.request` + `llm.response` | `body_sha256`, `stream`, `status`, `outcome`, tokens from `include_usage` |
| rejected model call | `llm.response` with the provider's `status` | each Goose retry is a pair |
| stdio extension call | `mcp.call` + `mcp.result` | `server` = extension key; result reported by the wrapper |
| Streamable HTTP extension call | `mcp.call` + `mcp.result` | through `/mcp/<name>` |
| call denied by policy | `mcp.call` (`policy: deny`) + `mcp.result` (`blocked`) | never reaches the server |
| call needing approval | `approval.requested` / `approval.decided` | gateway approvals API |
| built-in / platform extension call | not recorded by the gateway | disabled by `--strict`, reported by `check`; or **declared** by the hooks plugin (`mcp.call` / `mcp.result`, server `goose:local`, below) and accepted by `check --allow-hooks` |

### Identity

One gateway token per Goose installation (user and machine), agent id such as `goose-<user>-<host>`. The gateway attributes every event to it. Goose holds only this short-lived token, never a provider key or a remote MCP credential. The token is passed through the environment (`UNDENIA_TOKEN`, `UNDENIA_GATEWAY_TOKEN`) or Goose's secret store; it is never written in `config.yaml`, the provider file or a URL (tested, including a property test over arbitrary configurations, and the end-to-end check scans every file Goose wrote).

### Failure behaviour

The gateway is on the path, so Undenia is fail-closed for Goose by design: if the gateway is down, model calls and wrapped tool calls fail and Goose reports an error within seconds (tested: about 8 s with Goose's retries, nothing reaches the provider). There is no fail-open mode: an open path would be a bypass. The connector's own code is the setup script, which never leaves a half-written configuration (atomic writes, backup, refusal without change on invalid input; tested). It does not run while Goose runs, so it cannot slow it.

### Packaging

The setup has no package and no release workflow: the deliverable is documentation, example files and a script in the repository. The hooks plugin is the PyPI package `undenia-goose-hooks` (`integrations/goose-hooks`), released by `.github/workflows/release-integration-goose-hooks.yml` (tag `integration-goose-hooks-v*`, trusted publishing). CI: `.github/workflows/integrations-goose.yml` (lint, type check and tests of the script and of the hooks package on Python 3.11 and 3.13; end-to-end of the setup on Goose lowest/locked/latest and of the hooks plugin on 1.34.0/locked/latest; weekly run that opens an issue labelled `connector: goose` on failure).

## Security considerations

- Evidence is the gateway's, signed with its key: Goose cannot alter it. A Goose user can stop using the gateway; `check`, egress rules (gateway README, "Prevent bypass") and the absence of provider keys on the machine address that. The documentation says what is not covered: in-process extensions (unless the hooks plugin declares them), Goose's own local logs (prompts in clear on the Goose machine), and the stdio result reported by a wrapper running as the Goose user.
- Only hashes reach the chain (`store_bodies: false`, or encrypted bodies with secrets redacted). The end-to-end check asserts that prompts, answers, tool arguments and results, the provider key, the upstream MCP credential and the gateway token are absent from the export.
- `--strict` also disables `extensionmanager`, which would otherwise let the model enable unwrapped extensions at run time.
- The recipe pins the filesystem MCP server version that `npx` downloads.
- Goose's OTLP export can carry content even with capture off; the documentation warns against sending it to an untrusted collector.
- Hooks plugin: its events are declared by a process running as the Goose user, so whoever controls that account can suppress them (plugin removed or disabled, hook killed) or forge them; the gateway chains, signs and attributes them to the token and marks them declared. Like any hook it runs commands with Goose's privileges: install it only from this package. The plugin directory holds no secret; a token file must be mode 600 (checked). Only hashes leave the process (property test and end-to-end leak check).

## Alternatives

- **A Goose plugin with hooks declaring events** (SDK) as the main connector: covers built-in tools, but the evidence would be declared by the host and model calls are not hooked. Delivered as a complement for built-in tools only (#115).
- For built-in tools: **OpenTelemetry spans** (spans are declared by Goose itself and carry content in legacy fields), **wrapping the developer tools in an MCP server behind `mcp-stdio`** (observed by the gateway, but replaces Goose's own tools and their UI; possible later), **a small native binary instead of Python** for the hook (faster start-up, but duplicates the SDK's sanitizing and transports).
- **OpenTelemetry only**: depends on #51; spans are produced by Goose itself (declared), and their legacy fields carry content.
- **Patching Goose's built-in OpenAI provider config only (no custom provider)**: works by environment and is documented, but replaces the user's real OpenAI settings; the custom provider coexists with them and can be selected by a recipe.
- **A Docker Compose example**: the end-to-end script already runs the whole chain on loopback in CI; Goose is a desktop/CLI tool, so a container example would not show how teams use it.

## Open questions

- Hooks plugin (#115): move to `tool.call` / `tool.result` once SPEC §6 has them; record `PreToolUseResult` denials (Goose 1.6x) as `approval.*`; offer a matcher to declare only some tools if the per-call start-up cost matters in heavy sessions.
- Phase 4 (community): propose a guide page through Goose's contributing process and one discussion; to be done by a maintainer, with an account, through the project's channels.
- The MCP client setups of #52 (`undenia-gateway mcp-config`) could later generate the Goose extension entries; this setup does not depend on it.
