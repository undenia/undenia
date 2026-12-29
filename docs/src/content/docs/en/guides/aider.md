---
title: Aider
description: Record every model call of Aider by sending it through undenia-gateway, with one configuration file.
---

[Aider](https://aider.chat) changes your code from a terminal, by asking a model. Send its model calls through [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway): each one becomes an `llm.request` and an `llm.response` event, observed, chained and signed by the gateway. Only hashes of the prompts and answers are kept.

There is nothing to install in Aider: one configuration file is enough. Tested with Aider 0.84.0 and 0.86.2, and with the latest release every week.

## Setup

The gateway needs an upstream named `openai` that holds your provider key. Issue one token per person or machine:

```bash
undenia-gateway token --config /etc/undenia/gateway.yaml --agent aider-alice --name "Aider (alice)"
```

Copy [`aider.conf.yml`](https://github.com/undenia/undenia/blob/main/integrations/aider/config/aider.conf.yml) to `~/.aider.conf.yml`, or to `.aider.conf.yml` at the root of a repository, and set the address of your gateway:

```yaml
openai-api-base: https://gateway.example.com/openai/v1
model: openai/gpt-4.1
weak-model: openai/gpt-4.1-mini
stream: false
analytics-disable: true
```

Then give Aider the gateway token instead of a provider key, and use it as usual:

```bash
export OPENAI_API_KEY=<gateway token>
aider
```

Keep the `openai/` prefix in the names of the models: Aider sends the others directly to their provider. In architect mode, set `editor-model` the same way.

## What is recorded

| Aider does | Undenia events |
| --- | --- |
| a model call, streamed or not | `llm.request` + `llm.response`: model, status, token counts, hashes of the request and of the answer |
| a commit message or a summary | the same, with the weak model |
| a call the provider refuses | the same, with its HTTP status |
| an edit, a commit, a command run with `/run` | nothing from the gateway: the [Undenia sensor](/en/getting-started/installation/) records processes and files on the machine |

The events are attributed to the agent of the gateway token.

## Gateway outages

If the gateway is down or refuses the token, Aider changes nothing: no call can happen without being recorded. Aider retries for about a minute before it gives up.

## Prevent bypass

Whoever uses Aider can change its configuration. Keep the provider keys on the gateway only and block direct access to the providers, as described in [Prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).

## Limits

- With `stream: true`, the calls are recorded without token counts: Aider does not ask for them.
- Aider keeps the conversation in clear in `.aider.chat.history.md`, in your repository. Undenia does not change that.
