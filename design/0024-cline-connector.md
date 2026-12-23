# 0024 — Cline connector

- Status: Draft
- Authors: The Undenia Authors
- Discussion: user story #71 (connector shortlist: RFC #19)

## Summary

Cline (`cline/cline`) is a coding agent used in VS Code and, since its 3.x CLI, headless in terminals and CI. Its model calls go to a provider and its MCP calls to MCP servers: both are pointed at `undenia-gateway`, which observes, chains and signs them (an OpenAI-compatible provider whose base URL is the gateway, and MCP servers written by `undenia-gateway mcp-config --client cline`). Its built-in tools (commands, file reads and edits) run inside Cline and never cross the gateway: `@undenia/cline-hooks` installs Cline `PreToolUse` / `PostToolUse` hook files that **declare** them as `mcp.call` / `mcp.result` with `server: cline:local`, hashes only. The same hook files work in Cline for VS Code and in Cline CLI 2.x and 3.x, whose payloads differ; an end-to-end check runs the real Cline CLI headless through the gateway in CI, on both payload shapes.

## Motivation

Cline is one of the most used open source coding agents in companies. Teams want to prove what it did (which commands, which edits, which model calls, which MCP calls, on whose behalf) without changing how they work. The gateway already gives signed evidence for what crosses it; what Cline does inside its own process needs a hook, and the hook must never break or slow Cline.

## Design

### Investigation (phase 0)

Read in the Cline source (`cline/cline`, `main` of 16 December 2026: `sdk/packages/core/src/hooks/{hook-file-hooks,hook-file-config,subprocess,subprocess-runner}.ts`, `sdk/packages/shared/src/hooks/events.ts`, `sdk/packages/shared/src/storage/paths.ts`, `apps/vscode/src/sdk/hooks-adapter.ts`, `apps/vscode/src/core/hooks/{hook-factory,HookProcess}.ts`, `apps/vscode/proto/cline/hooks.proto`, `apps/vscode/src/core/storage/disk.ts`, `apps/cli/src/commands/program.ts`, `docs/getting-started/config.mdx`, `docs/cli/cli-reference.mdx`) and checked by running the npm package `cline` headless with a fake provider and a capturing hook: 2.0.0, 2.18.0, 3.0.0, 3.0.2, 3.0.3, 3.0.4, 3.0.10, 3.0.20, 3.0.40 and 3.0.77 (the latest release).

| Question | Finding |
| --- | --- |
| Is there a hook mechanism? | Yes, **hook files**: an executable per hook name in a hooks directory, run with the payload as JSON on stdin; a JSON control object is read back on stdout. Hook names: `TaskStart`, `TaskResume`, `TaskCancel`, `TaskComplete`, `TaskError`, `PreToolUse`, `PostToolUse`, `UserPromptSubmit`, `PreCompact`, `SessionShutdown` (CLI 3.x), plus `Notification` (VS Code). Cline 3.x also has in-process JavaScript **plugins** with `beforeTool` / `afterTool` (not used: see Alternatives). |
| Where | Cline for VS Code: `<Documents>/Cline/Hooks/` and `<workspace>/.clinerules/hooks/` (trusted workspaces only); setting `hooksEnabled` (default on). `<Documents>` is found with `xdg-user-dir DOCUMENTS` on Linux (the home directory itself on a machine without XDG user directories, such as a CI runner), the shell's "My Documents" on Windows (possibly in OneDrive), `~/Documents` on macOS. Cline CLI 3.x: always `~/Documents/Cline/Hooks/`, `~/.cline/hooks/` (`$CLINE_DIR/hooks`), `<workspace>/.clinerules/hooks/`, `<workspace>/.cline/hooks/`, and `--hooks-dir`. Cline CLI 2.x: `--hooks-dir` and `.clinerules/hooks/` (2.0.0 has no `--hooks-dir`). |
| File names | VS Code on Linux and macOS: an executable file named exactly `PreToolUse` (run directly: shebang); on Windows `PreToolUse.ps1` (PowerShell). CLI 3.x: the name with any of `""`, `.sh`, `.js`, `.ts`, `.py`, `.ps1`...; no extension runs with its shebang. Every matching file of every directory runs. |
| Headless | **Yes, Cline CLI 3.x**: `cline --json "<task>"` runs a task with tools auto-approved (yolo mode) and exits; the workspace must be trusted (`CLINE_TRUST_WORKSPACE=1` in CI). The provider comes from `~/.cline/data/settings/providers.json` (`cline auth -p openai -k <key> -b <base url> -m <model>`). 3.x has an OpenAI-compatible provider from **3.0.3** (3.0.0 to 3.0.2 only offer OpenAI's Responses API). Cline CLI 2.x (`cline -y --json "<task>"`) bundles the legacy core of Cline for VS Code (2.18.0 reports `clineVersion` 3.82.0), so it gives the VS Code hook format headless. Cline for VS Code itself has no headless mode. |
| Settle: hook payload fields | **SDK runtime (CLI 3.x)**: `hookName` `tool_call` / `tool_result`, `taskId` (the conversation id), `agent_id`, `parent_agent_id` (subagents), `sessionContext.rootSessionId`, `iteration`, `workspaceRoots`, `workspaceInfo` (path, git remote, commit, branch), `userId` (`CLINE_USER_ID` or the login name), `clineVersion` (empty unless `CLINE_VERSION` is set), `timestamp` (ISO); `tool_call: {id, name, input}`; `tool_result: {id, name, input, output, error?, durationMs, startedAt, endedAt}`; plus the legacy `preToolUse` / `postToolUse` members (parameters as strings). **Legacy core (VS Code, CLI 2.x)**: `hookName` `PreToolUse` / `PostToolUse`, `clineVersion`, `timestamp` (milliseconds, as a string), `taskId`, `workspaceRoots`, `userId` (Cline account id or a machine id hash), `model: {provider, slug}`, `preToolUse: {toolName, parameters}` (a map of strings), `postToolUse: {toolName, parameters, result, success, executionTimeMs}`; **no call id**. Recorded in `integrations/cline/test/fixtures/cline-{2.18.0,3.0.3,3.0.77}.json` (content replaced). |
| Settle: can a pre-hook block? | **Yes**: `{"cancel": true, "errorMessage": "..."}` on stdout **stops the task** (not only the call) in both runtimes; `contextModification` adds text to the conversation; CLI 3.x also accepts `overrideInput`. A hook that crashes, times out, exits non-zero without JSON or prints invalid JSON is logged and the tool proceeds (VS Code shows the hook as failed). Hooks are **blocking**: Cline waits for them, up to 30 s (VS Code) or 120 s (CLI 3.x); several tool hooks run one after the other. Exception seen in Cline CLI 3.0.3: it does not wait for `PostToolUse` hooks, so declared events can reach the gateway out of order (compare by `iteration`) and the last one after Cline exits. |
| Tool names | CLI 3.x and VS Code 4.x (SDK runtime): `run_commands`, `read_files`, `editor`, `submit_and_exit`, ...; MCP tools `<server>__<tool>`. Legacy core: `execute_command`, `read_file`, `write_to_file`, `replace_in_file`, ...; MCP calls are `use_mcp_tool` with `server_name`, `tool_name` and `arguments` parameters. `attempt_completion` runs no hook in the legacy core. |
| Failures in the payload | SDK: `tool_result.error` for a tool that threw; per-item `success: false` for `run_commands` (with `Command exited with code N`), `read_files`, `editor`; `postToolUse.success` stays true. Legacy: `success: false` is rare; a failing command gives `Command failed with exit code N.`, a failing tool `The tool execution failed with the following error: ...`. |
| Provider through the gateway | OpenAI-compatible provider, base URL `<gateway>/openai/v1`, API key = the gateway token. Requests are `POST /chat/completions`, `stream: true`, `stream_options.include_usage: true`. A failed call (HTTP 500) is retried, then the CLI exits 1. |
| MCP through the gateway | `cline_mcp_settings.json` (VS Code: the extension's global storage; CLI: `~/.cline/data/settings/`). Both layouts are read by CLI 3.x: the flat one (`command`, `args`, `env`, `type: streamableHttp`, `url`, `headers`, `disabled`) written by `undenia-gateway mcp-config --client cline`, and `transport: {...}` written by `cline mcp add`. Cline does not expand variables, so a stdio server uses `--token-file` (tested end to end). |
| OpenTelemetry | Cline exports telemetry events for enterprise monitoring (`docs/enterprise-solutions/monitoring/opentelemetry-events.mdx`); not used here (declared by Cline itself, and not needed: the gateway sees model and MCP calls, the hooks see the rest). |

Versions: Cline CLI **3.0.3** (lowest: first 3.x with an OpenAI-compatible provider, so the whole end-to-end check passes), **3.0.77** (locked; the fixtures), and the latest release weekly; Cline CLI **2.18.0** (the last 2.x: legacy core 3.82.0, the payload format of Cline for VS Code). Cline for VS Code is covered by its payload format (the legacy core shape, read in the 4.1.30 source and captured from CLI 2.18.0), not run in CI.

### What is delivered

- `integrations/cline/`, the npm package **`@undenia/cline-hooks`** (TypeScript, `@undenia/sdk`), command `undenia-cline-hooks`:
  - `install`: writes `~/.config/undenia/cline-hooks.json` (mode 600; `--config`) and the hook files in `<Documents>/Cline/Hooks/`, the Documents folder found the way Cline for VS Code finds it (on a usual desktop this is `~/Documents/Cline/Hooks/`, which Cline CLI 3.x reads too; when the two differ, `install` says so and Cline CLI users add `--hooks-dir ~/.cline/hooks`); `--project DIR` for `<DIR>/.clinerules/hooks`, `--hooks-dir` for any other. On Linux and macOS a POSIX `sh` script (mode 755) that `exec`s the absolute Node.js path with this package's `cli.js hook --config <file>`; on Windows a `.ps1` that copies stdin bytes to a temporary file (PowerShell would re-encode them) and runs `cli.js hook --input-file`. Refuses to replace a hook file it did not write (Cline runs one per name and directory; `--force`). Reads `cline_mcp_settings.json` (`--mcp-settings`, default: the files found) and records the servers already routed through the gateway, so they are not declared twice (`--record-routed` keeps them). Detects the Cline version (`--cline`, `--cline-version`). `--dry-run`.
  - `install` records the hooks folder in the configuration (`hooks_dir`), so `check` and `uninstall` find it.
  - `check`: the configuration, the token (environment or token file, mode 600), each hook file (present, ours, executable, the Node.js and package paths it runs exist), the same hooks installed in another directory Cline reads (they would run twice), MCP servers that do not go through the gateway, and, with `--gateway`, a Cline CLI provider that does not.
  - `uninstall`: removes only our hook files, and the configuration (`--keep-config`).
  - `hook`: what the hook files run (below).
- Configuration snippets for the provider (`cline auth -p openai -k "$UNDENIA_TOKEN" -b <gateway>/openai/v1 -m <model>`, or the VS Code panel's OpenAI Compatible provider) and MCP (`undenia-gateway mcp-config --client cline ...`), in the README and the guide.

### Mapping (SPEC §6)

| Cline | Undenia | Notes |
| --- | --- | --- |
| model call | `llm.request` + `llm.response` (**observed**) | the gateway: `body_sha256`, `stream`, `status`, tokens |
| failed model call | `llm.response` with the provider's `status` | each Cline retry is a pair |
| MCP call (stdio wrapped by `mcp-stdio`, Streamable HTTP at `/mcp/<name>`) | `mcp.call` + `mcp.result` (**observed**) | `server` = the configured name |
| built-in tool (`PreToolUse` / `PostToolUse`) | `mcp.call` + `mcp.result` (**declared**) | `server: cline:local` |
| MCP call not routed through the gateway | `mcp.call` + `mcp.result` (declared) | `server: cline:local`, `mcp_server`, `mcp_tool` |

Declared events (pure function `src/mapping.ts`):

- `mcp.call`: `server: "cline:local"`, `tool` (Cline's name), `mcp_server` / `mcp_tool` (when the tool is an MCP tool), `call_id`, `args_sha256`, `args_form` (`input`: the model's arguments, SDK runtime; `parameters`: the string map of the legacy core), `via: {name: "cline", version}`, `cline_hook`, `task_id`, `cline_agent_id`, `parent_agent_id`, `root_session_id`, `iteration`, `workspace_sha256` (the path is not copied), `model_provider` / `model` (legacy payloads). `declared_before_call: true` in `pre-and-post` mode.
- `mcp.result`: the same, plus `result_sha256` and `result_form` (`output`: the raw tool output; `text`: the legacy result string), `status` (`ok` / `error`), `error` (`tool_error`, `item_failed`, `command_failed`), `error_sha256` (SDK error text), `exit_code` (one command), `failed_items` / `items`, `duration_ms`, `result_missing`.
- Hashes are the SDK's `content_sha256` (RFC 8785 JSON, UTF-8 for strings), so a verifier can recompute them from what Cline logged; a value the SDK refuses (nested deeper than 32) is hashed as sorted compact JSON and flagged `args_hash` / `result_hash: json-sorted`. The end-to-end check compares every declared hash with the payload Cline passed.
- `call_id`: Cline's (the model's tool call id) in the SDK runtime. The legacy core has none: derived from task, tool, arguments hash and a per-run id (`call_id_derived: true`); in `pre-and-post` mode the `pre` hook keeps it in a small state file and the `post` hook takes it back (the legacy core runs tools one at a time).
- Never copied: arguments, outputs, error texts, paths, the `userId` (a personal or machine identifier), `workspaceInfo` (git remote, branch), the prompt.
- Settle: tools that are not MCP calls are declared as `mcp.call` / `mcp.result` with `server: cline:local`, like every other connector. Design [0012](0012-tool-kinds.md) proposes `tool.call` / `tool.result`; `args_form` and `result_form` already follow it, and the connector moves when SPEC §6 has the kinds.

### Modes

- `post` (default): only `PostToolUse` is installed; call and result are declared together after the tool ran. One process per tool call.
- `pre-and-post`: `PreToolUse` declares the call before the tool runs (a tool that hangs or crashes still leaves a trace); two processes per call.
- `strict` (implies `pre-and-post`): the `PreToolUse` hook sends the `mcp.call` with `sendNow` and, when Undenia does not accept it within the timeout, prints `{"cancel": true, "errorMessage": "Undenia strict mode: ..."}`, which **stops the task** (Cline cannot skip one call from a hook file). Off by default; tested end to end with Undenia down (the tool does not run).

### Identity

The gateway attributes every event to the token that sent it (one token per Cline installation, user and machine; agent id such as `cline-<user>-<host>`). The hook claims `--agent-id` (default `cline`), kept as `data.declared_agent_id`; Cline's own ids (`task_id`, `cline_agent_id`, `parent_agent_id`, `root_session_id`) go in `data`. The token comes from `UNDENIA_TOKEN` in Cline's environment (CLI, CI) or from `--token-file` (mode 600; Cline for VS Code is usually started without the shell environment); it is never written in the hook files or the configuration (tested end to end). The provider uses the same token as its API key; Cline never holds a provider key or a remote MCP credential.

### Failure behaviour

- The hook always exits 0 and prints `{"cancel":false}` (an explicit allow, accepted by both runtimes), except in strict mode. It catches everything: a bad payload, a broken configuration, a refused token file, an unreachable endpoint.
- Sending is bounded: one retry, `--timeout-ms` (2 s by default) per attempt, about 4.5 s at worst, well under Cline's 30 s / 120 s. Tested: with the endpoint down, Cline finishes normally and is not held up.
- A lost event is logged without content (`~/.local/state/undenia/cline-hooks.log`, rotated at 1 MiB) and counted (`cline-hooks.dropped`); the count is declared as `connector_dropped` with the next events that are accepted.
- The gateway is on the path of model and MCP calls, so those are fail-closed by design (as for every gateway setup): with the gateway down, Cline's model calls fail.

### Packaging

npm package `@undenia/cline-hooks` (`integrations/cline`), released by `.github/workflows/release-integration-cline.yml` (tag `integration-cline-v*`, npm trusted publishing with provenance, no token). Node.js ≥ 20.19 (Cline CLI 3.x already needs Node.js; Cline for VS Code users install it for the hook). CI: `.github/workflows/integrations-cline.yml`: lint, type check, unit tests with coverage on Node 22 and 24 and on Windows (the PowerShell hook file); integration and end-to-end runs on Cline CLI 3.0.3, 3.0.77, 2.18.0 and the latest release; weekly run that opens an issue labelled `connector: cline` on failure.

## Security considerations

- Model and MCP calls are observed and signed by the gateway: Cline cannot alter that evidence. A Cline user can stop using the gateway; `check`, egress rules (gateway README, "Prevent bypass") and keeping provider keys off the machine address that.
- Hook events are **declared** by a process running as the Cline user: whoever controls that account can remove or disable the hooks (VS Code's `hooksEnabled` setting), kill them, or forge events. The gateway chains, signs and attributes them to the token and marks them declared. The documentation says so, and says what is not covered: tools that run no hook (`attempt_completion` in the legacy core), Cline's own local task history (prompts in clear on the machine), and Cline for VS Code 4.x's `postToolUse.result`, which is the string form of the tool output (`[object Object]` for structured outputs: its hash then proves little; the SDK runtime's `tool_result.output` is hashed instead when present).
- Only hashes leave the process (property test over arbitrary arguments, results, error texts, paths and user ids, in both payload shapes and both modes; end-to-end check that no prompt, argument, output, file name, path, provider key or token is in the export).
- The hook files run commands with Cline's privileges: they are written only by `install`, hold absolute paths (no `PATH` lookup), no secret, and `check` reports a file that is not ours. A project-scope install writes machine-specific paths into `.clinerules/hooks`: the README says to keep them out of the repository.
- Strict mode turns Undenia into a dependency of every tool call (by design, documented); the default mode never blocks.

## Alternatives

- **A Cline 3.x plugin** (in-process JavaScript, `beforeTool` / `afterTool`): richer (no process per call, `skip` of one call instead of stopping the task), but only in the SDK runtime (not Cline for VS Code's legacy hook files, not CLI 2.x), loaded into Cline's process (a bug there is a bug in Cline), and with a 3 s budget per hook call. Possible later as a second entry point sharing `mapping.ts`.
- **Wrapping Cline's built-in tools in an MCP server behind `mcp-stdio`** (observed by the gateway): replaces Cline's tools and their UI; not how teams use Cline.
- **Cline's OpenTelemetry events**: produced by Cline itself (declared), enterprise-oriented, not a per-call record with hashes.
- **Python hook scripts** (like `undenia-goose-hooks`): the story asks for TypeScript, Cline users have Node.js (CLI 3.x needs it), and the TypeScript SDK has the same sanitizing and transports.
- **Running Cline for VS Code in CI** (`@vscode/test-electron` and a UI driver): heavy and flaky; the legacy core payload is captured from Cline CLI 2.18.0 instead, which bundles the same core.

## Open questions

- Move to `tool.call` / `tool.result` once design 0012 lands in SPEC §6.
- Declare `UserPromptSubmit` and task lifecycle hooks (`TaskStart`, `TaskComplete`, `TaskCancel`) as events, once SPEC §6 has kinds for them (design 0013 proposes agent interaction kinds); the prompt would be hashed.
- A Cline 3.x plugin entry point (see Alternatives) if the per-call start-up cost of about 0.1 s matters in heavy sessions.
- Phase 4 (community): one discussion on Cline's GitHub or Discord and, if the maintainers want it, a docs page; to be done by a maintainer through the project's channels.
