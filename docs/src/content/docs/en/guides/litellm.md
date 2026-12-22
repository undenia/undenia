---
title: LiteLLM
description: Record every model and MCP tool call that goes through a LiteLLM proxy or the LiteLLM SDK.
---

The `undenia-litellm` connector plugs into [LiteLLM](https://github.com/BerriAI/litellm)'s callbacks. Each model call becomes an `llm.request` and an `llm.response` event, and each MCP tool call becomes an `mcp.call` and an `mcp.result` event. The events go to the local sensor or to `undenia-gateway`, which chain and sign them. Only hashes of prompts, answers, tool arguments and results leave LiteLLM.

## Install

```bash
pip install undenia-litellm
```

Python 3.11 or newer, LiteLLM 1.100 or newer (except 1.107.0, the compromised release of 21 October 2026).

## LiteLLM proxy

```yaml
# config.yaml
litellm_settings:
  callbacks: undenia_litellm.proxy_handler_instance
```

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # or unix:///run/undenia/sdk.sock
export UNDENIA_TOKEN=<gateway token>
litellm --config config.yaml
```

## LiteLLM SDK

```python
import litellm
from undenia_litellm import UndeniaLogger

litellm.callbacks = [UndeniaLogger(default_agent_id="support-bot")]
```

## Which agent is recorded

The gateway or the sensor attributes each event to the LiteLLM process or to its gateway token. The connector also records the agent behind the call as `declared_agent_id`, taking the first value found among the virtual key alias, its team, its LiteLLM user and the request's `user` field. Set `UNDENIA_LITELLM_AGENT_FROM` to change the order.

## Strict mode

With `UNDENIA_LITELLM_STRICT=true` (proxy only), the connector declares each model call before LiteLLM sends it. If Undenia does not accept the declaration within `UNDENIA_LITELLM_STRICT_TIMEOUT` seconds (default 2), the call is refused with HTTP 503 and never reaches the provider. In the default mode, a failure of Undenia never blocks or slows a call. Events that could not be sent are counted, and the count is chained in the next events (`connector_dropped`).

## Strongest setup

The connector makes LiteLLM a witness. Someone who controls the LiteLLM host could leave calls out. To also record what really left for the provider, signed by construction, route LiteLLM's models through `undenia-gateway`: the [Docker Compose example](https://github.com/undenia/undenia/tree/main/integrations/litellm/examples/compose) does exactly that.

## Limits

- Strict mode covers model calls on the proxy. MCP tool calls through LiteLLM's MCP gateway are recorded after the fact.
- The connector only knows what LiteLLM reports. A call made without LiteLLM is not recorded.
