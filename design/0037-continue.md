# 0037 — Continue: setup through undenia-gateway

- Status: Draft
- Authors: The Undenia Authors
- Discussion: #84 (connector roadmap RFC #19)

## Summary

Continue is a coding assistant for editors and the terminal. Its configuration file sets the address of each model and of each MCP server, so both can go through `undenia-gateway`, which observes, chains and signs every call. The connector is a **configuration file**, tested with Continue's real command line. No code, no package.

## Motivation

Continue's repository says that it is no longer maintained and is read-only, after a final 2.0.0 of the extensions. People still use it, and its configuration will not change any more: a small setup is worth having, a package with code to follow is not.

## Design

### Settled questions (#84)

| Question | Answer |
| --- | --- |
| Releases | Command line `@continuedev/cli` **1.5.47** (newest on npm); oldest supported **1.5.40**. 1.5.30 prints no answer without a terminal, and 1.5.0 refuses MCP tools there |
| Model calls | `apiBase` of each model. Chat Completions, and the Responses API for gpt-5 models: the gateway's OpenAI route covers both |
| MCP calls | `streamable-http` servers with the gateway's address and token; local servers through `undenia-gateway mcp-stdio` (`mcp-config --client continue` prints both) |
| Key | `${{ secrets.UNDENIA_GATEWAY_TOKEN }}`, read from the environment or `~/.continue/.env` |
| Data destinations (`data:`) | Not used: they would only declare what the gateway already observes, and the schema will not evolve |
| Hooks of the command line | Not used. They see built-in tools, but exist in the command line only |
| Can the gateway be avoided? | Yes: a model without `apiBase` calls its provider. The network must block the providers |

### What is recorded

| Continue does | Undenia events |
| --- | --- |
| a model call | `llm.request` + `llm.response`, observed, with token counts |
| a call the provider refuses | the same, with its HTTP status |
| an MCP tool call | `mcp.call` + `mcp.result`, observed |
| a built-in tool (files, terminal) | none: it runs on the developer's machine. The Undenia sensor records processes and files |

### Trust model

Observed evidence: the gateway signs what went through it. The developer controls the configuration, so the setup proves the calls that were made through the gateway, not that there were no others.

### Failure behaviour

If the gateway is down or refuses the token, Continue shows an error and the call does not happen.

## Security considerations

- The gateway keeps hashes only. A property test runs Continue on generated prompts, arguments and answers and looks for them in the export.
- Continue keeps its sessions in clear in `~/.continue/sessions`.
- Nobody fixes security problems in Continue any more. The guide says so.

## Alternatives

- **Skip Continue**: possible, since it is no longer maintained. The setup costs one file and its test, and helps the teams that have not moved yet.
- **An adapter for Continue's data events**: code to maintain for a tool that is not.

## Open questions

- None.
