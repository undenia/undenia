# 0036 — Aider: setup through undenia-gateway

- Status: Draft
- Authors: The Undenia Authors
- Discussion: #85 (connector roadmap RFC #19)

## Summary

Aider writes code in a terminal and talks to models only. Pointed at `undenia-gateway` as its OpenAI address, with a gateway token as its key, every model call is observed, chained and signed by the gateway. The connector is a **configuration file**, tested with the real Aider. No code, no package.

## Motivation

Teams that let Aider change their code want to prove which model was asked what, and when. The project moves slowly in 2026 (one release since August 2025), so the setup stays small: configuration and documentation.

## Design

### Settled questions (#85)

| Question | Answer |
| --- | --- |
| Releases | **0.86.2** (newest); oldest supported **0.84.0**. Aider pins every dependency; 0.80.0 can no longer be installed with uv, one of them having been withdrawn |
| How is the address set? | `openai-api-base`, in `.aider.conf.yml`, the environment (`AIDER_OPENAI_API_BASE`) or the command line. Only models named `openai/...` use it |
| How is the key set? | `OPENAI_API_KEY` in the environment. Aider writes it in no file |
| Which calls? | The main model, and the weak model for commit messages and summaries. An editor model too in architect mode |
| MCP, tools, hooks | None in Aider |
| Can the gateway be avoided? | Yes: another model prefix, option or `.env` file is enough. The network must block the providers |

### What is recorded

| Aider does | Undenia events |
| --- | --- |
| a model call, streamed or not | `llm.request` + `llm.response`, observed |
| a call the provider refuses | the same, with its HTTP status |
| an edit, a commit, `/run`, a test or lint command | none: they run on the developer's machine. The Undenia sensor records processes and files |

### Streaming

Aider does not ask for token counts when it streams, and has no option for it that applies to streamed calls only. The shipped configuration turns streaming off so that the counts are recorded. With `stream: true` the calls are recorded without them.

### Trust model

Observed evidence: the gateway signs what went through it. The developer controls Aider's configuration, so the setup proves the calls that were made through the gateway, not that there were no others.

### Failure behaviour

If the gateway is down or refuses the token, Aider changes nothing: it retries a connection error for about a minute, then gives up. A call cannot happen unrecorded.

## Security considerations

- The gateway keeps hashes only. A property test runs Aider on generated prompts and code and looks for them in the export.
- Aider keeps the conversation in clear in `.aider.chat.history.md`, in the repository.
- The shipped configuration turns Aider's usage statistics off.

## Alternatives

- **The LiteLLM connector inside Aider**: Aider uses LiteLLM, but offers no way to add a callback without changing its code.
- **A route per provider**: the gateway's OpenAI route covers the models most teams use. Others can be added as OpenAI-compatible upstreams.

## Open questions

- None.
