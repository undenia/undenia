---
title: Docker MCP Gateway
description: Record every tool call made through Docker MCP Gateway by putting undenia-gateway in front of it, over HTTP or stdio.
---

[Docker MCP Gateway](https://github.com/docker/mcp-gateway) runs MCP servers in containers and offers them to your assistant as a single MCP server. Put [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway) in front of it: each tool call becomes an `mcp.call` and an `mcp.result` event, chained and signed. Only hashes of the arguments and of the results are kept.

There is nothing to install in Docker. Tested with the official image 0.40.4 and 0.44.3, and with the latest release every week.

## Name the tools clearly

`undenia-gateway` sees Docker MCP Gateway as one server. Two of its features decide what the evidence says:

```bash
docker mcp feature enable tool-name-prefix
docker mcp feature disable dynamic-tools
```

With the first, a tool carries the name of its server, such as `github__create_issue`. The second lets a model run a tool through another one, `mcp-exec`: the evidence would then say `mcp-exec`, and the real name would only be in the hashed arguments. It is on by default.

## Your assistant starts the gateway (stdio)

This is the most common case. `undenia-gateway mcp-stdio` starts Docker MCP Gateway and has every call checked and recorded. In the configuration of your MCP client ([`mcp.json`](https://github.com/undenia/undenia/blob/main/integrations/docker-mcp-gateway/config/mcp.json)), replace the `docker` entry with:

```json
{
  "mcpServers": {
    "docker": {
      "type": "stdio",
      "command": "undenia-gateway",
      "args": [
        "mcp-stdio",
        "--server",
        "docker",
        "--gateway",
        "http://127.0.0.1:8787",
        "--",
        "docker",
        "mcp",
        "gateway",
        "run"
      ],
      "env": { "UNDENIA_GATEWAY_TOKEN": "${UNDENIA_GATEWAY_TOKEN}" }
    }
  }
}
```

`undenia-gateway mcp-config --client <client> --server docker -- docker mcp gateway run` prints the same entry for your client: see [MCP clients](/en/guides/mcp-clients/).

## The gateway runs as a service (HTTP)

Start Docker MCP Gateway with a token of your choice:

```bash
export MCP_GATEWAY_AUTH_TOKEN=$(openssl rand -hex 32)
docker mcp gateway run --transport streaming --port 8811
```

Add it to the configuration of `undenia-gateway` ([`gateway.yaml`](https://github.com/undenia/undenia/blob/main/integrations/docker-mcp-gateway/config/gateway.yaml)), with the same value in `DOCKER_MCP_TOKEN`:

```yaml
# Add to the configuration of undenia-gateway. Clients then use
# https://<undenia-gateway>/mcp/docker, with their gateway token.
mcp:
  servers:
    - name: docker
      # Docker MCP Gateway, started with --transport streaming --port 8811.
      url: http://127.0.0.1:8811/mcp
      # The value of its MCP_GATEWAY_AUTH_TOKEN.
      bearer: { env: DOCKER_MCP_TOKEN }
  # Host names that clients use to reach undenia-gateway.
  allowed_hosts: [localhost, 127.0.0.1]
  policy:
    version: 1
    default: allow
```

Then give your clients `https://<undenia-gateway>/mcp/docker` and a gateway token. They never see the token of Docker MCP Gateway.

## What is recorded

| Through Docker MCP Gateway | Undenia events |
| --- | --- |
| a tool call | `mcp.call` + `mcp.result`: server `docker`, tool, outcome, hashes of the arguments and of the result |
| a tool that fails | the same, with the status `tool_error` |
| Docker MCP Gateway is down | the same, with the status `upstream_error` |

The events are attributed to the agent of the gateway token. To refuse some tools or ask for an approval, use the [MCP policy](https://github.com/undenia/undenia/blob/main/gateway/README.md#mcp-policy-and-approvals).

## Undenia outages

If `undenia-gateway` is down or refuses the token, the tool call is refused: no call can happen without being recorded.

## Limits

- Whoever configures the client can call Docker MCP Gateway directly. As a service, keep its token on `undenia-gateway` only and [prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).
- Docker's interceptors (`--interceptor`) are not used: the one that runs after a call receives neither the name of the tool nor its arguments.
